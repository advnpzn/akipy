"""Tests for the mobile JSON transport, auto fallback, and recovery contracts."""

from __future__ import annotations

import httpx
import pytest

from akipy import (
    Akinator,
    AkinatorServerError,
    CloudflareBlockedError,
    GameStateUnknownError,
    InvalidLanguageError,
    InvalidThemeError,
    StartGameError,
)
from akipy._backends import directory
from akipy._backends.directory import ServerDirectory, parse_instances
from akipy.async_akinator import Akinator as AsyncAkinator
from akipy.exceptions import CantGoBackAnyFurther, InvalidChoiceError, SolverError

INSTANCES_XML = """<?xml version="1.0" encoding="utf-8"?>
<RESULT><PARAMETERS>
  <INSTANCE>
    <LANGUAGE><LANG_ID>en</LANG_ID></LANGUAGE>
    <SUBJECT><SUBJ_ID>1</SUBJ_ID></SUBJECT>
    <URL_BASE_WS>https://srv.test/ws</URL_BASE_WS>
    <CANDIDATS><URL>https://srv2.test/ws</URL></CANDIDATS>
  </INSTANCE>
  <INSTANCE>
    <LANGUAGE><LANG_ID>de</LANG_ID></LANGUAGE>
    <SUBJECT><SUBJ_ID>14</SUBJ_ID></SUBJECT>
    <URL_BASE_WS>https://srv-de.test/ws</URL_BASE_WS>
  </INSTANCE>
</PARAMETERS></RESULT>
"""

WEB_GAME_HTML = """
<img id="akitude" src="/assets/img/akitudes_670x1096/serein_2.png" alt="akitude"/>
<div class="bubble-body"><p class="question-text"
 id="question-label">Is your character real?</p></div>
<div class="sub-bubble-propose"><p id="p-sub-bubble">I think of</p></div>
<script>
localStorage.setItem('step', '1');
localStorage.setItem('progression', '0');
localStorage.setItem('trouvitudesReponses', '[20, 0, 0, 0, 0]');
localStorage.setItem('session', 'web_session');
localStorage.setItem('identifiant', 'web_identifiant');
</script>
"""


@pytest.fixture(autouse=True)
def clear_directory_cache():
    directory.clear_cache()
    yield
    directory.clear_cache()


