"""
MCP tool pipeline tests: Tier Router, Layer 1 input guard, mandatory duplicate check,
fail-closed creation, 11 atomic tools with Pydantic outputSchema, Skills over MCP (SEP-2640),
and the ServiceResult envelope (tools never raise).
"""

import asyncio
import hashlib
import re
from typing import Any

import pytest
import requests_mock
from mcp.client import Client
from mcp_types import Request, RequestParams
from pydantic import TypeAdapter

from client.jira_client import JiraCloudClient
from conftest import BASE, issue
from features.issue_reader import JiraIssueDetail, JiraIssueLink
from features.task_spec import EpicSpec, Step, SubtaskSpec, TaskSpec
from mcp_server import jira_mcp
from shields.jira_shield import JiraDuplicateCheckResult, JiraDuplicateMatch, ServiceResult
from shields.tier_router import Action, Tier, route

SEARCH = f"{BASE}/rest/api/3/search/jql"
CREATE = f"{BASE}/rest/api/3/issue"


@pytest.fixture(autouse=True)
def test_client(monkeypatch):
    monkeypatch.setattr(jira_mcp, "get_client", lambda: JiraCloudClient(BASE, "bot@example.com", "test-token"))


def test_eleven_atomic_tools_are_registered_with_output_schema():
    tools = asyncio.run(jira_mcp.mcp.list_tools())
    names = {t.name for t in tools}
    assert names == {
        "search_jira_issues",
        "get_jira_issue",
        "create_jira_issue",
        "update_jira_issue",
        "add_jira_comment",
        "get_jira_comments",
        "move_jira_issue_status",
        "check_duplicate_issues",
        "get_required_fields_meta",
        "link_jira_issues",
        "request_restricted_operation",
    }
    for t in tools:
        assert t.output_schema is not None, f"Tool '{t.name}' must expose Pydantic outputSchema"


@pytest.mark.parametrize("operation, tier, action", [
    ("search_jira_issues", Tier.T1_READ, Action.ALLOW),
    ("get_jira_issue", Tier.T1_READ, Action.ALLOW),
    ("get_jira_comments", Tier.T1_READ, Action.ALLOW),
    ("create_jira_issue", Tier.T2_GUARDED, Action.ALLOW_WITH_PREFLIGHT),
    ("update_jira_issue", Tier.T2_GUARDED, Action.ALLOW_WITH_PREFLIGHT),
    ("add_jira_comment", Tier.T2_GUARDED, Action.ALLOW_WITH_PREFLIGHT),
    ("delete_issue", Tier.T3_HITL, Action.STAGE_FOR_APPROVAL),
    ("delete_project", Tier.T4_FORBIDDEN, Action.REJECT),
    ("drop_everything", Tier.T4_FORBIDDEN, Action.REJECT),  # unknown = denied by default
])
def test_tier_router(operation, tier, action):
    decision = route(operation)
    assert (decision.tier, decision.action) == (tier, action)


def test_layer1_rejects_bad_project_key_without_network():
    with requests_mock.Mocker() as m:
        result = jira_mcp.create_jira_issue(summary="Valid summary", description="", project_key="kan; DROP")
    assert result.ok is False and result.error.status_code == 422
    assert "project_key" in result.hint
    assert m.call_count == 0


def test_layer1_rejects_multiline_summary_without_network():
    with requests_mock.Mocker() as m:
        result = jira_mcp.create_jira_issue(summary="line one\nline two", description="")
    assert result.ok is False and "single line" in result.hint
    assert m.call_count == 0


def test_update_issue_rejects_empty_payload_without_network():
    with requests_mock.Mocker() as m:
        result = jira_mcp.update_jira_issue(issue_key="KAN-4")
    assert result.ok is False and result.error.status_code == 422
    assert "at least one field" in result.hint
    assert m.call_count == 0


def test_update_issue_succeeds_with_adf_description():
    with requests_mock.Mocker() as m:
        m.put(f"{BASE}/rest/api/3/issue/KAN-4", status_code=204)
        result = jira_mcp.update_jira_issue(issue_key="KAN-4", summary="Updated title", description="New body", labels=["backend"])
    assert result.ok is True
    assert result.data["issue_key"] == "KAN-4"
    assert set(result.data["updated_fields"]) == {"summary", "description", "labels"}


