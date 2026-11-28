"""llm.py — optional OpenAI-compatible second opinion (PRD section 6).

urllib only. No SDK. Only the 6 frames + 12 measurements leave the machine.
Never logs the API key.
"""
from __future__ import annotations

import base64
import http.client
import json
import os
import re
import urllib.error
import urllib.request

SYSTEM_PROMPT = (
    "You classify short vertical video clips for an editing tool. Choose exactly one type:\n"
    "- podcast: one or two people talking to camera or across a table, steady shot, little cutting\n"
    "- reaction: a person reacting to or commenting on other footage, often with the source video shown in a window, a title or credit overlay, frequent cuts\n"
    "- gaming: gameplay footage, game HUD, often a small facecam, fast motion\n"
    "- other: none of the above\n"
    "Use the six frames (evenly spaced in time) and the measurements. "
    "Respond in English. "
    "Your entire reply must be exactly ONE valid JSON object and nothing "
    "else — no markdown code fences, no explanation, no reasoning, no "
    "extra text before or after the JSON. "
    "The object must have exactly these keys, with these exact value formats:\n"
    '{"type": "podcast|reaction|gaming|other", "confidence": 0.0-1.0, "reason": "max 20 words, English only"}\n'
    "Do not write anything except that JSON object."
)

VALID_TYPES = ("podcast", "reaction", "gaming", "other")
MEASUREMENT_KEYS = (
    "duration_s", "cuts_per_10s", "face_presence", "face_area_mean",
    "motion_mean", "inset_window", "static_area_pct", "facecam_corner",
    "speech_ratio", "saturation_mean", "lufs_integrated",
)

LLM_FIELDS = ("duration_s", "cuts_per_10s", "face_presence", "face_area_mean",
              "motion_mean", "inset_window", "static_area_pct", "facecam_corner",
              "speech_ratio", "saturation_mean", "lufs_integrated")


class LLMError(Exception):
    pass


def build_messages(analysis: dict, scores: dict, frame_paths: list[str],
                   vision: bool) -> list[dict]:
    measurements = {k: analysis.get(k) for k in MEASUREMENT_KEYS}
    measurements["rule_scores"] = scores
    text = ("Measurements (JSON): " + json.dumps(measurements) +
            "\nRule scores: " + json.dumps(scores))
    content: list[dict] = [{"type": "text", "text": text}]
    if vision:
        for p in frame_paths[:6]:
            with open(p, "rb") as f:
                b64 = base64.b64encode(f.read()).decode("ascii")
            content.append({"type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": content},
    ]


