"""The closed list of tools a step may name: what each does, its tier and the Jira REST endpoint it wraps.

Endpoints were checked against the official Jira Cloud OpenAPI (swagger-v3, 12 of 12 present, none deprecated).
A test keeps this list equal to the tools the server really exposes, so it cannot drift.
"""

from dataclasses import dataclass

from shields.tier_router import OPERATION_TIERS


@dataclass(frozen=True)
class ToolContract:
    name: str
    summary: str
    endpoint: str


CONTRACTS: tuple[ToolContract, ...] = (
    ToolContract("search_jira_issues", "Find issues by JQL; returns key, summary, status, type, parent (max 50).",
                 "GET /rest/api/3/search/jql"),
    ToolContract("get_jira_issue", "Read one issue: spec, status, links, open_blockers.",
                 "GET /rest/api/3/issue/{key}"),
    ToolContract("get_jira_comments", "Read the comments of one issue.",
                 "GET /rest/api/3/issue/{key}/comment"),
    ToolContract("check_duplicate_issues", "Look for similar issues before creating one.",
                 "GET /rest/api/3/search/jql"),
    ToolContract("get_required_fields_meta", "Fields Jira requires to create an issue type in a project.",
                 "GET /rest/api/3/issue/createmeta/{project}/issuetypes/{id}"),
    ToolContract("create_jira_issue", "Create an Epic, Task or Subtask (duplicate triage runs first).",
                 "POST /rest/api/3/issue"),
    ToolContract("update_jira_issue", "Change summary, description or labels (the description is replaced whole).",
                 "PUT /rest/api/3/issue/{key}"),
    ToolContract("add_jira_comment", "Add a comment: the place for results and progress.",
                 "POST /rest/api/3/issue/{key}/comment"),
    ToolContract("move_jira_issue_status", "Move an issue to another status.",
                 "GET+POST /rest/api/3/issue/{key}/transitions"),
    ToolContract("link_jira_issues", "Link two issues: Blocks, Relates or Duplicate.",
                 "POST /rest/api/3/issueLink"),
)

TOOL_NAMES: tuple[str, ...] = tuple(c.name for c in CONTRACTS)


def catalog_text() -> str:
    """One line per tool, published in the JSON Schema of `Step.tool` so the agent sees the options where it fills them in."""
    return "\n".join(
        f"{c.name} [{OPERATION_TIERS[c.name].value}]: {c.summary} ({c.endpoint})" for c in CONTRACTS
    )
