from __future__ import annotations

from typing import Any


class AppError(Exception):
    code = "app_error"

    def __init__(self, message: str, *, code: str | None = None, detail: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        self.detail = detail or {}


class BrowserError(AppError):
    code = "browser_error"


class SessionNotLoggedIn(BrowserError):
    code = "session_required"


class AutomationError(BrowserError):
    code = "automation_failed"


class FormAutomationError(AutomationError):
    code = "form_error"


class BrowserBusyError(BrowserError):
    code = "browser_busy"


class NotFoundError(AppError):
    code = "not_found"


class ConflictError(AppError):
    code = "conflict"


class ValidationError(AppError):
    code = "validation_error"

    def __init__(self, message: str, *, errors: list[str] | None = None, warnings: list[str] | None = None):
        self.errors = errors or []
        self.warnings = warnings or []
        super().__init__(
            message,
            detail={"errors": self.errors, "warnings": self.warnings},
        )


class DuplicateWarningError(AppError):
    code = "duplicate_warning"

    def __init__(self, message: str, *, warnings: list[str], order: dict[str, Any] | None = None):
        self.warnings = warnings
        super().__init__(message, detail={"warnings": warnings, "order": order})
