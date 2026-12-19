"""USGS 화산 통보(HANS): VAN/VONA, 정보 성명 등 (미국 관할 화산)."""
from __future__ import annotations

from datetime import datetime, timezone

from core import Event, http_get, strip_html

URL = "https://volcanoes.usgs.gov/hans-public/api/notice/getRecentNotices"
COLORS = {"GREEN": 0x2ECC71, "YELLOW": 0xF1C40F, "ORANGE": 0xE67E22, "RED": 0xC0392B}
LEVEL_KO = {"NORMAL": "정상", "ADVISORY": "주의", "WATCH": "감시", "WARNING": "경보",
            "UNASSIGNED": "미지정"}
COLOR_KO = {"GREEN": "🟢 녹색", "YELLOW": "🟡 황색", "ORANGE": "🟠 주황", "RED": "🔴 적색",
            "UNASSIGNED": "미지정"}


class HansEvent(Event):
    data_url: str | None = None

    def enrich(self) -> None:
        d = http_get(self.data_url).json()
        level = (d.get("highest_alert_level") or "").upper()
        code = (d.get("highest_color_code") or "").upper()
        text = strip_html(d.get("notice_html") or "")
        self.description = text[:1800] + (" …" if len(text) > 1800 else "")
        if level:
            self.fields.append(("화산 경보 수준", f"{LEVEL_KO.get(level, level)} ({level})", True))
        if code:
            self.fields.append(("항공 색상 코드", COLOR_KO.get(code, code), True))
            self.color = COLORS.get(code, self.color)
        self.urgent = level == "WARNING" or code == "RED"
        self.analysis_hint = level in ("WATCH", "WARNING") or code in ("ORANGE", "RED")


class UsgsVolcano:
    name = "volcano_usgs"

    def __init__(self, env):
        self.interval = int(env.get("VOLCANO_INTERVAL", "300"))
        # 일일/주간 정기 보고는 기본적으로 제외 (1로 설정 시 포함)
        self.scheduled = env.get("VOLCANO_SCHEDULED", "0") == "1"

    def fetch(self) -> list[Event]:
        rows = http_get(URL).json()
        out = [self.parse(r) for r in rows
               if self.scheduled or "scheduled" not in (r.get("notice_category") or "").lower()]
        out.sort(key=lambda e: e.time)
        return out

    def parse(self, r: dict) -> Event:
        ev = HansEvent(
            key=r["notice_identifier"], category="volcano",
            title=f"🌋 {r.get('volcanoes') or '화산'} — {r.get('notice_type_title', '')}",
            url=r.get("notice_url"), color=0xD35400,
            time=datetime.fromtimestamp(int(r["sent_unixtime"]), timezone.utc),
            fields=[("발표 기관", r.get("obs_fullname") or "-", False)],
            footer="USGS Volcano Hazards Program (HANS)",
            en_title=f"{r.get('volcanoes') or 'Volcano'} — {r.get('notice_type_title', '')}",
        )
        ev.data_url = r.get("notice_data")
        return ev
