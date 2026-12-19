"""NOAA 우주기상예보센터(SWPC) 경보: 지자기 폭풍(G), 태양 복사 폭풍(S), 전파 두절(R)."""
from __future__ import annotations

import re
from datetime import datetime, timezone

from core import Event, http_get

URL = "https://services.swpc.noaa.gov/products/alerts.json"
# 등급 글자 → (이름, 한국에 미칠 수 있는 영향)
SCALES = {
    "G": ("지자기 폭풍", "전력망·위성 운영에 영향, GPS 오차 증가. G4 이상이면 한국에서도 오로라 가능성."),
    "S": ("태양 복사 폭풍", "극항로 항공기의 통신·피폭, 위성 장애. 지상에는 직접 영향이 거의 없음."),
    "R": ("전파 두절", "태양을 향한 낮 지역에서 단파(HF) 통신 두절·항법 신호 저하. 한국이 낮일 때 영향."),
}
LEVELS = {1: "약함", 2: "보통", 3: "강함", 4: "심함", 5: "극심"}
COLORS = {1: 0xF1C40F, 2: 0xF1C40F, 3: 0xE67E22, 4: 0xE74C3C, 5: 0x8E0000}
# 전문 종류 → 한글. WATCH 는 며칠 앞 예측, WARNING 은 곧 예상, ALERT 는 기준 도달(관측), SUMMARY 는 사후 정리
KINDS = [("CANCEL", "해제"), ("EXTENDED WARNING", "경보 연장"), ("WATCH", "예고"),
         ("WARNING", "경보"), ("ALERT", "발생"), ("SUMMARY", "요약")]


class SpaceWeather:
    name = "space"

    def __init__(self, env):
        self.interval = int(env.get("SPACE_INTERVAL", "300"))
        self.min_scale = int(env.get("SPACE_MIN_SCALE", "3"))            # 이 등급부터 게시
        self.analysis_scale = int(env.get("SPACE_ANALYSIS_SCALE", "4"))  # 이 등급부터 AI 분석 대상
        self.urgent_scale = int(env.get("SPACE_URGENT_SCALE", "5"))      # 이 등급부터 멘션

    def fetch(self) -> list[Event]:
        out = [e for e in (self.parse(r) for r in http_get(URL).json()) if e]
        out.sort(key=lambda e: e.time)
        return out

    def parse(self, row: dict) -> Event | None:
        """등급(R·S·G)이 붙은 전문만, 기준 등급 이상일 때 알림으로 만든다."""
        msg = (row.get("message") or "").replace("\r", "")
        code = re.search(r"Message Code: (\w+)", msg)
        serial = re.search(r"Serial Number: (\d+)", msg)
        head = re.search(r"(?m)^((?:CANCEL |EXTENDED )?(?:WATCH|WARNING|ALERT|SUMMARY): .+?)\s*$", msg)
        if not (code and serial and head):
            return None
        headline = head.group(1)
        found = re.findall(r"NOAA Scale: ([RSG])(\d)", msg, flags=re.I)
        found += re.findall(r"Category ([RSG])(\d)", headline)
        if not found:
            return None        # K 지수 4, 전자 플럭스, 전파 방출 등 등급 없는 전문
        letter, level = max(((l.upper(), int(n)) for l, n in found), key=lambda x: x[1])
        if level < self.min_scale:
            return None
        kind = next(ko for word, ko in KINDS if headline.startswith(word))
        cancel = kind == "해제"
        name, impact = SCALES[letter]
        try:
            t = datetime.strptime(row["issue_datetime"][:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            t = datetime.now(timezone.utc)
        body = msg.split("\n\n", 1)[-1].strip()
        if len(body) > 1500:
            body = body[:1500].rsplit("\n", 1)[0] + "\n…"
        return Event(
            key=f"{code.group(1)}-{serial.group(1)}", category="space",
            title=f"☀️ [우주기상 {kind}] {name} {letter}{level} ({LEVELS.get(level, '?')})",
            description=f"```\n{body}\n```", url="https://www.swpc.noaa.gov/",
            color=0x7F8C8D if cancel else COLORS.get(level, 0xE67E22), time=t,
            fields=[("등급", f"**{letter}{level}** — {name}, 5단계 중 {level}단계", True),
                    ("한국 영향", impact, False)],
            footer="NOAA 우주기상예보센터 (SWPC)",
            urgent=not cancel and level >= self.urgent_scale,
            analysis_hint=not cancel and level >= self.analysis_scale,
            en_title=headline, en_body=body,
        )
