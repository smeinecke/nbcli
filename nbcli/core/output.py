"""Helpers for stable machine-readable command output."""

import json
import logging
from collections.abc import Mapping
from datetime import date, datetime
from pynetbox.core.response import Record, RecordSet
from nbcli.core.utils import redact_sensitive

OUTPUT_VERSION = 1


def to_jsonable(value):
    """Convert pynetbox and Python values into JSON-serializable data."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Record):
        return {key: to_jsonable(item) for key, item in dict(value).items()}
    if isinstance(value, RecordSet):
        return [to_jsonable(item) for item in value]
    if isinstance(value, Mapping):
        return {str(key): to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_jsonable(item) for item in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")

    if not isinstance(value, str):
        try:
            return {key: to_jsonable(item) for key, item in dict(value).items()}
        except (TypeError, ValueError, AttributeError):
            pass

    serialize = getattr(value, "serialize", None)
    if callable(serialize):
        return to_jsonable(serialize())
    return str(value)


def json_envelope(command, ok=True, data=None, warnings=None, errors=None):
    """Build the uniform JSON response envelope for a command."""
    return {
        "ok": bool(ok),
        "output_version": OUTPUT_VERSION,
        "command": command,
        "data": to_jsonable(data),
        "warnings": to_jsonable(warnings or []),
        "errors": to_jsonable(errors or []),
    }


def print_json_envelope(command, ok=True, data=None, warnings=None, errors=None):
    """Print one complete JSON envelope to stdout."""
    envelope = json_envelope(
        command,
        ok=ok,
        data=data,
        warnings=warnings,
        errors=errors,
    )
    print(json.dumps(envelope, sort_keys=True))


def error_object(kind, message, exit_code=1, details=None):
    """Return a normalized, redacted error object for JSON output."""
    error = {
        "type": kind,
        "message": str(message),
        "exit_code": int(exit_code),
    }
    if details:
        error["details"] = to_jsonable(redact_sensitive(details))
    return error


class LogCapture(logging.Handler):
    """Capture non-fatal warning/error log records during a command run."""

    def __init__(self):
        """Initialize in-memory log capture."""
        super().__init__(level=logging.WARNING)
        self.records = []

    def emit(self, record):
        """Store warning and error records; fatal errors are handled centrally."""
        if record.levelno >= logging.CRITICAL:
            return
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        self.records.append(
            {
                "level": record.levelname,
                "logger": record.name,
                "message": message,
            }
        )

    def entries(self):
        """Return captured records in emitted order."""
        return list(self.records)


class OperationCollector:
    """Collect structured mutation results for JSON command output."""

    def __init__(self):
        """Initialize an empty operation list and fixed summary counts."""
        self.operations = []
        self.summary = {
            "created": 0,
            "updated": 0,
            "unchanged": 0,
            "deleted": 0,
            "failed": 0,
        }

    def add(self, model, action, obj=None, lookup=None, error=None, **details):
        """Record one mutation result and return its operation entry."""
        display = None
        if obj is not None:
            for attr in ("display", "name", "label", "address", "prefix"):
                value = getattr(obj, attr, None)
                if isinstance(value, (str, int, float, bool)):
                    display = str(value)
                    break
            if display is None and isinstance(obj, Record):
                display = str(obj)
            if display is None and lookup is None:
                display = type(obj).__name__
        if display is None:
            display = str(lookup) if lookup is not None else str(model)

        operation = {
            "model": str(model),
            "id": getattr(obj, "id", None),
            "display": display,
            "lookup": str(lookup) if lookup is not None else None,
            "action": action,
            "error": str(error) if error is not None else None,
        }
        for key, value in details.items():
            if value is not None:
                operation[key] = value
        self.operations.append(operation)
        self.summary[action] = self.summary.get(action, 0) + 1
        return operation

    def data(self):
        """Return the standard mutation data shape."""
        return {"operations": self.operations, "summary": self.summary}

    @property
    def failed(self):
        """Return whether any operation failed."""
        return bool(self.summary.get("failed"))

    @property
    def completed(self):
        """Return whether at least one mutation completed successfully."""
        return any(count for action, count in self.summary.items() if action != "failed")
