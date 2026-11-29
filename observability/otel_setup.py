"""
OpenTelemetry bootstrap for Cloud Trace + project id resolution.

Without a configured TracerProvider the OTel API hands out no-op spans: span_context.is_valid is False,
the formatter cannot add logging.googleapis.com/trace and @trace_tool spans go nowhere.
Call setup_tracing() once at process start (non-ADK services, or a custom FastAPI around ADK).
ADK CLI deployments (`adk deploy cloud_run --trace_to_cloud`, `adk web --trace_to_cloud`) configure
their own provider: there, call only apply_prod_privacy_defaults().

Every exporter that setup_tracing() installs is wrapped in RedactingSpanExporter, because auto-instrumentation
(FastAPIInstrumentor, HTTPXClientInstrumentor, ...) writes `http.url` / `url.query` with the full query string,
`?key=...` included, into span attributes, and that path does not go through @trace_tool.
"""
import logging
import os
import urllib.request

try:  # imported as part of a package (the folder was copied into a project)
    from .redaction import MASK, is_sensitive_key, redact_text
except ImportError:  # plain module: references/ is on sys.path
    from redaction import MASK, is_sensitive_key, redact_text

try:
    from opentelemetry.sdk.trace.export import SpanExporter
except ImportError:  # opentelemetry-sdk missing: setup_tracing() cannot run anyway
    SpanExporter = object

_log = logging.getLogger(__name__)
_METADATA_PATH = "/computeMetadata/v1/project/project-id"


