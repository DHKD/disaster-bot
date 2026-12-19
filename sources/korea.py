"""국내: 행정안전부 재난문자(모든 재난 유형) + 기상청 국내 지진 통보."""
from __future__ import annotations

import html
import re
from datetime import datetime

from core import KST, Event, fmt_time, http_get, mag_color, strip_html

SK = "https://www.safekorea.go.kr/safekorea-kor"
SMS_LIST = SK + "/ctim/cmsg/calamitySms.do?menuSn=34&firstYn=Y"   # 최근 10건 (HTML)
SMS_JSON = SK + "/main/mainCalamitySms.do"                        # 최근 2건 (JSON, 예비)
STEP = {  # 긴급단계 → (순위, 이모지, 색)
    "안전안내": (1, "📢", 0x3498DB),
    "긴급재난": (2, "⚠️", 0xE67E22),
    "위급재난": (3, "🚨", 0xC0392B),
}
ROW = re.compile(
    r"<tr[^>]*>\s*<td>(?P<kind>[^<]*)</td>\s*<td class=\"tit\">\s*"
    r"<a href=\"javascript:onSubmit\('(?P<sn>\d+)'\);\">(?P<msg>.*?)</a>\s*"
    r"<p[^>]*>(?P<meta>.*?)</p>", re.S)


def _kst(s: str) -> datetime | None:
    try:
        return datetime.strptime(s.strip()[:19], "%Y/%m/%d %H:%M:%S").replace(tzinfo=KST)
    except ValueError:
        return None


class KoreaSms:
    """국민안전24(구 국민재난안전포털) 재난문자 — 호우·태풍·지진·산불·한파·민방공 등 전 유형."""

    name = "korea_sms"

    def __init__(self, env):
        self.interval = int(env.get("KR_SMS_INTERVAL", "60"))
        self.min_step = STEP.get(env.get("KR_SMS_MIN_STEP", "안전안내"), (1,))[0]
        split = lambda k: [w.strip() for w in env.get(k, "").split(",") if w.strip()]
        self.areas = split("KR_SMS_AREAS")        # 비우면 전국
        self.exclude = split("KR_SMS_EXCLUDE")    # 유형/본문에 포함되면 제외

    def fetch(self) -> list[Event]:
        try:
            rows = self.parse_list(http_get(SMS_LIST, timeout=15, retries=1).text)
            if not rows:
                raise ValueError("목록 페이지에서 재난문자를 찾지 못함")
        except Exception:
            # 목록 페이지가 실패하면 메인 화면용 JSON(최근 2건)으로 대체
            rows = [{"sn": str(r["smsTrsmSn"]), "kind": r.get("dsstrSeNm"), "msg": r.get("msgCn"),
                     "time": r.get("creatDt"), "step": r.get("emrgncyStepNm"),
                     "area": r.get("rcvAreaNm")} for r in http_get(SMS_JSON, timeout=15, retries=1).json()]
        events = {e.key: e for e in (self.make(r) for r in rows) if e}
        return sorted(events.values(), key=lambda e: (e.time, int(e.key)))

    @staticmethod
    def parse_list(page: str) -> list[dict]:
        rows = []
        for m in ROW.finditer(page):
            meta = strip_html(m["meta"])
            g = lambda label: (re.search(label + r"\s*:\s*(.*?)\s*(?:ㆍ|$)", meta, re.S) or [None, ""])[1]
            rows.append({"sn": m["sn"], "kind": html.unescape(m["kind"]),
                         "msg": strip_html(m["msg"]), "time": g("발송일시"),
                         "step": g("긴급단계"), "area": g("송출지역")})
        return rows

    def make(self, r: dict) -> Event | None:
        kind = (r.get("kind") or "기타").strip()
        step = (r.get("step") or "안전안내").strip()
        area = (r.get("area") or "").strip()
        msg = (r.get("msg") or "").strip()
        m = re.match(r"(\[[^\]]+\])\s*", msg)   # 목록 페이지는 발송기관을 앞에도 붙인다
        if m and msg.endswith(m.group(1)) and len(msg) > m.end():
            msg = msg[m.end():]
        rank, emoji, color = STEP.get(step, (1, "📢", 0x3498DB))
        if rank < self.min_step:
            return None
        if self.areas and not any(a in area for a in self.areas):
            return None
        if any(x in kind or x in msg for x in self.exclude):
            return None
        if len(area) > 300:
            area = area[:300] + " …"
        return Event(
            key=r["sn"], category="korea", title=f"{emoji} [{step}] {kind}",
            description=msg, color=color, time=_kst(r.get("time") or "") or datetime.now(KST),
            fields=[("송출 지역", area or "-", False)],
            footer="행정안전부 재난문자 (국민안전24)", urgent=rank >= 3,
        )


KMA_URL = "https://www.weather.go.kr/w/earthquake-volcano/search/korea.do"


class KmaEarthquake:
    """기상청 국내 지진 목록 (규모 2.0 이상 전부)."""

    name = "kma"

    def __init__(self, env):
        self.interval = int(env.get("KMA_INTERVAL", "60"))
        self.min_mag = float(env.get("KR_MIN_MAGNITUDE", "0"))
        self.urgent_mag = float(env.get("KR_URGENT_MAGNITUDE", "4.0"))

    def fetch(self) -> list[Event]:
        events = self.parse(http_get(KMA_URL, timeout=15, retries=1).text)
        if not events:
            raise ValueError("기상청 지진 목록을 해석하지 못함")
        return [e for e in events if float(e.version) >= self.min_mag]

    def parse(self, page: str) -> list[Event]:
        m = re.search(r'<table[^>]*id="excel_body".*?</table>', page, re.S)
        out = []
        for tr in re.findall(r"<tr>(.*?)</tr>", m.group(0) if m else "", re.S):
            tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
            if len(tds) < 8:
                continue
            c = [strip_html(td) for td in tds]
            t = _kst(c[1])
            try:
                mag = float(c[2])
            except ValueError:
                continue
            if not t:
                continue
            lat, lon = c[5].split()[0], c[6].split()[0]
            links = re.findall(r'href="(https?://[^"]+)"', tr)
            img = next((l for l in links if l.endswith(".png")), None)
            detail = next((l for l in links if l.endswith(".html")), None)
            fields = [
                ("규모", f"**M {mag:.1f}**", True),
                ("깊이", f"{c[3]} km" if c[3] not in ("-", "") else "-", True),
                ("최대진도", c[4] or "-", True),
                ("발생 시각", fmt_time(t), False),
                ("진앙", f"[{c[5]}, {c[6]}](https://www.google.com/maps?q={lat},{lon}&z=8)", True),
            ]
            out.append(Event(
                key=f"{t:%Y%m%d%H%M%S}", category="korea",
                title=f"🇰🇷 국내 지진 M {mag:.1f} — {c[7]}",
                url=detail or KMA_URL, color=mag_color(mag + 2), fields=fields, time=t,
                footer="기상청 국내지진 목록", image=img, version=f"{mag:.1f}",
                urgent=mag >= self.urgent_mag, magnitude=mag,
            ))
        out.sort(key=lambda e: e.time)
        return out