class FakeMobileServer:
    def __init__(
        self,
        *,
        instances_status: int = 200,
        new_session_fail: bool = False,
        list_fail: bool = False,
        exclusion_fail: bool = False,
        continuation_fail: bool = False,
        continuation_soundlike: bool = False,
        two_candidates: bool = False,
        blocked_candidate: bool = False,
        new_session_status: int = 200,
        new_session_completion: str = "OK",
        truncated_new_session: bool = False,
        malformed_list: bool = False,
        malformed_answer_no_step: bool = False,
        new_session_step: str = "0",
        new_session_progression: str = "0.00000",
        answer_progression: str = "90.00000",
    ) -> None:
        self.instances_status = instances_status
        self.new_session_fail = new_session_fail
        self.list_fail = list_fail
        self.exclusion_fail = exclusion_fail
        self.continuation_fail = continuation_fail
        self.continuation_soundlike = continuation_soundlike
        self.two_candidates = two_candidates
        self.blocked_candidate = blocked_candidate
        self.new_session_status = new_session_status
        self.new_session_completion = new_session_completion
        self.truncated_new_session = truncated_new_session
        self.malformed_list = malformed_list
        self.malformed_answer_no_step = malformed_answer_no_step
        self.new_session_step = new_session_step
        self.new_session_progression = new_session_progression
        self.answer_progression = answer_progression
        self.requests: list[tuple[str, str, str, dict[str, str]]] = []
        self.answer_calls = 0
        self.list_calls = 0
        self.exclusion_calls = 0
        self.choice_element: str | None = None

    @staticmethod
    def _json(request: httpx.Request, data: dict, status: int = 200):
        return httpx.Response(status, json=data, request=request)

    @staticmethod
    def _question(
        question: str, step: str, progression: str = "0.00000", scores=None
    ) -> dict:
        return {
            "question": question,
            "step": step,
            "progression": progression,
            "trouvitudes_reponses": [
                {"reponse": str(score)} for score in (scores or [20, 0, 0, 0, 0])
            ],
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path
        params = dict(request.url.params)
        self.requests.append((request.method, host, path, params))

        if host == "global3.akinator.com":
            if self.instances_status != 200:
                return httpx.Response(
                    self.instances_status, text="directory down", request=request
                )
            return httpx.Response(200, text=INSTANCES_XML, request=request)

        if host != "srv.test":
            return httpx.Response(404, text="unknown host", request=request)

        endpoint = path.rsplit("/", 1)[-1]
        if endpoint == "new_session":
            if self.truncated_new_session:
                return httpx.Response(200, text='{"completion":', request=request)
            if self.new_session_status != 200:
                return httpx.Response(
                    self.new_session_status,
                    text="new session failed",
                    request=request,
                )
            if self.new_session_fail or self.new_session_completion != "OK":
                completion = (
                    "KO - TECHNICAL ERROR"
                    if self.new_session_fail
                    else self.new_session_completion
                )
                return self._json(request, {"completion": completion})
            return self._json(
                request,
                {
                    "completion": "OK",
                    "parameters": {
                        "identification": {
                            "channel": 0,
                            "session": "s1",
                            "signature": "sig1",
                        },
                        "step_information": {
                            **self._question("First?", "0"),
                            "step": self.new_session_step,
                            "progression": self.new_session_progression,
                        },
                    },
                },
            )
        if endpoint == "answer":
            if params.get("step") == "-1":
                if self.continuation_fail:
                    return httpx.Response(
                        500, text="continuation failed", request=request
                    )
                if self.continuation_soundlike:
                    return self._json(request, {"completion": "WARN - NO QUESTION"})
                return self._json(
                    request,
                    {
                        "completion": "OK",
                        "parameters": self._question("After exclude?", "1", "90.00000"),
                    },
                )
            self.answer_calls += 1
            step = str(int(params.get("step", "0")) + 1)
            question = "Second?" if self.answer_calls == 1 else "Third?"
            parameters = self._question(question, step, self.answer_progression)
            if self.malformed_answer_no_step:
                parameters.pop("step")
            return self._json(
                request,
                {"completion": "OK", "parameters": parameters},
            )
        if endpoint == "list":
            self.list_calls += 1
            if self.list_fail:
                return httpx.Response(503, text="list unavailable", request=request)
            if self.malformed_list:
                return self._json(
                    request,
                    {"completion": "OK", "parameters": "not-an-object"},
                )
            elements = [
                {
                    "element": {
                        "id": "1",
                        "name": "First Guess",
                        "description": "First description",
                        "valide_contrainte": "0" if self.blocked_candidate else "1",
                        "absolute_picture_path": "https://photos.clarinea.fr/guess1.jpg",
                        "flag_photo": 0,
                        "pseudo": "tester",
                    }
                }
            ]
            if self.two_candidates:
                elements.append(
                    {
                        "element": {
                            "id": "2",
                            "name": "Second Guess",
                            "description": "Second description",
                            "valide_contrainte": "1",
                            "absolute_picture_path": "https://photos.clarinea.fr/guess2.jpg",
                            "flag_photo": 0,
                            "pseudo": "tester",
                        }
                    }
                )
            return self._json(
                request,
                {"completion": "OK", "parameters": {"elements": elements}},
            )
        if endpoint == "cancel_answer":
            return self._json(
                request,
                {
                    "completion": "OK",
                    "parameters": self._question("First?", "0"),
                },
            )
        if endpoint == "exclusion":
            self.exclusion_calls += 1
            if self.exclusion_fail:
                return self._json(request, {"completion": "KO - TECHNICAL ERROR"})
            return self._json(request, {"completion": "OK"})
        if endpoint == "choice":
            self.choice_element = params.get("element")
            return self._json(request, {"completion": "OK"})
        return httpx.Response(404, request=request)


def mobile_requests(server: FakeMobileServer, endpoint: str):
    return [
        params
        for _, host, path, params in server.requests
        if host == "srv.test" and path.endswith("/" + endpoint)
    ]


def test_default_auto_uses_mobile_and_preserves_images():
    server = FakeMobileServer()
    with Akinator() as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game(child_mode=True)
        assert aki.active_transport == "mobile"
        assert aki.uri == "https://en.akinator.com"
        assert (aki.session, aki.signature) == ("s1", "sig1")
        assert aki.identifiant
        assert aki.question == "First?"
        assert aki.akitude == "defi.png"
        assert aki.akitude_url == (
            "https://en.akinator.com/assets/img/akitudes_670x1096/defi.png"
        )
        assert mobile_requests(server, "new_session")[0]["question_filter"] == "cat=1"

        aki.answer("yes")
        assert aki.win is True
        assert aki.name_proposition == "First Guess"
        assert aki.id_proposition == "1"
        assert aki.photo == "https://photos.clarinea.fr/guess1.jpg"
        assert aki.akitude == "confiant.png"

        aki.choose()
        assert aki.finished is True and aki.win is True
        assert aki.akitude == "triomphe.png"
        assert aki.progression == "100.00000"
        assert server.choice_element == "1"

    endpoints = [
        path.rsplit("/", 1)[-1]
        for _, host, path, _ in server.requests
        if host == "srv.test"
    ]
    assert endpoints == ["new_session", "answer", "list", "choice"]


def test_mobile_back_restores_previous_question_and_image():
    server = FakeMobileServer()
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game()
        aki.answer("yes")
        assert aki.step == "1" and aki.akitude == "confiant.png"
        aki.back()
        assert aki.question == "First?"
        assert aki.step == "0"
        assert aki.akitude == "defi.png"
        with pytest.raises(CantGoBackAnyFurther):
            aki.back()


def test_mobile_exclude_sequence_skips_rejected_candidate():
    server = FakeMobileServer(two_candidates=True)
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game()
        aki.answer("yes")
        assert aki.win and aki.id_proposition == "1"

        aki.exclude()
        assert aki.win is False
        assert aki.question == "After exclude?"
        assert mobile_requests(server, "exclusion")[0]["element"] == "1"
        continuation = [
            params
            for params in mobile_requests(server, "answer")
            if params.get("step") == "-1"
        ]
        assert continuation and continuation[0]["answer"] == "-1"

        aki.answer("yes")
        assert aki.win is True
        assert aki.id_proposition == "2"
        assert aki.name_proposition == "Second Guess"
        aki.choose()
        assert server.choice_element == "2"


def test_mobile_list_failure_keeps_accepted_answer_usable():
    server = FakeMobileServer(list_fail=True)
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game()
        aki.answer("yes")
        assert aki.question == "Second?"
        assert aki.step == "1"
        assert aki.win is False
        assert aki.completion == "OK"
        assert server.list_calls == 1

        server.list_fail = False
        aki.answer("no")
        assert aki.win is True
        assert aki.name_proposition == "First Guess"


def test_mobile_exclusion_continuation_failure_marks_state_unknown():
    server = FakeMobileServer()
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game()
        aki.answer("yes")
        server.continuation_fail = True
        with pytest.raises(GameStateUnknownError):
            aki.exclude()
        assert server.exclusion_calls == 1
        with pytest.raises(GameStateUnknownError):
            aki.answer("yes")
        with pytest.raises(GameStateUnknownError):
            aki.exclude()
        assert server.exclusion_calls == 1


def test_mobile_exclusion_rejection_marks_state_unknown_and_keeps_id_unconfirmed():
    server = FakeMobileServer(exclusion_fail=True)
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game()
        aki.answer("yes")
        with pytest.raises(GameStateUnknownError):
            aki.exclude()
        assert aki._mobile_excluded_ids == set()
        assert server.exclusion_calls == 1


def test_mobile_invalid_choice_stays_local():
    server = FakeMobileServer()
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game()
        with pytest.raises(InvalidChoiceError):
            aki.answer("maybe")
        assert not mobile_requests(server, "answer")


def test_auto_falls_back_to_web_when_mobile_start_fails(mocker):
    server = FakeMobileServer(new_session_fail=True)
    web_response = httpx.Response(
        200,
        text=WEB_GAME_HTML,
        request=httpx.Request("POST", "https://en.akinator.com/game"),
    )
    request = mocker.patch("akipy.akinator.request_handler", return_value=web_response)
    with Akinator() as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game()
        assert aki.active_transport == "web"
        assert aki.session == "web_session"
        assert request.call_count == 1
        # Once pinned to web, gameplay stays on the website.
        answer_response = httpx.Response(
            200,
            json={
                "completion": "OK",
                "step": "2",
                "progression": "12",
                "question": "Web next?",
            },
            request=httpx.Request("POST", "https://en.akinator.com/answer"),
        )
        request.return_value = answer_response
        aki.answer("yes")
        assert aki.question == "Web next?"


def test_auto_both_transports_fail_raises_start_game_error(mocker):
    server = FakeMobileServer(instances_status=500)
    mocker.patch(
        "akipy.akinator.request_handler",
        side_effect=CloudflareBlockedError("blocked"),
    )
    with Akinator() as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        with pytest.raises(StartGameError) as exc_info:
            aki.start_game()
        error = exc_info.value
        assert isinstance(error.web_error, CloudflareBlockedError)
        assert isinstance(error.mobile_error, AkinatorServerError)
        assert error.__cause__ is error.web_error
        assert aki.active_transport is None


def test_explicit_transports_do_not_fallback(mocker):
    web_error = CloudflareBlockedError("blocked")
    mocker.patch("akipy.akinator.request_handler", side_effect=web_error)
    with Akinator(transport="web") as aki:
        with pytest.raises(CloudflareBlockedError):
            aki.start_game()

    server = FakeMobileServer(instances_status=500)
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        with pytest.raises(AkinatorServerError):
            aki.start_game()


def test_invalid_transport_rejected():
    with pytest.raises(ValueError, match="transport"):
        Akinator(transport="bogus")
    with pytest.raises(ValueError, match="transport"):
        AsyncAkinator(transport="bogus")


def test_parse_instances_filters_insecure_urls_and_deduplicates():
    xml = """
    <RESULT><PARAMETERS>
      <INSTANCE>
        <LANGUAGE><LANG_ID>EN</LANG_ID></LANGUAGE>
        <SUBJECT><SUBJ_ID>1</SUBJ_ID></SUBJECT>
        <URL_BASE_WS>https://srv.test/ws/</URL_BASE_WS>
        <CANDIDATS>
          <URL>http://insecure.test/ws</URL>
          <URL>https://srv.test/ws</URL>
          <URL>https://srv2.test/ws</URL>
        </CANDIDATS>
      </INSTANCE>
    </PARAMETERS></RESULT>
    """
    assert parse_instances(xml) == {
        ("en", "1"): ["https://srv.test/ws", "https://srv2.test/ws"]
    }


def test_server_directory_cache_and_validation():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, text=INSTANCES_XML, request=request)

    directory_obj = ServerDirectory()
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert directory_obj.resolve_sync(client, "en", "c") == [
            "https://srv.test/ws",
            "https://srv2.test/ws",
        ]
        assert directory_obj.resolve_sync(client, "en", "c") == [
            "https://srv.test/ws",
            "https://srv2.test/ws",
        ]
        assert len(calls) == 1
        assert directory_obj.resolve_sync(client, "de", "a") == [
            "https://srv-de.test/ws"
        ]
        assert len(calls) == 1
        with pytest.raises(InvalidThemeError):
            directory_obj.resolve_sync(client, "en", "o")
        with pytest.raises(InvalidLanguageError):
            directory_obj.resolve_sync(client, "fr", "c")
        directory_obj.clear()
        directory_obj.resolve_sync(client, "en", "c")
        assert len(calls) == 2


