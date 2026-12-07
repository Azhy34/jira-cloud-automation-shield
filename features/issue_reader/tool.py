"""The get_jira_issue MCP tool. The server hands in its own pipeline runner, so this feature never imports the server."""

from typing import Any, Callable, Optional

from mcp.server.mcpserver import Context, MCPServer
from opentelemetry import trace

from client.jira_client import JiraCloudClient
from observability.tracer_tool_decorator import trace_tool
from shields.jira_shield import ServiceResult

from .models import GetIssueInput
from .service import SpecReader, read_issue

tracer = trace.get_tracer("jira_automation_shield", "2.0.0")


def register_get_jira_issue(mcp: MCPServer, run: Callable[..., ServiceResult],
                            read_spec: Optional[SpecReader] = None) -> None:
    """Registers get_jira_issue on `mcp`. `run` is the server's pipeline: tier router, input guard, client, envelope.
    `read_spec` turns a description into its structured spec; without it the reply carries no spec."""

    @mcp.tool()
    @trace_tool(log_args={"issue_key"}, log_result=False)
    def get_jira_issue(
        issue_key: str,
        ctx: Optional[Context] = None,
    ) -> ServiceResult:
        """Read one Jira work item in full: description as plain text (the spec of a goal or task), status, type,
        parent, labels, links, `open_blockers` (keys of unfinished issues that block it) and `spec` (the structured
        spec: outcome, acceptance_criteria, steps). Use it to read a goal (Epic) before planning, or a task before
        starting work on it."""
        def action(args: GetIssueInput, client: JiraCloudClient) -> Any:
            with tracer.start_as_current_span("jira_get_issue"):
                return read_issue(client, args.issue_key, read_spec).model_dump()
        return run("get_jira_issue", GetIssueInput, {"issue_key": issue_key}, action, ctx)
