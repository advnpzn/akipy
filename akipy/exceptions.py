class InvalidLanguageError(ValueError):
    """Raise when the user input language is invalid or not supported by Akinator"""

    pass


class CantGoBackAnyFurther(Exception):
    """Raise when the user is in the first question and tries to go back further"""

    pass


class InvalidChoiceError(ValueError):
    """Raise when the user input is not a valid answer for the current question"""

    pass


class InvalidThemeError(ValueError):
    """Raise when the user input theme is not a valid theme for the selected language"""

    pass


class AkinatorServerError(RuntimeError):
    """Raise when Akinator rejects a game request despite an HTTP 200 response."""

    pass


class StartGameError(AkinatorServerError):
    """Raise when every configured transport failed to start a game."""

    def __init__(
        self,
        message: str = "Could not start an Akinator game with any transport",
        *,
        web_error: BaseException | None = None,
        mobile_error: BaseException | None = None,
    ) -> None:
        super().__init__(message)
        self.web_error = web_error
        self.mobile_error = mobile_error


class GameStateUnknownError(AkinatorServerError):
    """Raise when a request may have changed server state and the game is unusable."""

    pass


class CloudflareBlockedError(Exception):
    """Raise when Cloudflare blocks the request and no challenge solver is configured."""

    def __init__(
        self,
        message: str = (
            "Request blocked by Cloudflare. Pass solver_url to Akinator() "
            "to solve the challenge via FlareSolverr, TRAWL, or any "
            "FlareSolverr-compatible service "
            "(e.g. solver_url='http://localhost:8191')."
        ),
    ):
        super().__init__(message)


class SolverError(Exception):
    """Raise when a challenge solver (FlareSolverr, TRAWL, etc.) fails or returns bad data."""

    pass


class SolverUnavailableError(SolverError):
    """Raise when a challenge solver cannot be reached or reports an external failure."""

    pass


FlareSolverrError = SolverError  # alias
