"""Shared base class and compiled regex patterns for sync and async Akinator."""

from __future__ import annotations

import html
import json
import os
import re
from typing import Any

import httpx

from ._backends.mobile import (
    GUESS_THRESHOLD,
    MobileStart,
    parse_proposal,
    parse_scores,
)
from .dicts import THEME_ID, THEMES, LANG_MAP
from .exceptions import AkinatorServerError, InvalidLanguageError, InvalidThemeError
from .solver import (
    DEFAULT_SOLVER_TIMEOUT_MS,
    normalize_solver_url,
)

VALID_TRANSPORTS = {"auto", "web", "mobile"}

# Compiled once at import time, shared by both subclasses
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
# Chrome/FlareSolverr JSON viewer wraps payload in <pre>...</pre>
_PRE_JSON_PATTERN = re.compile(r"<pre[^>]*>(.*?)</pre>", re.DOTALL | re.IGNORECASE)

# The site's non-animated PNG fallback uses these mood transitions. The scores
# are supplied by /game and each question response, but the image name is not.
_MOOD_IMAGES = {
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


def _mood_for_score(score: float, step: int) -> str:
    if score >= (50 + step * 1.4 if step <= 30 else 92):
        return "confiant"
    if score >= (15 + step * 2.3 if step <= 30 else 85):
        return "serein+"
    if score >= (-15 + step * 3 if step <= 30 else 75):
        return "serein-"
    if score >= (-25 + step * 2.5 if step <= 30 else 50):
        return "inquiet+"
    return "inquiet-"


def _parse_answer_scores(value: Any) -> list[float] | None:
    try:
        scores = json.loads(value) if isinstance(value, str) else value
        if not isinstance(scores, list) or len(scores) != 5:
            return None
        return [float(score) for score in scores]
    except (TypeError, ValueError):
        return None


def parse_api_json(text: str) -> Any:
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


class _BaseAkinator:
    """Shared state and pure-Python logic for sync and async Akinator subclasses."""

    _validated_languages: set = set()

    def __init__(
        self,
        solver_url: str | None = None,
        solver_timeout: int = DEFAULT_SOLVER_TIMEOUT_MS,
        *,
        transport: str = "auto",
    ) -> None:
        if transport not in VALID_TRANSPORTS:
            raise ValueError("transport must be one of: 'auto', 'web', or 'mobile'")
        self.transport = transport
        self._active_transport: str | None = None
        self._mobile_base_urls: list[str] = []
        self._mobile_uri: str | None = None
        self._mobile_uid: str | None = None
        self._mobile_channel: str | None = None
        self._mobile_element_id: str = ""
        self._mobile_excluded_ids: set[str] = set()
        self._mobile_unusable: bool = False
        self._mobile_step_last: str = ""
        self.flag_photo: str | int | None = None
        self.photo: str | None = None
        self.pseudo: str | None = None
        self.uri: str | None = None
        self.theme: int | None = None
        self.session: str | None = None
        self.signature: str | None = None
        self.identifiant: str | None = None
        self.child_mode: bool = False
        self._child_mode_str: str = "false"
        self.lang: str | None = None
        self.available_themes: list[str] = []
        self.question: str | None = None
        self.progression: str | None = None
        self.step: str | None = None
        self._answer_depth: int | None = None
        self.akitude: str | None = None
        self._answer_scores: list[float] | None = None
        self._mood_states: list[str] = ["serein+"]
        self._akitude_history: list[str] = ["serein_2"]
        self.step_last_proposition: str = ""
        self.finished: bool = False
        self.win: bool = False
        self.no_question: bool = False
        self.child_mode_blocked: bool = False
        self.soundlike: bool = False
        self.id_proposition: str = ""
        self.name_proposition: str = ""
        self.description_proposition: str = ""
        self.proposition_message: str = ""
        self.completion: str = "OK"
        # Sync and async subclasses use different httpx client types
        self.client: Any = None
        # Optional challenge solver (FlareSolverr / TRAWL / compatible):
        # constructor arg wins; else AKIPY_SOLVER_URL or AKIPY_FLARESOLVERR_URL env
        raw_solver = (
            solver_url
            if solver_url is not None
            else os.environ.get("AKIPY_SOLVER_URL")
            or os.environ.get("AKIPY_FLARESOLVERR_URL")
        )
        self.solver_url: str | None = normalize_solver_url(raw_solver)
        self.solver_timeout: int = solver_timeout

        # Aliases for older parameter names
        self.flaresolverr_url = self.solver_url
        self.flaresolverr_timeout = self.solver_timeout

    @property
    def active_transport(self) -> str | None:
        """Transport pinned for the current game, or None before a successful start."""
        return self._active_transport

    @staticmethod
    def _start_order(transport: str) -> tuple[str, ...]:
        if transport == "auto":
            return ("mobile", "web")
        return (transport,)

    def _reset_start_state(self) -> None:
        self._active_transport = None
        self.flag_photo = None
        self.photo = None
        self.pseudo = None
        self.session = None
        self.signature = None
        self.identifiant = None
        self.question = None
        self.progression = None
        self.step = None
        self._answer_depth = None
        self.akitude = None
        self._answer_scores = None
        self._mood_states = ["serein+"]
        self._akitude_history = ["serein_2"]
        self.step_last_proposition = ""
        self.finished = False
        self.win = False
        self.no_question = False
        self.child_mode_blocked = False
        self.soundlike = False
        self.id_proposition = ""
        self.name_proposition = ""
        self.description_proposition = ""
        self.proposition_message = ""
        self.completion = "OK"
        self._mobile_base_urls = []
        self._mobile_uri = None
        self._mobile_uid = None
        self._mobile_channel = None
        self._mobile_element_id = ""
        self._mobile_excluded_ids = set()
        self._mobile_unusable = False
        self._mobile_step_last = ""

    def _apply_mobile_start(self, start: MobileStart) -> None:
        self._mobile_channel = start.channel
        self.session = start.session
        self.signature = start.signature
        self.identifiant = self._mobile_uid
        step_info = start.step_info
        question = step_info.get("question")
        if question is None:
            raise AkinatorServerError(
                "Akinator start response did not include a question"
            )
        self.question = html.unescape(str(question))
        self.step = str(step_info.get("step", "0"))
        self.progression = str(step_info.get("progression", "0.00000"))
        self.akitude = "defi.png"
        self._mood_states = ["serein+"]
        self._akitude_history = ["defi"]
        self._answer_scores = parse_scores(step_info)
        self._answer_depth = 0
        self.proposition_message = "I think of"
        self._mobile_excluded_ids = set()
        self._mobile_element_id = ""
        self._mobile_step_last = ""
        self._mobile_unusable = False
        self.finished = False
        self.win = False
        self.no_question = False
        self.child_mode_blocked = False
        self.soundlike = False
        self.id_proposition = ""
        self.name_proposition = ""
        self.description_proposition = ""
        self.photo = None
        self.flag_photo = None
        self.pseudo = None
        self.completion = "OK"

    def _apply_mobile_question(
        self,
        parameters: dict[str, Any],
        *,
        answer_index: int | None = None,
        going_back: bool = False,
    ) -> None:
        question = parameters.get("question")
        if question is None:
            raise AkinatorServerError("Akinator response did not include a question")
        if going_back:
            self._restore_akitude()
        elif answer_index is not None:
            self._advance_akitude(answer_index)
        self.question = html.unescape(str(question))
        if parameters.get("step") is not None:
            self.step = str(parameters["step"])
        if parameters.get("progression") is not None:
            self.progression = str(parameters["progression"])
        self.finished = False
        self.win = False
        self.no_question = False
        self.child_mode_blocked = False
        self.soundlike = False
        self.id_proposition = ""
        self.name_proposition = ""
        self.description_proposition = ""
        self.photo = None
        self.flag_photo = None
        self.pseudo = None
        self._mobile_element_id = ""
        scores = parse_scores(parameters)
        if scores is not None:
            self._answer_scores = scores
        elif answer_index is not None or going_back:
            self._answer_scores = None
        self.completion = "OK"

    def _apply_mobile_proposal(self, proposal: dict[str, Any]) -> None:
        if proposal["blocked"]:
            self._show_proposal_akitude()
            self.child_mode_blocked = True
            self.finished = True
            self.win = False
            self.no_question = False
            self.soundlike = False
            self.id_proposition = ""
            self.name_proposition = ""
            self.description_proposition = ""
            self.pseudo = None
            self.photo = None
            self.flag_photo = None
            self.completion = "OK"
            return
        self._mobile_element_id = proposal["id"]
        self.id_proposition = proposal["id"]
        self.name_proposition = proposal["name"]
        self.description_proposition = proposal["description"]
        self.photo = proposal["photo"]
        self.flag_photo = proposal["flag_photo"]
        self.pseudo = proposal["pseudo"]
        self._show_proposal_akitude()
        self.win = True
        self.finished = False
        self.no_question = False
        self.child_mode_blocked = False
        self.soundlike = False
        self.step_last_proposition = str(self.step or "")
        self._mobile_step_last = str(self.step or "")
        self.completion = "OK"

    def _apply_mobile_soundlike(self, completion: str) -> None:
        self.finished = True
        self.win = False
        self.no_question = False
        self.child_mode_blocked = False
        self.soundlike = True
        self.id_proposition = ""
        self.name_proposition = ""
        self.description_proposition = ""
        self.pseudo = None
        self.photo = None
        self.flag_photo = None
        self._mobile_element_id = ""
        self.completion = completion or "SOUNDLIKE"

    def _mobile_guess_due(self) -> bool:
        try:
            return float(self.progression or 0) >= GUESS_THRESHOLD
        except (TypeError, ValueError):
            return False

    def _apply_mobile_candidate(self, element: dict[str, Any]) -> bool:
        proposal = parse_proposal(element)
        if proposal is None or proposal["id"] in self._mobile_excluded_ids:
            return False
        self._apply_mobile_proposal(proposal)
        return True

    def _set_region(self, lang: str, mode: str) -> None:
        """Resolve and validate language purely from local dicts — no network call."""
        if len(lang) > 2:
            lang = LANG_MAP.get(lang, lang)
        else:
            if lang not in LANG_MAP.values():
                raise InvalidLanguageError(lang)
        self.uri = f"https://{lang}.akinator.com"
        self.lang = lang
        self.available_themes = THEMES.get(lang, [])

        if mode not in self.available_themes:
            raise InvalidThemeError(
                f'Mode "{mode}" is not available in the selected language'
            )

        self.selected_theme = self.available_themes.index(mode)
        self.theme = THEME_ID.get(self.available_themes[self.selected_theme], None)

    def _parse_init_response(self, text: str) -> None:
        """Extract session credentials and first question from the /game HTML response."""
        session_m = STORAGE_SESSION_PATTERN.search(text) or SESSION_PATTERN.search(text)
        signature_m = SIGNATURE_PATTERN.search(text)
        identifiant_m = STORAGE_IDENTIFIANT_PATTERN.search(
            text
        ) or IDENTIFIANT_PATTERN.search(text)
        if not (session_m and identifiant_m):
            raise ValueError(
                "Response does not contain expected data: session or identifiant"
            )
        self.session = session_m.group(1)
        self.signature = signature_m.group(1) if signature_m else None
        self.identifiant = identifiant_m.group(1)

        question_m = QUESTION_PATTERN.search(text)
        if not question_m:
            raise ValueError("Response does not contain expected data: question")
        self.question = html.unescape(question_m.group(1))

        proposition_m = PROPOSITION_PATTERN.search(text)
        if not proposition_m:
            raise ValueError(
                "Response does not contain expected data: proposition message"
            )
        self.proposition_message = html.unescape(proposition_m.group(1))

        image_m = AKITUDE_IMAGE_PATTERN.search(text)
        step_m = STORAGE_STEP_PATTERN.search(text)
        progression_m = STORAGE_PROGRESSION_PATTERN.search(text)
        self.step = step_m.group(1) if step_m else "0"
        self._answer_depth = 0
        self.progression = progression_m.group(1) if progression_m else "0.00000"
        self.akitude = image_m.group(1).rsplit("/", 1)[-1] if image_m else "defi.png"
        scores_m = STORAGE_ANSWER_SCORES_PATTERN.search(text)
        self._answer_scores = (
            _parse_answer_scores(scores_m.group(1)) if scores_m else None
        )
        self._mood_states = ["serein+"]
        self._akitude_history = [self.akitude.removesuffix(".png")]
        self.win = False
        self.finished = False
        self.no_question = False
        self.child_mode_blocked = False
        self.soundlike = False
        self.step_last_proposition = ""
        self.completion = "OK"

    def _base_data(self) -> dict:
        """Common form fields shared across answer/back/exclude requests."""
        data = {
            "step": self.step,
            "progression": self.progression,
            "sid": self.theme,
            "cm": self._child_mode_str,
            "session": self.session,
        }
        if self.signature is not None:
            data["signature"] = self.signature
        return data

    def _update(self, action: str, resp: dict) -> None:
        if action == "answer":
            self.win = False
            self.no_question = False
            self.id_proposition = ""
            self.akitude = resp.get("akitude", self.akitude)
            self.step = resp.get("step", self.step)
            self.progression = resp.get("progression", self.progression)
            self.question = html.unescape(resp.get("question", ""))
        elif action == "win":
            self.win = True
            self.step_last_proposition = str(resp.get("step", self.step or ""))
            self.id_proposition = resp.get("id_proposition", "")
            self.name_proposition = html.unescape(resp.get("name_proposition", ""))
            self.description_proposition = html.unescape(
                resp.get("description_proposition", "")
            )
            self.pseudo = resp.get("pseudo", "")
            self.flag_photo = resp.get("flag_photo", "")
            self.photo = resp.get("photo", "")
            self.progression = resp.get("progression", self.progression)
            self.step = resp.get("step", self.step)
            self.akitude = resp.get("akitude", self.akitude)
            self.no_question = str(resp.get("no_question", "0")) == "1"
            self.child_mode_blocked = str(resp.get("valide_contrainte", "1")) == "0"
            if self.child_mode_blocked:
                self.win = False
                self.finished = True
                self.id_proposition = ""
                self.name_proposition = ""
                self.description_proposition = ""
                self.pseudo = None
                self.photo = None
                self.flag_photo = None
        else:
            raise NotImplementedError(f"Unable to handle action: {action}")

    def _advance_akitude(self, answer_index: int) -> None:
        if self._answer_scores is None:
            return
        score = self._answer_scores[answer_index]
        previous = self._mood_states[-1]
        target = _mood_for_score(score, int(self.step or 0))
        image = _MOOD_IMAGES.get(f"{previous}:{target}", "serein_2")
        if (
            score - float(self.progression or 0) >= 10
            and previous == target == "inquiet-"
        ):
            image = "inquiet"
        if image == self._akitude_history[-1]:
            if image == "serein_1":
                image = "serein_2"
            elif image == "serein_2":
                image = "serein_1"
        self._mood_states.append(target)
        self._akitude_history.append(image)
        self.akitude = f"{image}.png"

    def _show_proposal_akitude(self) -> None:
        self.akitude = (
            "espoir_anxieux.png"
            if self._mood_states[-1].startswith("inquiet")
            else "confiant.png"
        )

    def _restore_akitude(self) -> None:
        if len(self._mood_states) > 1:
            self._mood_states.pop()
        if len(self._akitude_history) > 1:
            self._akitude_history.pop()
        self.akitude = f"{self._akitude_history[-1]}.png"

    def handle_response(
        self,
        resp: httpx.Response,
        *,
        answer_index: int | None = None,
        going_back: bool = False,
    ) -> None:
        """Parse an API response and update game state. Used by both sync and async paths."""
        resp.raise_for_status()
        raw_text = getattr(resp, "text", "")
        text = raw_text if isinstance(raw_text, str) else ""

        data: Any
        try:
            if text.strip():
                data = parse_api_json(text)
            else:
                # No usable body string: unit-test mocks often only set .json()
                data = resp.json()
        except Exception as e:
            if "A technical problem has occurred." in text:
                raise RuntimeError(
                    f"A technical problem has occurred. Response: {text[:500]}"
                ) from e
            content_type = getattr(resp, "headers", {}).get("content-type", "")
            if not isinstance(content_type, str):
                content_type = ""
            content_type = content_type.lower()
            if "text/html" in content_type or "<html" in text.lower():
                raise RuntimeError(
                    f"Server returned HTML instead of JSON. This typically means the session has expired "
                    f"or there was a server error. Response preview: {text[:500]}"
                ) from e
            raise RuntimeError(
                f"Failed to parse JSON response. Error: {e}. "
                f"Response (first 500 chars): {text[:500]}"
            ) from e

        if isinstance(data, list) and len(data) == 0:
            raise RuntimeError("No more characters available to propose")
        if not isinstance(data, dict):
            raise RuntimeError(
                f"Unexpected response type: {type(data).__name__}. Response: {data}"
            )

        if "completion" not in data:
            if "question" not in data and "id_proposition" not in data:
                raise AkinatorServerError("Akinator returned no game result")
            data["completion"] = self.completion
        if data["completion"] == "KO - TIMEOUT":
            raise TimeoutError("The session has timed out.")
        if data["completion"] == "KO":
            raise AkinatorServerError(
                "Akinator rejected the game request (session expired or game state out of sync)"
            )
        if going_back:
            self._restore_akitude()
        elif "id_proposition" in data:
            self._show_proposal_akitude()
        elif answer_index is not None:
            self._advance_akitude(answer_index)
        if "trouvitudesReponses" in data:
            self._answer_scores = _parse_answer_scores(data["trouvitudesReponses"])
        elif answer_index is not None or going_back:
            self._answer_scores = None
        if data["completion"] == "SOUNDLIKE":
            self.finished = True
            self.win = False
            self.soundlike = True
        elif "id_proposition" in data:
            self._update(action="win", resp=data)
        else:
            self._update(action="answer", resp=data)
        self.completion = data["completion"]

    def handle_soundlike_transition(self, resp: httpx.Response) -> None:
        """Handle the terminal /exclude response when no questions remain."""
        resp.raise_for_status()
        try:
            data = parse_api_json(resp.text)
        except ValueError as e:
            raise AkinatorServerError(
                "Akinator returned an invalid terminal response"
            ) from e
        if (
            not isinstance(data, dict)
            or data.get("completion") == "KO"
            or "step" not in data
        ):
            raise AkinatorServerError("Akinator rejected the terminal game request")
        self.step = data["step"]
        self.win = False
        self.finished = True
        self.soundlike = True
        self.id_proposition = ""
        self.completion = "SOUNDLIKE"

    def defeat(self):
        self.finished = True
        self.win = False
        self.akitude = "deception.png"
        self.id_proposition = ""
        # TODO: Get the correct defeat message in the user's language
        self.question = (
            "Bravo, you have defeated me !\nShare your feat with your friends"
        )
        self.progression = "100.00000"
        return self

    @property
    def confidence(self) -> float:
        return float(self.progression or 0) / 100

    @property
    def akitude_url(self) -> str:
        return f"{self.uri}/assets/img/akitudes_670x1096/{self.akitude}"

    @property
    def akinator_image_url(self) -> str:
        """URL of the current non-animated PNG fallback image for Akinator."""
        return self.akitude_url

    def __str__(self) -> str:
        if self.win and not self.finished:
            return f"{self.proposition_message} {self.name_proposition} ({self.description_proposition})"
        return self.question or ""

    def __repr__(self) -> str:
        return f"Akinator(question={self.question!r}, step={self.step}, progression={self.progression})"