@pytest.mark.asyncio
async def test_async_default_auto_mobile_full_flow():
    server = FakeMobileServer()
    async with AsyncAkinator() as aki:
        aki.client = httpx.AsyncClient(transport=httpx.MockTransport(server))
        await aki.start_game()
        assert aki.active_transport == "mobile"
        assert aki.session == "s1"
        assert aki.akitude == "defi.png"
        await aki.answer("yes")
        assert aki.win and aki.name_proposition == "First Guess"
        assert aki.akitude == "confiant.png"
        await aki.choose()
        assert aki.finished and aki.win and aki.akitude == "triomphe.png"


@pytest.mark.asyncio
async def test_async_mobile_exclude_and_continuation_failure():
    server = FakeMobileServer(two_candidates=True)
    async with AsyncAkinator(transport="mobile") as aki:
        aki.client = httpx.AsyncClient(transport=httpx.MockTransport(server))
        await aki.start_game()
        await aki.answer("yes")
        await aki.exclude()
        await aki.answer("yes")
        assert aki.win and aki.id_proposition == "2"
        await aki.choose()
        assert server.choice_element == "2"

    server2 = FakeMobileServer()
    async with AsyncAkinator(transport="mobile") as aki:
        aki.client = httpx.AsyncClient(transport=httpx.MockTransport(server2))
        await aki.start_game()
        await aki.answer("yes")
        server2.continuation_fail = True
        with pytest.raises(GameStateUnknownError):
            await aki.exclude()
        with pytest.raises(GameStateUnknownError):
            await aki.answer("yes")


