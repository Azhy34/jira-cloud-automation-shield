"""Model Context Protocol (MCP) Server for Jira Cloud Automation Shield (MCP Python SDK v2.3.0).

Every tool runs the 4-stage pipeline:
  Tier Router -> Layer 1 Pydantic Input Guard -> Pre-flight Checks (Tier 2) -> Shared Client (lifespan)
  -> Typed ServiceResult (auto-generated MCP outputSchema) -> OpenTelemetry @trace_tool & GCP JSON Logs.

Agent Skills in `skills/` are served as Skills over MCP (SEP-2640): the server declares the
`io.modelcontextprotocol/skills` extension, answers `skills/list` / `skills/get`, and serves every
skill file as the resource `skill://<name>/<file>` (see `features/skills_over_mcp`).
"""

import logging
import os
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Type

from dotenv import load_dotenv
from mcp.server.mcpserver import Context, MCPServer
from opentelemetry import trace
from pydantic import BaseModel, ValidationError

ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT / "skills"
SERVICE_NAME = "jira-automation-shield"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

load_dotenv(ROOT / ".env")
load_dotenv(ROOT / ".env.jira")
load_dotenv(ROOT.parent / ".env.jira")

from client.jira_client import JiraApiError, JiraCloudClient
from features.issue_reader import register_get_jira_issue
from features.skills_over_mcp import SkillsExtension
from features.task_spec import CreateIssueSpecInput, SpecArgument, read_spec
from observability.gcp_json_formatter import setup_gcp_logging
from observability.otel_setup import setup_tracing
from observability.tracer_tool_decorator import trace_tool
from shields.jira_shield import JiraErrorResponse, ServiceResult
from shields.tier_router import Action, route
from shields.tool_inputs import (
    AddCommentInput,
    CreateMetaInput,
    DuplicateCheckInput,
    GetCommentsInput,
    LinkInput,
    MoveStatusInput,
    RestrictedOperationInput,
    SearchInput,
    UpdateIssueInput,
    format_validation_hint,
)

# Stage 4 bootstrap: OTel TracerProvider. Log handlers are installed by configure_logging(), called from the
# entry point, so importing this module (tests, other tools) never touches the process-wide logging setup.
setup_tracing(service_name=SERVICE_NAME)
log = logging.getLogger("jira_automation_shield")
tracer = trace.get_tracer("jira_automation_shield", "2.0.0")


def configure_logging(http: bool) -> None:
    """Installs the redacting log handler for the transport this process serves.

    HTTP: JSON lines on stdout, the channel Cloud Run reads. stdio: stdout carries the MCP protocol and one stray
    line on it breaks the client, so the records go to stderr (the client keeps them in its MCP log).
    Both modes mask the secrets found in the environment (JIRA_API_TOKEN, ...) by exact value.
    """
    setup_gcp_logging(service_name=SERVICE_NAME, json_mode=True if http else None, stream=None if http else sys.stderr)


@dataclass
class JiraAppContext:
    """Server-scoped shared Jira client so HTTP pool & 10-min createmeta cache persist across calls."""

    client: Optional[JiraCloudClient] = None


def get_client() -> JiraCloudClient:
    """Factory for JiraCloudClient (also monkeypatchable in unit tests)."""
    return JiraCloudClient.from_env()


@asynccontextmanager
async def jira_lifespan(_server: MCPServer) -> AsyncIterator[JiraAppContext]:
    """Initialize shared JiraCloudClient once at server startup when credentials are configured."""
    shared_client: Optional[JiraCloudClient] = None
    try:
        shared_client = get_client()
    except ValueError:
        shared_client = None
    yield JiraAppContext(client=shared_client)


