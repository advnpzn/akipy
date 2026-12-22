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
from contextlib import asynccontextmanager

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
        self._op_lock = asyncio.Lock()
        self._op_lock_owner: asyncio.Task | None = None
        self._op_lock_depth = 0

    @asynccontextmanager
    async def _locked(self):
        task = asyncio.current_task()
        if self._op_lock_owner is task:
            self._op_lock_depth += 1
            try:
                yield
            finally:
                self._op_lock_depth -= 1
            return
        await self._op_lock.acquire()
        self._op_lock_owner = task
        self._op_lock_depth = 1
        try:
            yield
        finally:
            self._op_lock_depth = 0
            self._op_lock_owner = None
            self._op_lock.release()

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
        last_error: Exception | None = None
        for index, base in enumerate(urls):
            uid = secrets.token_hex(8)
            params = mobile.new_session_params(child_mode, uid)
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
                if index < len(urls) - 1:
                    continue
                break
            except mobile.RetryableStartRejection as exc:
                last_error = exc
                if index < len(urls) - 1:
                    continue
                break
            except httpx.ReadTimeout as exc:
                raise AkinatorServerError(
                    f"Mobile Akinator start timed out: {exc}"
                ) from exc
            except (ValueError, AkinatorServerError, httpx.HTTPError):
                raise
            else:
                self._mobile_uid = uid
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
        async with self._locked():
            try:
                selected_language = language or "en"
                selected_mode = game_mode or "c"
                normalized_language, available, selected, theme_id = (
                    self._resolve_region(selected_language, selected_mode)
                )
                self.child_mode = child_mode
                self._child_mode_str = str(child_mode).lower()
                self.uri = f"https://{normalized_language}.akinator.com"
                self.lang = normalized_language
                self.available_themes = available
                self.selected_theme = selected
                self.theme = theme_id

                order = self._start_order(self.transport)
                errors: dict[str, Exception] = {}
                for name in order:
                    self._reset_start_state()
                    try:
                        if name == "mobile":
                            await self._start_mobile(
                                normalized_language, child_mode, selected_mode
                            )
                        else:
                            await self._start_web()
                    except Exception as exc:
                        errors[name] = exc
                        if self.transport != "auto":
                            self._start_failed = True
                            raise
                        continue
                    self._active_transport = name
                    self._start_failed = False
                    return self

                self._start_failed = True
                web_error = errors.get("web")
                mobile_error = errors.get("mobile")
                last_error = errors[order[-1]]
                raise StartGameError(
                    web_error=web_error,
                    mobile_error=mobile_error,
                ) from last_error
            except asyncio.CancelledError:
                self._start_failed = True
                self._active_transport = None
                raise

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

    def _is_stale(self, generation: int) -> bool:
        return generation != self._generation

    async def _probe_mobile_guess(self, generation: int) -> bool:
        if self._is_stale(generation) or not self._mobile_guess_due():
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
            if self._is_stale(generation):
                return False
            if mobile.check_completion(data) != "ok":
                return False
            elements = mobile.parse_elements(data)
        except asyncio.CancelledError:
            raise
        except Exception:
            return False
        if self._is_stale(generation):
            return False
        try:
            for element in elements:
                if self._is_stale(generation):
                    return False
                if self._apply_mobile_candidate(element):
                    return True
        except Exception:
            return False
        return False

    async def _answer_mobile(self, answer_index: int, generation: int):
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
        if self._is_stale(generation):
            return self
        try:
            completion = mobile.check_completion(data, allow_soundlike=True)
        except TimeoutError:
            if not self._is_stale(generation):
                self._mobile_unusable = True
            raise
        except AkinatorServerError:
            if not self._is_stale(generation):
                self._mobile_unusable = True
            raise
        if completion == "soundlike":
            self._apply_mobile_soundlike(str(data.get("completion") or ""))
            return self
        try:
            parameters = mobile.parse_question_parameters(data)
            self._apply_mobile_question(parameters, answer_index=answer_index)
        except AkinatorServerError as exc:
            if not self._is_stale(generation):
                self._mobile_unusable = True
            raise GameStateUnknownError(
                "The answer may have been applied, but the next question was "
                "unusable; start a new game."
            ) from exc
        if self._answer_depth is not None:
            self._answer_depth += 1
        await self._probe_mobile_guess(generation)
        return self

    async def _back_mobile(self, generation: int):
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
        if self._is_stale(generation):
            return self
        try:
            completion = mobile.check_completion(data, allow_soundlike=True)
        except TimeoutError:
            if not self._is_stale(generation):
                self._mobile_unusable = True
            raise
        except AkinatorServerError:
            if not self._is_stale(generation):
                self._mobile_unusable = True
            raise
        if completion == "soundlike":
            self._apply_mobile_soundlike(str(data.get("completion") or ""))
            return self
        try:
            parameters = mobile.parse_question_parameters(data)
            self._apply_mobile_question(parameters, going_back=True)
        except AkinatorServerError as exc:
            if not self._is_stale(generation):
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

    async def _choose_mobile(self, generation: int):
        self._ensure_mobile_usable()
        if not self.win:
            raise InvalidChoiceError(
                "You can only choose when Akinator has proposed a win"
            )
        if self.finished:
            return self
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
        if self._is_stale(generation):
            return self
        try:
            mobile.check_completion(data)
        except TimeoutError:
            if not self._is_stale(generation):
                self._mobile_unusable = True
            raise
        except AkinatorServerError:
            if not self._is_stale(generation):
                self._mobile_unusable = True
            raise
        self.finished = True
        self.win = True
        self.akitude = "triomphe.png"
        self.id_proposition = ""
        self.progression = "100.00000"
        self.completion = "OK"
        return self

    async def _exclude_mobile(self, generation: int):
        self._ensure_mobile_usable()
        if not self.win:
            raise InvalidChoiceError(
                "You can only exclude when Akinator has proposed a win"
            )
        if self.finished:
            return self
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
        if self._is_stale(generation):
            return self
        try:
            mobile.check_completion(data)
        except TimeoutError:
            if not self._is_stale(generation):
                self._mobile_unusable = True
            raise GameStateUnknownError(
                "The proposal rejection had an uncertain outcome; start a new game."
            ) from None
        except AkinatorServerError as exc:
            if not self._is_stale(generation):
                self._mobile_unusable = True
            raise GameStateUnknownError(
                "Akinator did not accept the rejected proposal; start a new game."
            ) from exc
        if self._is_stale(generation):
            return self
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
            if self._is_stale(generation):
                return self
            completion = mobile.check_completion(continuation, allow_soundlike=True)
            if completion == "soundlike":
                self._apply_mobile_soundlike(str(continuation.get("completion") or ""))
                return self
            parameters = mobile.parse_question_parameters(continuation)
            self._apply_mobile_question(parameters)
        except asyncio.CancelledError:
            if not self._is_stale(generation):
                self._mobile_unusable = True
            raise
        except Exception as exc:
            if not self._is_stale(generation):
                self._mobile_unusable = True
            raise GameStateUnknownError(
                "The proposal was rejected, but the next question could not be "
                "read; start a new game."
            ) from exc
        return self

    async def answer(self, option: str | int):
        async with self._locked():
            self._ensure_game_actionable()
            if self.finished:
                return self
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
            generation = self._generation
            if self._active_transport == "mobile":
                return await self._answer_mobile(answer_index, generation)
            data = self._base_data()
            data["answer"] = answer_index
            data["step_last_proposition"] = self.step_last_proposition
            try:
                resp = await async_request_handler(
                    url=f"{self.uri}/answer",
                    method="POST",
                    data=data,
                    client=self.client,
                    solver_url=self.solver_url,
                    solver_timeout=self.solver_timeout,
                )
                if self._is_stale(generation):
                    return self
                self.handle_response(resp, answer_index=answer_index)
                if self._answer_depth is not None:
                    self._answer_depth += 1
            except asyncio.CancelledError:
                if not self._is_stale(generation):
                    self._web_unusable = True
                raise
            except Exception:
                if not self._is_stale(generation):
                    self._web_unusable = True
                raise
            return self

    async def back(self):
        async with self._locked():
            self._ensure_game_actionable()
            if self.finished:
                return self
            if self._active_transport == "mobile":
                return await self._back_mobile(self._generation)
            if (self._answer_depth == 0) or (
                self._answer_depth is None and int(self.step) <= 0
            ):
                raise CantGoBackAnyFurther("You are already at the first question")
            generation = self._generation
            try:
                resp = await async_request_handler(
                    url=f"{self.uri}/cancel_answer",
                    method="POST",
                    data=self._base_data(),
                    client=self.client,
                    solver_url=self.solver_url,
                    solver_timeout=self.solver_timeout,
                )
                if self._is_stale(generation):
                    return self
                self.handle_response(resp, going_back=True)
                self.win = False
                self.no_question = False
                if self._answer_depth is not None:
                    self._answer_depth -= 1
            except asyncio.CancelledError:
                if not self._is_stale(generation):
                    self._web_unusable = True
                raise
            except Exception:
                if not self._is_stale(generation):
                    self._web_unusable = True
                raise
            return self

    async def exclude(self):
        async with self._locked():
            self._ensure_game_actionable()
            if self.finished:
                return self
            if self._active_transport == "mobile":
                return await self._exclude_mobile(self._generation)
            if not self.win:
                raise InvalidChoiceError(
                    "You can only exclude when Akinator has proposed a win"
                )
            data = self._base_data()
            data["forward_answer"] = "0" if self.no_question else "1"
            generation = self._generation
            try:
                resp = await async_request_handler(
                    url=f"{self.uri}/exclude",
                    method="POST",
                    data=data,
                    client=self.client,
                    solver_url=self.solver_url,
                    solver_timeout=self.solver_timeout,
                )
                if self._is_stale(generation):
                    return self
                if self.no_question:
                    self.handle_soundlike_transition(resp)
                else:
                    self.handle_response(resp)
            except asyncio.CancelledError:
                if not self._is_stale(generation):
                    self._web_unusable = True
                raise
            except Exception:
                if not self._is_stale(generation):
                    self._web_unusable = True
                raise
            return self

    async def choose(self):
        async with self._locked():
            self._ensure_game_actionable()
            if self.finished:
                return self
            if self._active_transport == "mobile":
                return await self._choose_mobile(self._generation)
            if not self.win:
                raise InvalidChoiceError(
                    "You can only choose when Akinator has proposed a win"
                )
            generation = self._generation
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
            try:
                resp = await async_request_handler(
                    url=f"{self.uri}/choice",
                    method="POST",
                    data=data,
                    client=self.client,
                    follow_redirects=True,
                    solver_url=self.solver_url,
                    solver_timeout=self.solver_timeout,
                )
                if self._is_stale(generation):
                    return self
                if resp.status_code not in range(200, 400):
                    resp.raise_for_status()
                self.finished = True
                self.win = True
                self.akitude = "triomphe.png"
                self.id_proposition = ""
                try:
                    text = resp.text
                    win_message = html.unescape(
                        WIN_MESSAGE_PATTERN.search(text).group(1)
                    )
                    already_played = html.unescape(
                        ALREADY_PLAYED_PATTERN.search(text).group(1)
                    )
                    times_selected = TIMES_SELECTED_PATTERN.search(text).group(1)
                    times = html.unescape(TIMES_PATTERN.search(text).group(1))
                    self.question = (
                        f"{win_message}\n{already_played} {times_selected} {times}"
                    )
                except Exception:
                    pass
                self.progression = "100.00000"
            except asyncio.CancelledError:
                if not self._is_stale(generation):
                    self._web_unusable = True
                raise
            except Exception:
                if not self._is_stale(generation):
                    self._web_unusable = True
                raise
            return self

    async def yes(self):
        return await self.answer("yes")

    async def no(self):
        return await self.answer("no")

    async def close(self):
        async with self._locked():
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