@pytest.mark.asyncio
async def test_async_mobile_list_failure_keeps_answer_usable():
    server = FakeMobileServer(list_fail=True)
    async with AsyncAkinator(transport="mobile") as aki:
        aki.client = httpx.AsyncClient(transport=httpx.MockTransport(server))
        await aki.start_game()
        await aki.answer("yes")
        assert aki.question == "Second?"
        assert aki.win is False
        server.list_fail = False
        await aki.answer("no")
        assert aki.win is True


@pytest.mark.asyncio
async def test_async_auto_falls_back_to_web_and_wraps_both_failures(mocker):
    server = FakeMobileServer(new_session_fail=True)
    web_response = httpx.Response(
        200,
        text=WEB_GAME_HTML,
        request=httpx.Request("POST", "https://en.akinator.com/game"),
    )
    request = mocker.patch(
        "akipy.async_akinator.async_request_handler",
        new=mocker.AsyncMock(return_value=web_response),
    )
    async with AsyncAkinator() as aki:
        aki.client = httpx.AsyncClient(transport=httpx.MockTransport(server))
        await aki.start_game()
        assert aki.active_transport == "web"
        assert aki.session == "web_session"
        assert request.await_count == 1

    directory.clear_cache()
    server = FakeMobileServer(instances_status=500)
    mocker.patch(
        "akipy.async_akinator.async_request_handler",
        new=mocker.AsyncMock(side_effect=CloudflareBlockedError("blocked")),
    )
    async with AsyncAkinator() as aki:
        aki.client = httpx.AsyncClient(transport=httpx.MockTransport(server))
        with pytest.raises(StartGameError) as exc_info:
            await aki.start_game()
        assert isinstance(exc_info.value.web_error, CloudflareBlockedError)
        assert isinstance(exc_info.value.mobile_error, AkinatorServerError)
        assert aki.active_transport is None


