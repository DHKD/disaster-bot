"""디스코드 전송 (웹훅 또는 봇 토큰 + 채널 ID)."""
from __future__ import annotations

import logging
import os
import time

import requests

from core import USER_AGENT, Event

log = logging.getLogger("discord")
API = "https://discord.com/api/v10"


class Discord:
    def __init__(self, env=os.environ):
        self.env = env
        self.token = env.get("DISCORD_BOT_TOKEN", "").strip()
        self.mention = env.get("ALERT_MENTION", "").strip()
        self.dry_run = env.get("DRY_RUN", "") == "1"
        if not self.dry_run and not self._target("default"):
            raise SystemExit(
                "DISCORD_WEBHOOK_URL 또는 DISCORD_BOT_TOKEN + DISCORD_CHANNEL_ID 를 설정하세요 "
                "(.env.example 참고)."
            )

    def _target(self, category: str):
        """카테고리별 대상 → (url, headers). 카테고리 전용 설정이 없으면 기본값."""
        suffix = "_" + category.upper()
        hook = (self.env.get("DISCORD_WEBHOOK_URL" + suffix)
                or self.env.get("DISCORD_WEBHOOK_URL", "")).strip()
        chan = (self.env.get("DISCORD_CHANNEL_ID" + suffix)
                or self.env.get("DISCORD_CHANNEL_ID", "")).strip()
        if self.token and chan:
            return (f"{API}/channels/{chan}/messages",
                    {"Authorization": f"Bot {self.token}"})
        if hook:
            return hook + ("&" if "?" in hook else "?") + "wait=true", {}
        return None

    def send(self, ev: Event, update: bool = False) -> bool:
        ok = self._post(ev, {"embeds": [ev.to_embed(update)]})
        tr = ev.to_translation_embed()
        if ok and tr:  # 번역은 원문 바로 뒤에 별도 메시지로 (임베드 길이 제한 때문)
            self._post(ev, {"embeds": [tr]}, mention=False)
        return ok

    def _post(self, ev: Event, payload: dict, mention: bool = True) -> bool:
        if mention and ev.urgent and self.mention:
            payload["content"] = self.mention
            payload["allowed_mentions"] = {"parse": ["everyone", "roles", "users"]}
        if self.dry_run:
            e = payload["embeds"][0]
            print(f"\n--- [{ev.category}] {e['title']}\n{e.get('description', '')}")
            for f in e.get("fields", []):
                print(f"  {f['name']}: {f['value']!r}")
            if e.get("footer", {}).get("text", "").startswith("자동 번역"):
                print("  (번역 메시지)")
            return True
        url, headers = self._target(ev.category)
        headers = {**headers, "User-Agent": USER_AGENT}
        for attempt in range(5):
            try:
                r = requests.post(url, json=payload, headers=headers, timeout=20)
            except requests.RequestException as e:
                log.warning("전송 실패(%s), 재시도", e)
                time.sleep(2 + attempt * 2)
                continue
            if r.status_code == 429:
                try:
                    wait = float(r.json().get("retry_after", 2))
                except ValueError:
                    wait = 2.0
                time.sleep(min(wait, 30) + 0.2)
                continue
            if r.status_code >= 500:
                time.sleep(2 + attempt * 2)
                continue
            if r.status_code >= 400:
                log.error("디스코드 오류 %s: %s", r.status_code, r.text[:300])
                return False
            time.sleep(0.4)  # 연속 전송 시 속도 제한 완화
            return True
        return False
