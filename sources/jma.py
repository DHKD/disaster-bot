"""일본 기상청(JMA) 지진·쓰나미 정보. 일본 주변 지진은 USGS보다 빠르고, 진도와 쓰나미 예보를 함께 준다."""
from __future__ import annotations

import re
from datetime import datetime

from core import SEOUL, Event, fmt_time, haversine_km, http_get, translate_ko

BASE = "https://www.jma.go.jp/bosai"
INTENSITY = ["1", "2", "3", "4", "5-", "5+", "6-", "6+", "7"]          # 일본 진도 계급 (약한 순)
INTENSITY_KO = {"5-": "5약", "5+": "5강", "6-": "6약", "6+": "6강"}
REGULAR = {"震度速報": "진도 속보", "震源に関する情報": "진원 정보",
           "震源・震度情報": "진원·진도 정보", "遠地地震に関する情報": "원거리 지진 정보"}
# 쓰나미 등급 (약한 순) → (한글, 색, 긴급)
TSUNAMI = [
    ("津波予報", "쓰나미 예보 (약간의 해수면 변동)", 0x1F6FEB, False),
    ("津波注意報", "쓰나미 주의보", 0xF1C40F, True),
    ("津波警報", "쓰나미 경보", 0xE74C3C, True),
    ("大津波警報", "대형 쓰나미 경보", 0x8E0000, True),
]


def _rank(maxi: str) -> int:
    return INTENSITY.index(maxi) if maxi in INTENSITY else -1