def test_mobile_child_mode_blocked_candidate_ends_game():
    server = FakeMobileServer(blocked_candidate=True)
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game(child_mode=True)
        aki.answer("yes")
        assert aki.finished is True
        assert aki.child_mode_blocked is True
        assert aki.win is False
        assert aki.id_proposition == ""
        assert aki.name_proposition == ""


def test_mobile_exclude_continuation_terminal_soundlike():
    server = FakeMobileServer(continuation_soundlike=True)
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game()
        aki.answer("yes")
        aki.exclude()
        assert aki.finished is True
        assert aki.soundlike is True
        assert aki.completion == "WARN - NO QUESTION"


def test_failed_restart_preserves_previous_session_on_validation_error():
    server = FakeMobileServer()
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game(language="en", child_mode=True, game_mode="c")
        snapshot = (
            aki.active_transport,
            aki.lang,
            aki.theme,
            aki.child_mode,
            aki.session,
            aki.signature,
            aki.question,
            aki.step,
            aki.uri,
        )
        with pytest.raises(InvalidLanguageError):
            aki.start_game(language="not-a-language", child_mode=False, game_mode="c")
        assert (
            aki.active_transport,
            aki.lang,
            aki.theme,
            aki.child_mode,
            aki.session,
            aki.signature,
            aki.question,
            aki.step,
            aki.uri,
        ) == snapshot
        with pytest.raises(InvalidThemeError):
            aki.start_game(language="ar", child_mode=False, game_mode="a")
        assert (
            aki.active_transport,
            aki.lang,
            aki.theme,
            aki.child_mode,
            aki.session,
            aki.signature,
            aki.question,
            aki.step,
            aki.uri,
        ) == snapshot


def test_failed_start_blocks_actions_instead_of_falling_back_to_web(mocker):
    server = FakeMobileServer(new_session_fail=True)
    web_handler = mocker.patch("akipy.akinator.request_handler")
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        with pytest.raises(AkinatorServerError):
            aki.start_game()
        assert aki.active_transport is None
        with pytest.raises(GameStateUnknownError):
            aki.answer("yes")
        with pytest.raises(GameStateUnknownError):
            aki.back()
        with pytest.raises(GameStateUnknownError):
            aki.choose()
        with pytest.raises(GameStateUnknownError):
            aki.exclude()
        web_handler.assert_not_called()
        assert not mobile_requests(server, "answer")


def test_missing_step_in_answer_marks_state_unknown():
    server = FakeMobileServer(malformed_answer_no_step=True)
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game()
        with pytest.raises(GameStateUnknownError):
            aki.answer("yes")
        assert aki.step == "0"
        with pytest.raises(GameStateUnknownError):
            aki.answer("yes")


def test_malformed_list_response_keeps_answer_usable():
    server = FakeMobileServer(malformed_list=True)
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game()
        aki.answer("yes")
        assert aki.question == "Second?"
        assert aki.step == "1"
        assert aki.win is False


def test_language_alias_uses_mobile_discovery():
    server = FakeMobileServer()
    with Akinator() as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game(language="english")
        assert aki.lang == "en"
        assert aki.active_transport == "mobile"


def test_duplicate_choose_is_not_sent_again():
    server = FakeMobileServer()
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game()
        aki.answer("yes")
        aki.choose()
        assert aki.finished is True
        assert len(mobile_requests(server, "choice")) == 1
        aki.yes()
        aki.choose()
        assert len(mobile_requests(server, "choice")) == 1


def test_web_duplicate_choose_is_not_sent_again(mocker):
    response = httpx.Response(
        200,
        text='<html><span class="win-sentence">Yes</span></html>',
        request=httpx.Request("POST", "https://en.akinator.com/choice"),
    )
    request = mocker.patch("akipy.akinator.request_handler", return_value=response)
    with Akinator(transport="web") as aki:
        aki.uri = "https://en.akinator.com"
        aki.win = True
        aki.finished = False
        aki.id_proposition = "1"
        aki.step = "5"
        aki.choose()
        assert request.call_count == 1
        assert aki.finished is True
        aki.yes()
        aki.choose()
        assert request.call_count == 1


@pytest.mark.parametrize("failure", ["truncated", "504"])
def test_ambiguous_mobile_start_does_not_retry_another_candidate(failure):
    new_session_hosts = []

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path
        if host == "global3.akinator.com":
            return httpx.Response(200, text=INSTANCES_XML, request=request)
        if path.endswith("/new_session"):
            new_session_hosts.append(host)
            if host == "srv.test":
                if failure == "truncated":
                    return httpx.Response(200, text='{"completion":', request=request)
                return httpx.Response(504, text="gateway timeout", request=request)
            return httpx.Response(200, json={"completion": "OK"}, request=request)
        return httpx.Response(404, request=request)

    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(handler))
        with pytest.raises((AkinatorServerError, httpx.HTTPStatusError)):
            aki.start_game()
    assert new_session_hosts == ["srv.test"]


