"""Website protocol parsing helpers (HTML init page and JSON API payloads)."""

from __future__ import annotations

import html
import json
import re

# Compiled once at import time, shared by both clients
SESSION_PATTERN = re.compile(r"#session'\).val\('(.+?)'\)")
SIGNATURE_PATTERN = re.compile(r"#signature'\).val\('(.+?)'\)")
IDENTIFIANT_PATTERN = re.compile(r"#identifiant'\).val\('(.+?)'\)")
STORAGE_SESSION_PATTERN = re.compile(r"localStorage\.setItem\('session',\s*'(.+?)'\)")
STORAGE_IDENTIFIANT_PATTERN = re.compile(
    r"localStorage\.setItem\('identifiant',\s*'(.+?)'\)"
)
STORAGE_STEP_PATTERN = re.compile(r"localStorage\.setItem\('step',\s*'(.+?)'\)")
STORAGE_PROGRESSION_PATTERN = re.compile(
    r"localStorage\.setItem\('progression',\s*'(.+?)'\)"
)
STORAGE_ANSWER_SCORES_PATTERN = re.compile(
    r"localStorage\.setItem\('trouvitudesReponses',\s*'([^']+)'\)"
)
QUESTION_PATTERN = re.compile(
    r'<p\b[^>]*\bid="question-label"[^>]*>(.*?)</p>', re.DOTALL
)
PROPOSITION_PATTERN = re.compile(
    r'<p\b[^>]*\bid="p-sub-bubble"[^>]*>(.*?)</p>', re.DOTALL
)
AKITUDE_IMAGE_PATTERN = re.compile(
    r'<img\b[^>]*\bid="akitude"[^>]*\bsrc="([^"]+)"', re.DOTALL
)
WIN_MESSAGE_PATTERN = re.compile(r'<span class="win-sentence">(.+?)<\/span>')
ALREADY_PLAYED_PATTERN = re.compile(r'let tokenDejaJoue = "([\w\s]+)";')
TIMES_SELECTED_PATTERN = re.compile(r'let timesSelected = "(\d+)";')
TIMES_PATTERN = re.compile(r'<span id="timesselected"><\/span>\s+([\w\s]+)<\/span>')
# Chrome/FlareSolverr JSON viewer wraps payload in a <pre>...</pre>
_PRE_JSON_PATTERN = re.compile(r"<pre[^>]*>(.*?)</pre>", re.DOTALL | re.IGNORECASE)


def parse_api_json(text: str):
    """
    Parse Akinator API JSON from a response body.

    Direct httpx usually returns raw JSON. FlareSolverr (and browsers) may return
    the same payload wrapped in an HTML JSON-viewer page with a ``<pre>`` block.
    """
    raw = (text or "").strip()
    if not raw:
        raise ValueError("Empty response body")

    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass

    pre = _PRE_JSON_PATTERN.search(raw)
    if pre:
        inner = html.unescape(pre.group(1)).strip()
        return json.loads(inner)

    # Fallback: first top-level object/array span in the document
    for opener, closer in (("{", "}"), ("[", "]")):
        start = raw.find(opener)
        end = raw.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(raw[start : end + 1])
            except json.JSONDecodeError:
                continue

    raise ValueError("No JSON object found in response body")


def parse_init_response_data(text: str) -> dict[str, object]:
    """Extract validated session and first-question fields from /game HTML."""
    session_m = STORAGE_SESSION_PATTERN.search(text) or SESSION_PATTERN.search(text)
    signature_m = SIGNATURE_PATTERN.search(text)
    identifiant_m = STORAGE_IDENTIFIANT_PATTERN.search(
        text
    ) or IDENTIFIANT_PATTERN.search(text)
    if not (session_m and identifiant_m):
        raise ValueError(
            "Response does not contain expected data: session or identifiant"
        )
    question_m = QUESTION_PATTERN.search(text)
    if not question_m:
        raise ValueError("Response does not contain expected data: question")
    proposition_m = PROPOSITION_PATTERN.search(text)
    if not proposition_m:
        raise ValueError("Response does not contain expected data: proposition message")
    image_m = AKITUDE_IMAGE_PATTERN.search(text)
    step_m = STORAGE_STEP_PATTERN.search(text)
    progression_m = STORAGE_PROGRESSION_PATTERN.search(text)
    scores_m = STORAGE_ANSWER_SCORES_PATTERN.search(text)
    return {
        "session": session_m.group(1),
        "signature": signature_m.group(1) if signature_m else None,
        "identifiant": identifiant_m.group(1),
        "question": html.unescape(question_m.group(1)),
        "proposition_message": html.unescape(proposition_m.group(1)),
        "step": step_m.group(1) if step_m else "0",
        "progression": progression_m.group(1) if progression_m else "0.00000",
        "akitude": image_m.group(1).rsplit("/", 1)[-1] if image_m else "defi.png",
        "scores": scores_m.group(1) if scores_m else None,
    }