def _extract_json(text: str) -> dict:
    """Pull a JSON object out of an LLM reply. Reasoning models put
    thinking before the answer and may wrap it in markdown fences, so:
    whole text first, then a fenced block, then each {...} candidate
    from the last "{" backwards, matched with balanced braces (the
    non-greedy first-match grabbed a reasoning fragment before the
    real object). Raises LLMError."""
    t = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)\s*```", t, re.S | re.I)
    if m:
        t = m.group(1).strip()
    try:
        d = json.loads(t)
        if isinstance(d, dict):
            return d
    except json.JSONDecodeError:
        pass
    starts = [i for i, ch in enumerate(t) if ch == "{"]
    for s in reversed(starts):
        depth = 0
        in_str = False
        esc = False
        for i in range(s, len(t)):
            ch = t[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            d = json.loads(t[s:i + 1])
                        except json.JSONDecodeError:
                            d = None
                        if isinstance(d, dict):
                            return d
                        break
    raise LLMError("no JSON object in LLM reply")


def parse_answer(text: str) -> dict:
    d = _extract_json(text)
    typ = d.get("type")
    conf = d.get("confidence")
    if typ not in VALID_TYPES:
        raise LLMError(f"invalid type in LLM reply: {typ!r}")
    if not isinstance(conf, (int, float)) or not 0.0 <= float(conf) <= 1.0:
        raise LLMError(f"invalid confidence in LLM reply: {conf!r}")
    return {"type": typ, "confidence": float(conf),
            "reason": str(d.get("reason", ""))[:200]}


def _chat(config: dict, api_key: str, messages: list[dict],
          max_tokens: int = 300) -> str:
    """One OpenAI-compatible chat call: tries response_format json_object,
    resends once without it on a 400. Returns the message content string.
    Raises LLMError."""
    base_url = (config.get("base_url") or "").rstrip("/")
    model = config.get("model") or ""
    if not base_url or not model or not api_key:
        raise LLMError("LLM not configured (base_url, model or key missing)")
    url = base_url + "/chat/completions"
    timeout = float(config.get("timeout_s", 30))
    body_base = {"model": model, "temperature": 0,
                 "max_tokens": max_tokens, "messages": messages}
    last_err: Exception | None = None
    for attempt, use_format in enumerate((True, False)):
        body = dict(body_base)
        if use_format:
            body["response_format"] = {"type": "json_object"}
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            url, data=data,
            headers={"Authorization": "Bearer " + api_key,
                     "Content-Type": "application/json"},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            msg = payload["choices"][0]["message"]
            # reasoning models (Sensenova) put the thinking in
            # message.reasoning and the answer in message.content — and
            # may return only reasoning if the token budget runs out
            text = msg.get("content") or msg.get("reasoning") or ""
            if not isinstance(text, str):
                # some providers return content as a list of parts
                parts = [p.get("text", "") for p in text
                         if isinstance(p, dict)]
                text = "".join(parts)
            if not text.strip():
                raise LLMError("empty LLM reply")
            return text
        except urllib.error.HTTPError as e:
            if e.code == 400 and use_format:
                continue
            if e.code in (401, 403):
                raise LLMError(f"LLM auth failed (HTTP {e.code})")
            if e.code >= 500 and attempt == 0:
                last_err = LLMError(f"LLM server error (HTTP {e.code})")
                continue
            raise LLMError(f"LLM HTTP {e.code}")
        except (urllib.error.URLError, TimeoutError,
                http.client.HTTPException) as e:
            # HTTPException covers RemoteDisconnected and IncompleteRead:
            # the Sensenova API drops the connection mid-reply sometimes,
            # and those are NOT URLError, so they used to crash the
            # pipeline instead of falling back to heuristic beats.
            last_err = LLMError(f"LLM request failed: {e}")
            if attempt == 0:
                continue
            raise last_err
        except (KeyError, IndexError, ValueError, json.JSONDecodeError) as e:
            raise LLMError(f"unexpected LLM response shape: {e}")
    raise last_err or LLMError("LLM call failed")


def call_llm(analysis: dict, scores: dict, frame_paths: list[str],
             config: dict, api_key: str | None) -> dict:
    """Up to 3 attempts (2 retries) for ANY failure — transport,
    auth, server, or a reply with no JSON. Osman's rule: retry after
    the first call fails for any reason. A reasoning model can answer
    with thinking and no JSON, or a bare fragment, on any one call,
    and Sensenova drops connections sometimes, so a single failure
    must never give up the LLM. Raises LLMError on failure."""
    messages = build_messages(analysis, scores, frame_paths,
                              bool(config.get("vision", True)))
    last_err: Exception | None = None
    for _attempt in range(3):
        try:
            # max_tokens=2000, not the 300 default: Sensenova is a
            # reasoning model and burns ~300 tokens just thinking
            # ("1. Analyze the Request: ...") before it ever writes the
            # JSON. At 300 the reply is cut off mid-reasoning every time,
            # so "no JSON object in LLM reply" survived all 3 retries —
            # retrying cannot fix a budget the answer never fits in.
            # The story call already uses 2000 for the same reason.
            raw = _chat(config, api_key or "", messages, max_tokens=2000)
        except LLMError as e:
            last_err = e
            continue
        try:
            return parse_answer(raw)
        except LLMError as e:
            last_err = e
            continue
    raise last_err or LLMError("LLM call failed")


def merge(rule_decision: dict, llm_answer: dict | None, mode: str) -> dict:
    """PRD section 6 merge rules. Returns final {type, confidence, source, ...}."""
    if llm_answer is None:
        d = dict(rule_decision)
        d["source"] = "rules"
        return d
    rules_uncertain = not rule_decision["confident"]
    llm_conf = llm_answer["confidence"]
    use_llm = (llm_conf >= 0.7 and rules_uncertain) or \
              (mode == "always" and llm_conf >= 0.9)
    if use_llm:
        return {
            "type": llm_answer["type"],
            "confidence": llm_answer["confidence"],
            "confident": llm_conf >= 0.7,
            "source": "rules+llm",
            "rule_scores": rule_decision["rule_scores"],
            "llm": llm_answer,
        }
    d = dict(rule_decision)
    d["source"] = "rules+llm" if mode != "off" else "rules"
    d["llm"] = llm_answer
    return d


STORY_PROMPT = (
    "You are editing a short vertical video. You get the transcript with "
    "timings and photo(s) of the speaker at the hook moment. Return JSON "
    "only with these keys:\n"
    "- hook_segment: the index (0-based) of the transcript segment whose "
    "end is the freeze moment. Pick the most scroll-stopping early line "
    "that ends within the first {hook_max_s} seconds — a question, an "
    "exclamation, or a surprising claim. Usually segment 0.\n"
    "- thought_line1: a short label for the freeze-frame thought, e.g. "
    "\"In His Mind:\" if the person in the photo is a man, "
    "\"In Her Mind:\" if a woman, \"In Their Mind:\" if you cannot tell "
    "(max 4 words).\n"
    "- thought_line2: the speaker's inner thought at the hook moment — a "
    "NEW line you write, a short question or bold reaction (max 8 words) "
    "that makes a scroller stop and watch. NEVER quote the transcript: do "
    "not copy any 3-word run from it, and do not repeat the spoken line "
    "in different words. Write fresh words that react to what is "
    "happening in the clip.\n"
    "COLD AUDIENCE RULE (most important): write thought_line2 for a "
    "complete stranger who has NEVER heard of the speaker, the topic, or "
    "anything in the transcript. Do NOT use any name, person, project, "
    "brand, company, place, or insider term from the transcript - no "
    "proper nouns at all except the speaker themself. No jargon. The "
    "line must create curiosity for someone with ZERO context, as a "
    "plain human reaction in everyday words (surprise, disbelief, "
    "curiosity). GOOD: 'Wait... is she actually right?', 'Did she "
    "just say that out loud?', 'Hold on - that changes everything.' "
    "BAD: 'Wait... do they see my trades?' (assumes the viewer knows "
    "the project and the jargon). If the transcript is about something "
    "specific, react to the FEELING or the surprise, never name the thing.\n"
    "- moral_start: seconds (number) where the final payoff / moral / CTA "
    "sentence starts\n"
    "- closing_start: seconds (number) where the very last line starts\n"
    "Pick the payoff sentence as the line that delivers the lesson or the "
    "twist. If there is no clear moral, use the start of the last sentence "
    "for moral_start and the last 1.5 s for closing_start.\n"
    "Think briefly (a few short sentences at most), then output ONLY a "
    "single valid JSON object — no markdown code fences, no explanation, "
    "no extra text before or after the JSON. Respond in English: all "
    "text values (thought_line1, thought_line2) must be in English. "
    "Your entire reply must be exactly that JSON object and nothing else.\n"
    '{"hook_segment": 0, "thought_line1": "...", "thought_line2": "...", '
    '"moral_start": 0.0, "closing_start": 0.0}'
)


def _norm_words(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9 ]", "", text.lower()).split()


def _quotes_transcript(thought: str, segments: list[dict]) -> bool:
    """True if the thought copies a spoken line verbatim. A paraphrase that
    reframes a later question (\"you\" -> \"they\") is the intended technique
    and must PASS: it shares at most a 3-word tail (\"getting the
    information\") with the spoken line. So the test is a contiguous 4-word
    run for longer thoughts, and whole-line equality for short ones —
    the old 3-word-run / 60%-overlap test flagged the paraphrase too."""
    tw = _norm_words(thought)
    if len(tw) < 3:
        return not tw

    def _run_in(a: list[str], b: list[str], n: int) -> bool:
        for i in range(len(a) - n + 1):
            run = a[i:i + n]
            for j in range(len(b) - n + 1):
                if b[j:j + n] == run:
                    return True
        return False

    for s in segments:
        sw = _norm_words(s.get("text", ""))
        if len(sw) < 3:
            continue
        if len(tw) <= 3 or len(sw) <= 3:
            if tw == sw or _run_in(tw, sw, 3) or _run_in(sw, tw, 3):
                return True
        elif _run_in(tw, sw, 4) or _run_in(sw, tw, 4):
            return True
    return False


def _clamp_story(d: dict, duration_s: float, source: str = "llm") -> dict:
    def _f(v, default):
        try:
            return max(0.0, min(duration_s, float(v)))
        except (TypeError, ValueError):
            return default
    moral = _f(d.get("moral_start"), duration_s * 0.75)
    closing = _f(d.get("closing_start"), max(0.0, duration_s - 1.5))
    if closing <= moral:
        closing = min(duration_s, moral + 1.5)
    if moral >= duration_s:
        moral = max(0.0, duration_s - 3.0)
    l1 = str(d.get("thought_line1") or "In Their Mind:")[:40]
    l2 = str(d.get("thought_line2") or "")[:60]
    try:
        hi = int(d.get("hook_segment", 0) or 0)
    except (TypeError, ValueError):
        hi = 0
    return {"thought_line1": l1, "thought_line2": l2,
            "moral_start": round(moral, 3), "closing_start": round(closing, 3),
            "hook_segment": max(0, hi),
            "source": source}


def _has_insider_reference(thought: str) -> bool:
    """True if the hook line names something a stranger would not know.
    A mid-sentence capitalised word is a strong proper-noun signal
    (a name, project, brand, place) — the cold-audience rule forbids
    those in thought_line2. The first word and the pronoun "I" are
    exempt; so are sentence starts after "..." / "?" / "!" / "—".
    """
    import re as _re
    words = thought.replace("...", " ... ").split()
    for i, w in enumerate(words):
        clean = w.strip(".,!?;:'\"()[]")
        if not clean or not clean[0].isupper():
            continue
        if i == 0:
            continue
        if clean in ("I", "I'm", "I've", "I'll", "I'd"):
            continue
        prev = words[i - 1] if i > 0 else ""
        if prev.endswith(("...", "?", "!", "—", ":")):
            continue
        # a capitalised word mid-sentence = a proper noun
        return True
    return False


def call_story_beats(transcript_text: str, duration_s: float,
                     config: dict, api_key: str | None,
                     frame_paths: list[str] | None = None,
                     segments: list[dict] | None = None,
                     hook_max_s: float = 2.5) -> dict:
    """Ask the LLM for the hook segment + freeze thought lines +
    payoff/closing times. The freeze-frame photo goes in so the label
    matches the speaker (His/Her) and the thought matches the moment.
    Raises LLMError on failure or when the thought quotes the transcript;
    the caller falls back to heuristics."""
    import base64
    # .replace, not .format: the prompt contains literal JSON braces
    system = STORY_PROMPT.replace("{hook_max_s}", str(hook_max_s))
    content: list[dict] = [{"type": "text", "text":
        f"Clip duration: {duration_s:.1f}s\nTranscript:\n{transcript_text}"}]
    if config.get("vision", True) and frame_paths:
        for p in frame_paths[:2]:
            try:
                with open(p, "rb") as f:
                    b64 = base64.b64encode(f.read()).decode("ascii")
                content.append({"type": "image_url",
                                "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
            except OSError:
                continue
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": content},
    ]
    # reasoning models need room to think AND answer: 300 tokens cut the
    # story call off mid-reasoning (finish_reason length, no content).
    # Up to 3 attempts (2 retries): the reasoning length varies run to
    # run even at temp 0, and a bare fragment is a fast failure.
    last_err: Exception | None = None
    for _attempt in range(3):
        try:
            raw = _chat(config, api_key or "", messages, max_tokens=2000)
        except LLMError as e:
            last_err = e
            continue
        try:
            d = _extract_json(raw)
        except LLMError as e:
            last_err = e
            continue
        story = _clamp_story(d, duration_s)
        if segments and _quotes_transcript(story["thought_line2"], segments):
            last_err = LLMError("story thought quotes the transcript")
            continue
        if _has_insider_reference(story["thought_line2"]):
            last_err = LLMError(
                "story thought names something a stranger would not know")
            continue
        if not story["thought_line2"].strip():
            last_err = LLMError("story thought is empty")
            continue
        return story
    raise last_err or LLMError("story-beats call failed")


_HOOK_STRONG = ("crazy", "insane", "never", "secret", "million", "billion",
                "first", "worst", "best", "free", "dead", "broke", "scam",
                "lie", "truth", "impossible", "wait", "hold on", "what",
                "why", "how")


def _score_hook_segment(seg: dict, idx: int) -> float:
    text = seg.get("text", "").strip()
    score = 0.0
    if text.endswith("?"):
        score += 3
    if text.endswith("!"):
        score += 2
    words = text.lower().split()
    if any(w in _HOOK_STRONG for w in words):
        score += 2
    if 2 <= len(words) <= 7:
        score += 1
    return score - idx * 0.1  # prefer earlier on ties


def _paraphrase_question(text: str) -> str:
    """Turn a spoken question into a fresh inner-reaction hook: swap the
    addressee (you -> they) so it reads as a thought, not a quote."""
    t = text.strip().rstrip("?").strip()
    t = re.sub(r"\byou\b", "they", t, flags=re.I)
    t = re.sub(r"\byour\b", "their", t, flags=re.I)
    t = re.sub(r"\byou're\b", "they're", t, flags=re.I)
    words = t.split()
    if len(words) > 8:
        words = words[:8]
    out = " ".join(words)
    return (out[:1].upper() + out[1:] + "?!") if out else ""


def heuristic_story_beats(segments: list[dict], duration_s: float,
                           hook_max_s: float = 2.5) -> dict:
    """No-LLM fallback. Hook = best-scoring early segment (question /
    exclamation / strong words), never just 'the first line' by fiat.
    Thought = a fresh paraphrase of the first question AFTER the hook —
    the conflict the viewer stays to hear answered — never the hook
    line itself."""
    segs = [s for s in segments if s.get("text", "").strip()]
    if not segs:
        return {"thought_line1": "In Their Mind:", "thought_line2": "",
                "moral_start": round(duration_s * 0.75, 3),
                "closing_start": round(max(0.0, duration_s - 1.5), 3),
                "hook_segment": 0, "source": "heuristic"}
    early = [s for s in segs if s["end"] <= hook_max_s] or segs[:1]
    hook_seg = max(early, key=lambda s: _score_hook_segment(s, segs.index(s)))
    hi = segs.index(hook_seg)
    l2 = ""
    for s in segs[hi + 1:]:
        if s["text"].strip().endswith("?"):
            l2 = _paraphrase_question(s["text"])
            break
    if not l2:
        l2 = "Wait... did they really just say that?"
    moral = segs[-2]["start"] if len(segs) >= 2 else duration_s * 0.75
    closing = segs[-1]["start"]
    return _clamp_story({"thought_line1": "In Their Mind:",
                         "thought_line2": l2,
                         "moral_start": moral, "closing_start": closing,
                         "hook_segment": hi},
                        duration_s, source="heuristic")
