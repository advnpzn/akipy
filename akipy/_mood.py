"""Mood-image selection shared by the web and mobile game state transitions."""

from __future__ import annotations

import json
from typing import Any

# The site's non-animated PNG fallback uses these mood transitions. The scores
# are supplied by /game and each question response, but the image name is not.
MOOD_IMAGES = {
    "confiant:confiant": "mobile",
    "confiant:serein+": "surprise",
    "confiant:serein-": "surprise",
    "confiant:inquiet+": "surprise",
    "confiant:inquiet-": "surprise",
    "serein+:serein+": "serein_1",
    "serein+:serein-": "concentration",
    "serein-:serein-": "serein_2",
    "serein-:serein+": "inspiration_legere",
    "serein+:inquiet+": "surprise",
    "serein+:inquiet-": "surprise",
    "serein-:inquiet+": "concentration",
    "serein-:inquiet-": "surprise",
    "inquiet+:serein+": "inspiration_forte",
    "inquiet+:serein-": "concentration",
    "inquiet-:serein+": "inspiration_forte",
    "inquiet-:serein-": "inspiration_forte",
    "inquiet+:inquiet+": "inquiet",
    "inquiet+:inquiet-": "leger_decouragement",
    "inquiet-:inquiet+": "concentration_intense",
    "inquiet-:inquiet-": "decouragement",
    "serein+:confiant": "inspiration_forte",
    "serein-:confiant": "inspiration_forte",
    "inquiet+:confiant": "inspiration_forte",
    "inquiet-:confiant": "inspiration_forte",
}


def mood_for_score(score: float, step: int) -> str:
    if score >= (50 + step * 1.4 if step <= 30 else 92):
        return "confiant"
    if score >= (15 + step * 2.3 if step <= 30 else 85):
        return "serein+"
    if score >= (-15 + step * 3 if step <= 30 else 75):
        return "serein-"
    if score >= (-25 + step * 2.5 if step <= 30 else 50):
        return "inquiet+"
    return "inquiet-"


def parse_answer_scores(value: Any) -> list[float] | None:
    try:
        scores = json.loads(value) if isinstance(value, str) else value
        if not isinstance(scores, list) or len(scores) != 5:
            return None
        return [float(score) for score in scores]
    except (TypeError, ValueError):
        return None
