"""Shared base class and compiled regex patterns for sync and async Akinator."""

from __future__ import annotations

import html
import os
from typing import Any

import httpx

from ._backends.web import (
    AKITUDE_IMAGE_PATTERN,
    ALREADY_PLAYED_PATTERN,
    IDENTIFIANT_PATTERN,
    PROPOSITION_PATTERN,
    QUESTION_PATTERN,
    SESSION_PATTERN,
    SIGNATURE_PATTERN,
    STORAGE_ANSWER_SCORES_PATTERN,
    STORAGE_IDENTIFIANT_PATTERN,
    STORAGE_PROGRESSION_PATTERN,
    STORAGE_SESSION_PATTERN,
    STORAGE_STEP_PATTERN,
    TIMES_PATTERN,
    TIMES_SELECTED_PATTERN,
    WIN_MESSAGE_PATTERN,
    parse_api_json,
    parse_init_response_data,
)
from ._mood import parse_answer_scores as _parse_answer_scores
from ._state import GameStateMixin
from .exceptions import AkinatorServerError
from .solver import (
    DEFAULT_SOLVER_TIMEOUT_MS,
    normalize_solver_url,
)

__all__ = [
    "AKITUDE_IMAGE_PATTERN",
    "ALREADY_PLAYED_PATTERN",
    "IDENTIFIANT_PATTERN",
    "PROPOSITION_PATTERN",
    "QUESTION_PATTERN",
    "SESSION_PATTERN",
    "SIGNATURE_PATTERN",
    "STORAGE_ANSWER_SCORES_PATTERN",
    "STORAGE_IDENTIFIANT_PATTERN",
    "STORAGE_PROGRESSION_PATTERN",
    "STORAGE_SESSION_PATTERN",
    "STORAGE_STEP_PATTERN",
    "TIMES_PATTERN",
    "TIMES_SELECTED_PATTERN",
    "WIN_MESSAGE_PATTERN",
    "parse_api_json",
]

VALID_TRANSPORTS = {"auto", "web", "mobile"}


class _BaseAkinator(GameStateMixin):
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
        self._generation: int = 0
        self._start_failed: bool = False
        self._web_unusable: bool = False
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

    def _parse_init_response(self, text: str) -> None:
        """Extract session credentials and first question from the /game HTML response."""
        fields = parse_init_response_data(text)
        self.session = str(fields["session"])
        signature = fields["signature"]
        self.signature = str(signature) if signature is not None else None
        self.identifiant = str(fields["identifiant"])
        self.question = str(fields["question"])
        self.proposition_message = str(fields["proposition_message"])
        self.step = str(fields["step"])
        self._answer_depth = 0
        self.progression = str(fields["progression"])
        self.akitude = str(fields["akitude"])
        raw_scores = fields["scores"]
        self._answer_scores = _parse_answer_scores(raw_scores) if raw_scores else None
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
