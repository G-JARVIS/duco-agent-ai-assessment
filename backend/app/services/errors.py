"""Typed application errors mapped to explicit HTTP responses."""


class ApplicationError(Exception):
    """An expected application failure with a stable API error code."""

    def __init__(self, code: str, message: str, status_code: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
