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
from akipy.exceptions import CantGoBackAnyFurther, InvalidChoiceError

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
    ) -> None:
        self.instances_status = instances_status
        self.new_session_fail = new_session_fail
        self.list_fail = list_fail
        self.exclusion_fail = exclusion_fail
        self.continuation_fail = continuation_fail
        self.continuation_soundlike = continuation_soundlike
        self.two_candidates = two_candidates
        self.blocked_candidate = blocked_candidate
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
            if self.new_session_fail:
                return self._json(
                    request,
                    {"completion": "KO - TECHNICAL ERROR"},
                    status=200,
                )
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
                        "step_information": self._question("First?", "0"),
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
            return self._json(
                request,
                {
                    "completion": "OK",
                    "parameters": self._question(question, step, "90.00000"),
                },
            )
        if endpoint == "list":
            self.list_calls += 1
            if self.list_fail:
                return httpx.Response(503, text="list unavailable", request=request)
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
