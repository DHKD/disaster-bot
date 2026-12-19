"""AI 사후 분석 (뼈대).

큰 재난이 게시되면 일정 시간 뒤 AI 모델에게 분석을 시켜 "AI 분석" 글로 이어서 올린다.
지금은 구조만 있고 AI 호출부(백엔드)는 비어 있다 — 기본값 ANALYSIS_BACKEND=off 에서는
아무 일도 하지 않는다. 구상은 docs/ai-analysis.md 참고.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path

from core import Event

log = logging.getLogger("analysis")
PROMPT_FILE = Path(__file__).resolve().parent / "analysis_prompt.md"


# ── 백엔드: 어떤 AI에게 시킬지 ────────────────────────────────────
class Backend:
    """instructions(지시문)과 material(재난 자료)을 받아 분석문(한국어)을 돌려준다."""

    def analyze(self, instructions: str, material: str) -> str:
        raise NotImplementedError


class OllamaBackend(Backend):
    """집 컴퓨터의 로컬 모델 (Ollama). TODO: 집에서 구현·시험."""

    def __init__(self, env):
        self.url = env.get("OLLAMA_URL", "http://localhost:11434")
        self.model = env.get("OLLAMA_MODEL", "")       # 설치한 모델 이름
        self.search = env.get("ANALYSIS_SEARCH", "0") == "1"   # 모델이 스스로 웹 검색

    def analyze(self, instructions: str, material: str) -> str:
        raise NotImplementedError("Ollama 연결은 아직 만들지 않았습니다 (docs/ai-analysis.md)")


class ClaudeBackend(Backend):
    """Claude API (유료, 쓴 만큼). TODO: 필요해지면 구현."""

    def __init__(self, env):
        self.model = env.get("CLAUDE_MODEL", "")
        self.max_searches = int(env.get("ANALYSIS_MAX_SEARCHES", "3"))

    def analyze(self, instructions: str, material: str) -> str:
        raise NotImplementedError("Claude API 연결은 아직 만들지 않았습니다 (docs/ai-analysis.md)")


BACKENDS = {"ollama": OllamaBackend, "claude": ClaudeBackend}


# ── 어떤 재난을, 언제 분석할지 ────────────────────────────────────
@dataclass
class Pending:
    event: Event
    due: float          # time.monotonic() 기준 분석 시각


class Analyzer:
    def __init__(self, env):
        name = env.get("ANALYSIS_BACKEND", "off").lower()
        self.backend: Backend | None = BACKENDS[name](env) if name in BACKENDS else None
        self.min_mag = float(env.get("ANALYSIS_MIN_MAGNITUDE", "6.0"))        # 해외 지진
        self.kr_min_mag = float(env.get("ANALYSIS_KR_MIN_MAGNITUDE", "3.5"))  # 국내 지진
        self.delay = float(env.get("ANALYSIS_DELAY_MINUTES", "45")) * 60      # 자료가 쌓일 시간
        self.queue: list[Pending] = []

    @property
    def enabled(self) -> bool:
        return self.backend is not None

    def wants(self, ev: Event) -> bool:
        """분석 대상인가: 큰 해외 지진, 일정 규모 이상 국내 지진, 쓰나미 경보·주의보."""
        if ev.category == "earthquake":
            return ev.magnitude is not None and ev.magnitude >= self.min_mag
        if ev.category == "korea":
            return ev.magnitude is not None and ev.magnitude >= self.kr_min_mag
        if ev.category == "tsunami":
            return ev.urgent
        return False

    def consider(self, ev: Event) -> None:
        """봇이 재난을 게시한 직후 호출. 대상이면 대기열에 넣는다."""
        if self.enabled and self.wants(ev):
            self.queue.append(Pending(ev, time.monotonic() + self.delay))
            log.info("분석 예약(%d분 뒤): %s", self.delay // 60, ev.title)

    def run_due(self, discord) -> None:
        """시간이 된 분석을 실행해 게시. 메인 루프에서 주기적으로 호출."""
        now = time.monotonic()
        due = [p for p in self.queue if p.due <= now]
        self.queue = [p for p in self.queue if p.due > now]
        for p in due:
            try:
                text = self.backend.analyze(load_instructions(), build_material(p.event))
            except Exception as e:
                log.warning("분석 실패: %s (%s)", p.event.title, e)
                continue
            discord.send(make_post(p.event, text))


# ── AI에게 줄 자료와 결과 글 ──────────────────────────────────────
def load_instructions() -> str:
    """분석 지시문. analysis_prompt.md 를 고치면 분석의 관점·문체가 바뀐다."""
    return PROMPT_FILE.read_text("utf-8")


def build_material(ev: Event) -> str:
    """봇이 이미 가진 자료를 AI가 읽을 글로 묶는다."""
    lines = [f"제목: {ev.title}"]
    if ev.time:
        lines.append(f"발생/발표 시각(UTC): {ev.time:%Y-%m-%d %H:%M:%S}")
    lines += [f"{name}: {value}" for name, value, _ in ev.fields]
    body = ev.en_body or ev.description
    if body:
        lines.append("\n[원문]\n" + body)
    if ev.url:
        lines.append(f"\n출처: {ev.url}")
    return "\n".join(lines)


def make_post(ev: Event, text: str) -> Event:
    return Event(
        key=f"analysis:{ev.key}", category=ev.category,
        title=f"🧠 [AI 분석] {ev.title}", description=text, url=ev.url, color=0x8E44AD,
        footer="AI가 작성한 분석입니다. 공식 발표가 아니며 틀릴 수 있습니다.",
    )