def resolve_project_id(timeout: float = 1.0) -> str | None:
    """env -> metadata server (Cloud Run/GCE/GKE) -> None.

    Cloud Run does NOT set GOOGLE_CLOUD_PROJECT (only PORT, K_SERVICE, K_REVISION, K_CONFIGURATION),
    so on Cloud Run the project id comes from the metadata server.
    GCE_METADATA_HOST overrides the host, the same variable google-auth honors.
    """
    for var in ("GOOGLE_CLOUD_PROJECT", "GCP_PROJECT", "GCLOUD_PROJECT"):
        if os.getenv(var):
            return os.environ[var]
    on_gcp = any(os.getenv(v) for v in ("K_SERVICE", "CLOUD_RUN_JOB", "KUBERNETES_SERVICE_HOST", "GCE_METADATA_HOST"))
    if not on_gcp:
        return None
    host = os.getenv("GCE_METADATA_HOST", "metadata.google.internal")
    req = urllib.request.Request(f"http://{host}{_METADATA_PATH}", headers={"Metadata-Flavor": "Google"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # metadata must bypass proxies
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.read().decode().strip() or None
    except Exception:  # noqa: BLE001
        return None


# --- span redaction ---------------------------------------------------------------------------------
_SPAN_MAX_STR = 20000
_QUERY_STRING_KEYS = {"url.query", "http.query", "http.query_string"}  # hold "a=1&key=..." without the leading "?"


def _redact_value(key: str, value):
    if is_sensitive_key(key):
        return MASK
    if isinstance(value, str):
        if key in _QUERY_STRING_KEYS and value:
            return redact_text("?" + value, _SPAN_MAX_STR)[1:]  # the "?" lets the query-string patterns match
        return redact_text(value, _SPAN_MAX_STR)
    if isinstance(value, (list, tuple)):  # OTel array attributes: str / bool / int / float items
        return [redact_text(item, _SPAN_MAX_STR) if isinstance(item, str) else item for item in value]
    return value


def _redact_attributes(attributes):
    if not attributes:
        return attributes
    return {key: _redact_value(key, value) for key, value in attributes.items()}


def _redact_span(span):
    """Rebuild a ReadableSpan with attributes, events (exception.message/stacktrace), links and status redacted."""
    from opentelemetry.sdk.trace import Event, ReadableSpan
    from opentelemetry.trace import Link
    from opentelemetry.trace.status import Status, StatusCode

    events = tuple(Event(e.name, _redact_attributes(e.attributes), e.timestamp) for e in (span.events or ()))
    links = tuple(Link(link.context, _redact_attributes(link.attributes)) for link in (span.links or ()))
    status = span.status
    if status.status_code is StatusCode.ERROR and status.description:
        status = Status(StatusCode.ERROR, redact_text(status.description, 500))
    return ReadableSpan(
        name=redact_text(span.name, 500), context=span.context, parent=span.parent, resource=span.resource,
        attributes=_redact_attributes(span.attributes), events=events, links=links, kind=span.kind,
        status=status, start_time=span.start_time, end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class RedactingSpanExporter(SpanExporter):
    """Wraps any SpanExporter and masks secrets/PII in every span just before it leaves the process.

    Covers spans the skill does not create itself: FastAPI/httpx/requests auto-instrumentation (`http.url`,
    `url.full`, `url.query`, `http.target` with `?key=...`), library spans, ADK spans. Rules:
      - string attribute values -> redaction.redact_text();
      - values under sensitive keys (api_key, token, password, authorization, cookie, ...) -> "[REDACTED]";
      - sequences of strings are redacted item by item;
      - event attributes (exception.message, exception.stacktrace), link attributes, the span name and
        the status description are redacted too.
    Fails closed: a span that cannot be redacted is dropped, never exported raw.
    """

    def __init__(self, exporter):
        self._inner = exporter

    def export(self, spans):
        from opentelemetry.sdk.trace.export import SpanExportResult

        safe = []
        for span in spans:
            try:
                safe.append(_redact_span(span))
            except Exception:  # noqa: BLE001
                _log.warning("span %r dropped: redaction failed", getattr(span, "name", "?"))
        if not safe:
            return SpanExportResult.SUCCESS
        return self._inner.export(safe)

    def shutdown(self):
        return self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000):
        return self._inner.force_flush(timeout_millis)


def make_redacting_exporter(exporter):
    """Wrap `exporter` in RedactingSpanExporter (idempotent)."""
    return exporter if isinstance(exporter, RedactingSpanExporter) else RedactingSpanExporter(exporter)


def build_sampler(sample_ratio: float = 1.0, respect_upstream_sampling: bool = False):
    """The sampler setup_tracing() installs (trade-offs are described in its docstring)."""
    from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

    ratio = TraceIdRatioBased(sample_ratio)
    if respect_upstream_sampling:
        return ParentBased(ratio)
    return ParentBased(root=ratio, remote_parent_not_sampled=ratio)


def setup_tracing(service_name: str, exporter=None, sample_ratio: float = 1.0,
                  respect_upstream_sampling: bool = False, redact_spans: bool = True):
    """Install a TracerProvider once and return it.

    exporter=None -> CloudTraceSpanExporter when a project id is known (pip install opentelemetry-exporter-gcp-trace),
    otherwise spans stay local (valid trace ids for log correlation, nothing exported).
    exporter=<SpanExporter> -> use it (tests: InMemorySpanExporter).
    redact_spans=True -> every exporter installed here is wrapped in RedactingSpanExporter (see its docstring).
    Set False only if the exporter already sits behind your own redaction.

    Sampling. Cloud Run forwards `traceparent` / `X-Cloud-Trace-Context` and samples only a small share of requests
    (live result: 1 of 5 requests carried the "sampled" flag). A plain ParentBased sampler obeys the incoming
    "not sampled" flag, so most requests were not exported while their log lines still carried a trace id that
    does not exist in Cloud Trace. Default here: ParentBased(root=ratio, remote_parent_not_sampled=ratio): requests
    the upstream marked "not sampled" are sampled with probability `sample_ratio` as well, requests it marked
    "sampled" are always kept. `sample_ratio` therefore controls the real export rate (1.0 = every request).
    Trade-off: Cloud Trace bills per span beyond the monthly free tier, so for high-traffic services lower
    `sample_ratio` (for example 0.1) instead of exporting everything.
    respect_upstream_sampling=True restores plain ParentBased(ratio): the incoming flag decides, `sample_ratio`
    applies to root spans only, and many requests stay invisible in Cloud Trace.
    """
    from opentelemetry import trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

    def _wrap(span_exporter):
        return make_redacting_exporter(span_exporter) if redact_spans else span_exporter

    current = trace.get_tracer_provider()
    if isinstance(current, TracerProvider):  # already configured (e.g. by ADK --trace_to_cloud)
        if exporter is not None:
            current.add_span_processor(SimpleSpanProcessor(_wrap(exporter)))
        return current

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}),
                              sampler=build_sampler(sample_ratio, respect_upstream_sampling))
    if exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(_wrap(exporter)))
    else:
        project_id = resolve_project_id()
        if project_id:
            try:
                from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter
                provider.add_span_processor(BatchSpanProcessor(_wrap(CloudTraceSpanExporter(project_id=project_id))))
            except ImportError:
                _log.warning("opentelemetry-exporter-gcp-trace is not installed: spans are not exported to Cloud Trace")
    trace.set_tracer_provider(provider)
    return provider


def apply_prod_privacy_defaults() -> None:
    """Keep prompts, LLM responses and tool args/results out of ADK spans (Cloud Trace).

    ADK writes them into gcp.vertex.agent.llm_request / llm_response / tool_call_args / tool_response
    unless ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS is false (default: true).
    setdefault keeps an explicit opt-in for debugging environments.
    """
    os.environ.setdefault("ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS", "false")
    os.environ.setdefault("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "NO_CONTENT")
