"""
MIT License

Copyright (c) 2024 advnpzn

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

"""

import asyncio
import html
import secrets
import warnings

try:
    import httpx
except ImportError:
    raise ImportError("httpx must be installed")

from ._backends import directory, mobile
from ._base import (
    _BaseAkinator,
    WIN_MESSAGE_PATTERN,
    ALREADY_PLAYED_PATTERN,
    TIMES_SELECTED_PATTERN,
    TIMES_PATTERN,
)
from .exceptions import (
    AkinatorServerError,
    CantGoBackAnyFurther,
    CloudflareBlockedError,
    GameStateUnknownError,
    InvalidChoiceError,
    SolverError,
    StartGameError,
)
from .utils import async_request_handler, get_answer_id


class Akinator(_BaseAkinator):
    """
    The ``Akinator`` Class represents the Akinator Game.
    This is the Asynchronous version, requiring ``await`` for requests.
    You need to create an Instance of this Class to get started.
    """

    def __init__(
        self,
        solver_url: str | None = None,
        solver_timeout: int | None = None,
        *,
        flaresolverr_url: str | None = None,
        flaresolverr_timeout: int | None = None,
        transport: str = "auto",
    ) -> None:
        """
        Parameters:
            solver_url: Optional challenge-solver URL (FlareSolverr, TRAWL, or
                other FlareSolverr v2-compatible service). Local or remote;
                http/https; with or without ``/v1``. Falls back to
                ``AKIPY_SOLVER_URL`` or ``AKIPY_FLARESOLVERR_URL``.
            solver_timeout: Solver ``maxTimeout`` in milliseconds (default 60000).
            flaresolverr_url / flaresolverr_timeout: Aliases for
                ``solver_url`` / ``solver_timeout``.
            transport: ``"auto"`` (default), ``"mobile"``, or ``"web"``.
                Auto tries the mobile JSON API first and falls back to the
                website, pinning the chosen transport for the game.
        """
        from .solver import DEFAULT_SOLVER_TIMEOUT_MS

        resolved_url = solver_url if solver_url is not None else flaresolverr_url
        if solver_timeout is not None:
            resolved_timeout = solver_timeout
        elif flaresolverr_timeout is not None:
            resolved_timeout = flaresolverr_timeout
        else:
            resolved_timeout = DEFAULT_SOLVER_TIMEOUT_MS

        super().__init__(
            solver_url=resolved_url,
            solver_timeout=resolved_timeout,
            transport=transport,
        )

    def _ensure_client(self) -> None:
        if self.client is None:
            self.client = httpx.AsyncClient(timeout=30.0)

    async def _start_web(self) -> None:
        url = f"{self.uri}/game"
        data = {"sid": self.theme, "cm": self._child_mode_str}
        self._ensure_client()
        try:
            req = await async_request_handler(
                url=url,
                method="POST",
                data=data,
                client=self.client,
                solver_url=self.solver_url,
                solver_timeout=self.solver_timeout,
            )
        except (CloudflareBlockedError, SolverError):
            raise
        except httpx.HTTPStatusError:
            raise
        except httpx.HTTPError as exc:
            raise httpx.HTTPError(
                f"Failed to connect to Akinator server: {exc}"
            ) from exc
        except Exception as exc:
            raise RuntimeError(f"An unexpected error occurred: {exc}") from exc

        try:
            self._parse_init_response(req.text)
        except ValueError as exc:
            raise ValueError(f"Invalid response data: {exc}") from exc
        except Exception as exc:
            raise RuntimeError(f"An unexpected error occurred: {exc}") from exc

    async def _start_mobile(
        self, language: str, child_mode: bool, game_mode: str
    ) -> None:
        self._ensure_client()
        urls = await directory.resolve_async(self.client, language, game_mode)
        self._mobile_base_urls = urls
        self._mobile_uid = secrets.token_hex(8)
        params = mobile.new_session_params(child_mode, self._mobile_uid)
        last_error: Exception | None = None
        for index, base in enumerate(urls):
            try:
                response = await self.client.get(
                    f"{base}/new_session",
                    params=params,
                    headers=mobile.MOBILE_HEADERS,
                )
                response.raise_for_status()
                data = mobile.parse_json_object(response)
                start = mobile.parse_start_response(data)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                last_error = exc
                continue
            except httpx.HTTPStatusError as exc:
                if (
                    exc.response.status_code in {502, 503, 504}
                    and index < len(urls) - 1
                ):
                    last_error = exc
                    continue
                raise
            except (httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout) as exc:
                raise AkinatorServerError(
                    f"Mobile Akinator start timed out: {exc}"
                ) from exc
            except (ValueError, AkinatorServerError) as exc:
                last_error = exc
                if index < len(urls) - 1:
                    continue
                raise
            else:
                self._mobile_uri = base
                self._apply_mobile_start(start)
                return
        raise AkinatorServerError(
            f"Could not start a mobile Akinator game: {last_error}"
        ) from last_error

    async def start_game(
        self,
        language: str | None = "en",
        child_mode: bool = False,
        game_mode: str | None = "c",
    ):
        """
        Start the Akinator game. English, non-child mode, and the theme "character" are used by default.
        :param language: "en"
        :param child_mode: False
        :param game_mode: 0
        :return: self
        """
        selected_language = language or "en"
        selected_mode = game_mode or "c"
        self.child_mode = child_mode
        self._child_mode_str = str(child_mode).lower()
        self._set_region(selected_language, mode=selected_mode)
        self._active_transport = None

        order = self._start_order(self.transport)
        errors: dict[str, Exception] = {}
        for name in order:
            self._reset_start_state()
            try:
                if name == "mobile":
                    await self._start_mobile(
                        selected_language, child_mode, selected_mode
                    )
                else:
                    await self._start_web()
            except Exception as exc:
                errors[name] = exc
                if self.transport != "auto":
                    raise
                continue
            self._active_transport = name
            return self

        web_error = errors.get("web")
        mobile_error = errors.get("mobile")
        last_error = errors[order[-1]]
        raise StartGameError(
            web_error=web_error,
            mobile_error=mobile_error,
        ) from last_error

    def _ensure_mobile_usable(self) -> None:
        if self._mobile_unusable:
            raise GameStateUnknownError(
                "The previous mobile Akinator request had an uncertain outcome; "
                "start a new game."
            )

    async def _mobile_get(
        self, path: str, params: dict[str, str], *, mutating: bool
    ) -> dict:
        if self._mobile_uri is None:
            raise AkinatorServerError("Mobile Akinator server is not configured")
        self._ensure_client()
        try:
            response = await self.client.get(
                f"{self._mobile_uri}/{path}",
                params=params,
                headers=mobile.MOBILE_HEADERS,
            )
            response.raise_for_status()
            data = mobile.parse_json_object(response)
        except asyncio.CancelledError:
            if mutating:
                self._mobile_unusable = True
            raise
        except (httpx.HTTPError, ValueError, AkinatorServerError) as exc:
            if mutating:
                self._mobile_unusable = True
                raise GameStateUnknownError(
                    "Mobile Akinator request may have been applied, but its "
                    "response was unusable; start a new game."
                ) from exc
            raise
        return data

    async def _probe_mobile_guess(self) -> bool:
        if not self._mobile_guess_due():
            return False
        params = {
            **mobile.state_params(
                self._mobile_channel or "",
                self.session or "",
                self.signature or "",
            ),
            "step": str(self.step or ""),
            "size": "10",
            "max_pic_width": "768",
            "max_pic_height": "1365",
            "mode_question": "0",
        }
        try:
            data = await self._mobile_get("list", params, mutating=False)
            if mobile.check_completion(data) != "ok":
                return False
            elements = mobile.parse_elements(data)
        except asyncio.CancelledError:
            raise
        except (httpx.HTTPError, AkinatorServerError, TimeoutError, ValueError):
            return False
        for element in elements:
            if self._apply_mobile_candidate(element):
                return True
        return False

    async def _answer_mobile(self, answer_index: int):
        self._ensure_mobile_usable()
        params = {
            **mobile.state_params(
                self._mobile_channel or "",
                self.session or "",
                self.signature or "",
            ),
            "step": str(self.step or "0"),
            "answer": str(answer_index),
        }
        data = await self._mobile_get("answer", params, mutating=True)
        try:
            completion = mobile.check_completion(data, allow_soundlike=True)
        except TimeoutError:
            self._mobile_unusable = True
            raise
        except AkinatorServerError:
            self._mobile_unusable = True
            raise
        if completion == "soundlike":
            self._apply_mobile_soundlike(str(data.get("completion") or ""))
            return self
        try:
            parameters = mobile.parse_question_parameters(data)
            self._apply_mobile_question(parameters, answer_index=answer_index)
        except AkinatorServerError as exc:
            self._mobile_unusable = True
            raise GameStateUnknownError(
                "The answer may have been applied, but the next question was "
                "unusable; start a new game."
            ) from exc
        if self._answer_depth is not None:
            self._answer_depth += 1
        await self._probe_mobile_guess()
        return self

    async def _back_mobile(self):
        self._ensure_mobile_usable()
        if (self._answer_depth == 0) or (
            self._answer_depth is None and int(self.step or 0) <= 0
        ):
            raise CantGoBackAnyFurther("You are already at the first question")
        params = {
            **mobile.state_params(
                self._mobile_channel or "",
                self.session or "",
                self.signature or "",
            ),
            "step": str(self.step or "0"),
        }
        data = await self._mobile_get("cancel_answer", params, mutating=True)
        try:
            completion = mobile.check_completion(data, allow_soundlike=True)
        except TimeoutError:
            self._mobile_unusable = True
            raise
        except AkinatorServerError:
            self._mobile_unusable = True
            raise
        if completion == "soundlike":
            self._apply_mobile_soundlike(str(data.get("completion") or ""))
            return self
        try:
            parameters = mobile.parse_question_parameters(data)
            self._apply_mobile_question(parameters, going_back=True)
        except AkinatorServerError as exc:
            self._mobile_unusable = True
            raise GameStateUnknownError(
                "Going back may have succeeded, but the previous question was "
                "unusable; start a new game."
            ) from exc
        self.win = False
        self.no_question = False
        if self._answer_depth is not None:
            self._answer_depth -= 1
        return self

    async def _choose_mobile(self):
        self._ensure_mobile_usable()
        if not self.win:
            raise InvalidChoiceError(
                "You can only choose when Akinator has proposed a win"
            )
        element = self._mobile_element_id or self.id_proposition
        if not element:
            raise AkinatorServerError("No character was proposed to choose")
        params = {
            **mobile.state_params(
                self._mobile_channel or "",
                self.session or "",
                self.signature or "",
            ),
            "step": str(self.step or "0"),
            "element": element,
            "jackpot": "0",
        }
        data = await self._mobile_get("choice", params, mutating=True)
        try:
            mobile.check_completion(data)
        except TimeoutError:
            self._mobile_unusable = True
            raise
        except AkinatorServerError:
            self._mobile_unusable = True
            raise
        self.finished = True
        self.win = True
        self.akitude = "triomphe.png"
        self.id_proposition = ""
        self.progression = "100.00000"
        self.completion = "OK"
        return self

    async def _exclude_mobile(self):
        self._ensure_mobile_usable()
        if not self.win:
            raise InvalidChoiceError(
                "You can only exclude when Akinator has proposed a win"
            )
        if self.finished:
            return self.defeat()
        element = self._mobile_element_id or self.id_proposition
        if not element:
            raise AkinatorServerError("No character was proposed to exclude")
        params = {
            **mobile.state_params(
                self._mobile_channel or "",
                self.session or "",
                self.signature or "",
            ),
            "step": str(self.step or "0"),
            "element": element,
        }
        data = await self._mobile_get("exclusion", params, mutating=True)
        try:
            mobile.check_completion(data)
        except TimeoutError:
            self._mobile_unusable = True
            raise GameStateUnknownError(
                "The proposal rejection had an uncertain outcome; start a new game."
            ) from None
        except AkinatorServerError as exc:
            self._mobile_unusable = True
            raise GameStateUnknownError(
                "Akinator did not accept the rejected proposal; start a new game."
            ) from exc
        self._mobile_excluded_ids.add(str(element))
        try:
            continuation = await self._mobile_get(
                "answer",
                {
                    **mobile.state_params(
                        self._mobile_channel or "",
                        self.session or "",
                        self.signature or "",
                    ),
                    "step": "-1",
                    "answer": "-1",
                },
                mutating=False,
            )
            completion = mobile.check_completion(continuation, allow_soundlike=True)
            if completion == "soundlike":
                self._apply_mobile_soundlike(str(continuation.get("completion") or ""))
                return self
            parameters = mobile.parse_question_parameters(continuation)
            self._apply_mobile_question(parameters)
        except asyncio.CancelledError:
            self._mobile_unusable = True
            raise
        except Exception as exc:
            self._mobile_unusable = True
            raise GameStateUnknownError(
                "The proposal was rejected, but the next question could not be "
                "read; start a new game."
            ) from exc
        return self

    async def answer(self, option: str | int):
        if self.win:
            answer = get_answer_id(option)
            if answer == 0:
                return await self.choose()
            if answer == 1:
                return await self.exclude()
            raise InvalidChoiceError(
                "Only 'yes' or 'no' can be answered when Akinator has proposed a win"
            )
        answer_index = get_answer_id(option)
        if self._active_transport == "mobile":
            return await self._answer_mobile(answer_index)
        data = self._base_data()
        data["answer"] = answer_index
        data["step_last_proposition"] = self.step_last_proposition
        resp = await async_request_handler(
            url=f"{self.uri}/answer",
            method="POST",
            data=data,
            client=self.client,
            solver_url=self.solver_url,
            solver_timeout=self.solver_timeout,
        )
        self.handle_response(resp, answer_index=answer_index)
        if self._answer_depth is not None:
            self._answer_depth += 1
        return self

    async def back(self):
        if self._active_transport == "mobile":
            return await self._back_mobile()
        if (self._answer_depth == 0) or (
            self._answer_depth is None and int(self.step) <= 0
        ):
            raise CantGoBackAnyFurther("You are already at the first question")
        resp = await async_request_handler(
            url=f"{self.uri}/cancel_answer",
            method="POST",
            data=self._base_data(),
            client=self.client,
            solver_url=self.solver_url,
            solver_timeout=self.solver_timeout,
        )
        self.handle_response(resp, going_back=True)
        self.win = False
        self.no_question = False
        if self._answer_depth is not None:
            self._answer_depth -= 1
        return self

    async def exclude(self):
        if self._active_transport == "mobile":
            return await self._exclude_mobile()
        if not self.win:
            raise InvalidChoiceError(
                "You can only exclude when Akinator has proposed a win"
            )
        if self.finished:
            return self.defeat()
        data = self._base_data()
        data["forward_answer"] = "0" if self.no_question else "1"
        resp = await async_request_handler(
            url=f"{self.uri}/exclude",
            method="POST",
            data=data,
            client=self.client,
            solver_url=self.solver_url,
            solver_timeout=self.solver_timeout,
        )
        if self.no_question:
            self.handle_soundlike_transition(resp)
        else:
            self.handle_response(resp)
        return self

    async def choose(self):
        if self._active_transport == "mobile":
            return await self._choose_mobile()
        if not self.win:
            raise InvalidChoiceError(
                "You can only choose when Akinator has proposed a win"
            )
        data = {
            "step": self.step,
            "sid": self.theme,
            "session": self.session,
            "identifiant": self.identifiant,
            "pid": self.id_proposition,
            "charac_name": self.name_proposition,
            "charac_desc": self.description_proposition,
            "pflag_photo": self.flag_photo,
        }
        if self.signature is not None:
            data["signature"] = self.signature
        resp = await async_request_handler(
            url=f"{self.uri}/choice",
            method="POST",
            data=data,
            client=self.client,
            follow_redirects=True,
            solver_url=self.solver_url,
            solver_timeout=self.solver_timeout,
        )
        if resp.status_code not in range(200, 400):
            resp.raise_for_status()
        self.finished = True
        self.win = True
        self.akitude = "triomphe.png"
        self.id_proposition = ""
        try:
            text = resp.text
            win_message = html.unescape(WIN_MESSAGE_PATTERN.search(text).group(1))
            already_played = html.unescape(ALREADY_PLAYED_PATTERN.search(text).group(1))
            times_selected = TIMES_SELECTED_PATTERN.search(text).group(1)
            times = html.unescape(TIMES_PATTERN.search(text).group(1))
            self.question = f"{win_message}\n{already_played} {times_selected} {times}"
        except Exception:
            pass
        self.progression = "100.00000"
        return self

    async def yes(self):
        return await self.answer("yes")

    async def no(self):
        return await self.answer("no")

    async def close(self):
        client = getattr(self, "client", None)
        if client is not None:
            await client.aclose()
            self.client = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close()
        return False

    def __del__(self):
        if getattr(self, "client", None) is not None:
            warnings.warn(
                "Akinator async client was not properly closed. "
                "Use 'async with Akinator()' or call 'await aki.close()' explicitly.",
                ResourceWarning,
                stacklevel=2,
            )