def _mag(s) -> float | None:
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def parse_cod(cod: str):
    """ISO 6709 좌표 → (위도, 경도, 깊이 km). '+4341.3+14658.7-52000/' 같은 도·분 표기도 처리."""
    m = re.match(r"([+-][\d.]+)([+-][\d.]+)([+-]\d+)?/", cod or "")
    if not m:
        return None, None, None

    def deg(s: str, whole_digits: int) -> float:
        if len(s[1:].split(".")[0]) > whole_digits:        # 도·분 표기 (ddmm.m / dddmm.m)
            v = float(s[1:])
            d = int(v // 100)
            return (d + (v - d * 100) / 60) * (-1 if s[0] == "-" else 1)
        return float(s)

    depth = abs(int(m.group(3))) / 1000 if m.group(3) else None
    return deg(m.group(1), 2), deg(m.group(2), 3), depth


class JmaEvent(Event):
    ja_text: str = ""       # 번역할 일본어 (지명 또는 정보 제목)

    def significant_change(self, old: str) -> bool:
        """속보(규모 없음) 뒤에 규모가 나오거나, 최대 진도가 올라가면 갱신 게시."""
        omag, _, omaxi = old.partition("|")
        nmag, _, nmaxi = self.version.partition("|")
        return (not omag and bool(nmag)) or _rank(nmaxi) > _rank(omaxi)

    def translate(self) -> None:
        if not self.ja_text:
            return
        ko = translate_ko(self.ja_text, sl="ja").strip()
        if ko and ko != self.ja_text:
            self.title = self.title.replace(self.ja_text, f"{ko} ({self.ja_text})")


class Jma:
    name = "jma"

    def __init__(self, env):
        self.interval = int(env.get("JMA_INTERVAL", "30"))
        self.min_intensity = env.get("JMA_MIN_INTENSITY", "4")     # 일본 진도 4 이상
        self.min_mag = float(env.get("JMA_MIN_MAGNITUDE", "5.5"))  # 또는 규모 5.5 이상
        self.urgent_mag = float(env.get("URGENT_MAGNITUDE", "7.0"))

    def fetch(self) -> list[Event]:
        out, errors = [], []
        for kind, parse in (("quake", self.parse_quakes), ("tsunami", self.parse_tsunami)):
            try:
                out += parse(http_get(f"{BASE}/{kind}/data/list.json").json())
            except Exception as e:
                errors.append(f"{kind}: {e}")
        if errors and len(errors) == 2:
            raise RuntimeError("; ".join(errors))
        out.sort(key=lambda e: e.time)
        return out

    # ── 지진 ──
    def parse_quakes(self, rows: list[dict]) -> list[Event]:
        latest: dict[str, dict] = {}
        special = []
        for r in sorted(rows, key=lambda r: r.get("ctt", "")):
            if r.get("ttl") in REGULAR:
                prev = latest.get(r["eid"])
                # 뒤에 나온 전문에 빠진 값(규모, 진도, 위치)은 앞 전문 것으로 채운다
                latest[r["eid"]] = {**(prev or {}), **{k: v for k, v in r.items() if v not in ("", None, [])}}
            else:
                special.append(self._special(r))
        events = [e for e in (self._quake(r) for r in latest.values()) if e]
        return events + special

    def _quake(self, r: dict) -> Event | None:
        mag, maxi = _mag(r.get("mag")), r.get("maxi") or ""
        if not (_rank(maxi) >= _rank(self.min_intensity) or (mag is not None and mag >= self.min_mag)):
            return None
        t = datetime.fromisoformat(r["at"])
        lat, lon, depth = parse_cod(r.get("cod", ""))
        place = r.get("anm") or ""
        head = f"M {mag:.1f} 지진" if mag is not None else "지진 (진도 속보)"
        fields = []
        if mag is not None:
            fields.append(("규모", f"**M {mag:.1f}**", True))
        if maxi:
            fields.append(("최대 진도 (일본 기준)", f"**{INTENSITY_KO.get(maxi, maxi)}**", True))
        if depth is not None:
            fields.append(("깊이", f"{depth:.0f} km", True))
        fields.append(("발생 시각", fmt_time(t), False))
        if lat is not None:
            fields.append(("진앙", f"[{lat:.2f}, {lon:.2f}](https://www.google.com/maps?q={lat:.3f},{lon:.3f}&z=6)", True))
            fields.append(("서울과의 거리", f"약 {haversine_km(lat, lon, *SEOUL):,.0f} km", True))
        strong = _rank(maxi) >= _rank("6-")
        ev = JmaEvent(
            key=r["eid"], category="earthquake",
            title=f"🇯🇵 {head} — {place or '진원 조사 중'}",
            url=f"{BASE}/map.html#contents=earthquake_map",
            color=0x8E0000 if strong else 0xE67E22 if _rank(maxi) >= _rank("5-") else 0xF1C40F,
            fields=fields, time=t,
            footer=f"일본 기상청 · {REGULAR.get(r.get('ttl'), r.get('ttl', ''))}",
            version=f"{'' if mag is None else f'{mag:.1f}'}|{maxi}",
            urgent=strong or (mag is not None and mag >= self.urgent_mag),
        )
        ev.ja_text = place
        return ev

    def _special(self, r: dict) -> Event:
        """난카이 해곡 관련 정보, 후발 지진 주의 정보 등 정기 전문이 아닌 특별 정보."""
        title = r.get("ttl") or "지진 관련 정보"
        ev = JmaEvent(
            key=f"{r.get('ctt')}|{r.get('eid')}", category="earthquake",
            title=f"🇯🇵 [일본 기상청 정보] {title}",
            description=(f"대상 지진: {r['anm']} M{r['mag']}" if r.get("anm") and r.get("mag") else ""),
            url=f"{BASE}/map.html#contents=earthquake_map", color=0x9B59B6,
            time=datetime.fromisoformat(r["rdt"]), footer="일본 기상청",
        )
        ev.ja_text = title
        return ev

    # ── 쓰나미 ──
    def parse_tsunami(self, rows: list[dict]) -> list[Event]:
        out = []
        for r in rows:
            kinds = [k.get("kind", "") for k in r.get("kind", [])]
            grade = max((i for i, (ja, *_x) in enumerate(TSUNAMI) for k in kinds
                         if k.startswith(ja)), default=-1)
            if grade < 0:
                ko, color, urgent = (r.get("ttl") or "쓰나미 정보"), 0x1F6FEB, False
            else:
                _ja, ko, color, urgent = TSUNAMI[grade]
            mag, place = _mag(r.get("mag")), r.get("anm") or ""
            counts = {}
            for k in kinds:
                for ja, name, *_x in TSUNAMI[::-1]:
                    if k.startswith(ja):
                        counts[name] = counts.get(name, 0) + 1
                        break
            fields = [("발표 시각", fmt_time(datetime.fromisoformat(r["rdt"])), False)]
            if counts:
                fields.append(("예보 구역 수 (일본 해안)", "\n".join(f"{n}: {c}곳" for n, c in counts.items()), False))
            lat, lon, _d = parse_cod(r.get("cod", ""))
            if lat is not None:
                fields.append(("진앙", f"[{lat:.2f}, {lon:.2f}](https://www.google.com/maps?q={lat:.3f},{lon:.3f}&z=5)", True))
            ev = JmaEvent(
                key=f"{r.get('ctt')}|{r.get('eid')}", category="tsunami",
                title=f"🌊 [일본 기상청] {ko} — {place}" + (f" M{mag:.1f}" if mag is not None else ""),
                url=f"{BASE}/map.html#contents=tsunami", color=color, fields=fields,
                time=datetime.fromisoformat(r["rdt"]), footer="일본 기상청 쓰나미 정보", urgent=urgent,
            )
            ev.ja_text = place
            out.append(ev)
        return out
