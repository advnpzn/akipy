"""Pure request builders and response parsers for Akinator's mobile JSON API."""

from __future__ import annotations

import html
import math
from typing import Any

import httpx

from .._models import MobileStart
from ..exceptions import AkinatorServerError

MOBILE_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "Mozilla/5.0 (Linux; Android 14) Akinator",
}
THEME_SUBJECT = {"c": "1", "a": "14", "o": "2"}
GUESS_THRESHOLD = 80.0
_SOUNDLIKE_COMPLETIONS = {"SOUNDLIKE", "WARN - NO QUESTION"}
_RETRYABLE_START_COMPLETIONS = {
    "KO - REFUSED",
    "KO - BAD URL",
    "KO - MISSING PARAMETERS",
}


class RetryableStartRejection(AkinatorServerError):
    """A start rejection from one mobile candidate that may be retried elsewhere."""


def validate_step(value: Any, *, field: str = "step") -> str:
    if value is None:
        raise AkinatorServerError(f"Akinator response did not include a {field}")
    text = str(value).strip()
    try:
        numeric = int(text)
    except ValueError as exc:
        raise AkinatorServerError(
            f"Akinator response included an invalid {field}: {text!r}"
        ) from exc
    if numeric < 0:
        raise AkinatorServerError(
            f"Akinator response included an invalid {field}: {text!r}"
        )
    return text


def validate_progression(value: Any, *, field: str = "progression") -> str:
    if value is None:
        raise AkinatorServerError(f"Akinator response did not include a {field}")
    text = str(value).strip()
    try:
        numeric = float(text)
    except ValueError as exc:
        raise AkinatorServerError(
            f"Akinator response included an invalid {field}: {text!r}"
        ) from exc
    if not math.isfinite(numeric) or not 0.0 <= numeric <= 100.0:
        raise AkinatorServerError(
            f"Akinator response included an invalid {field}: {text!r}"
        )
    return text


def validate_identification(identification: Any) -> tuple[str, str, str]:
    if not isinstance(identification, dict):
        raise AkinatorServerError("Akinator response is missing identification data")
    session = str(identification.get("session") or "").strip()
    signature = str(identification.get("signature") or "").strip()
    channel_raw = identification.get("channel", 0)
    try:
        channel = str(int(str(channel_raw)))
    except ValueError as exc:
        raise AkinatorServerError(
            "Akinator response included an invalid channel"
        ) from exc
    if not session or not signature:
        raise AkinatorServerError("Akinator response is missing session data")
    return channel, session, signature


def new_session_params(child_mode: bool, uid: str) -> dict[str, str]:
    params = {
        "base": "0",
        "partner": "410",
        "premium": "0",
        "player": "Android-Phone",
        "uid": uid,
        "do_geoloc": "1",
        "prio": "0",
        "constraint": "ETAT<>'AV'",
        "channel": "0",
        "only_minibase": "0",
    }
    if child_mode:
        params["question_filter"] = "cat=1"
    return params


def state_params(channel: str, session: str, signature: str) -> dict[str, str]:
    return {
        "base": "0",
        "channel": channel,
        "session": session,
        "signature": signature,
    }


def parse_json_object(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError as exc:
        raise AkinatorServerError("Akinator mobile API returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise AkinatorServerError("Akinator mobile API returned a non-object response")
    return data


def check_completion(data: dict[str, Any], *, allow_soundlike: bool = False) -> str:
    completion = str(data.get("completion") or "")
    if completion == "KO - TIMEOUT":
        raise TimeoutError("The session has timed out.")
    if completion in _SOUNDLIKE_COMPLETIONS:
        if allow_soundlike:
            return "soundlike"
        raise AkinatorServerError(f"Akinator rejected the request: {completion}")
    if completion != "OK":
        raise AkinatorServerError(
            f"Akinator rejected the request: {completion or 'empty completion'}"
        )
    return "ok"


def parse_start_response(data: dict[str, Any]) -> MobileStart:
    completion = str(data.get("completion") or "")
    if completion == "KO - TIMEOUT":
        raise TimeoutError("The session has timed out.")
    if completion in _RETRYABLE_START_COMPLETIONS:
        raise RetryableStartRejection(
            f"Akinator rejected the start request: {completion}"
        )
    if check_completion(data) != "ok":
        raise AkinatorServerError("Akinator rejected the start request")
    parameters = data.get("parameters")
    if not isinstance(parameters, dict):
        raise AkinatorServerError("Akinator start response is missing parameters")
    channel, session, signature = validate_identification(
        parameters.get("identification")
    )
    step_information = parameters.get("step_information")
    if not isinstance(step_information, dict):
        raise AkinatorServerError("Akinator start response is incomplete")
    if step_information.get("question") is None:
        raise AkinatorServerError("Akinator start response is missing a question")
    validate_step(step_information.get("step"))
    validate_progression(step_information.get("progression"))
    return MobileStart(
        channel=channel,
        session=session,
        signature=signature,
        step_info=step_information,
    )


def parse_scores(info: dict[str, Any]) -> list[float] | None:
    raw = info.get("trouvitudes_reponses")
    if raw is None:
        raw = info.get("trouvitudesReponses")
    if not isinstance(raw, list) or len(raw) != 5:
        return None
    scores: list[float] = []
    try:
        for item in raw:
            value = item.get("reponse") if isinstance(item, dict) else item
            if value is None:
                return None
            scores.append(float(value))
    except (TypeError, ValueError):
        return None
    return scores


def parse_question_parameters(data: dict[str, Any]) -> dict[str, Any]:
    parameters = data.get("parameters")
    if not isinstance(parameters, dict):
        raise AkinatorServerError("Akinator response is missing parameters")
    if parameters.get("question") is None:
        raise AkinatorServerError("Akinator response did not include a question")
    validate_step(parameters.get("step"))
    validate_progression(parameters.get("progression"))
    return parameters


def parse_elements(data: dict[str, Any]) -> list[dict[str, Any]]:
    parameters = data.get("parameters")
    if not isinstance(parameters, dict):
        raise AkinatorServerError("Akinator list response is missing parameters")
    elements = parameters.get("elements") or []
    if isinstance(elements, dict):
        elements = [elements]
    if not isinstance(elements, list):
        raise AkinatorServerError("Akinator list response has invalid elements")
    result: list[dict[str, Any]] = []
    for item in elements:
        element = item.get("element") if isinstance(item, dict) else None
        if not isinstance(element, dict):
            element = item if isinstance(item, dict) else None
        if element is not None:
            result.append(element)
    return result


def parse_proposal(element: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(element, dict):
        return None
    element_id = str(element.get("id") or element.get("id_base") or "")
    if not element_id:
        return None
    return {
        "id": element_id,
        "blocked": str(element.get("valide_contrainte", "1")) == "0",
        "name": html.unescape(str(element.get("name") or "")),
        "description": html.unescape(str(element.get("description") or "")),
        "photo": element.get("absolute_picture_path") or None,
        "flag_photo": element.get("flag_photo"),
        "pseudo": element.get("pseudo"),
    }
