"""Model Context Protocol (MCP) Server for Jira Cloud Automation Shield (MCP Python SDK v2.3.0).

Every tool runs the 4-stage pipeline:
  Tier Router -> Layer 1 Pydantic Input Guard -> Pre-flight Checks (Tier 2) -> Shared Client (lifespan)
  -> Typed ServiceResult (auto-generated MCP outputSchema) -> OpenTelemetry @trace_tool & GCP JSON Logs.

Embedded Agent Skills (`skills/jira-triage-guard`, `skills/jira-spec-to-backlog`) are exposed
via `skill://manifest` (SHA-256) and `skill://{skill_name}/SKILL.md` (`resources/read`).
"""

import hashlib
import json
import logging
import os
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Type

import yaml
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
from observability.gcp_json_formatter import setup_gcp_logging
from observability.otel_setup import setup_tracing
from observability.tracer_tool_decorator import trace_tool
from shields.jira_shield import JiraErrorResponse, ServiceResult
from shields.tier_router import Action, route
from shields.tool_inputs import (
    AddCommentInput,
    CreateIssueInput,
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

# Stage 4 bootstrap: OTel TracerProvider; stdout JSON logs enabled in HTTP mode or when JSON_LOGGING=1
setup_tracing(service_name=SERVICE_NAME)
if os.getenv("MCP_TRANSPORT", "").lower() == "http" or os.getenv("JSON_LOGGING", "").lower() in ("1", "true", "yes"):
    setup_gcp_logging(service_name=SERVICE_NAME)
log = logging.getLogger("jira_automation_shield")
tracer = trace.get_tracer("jira_automation_shield", "2.0.0")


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


mcp = MCPServer("jira-automation-shield", lifespan=jira_lifespan)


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
        res = ServiceResult(
            ok=False,
            tier=decision.tier.value,
            data=decision.proposal,
            hint=decision.reason,
            trace_id=_otel_trace_id(),
        )
        log.warning("jira operation blocked by tier router", extra={"tool_name": operation, "tier": decision.tier.value, "ok": False})
        return res

    try:
        args = input_model(**raw_args)
    except ValidationError as exc:
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        hint = format_validation_hint(exc)
        log.warning(
            "jira tool input validation failed",
            extra={"tool_name": operation, "tier": decision.tier.value, "ok": False, "latency_ms": latency_ms},
        )
        return ServiceResult(
            ok=False,
            tier=decision.tier.value,
            error=JiraErrorResponse(errorMessages=["Invalid tool arguments"], status_code=422),
            hint=hint,
            trace_id=_otel_trace_id(),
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
    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    log.log(
        logging.INFO if result.ok else logging.WARNING,
        "jira tool completed",
        extra={
            "tool_name": operation,
            "tier": result.tier,
            "ok": result.ok,
            "latency_ms": latency_ms,
        },
    )
    return result


# ---------------------------------------------------------------------------
# Embedded Agent Skills (SEP-2640 Manifest + On-Demand Resources)
# ---------------------------------------------------------------------------
def _parse_frontmatter(markdown_text: str) -> dict:
    if not markdown_text.startswith("---"):
        return {}
    parts = markdown_text.split("---", 2)
    return (yaml.safe_load(parts[1]) or {}) if len(parts) >= 3 else {}


@mcp.resource("skill://manifest", mime_type="application/json")
def list_embedded_skills() -> str:
    """Returns SEP-2640 skill catalog (frontmatter + SHA-256 digests) for skills/."""
    entries = []
    if SKILLS_DIR.is_dir():
        for skill_dir in sorted(SKILLS_DIR.iterdir()):
            skill_md = skill_dir / "SKILL.md"
            if not (skill_dir.is_dir() and skill_md.is_file()):
                continue
            frontmatter = _parse_frontmatter(skill_md.read_text(encoding="utf-8"))
            files = []
            for fp in sorted(skill_dir.rglob("*")):
                if not fp.is_file():
                    continue
                raw = fp.read_text(encoding="utf-8").encode("utf-8")
                rel = fp.relative_to(skill_dir).as_posix()
                files.append({
                    "uri": f"skill://{skill_dir.name}/{rel}",
                    "digest": f"sha256:{hashlib.sha256(raw).hexdigest()}",
                    "size": len(raw),
                })
            entries.append({
                "uri": f"skill://{skill_dir.name}/SKILL.md",
                "frontmatter": frontmatter,
                "resources": files,
            })
    return json.dumps({"skills": entries}, ensure_ascii=False, indent=2)


@mcp.resource("skill://{skill_name}/SKILL.md", mime_type="text/markdown")
def read_embedded_skill(skill_name: str) -> str:
    """Loads SKILL.md on demand with path traversal protection."""
    root = SKILLS_DIR.resolve()
    target = (root / skill_name / "SKILL.md").resolve()
    if root not in target.parents or not target.is_file():
        raise ValueError(f"Unknown skill: {skill_name}")
    return target.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 10 Atomic Jira MCP Tools (Structured ServiceResult + @trace_tool)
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
    description: str,
    project_key: str = "KAN",
    issue_type: str = "Task",
    parent_key: Optional[str] = None,
    ctx: Optional[Context[JiraAppContext]] = None,
) -> ServiceResult:
    """Create an issue with an ADF description after mandatory fail-closed duplicate triage."""
    def action(args: CreateIssueInput, client: JiraCloudClient):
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
                description_text=args.description,
                issue_type=args.issue_type,
                parent_key=args.parent_key,
            )
        return {"key": created.key, "id": created.id, "similar": [m.model_dump() for m in triage.matches]}
    return _run(
        "create_jira_issue",
        CreateIssueInput,
        {
            "summary": summary,
            "description": description,
            "project_key": project_key,
            "issue_type": issue_type,
            "parent_key": parent_key,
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


@mcp.tool()
@trace_tool(log_args={"operation"}, log_result=False)
def request_restricted_operation(
    operation: str,
    arguments: Optional[Dict[str, Any]] = None,
) -> ServiceResult:
    """Stages Tier 3 operations for human approval and refuses Tier 4 / unknown operations."""
    try:
        args = RestrictedOperationInput(operation=operation, arguments=arguments or {})
    except ValidationError as exc:
        return ServiceResult(
            ok=False,
            error=JiraErrorResponse(errorMessages=["Invalid tool arguments"], status_code=422),
            hint=format_validation_hint(exc),
            trace_id=_otel_trace_id(),
        )
    decision = route(args.operation, args.arguments)
    if decision.action in (Action.ALLOW, Action.ALLOW_WITH_PREFLIGHT):
        hint = f"'{args.operation}' has a dedicated tool — call it directly."
    else:
        hint = decision.reason
    log.warning(
        "restricted jira operation requested",
        extra={"tool_name": "request_restricted_operation", "operation": args.operation, "tier": decision.tier.value},
    )
    return ServiceResult(
        ok=False,
        tier=decision.tier.value,
        data=decision.proposal,
        hint=hint,
        trace_id=_otel_trace_id(),
    )


if __name__ == "__main__":
    if "--http" in sys.argv or os.getenv("MCP_TRANSPORT", "").lower() == "http":
        import uvicorn

        setup_gcp_logging(service_name=SERVICE_NAME)
        app = mcp.streamable_http_app(stateless_http=True, json_response=True)
        uvicorn.run(
            app,
            host=os.getenv("HOST", "127.0.0.1"),
            port=int(os.getenv("PORT", "8002")),
            log_config=None,
        )
    else:
        mcp.run()
