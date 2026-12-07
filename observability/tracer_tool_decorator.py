"""
@trace_tool: one OpenTelemetry span per tool call (OTel GenAI semantic conventions), for code WITHOUT ADK.

ADK already creates an `execute_tool {name}` span for every FunctionTool (google/adk/telemetry/tracing.py),
so in ADK agents this decorator only duplicates spans: use ADK spans + apply_prod_privacy_defaults() there.

Privacy by default: argument VALUES and the result are not recorded, only their shape (type, length, keys).
Opt in per tool:  @trace_tool(log_args={"city", "jql"}, log_result=True)  — even then values are sanitized.
"""
import functools
import inspect
import json
from typing import Any, Callable, Iterable

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

try:  # imported as part of a package (the folder was copied into a project)
    from .redaction import redact_text, sanitize, type_name
except ImportError:  # plain module: references/ is on sys.path
    from redaction import redact_text, sanitize, type_name

tracer = trace.get_tracer("gcp_agent_tools", "2.0.0")
MAX_ATTR = 2000


def _shape(value: Any) -> dict:
    """Metadata only: never the value itself."""
    shape = {"type": type(value).__name__}
    if isinstance(value, (str, bytes, list, tuple, set, dict)):
        shape["len"] = len(value)
    if isinstance(value, dict):
        shape["keys"] = sorted(str(k) for k in list(value)[:20])
    elif isinstance(value, (list, tuple)) and value and isinstance(value[0], dict):
        shape["item_keys"] = sorted(str(k) for k in list(value[0])[:20])
    elif hasattr(type(value), "model_fields"):  # pydantic model (read from the class: on an instance it is deprecated)
        shape["keys"] = sorted(type(value).model_fields)[:20]
    return shape


def _to_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=type_name)[:MAX_ATTR]


def trace_tool(func: Callable | None = None, *, log_args: Iterable[str] = (), log_result: bool = False,
               name: str | None = None):
    """Use as @trace_tool or @trace_tool(log_args={...}, log_result=True). Works for sync and async functions."""
    if func is None:
        return lambda f: trace_tool(f, log_args=log_args, log_result=log_result, name=name)

    tool_name = name or func.__name__
    allowed = frozenset(log_args)
    signature = inspect.signature(func)

    def _start(span, args, kwargs):
        span.set_attribute("gen_ai.operation.name", "execute_tool")
        span.set_attribute("gen_ai.tool.name", tool_name)
        span.set_attribute("gen_ai.tool.type", "function")
        try:
            bound = signature.bind_partial(*args, **kwargs).arguments
        except TypeError:
            bound = dict(kwargs)
        described = {k: (sanitize(v, max_str=500) if k in allowed else _shape(v)) for k, v in bound.items()}
        span.set_attribute("gen_ai.tool.call.arguments", _to_json(described))

    def _finish(span, result):
        payload = sanitize(result, max_str=MAX_ATTR) if log_result else _shape(result)
        span.set_attribute("gen_ai.tool.call.result", _to_json(payload))
        span.set_status(Status(StatusCode.OK))

    def _fail(span, exc):
        msg = redact_text(str(exc), 500)
        span.set_attribute("error.type", type(exc).__name__)
        # not span.record_exception(): it stores the raw message and traceback (secrets) in the span
        span.add_event("exception", {"exception.type": type(exc).__name__, "exception.message": msg})
        span.set_status(Status(StatusCode.ERROR, description=msg[:200]))

    span_name = f"execute_tool {tool_name}"

    if inspect.iscoroutinefunction(func):
        @functools.wraps(func)
        async def async_wrapper(*args, **kwargs):
            with tracer.start_as_current_span(span_name, record_exception=False, set_status_on_exception=False) as span:
                _start(span, args, kwargs)
                try:
                    result = await func(*args, **kwargs)
                except Exception as exc:
                    _fail(span, exc)
                    raise
                _finish(span, result)
                return result
        return async_wrapper

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        with tracer.start_as_current_span(span_name, record_exception=False, set_status_on_exception=False) as span:
            _start(span, args, kwargs)
            try:
                result = func(*args, **kwargs)
            except Exception as exc:
                _fail(span, exc)
                raise
            _finish(span, result)
            return result
    return wrapper