# Sent to every client in the initialize result, so it stays short. It states the working model
# (goal -> tasks) and points at the skills that explain how to plan, execute and triage.
SERVER_INSTRUCTIONS = """\
Jira here is the specification and the to-do list.
Hierarchy: GOAL (an Epic, the big task) -> TASKS (its child issues) -> SUBTASKS (optional).
The Epic's description is the spec; its child tasks are the to-do list (status = progress, 'Blocks' links = order).
Create each level with create_jira_issue(spec=...): the spec schema lists every field and every tool a step may name.
Read it back with get_jira_issue (field `spec`).
Plan a goal: skill://jira-spec-to-backlog/SKILL.md
Execute a goal: skill://jira-goal-execution/SKILL.md
Before creating any ticket: skill://jira-triage-guard/SKILL.md
Delete, bulk and admin operations are never run directly: use request_restricted_operation."""

mcp = MCPServer(
    "jira-automation-shield",
    instructions=SERVER_INSTRUCTIONS,
    lifespan=jira_lifespan,
    extensions=[SkillsExtension(SKILLS_DIR)],
)


def _resolve_client(ctx: Optional[Context[JiraAppContext]] = None) -> JiraCloudClient:
    """Uses shared lifespan client when running inside MCPServer, else falls back to get_client()."""
    if ctx is not None:
        try:
            lifespan_ctx = ctx.request_context.lifespan_context
            if lifespan_ctx and lifespan_ctx.client is not None:
                return lifespan_ctx.client
        except Exception:
            pass
    return get_client()


def _otel_trace_id() -> Optional[str]:
    span_ctx = trace.get_current_span().get_span_context()
    if span_ctx and span_ctx.is_valid:
        return f"{span_ctx.trace_id:032x}"
    return None


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 2)


def _correlation(trace_id: Optional[str]) -> Dict[str, Optional[str]]:
    """Log fields that tie a record to the id the agent received (`trace_id`) and to the OTel trace (`otel_trace_id`).

    `trace_id` is the same value as ServiceResult.trace_id: the `trc-...` id of the last Jira request when there was
    one (it is also in the trace file), otherwise the OTel id. Searching the logs for what the agent reports finds it.
    """
    return {"trace_id": trace_id, "otel_trace_id": _otel_trace_id()}


def _tag_span(trace_id: Optional[str]) -> None:
    """Puts the agent-visible id on the tool span, so the span can be found from it as well."""
    span = trace.get_current_span()
    if trace_id and span.is_recording():
        span.set_attribute("jira.trace_id", trace_id)


def _run(
    operation: str,
    input_model: Type[BaseModel],
    raw_args: Dict[str, Any],
    action: Callable[[Any, JiraCloudClient], Any],
    ctx: Optional[Context[JiraAppContext]] = None,
) -> ServiceResult:
    started = time.perf_counter()
    decision = route(operation)
    if decision.action in (Action.STAGE_FOR_APPROVAL, Action.REJECT):
        trace_id = _otel_trace_id()
        res = ServiceResult(
            ok=False,
            tier=decision.tier.value,
            data=decision.proposal,
            hint=decision.reason,
            trace_id=trace_id,
        )
        log.warning(
            "jira operation blocked by tier router",
            extra={"tool_name": operation, "tier": decision.tier.value, "ok": False,
                   "latency_ms": _elapsed_ms(started), **_correlation(trace_id)},
        )
        return res

    try:
        args = input_model(**raw_args)
    except ValidationError as exc:
        trace_id = _otel_trace_id()
        hint = format_validation_hint(exc)
        log.warning(
            "jira tool input validation failed",
            extra={"tool_name": operation, "tier": decision.tier.value, "ok": False,
                   "latency_ms": _elapsed_ms(started), **_correlation(trace_id)},
        )
        return ServiceResult(
            ok=False,
            tier=decision.tier.value,
            error=JiraErrorResponse(errorMessages=["Invalid tool arguments"], status_code=422),
            hint=hint,
            trace_id=trace_id,
        )

    client: Optional[JiraCloudClient] = None
    try:
        client = _resolve_client(ctx)
        outcome = action(args, client)
        result = outcome if isinstance(outcome, ServiceResult) else ServiceResult(ok=True, data=outcome)
    except JiraApiError as exc:
        result = ServiceResult(ok=False, error=exc.error, hint=exc.hint)
    except Exception as exc:  # last-resort boundary: the agent always gets a structured answer
        result = ServiceResult(
            ok=False,
            error=JiraErrorResponse(errorMessages=[f"{type(exc).__name__}: {exc}"], status_code=0),
            hint="Unexpected error — check the arguments or escalate; do not retry blindly.",
        )

    result.tier = decision.tier.value
    result.trace_id = (client.last_trace_id if client and client.last_trace_id else None) or _otel_trace_id()
    _tag_span(result.trace_id)
    fields = {"tool_name": operation, "tier": result.tier, "ok": result.ok,
              "latency_ms": _elapsed_ms(started), **_correlation(result.trace_id)}
    if result.ok:
        log.info("jira tool completed", extra=fields)
    else:
        fields["status_code"] = result.error.status_code if result.error else None
        log.warning("jira tool failed", extra=fields)
    return result


