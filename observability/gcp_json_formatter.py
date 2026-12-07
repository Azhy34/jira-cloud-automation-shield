"""
Structured JSON logging for Cloud Logging with Cloud Trace correlation and one redaction choke point.

Every record (own code AND third-party libraries such as httpx) goes through GCPJsonFormatter.format():
the whole payload (message + extra + traceback) is masked by redaction.sanitize() in one call,
then the trace fields are added. Nothing is printed around it.
uvicorn/gunicorn loggers (propagate=False by default) are re-routed to the root handler by setup_gcp_logging().
"""
import json
import logging
import os
import sys
from datetime import datetime, timezone

try:  # imported as part of a package (the folder was copied into a project)
    from .otel_setup import resolve_project_id
    from .redaction import redact_text, register_env_secrets, sanitize, type_name
except ImportError:  # plain module: references/ is on sys.path
    from otel_setup import resolve_project_id
    from redaction import redact_text, register_env_secrets, sanitize, type_name

try:
    from opentelemetry import trace
    OTEL_AVAILABLE = True
except ImportError:
    OTEL_AVAILABLE = False

DEFAULT_SERVICE = os.getenv("K_SERVICE", "app")
NOISY_LOGGERS = ("httpx", "httpcore", "urllib3", "hpack")  # httpx logs full URLs (with ?key=...) at INFO
# Servers install their own handlers (propagate=False) BEFORE the app module is imported, so records of these
# loggers never reach the root logger. Access lines contain the request URL, i.e. `?key=...` query secrets.
SERVER_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access", "gunicorn", "gunicorn.error", "gunicorn.access")

_RESERVED = {
    "args", "asctime", "created", "exc_info", "exc_text", "filename", "funcName", "levelname", "levelno",
    "lineno", "message", "module", "msecs", "msg", "name", "pathname", "process", "processName",
    "relativeCreated", "stack_info", "taskName", "thread", "threadName",
}


def _trace_fields(project_id: str | None) -> dict:
    if not (OTEL_AVAILABLE and project_id):
        return {}  # a wrong project id silently breaks correlation, so no id -> no trace field
    ctx = trace.get_current_span().get_span_context()
    if not ctx.is_valid:
        return {}
    return {
        "logging.googleapis.com/trace": f"projects/{project_id}/traces/{ctx.trace_id:032x}",
        "logging.googleapis.com/spanId": f"{ctx.span_id:016x}",
        "logging.googleapis.com/trace_sampled": bool(ctx.trace_flags.sampled),
    }


class GCPJsonFormatter(logging.Formatter):
    """JSON line per record: severity, message, time, extra fields, sourceLocation, trace correlation."""

    def __init__(self, project_id: str | None = None, service_name: str = DEFAULT_SERVICE, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.project_id = project_id or resolve_project_id()
        self.service_name = service_name

    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage()
        if record.exc_info:
            # Error Reporting parses the stack trace from the message field
            message = f"{message}\n{self.formatException(record.exc_info)}"
        if record.stack_info:
            message = f"{message}\n{self.formatStack(record.stack_info)}"

        payload = {
            "severity": record.levelname,
            "message": message,
            "time": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "logger": record.name,
            "serviceContext": {"service": self.service_name},
            "logging.googleapis.com/sourceLocation": {
                "file": record.pathname, "line": str(record.lineno), "function": record.funcName,
            },
        }
        for key, value in record.__dict__.items():  # extra={...}
            if key not in _RESERVED and not key.startswith("_") and key not in payload:
                payload[key] = value

        payload = sanitize(payload, max_str=20000)  # the single choke point
        payload.update(_trace_fields(self.project_id))
        return json.dumps(payload, ensure_ascii=False, default=type_name)


class LocalTextFormatter(logging.Formatter):
    """Human-readable lines for local runs, masked the same way."""

    def format(self, record: logging.LogRecord) -> str:
        line = f"{self.formatTime(record)} [{record.levelname}] {record.name}: {record.getMessage()}"
        extras = {k: v for k, v in record.__dict__.items() if k not in _RESERVED and not k.startswith("_")}
        if extras:
            line += " | " + json.dumps(sanitize(extras), ensure_ascii=False, default=type_name)
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return redact_text(line, 20000)


def setup_gcp_logging(service_name: str = DEFAULT_SERVICE, level: int = logging.INFO,
                      json_mode: bool | None = None, register_env: bool = True, stream=None) -> logging.Logger:
    """Install the formatter on the root logger (stdout by default), so library logs are masked too.

    stream: where the lines go. Pass sys.stderr for an MCP server on stdio: stdout carries the protocol there
    and one stray line on it breaks the client.

    json_mode=None -> JSON on Cloud Run/GKE (K_SERVICE / KUBERNETES_SERVICE_HOST / JSON_LOGGING=1), text locally.
    register_env=True -> values of env vars named like *_KEY/*_TOKEN/*SECRET*/*PASSWORD* are masked by exact match,
    which also covers keys with no recognizable format (RapidAPI, Exa, webhook secrets).

    uvicorn and gunicorn: they configure the "uvicorn", "uvicorn.error", "uvicorn.access" (and gunicorn.*) loggers
    with their own plain-text handlers and propagate=False before your module is imported, so a root-logger-only
    setup never sees them (live result on Cloud Run: plain-text access lines, no trace field, `GET /health?key=...`
    unmasked). This function therefore removes their handlers and sets propagate=True, which re-routes those
    records through the root handler: JSON, trace correlation and redaction. Call it at app import time
    (`uvicorn main:app`, the server has already configured its loggers by then). With a programmatic
    `uvicorn.run(app)` pass `log_config=None`, otherwise uvicorn re-applies its own logging config afterwards.
    To keep access lines out of Cloud Logging entirely, run uvicorn with `--no-access-log`.
    """
    if json_mode is None:
        json_mode = bool(os.getenv("K_SERVICE") or os.getenv("KUBERNETES_SERVICE_HOST")
                         or os.getenv("JSON_LOGGING", "").lower() in ("1", "true", "yes"))
    if register_env:
        register_env_secrets()
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(GCPJsonFormatter(service_name=service_name) if json_mode else LocalTextFormatter())
    root = logging.getLogger()
    root.setLevel(level)
    root.handlers = [handler]
    for name in NOISY_LOGGERS:
        logging.getLogger(name).setLevel(max(level, logging.WARNING))
    for name in SERVER_LOGGERS:  # re-route server loggers through the root formatter (see docstring)
        server_logger = logging.getLogger(name)
        server_logger.handlers = []
        server_logger.propagate = True
    logging.captureWarnings(True)  # warnings.warn(...) becomes a JSON record instead of a raw stderr line
    return root
