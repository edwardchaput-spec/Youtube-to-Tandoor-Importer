from __future__ import annotations


class AppError(Exception):
    """An expected failure with a safe browser-facing message."""

    def __init__(
        self,
        public_message: str,
        *,
        code: str = "request_failed",
        status_code: int = 400,
        detail: str = "",
        retryable: bool = False,
    ) -> None:
        super().__init__(detail or public_message)
        self.public_message = public_message
        self.code = code
        self.status_code = status_code
        self.detail = detail
        self.retryable = retryable


class InputError(AppError):
    def __init__(self, message: str, *, code: str = "invalid_input") -> None:
        super().__init__(message, code=code, status_code=400)


class BusyError(AppError):
    def __init__(self, message: str) -> None:
        super().__init__(
            message,
            code="busy",
            status_code=503,
            retryable=True,
        )


class ExternalServiceError(AppError):
    def __init__(
        self,
        service: str,
        public_message: str,
        *,
        detail: str = "",
        retryable: bool = True,
        status_code: int = 502,
        code: str | None = None,
    ) -> None:
        super().__init__(
            public_message,
            code=code or f"{service.lower()}_error",
            status_code=status_code,
            detail=detail,
            retryable=retryable,
        )
        self.service = service
