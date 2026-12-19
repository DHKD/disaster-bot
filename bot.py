#!/usr/bin/env python3
"""전세계·국내 재난 정보 디스코드 알림 봇.

각 소스를 주기적으로 조회해 새 정보(또는 의미 있는 갱신)를 디스코드로 보낸다.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_dotenv(HERE / ".env")

from analysis import Analyzer  # noqa: E402
from core import Event  # noqa: E402
from discord_out import Discord  # noqa: E402
from sources.feeds import Gdacs, Volcano  # noqa: E402
from sources.jma import Jma  # noqa: E402
from sources.korea import KmaEarthquake, KoreaSms  # noqa: E402
from sources.space import SpaceWeather  # noqa: E402
from sources.summary import Summary  # noqa: E402
from sources.tsunami import Tsunami  # noqa: E402
from sources.volcano_usgs import UsgsVolcano  # noqa: E402
from sources.usgs import Usgs  # noqa: E402

log = logging.getLogger("bot")
ALL_SOURCES = [Usgs, Jma, Tsunami, UsgsVolcano, Volcano, Gdacs, SpaceWeather, KmaEarthquake, KoreaSms,
               Summary]
MAX_KEYS = 5000        # 소스별로 기억할 ID 수
MAX_PER_CYCLE = 15     # 한 번에 몰아서 올리는 것 방지


class State:
    def __init__(self, path: Path):
        self.path = path
        try:
            self.data: dict[str, dict[str, str]] = json.loads(path.read_text("utf-8"))
        except (FileNotFoundError, ValueError):
            self.data = {}

    def save(self) -> None:
        for name, seen in self.data.items():
            if len(seen) > MAX_KEYS:  # dict는 삽입 순서 유지 → 오래된 것부터 삭제
                for k in list(seen)[: len(seen) - MAX_KEYS]:
                    del seen[k]
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False), "utf-8")
        tmp.replace(self.path)


def run_source(src, state: State, discord: Discord, backfill: int,
               translate: bool = False, analyzer: Analyzer | None = None) -> None:
    events = src.fetch()
    first_run = src.name not in state.data
    seen = state.data.setdefault(src.name, {})
    if first_run:
        # 첫 실행: 과거 정보를 쏟아내지 않도록 최근 backfill건만 게시하고 나머지는 '본 것'으로 처리
        skip = events[: max(0, len(events) - backfill)] if backfill else events
        for ev in skip:
            seen[ev.key] = ev.version
        log.info("[%s] 첫 실행: 기존 %d건 건너뜀", src.name, len(skip))
    sent = 0
    for ev in events:
        old = seen.get(ev.key)
        if old is None:
            update = False
        elif old != ev.version and ev.significant_change(old):
            update = True
        else:
            continue
        if sent >= MAX_PER_CYCLE:
            break  # 나머지는 다음 주기에
        try:
            ev.enrich()
        except Exception as e:
            log.warning("[%s] 상세 조회 실패(요약만 게시): %s", src.name, e)
        if translate:
            try:
                ev.translate()
            except Exception as e:
                log.warning("[%s] 번역 실패(원문만 게시): %s", src.name, e)
        if not discord.send(ev, update=update):
            break  # 전송 실패 시 기록하지 않고 다음 주기에 재시도
        seen[ev.key] = ev.version
        sent += 1
        if analyzer and not update:
            analyzer.consider(ev)
        log.info("[%s] 게시%s: %s", src.name, "(갱신)" if update else "", ev.title)
    if sent or first_run:
        state.save()


class Health:
    """소스가 오래 실패하면 디스코드로 알리고, 복구되면 다시 알린다."""

    def __init__(self, after_seconds: float):
        self.after = after_seconds
        self.since: dict[str, float] = {}     # 실패가 시작된 시각
        self.alerted: set[str] = set()

    def failed(self, name: str, err: Exception, discord: Discord) -> None:
        start = self.since.setdefault(name, time.monotonic())
        if self.after > 0 and name not in self.alerted and time.monotonic() - start >= self.after:
            self.alerted.add(name)
            discord.send(Event(
                key=f"health:{name}", category="status", color=0x7F8C8D,
                title=f"⚙️ 봇 상태: '{name}' 소스가 {self.after / 60:.0f}분 넘게 응답하지 않습니다",
                description=f"이 소스의 알림이 올라오지 않고 있습니다. 계속 재시도합니다.\n`{str(err)[:300]}`"))

    def ok(self, name: str, discord: Discord) -> None:
        self.since.pop(name, None)
        if name in self.alerted:
            self.alerted.discard(name)
            discord.send(Event(key=f"health:{name}", category="status", color=0x2ECC71,
                               title=f"✅ 봇 상태: '{name}' 소스가 복구되었습니다"))


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    env = os.environ
    disabled = {s.strip().lower() for s in env.get("DISABLED_SOURCES", "").split(",")}
    sources = [cls(env) for cls in ALL_SOURCES if cls.name not in disabled]
    discord = Discord(env)
    state = State(Path(env.get("STATE_FILE", HERE / "state.json")))
    backfill = int(env.get("BACKFILL", "0"))
    translate = env.get("TRANSLATE", "1") != "0"
    analyzer = Analyzer(env)   # ANALYSIS_BACKEND=off(기본)이면 아무 일도 하지 않음
    once = "--once" in sys.argv
    # --duration N: N초 동안만 돌고 정상 종료 (GitHub Actions에서 이어 달리기용)
    deadline = None
    if "--duration" in sys.argv:
        deadline = time.monotonic() + float(sys.argv[sys.argv.index("--duration") + 1])
    log.info("시작: %s", ", ".join(f"{s.name}({s.interval}s)" for s in sources))

    next_run = {s.name: 0.0 for s in sources}
    fails = {s.name: 0 for s in sources}
    health = Health(float(env.get("HEALTH_ALERT_MINUTES", "30")) * 60)
    while True:
        for src in sources:
            if time.monotonic() < next_run[src.name]:
                continue
            try:
                run_source(src, state, discord, backfill, translate, analyzer)
                fails[src.name] = 0
                delay = src.interval
                health.ok(src.name, discord)
            except Exception as e:
                fails[src.name] += 1
                # 연속 실패 시 최대 10분까지 간격을 늘린다
                delay = min(src.interval * 2 ** min(fails[src.name], 5), 600)
                log.warning("[%s] 조회 실패(%d회): %s", src.name, fails[src.name], e)
                health.failed(src.name, e, discord)
            next_run[src.name] = time.monotonic() + delay
        if analyzer.enabled:
            analyzer.run_due(discord)
        if once or (deadline and time.monotonic() >= deadline):
            break
        time.sleep(1)
    state.save()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