# ---------------------------------------------------------------------------
# 11 Atomic Jira MCP Tools (Structured ServiceResult + @trace_tool)
# ---------------------------------------------------------------------------
@mcp.tool()
@trace_tool(log_args={"max_results"}, log_result=False)
def search_jira_issues(
    jql: str,
    max_results: int = 20,
    ctx: Optional[Context[JiraAppContext]] = None,
) -> ServiceResult:
    """Search Jira issues using Jira Query Language (JQL) via the enhanced /search/jql API."""
    def action(args: SearchInput, client: JiraCloudClient):
        with tracer.start_as_current_span("jira_search_jql"):
            resp = client.search_issues_jql(args.jql, max_results=args.max_results)
        return [
            {
                "key": i.key,
                "summary": i.fields.summary,
                "status": i.fields.status.name,
                "type": i.fields.issuetype.name,
                "resolution": i.fields.resolution.name if i.fields.resolution else None,
                "parent": i.fields.parent.key if i.fields.parent else None,
            }
            for i in resp.issues
        ]
    return _run("search_jira_issues", SearchInput, {"jql": jql, "max_results": max_results}, action, ctx)


@mcp.tool()
@trace_tool(log_args={"project_key", "issue_type", "parent_key"}, log_result=False)
def create_jira_issue(
    summary: str,
    description: str = "",
    project_key: str = "KAN",
    issue_type: str = "Task",
    parent_key: Optional[str] = None,
    spec: SpecArgument = None,
    ctx: Optional[Context[JiraAppContext]] = None,
) -> ServiceResult:
    """Create an Epic (goal), Task or Subtask after mandatory fail-closed duplicate triage.

    Pass `spec` so the issue carries a structured spec: level 'epic' with issue_type 'Epic' (no parent_key);
    level 'task' with issue_type 'Task' and parent_key = the Epic; level 'subtask' with issue_type 'Subtask' and
    parent_key = the task. The spec lists outcome, acceptance_criteria and the steps (tools) the work will take."""
    def action(args: CreateIssueSpecInput, client: JiraCloudClient):
        with tracer.start_as_current_span("jira_duplicate_triage"):
            triage = client.find_similar_issues(args.summary, args.project_key)
        if triage.recommendation == "TRIAGE_UNAVAILABLE":
            return ServiceResult(
                ok=False,
                data={"triage": triage.model_dump()},
                hint="Duplicate triage is unavailable, so creation is blocked (fail-closed). Retry later.",
            )
        if triage.is_duplicate:
            top = triage.matches[0]
            return ServiceResult(
                ok=False,
                data={"triage": triage.model_dump()},
                hint=f"Likely duplicate of {top.key} (similarity {top.similarity_score}). "
                     f"Call add_jira_comment or link_jira_issues on {top.key} instead of creating a new issue.",
            )
        with tracer.start_as_current_span("jira_create_issue"):
            created = client.create_issue(
                project_key=args.project_key,
                summary=args.summary,
                description_text=args.description_for_jira(),
                issue_type=args.issue_type,
                parent_key=args.parent_key,
            )
        return {"key": created.key, "id": created.id, "similar": [m.model_dump() for m in triage.matches]}
    return _run(
        "create_jira_issue",
        CreateIssueSpecInput,
        {
            "summary": summary,
            "description": description,
            "project_key": project_key,
            "issue_type": issue_type,
            "parent_key": parent_key,
            "spec": spec,
        },
        action,
        ctx,
    )


