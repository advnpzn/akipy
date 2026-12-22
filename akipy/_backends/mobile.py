"""Pure request builders and response parsers for Akinator's mobile JSON API."""

from __future__ import annotations

import html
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
    identification = parameters.get("identification")
    step_information = parameters.get("step_information")
    if not isinstance(identification, dict) or not isinstance(step_information, dict):
        raise AkinatorServerError("Akinator start response is incomplete")
    session = str(identification.get("session") or "")
    signature = str(identification.get("signature") or "")
    question = step_information.get("question")
    if (
        not session
        or not signature
        or question is None
        or step_information.get("step") is None
    ):
        raise AkinatorServerError("Akinator start response is missing session data")
    return MobileStart(
        channel=str(identification.get("channel", 0)),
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
    step = parameters.get("step")
    if step is None:
        raise AkinatorServerError("Akinator response did not include a step")
    try:
        int(str(step))
    except ValueError as exc:
        raise AkinatorServerError("Akinator response included an invalid step") from exc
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