def test_retryable_mobile_start_uses_a_fresh_uid():
    uids = []

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path
        if host == "global3.akinator.com":
            return httpx.Response(200, text=INSTANCES_XML, request=request)
        if path.endswith("/new_session"):
            uids.append(request.url.params["uid"])
            if host == "srv.test":
                return httpx.Response(
                    200,
                    json={"completion": "KO - REFUSED"},
                    request=request,
                )
            return httpx.Response(
                200,
                json={
                    "completion": "OK",
                    "parameters": {
                        "identification": {
                            "channel": 0,
                            "session": "s2",
                            "signature": "sig2",
                        },
                        "step_information": FakeMobileServer._question(
                            "From second?", "0"
                        ),
                    },
                },
                request=request,
            )
        return httpx.Response(404, request=request)

    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(handler))
        aki.start_game()
        assert aki.active_transport == "mobile"
        assert aki.session == "s2"
    assert len(uids) == 2
    assert uids[0] != uids[1]


@pytest.mark.asyncio
async def test_async_delayed_proposal_cannot_overwrite_new_game():
    import asyncio

    entered_list = asyncio.Event()
    release_list = asyncio.Event()
    sessions = []

    async def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        endpoint = request.url.path.rsplit("/", 1)[-1]
        if host == "global3.akinator.com":
            return httpx.Response(200, text=INSTANCES_XML, request=request)
        if endpoint == "new_session":
            game = "old" if not sessions else "new"
            sessions.append(game)
            return httpx.Response(
                200,
                json={
                    "completion": "OK",
                    "parameters": {
                        "identification": {
                            "channel": 0,
                            "session": game,
                            "signature": f"sig-{game}",
                        },
                        "step_information": FakeMobileServer._question(
                            f"{game} question?", "0"
                        ),
                    },
                },
                request=request,
            )
        if endpoint == "answer":
            return httpx.Response(
                200,
                json={
                    "completion": "OK",
                    "parameters": FakeMobileServer._question(
                        "old next?", "1", "90.00000"
                    ),
                },
                request=request,
            )
        if endpoint == "list":
            entered_list.set()
            await release_list.wait()
            return httpx.Response(
                200,
                json={
                    "completion": "OK",
                    "parameters": {
                        "elements": [
                            {
                                "element": {
                                    "id": "1",
                                    "name": "Old Guess",
                                    "description": "Stale",
                                    "valide_contrainte": "1",
                                }
                            }
                        ]
                    },
                },
                request=request,
            )
        return httpx.Response(404, request=request)

    async with AsyncAkinator(transport="mobile") as aki:
        aki.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        await aki.start_game()
        old_task = asyncio.create_task(aki.answer("yes"))
        await entered_list.wait()
        start_task = asyncio.create_task(aki.start_game())
        await asyncio.sleep(0)
        assert not start_task.done()
        release_list.set()
        await old_task
        await start_task
        assert aki.question == "new question?"
        assert aki.session == "new"
        assert aki.win is False
        assert aki.name_proposition == ""


@pytest.mark.asyncio
async def test_overlapping_async_starts_are_serialized_with_child_mode():
    import asyncio

    entered_first = asyncio.Event()
    release_first = asyncio.Event()
    new_session_params = []

    async def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        endpoint = request.url.path.rsplit("/", 1)[-1]
        if host == "global3.akinator.com":
            return httpx.Response(200, text=INSTANCES_XML, request=request)
        if endpoint == "new_session":
            params = dict(request.url.params)
            new_session_params.append(params)
            index = len(new_session_params)
            if index == 1:
                entered_first.set()
                await release_first.wait()
            return httpx.Response(
                200,
                json={
                    "completion": "OK",
                    "parameters": {
                        "identification": {
                            "channel": 0,
                            "session": f"s{index}",
                            "signature": f"sig{index}",
                        },
                        "step_information": FakeMobileServer._question(
                            f"Question {index}?", "0"
                        ),
                    },
                },
                request=request,
            )
        return httpx.Response(404, request=request)

    async with AsyncAkinator(transport="mobile") as aki:
        aki.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        first = asyncio.create_task(aki.start_game(child_mode=False, language="en"))
        await entered_first.wait()
        second = asyncio.create_task(aki.start_game(child_mode=True, language="en"))
        await asyncio.sleep(0)
        assert len(new_session_params) == 1
        release_first.set()
        await first
        await second
        assert aki.child_mode is True
        assert aki.session == "s2"
        assert aki.question == "Question 2?"
        assert len(new_session_params) == 2
        assert "question_filter" not in new_session_params[0]
        assert new_session_params[1]["question_filter"] == "cat=1"


