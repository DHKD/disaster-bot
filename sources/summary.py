"""일일 요약: 하루에 한 번, 지난 24시간의 지진을 한 글로 정리."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from core import KST, Event, http_get, translate_ko
from sources.korea import KMA_URL, KmaEarthquake
from sources.usgs import URL as USGS_URL


class SummaryEvent(Event):
    places: list[str] = []

    def translate(self) -> None:
        if not self.places:
            return
        ko = translate_ko("\n".join(self.places)).split("\n")
        if len(ko) == len(self.places):
            for en, k in zip(self.places, ko):
                if k.strip():
                    self.description = self.description.replace(en, k.strip(), 1)


class Summary:
    name = "summary"

    def __init__(self, env):
        self.interval = 300
        self.hour = int(env.get("SUMMARY_HOUR_KST", "9"))     # 매일 이 시각(KST) 이후 첫 확인 때 게시
        self._cache: Event | None = None

    def fetch(self) -> list[Event]:
        now = datetime.now(KST)
        if now.hour < self.hour:
            return []
        key = f"{now:%Y-%m-%d}"
        if self._cache is None or self._cache.key != key:
            self._cache = self.build(now, key)
        return [self._cache]

    def build(self, now: datetime, key: str) -> Event:
        since = now - timedelta(hours=24)
        feats = http_get(USGS_URL, params={
            "format": "geojson", "minmagnitude": 4, "orderby": "magnitude", "limit": 1000,
            "starttime": since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
        }).json().get("features", [])
        ev = SummaryEvent(key=key, category="summary", color=0x34495E, time=now,
                          title=f"🗓️ 일일 요약 — {now:%m월 %d일} (지난 24시간)",
                          footer="USGS · 기상청")
        ev.description, ev.places = self.render(feats, self.korea(since))
        return ev

    @staticmethod
    def render(feats: list[dict], korea_lines: list[str] | None):
        mags = [float(f["properties"].get("mag") or 0) for f in feats]
        lines = [f"**전세계 지진 (규모 4 이상)**: {len(mags)}건"
                 f" · 규모 5 이상 {sum(m >= 5 for m in mags)}건 · 규모 6 이상 {sum(m >= 6 for m in mags)}건"]
        places = []
        for f in feats[:5]:
            p = f["properties"]
            t = datetime.fromtimestamp(p["time"] / 1000, KST)
            place = p.get("place") or "위치 미상"
            places.append(place)
            lines.append(f"- M {float(p.get('mag') or 0):.1f} · {t:%d일 %H:%M} · {place}"
                         + (" 🌊" if p.get("tsunami") else ""))
        if not feats:
            lines.append("- 없음")
        lines.append("")
        if korea_lines is None:
            lines.append("**국내 지진**: 기상청 조회 실패")
        else:
            lines.append(f"**국내 지진 (규모 2 이상)**: {len(korea_lines)}건")
            lines += korea_lines or ["- 없음"]
        return "\n".join(lines), places

    @staticmethod
    def korea(since: datetime) -> list[str] | None:
        try:
            evs = KmaEarthquake({}).parse(http_get(KMA_URL, timeout=15, retries=1).text)
        except Exception:
            return None
        return [f"- M {e.magnitude:.1f} · {e.time.astimezone(KST):%d일 %H:%M} · {e.title.split(' — ', 1)[-1]}"
                for e in evs if e.time >= since]
