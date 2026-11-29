"""
W3C Trace Context propagation across process boundaries (Pub/Sub, Cloud Tasks, HTTP calls between agents).

Use it ONLY when a network or queue hop breaks the single process. Inside one process the span context
already lives in a ContextVar and nothing has to be passed around.
"""

from typing import Any, Dict, Optional

from opentelemetry import context as otel_context
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

_propagator = TraceContextTextMapPropagator()


def inject_trace_to_attributes(carrier: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """
    Packs the active OTel trace context into a dict to send along with:
    - Pub/Sub message attributes
    - Cloud Tasks HTTP headers
    - agent-to-agent HTTP requests

    Example result:
    {"traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"}
    """
    if carrier is None:
        carrier = {}
    _propagator.inject(carrier)
    return carrier


def extract_trace_from_attributes(carrier: Dict[str, Any]) -> otel_context.Context:
    """
    Restores the trace context from incoming attributes/headers on the worker side:

    >>> incoming_ctx = extract_trace_from_attributes(message.attributes)
    >>> with tracer.start_as_current_span("worker.process_task", context=incoming_ctx):
    ...     run_task()  # RAG / LLM work continues the same trace
    """
    string_carrier = {str(k): str(v) for k, v in carrier.items()} if carrier else {}
    return _propagator.extract(string_carrier)
