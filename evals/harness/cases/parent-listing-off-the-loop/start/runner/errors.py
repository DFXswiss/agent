"""What an operation of the runner ends with."""


class CheckFailed(Exception):
    """A pre-check refused the operation: `code` and the sentence for the session."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class UpstreamError(Exception):
    """GitHub answered outside its contract."""
