"""Semantic command errors and exit-code mapping."""

import yaml
from pynetbox.core.query import AllocationError, ParameterValidationError, RequestError

EXIT_SUCCESS = 0
EXIT_ERROR = 1
EXIT_INVALID_INPUT = 2
EXIT_AUTH = 3
EXIT_NOT_FOUND = 4
EXIT_CONFLICT = 5
EXIT_PARTIAL_FAILURE = 6
EXIT_VALIDATION = 7
EXIT_INTERRUPTED = 130


class CommandExit(SystemExit):
    """SystemExit carrying machine-readable error metadata."""

    def __init__(
        self,
        message,
        exit_code=EXIT_ERROR,
        kind="command_error",
        details=None,
        data=None,
    ):
        """Initialize a command failure with a message and semantic code."""
        super().__init__(exit_code)
        self.message = str(message)
        self.exit_code = int(exit_code)
        self.kind = kind
        self.details = details
        self.data = data


class FilterValidationError(Exception):
    """Raised before an API request when schema validation rejects filters."""

    def __init__(self, model, invalid_filters, valid_filters=None, message=None):
        """Initialize a schema filter validation failure."""
        self.model = model
        self.invalid_filters = list(invalid_filters)
        self.valid_filters = list(valid_filters or [])
        if message is None:
            invalid = ", ".join(repr(name) for name in self.invalid_filters)
            message = f"invalid filter parameter(s) for {model}: {invalid}"
        super().__init__(message)


class SchemaUnavailableError(Exception):
    """Raised when requested schema metadata cannot be fetched or loaded."""


def request_error_metadata(exc):
    """Return semantic error metadata for a pynetbox RequestError."""
    status = getattr(getattr(exc, "req", None), "status_code", None)
    details = {"status_code": status, "error": str(exc)}
    if status in (401, 403):
        return "authentication_error", EXIT_AUTH, details
    if status == 404:
        return "not_found", EXIT_NOT_FOUND, details
    if status in (400, 409):
        return "conflict", EXIT_CONFLICT, details
    return "request_error", EXIT_ERROR, details


def exception_metadata(exc):
    """Map an exception to error kind, exit code, and structured details."""
    if isinstance(exc, CommandExit):
        return exc.kind, exc.exit_code, exc.details
    if isinstance(exc, FilterValidationError):
        return (
            "filter_validation_error",
            EXIT_VALIDATION,
            {
                "model": exc.model,
                "invalid_filters": exc.invalid_filters,
                "valid_filters": exc.valid_filters,
            },
        )
    if isinstance(exc, ParameterValidationError):
        return "filter_validation_error", EXIT_VALIDATION, {"error": str(exc)}
    if isinstance(exc, RequestError):
        return request_error_metadata(exc)
    if isinstance(exc, AllocationError):
        return "conflict", EXIT_CONFLICT, {"error": str(exc)}
    if isinstance(exc, FileNotFoundError):
        return "not_found", EXIT_NOT_FOUND, {"filename": exc.filename}
    if isinstance(exc, (AssertionError, ValueError, yaml.YAMLError)):
        return "invalid_input", EXIT_INVALID_INPUT, {"error": str(exc)}
    if isinstance(exc, SchemaUnavailableError):
        return "schema_unavailable", EXIT_ERROR, {"error": str(exc)}
    return "internal_error", EXIT_ERROR, {"error": str(exc)}
