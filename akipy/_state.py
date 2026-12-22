"""Shared lifecycle, region, mobile-transition, and mood state rules."""

from __future__ import annotations

import html
from typing import Any

from ._backends.mobile import GUESS_THRESHOLD, parse_proposal, parse_scores
from ._mood import MOOD_IMAGES, mood_for_score
from ._models import MobileStart
from .dicts import LANG_MAP, THEME_ID, THEMES
from .exceptions import (
    AkinatorServerError,
    GameStateUnknownError,
    InvalidLanguageError,
    InvalidThemeError,
)


class GameStateMixin:
    """State transitions shared by sync and async Akinator clients."""

    transport: str
    _active_transport: str | None
    _start_failed: bool
    _generation: int
    flag_photo: str | int | None
    photo: str | None
    pseudo: str | None
    uri: str | None
    theme: int | None
    session: str | None
    signature: str | None
    identifiant: str | None
    child_mode: bool
    lang: str | None
    available_themes: list[str]
    selected_theme: int
    question: str | None
    progression: str | None
    step: str | None
    _answer_depth: int | None
    akitude: str | None
    _answer_scores: list[float] | None
    _mood_states: list[str]
    _akitude_history: list[str]
    step_last_proposition: str
    finished: bool
    win: bool
    no_question: bool
    child_mode_blocked: bool
    soundlike: bool
    id_proposition: str
    name_proposition: str
    description_proposition: str
    proposition_message: str
    completion: str
    _mobile_base_urls: list[str]
    _mobile_uri: str | None
    _mobile_uid: str | None
    _mobile_channel: str | None
    _mobile_element_id: str
    _mobile_excluded_ids: set[str]
    _mobile_unusable: bool
    _mobile_step_last: str

    @property
    def active_transport(self) -> str | None:
        """Transport pinned for the current game, or None before a successful start."""
        return self._active_transport

    def _ensure_game_actionable(self) -> None:
        if self._start_failed:
            raise GameStateUnknownError(
                "The last start_game() attempt failed; start a new game."
            )

    @staticmethod
    def _start_order(transport: str) -> tuple[str, ...]:
        if transport == "auto":
            return ("mobile", "web")
        return (transport,)

    def _reset_start_state(self) -> None:
        self._generation += 1
        self._active_transport = None
        self._start_failed = False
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
        if step_info.get("step") is None:
            raise AkinatorServerError("Akinator start response did not include a step")
        self.question = html.unescape(str(question))
        self.step = str(step_info["step"])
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
        step = parameters.get("step")
        if step is None:
            raise AkinatorServerError("Akinator response did not include a step")
        try:
            int(str(step))
        except ValueError as exc:
            raise AkinatorServerError(
                "Akinator response included an invalid step"
            ) from exc
        if going_back:
            self._restore_akitude()
        elif answer_index is not None:
            self._advance_akitude(answer_index)
        self.question = html.unescape(str(question))
        self.step = str(step)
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

    @staticmethod
    def _resolve_region(lang: str, mode: str) -> tuple[str, list[str], int, int | None]:
        """Validate and normalize language/theme without mutating game state."""
        normalized = LANG_MAP.get(lang, lang) if len(lang) > 2 else lang
        if normalized not in LANG_MAP.values():
            raise InvalidLanguageError(lang)
        available = THEMES.get(normalized, [])
        if mode not in available:
            raise InvalidThemeError(
                f'Mode "{mode}" is not available in the selected language'
            )
        selected = available.index(mode)
        return normalized, available, selected, THEME_ID.get(available[selected])

    def _set_region(self, lang: str, mode: str) -> None:
        """Resolve and validate language purely from local dicts — no network call."""
        normalized, available, selected, theme_id = self._resolve_region(lang, mode)
        self.uri = f"https://{normalized}.akinator.com"
        self.lang = normalized
        self.available_themes = available
        self.selected_theme = selected
        self.theme = theme_id

    def _advance_akitude(self, answer_index: int) -> None:
        if self._answer_scores is None:
            return
        score = self._answer_scores[answer_index]
        previous = self._mood_states[-1]
        target = mood_for_score(score, int(self.step or 0))
        image = MOOD_IMAGES.get(f"{previous}:{target}", "serein_2")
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