def test_add_and_get_jira_comments():
    with requests_mock.Mocker() as m:
        m.post(f"{BASE}/rest/api/3/issue/KAN-4/comment", status_code=201, json={"id": "101"})
        m.get(
            f"{BASE}/rest/api/3/issue/KAN-4/comment",
            json={"comments": [{"id": "101", "author": {"displayName": "Bot"}, "created": "2026-11-29", "body": {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Linked duplicate"}]}]}}]},
        )
        add_res = jira_mcp.add_jira_comment(issue_key="KAN-4", comment_text="Linked duplicate")
        get_res = jira_mcp.get_jira_comments(issue_key="KAN-4")
    assert add_res.ok is True and add_res.data["comment_saved"] is True
    assert get_res.ok is True and get_res.data[0]["text"] == "Linked duplicate"


def test_create_blocks_duplicate_and_never_posts():
    with requests_mock.Mocker() as m:
        m.get(SEARCH, json={"issues": [issue("KAN-18", "Configure Cloud Tasks queue")], "isLast": True})
        m.post(CREATE, status_code=201, json={"id": "1", "key": "KAN-99"})
        result = jira_mcp.create_jira_issue(summary="Configure Cloud Tasks queue", description="")

    assert result.ok is False and "KAN-18" in result.hint
    assert result.data["triage"]["recommendation"] == "LINK_DUPLICATE"
    assert not any(r.method == "POST" for r in m.request_history)
    assert result.tier == "T2_GUARDED_MUTATION" and result.trace_id.startswith("trc-")


def test_create_is_blocked_when_triage_is_unavailable():
    with requests_mock.Mocker() as m:
        m.get(SEARCH, status_code=503, json={"errorMessages": ["Service unavailable"]})
        m.post(CREATE, status_code=201, json={"id": "1", "key": "KAN-99"})
        result = jira_mcp.create_jira_issue(summary="Brand new work item", description="")

    assert result.ok is False and "fail-closed" in result.hint
    assert not any(r.method == "POST" for r in m.request_history)


def test_create_succeeds_when_no_duplicates():
    with requests_mock.Mocker() as m:
        m.get(SEARCH, json={"issues": [], "isLast": True})
        m.post(CREATE, status_code=201, json={"id": "10099", "key": "KAN-99", "self": f"{BASE}/rest/api/3/issue/10099"})
        result = jira_mcp.create_jira_issue(summary="Brand new work item", description="details")

    assert result.ok is True and result.data["key"] == "KAN-99"


def test_restricted_operation_tier3_returns_staged_proposal():
    result = jira_mcp.request_restricted_operation("delete_issue", {"issue_key": "KAN-4"})
    assert result.ok is False and result.tier == "T3_HUMAN_APPROVAL"
    assert result.data["status"] == "PENDING_HUMAN_APPROVAL"
    assert result.data["arguments"] == {"issue_key": "KAN-4"}


def test_restricted_operation_tier4_is_refused_with_escalation_link():
    result = jira_mcp.request_restricted_operation("delete_project", {"project_key": "KAN"})
    assert result.ok is False and result.tier == "T4_FORBIDDEN"
    assert "admin.atlassian.com" in result.hint


def test_tools_never_raise_on_missing_credentials(monkeypatch):
    monkeypatch.setattr(jira_mcp, "get_client", lambda: JiraCloudClient.from_env())
    for var in ("JIRA_URL", "JIRA_EMAIL", "JIRA_API_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    result = jira_mcp.search_jira_issues("project = KAN")
    assert result.ok is False and "Missing JIRA_URL" in result.error.errorMessages[0]


# ---------------------------------------------------------------------------
# Skills over MCP (SEP-2640) as the composed server serves them
# ---------------------------------------------------------------------------
class RawRequest(Request[RequestParams, str]):
    """Any request by method name, so the wire shape of skills/list can be asserted without the feature's own models."""


def _skills_list_on_the_wire() -> list[dict[str, Any]]:
    async def go():
        async with Client(jira_mcp.mcp) as client:
            raw = await client.session.send_request(
                RawRequest(method="skills/list", params=RequestParams()), TypeAdapter(dict[str, Any]))
            files = {}
            for skill in raw["skills"]:
                for res in skill["resources"]:
                    files[res["uri"]] = (await client.read_resource(res["uri"])).contents[0].text
            return raw["skills"], files, client.server_capabilities, client.instructions
    return asyncio.run(go())


def test_skills_are_declared_listed_and_verifiable_over_the_protocol():
    skills, files, capabilities, _ = _skills_list_on_the_wire()

    assert capabilities.extensions == {"io.modelcontextprotocol/skills": {}}
    assert capabilities.resources is not None
    assert {s["frontmatter"]["name"] for s in skills} == {"jira-spec-to-backlog", "jira-triage-guard", "jira-goal-execution"}
    for skill in skills:
        # the last URI segment before SKILL.md is the frontmatter name
        assert skill["uri"] == f"skill://{skill['frontmatter']['name']}/SKILL.md"
        assert skill["uri"] in {r["uri"] for r in skill["resources"]}
        for res in skill["resources"]:
            served = files[res["uri"]].encode("utf-8")
            assert res["digest"] == f"sha256:{hashlib.sha256(served).hexdigest()}"
            assert res["size"] == len(served)
            assert served == (jira_mcp.SKILLS_DIR / res["uri"].removeprefix("skill://")).read_bytes()


def test_server_instructions_state_the_goal_model_and_point_only_to_served_skills():
    skills, _, _, instructions = _skills_list_on_the_wire()

    assert instructions == jira_mcp.SERVER_INSTRUCTIONS
    assert "GOAL" in instructions and "Epic" in instructions and "TASKS" in instructions
    served = {s["uri"] for s in skills}
    referenced = set(re.findall(r"skill://[a-z0-9/-]+/SKILL\.md", instructions))
    assert referenced == served, "instructions must point at every served skill and nothing else"


def test_skills_mention_only_tools_fields_and_skills_that_exist():
    """A renamed tool or field must fail here, not silently mislead an agent in production."""
    skills, files, _, instructions = _skills_list_on_the_wire()
    tools = asyncio.run(jira_mcp.mcp.list_tools())
    known = {t.name for t in tools}
    for t in tools:
        known |= set(t.input_schema.get("properties", {}))
    for model in (ServiceResult, JiraDuplicateCheckResult, JiraDuplicateMatch, JiraIssueDetail, JiraIssueLink,
                  EpicSpec, TaskSpec, SubtaskSpec, Step):
        known |= set(model.model_fields)

    skill_names = {s["frontmatter"]["name"] for s in skills}
    for uri, text in [(u, t) for u, t in files.items() if u.endswith(".md")] + [("instructions", instructions)]:
        identifiers = set(re.findall(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b", text))
        assert not identifiers - known, f"{uri} mentions unknown tools or fields: {sorted(identifiers - known)}"
        mentioned_skills = set(re.findall(r"\bjira-[a-z]+(?:-[a-z]+)*\b", text))
        assert mentioned_skills <= skill_names, f"{uri} mentions unknown skills: {sorted(mentioned_skills - skill_names)}"


# ---------------------------------------------------------------------------
# get_jira_issue through the whole pipeline (tier router, input guard, shared client, envelope)
# ---------------------------------------------------------------------------
def _call_tool(name: str, arguments: dict) -> dict:
    async def go():
        async with Client(jira_mcp.mcp) as client:
            return (await client.call_tool(name, arguments)).structured_content
    return asyncio.run(go())


def test_get_jira_issue_returns_the_spec_and_open_blockers():
    payload = issue("KAN-5", "Build the thing")
    payload["fields"].update(
        description={"type": "doc", "version": 1, "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "Outcome: it works"}]}]},
        issuelinks=[{
            "type": {"name": "Blocks", "inward": "is blocked by", "outward": "blocks"},
            "inwardIssue": {"key": "KAN-4", "fields": {"summary": "First", "status": {"name": "To Do", "statusCategory": {"key": "new"}}}},
        }],
    )
    with requests_mock.Mocker() as m:
        m.get(f"{CREATE}/KAN-5", json=payload)
        result = _call_tool("get_jira_issue", {"issue_key": "KAN-5"})

    assert result["ok"] is True and result["tier"] == "T1_READ"
    assert result["data"]["description"] == "Outcome: it works"
    assert result["data"]["open_blockers"] == ["KAN-4"]


def test_get_jira_issue_rejects_a_malformed_key_before_any_network_call():
    with requests_mock.Mocker() as m:
        result = _call_tool("get_jira_issue", {"issue_key": "not a key"})
        assert m.call_count == 0
    assert result["ok"] is False and result["error"]["status_code"] == 422 and "issue_key" in result["hint"]
