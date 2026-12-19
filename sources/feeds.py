"""RSS/Atom 기반 소스: 전세계 화산 주간 보고, GDACS."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from core import Event, http_get, strip_html


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _parse_date(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip()
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            d = parsedate_to_datetime(s)
        except (TypeError, ValueError):
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def parse_feed(xml_bytes: bytes) -> list[dict]:
    """RSS 2.0 / Atom 항목을 {태그: 값} dict 목록으로 변환 (오래된 것 → 최신 순)."""
    root = ET.fromstring(xml_bytes)
    items = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        d: dict = {}
        for c in el:
            name = _local(c.tag)
            if name == "link":
                href = c.get("href") or (c.text or "").strip()
                # Atom은 link가 여러 개일 수 있음: alternate(또는 rel 없음) 우선
                if href and ("link" not in d or c.get("rel") in (None, "alternate")):
                    d["link"] = href
            elif name not in d:
                d[name] = (c.text or "").strip()
                if len(c):  # xhtml 등 중첩 본문은 마크업째 보존
                    d[name] = ET.tostring(c, encoding="unicode")
        d["_id"] = d.get("guid") or d.get("id") or d.get("link") or d.get("title", "")
        d["_time"] = _parse_date(d.get("updated") or d.get("pubdate")
                                 or d.get("published") or d.get("date"))
        d["_body"] = strip_html(d.get("summary") or d.get("description") or d.get("content") or "")
        items.append(d)
    items.sort(key=lambda d: d["_time"] or datetime.min.replace(tzinfo=timezone.utc))
    return items


class FeedSource:
    """단순 피드 → 임베드. 하위 클래스에서 make()를 바꿔 꾸민다."""

    name = "feed"
    category = "global"
    urls: dict[str, str] = {}
    interval = 300
    emoji = "📢"
    color = 0x3498DB

    def fetch(self) -> list[Event]:
        out, errors = [], []
        for label, url in self.urls.items():
            try:
                items = parse_feed(http_get(url).content)
            except Exception as e:  # 한 피드가 죽어도 나머지는 계속
                errors.append(f"{label}: {e}")
                continue
            for it in items:
                ev = self.make(label, it)
                if ev:
                    out.append(ev)
        if errors and not out:
            raise RuntimeError("; ".join(errors))
        return out

    def make(self, label: str, it: dict) -> Event | None:
        return Event(
            key=it["_id"], category=self.category,
            title=f"{self.emoji} {it.get('title', '(제목 없음)')}",
            description=it["_body"][:1500], url=it.get("link") or None,
            color=self.color, time=it["_time"], footer=label,
            en_title=it.get("title", ""),
        )


class Volcano(FeedSource):
    """화산: 스미스소니언 GVP / USGS 주간 전세계 화산활동 보고."""

    name = "volcano"
    category = "volcano"
    emoji = "🌋"
    color = 0xD35400
    urls = {
        "Smithsonian / USGS 주간 화산활동 보고": "https://volcano.si.edu/news/WeeklyVolcanoRSS.xml",
    }

    def __init__(self, env):
        self.interval = int(env.get("VOLCANO_INTERVAL", "600"))


GDACS_TYPES = {
    "EQ": ("🌍", "지진"), "TS": ("🌊", "쓰나미"), "VO": ("🌋", "화산"),
    "TC": ("🌀", "열대저기압(태풍)"), "FL": ("🌧️", "홍수"),
    "WF": ("🔥", "산불"), "DR": ("🏜️", "가뭄"),
}
GDACS_LEVEL = {"green": (1, "🟢 녹색", 0x2ECC71), "orange": (2, "🟠 주황", 0xE67E22),
               "red": (3, "🔴 적색", 0xC0392B)}


class GdacsEvent(Event):
    def significant_change(self, old: str) -> bool:
        """경보 등급이 올라가면 갱신 게시."""
        rank = lambda v: GDACS_LEVEL.get(v, (0,))[0]
        return rank(self.version) > rank(old)


class Gdacs(FeedSource):
    """UN/EU GDACS 전세계 재난 경보 (쓰나미·화산·태풍·홍수·산불 등)."""

    name = "gdacs"
    category = "global"
    urls = {"GDACS": "https://www.gdacs.org/xml/rss.xml"}

    def __init__(self, env):
        self.interval = int(env.get("GDACS_INTERVAL", "300"))
        self.types = {t.strip().upper() for t in
                      env.get("GDACS_TYPES", "TS,VO,TC,FL,WF").split(",") if t.strip()}
        self.min_level = GDACS_LEVEL.get(env.get("GDACS_MIN_LEVEL", "orange").lower(), (2,))[0]
        # 쓰나미·화산은 등급과 무관하게 항상 게시
        self.always = {"TS", "VO"}

    def make(self, label, it):
        typ = it.get("eventtype", "").upper()
        level = it.get("alertlevel", "").lower()
        rank, level_ko, color = GDACS_LEVEL.get(level, (0, level or "-", 0x95A5A6))
        if typ not in self.types or (rank < self.min_level and typ not in self.always):
            return None
        emoji, typ_ko = GDACS_TYPES.get(typ, ("📢", typ))
        fields = [("종류", typ_ko, True), ("경보 등급", level_ko, True)]
        if it.get("country"):
            fields.append(("국가", it["country"], True))
        if it.get("severity"):
            fields.append(("세기", it["severity"], False))
        if it.get("population"):
            fields.append(("영향 인구", it["population"], False))
        return GdacsEvent(
            key=f"{typ}{it.get('eventid') or it['_id']}", category=self.category,
            title=f"{emoji} [{typ_ko}] {it.get('title', '')}",
            description=it["_body"][:1000], url=it.get("link") or None, color=color,
            fields=fields, time=_parse_date(it.get("fromdate")) or it["_time"],
            footer="GDACS (Global Disaster Alert and Coordination System)",
            version=level, urgent=rank >= 3, en_title=it.get("title", ""),
            analysis_hint=typ == "VO" and rank >= 2,
        )
