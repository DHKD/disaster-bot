"""미국 NOAA 쓰나미 경보센터 전문 (PTWC: 태평양·전세계, NTWC: 북미)."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from core import Event, http_get, strip_html, unwrap

A = "{http://www.w3.org/2005/Atom}"
FEEDS = {
    "NOAA PTWC (태평양 쓰나미 경보센터)": "https://www.tsunami.gov/events/xml/PHEBAtom.xml",
    "NOAA NTWC (미국 국립 쓰나미 경보센터)": "https://www.tsunami.gov/events/xml/PAAQAtom.xml",
}
# 전문 종류 → (한글, 긴급 여부)
KINDS = [
    ("warning", "쓰나미 경보", True), ("advisory", "쓰나미 주의보", True),
    ("watch", "쓰나미 감시", True), ("threat", "쓰나미 위협 전문", True),
    ("information", "쓰나미 정보", False), ("message", "쓰나미 전문", False),
]
CALM = ("no tsunami", "not expected", "no longer", "has now passed", "final", "cancel")


class TsunamiEvent(Event):
    bulletin_url: str | None = None

    def enrich(self) -> None:
        """전문(텍스트 원문)을 받아 본문에 붙인다."""
        if not self.bulletin_url:
            return
        text = http_get(self.bulletin_url).text
        text = re.sub(r"\n{3,}", "\n\n", text.replace("\r", "")).strip()
        low = text.lower()
        if self.urgent and any(w in low for w in CALM) and "warning" not in self.title.lower():
            self.urgent, self.color = False, 0x1F6FEB
        if len(text) > 3300:
            text = text[:3300].rsplit("\n", 1)[0] + "\n… (이하 생략, 원문 링크 참고)"
        self.en_body = (self.description.replace("**", "") + "\n\n" + unwrap(text)).strip()
        self.description = (self.description + f"\n**전문**\n```\n{text}\n```").strip()


class Tsunami:
    name = "tsunami"

    def __init__(self, env):
        self.interval = int(env.get("TSUNAMI_INTERVAL", "60"))

    def fetch(self) -> list[Event]:
        out, errors = [], []
        for label, url in FEEDS.items():
            try:
                out += self.parse(label, http_get(url).content)
            except Exception as e:
                errors.append(f"{label}: {e}")
        if errors and not out:
            raise RuntimeError("; ".join(errors))
        out.sort(key=lambda e: e.time)
        return out

    def parse(self, label: str, xml_bytes: bytes) -> list[Event]:
        root = ET.fromstring(xml_bytes)
        kind_title = " ".join((root.findtext(A + "title") or "").split())
        feed_time = _dt(root.findtext(A + "updated"))
        entries = root.findall(A + "entry")
        if not entries:  # 지역 항목 없이 전문 번호만 올라오는 경우
            link = next((l.get("href", "").strip() for l in root.findall(A + "link")
                         if l.get("rel") == "related"), "")
            m = re.match(r"(https://www\.tsunami\.gov/events/\w+/[\d/]+/\w+/\d+/(\w+))/?$", link)
            if not kind_title or not feed_time:
                return []
            ev = self._event(label, kind_title, "", "", feed_time,
                             f"{root.findtext(A + 'id')}|{root.findtext(A + 'updated')}")
            if m:
                ev.bulletin_url = ev.url = f"{m.group(1)}/{m.group(2)}.txt"
            return [ev]
        out = []
        for en in entries:
            summary = en.find(A + "summary")
            body = strip_html(ET.tostring(summary, encoding="unicode")) if summary is not None else ""
            body = re.sub(r"\s*Definition:.*", "", body, flags=re.S)  # 용어 설명은 생략
            body = re.sub(r"(?m)^([A-Z][A-Za-z /]+:)", r"**\1**", body)
            t = _dt(en.findtext(A + "updated")) or feed_time
            ev = self._event(label, kind_title, (en.findtext(A + "title") or "").strip(), body, t,
                             f"{en.findtext(A + 'id')}|{en.findtext(A + 'updated')}")
            for l in en.findall(A + "link"):
                if l.get("rel") == "alternate" and l.get("href", "").endswith(".txt"):
                    ev.bulletin_url = ev.url = l.get("href")
            img = re.search(r'<[^>]*img[^>]*src="([^"]+energy[^"]+)"', ET.tostring(en, encoding="unicode"))
            if img:
                ev.image = img.group(1)
            out.append(ev)
        return out

    def _event(self, label, kind_title, place, body, t, key) -> TsunamiEvent:
        low = (kind_title + " " + body).lower()
        ko, urgent = next(((k, u) for w, k, u in KINDS if w in low), ("쓰나미 전문", False))
        if any(w in low for w in CALM):
            urgent = False
        title = f"🌊 [{ko}] {kind_title}" + (f" — {place}" if place else "")
        return TsunamiEvent(
            key=key, category="tsunami", title=title, description=body,
            color=0xC0392B if urgent else 0x1F6FEB, time=t, footer=label, urgent=urgent,
            en_title=kind_title + (f" — {place}" if place else ""), en_body=body.replace("**", ""),
        )


def _dt(s: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