@pytest.mark.asyncio
async def test_cancelled_mobile_start_blocks_subsequent_actions(mocker):
    import asyncio

    entered = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        endpoint = request.url.path.rsplit("/", 1)[-1]
        if host == "global3.akinator.com":
            return httpx.Response(200, text=INSTANCES_XML, request=request)
        if endpoint == "new_session":
            entered.set()
            await asyncio.Event().wait()
        return httpx.Response(404, request=request)

    web_handler = mocker.patch(
        "akipy.async_akinator.async_request_handler", new=mocker.AsyncMock()
    )
    async with AsyncAkinator(transport="mobile") as aki:
        aki.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        task = asyncio.create_task(aki.start_game())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert aki.active_transport is None
        with pytest.raises(GameStateUnknownError):
            await aki.answer("yes")
        web_handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_old_request_timeout_does_not_invalidate_new_game():
    import asyncio

    entered_old_answer = asyncio.Event()
    release_timeout = asyncio.Event()
    new_session_count = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal new_session_count
        host = request.url.host
        endpoint = request.url.path.rsplit("/", 1)[-1]
        params = dict(request.url.params)
        if host == "global3.akinator.com":
            return httpx.Response(200, text=INSTANCES_XML, request=request)
        if endpoint == "new_session":
            new_session_count += 1
            game = "old" if new_session_count == 1 else "new"
            return httpx.Response(
                200,
                json={
                    "completion": "OK",
                    "parameters": {
                        "identification": {
                            "channel": 0,
                            "session": game,
                            "signature": f"sig-{game}",
                        },
                        "step_information": FakeMobileServer._question(
                            f"{game} question?", "0"
                        ),
                    },
                },
                request=request,
            )
        if endpoint == "answer":
            if params["session"] == "old":
                entered_old_answer.set()
                await release_timeout.wait()
                raise httpx.ReadTimeout("timeout", request=request)
            return httpx.Response(
                200,
                json={
                    "completion": "OK",
                    "parameters": FakeMobileServer._question(
                        "new next?", "1", "10.00000"
                    ),
                },
                request=request,
            )
        return httpx.Response(404, request=request)

    async with AsyncAkinator(transport="mobile") as aki:
        aki.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        await aki.start_game()
        old_answer = asyncio.create_task(aki.answer("yes"))
        await entered_old_answer.wait()
        new_start = asyncio.create_task(aki.start_game())
        await asyncio.sleep(0)
        release_timeout.set()
        with pytest.raises(GameStateUnknownError):
            await old_answer
        await new_start
        assert aki.session == "new"
        assert aki.question == "new question?"
        await aki.answer("yes")
        assert aki.question == "new next?"


@pytest.mark.asyncio
async def test_delayed_proposal_does_not_reappear_after_back():
    import asyncio

    entered_list = asyncio.Event()
    release_list = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        endpoint = request.url.path.rsplit("/", 1)[-1]
        if host == "global3.akinator.com":
            return httpx.Response(200, text=INSTANCES_XML, request=request)
        if endpoint == "new_session":
            return httpx.Response(
                200,
                json={
                    "completion": "OK",
                    "parameters": {
                        "identification": {
                            "channel": 0,
                            "session": "s1",
                            "signature": "sig1",
                        },
                        "step_information": FakeMobileServer._question("First?", "0"),
                    },
                },
                request=request,
            )
        if endpoint == "answer":
            return httpx.Response(
                200,
                json={
                    "completion": "OK",
                    "parameters": FakeMobileServer._question(
                        "Second?", "1", "90.00000"
                    ),
                },
                request=request,
            )
        if endpoint == "list":
            entered_list.set()
            await release_list.wait()
            return httpx.Response(
                200,
                json={
                    "completion": "OK",
                    "parameters": {
                        "elements": [
                            {
                                "element": {
                                    "id": "1",
                                    "name": "Delayed Guess",
                                    "description": "Stale",
                                    "valide_contrainte": "1",
                                }
                            }
                        ]
                    },
                },
                request=request,
            )
        if endpoint == "cancel_answer":
            return httpx.Response(
                200,
                json={
                    "completion": "OK",
                    "parameters": FakeMobileServer._question("First?", "0"),
                },
                request=request,
            )
        return httpx.Response(404, request=request)

    async with AsyncAkinator(transport="mobile") as aki:
        aki.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        await aki.start_game()
        answer_task = asyncio.create_task(aki.answer("yes"))
        await entered_list.wait()
        back_task = asyncio.create_task(aki.back())
        await asyncio.sleep(0)
        release_list.set()
        await answer_task
        await back_task
        assert aki.question == "First?"
        assert aki.win is False
        assert aki.name_proposition == ""
        await asyncio.sleep(0)
        assert aki.question == "First?"
        assert aki.win is False


