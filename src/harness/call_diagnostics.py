"""Observed call events: a thread-local sink that HTTP clients and native loggers report to.

A track installs its own sink with ``diagnostic_context``; without one, ``emit`` does nothing.
Never synthesize product execution steps.
"""
import logging
from pathlib import Path
from typing import Any
import threading
from contextlib import contextmanager

_LOCAL = threading.local()
_SECRET = {"authorization", "proxy-authorization", "cookie", "set-cookie", "api_key", "apikey", "api-key", "x-api-key", "x-bb-api-key", "x-browser-use-api-key", "token", "password", "secret"}

def redact(value):
    if isinstance(value, dict):
        return {k: "[REDACTED]" if str(k).lower() in _SECRET else redact(v) for k,v in value.items()}
    if isinstance(value, list): return [redact(v) for v in value]
    return value

def emit(event, **fields):
    sink=getattr(_LOCAL,"sink",None)
    if sink:sink.emit("caller",event,**fields)

class NativeHandler(logging.Handler):
    def emit(self, record):
        sink=getattr(_LOCAL,"sink",None)
        if sink:
            sink.emit("native_library", "logging_record", logger=record.name,level=record.levelname,message=record.getMessage(),file=record.pathname,line=record.lineno,
                      exception=self.formatter.formatException(record.exc_info) if record.exc_info and self.formatter else None)

@contextmanager
def diagnostic_context(sink, names=("urllib3","requests","langchain_community")):
    old=getattr(_LOCAL,"sink",None);_LOCAL.sink=sink
    handler=NativeHandler();handler.setFormatter(logging.Formatter())
    loggers=[logging.getLogger(name) for name in names]
    levels=[logger.level for logger in loggers]
    if sink:
        for logger in loggers:logger.setLevel(logging.DEBUG);logger.addHandler(handler)
    try:yield
    finally:
        if sink:
            for logger,level in zip(loggers,levels,strict=True):logger.removeHandler(handler);logger.setLevel(level)
        _LOCAL.sink=old


PUBLIC_CALL_LOG_ROOT = "call-logs"


def public_call_log_binding(value: dict[str, Any] | None) -> dict[str, Any] | None:
    """Normalize a public call-log binding and reject partial/unsafe claims."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("Public call-log binding must be an object")
    if set(value) != {"path", "sha256", "bytes"}:
        raise ValueError("Public call-log binding must contain only path, sha256 and bytes")
    path = Path(str(value.get("path", "")))
    if not path.parts or path.parts[0] != PUBLIC_CALL_LOG_ROOT:
        raise ValueError("Public call logs must stay under call-logs")
    digest, size = value.get("sha256"), value.get("bytes")
    if (not isinstance(digest, str) or len(digest) != 64
            or any(char not in "0123456789abcdef" for char in digest)):
        raise ValueError("Public call log has an invalid SHA-256 binding")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise ValueError("Public call log has an invalid byte-size binding")
    return {"path": path.as_posix(), "sha256": digest, "bytes": size}


def record_public_call_log_bindings(record: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect the final and every retained retry call log."""
    values: list[dict[str, Any]] = []
    metadata = record.get("provider_metadata", {})
    for attempt in metadata.get("retry", {}).get("attempts", []):
        binding = public_call_log_binding(attempt.get("call_log"))
        if binding:
            values.append(binding)
    final = public_call_log_binding(metadata.get("call_log"))
    if final:
        values.append(final)
    seen: dict[str, tuple[str, int]] = {}
    for binding in values:
        identity = binding["sha256"], binding["bytes"]
        if binding["path"] in seen and seen[binding["path"]] != identity:
            raise ValueError("Public call log has conflicting bindings: " + binding["path"])
        seen[binding["path"]] = identity
    return [dict(path=path, sha256=digest, bytes=size)
            for path, (digest, size) in seen.items()]
