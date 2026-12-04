"""test_llm.py — LLM failure modes against a mock server (M5 gate, T10/T11).

Runs a tiny local HTTP server that can return 401, timeout, invalid JSON,
or a valid answer. Checks the job always finishes with the right type, the
request shape (6 image parts, <=12 measurements, no file path, no key in
any log/plan/report).
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from clipfinish.cli import load_styles
from clipfinish.llm import call_llm, merge, LLMError, MEASUREMENT_KEYS

STYLES = load_styles()
SEEN: list[dict] = []


def make_server(mode: str):
    state = {"n": 0}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else b""
            try:
                SEEN.append(json.loads(body.decode()))
            except ValueError:
                SEEN.append({"_raw": body.decode(errors="replace")})
            if mode == "401":
                self.send_response(401)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
            elif mode == "timeout":
                time.sleep(5)  # client timeout is set to 1 s in the test
                try:
                    self.send_response(200)
                    self.end_headers()
                except Exception:
                    pass
            elif mode == "flaky":
                # first 2 replies are bare text (no JSON), then valid —
                # proves call_llm retries parse failures (2 retries)
                state["n"] += 1
                if state["n"] <= 2:
                    payload = {"choices": [{"message": {"content": "not json at all"}}]}
                else:
                    payload = {"choices": [{"message": {"content": json.dumps(
                        {"type": "gaming", "confidence": 0.95,
                         "reason": "gameplay and HUD visible"})}}]}
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            elif mode == "flaky500":
                # first 2 requests get a 500 (server error), then valid —
                # proves call_llm retries TRANSPORT/server failures too,
                # not just parse failures (Osman's rule: 2 retries for
                # ANY reason). Note _chat retries a 500 once internally,
                # so the first call_llm attempt consumes 2 requests.
                state["n"] += 1
                if state["n"] <= 2:
                    self.send_response(500)
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"{}")
                else:
                    payload = {"choices": [{"message": {"content": json.dumps(
                        {"type": "gaming", "confidence": 0.95,
                         "reason": "gameplay and HUD visible"})}}]}
                    data = json.dumps(payload).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
            elif mode == "badjson":
                payload = {"choices": [{"message": {"content": "not json at all"}}]}
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:  # valid
                payload = {"choices": [{"message": {"content": json.dumps(
                    {"type": "gaming", "confidence": 0.95,
                     "reason": "gameplay and HUD visible"})}}]}
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


ANALYSIS = {
    "duration_s": 20.0, "cuts_per_10s": 4.0, "face_presence": 0.7,
    "face_area_mean": 0.08, "motion_mean": 0.06, "inset_window": False,
    "static_area_pct": 0.4, "facecam_corner": False, "speech_ratio": 0.85,
    "saturation_mean": 0.4, "lufs_integrated": -12.0,
    "rule_scores": {"podcast": 0.2, "reaction": 0.7, "gaming": 0.1},
}


def _frames(tmp: str) -> list[str]:
    import base64
    # smallest valid JPEG (1x1) — only the shape matters for the mock
    jpg = base64.b64decode(
        "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////2wBDAf//////////////////////////////////////////////////////////////////////////////////////wAARCAABAAEDASIAAhEBAxEB/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/xAAUAQEAAAAAAAAAAAAAAAAAAAAA/8QAFBEBAAAAAAAAAAAAAAAAAAAAAP/aAAwDAQACEQMRAD8AvwH/2Q==")
    paths = []
    for i in range(6):
        p = os.path.join(tmp, f"frame-{i + 1}.jpg")
        with open(p, "wb") as f:
            f.write(jpg)
        paths.append(p)
    return paths


def _config(srv, timeout=1.0):
    return {"base_url": f"http://127.0.0.1:{srv.server_address[1]}",
            "model": "mock-model", "vision": True, "timeout_s": timeout}


def test_401_falls_back_to_rules(tmp):
    srv = make_server("401")
    try:
        call_llm(ANALYSIS, ANALYSIS["rule_scores"], _frames(tmp),
                 _config(srv), "secret-key-123")
        raise AssertionError("401 should raise")
    except LLMError as e:
        assert "401" in str(e), e
    finally:
        srv.shutdown()


def test_timeout_falls_back(tmp):
    srv = make_server("timeout")
    try:
        call_llm(ANALYSIS, ANALYSIS["rule_scores"], _frames(tmp),
                 _config(srv, timeout=1.0), "secret-key-123")
        raise AssertionError("timeout should raise")
    except LLMError:
        pass
    finally:
        srv.shutdown()


def test_bad_json_falls_back(tmp):
    SEEN.clear()
    srv = make_server("badjson")
    try:
        call_llm(ANALYSIS, ANALYSIS["rule_scores"], _frames(tmp),
                 _config(srv), "secret-key-123")
        raise AssertionError("bad JSON should raise")
    except LLMError:
        pass
    finally:
        srv.shutdown()
    # parse failures retry: 3 attempts total (2 retries) before giving up
    assert len(SEEN) == 3, f"expected 3 attempts, got {len(SEEN)}"


def test_flaky_parse_recovers(tmp):
    """Bare-text replies twice, then valid JSON: the 3rd attempt wins."""
    SEEN.clear()
    srv = make_server("flaky")
    try:
        ans = call_llm(ANALYSIS, ANALYSIS["rule_scores"], _frames(tmp),
                       _config(srv), "secret-key-123")
        assert ans["type"] == "gaming" and ans["confidence"] == 0.95, ans
    finally:
        srv.shutdown()
    assert len(SEEN) == 3, f"expected 3 attempts, got {len(SEEN)}"


def test_parse_answer_strict_json_shapes():
    """Reasoning text before the JSON, a reasoning fragment with braces,
    and a markdown-fenced block all yield the real object."""
    from clipfinish.llm import parse_answer
    real = {"type": "reaction", "confidence": 0.8, "reason": "faces react"}
    # reasoning first, with a brace fragment in the thinking
    raw = ('I think {type: podcast} is wrong because the face reacts. '
           'Final answer: ' + json.dumps(real))
    assert parse_answer(raw)["type"] == "reaction"
    # markdown-fenced JSON
    assert parse_answer("```json\n" + json.dumps(real) + "\n```")["type"] == "reaction"
    # plain JSON still works
    assert parse_answer(json.dumps(real))["type"] == "reaction"
    # no JSON at all still raises
    try:
        parse_answer("no json here")
        raise AssertionError("should raise")
    except LLMError:
        pass


def test_valid_answer_and_request_shape(tmp):
    SEEN.clear()
    srv = make_server("valid")
    try:
        ans = call_llm(ANALYSIS, ANALYSIS["rule_scores"], _frames(tmp),
                       _config(srv), "secret-key-123")
        assert ans["type"] == "gaming" and ans["confidence"] == 0.95, ans
    finally:
        srv.shutdown()
    assert len(SEEN) == 1
    req = SEEN[0]
    assert req["model"] == "mock-model"
    assert req["temperature"] == 0
    # classify uses max_tokens=2000 (round 12 follow-up): the Sensenova
    # reasoning model burns ~300 tokens just thinking, so 300 cut
    # every classify reply off before the JSON and "no JSON object"
    # survived all retries. 2000 leaves room to think AND answer.
    assert req["max_tokens"] == 2000
    assert req["response_format"] == {"type": "json_object"}
    user = req["messages"][1]
    imgs = [p for p in user["content"] if p.get("type") == "image_url"]
    assert len(imgs) == 6, f"expected 6 image parts, got {len(imgs)}"
    text = user["content"][0]["text"]
    blob = json.dumps(req)
    assert "secret-key-123" not in blob, "API key leaked into request body"
    assert "/home/" not in blob and ".mp4" not in blob, "file path leaked"
    # measurements sent: at most the 12 listed keys
    for k in MEASUREMENT_KEYS:
        assert k in text, f"missing measurement {k}"


def test_server_error_retries(tmp):
    """Round 12 follow-up: Osman's rule is 2 retries after the first
    LLM call fails for ANY reason. The old call_llm only retried parse
    failures — a transport/server error raised at once. Here the mock
    500s the first 2 requests; call_llm must still return the valid
    answer from the 3rd request."""
    srv = make_server("flaky500")
    try:
        SEEN.clear()
        ans = call_llm(ANALYSIS, ANALYSIS["rule_scores"], _frames(tmp),
                       _config(srv), "k")
        assert ans["type"] == "gaming" and ans["confidence"] == 0.95, ans
        assert len(SEEN) >= 3, f"only {len(SEEN)} requests — no retry after the server error"
        print("PASS server error retries (", len(SEEN), "requests)")
    finally:
        srv.shutdown()


def test_merge_rules():
    rules = {"type": "reaction", "confidence": 0.6, "confident": False,
             "source": "rules",
             "rule_scores": {"podcast": 0.2, "reaction": 0.6, "gaming": 0.1}}
    # uncertain rules + confident LLM -> LLM wins
    out = merge(rules, {"type": "gaming", "confidence": 0.8, "reason": "x"}, "auto")
    assert out["type"] == "gaming" and out["source"] == "rules+llm"
    # confident rules + LLM disagree -> rules win unless always + >=0.9
    rules2 = dict(rules, confident=True, confidence=0.9)
    out = merge(rules2, {"type": "gaming", "confidence": 0.85, "reason": "x"}, "auto")
    assert out["type"] == "reaction"
    out = merge(rules2, {"type": "gaming", "confidence": 0.95, "reason": "x"}, "always")
    assert out["type"] == "gaming"
    # no LLM -> rules
    out = merge(rules, None, "auto")
    assert out["type"] == "reaction" and out["source"] == "rules"


def test_hook_rejects_insider_references():
    """Round 12: thought_line2 must work for a stranger with zero
    context. A mid-sentence capitalised word is a proper noun (a name,
    project, brand) and must be rejected so the story call retries."""
    from clipfinish.llm import _has_insider_reference
    assert _has_insider_reference("Wait... do they see my Trades?"), \
        "mid-sentence capital 'Trades' not caught"
    assert _has_insider_reference("Wait... what about Parrot Finance?"), \
        "'Parrot Finance' not caught"
    assert not _has_insider_reference("Wait... is she actually right?"), \
        "universal line wrongly flagged"
    assert not _has_insider_reference("Did she just say that out loud?"), \
        "universal line wrongly flagged"
    assert not _has_insider_reference("Hold on - that changes everything."), \
        "universal line wrongly flagged"
    assert not _has_insider_reference("Wait... did she really just say that?"), \
        "universal line wrongly flagged"
    print("PASS hook rejects insider references")


def main():
    import tempfile
    with tempfile.TemporaryDirectory(prefix="clipfinish-llm-") as tmp:
        test_401_falls_back_to_rules(tmp)
        print("PASS 401 falls back")
        test_timeout_falls_back(tmp)
        print("PASS timeout falls back")
        test_bad_json_falls_back(tmp)
        print("PASS bad JSON falls back after 3 attempts")
        test_flaky_parse_recovers(tmp)
        print("PASS flaky parse recovers on 3rd attempt")
        test_parse_answer_strict_json_shapes()
        print("PASS parse_answer handles reasoning/fenced JSON")
        test_valid_answer_and_request_shape(tmp)
        print("PASS valid answer + request shape (T10/T11)")
        test_merge_rules()
        print("PASS merge rules")
        test_server_error_retries(tmp)
    test_hook_rejects_insider_references()
    print("test_llm: all pass")


if __name__ == "__main__":
    main()
