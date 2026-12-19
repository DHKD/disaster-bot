"""AI 사후 분석.

큰 재난이 게시되면 일정 시간 뒤 AI 모델에게 분석을 시켜 "AI 분석" 글로 이어서 올린다.
기본값 ANALYSIS_BACKEND=off 에서는 아무 일도 하지 않는다. ollama 로 두면 집 컴퓨터의 로컬
모델이 분석한다 (Claude API 쪽은 아직 비어 있음). 구상은 docs/ai-analysis.md 참고.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests

from core import Event, http_get, strip_html

log = logging.getLogger("analysis")
PROMPT_FILE = Path(__file__).resolve().parent / "analysis_prompt.md"


# ── 백엔드: 어떤 AI에게 시킬지 ────────────────────────────────────
class Backend:
    """instructions(지시문)과 material(재난 자료)을 받아 분석문(한국어)을 돌려준다."""

    def analyze(self, instructions: str, material: str) -> str:
        raise NotImplementedError


class OllamaBackend(Backend):
    """집 컴퓨터의 로컬 모델 (Ollama). 스트리밍 없이 /api/chat 을 호출한다."""

    def __init__(self, env):
        self.url = env.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")
        self.model = env.get("OLLAMA_MODEL", "")       # 설치한 모델 이름 (ollama list)
        self.timeout = float(env.get("OLLAMA_TIMEOUT", "600"))    # 응답 한 번을 기다릴 시간(초)
        self.num_ctx = int(env.get("OLLAMA_NUM_CTX", "16384"))    # 모델이 한 번에 읽는 길이(토큰)
        self.use_tools = env.get("ANALYSIS_TOOLS", "1") != "0"    # 모델이 스스로 공공 자료를 받아 옴
        self.max_tool_calls = int(env.get("ANALYSIS_MAX_TOOL_CALLS", "8"))
        self.search = env.get("ANALYSIS_SEARCH", "0") == "1"   # 일반 웹 검색 (예정)

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> dict:
        """모델을 한 번 호출해 응답 메시지를 돌려준다."""
        if not self.model:
            raise RuntimeError("OLLAMA_MODEL 이 비어 있습니다 (.env 에 설치한 모델 이름을 넣으세요)")
        payload = {"model": self.model, "messages": messages, "stream": False,
                   "options": {"num_ctx": self.num_ctx, "temperature": 0.3}}
        if tools:
            payload["tools"] = tools
        try:
            r = requests.post(f"{self.url}/api/chat", json=payload, timeout=(6, self.timeout))
        except requests.ConnectionError as e:
            raise RuntimeError(f"Ollama 에 연결할 수 없습니다 ({self.url}) — 실행 중인지 확인하세요") from e
        if r.status_code >= 400:
            if tools and "does not support tools" in r.text:
                raise ToolsUnsupported(r.text[:200])
            raise RuntimeError(f"Ollama 오류 {r.status_code}: {r.text[:300]}")
        return r.json().get("message") or {}

    def analyze(self, instructions: str, material: str) -> str:
        messages = [{"role": "system", "content": instructions},
                    {"role": "user", "content": material}]
        tools = ollama_tools() if self.use_tools else None
        calls, sources = 0, []
        while True:
            try:
                msg = self.chat(messages, tools)
            except ToolsUnsupported:
                log.warning("모델 %s 은 도구 호출을 지원하지 않습니다. 가진 자료만으로 분석합니다.", self.model)
                self.use_tools, tools = False, None
                continue
            requested = msg.get("tool_calls") or []
            if not requested or tools is None:
                break
            messages.append(msg)
            for call in requested:
                fn = call.get("function") or {}
                name, args = fn.get("name", ""), fn.get("arguments") or {}
                if calls >= self.max_tool_calls:
                    result = "도구 호출 횟수 상한에 도달했습니다. 지금까지 받은 자료만으로 보고를 작성하세요."
                else:
                    calls += 1
                    result = call_tool(name, args)
                    sources += [u for u in SOURCE_RE.findall(result) if u not in sources]
                    log.info("도구 호출 %d/%d: %s %s → %d자", calls, self.max_tool_calls, name, args,
                             len(result))
                messages.append({"role": "tool", "tool_name": name, "content": result})
            if calls >= self.max_tool_calls:
                tools = None      # 다음 응답은 도구 없이 — 보고를 쓰게 한다
        text = clean_answer(msg.get("content") or "")
        if not text:
            raise RuntimeError("모델이 빈 답을 돌려주었습니다")
        missing = [u for u in sources if u not in text]
        if missing:     # 모델이 빠뜨린 출처는 봇이 붙인다
            text += "\n\n참고 자료: " + " · ".join(f"[{i}]({u})" for i, u in enumerate(missing, 1))
        return text


class ToolsUnsupported(RuntimeError):
    """설치한 모델이 도구 호출을 지원하지 않음."""


SOURCE_RE = re.compile(r"(?m)^출처: (https://\S+)$")


def clean_answer(text: str) -> str:
    """모델이 답 앞에 붙이는 생각 과정(<think>…</think>)을 떼어 낸다."""
    text = re.sub(r"(?s)<think>.*?</think>", "", text)
    return text.split("</think>")[-1].strip()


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
        self.min_mag = float(env.get("ANALYSIS_MIN_MAGNITUDE", "5.0"))        # 해외 지진
        self.kr_min_mag = float(env.get("ANALYSIS_KR_MIN_MAGNITUDE", "3.0"))  # 국내 지진
        self.delay = float(env.get("ANALYSIS_DELAY_MINUTES", "45")) * 60      # 자료가 쌓일 시간
        self.queue: list[Pending] = []
        self.worker: threading.Thread | None = None

    @property
    def enabled(self) -> bool:
        return self.backend is not None

    def wants(self, ev: Event) -> bool:
        """분석 대상인가: 해외 지진 M5+, 국내 지진 M3+, 쓰나미 경보·주의보·감시,
        화산 감시·경보, 우주기상(태양 활동) 경보."""
        if ev.category == "earthquake":
            return ev.magnitude is not None and ev.magnitude >= self.min_mag
        if ev.category == "korea":
            return ev.magnitude is not None and ev.magnitude >= self.kr_min_mag
        if ev.category == "tsunami":
            return ev.urgent
        if ev.category in ("volcano", "global", "space"):   # space: 우주기상 소스(예정)
            return ev.analysis_hint
        return False

    def consider(self, ev: Event) -> None:
        """봇이 재난을 게시한 직후 호출. 대상이면 대기열에 넣는다."""
        if self.enabled and self.wants(ev):
            self.queue.append(Pending(ev, time.monotonic() + self.delay))
            log.info("분석 예약(%d분 뒤): %s", self.delay // 60, ev.title)

    def run_due(self, discord) -> None:
        """시간이 된 분석을 실행해 게시. 메인 루프에서 주기적으로 호출.

        모델이 답하는 데 몇 분씩 걸리므로 따로 돌린다 (그동안에도 재난 알림은 계속 올라가야 함).
        그래픽카드가 하나라 분석은 한 번에 하나씩만 한다.
        """
        if self.worker and self.worker.is_alive():
            return
        now = time.monotonic()
        due = [p for p in self.queue if p.due <= now]
        if not due:
            return
        self.queue = [p for p in self.queue if p.due > now]
        self.worker = threading.Thread(target=self._run, args=(due, discord), daemon=True)
        self.worker.start()

    def _run(self, due: list[Pending], discord) -> None:
        for p in due:
            start = time.monotonic()
            try:
                text = self.backend.analyze(load_instructions(), build_material(p.event))
            except Exception as e:
                log.warning("분석 실패: %s (%s)", p.event.title, e)
                continue
            log.info("분석 완료(%.0f초): %s", time.monotonic() - start, p.event.title)
            discord.send(make_post(p.event, text))

    def wait(self) -> None:
        """돌고 있는 분석이 끝날 때까지 기다린다 (시험용)."""
        if self.worker:
            self.worker.join()


# ── AI가 스스로 자료를 받아 오는 도구 ────────────────────────────
# 모델에게 아래 도구 목록을 주면, 모델이 필요한 것을 골라 호출하고 봇이 대신 실행해 결과를
# 돌려준다. 접속은 ALLOWED_HOSTS 의 공공 자료 사이트로만 제한한다.
ALLOWED_HOSTS = {
    "earthquake.usgs.gov",        # 지진 상세·과거 지진 검색
    "www.tsunami.gov",            # 쓰나미 전문
    "volcanoes.usgs.gov",         # 화산 통보
    "volcano.si.edu",             # 전세계 화산 주간 보고
    "www.gdacs.org",              # 전세계 재난 영향 추정
    "services.swpc.noaa.gov",     # 우주기상 (태양 플레어, CME, 지자기 폭풍)
    "www.weather.go.kr",          # 기상청
}
MAX_TOOL_TEXT = 4000      # 도구 결과 하나의 최대 길이(자) — 모델이 읽을 수 있는 양에 맞춤
# parameters: 이름 → (자료형, 설명, 필수 여부)
TOOLS = [
    {"name": "usgs_event_detail",
     "description": "USGS 지진 ID로 상세 자료(진원 기구, 지구조 요약, 진도 분포, 피해 추정, 여진 예측)를 받는다.",
     "parameters": {"event_id": ("string", "USGS 지진 ID (예: us7000abcd)", True)}},
    {"name": "usgs_search_earthquakes",
     "description": "지역·기간·규모 조건으로 지진을 검색한다 (같은 지역의 과거 사례, 여진 현황). "
                    "기간을 주지 않으면 최근 30일. 규모가 큰 순서로 최대 20건.",
     "parameters": {"latitude": ("number", "중심 위도", True),
                    "longitude": ("number", "중심 경도", True),
                    "radius_km": ("number", "반경(km). 기본 300", False),
                    "start": ("string", "시작일 (YYYY-MM-DD)", False),
                    "end": ("string", "종료일 (YYYY-MM-DD)", False),
                    "min_magnitude": ("number", "최소 규모. 기본 5.0", False)}},
    {"name": "tsunami_bulletins",
     "description": "NOAA 쓰나미 경보센터(PTWC, NTWC)의 현재 전문을 받는다.", "parameters": {}},
    {"name": "volcano_notices",
     "description": "USGS 화산 통보와 현재 경보 수준이 높은 화산 목록을 받는다.", "parameters": {}},
    {"name": "space_weather",
     "description": "NOAA 우주기상예보센터의 경보, 현재 등급(R·S·G), 지자기 폭풍(Kp) 현황을 받는다.",
     "parameters": {}},
    {"name": "fetch_url",
     "description": "공공 기관 사이트의 주소를 직접 읽는다 (위 도구로 안 되는 자료용). 허용된 사이트: "
                    + ", ".join(sorted(ALLOWED_HOSTS)),
     "parameters": {"url": ("string", "읽을 주소 (https://…)", True)}},
]


def ollama_tools() -> list[dict]:
    """TOOLS 를 Ollama 채팅 API 의 도구 형식으로 바꾼다."""
    return [{"type": "function", "function": {
        "name": t["name"], "description": t["description"],
        "parameters": {"type": "object",
                       "properties": {k: {"type": typ, "description": desc}
                                      for k, (typ, desc, _) in t["parameters"].items()},
                       "required": [k for k, (_, _, req) in t["parameters"].items() if req]}}}
        for t in TOOLS]


def call_tool(name: str, arguments) -> str:
    """run_tool 을 부르되, 실패해도 모델에게 돌려줄 글로 바꾼다 (분석은 계속되어야 함)."""
    try:
        if isinstance(arguments, str):
            arguments = json.loads(arguments or "{}")
        return _clip(run_tool(name, arguments or {}))
    except Exception as e:
        return f"도구 {name} 실행 실패: {str(e)[:300]}"


def run_tool(name: str, arguments: dict) -> str:
    """모델이 요청한 도구를 실행해 결과 글을 돌려준다. 글 끝의 "출처: 주소" 는 분석문에 붙는다."""
    fn = _TOOL_FUNCS.get(name)
    if fn is None:
        raise ValueError(f"없는 도구입니다. 쓸 수 있는 도구: {', '.join(_TOOL_FUNCS)}")
    known = next(t for t in TOOLS if t["name"] == name)["parameters"]
    args = {k: v for k, v in arguments.items() if k in known and v not in (None, "")}
    missing = [k for k, (_, _, req) in known.items() if req and k not in args]
    if missing:
        raise ValueError(f"필요한 값이 없습니다: {', '.join(missing)}")
    return fn(**args)


def _clip(text: str, limit: int = MAX_TOOL_TEXT) -> str:
    """길면 자르되, 끝의 출처 줄은 남긴다."""
    if len(text) <= limit:
        return text
    tail = "\n".join("출처: " + u for u in SOURCE_RE.findall(text))
    return text[: limit - len(tail) - 20].rstrip() + "\n… (이하 생략)\n" + tail


def fetch_allowed(url: str, **kw) -> requests.Response:
    """ALLOWED_HOSTS 의 https 주소만 받는다. 다른 곳으로 넘기는 주소(리다이렉트)도 같은 검사를 거친다."""
    params = kw.pop("params", None)
    for _ in range(4):
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS or parts.port not in (None, 443):
            raise ValueError(f"허용되지 않은 주소입니다: {url[:200]} "
                             f"(허용: {', '.join(sorted(ALLOWED_HOSTS))})")
        r = http_get(url, params=params, allow_redirects=False, **kw)
        if r.status_code not in (301, 302, 303, 307, 308):
            return r
        url, params = urljoin(url, r.headers.get("Location", "")), None
    raise ValueError("주소가 계속 다른 곳으로 넘어갑니다")


USGS_QUERY = "https://earthquake.usgs.gov/fdsnws/event/1/query"
USGS_COUNT = "https://earthquake.usgs.gov/fdsnws/event/1/count"


def _product(products: dict, kind: str) -> dict:
    return (products.get(kind) or [{}])[0]


def _content_json(product: dict, name: str):
    """지진 상세에 딸린 파일(JSON)을 받는다. 없거나 실패하면 None."""
    contents = product.get("contents")
    url = contents.get(name, {}).get("url") if isinstance(contents, dict) else None
    if not url:
        return None
    try:
        return fetch_allowed(url).json()
    except Exception:
        return None


def _utc(ms) -> str:
    return f"{datetime.fromtimestamp(ms / 1000, timezone.utc):%Y-%m-%d %H:%M} UTC"


def tool_usgs_event_detail(event_id: str) -> str:
    event_id = str(event_id).strip()
    if not re.fullmatch(r"[A-Za-z0-9_]{4,30}", event_id):
        raise ValueError("USGS 지진 ID 형식이 아닙니다 (예: us7000abcd)")
    d = fetch_allowed(USGS_QUERY, params={"format": "geojson", "eventid": event_id}).json()
    p, prods = d["properties"], d["properties"].get("products") or {}
    lon, lat, depth = (d["geometry"]["coordinates"] + [None] * 3)[:3]
    out = [f"{p.get('title')} (ID {d.get('id')})",
           f"발생: {_utc(p['time'])} · 위치: 위도 {lat}, 경도 {lon} · 깊이: {depth} km",
           f"규모: {p.get('mag')} ({p.get('magType')}) · 분석 상태: {p.get('status')}"
           f" · 쓰나미 관련 정보 발표: {'있음' if p.get('tsunami') else '없음'}"]
    shaking = [f"PAGER 등급 {p['alert']}" if p.get("alert") else "",
               f"추정 최대 진도(MMI) {p['mmi']}" if p.get("mmi") else "",
               f"유감 신고 {p['felt']}건(신고 기준 최대 진도 {p.get('cdi')})" if p.get("felt") else ""]
    if any(shaking):
        out.append("흔들림: " + " · ".join(x for x in shaking if x))

    mt = _product(prods, "moment-tensor").get("properties") or _product(
        prods, "focal-mechanism").get("properties")
    if mt:
        planes = [f"단층면 {i}: 주향 {mt.get(f'nodal-plane-{i}-strike')}°, 경사 "
                  f"{mt.get(f'nodal-plane-{i}-dip')}°, 미끄럼각(rake) {mt.get(f'nodal-plane-{i}-rake')}°"
                  for i in (1, 2) if mt.get(f"nodal-plane-{i}-strike")]
        extra = [f"지진 모멘트 {mt['scalar-moment']} N·m" if mt.get("scalar-moment") else "",
                 f"모멘트 텐서 깊이 {mt['derived-depth']} km" if mt.get("derived-depth") else "",
                 f"쌍우력 비율 {mt['percent-double-couple']}" if mt.get("percent-double-couple") else ""]
        out.append("\n[진원 기구]\n" + "\n".join(planes + [" · ".join(x for x in extra if x)]))

    text = _product(prods, "general-text").get("contents")
    text = strip_html((text.get("") or {}).get("bytes", "")) if isinstance(text, dict) else ""
    if text:
        out.append("\n[USGS 지구조 요약]\n" + text[:1800] + (" …" if len(text) > 1800 else ""))

    pager = _product(prods, "losspager")
    comments = _content_json(pager, "json/comments.json") if pager else None
    if comments:
        out.append("\n[PAGER 피해 추정]\n" + "\n".join(
            str(comments[k]) for k in ("impact1", "impact2", "struct_comment", "historical_comment",
                                       "secondary_comment") if comments.get(k)))
    exposure = _content_json(pager, "json/exposures.json") if pager else None
    try:
        pop = exposure["population_exposure"]
        rows = [f"진도 {m}: {int(n):,}명" for m, n in zip(pop["mmi"], pop["aggregated_exposure"]) if n]
        if rows:
            out.append("진도별 노출 인구(추정): " + ", ".join(rows))
    except (KeyError, TypeError, ValueError):
        pass

    gf = _product(prods, "ground-failure").get("properties")
    if gf:
        out.append(f"\n[지반 재해 추정] 산사태 {gf.get('landslide-alert', '?')} · "
                   f"액상화 {gf.get('liquefaction-alert', '?')} (green 낮음 … red 높음)")

    forecast = _content_json(_product(prods, "oaf"), "forecast.json")
    try:
        rows = []
        for period in forecast["forecast"]:
            bins = [f"M{b['magnitude']:.0f}+ {b['probability'] * 100:.0f}%"
                    f"(예상 {b['p95minimum']}~{b['p95maximum']}회)" for b in period["bins"]]
            rows.append(f"{period['label']} 이내: " + ", ".join(bins))
        if rows:
            out.append("\n[USGS 여진 예측 — 발생 확률]\n" + "\n".join(rows))
    except (KeyError, TypeError, ValueError):
        pass

    for link in prods.get("impact-link") or []:
        lp = link.get("properties") or {}
        if lp.get("url"):
            out.append(f"\n관련 전문: {lp.get('text', '')} {lp['url']}")
    return "\n".join(out) + f"\n출처: {p.get('url')}"


def tool_usgs_search_earthquakes(latitude, longitude, radius_km=300, start=None, end=None,
                                 min_magnitude=5.0) -> str:
    q = {"latitude": float(latitude), "longitude": float(longitude),
         "maxradiuskm": min(max(float(radius_km), 1), 20000), "minmagnitude": float(min_magnitude)}
    for key, value in (("starttime", start), ("endtime", end)):
        if value:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}(T[\d:]+)?", str(value)):
                raise ValueError("날짜는 YYYY-MM-DD 형식으로 쓰세요")
            q[key] = str(value)
    total = fetch_allowed(USGS_COUNT, params={**q, "format": "geojson"}).json().get("count")
    r = fetch_allowed(USGS_QUERY, params={**q, "format": "geojson", "orderby": "magnitude", "limit": 20})
    rows = []
    for f in r.json().get("features", []):
        p, c = f["properties"], f["geometry"]["coordinates"]
        rows.append(f"{_utc(p['time'])} · M {p.get('mag')} · 깊이 {c[2]:.0f} km · {p.get('place')} · ID {f['id']}")
    period = f"{start or '30일 전'} ~ {end or '현재'}"
    head = (f"위도 {q['latitude']}, 경도 {q['longitude']} 반경 {q['maxradiuskm']:.0f} km, "
            f"규모 {q['minmagnitude']} 이상, 기간 {period}: 모두 {total}건"
            + (" (규모가 큰 순서로 20건만 표시)" if total and total > len(rows) else ""))
    shown = requests.Request("GET", USGS_QUERY, params={**q, "format": "geojson", "orderby": "magnitude",
                                                        "limit": 20}).prepare().url
    return head + "\n" + ("\n".join(rows) or "해당하는 지진 없음") + f"\n출처: {shown}"


def tool_tsunami_bulletins() -> str:
    from sources.tsunami import FEEDS, Tsunami
    src, out, links = Tsunami({}), [], []
    for label, url in FEEDS.items():
        try:
            events = src.parse(label, fetch_allowed(url).content)
        except Exception as e:
            out.append(f"[{label}] 받지 못함: {str(e)[:150]}")
            continue
        for ev in sorted(events, key=lambda e: e.time, reverse=True)[:2]:
            body = ev.description.replace("**", "")
            if ev.bulletin_url:
                try:
                    body = re.sub(r"\n{3,}", "\n\n", fetch_allowed(ev.bulletin_url).text.replace("\r", ""))
                    links.append(ev.bulletin_url)
                except Exception:
                    pass
            out.append(f"[{label}] {ev.en_title} — 발표 {ev.time:%Y-%m-%d %H:%M} UTC\n{body.strip()[:1500]}")
    return "\n\n".join(out) + "".join(f"\n출처: {u}" for u in links or ["https://www.tsunami.gov/"])


HANS = "https://volcanoes.usgs.gov/hans-public/api"


def tool_volcano_notices() -> str:
    out = ["[현재 경보 수준이 높은 화산 (USGS 관할)]"]
    for v in fetch_allowed(f"{HANS}/volcano/getElevatedVolcanoes").json():
        out.append(f"{v.get('volcano_name')}: 경보 수준 {v.get('alert_level')}, 항공 색상 "
                   f"{v.get('color_code')} ({v.get('obs_fullname')}, {v.get('sent_utc')} UTC) "
                   f"통보 {v.get('notice_url')}")
    out.append("\n[최근 통보]")
    notices = fetch_allowed(f"{HANS}/notice/getRecentNotices").json()
    for n in sorted(notices, key=lambda n: n.get("sent_unixtime") or 0, reverse=True)[:10]:
        out.append(f"{n.get('sent_utc')} UTC · {n.get('volcanoes') or '(여러 화산)'} · "
                   f"{n.get('notice_type_title')} · "
                   f"{n.get('notice_url')}")
    return "\n".join(out) + ("\n통보 본문은 fetch_url 로 통보 주소를 읽으면 됩니다."
                             "\n출처: https://volcanoes.usgs.gov/hans-public/")


SWPC = "https://services.swpc.noaa.gov/products"


def tool_space_weather() -> str:
    out = []
    try:    # 현재 등급: R 전파 두절, S 태양 복사 폭풍, G 지자기 폭풍 (0 없음 … 5 극심)
        now = fetch_allowed(f"{SWPC}/noaa-scales.json").json().get("0", {})
        out.append("[현재 NOAA 등급] " + ", ".join(
            f"{k}{(now.get(k) or {}).get('Scale') or 0}" for k in ("R", "S", "G"))
            + f" ({now.get('DateStamp', '')} {now.get('TimeStamp', '')} UTC)")
    except Exception as e:
        out.append(f"[현재 NOAA 등급] 받지 못함: {str(e)[:100]}")
    try:
        rows = fetch_allowed(f"{SWPC}/noaa-planetary-k-index.json").json()[-8:]
        out.append("[최근 Kp 지수 (3시간 간격, 5 이상이면 지자기 폭풍)]\n" + "\n".join(
            f"{r.get('time_tag')} UTC: Kp {r.get('Kp')}" if isinstance(r, dict)
            else " · ".join(str(x) for x in r) for r in rows))
    except Exception as e:
        out.append(f"[Kp 지수] 받지 못함: {str(e)[:100]}")
    try:
        alerts = fetch_allowed(f"{SWPC}/alerts.json").json()[:4]
        out.append("[최근 경보·주의보 전문]\n" + "\n---\n".join(
            f"{a.get('issue_datetime')} UTC\n{(a.get('message') or '').replace(chr(13), '').strip()[:500]}"
            for a in alerts))
    except Exception as e:
        out.append(f"[경보 전문] 받지 못함: {str(e)[:100]}")
    return "\n\n".join(out) + "\n출처: https://www.swpc.noaa.gov/"


def tool_fetch_url(url: str) -> str:
    r = fetch_allowed(str(url).strip())
    ctype = r.headers.get("Content-Type", "").lower()
    if "json" in ctype:
        text = json.dumps(r.json(), ensure_ascii=False)
    elif any(t in ctype for t in ("html", "xml")):
        text = strip_html(re.sub(r"(?is)<(script|style)\b.*?</\1>", "", r.text))
    elif ctype.startswith("text/") or not ctype:
        text = r.text
    else:
        raise ValueError(f"글이 아닌 자료입니다 ({ctype})")
    return _clip(text.strip(), MAX_TOOL_TEXT - 300) + f"\n출처: {url}"


_TOOL_FUNCS = {
    "usgs_event_detail": tool_usgs_event_detail,
    "usgs_search_earthquakes": tool_usgs_search_earthquakes,
    "tsunami_bulletins": tool_tsunami_bulletins,
    "volcano_notices": tool_volcano_notices,
    "space_weather": tool_space_weather,
    "fetch_url": tool_fetch_url,
}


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
    if ev.footer:
        lines.append(f"자료 제공: {ev.footer}")
    if ev.category == "earthquake" and ev.footer.startswith("USGS"):
        lines.append(f"USGS 지진 ID: {ev.key}")
    if ev.url:
        lines.append(f"\n출처: {ev.url}")
    lines.append(f"\n현재 시각(UTC): {datetime.now(timezone.utc):%Y-%m-%d %H:%M}")
    return "\n".join(lines)


def make_post(ev: Event, text: str) -> Event:
    return Event(
        key=f"analysis:{ev.key}", category=ev.category,
        title=f"🧠 [AI 분석] {ev.title}", description=text, url=ev.url, color=0x8E44AD,
        footer="AI가 작성한 분석입니다. 공식 발표가 아니며 틀릴 수 있습니다.",
    )
