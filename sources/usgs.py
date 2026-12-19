"""USGS 전세계 지진 (FDSN event API, 실시간)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from core import SEOUL, Event, fmt_time, haversine_km, http_get, mag_color, translate_ko

URL = "https://earthquake.usgs.gov/fdsnws/event/1/query"
PAGER = {"green": "🟢 녹색", "yellow": "🟡 황색", "orange": "🟠 주황", "red": "🔴 적색"}


def _compass(abbr: str) -> str:
    w = {"N": "north", "S": "south", "E": "east", "W": "west"}
    if len(abbr) == 3:
        return f"{w[abbr[0]]}-{w[abbr[1]]}{w[abbr[2]]}"
    return "".join(w[c] for c in abbr)


class UsgsEvent(Event):
    place: str = ""

    def translate(self) -> None:
        """지명만 번역해 제목에 한국어를 함께 표기한다."""
        if not self.place:
            return
        full = re.sub(r"(?<=km )([NSEW]{1,3})(?= of )",   # SSE → south-southeast
                      lambda m: _compass(m.group(1)), self.place)
        ko = translate_ko(full).strip()
        if ko and ko != self.place:
            self.title = self.title.replace(self.place, f"{ko} ({self.place})")

    def significant_change(self, old: str) -> bool:
        try:
            omag, oalert, otsu = old.split("|")
            nmag, nalert, ntsu = self.version.split("|")
            return (abs(float(nmag) - float(omag)) >= 0.3
                    or (nalert != oalert and nalert != "")
                    or (ntsu == "1" and otsu != "1"))
        except ValueError:
            return False


class Usgs:
    name = "usgs"

    def __init__(self, env):
        self.interval = int(env.get("USGS_INTERVAL", "30"))
        self.min_mag = float(env.get("MIN_MAGNITUDE", "4.0"))
        self.urgent_mag = float(env.get("URGENT_MAGNITUDE", "7.0"))
        # 한반도 주변: 더 낮은 규모부터 올리고, 일정 규모 이상이면 멘션
        self.near_km = float(env.get("NEAR_KM", "1000"))
        self.near_min_mag = float(env.get("NEAR_MIN_MAGNITUDE", "3.0"))
        self.near_urgent_mag = float(env.get("NEAR_URGENT_MAGNITUDE", "5.5"))

    def fetch(self) -> list[Event]:
        start = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S")
        base = {"format": "geojson", "orderby": "time", "starttime": start, "limit": 500}
        feats = http_get(URL, params={**base, "minmagnitude": self.min_mag}).json().get("features", [])
        if self.near_km > 0 and self.near_min_mag < self.min_mag:
            try:  # 한반도 주변은 더 낮은 규모까지
                feats += http_get(URL, params={
                    **base, "minmagnitude": self.near_min_mag, "latitude": SEOUL[0],
                    "longitude": SEOUL[1], "maxradiuskm": self.near_km}).json().get("features", [])
            except Exception:
                pass  # 주변 조회가 실패해도 전세계 목록은 그대로 처리
        uniq = {f["id"]: f for f in feats}
        return [self.parse(f) for f in sorted(uniq.values(), key=lambda f: f["properties"]["time"])]

    def parse(self, f: dict) -> Event:
        p = f["properties"]
        lon, lat, depth = (f["geometry"]["coordinates"] + [None] * 3)[:3]
        mag = float(p.get("mag") or 0)
        t = datetime.fromtimestamp(p["time"] / 1000, timezone.utc)
        alert = p.get("alert") or ""
        tsunami = "1" if p.get("tsunami") else "0"
        place = p.get("place") or "위치 미상"
        dist = haversine_km(lat, lon, *SEOUL)
        near = self.near_km > 0 and dist <= self.near_km
        fields = [
            ("규모", f"**M {mag:.1f}** ({p.get('magType') or '?'})", True),
            ("깊이", f"{depth:.1f} km" if depth is not None else "-", True),
            ("발생 시각", fmt_time(t), False),
            ("진앙", f"[{lat:.3f}, {lon:.3f}](https://www.google.com/maps?q={lat},{lon}&z=5)", True),
            ("서울과의 거리", f"약 {dist:,.0f} km" + (" — **한반도 주변**" if near else ""), True),
        ]
        if tsunami == "1":
            fields.append(("🌊 쓰나미", "쓰나미 관련 정보가 발표된 지진입니다. tsunami.gov 를 확인하세요.", False))
        if alert:
            fields.append(("PAGER 피해 추정", PAGER.get(alert, alert), True))
        if p.get("mmi"):
            fields.append(("최대 진도(MMI)", f"{p['mmi']:.1f}", True))
        if p.get("felt"):
            fields.append(("유감 신고", f"{p['felt']:,}건", True))
        status = {"automatic": "자동 분석(속보)", "reviewed": "분석관 검토 완료"}.get(
            p.get("status"), p.get("status") or "")
        ev = UsgsEvent(
            key=f["id"], category="earthquake",
            title=("📍 [한반도 주변] " if near else "🌍 ") + f"M {mag:.1f} 지진 — {place}",
            url=p.get("url"), color=mag_color(mag), fields=fields, time=t,
            footer=f"USGS · {status} · {f['id']}",
            version=f"{mag:.1f}|{alert}|{tsunami}",
            urgent=(mag >= self.urgent_mag or alert in ("orange", "red")
                    or (near and mag >= self.near_urgent_mag)),
        )
        ev.place = place if p.get("place") else ""
        ev.magnitude = mag
        return ev
