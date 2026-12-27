"""Application errors with a stable JSON envelope."""

from __future__ import annotations

from typing import Any

ERROR_STATUS: dict[str, int] = {
    "INVALID_REQUEST": 400,
    "INVALID_PROFILE": 400,
    "UNAUTHORIZED": 401,
    "FORBIDDEN": 403,
    "DIET_VIOLATION": 403,
    "ALLERGEN_VIOLATION": 403,
    "NOT_FOUND": 404,
    "EMAIL_TAKEN": 409,
    "CART_HAS_OTHER_RESTAURANT": 409,
    "CART_CHANGED": 409,
    "CART_EMPTY": 400,
    "NOT_IN_CART": 404,
    "CART_FULL": 400,
    "INVALID_QUANTITY": 400,
    "MAX_TOTAL_EXCEEDED": 409,
    "OUTSIDE_DELIVERY_CITY": 409,
    "RESTAURANT_CLOSED": 409,
    "CONFIRMATION_INVALID": 400,
    "CONFIRMATION_EXPIRED": 409,
    "CONFIRMATION_ALREADY_USED": 409,
    "ACK_REQUIRED": 409,
    "USER_CONFIRMATION_REQUIRED": 409,
    "NOT_CANCELLABLE": 409,
    "PAYLOAD_TOO_LARGE": 413,
    "METHOD_NOT_ALLOWED": 405,
    "RATE_LIMITED": 429,
    "INTERNAL_ERROR": 500,
}


class AppError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int | None = None,
        details: dict[str, Any] | list[Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code or ERROR_STATUS.get(code, 400)
        self.details = details

    def error_dict(self) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details is not None:
            error["details"] = self.details
        return error

    def to_payload(self) -> dict[str, Any]:
        return {"error": self.error_dict()}


def error_payload(code: str, message: str, details: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    return {"error": error}
