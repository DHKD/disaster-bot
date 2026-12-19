"""공통 자료구조와 유틸리티."""
from __future__ import annotations

import html
import math
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import requests

KST = timezone(timedelta(hours=9))
USER_AGENT = "disaster-alert-bot/1.0"
SEOUL = (37.5665, 126.9780)

_session = requests.Session()
_session.headers["User-Agent"] = USER_AGENT


def _request(method: str, url: str, retries: int = 2, **kw) -> requests.Response:
    """일시적인 연결 오류·5xx는 짧게 재시도한다."""
    kw.setdefault("timeout", 20)
    if not isinstance(kw["timeout"], tuple):
        kw["timeout"] = (6, kw["timeout"])   # 연결은 6초 안에 안 되면 포기 (막힌 사이트가 전체를 붙잡지 않게)
    for attempt in range(retries + 1):
        try:
            r = _session.request(method, url, **kw)
            if r.status_code < 500 or attempt == retries:
                r.raise_for_status()
                return r
        except (requests.ConnectionError, requests.Timeout):
            if attempt == retries:
                raise
        time.sleep(1.5 * (attempt + 1))
    raise AssertionError("unreachable")


def http_get(url: str, **kw) -> requests.Response:
    return _request("GET", url, **kw)


@dataclass
class Event:
    """디스코드에 올릴 하나의 재난 정보."""

    key: str                      # 소스 내 고유 ID
    category: str                 # earthquake / tsunami / volcano / global / korea
    title: str
    description: str = ""
    url: str | None = None
    color: int = 0x95A5A6
    fields: list[tuple[str, str, bool]] = field(default_factory=list)
    time: datetime | None = None
    footer: str = ""
    version: str = ""             # 값이 '의미 있게' 바뀌면 갱신 게시
    urgent: bool = False          # True면 멘션(ALERT_MENTION) 포함
    image: str | None = None
    magnitude: float | None = None  # 지진 규모 (AI 분석 대상 판단용)
    analysis_hint: bool = False   # 화산 감시·경보, 우주기상 경보 등 소스가 "분석할 만함"으로 표시
    en_title: str = ""            # 영어 제목 (번역 대상). 비어 있으면 번역하지 않음
    en_body: str = ""             # 영어 본문 (번역 대상). 비어 있으면 description 사용
    ko_title: str = ""            # 번역 결과
    ko_body: str = ""

    def translate(self) -> None:
        """영어 전문을 한국어로 번역해 둔다 (원문 뒤에 이어서 게시)."""
        if not self.en_title:
            return
        ko = translate_ko(self.en_title + "\n" + (self.en_body or self.description))
        self.ko_title, _, self.ko_body = ko.partition("\n")

    def to_translation_embed(self) -> dict | None:
        if not self.ko_title:
            return None
        e: dict = {"title": f"🇰🇷 [번역] {self.ko_title.strip()}"[:256], "color": self.color,
                   "footer": {"text": "자동 번역(Google) · 부정확할 수 있으니 원문을 우선하세요"}}
        if self.ko_body.strip():
            e["description"] = self.ko_body.strip()[:4000]
        if self.url:
            e["url"] = self.url
        return e

    def significant_change(self, old_version: str) -> bool:
        return False

    def enrich(self) -> None:
        """게시 직전에만 호출: 전문 본문 등 추가 조회가 필요한 내용을 채운다."""

    def to_embed(self, update: bool = False) -> dict:
        title = ("🔄 [갱신] " if update else "") + self.title
        e: dict = {"title": title[:256], "color": self.color}
        if self.description:
            e["description"] = self.description[:4000]
        if self.url:
            e["url"] = self.url
        if self.fields:
            e["fields"] = [
                {"name": n[:256], "value": (v or "-")[:1024], "inline": i}
                for n, v, i in self.fields[:25]
            ]
        if self.time:
            e["timestamp"] = self.time.astimezone(timezone.utc).isoformat()
        if self.footer:
            e["footer"] = {"text": self.footer[:2048]}
        if self.image:
            e["image"] = {"url": self.image}
        return e


def fmt_time(dt: datetime) -> str:
    """KST와 UTC를 함께 표기."""
    k = dt.astimezone(KST)
    u = dt.astimezone(timezone.utc)
    return f"{k:%Y-%m-%d %H:%M:%S} KST\n{u:%Y-%m-%d %H:%M:%S} UTC"


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 6371.0 * 2 * math.asin(math.sqrt(a))


def strip_html(s: str) -> str:
    s = re.sub(r"(?i)<(?:\w+:)?br\s*/?>|</(?:\w+:)?(?:p|div|li|tr)>", "\n", s or "")
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s).replace("\xa0", " ")
    s = re.sub(r"[ \t]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n", s).strip()


def mag_color(mag: float) -> int:
    if mag >= 7:
        return 0x8E0000
    if mag >= 6:
        return 0xE74C3C
    if mag >= 5:
        return 0xE67E22
    return 0xF1C40F


_translate_paused_until = 0.0


def unwrap(text: str) -> str:
    """고정폭으로 줄바꿈된 전문을 문단 단위로 이어 붙인다 (번역 품질용)."""
    out: list[str] = []
    for line in text.replace("\r", "").split("\n"):
        st = line.strip()
        new_block = (not st or st.startswith(("*", "-", "$$", "...")) or not out or not out[-1]
                     or out[-1].startswith(("---", "...", "$$")) or out[-1].endswith(":"))
        if new_block:
            out.append(st)
        else:
            out[-1] += " " + st
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def translate_ko(text: str, sl: str = "en") -> str:
    """영어(또는 sl로 지정한 언어) → 한국어 (키가 필요 없는 구글 번역 엔드포인트). 실패 시 예외."""
    chunks, cur = [], ""
    for line in text.split("\n"):
        while len(line) > 1200:  # 아주 긴 문단은 문장 경계에서 자른다
            cut = line.rfind(". ", 0, 1200) + 1 or 1200
            chunks.append(cur + line[:cut]) if cur else chunks.append(line[:cut])
            cur, line = "", line[cut:].lstrip()
        if len(cur) + len(line) > 1200 and cur:
            chunks.append(cur.rstrip("\n"))
            cur = ""
        cur += line + "\n"
    if cur.strip():
        chunks.append(cur.rstrip("\n"))
    global _translate_paused_until
    if time.monotonic() < _translate_paused_until:
        raise RuntimeError("번역 일시 중지 중 (직전 실패)")
    out = []
    try:
        for c in chunks:
            if not c.strip():
                out.append(c)
                continue
            r = http_get("https://translate.googleapis.com/translate_a/single", retries=0,
                         allow_redirects=False, timeout=10,
                         params={"client": "gtx", "sl": sl, "tl": "ko", "dt": "t", "q": c})
            if r.status_code != 200:   # 차단되면 확인 페이지로 돌려보낸다
                raise RuntimeError(f"번역 서비스 응답 {r.status_code}")
            out.append("".join(seg[0] for seg in r.json()[0] if seg and seg[0]))
    except Exception:
        # 번역이 막히면 10분간 시도하지 않는다 (알림이 번역 때문에 늦어지지 않게)
        _translate_paused_until = time.monotonic() + 600
        raise
    return "\n".join(out)