@mcp.tool()
@trace_tool(log_args={"issue_key"}, log_result=False)
def update_jira_issue(
    issue_key: str,
    summary: Optional[str] = None,
    description: Optional[str] = None,
    labels: Optional[List[str]] = None,
    ctx: Optional[Context[JiraAppContext]] = None,
) -> ServiceResult:
    """Update summary, ADF description, and/or labels on an existing Jira work item (PUT /rest/api/3/issue/{key})."""
    def action(args: UpdateIssueInput, client: JiraCloudClient):
        with tracer.start_as_current_span("jira_update_issue"):
            return client.update_issue(
                issue_key=args.issue_key,
                summary=args.summary,
                description_text=args.description,
                labels=args.labels,
            )
    return _run(
        "update_jira_issue",
        UpdateIssueInput,
        {"issue_key": issue_key, "summary": summary, "description": description, "labels": labels},
        action,
        ctx,
    )


@mcp.tool()
@trace_tool(log_args={"issue_key"}, log_result=False)
def add_jira_comment(
    issue_key: str,
    comment_text: str,
    ctx: Optional[Context[JiraAppContext]] = None,
) -> ServiceResult:
    """Post an ADF comment to an existing Jira issue (POST /rest/api/3/issue/{key}/comment)."""
    def action(args: AddCommentInput, client: JiraCloudClient):
        with tracer.start_as_current_span("jira_add_comment"):
            saved = client.add_audit_comment(args.issue_key, args.comment_text)
        return ServiceResult(
            ok=saved,
            data={"issue_key": args.issue_key, "comment_saved": saved},
            hint=None if saved else f"Comment could not be saved on {args.issue_key} (check permissions).",
        )
    return _run(
        "add_jira_comment",
        AddCommentInput,
        {"issue_key": issue_key, "comment_text": comment_text},
        action,
        ctx,
    )


@mcp.tool()
@trace_tool(log_args={"issue_key", "max_results"}, log_result=False)
def get_jira_comments(
    issue_key: str,
    max_results: int = 20,
    ctx: Optional[Context[JiraAppContext]] = None,
) -> ServiceResult:
    """Read discussion comments on a Jira issue (GET /rest/api/3/issue/{key}/comment)."""
    def action(args: GetCommentsInput, client: JiraCloudClient):
        with tracer.start_as_current_span("jira_get_comments"):
            comments = client.get_issue_comments(args.issue_key, max_results=args.max_results)
        return [c.model_dump() for c in comments]
    return _run(
        "get_jira_comments",
        GetCommentsInput,
        {"issue_key": issue_key, "max_results": max_results},
        action,
        ctx,
    )


@mcp.tool()
@trace_tool(log_args={"issue_key", "target_status"}, log_result=False)
def move_jira_issue_status(
    issue_key: str,
    target_status: str,
    ctx: Optional[Context[JiraAppContext]] = None,
) -> ServiceResult:
    """Transition a Jira issue to a different board column and leave an audit comment."""
    def action(args: MoveStatusInput, client: JiraCloudClient):
        with tracer.start_as_current_span("jira_move_status"):
            return client.move_status(args.issue_key, args.target_status)
    return _run(
        "move_jira_issue_status",
        MoveStatusInput,
        {"issue_key": issue_key, "target_status": target_status},
        action,
        ctx,
    )


@mcp.tool()
@trace_tool(log_args={"project_key"}, log_result=False)
def check_duplicate_issues(
    summary: str,
    project_key: str = "KAN",
    ctx: Optional[Context[JiraAppContext]] = None,
) -> ServiceResult:
    """Pre-creation triage: checks for existing duplicate or similar Jira issues (fail-closed)."""
    def action(args: DuplicateCheckInput, client: JiraCloudClient):
        with tracer.start_as_current_span("jira_duplicate_triage"):
            triage = client.find_similar_issues(args.summary, args.project_key)
        return ServiceResult(
            ok=triage.recommendation != "TRIAGE_UNAVAILABLE",
            data=triage.model_dump(),
            hint=triage.error,
        )
    return _run(
        "check_duplicate_issues",
        DuplicateCheckInput,
        {"summary": summary, "project_key": project_key},
        action,
        ctx,
    )


