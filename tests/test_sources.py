"""실제 응답을 저장한 픽스처로 각 소스의 파서를 검증한다.  실행: python3 -m unittest discover tests"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FX = ROOT / "tests" / "fixtures"

import bot  # noqa: E402
from core import Event  # noqa: E402
from sources.feeds import Gdacs, parse_feed  # noqa: E402
from sources.korea import KmaEarthquake, KoreaSms  # noqa: E402
from sources.space import SpaceWeather  # noqa: E402
from sources.tsunami import Tsunami  # noqa: E402
from sources.usgs import Usgs  # noqa: E402
from sources.volcano_usgs import UsgsVolcano  # noqa: E402


class Sources(unittest.TestCase):
    def test_usgs(self):
        feats = json.loads((FX / "usgs.json").read_text())["features"]
        evs = [Usgs({}).parse(f) for f in feats]
        self.assertEqual(len(evs), 3)
        for e in evs:
            self.assertRegex(e.title, r"M \d\.\d 지진")
            self.assertRegex(e.version, r"^\d\.\d\|\w*\|[01]$")
            self.assertLessEqual(len(json.dumps(e.to_embed())), 6000)

    def test_usgs_update_rule(self):
        e = Usgs({}).parse(json.loads((FX / "usgs.json").read_text())["features"][0])
        e.version = "6.0||0"
        self.assertFalse(e.significant_change("6.1||0"))   # 미세 조정은 무시
        self.assertTrue(e.significant_change("5.6||0"))    # 규모 0.3 이상 변경
        e.version = "6.0|orange|1"
        self.assertTrue(e.significant_change("6.0|yellow|1"))  # PAGER 등급 변경
        self.assertTrue(e.significant_change("6.0|orange|0"))  # 쓰나미 플래그 추가

    def test_tsunami(self):
        t = Tsunami({})
        (n,) = t.parse("NTWC", (FX / "ntwc.xml").read_bytes())
        self.assertIn("쓰나미 정보", n.title)
        self.assertIn("Kuril", n.title)
        self.assertTrue(n.bulletin_url.endswith("WEAK53.txt"))
        self.assertFalse(n.urgent)
        self.assertIn("**Preliminary Magnitude:**", n.description)
        (p,) = t.parse("PTWC", (FX / "ptwc.xml").read_bytes())   # 항목 없는 피드
        self.assertTrue(p.bulletin_url.endswith("/WEPA40/WEPA40.txt"))

    def test_gdacs(self):
        items = parse_feed((FX / "gdacs.xml").read_bytes())
        self.assertEqual({i["eventtype"] for i in items}, {"EQ", "TC"})
        g = Gdacs({"GDACS_MIN_LEVEL": "green"})
        evs = [e for e in (g.make("GDACS", i) for i in items) if e]
        self.assertEqual(len(evs), 1)                       # 지진은 USGS와 중복이라 기본 제외
        self.assertIn("열대저기압", evs[0].title)
        self.assertEqual([e for e in (Gdacs({}).make("GDACS", i) for i in items) if e], [])
        evs[0].version = "red"
        self.assertTrue(evs[0].significant_change("green"))

    def test_hans(self):
        rows = json.loads((FX / "hans.json").read_text())
        evs = [UsgsVolcano({}).parse(r) for r in rows]
        self.assertTrue(all(e.key.startswith("DOI-USGS") and e.data_url for e in evs))

    def test_space_weather(self):
        rows = json.loads((FX / "swpc_alerts.json").read_text())
        self.assertEqual([e for e in map(SpaceWeather({}).parse, rows) if e], [])   # 기본 G3 미만은 올리지 않음
        evs = {e.key.split("-")[0] + ("C" if "해제" in e.title else ""): e
               for e in map(SpaceWeather({"SPACE_MIN_SCALE": "1"}).parse, rows) if e}
        # 등급 없는 전문(K 지수 4, 전자 플럭스)은 빠지고 G1 예고·해제·경보·발생만 남는다
        self.assertEqual(set(evs), {"WATA20", "WATA20C", "WARK05", "ALTK05"})
        self.assertEqual(evs["WATA20"].title, "☀️ [우주기상 예고] 지자기 폭풍 G1 (약함)")
        self.assertIn("[우주기상 발생]", evs["ALTK05"].title)
        self.assertIn("[우주기상 경보]", evs["WARK05"].title)
        self.assertEqual(evs["WATA20"].time.tzinfo is not None, True)
        self.assertLessEqual(len(json.dumps(evs["WATA20"].to_embed())), 6000)
        # 아래 전문은 NOAA 형식에 맞춰 손으로 쓴 것 (조용한 시기라 실제 X급 전문을 받지 못함)
        flare = {"issue_datetime": "2026-01-01 00:10:00.000", "message":
                 "Space Weather Message Code: SUMX01\r\nSerial Number: 99\r\nIssue Time: 2026 Jan 01 0010 UTC"
                 "\r\n\r\nSUMMARY: X-ray Event exceeded X1\nMaximum Time: 2026 Jan 01 0001 UTC\n"
                 "X-ray Class: X1.2\nNOAA Scale: R3 - Strong\n"}
        x = SpaceWeather({}).parse(flare)
        self.assertEqual((x.title, x.analysis_hint, x.urgent),
                         ("☀️ [우주기상 요약] 전파 두절 R3 (강함)", False, False))
        flare["message"] = flare["message"].replace("R3 - Strong", "R5 - Extreme")
        x = SpaceWeather({}).parse(flare)
        self.assertEqual((x.analysis_hint, x.urgent), (True, True))

    def test_kma(self):
        evs = KmaEarthquake({}).parse((FX / "kma.html").read_text("utf-8"))
        self.assertGreater(len(evs), 5)
        last = evs[-1]
        self.assertEqual(last.key, "20261218102626")
        self.assertIn("대구 군위군", last.title)
        self.assertEqual(last.version, "2.0")
        self.assertTrue(last.image.endswith(".png"))

    def test_korea_sms(self):
        page = (FX / "sk_sms.html").read_text("utf-8")
        rows = KoreaSms.parse_list(page)
        self.assertEqual(len({r["sn"] for r in rows}), 10)
        r = next(r for r in rows if r["sn"] == "270720")
        self.assertEqual((r["kind"], r["step"], r["time"]), ("한파", "안전안내", "2026/12/18 19:00:02"))
        self.assertTrue(r["area"].startswith("경기도 부천시 원미구"))
        self.assertTrue(r["area"].endswith("오정구"))
        s = KoreaSms({"KR_SMS_AREAS": "부천", "KR_SMS_EXCLUDE": "대설"})
        self.assertEqual([e.key for e in (s.make(r) for r in rows) if e], ["270720"])
        self.assertEqual([e for e in (KoreaSms({"KR_SMS_MIN_STEP": "긴급재난"}).make(r) for r in rows) if e], [])


class JmaSource(unittest.TestCase):
    def setUp(self):
        from sources.jma import Jma, parse_cod
        self.jma, self.cod = Jma({}), parse_cod
        self.rows = json.loads((FX / "jma_quake.json").read_text("utf-8"))

    def test_coordinates(self):
        self.assertEqual(self.cod("+35.9+136.6-10000/"), (35.9, 136.6, 10.0))
        lat, lon, depth = self.cod("+4341.3+14658.7-52000/")       # 도·분 표기
        self.assertEqual((round(lat, 2), round(lon, 2), depth), (43.69, 146.98, 52.0))
        self.assertEqual(self.cod("+51.6+177.0/"), (51.6, 177.0, None))

    def test_quakes_filtered_and_merged(self):
        evs = self.jma.parse_quakes(self.rows)
        quakes = [e for e in evs if "일본 기상청 정보" not in e.title]
        self.assertTrue(quakes)
        self.assertEqual(len({e.key for e in quakes}), len(quakes))      # 지진당 한 건
        for e in quakes:
            mag, _, maxi = e.version.partition("|")
            self.assertTrue((mag and float(mag) >= 5.5) or maxi in ("4", "5-", "5+", "6-", "6+", "7"), e.title)
        self.assertFalse(any("福井県嶺北" in e.title for e in evs))         # M2.7 진도1 은 제외
        special = [e for e in evs if "일본 기상청 정보" in e.title]
        self.assertTrue(any("後発地震注意情報" in e.title for e in special))

    def test_quake_update_rule(self):
        from sources.jma import JmaEvent
        e = JmaEvent(key="k", category="earthquake", title="t", version="6.1|5+")
        self.assertTrue(e.significant_change("|5+"))      # 속보 뒤 규모 발표
        self.assertTrue(e.significant_change("6.1|4"))    # 최대 진도 상향
        self.assertFalse(e.significant_change("6.0|5+"))

    def test_tsunami(self):
        evs = self.jma.parse_tsunami(json.loads((FX / "jma_tsunami.json").read_text("utf-8")))
        self.assertEqual(len(evs), 2)
        self.assertIn("쓰나미 예보", evs[0].title)
        self.assertFalse(evs[0].urgent)
        warn = self.jma.parse_tsunami([{"ctt": "1", "eid": "2", "rdt": "2026-12-19T00:00:00+09:00",
                                        "anm": "能登半島沖", "mag": "7.6", "cod": "+37.5+137.2-10000/",
                                        "kind": [{"kind": "津波注意報"}, {"kind": "大津波警報"}]}])[0]
        self.assertIn("대형 쓰나미 경보", warn.title)
        self.assertTrue(warn.urgent)


class NearKorea(unittest.TestCase):
    def feat(self, lat, lon, mag):
        return {"id": "x", "geometry": {"coordinates": [lon, lat, 10]},
                "properties": {"mag": mag, "time": 0, "place": "somewhere"}}

    def test_nearby_marked_and_urgent(self):
        u = Usgs({})
        near = u.parse(self.feat(33.0, 131.0, 5.6))      # 규슈
        self.assertIn("한반도 주변", near.title)
        self.assertTrue(near.urgent)
        small = u.parse(self.feat(33.0, 131.0, 4.2))
        self.assertIn("한반도 주변", small.title)
        self.assertFalse(small.urgent)
        far = u.parse(self.feat(-6.0, 147.0, 5.6))       # 파푸아뉴기니
        self.assertNotIn("한반도 주변", far.title)
        self.assertFalse(far.urgent)


class HealthAndSummary(unittest.TestCase):
    def test_health_alerts_once_and_on_recovery(self):
        d = FakeDiscord()
        h = bot.Health(0.01)
        h.failed("kma", RuntimeError("x"), d)
        self.assertEqual(d.sent, [])                       # 아직 기준 시간 전
        import time as _t
        _t.sleep(0.02)
        h.failed("kma", RuntimeError("x"), d)
        h.failed("kma", RuntimeError("x"), d)
        self.assertEqual(len(d.sent), 1)                   # 한 번만 알림
        h.ok("kma", d)
        h.ok("kma", d)
        self.assertEqual(len(d.sent), 2)                   # 복구 알림 한 번

    def test_summary_render(self):
        from sources.summary import Summary
        feats = json.loads((FX / "usgs.json").read_text())["features"]
        text, places = Summary.render(feats, ["- M 2.0 · 18일 10:26 · 대구 군위군"])
        self.assertIn(f"{len(feats)}건", text.splitlines()[0])
        self.assertEqual(len(places), len(feats))
        self.assertIn("국내 지진 (규모 2 이상)**: 1건", text)
        self.assertIn("조회 실패", Summary.render([], None)[0])


class Translation(unittest.TestCase):
    def test_unwrap_joins_wrapped_lines(self):
        from core import unwrap
        t = "EVALUATION\n----------\n * There is no tsunami danger for the U.S. West Coast, British \n   Columbia, or Alaska. \n\n * Next item\n"
        self.assertEqual(unwrap(t), "EVALUATION\n----------\n* There is no tsunami danger for the U.S. West Coast, British Columbia, or Alaska.\n\n* Next item")

    def test_translation_embed(self):
        import core
        from sources import usgs
        orig = core.translate_ko
        try:
            core.translate_ko = lambda text: "제목\n본문 " + str(len(text))
            e = Event(key="k", category="x", title="🌊 T", description="body", en_title="T")
            self.assertIsNone(e.to_translation_embed())
            e.translate()
            self.assertEqual(e.to_translation_embed()["title"], "🇰🇷 [번역] 제목")
            k = Event(key="k", category="x", title="한글")      # 국내 소스는 번역 안 함
            k.translate()
            self.assertIsNone(k.to_translation_embed())
            seen = []
            usgs.translate_ko = lambda text: seen.append(text) or "로렌가우 남남동쪽 100km"
            q = Usgs({}).parse(json.loads((FX / "usgs.json").read_text())["features"][0])
            q.place, q.title = "100 km SSE of Lorengau", "M 4.9 지진 — 100 km SSE of Lorengau"
            q.translate()
            self.assertEqual(seen, ["100 km south-southeast of Lorengau"])
            self.assertEqual(q.title, "M 4.9 지진 — 로렌가우 남남동쪽 100km (100 km SSE of Lorengau)")
        finally:
            core.translate_ko = orig
            usgs.translate_ko = orig


class Analysis(unittest.TestCase):
    def test_off_by_default(self):
        from analysis import Analyzer
        a = Analyzer({})
        self.assertFalse(a.enabled)
        a.consider(Event(key="k", category="earthquake", title="t", magnitude=8.0))
        self.assertEqual(a.queue, [])

    def test_targets_queue_and_post(self):
        import analysis
        a = analysis.Analyzer({"ANALYSIS_BACKEND": "ollama", "ANALYSIS_DELAY_MINUTES": "0"})
        ev = lambda **k: Event(key="k", title="t", **k)
        self.assertTrue(a.wants(ev(category="earthquake", magnitude=5.0)))
        self.assertFalse(a.wants(ev(category="earthquake", magnitude=4.9)))
        self.assertTrue(a.wants(ev(category="korea", magnitude=3.0)))
        self.assertFalse(a.wants(ev(category="korea", magnitude=2.9)))
        self.assertFalse(a.wants(ev(category="korea")))               # 재난문자
        self.assertTrue(a.wants(ev(category="tsunami", urgent=True)))
        self.assertFalse(a.wants(ev(category="tsunami")))
        self.assertFalse(a.wants(ev(category="volcano")))             # 정기 보고
        self.assertTrue(a.wants(ev(category="volcano", analysis_hint=True)))   # 감시·경보
        self.assertTrue(a.wants(ev(category="space", analysis_hint=True)))     # 우주기상
        self.assertEqual({t["name"] for t in analysis.TOOLS} >= {"usgs_event_detail", "space_weather"}, True)
        d = FakeDiscord()
        big = Event(key="q1", category="earthquake", title="M 7.1", magnitude=7.1,
                    fields=[("깊이", "10 km", True)], description="body")
        a.consider(big)
        a.run_due(d)                       # 모델 이름이 없으면 실패를 기록만 하고 넘어감
        a.wait()
        self.assertEqual((d.sent, a.queue), ([], []))
        a.backend.analyze = lambda instructions, material: "분석문:" + material.splitlines()[0]
        a.consider(big)
        a.run_due(d)
        a.wait()
        self.assertEqual(d.sent, [("analysis:q1", False)])
        self.assertIn("깊이: 10 km", analysis.build_material(big))
        self.assertIn("사료됨", analysis.load_instructions())

    def test_ollama_backend(self):
        import analysis
        with FakeOllama([{"message": {"role": "assistant",
                                      "content": "<think>생각</think>\n위험도: 주의"}}]) as srv:
            b = analysis.OllamaBackend({"OLLAMA_URL": srv.url, "OLLAMA_MODEL": "m1",
                                        "ANALYSIS_TOOLS": "0"})
            self.assertEqual(b.analyze("지시문", "자료"), "위험도: 주의")
            (req,) = srv.requests
            self.assertEqual((req["model"], req["stream"]), ("m1", False))
            self.assertEqual([m["role"] for m in req["messages"]], ["system", "user"])
            self.assertNotIn("tools", req)
            with self.assertRaisesRegex(RuntimeError, "빈 답"):
                b.analyze("지시문", "자료")              # 준비한 응답이 떨어지면 빈 답
        with self.assertRaisesRegex(RuntimeError, "OLLAMA_MODEL"):
            analysis.OllamaBackend({}).analyze("지시문", "자료")
        with self.assertRaisesRegex(RuntimeError, "연결할 수 없습니다"):
            analysis.OllamaBackend({"OLLAMA_URL": "http://127.0.0.1:9", "OLLAMA_MODEL": "m"}
                                   ).analyze("지시문", "자료")

    def test_ollama_tool_loop(self):
        import analysis
        calls = []
        orig = analysis.run_tool
        analysis.run_tool = lambda name, args: (calls.append((name, args)),
                                                "자료 본문\n출처: https://earthquake.usgs.gov/x")[1]
        tool_call = {"message": {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "usgs_event_detail", "arguments": {"event_id": "us1"}}}]}}
        try:
            with FakeOllama([dict(tool_call), {"message": {"content": "위험도: 경계"}}]) as srv:
                b = analysis.OllamaBackend({"OLLAMA_URL": srv.url, "OLLAMA_MODEL": "m"})
                text = b.analyze("지시문", "자료")
                self.assertEqual(calls, [("usgs_event_detail", {"event_id": "us1"})])
                self.assertTrue(text.startswith("위험도: 경계"))
                self.assertIn("(https://earthquake.usgs.gov/x)", text)   # 빠뜨린 출처는 봇이 붙임
                first, second = srv.requests
                self.assertEqual(len(first["tools"]), len(analysis.TOOLS))
                self.assertEqual(first["tools"][0]["function"]["parameters"]["required"], ["event_id"])
                self.assertEqual(second["messages"][-1]["role"], "tool")
                self.assertIn("자료 본문", second["messages"][-1]["content"])
            # 호출 횟수 상한: 상한에 닿으면 다음 요청은 도구 없이 보내 보고를 쓰게 한다
            with FakeOllama([dict(tool_call), {"message": {"content": "보고"}}]) as srv:
                b = analysis.OllamaBackend({"OLLAMA_URL": srv.url, "OLLAMA_MODEL": "m",
                                            "ANALYSIS_MAX_TOOL_CALLS": "1"})
                del calls[:]
                self.assertTrue(b.analyze("지시문", "자료").startswith("보고"))
                self.assertEqual(len(calls), 1)
                self.assertNotIn("tools", srv.requests[1])
            # 도구를 지원하지 않는 모델: 가진 자료만으로 분석
            with FakeOllama([{"status": 400, "error": "m does not support tools"},
                             {"message": {"content": "보고"}}]) as srv:
                b = analysis.OllamaBackend({"OLLAMA_URL": srv.url, "OLLAMA_MODEL": "m"})
                self.assertEqual(b.analyze("지시문", "자료"), "보고")
                self.assertNotIn("tools", srv.requests[1])
        finally:
            analysis.run_tool = orig
        self.assertIn("실행 실패", analysis.call_tool("usgs_event_detail", {}))      # 값 누락
        self.assertIn("없는 도구", analysis.call_tool("rm", {}))

    def test_tools_only_reach_allowed_hosts(self):
        import analysis
        for url in ("https://example.com/", "http://earthquake.usgs.gov/", "ftp://www.tsunami.gov/x",
                    "https://earthquake.usgs.gov@evil.example/", "https://earthquake.usgs.gov:8443/",
                    "https://earthquake.usgs.gov.evil.example/", "file:///etc/passwd"):
            with self.assertRaisesRegex(ValueError, "허용되지 않은"):
                analysis.fetch_allowed(url)
        orig = analysis.http_get        # 허용된 사이트가 다른 곳으로 넘기는 경우도 막는다
        analysis.http_get = lambda url, **kw: FakeResponse(302, headers={"Location": "https://evil.example/"})
        try:
            with self.assertRaisesRegex(ValueError, "evil.example"):
                analysis.fetch_allowed("https://earthquake.usgs.gov/x")
        finally:
            analysis.http_get = orig

    def test_usgs_event_detail_tool(self):
        import analysis
        detail = json.loads((FX / "usgs_detail.json").read_text("utf-8"))
        orig = analysis.http_get
        analysis.http_get = lambda url, **kw: (
            FakeResponse(200, {"impact1": "Yellow alert for economic losses."}) if "comments" in url
            else FakeResponse(404) if "/product/" in url else FakeResponse(200, detail))
        try:
            text = analysis.run_tool("usgs_event_detail", {"event_id": "us7000u727", "extra": 1})
        finally:
            analysis.http_get = orig
        for part in ("M 7.1", "단층면 1: 주향 248.37°", "Tectonic Summary", "Yellow alert",
                     "액상화 yellow", "WEAK53.txt"):
            self.assertIn(part, text)
        self.assertEqual(analysis.SOURCE_RE.findall(text),
                         ["https://earthquake.usgs.gov/earthquakes/eventpage/us7000u727"])
        long = "가" * 9000 + "\n출처: https://www.tsunami.gov/a"
        clipped = analysis._clip(long)
        self.assertLessEqual(len(clipped), analysis.MAX_TOOL_TEXT)
        self.assertTrue(clipped.endswith("출처: https://www.tsunami.gov/a"))

    def test_sources_set_magnitude(self):
        q = Usgs({}).parse(json.loads((FX / "usgs.json").read_text())["features"][0])
        self.assertIsInstance(q.magnitude, float)
        k = KmaEarthquake({}).parse((FX / "kma.html").read_text("utf-8"))[-1]
        self.assertEqual(k.magnitude, 2.0)


class FakeResponse:
    def __init__(self, status=200, data=None, headers=None):
        self.status_code, self.data, self.headers = status, data, headers or {}

    def json(self):
        if self.status_code >= 400:
            raise ValueError("no body")
        return self.data


class FakeOllama:
    """준비한 응답을 차례로 돌려주는 가짜 Ollama 서버 (받은 요청을 기록)."""

    def __init__(self, replies):
        import http.server
        import threading
        self.requests, replies = [], list(replies)
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                outer.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                reply = replies.pop(0) if replies else {"message": {"role": "assistant", "content": ""}}
                status = reply.pop("status", 200) if isinstance(reply, dict) else 200
                body = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()


class FakeDiscord:
    def __init__(self):
        self.sent, self.ok = [], True

    def send(self, ev, update=False):
        if self.ok:
            self.sent.append((ev.key, update))
        return self.ok


class Chg(Event):
    def significant_change(self, old):
        return True


class Loop(unittest.TestCase):
    def setUp(self):
        self.state = bot.State(Path(self.id() + ".json"))
        self.state.save = lambda: None
        self.d = FakeDiscord()

    def src(self, evs):
        return type("S", (), {"name": "s", "fetch": lambda self: evs})()

    def ev(self, k, v="", cls=Event):
        return cls(key=k, category="x", title=k, version=v)

    def test_first_run_skips_then_posts_new_once(self):
        bot.run_source(self.src([self.ev("a"), self.ev("b")]), self.state, self.d, 0)
        self.assertEqual(self.d.sent, [])
        for _ in range(2):
            bot.run_source(self.src([self.ev("a"), self.ev("b"), self.ev("c")]), self.state, self.d, 0)
        self.assertEqual(self.d.sent, [("c", False)])

    def test_backfill_and_update(self):
        bot.run_source(self.src([self.ev("a"), self.ev("b", "1", Chg)]), self.state, self.d, 1)
        self.assertEqual(self.d.sent, [("b", False)])
        bot.run_source(self.src([self.ev("a", "9"), self.ev("b", "2", Chg)]), self.state, self.d, 1)
        self.assertEqual(self.d.sent, [("b", False), ("b", True)])

    def test_failed_send_is_retried(self):
        bot.run_source(self.src([]), self.state, self.d, 0)
        self.d.ok = False
        bot.run_source(self.src([self.ev("a")]), self.state, self.d, 0)
        self.d.ok = True
        bot.run_source(self.src([self.ev("a")]), self.state, self.d, 0)
        self.assertEqual(self.d.sent, [("a", False)])


if __name__ == "__main__":
    unittest.main()
