"""Errors the engine raises. The v2 API turns them into {"error": {"code", "message", ...}}."""
from __future__ import annotations


class EngineError(Exception):
    status = 400
    code = "bad_request"

    def __init__(self, message: str, **extra):
        super().__init__(message)
        self.message = message
        self.extra = extra


class NotFound(EngineError):
    status, code = 404, "not_found"


class Forbidden(EngineError):
    status, code = 403, "forbidden"


class Conflict(EngineError):
    """Someone else saved first. `extra['task']` carries the latest version for the screen."""
    status, code = 409, "version_conflict"


class Invalid(EngineError):
    status, code = 422, "invalid"


class NotReady(EngineError):
    status, code = 503, "engine_not_ready"


class SignedOut(EngineError):
    status, code = 401, "signed_out"


class TooMany(EngineError):
    status, code = 429, "too_many_attempts"