@mcp.tool()
@trace_tool(log_args={"project_key", "issue_type"}, log_result=False)
def get_required_fields_meta(
    project_key: str = "KAN",
    issue_type: str = "Task",
    ctx: Optional[Context[JiraAppContext]] = None,
) -> ServiceResult:
    """Lists required fields for creating an issue type (per-project createmeta, cached 10 min via lifespan)."""
    def action(args: CreateMetaInput, client: JiraCloudClient):
        with tracer.start_as_current_span("jira_createmeta"):
            return client.get_createmeta_fields(args.project_key, args.issue_type).model_dump()
    return _run(
        "get_required_fields_meta",
        CreateMetaInput,
        {"project_key": project_key, "issue_type": issue_type},
        action,
        ctx,
    )


@mcp.tool()
@trace_tool(log_args={"inward_key", "outward_key", "link_type"}, log_result=False)
def link_jira_issues(
    inward_key: str,
    outward_key: str,
    link_type: str = "Blocks",
    ctx: Optional[Context[JiraAppContext]] = None,
) -> ServiceResult:
    """Creates a dependency link between two Jira issues ('Blocks', 'Relates', or 'Duplicate')."""
    def action(args: LinkInput, client: JiraCloudClient):
        with tracer.start_as_current_span("jira_link_issues"):
            return client.link_issues(args.inward_key, args.outward_key, args.link_type).model_dump()
    return _run(
        "link_jira_issues",
        LinkInput,
        {"inward_key": inward_key, "outward_key": outward_key, "link_type": link_type},
        action,
        ctx,
    )


register_get_jira_issue(mcp, _run, read_spec)  # feature: features/issue_reader (read_spec comes from features/task_spec)


@mcp.tool()
@trace_tool(log_args={"operation"}, log_result=False)
def request_restricted_operation(
    operation: str,
    arguments: Optional[Dict[str, Any]] = None,
) -> ServiceResult:
    """Stages Tier 3 operations for human approval and refuses Tier 4 / unknown operations."""
    started = time.perf_counter()
    trace_id = _otel_trace_id()
    try:
        args = RestrictedOperationInput(operation=operation, arguments=arguments or {})
    except ValidationError as exc:
        log.warning(
            "jira tool input validation failed",
            extra={"tool_name": "request_restricted_operation", "ok": False,
                   "latency_ms": _elapsed_ms(started), **_correlation(trace_id)},
        )
        return ServiceResult(
            ok=False,
            error=JiraErrorResponse(errorMessages=["Invalid tool arguments"], status_code=422),
            hint=format_validation_hint(exc),
            trace_id=trace_id,
        )
    decision = route(args.operation, args.arguments)
    if decision.action in (Action.ALLOW, Action.ALLOW_WITH_PREFLIGHT):
        hint = f"'{args.operation}' has a dedicated tool — call it directly."
    else:
        hint = decision.reason
    log.warning(
        "restricted jira operation requested",
        extra={"tool_name": "request_restricted_operation", "operation": args.operation, "tier": decision.tier.value,
               "ok": False, "latency_ms": _elapsed_ms(started), **_correlation(trace_id)},
    )
    return ServiceResult(
        ok=False,
        tier=decision.tier.value,
        data=decision.proposal,
        hint=hint,
        trace_id=trace_id,
    )


if __name__ == "__main__":
    http = "--http" in sys.argv or os.getenv("MCP_TRANSPORT", "").lower() == "http"
    configure_logging(http)
    if http:
        import uvicorn

        app = mcp.streamable_http_app(stateless_http=True, json_response=True)
        uvicorn.run(
            app,
            host=os.getenv("HOST", "127.0.0.1"),
            port=int(os.getenv("PORT", "8002")),
            log_config=None,
        )
    else:
        mcp.run()
