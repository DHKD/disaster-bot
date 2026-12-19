#!/usr/bin/env python3
"""AI 분석을 디스코드에 올리지 않고 화면으로 시험한다 (한국어 품질·걸린 시간 확인용).

  python try_analysis.py              지난 24시간에서 가장 큰 지진을 분석
  python try_analysis.py us7000abcd   USGS 지진 ID를 지정해 분석 (같은 지진으로 모델 비교)
  python try_analysis.py --no-tools   모델이 자료를 더 받아 오지 않고, 봇이 가진 자료만으로 분석

.env 의 OLLAMA_MODEL 등을 그대로 쓴다. ANALYSIS_BACKEND 가 off 여도 ollama 로 시험한다.
"""
from __future__ import annotations

import logging
import os
import sys
import time

import bot  # noqa: F401  (.env 읽기)
import analysis
from core import http_get
from sources.usgs import URL, Usgs


def pick_event(event_id: str | None):
    src = Usgs(os.environ)
    if event_id:
        return src.parse(http_get(URL, params={"format": "geojson", "eventid": event_id}).json())
    events = src.fetch()
    if not events:
        raise SystemExit("지난 24시간에 조건에 맞는 지진이 없습니다. 지진 ID를 지정하세요.")
    return max(events, key=lambda e: e.magnitude or 0)


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    env = dict(os.environ)
    if "--no-tools" in sys.argv:
        env["ANALYSIS_TOOLS"] = "0"
    logging.basicConfig(level="INFO", format="%(message)s")     # 도구 호출을 화면에 보여 준다
    if env.get("ANALYSIS_BACKEND", "off").lower() not in analysis.BACKENDS:
        env["ANALYSIS_BACKEND"] = "ollama"
    backend = analysis.Analyzer(env).backend
    ev = pick_event(args[0] if args else None)
    material = analysis.build_material(ev)
    print("── 모델에게 준 자료 ──\n" + material)
    print(f"\n── 분석 중 (모델: {getattr(backend, 'model', '') or '?'}) ──", flush=True)
    start = time.monotonic()
    text = backend.analyze(analysis.load_instructions(), material)
    took = time.monotonic() - start
    print(text)
    print(f"\n── 걸린 시간 {took:.0f}초 · {len(text):,}자 ──")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        raise SystemExit(f"실패: {e}")
