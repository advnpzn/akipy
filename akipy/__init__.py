"""
akipy - A Python wrapper library for Akinator

:copyright: (c) 2024, advnpzn
:license: MIT, see LICENSE for more details.
"""

from .akinator import Akinator as Akinator
from . import async_akinator as async_akinator
from .exceptions import (
    AkinatorServerError,
    CantGoBackAnyFurther,
    CloudflareBlockedError,
    FlareSolverrError,
    GameStateUnknownError,
    InvalidChoiceError,
    InvalidLanguageError,
    InvalidThemeError,
    SolverError,
    SolverUnavailableError,
    StartGameError,
)

__all__ = [
    "Akinator",
    "async_akinator",
    "AkinatorServerError",
    "CantGoBackAnyFurther",
    "CloudflareBlockedError",
    "FlareSolverrError",
    "GameStateUnknownError",
    "InvalidChoiceError",
    "InvalidLanguageError",
    "InvalidThemeError",
    "SolverError",
    "SolverUnavailableError",
    "StartGameError",
]