def test_concurrent_sync_choose_submits_choice_once():
    import threading
    import time

    server = FakeMobileServer()
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game()
        aki.answer("yes")
        barrier = threading.Barrier(2)
        errors = []

        def do_choose():
            try:
                barrier.wait()
                aki.choose()
            except Exception as exc:  # pragma: no cover - diagnostic
                errors.append(exc)

        threads = [threading.Thread(target=do_choose) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        assert not errors
        assert len(mobile_requests(server, "choice")) == 1
        time.sleep(0)


def test_mobile_start_rejects_non_numeric_step():
    server = FakeMobileServer(new_session_step="unknown")
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        with pytest.raises(AkinatorServerError):
            aki.start_game()
        assert aki.active_transport is None


def test_mobile_answer_rejects_malformed_progression_without_repeated_submit():
    server = FakeMobileServer(answer_progression="not-a-number")
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game()
        with pytest.raises(GameStateUnknownError):
            aki.answer("yes")
        assert len(mobile_requests(server, "answer")) == 1
        with pytest.raises(GameStateUnknownError):
            aki.answer("yes")
        assert len(mobile_requests(server, "answer")) == 1


@pytest.mark.asyncio
async def test_concurrent_async_choose_submits_choice_once():
    import asyncio

    server = FakeMobileServer()
    async with AsyncAkinator(transport="mobile") as aki:
        aki.client = httpx.AsyncClient(transport=httpx.MockTransport(server))
        await aki.start_game()
        await aki.answer("yes")
        await asyncio.gather(aki.choose(), aki.choose())
        assert len(mobile_requests(server, "choice")) == 1


def test_web_answer_timeout_requires_restart_and_does_not_resubmit_step():
    steps = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/game":
            return httpx.Response(200, text=WEB_GAME_HTML, request=request)
        if request.url.path == "/answer":
            from urllib.parse import parse_qs

            steps.append(parse_qs(request.content.decode())["step"][0])
            raise httpx.ReadTimeout("server may have accepted", request=request)
        return httpx.Response(404, request=request)

    with Akinator(solver_url="", transport="web") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(handler))
        aki.start_game()
        with pytest.raises(httpx.HTTPError):
            aki.yes()
        with pytest.raises(GameStateUnknownError):
            aki.yes()
        assert steps == ["1"]


def test_finished_game_result_is_final_until_restart():
    server = FakeMobileServer()
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game()
        aki.answer("yes")
        aki.choose()
        assert aki.finished and aki.win
        aki.no()
        aki.back()
        aki.exclude()
        assert aki.finished and aki.win
        assert not mobile_requests(server, "exclusion")


def test_child_mode_blocked_game_stays_terminal_on_back():
    server = FakeMobileServer(blocked_candidate=True)
    with Akinator(transport="mobile") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(server))
        aki.start_game(child_mode=True)
        aki.answer("yes")
        assert aki.finished and aki.child_mode_blocked
        before = len(server.requests)
        aki.back()
        assert aki.finished and aki.child_mode_blocked
        assert len(server.requests) == before


def test_start_game_has_docstring():
    assert Akinator.start_game.__doc__ is not None
    assert AsyncAkinator.start_game.__doc__ is not None


@pytest.mark.asyncio
async def test_async_close_waits_for_inflight_answer_and_does_not_reopen_client():
    import asyncio
    from unittest.mock import patch

    entered = asyncio.Event()
    resume = asyncio.Event()
    server = FakeMobileServer()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/answer"):
            entered.set()
            await resume.wait()
        return server(request)

    factory = httpx.AsyncClient

    def replacement(**kwargs):
        return factory(transport=httpx.MockTransport(server))

    async with AsyncAkinator(transport="mobile") as aki:
        aki.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        await aki.start_game()
        with patch(
            "akipy.async_akinator.httpx.AsyncClient", side_effect=replacement
        ) as created:
            task = asyncio.create_task(aki.yes())
            await asyncio.wait_for(entered.wait(), 2)
            closing = asyncio.create_task(aki.close())
            await asyncio.sleep(0)
            resume.set()
            await asyncio.wait_for(asyncio.gather(task, closing), 2)
            assert created.call_count == 0
            assert aki.client is None


def test_unresolved_solver_response_is_not_a_win(mocker):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/game":
            return httpx.Response(200, text=WEB_GAME_HTML, request=request)
        if request.url.path == "/answer":
            return httpx.Response(
                200,
                json={
                    "completion": "OK",
                    "id_proposition": "22",
                    "name_proposition": "Example",
                },
                request=request,
            )
        return httpx.Response(
            403,
            headers={"cf-ray": "test"},
            text="Just a moment...",
            request=request,
        )

    with Akinator(transport="web", solver_url="https://solver.test") as aki:
        aki.client = httpx.Client(transport=httpx.MockTransport(handler))
        aki.start_game()
        aki.yes()
        assert aki.win and not aki.finished
        unresolved = {
            "status": 200,
            "response": "<html><title>Just a moment...</title></html>",
        }
        solver = mocker.patch(
            "akipy.utils.solve_challenge",
            side_effect=[{"status": 200}, unresolved],
        )
        with pytest.raises(SolverError):
            aki.choose()
        assert solver.call_count == 2
        assert not (aki.win and aki.finished)
