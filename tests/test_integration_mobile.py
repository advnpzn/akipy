"""Live mobile-API integration smoke tests.

These tests do not need FlareSolverr or a challenge solver because the mobile
JSON transport is independent of the website's Cloudflare challenge.
"""

from __future__ import annotations

import pytest

from akipy import Akinator
from akipy.async_akinator import Akinator as AsyncAkinator

pytestmark = [pytest.mark.integration, pytest.mark.slow]
core = pytest.mark.integration_core


@pytest.fixture
def mobile_aki():
    with Akinator(transport="mobile") as instance:
        yield instance


@pytest.fixture
async def async_mobile_aki():
    async with AsyncAkinator(transport="mobile") as instance:
        yield instance


def _play_to_win(aki: Akinator, max_steps: int = 40) -> None:
    for _ in range(max_steps):
        if aki.win or aki.finished:
            break
        aki.answer("yes")


async def _async_play_to_win(aki: AsyncAkinator, max_steps: int = 40) -> None:
    for _ in range(max_steps):
        if aki.win or aki.finished:
            break
        await aki.answer("yes")


@core
def test_auto_selects_mobile_and_plays():
    with Akinator() as aki:
        aki.start_game("en")
        assert aki.active_transport == "mobile"
        assert isinstance(aki.question, str) and aki.question
        assert aki.akitude_url.startswith(
            "https://en.akinator.com/assets/img/akitudes_670x1096/"
        )
        aki.answer("yes")
        assert aki.win or int(aki.step) > 0


@core
def test_mobile_back_and_child_mode(mobile_aki: Akinator):
    mobile_aki.start_game("en", child_mode=True)
    assert mobile_aki.active_transport == "mobile"
    assert mobile_aki.child_mode is True
    mobile_aki.answer("yes")
    if not mobile_aki.win and not mobile_aki.finished:
        question = mobile_aki.question
        mobile_aki.back()
        assert mobile_aki.question != question or mobile_aki.step == "0"


@core
def test_mobile_proposal_reject_and_continue(mobile_aki: Akinator):
    mobile_aki.start_game("en")
    _play_to_win(mobile_aki)
    if not mobile_aki.win or mobile_aki.finished:
        pytest.skip("Could not reach a non-finished mobile proposal")
    assert mobile_aki.name_proposition
    mobile_aki.exclude()
    assert mobile_aki.win is False
    assert not mobile_aki.finished
    assert isinstance(mobile_aki.question, str) and mobile_aki.question


@core
@pytest.mark.asyncio
async def test_async_auto_selects_mobile_and_plays():
    async with AsyncAkinator() as aki:
        await aki.start_game("en")
        assert aki.active_transport == "mobile"
        assert isinstance(aki.question, str) and aki.question
        await aki.answer("yes")
        assert aki.win or int(aki.step) > 0


@core
@pytest.mark.asyncio
async def test_async_mobile_choose_finishes_game(async_mobile_aki: AsyncAkinator):
    await async_mobile_aki.start_game("en")
    await _async_play_to_win(async_mobile_aki)
    if not async_mobile_aki.win or async_mobile_aki.finished:
        pytest.skip("Could not reach a non-finished async mobile proposal")
    await async_mobile_aki.choose()
    assert async_mobile_aki.finished is True
    assert async_mobile_aki.win is True
    assert async_mobile_aki.akitude == "triomphe.png"
