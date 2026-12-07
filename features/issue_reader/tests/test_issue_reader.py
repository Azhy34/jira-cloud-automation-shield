"""get_jira_issue feature: payload -> JiraIssueDetail, the REST call, and tool registration."""

import asyncio

import pytest
import requests_mock
from mcp.client import Client
from mcp.server.mcpserver import MCPServer

from client.jira_client import JiraApiError, JiraCloudClient
from features.issue_reader import GetIssueInput, read_issue, register_get_jira_issue
from features.issue_reader.service import ISSUE_DETAIL_FIELDS, build_issue_detail
from shields.jira_shield import ServiceResult

BASE = "https://example.atlassian.net"


def adf(*blocks):
    return {"type": "doc", "version": 1, "content": list(blocks)}


def paragraph(text):
    return {"type": "paragraph", "content": [{"type": "text", "text": text}]}


def task_item(text):
    return {"type": "taskItem", "attrs": {"state": "TODO"}, "content": [{"type": "text", "text": text}]}


def link(link_name, inward, outward, other_key, status="To Do", category="new", direction="inward"):
    return {
        "type": {"name": link_name, "inward": inward, "outward": outward},
        f"{direction}Issue": {
            "key": other_key,
            "fields": {"summary": f"{other_key} summary", "status": {"name": status, "statusCategory": {"key": category}}},
        },
    }


def raw_issue(**fields):
    base = {
        "summary": "Goal title",
        "status": {"name": "In Progress"},
        "issuetype": {"name": "Epic"},
    }
    return {"id": "1", "key": "KAN-1", "fields": {**base, **fields}}


def test_description_becomes_plain_text_with_one_line_per_checklist_item():
    detail = build_issue_detail(raw_issue(description=adf(
        paragraph("Outcome: ship it"),
        {"type": "taskList", "content": [task_item("tests pass"), task_item("no secrets")]},
    )), "KAN-1")

    assert detail.description == "Outcome: ship it\ntests pass\nno secrets"
    assert (detail.key, detail.type, detail.status, detail.parent, detail.labels) == ("KAN-1", "Epic", "In Progress", None, [])


def test_open_blockers_are_only_unfinished_issues_blocking_this_one():
    detail = build_issue_detail(raw_issue(issuelinks=[
        link("Blocks", "is blocked by", "blocks", "KAN-2", direction="inward"),                          # open blocker
        link("Blocks", "is blocked by", "blocks", "KAN-3", "Done", "done", direction="inward"),          # finished blocker
        link("Blocks", "is blocked by", "blocks", "KAN-4", direction="outward"),                         # this issue blocks KAN-4
        link("Relates", "relates to", "relates to", "KAN-5", direction="inward"),                        # context only
    ]), "KAN-1")

    assert detail.open_blockers == ["KAN-2"]
    assert [(l.key, l.relation, l.done) for l in detail.links] == [
        ("KAN-2", "is blocked by", False),
        ("KAN-3", "is blocked by", True),
        ("KAN-4", "blocks", False),
        ("KAN-5", "relates to", False),
    ]


def test_parent_labels_and_resolution_are_passed_through():
    detail = build_issue_detail(raw_issue(
        parent={"key": "KAN-9"}, labels=["a", "b"], resolution={"name": "Done"}, issuetype={"name": "Task"}), "KAN-1")
    assert (detail.parent, detail.labels, detail.resolution, detail.type) == ("KAN-9", ["a", "b"], "Done", "Task")
    assert detail.description == "" and detail.links == []


def test_read_issue_requests_the_fields_it_needs_and_surfaces_jira_errors():
    client = JiraCloudClient(BASE, "bot@example.com", "test-token")
    with requests_mock.Mocker() as m:
        m.get(f"{BASE}/rest/api/3/issue/KAN-1", json=raw_issue(description=adf(paragraph("spec"))))
        detail = read_issue(client, "KAN-1")
        assert m.last_request.qs["fields"] == [ISSUE_DETAIL_FIELDS]
        assert detail.description == "spec"

        m.get(f"{BASE}/rest/api/3/issue/KAN-404", status_code=404, json={"errorMessages": ["Issue does not exist"]})
        with pytest.raises(JiraApiError) as exc:
            read_issue(client, "KAN-404")
        assert exc.value.status_code == 404


@pytest.mark.parametrize("bad", ["kan-1", "KAN1", "KAN-", "KAN-1; DROP", ""])
def test_input_guard_rejects_malformed_keys(bad):
    with pytest.raises(ValueError):
        GetIssueInput(issue_key=bad)


def test_tool_is_registered_with_an_output_schema_and_hands_its_arguments_to_the_pipeline():
    calls = []

    def fake_run(operation, input_model, raw_args, action, ctx=None):
        calls.append((operation, input_model, raw_args))
        return ServiceResult(ok=True, data={"echo": raw_args})

    server = MCPServer("test")
    register_get_jira_issue(server, fake_run)

    async def go():
        async with Client(server) as client:
            tools = await client.list_tools()
            result = await client.call_tool("get_jira_issue", {"issue_key": "KAN-7"})
            return tools, result

    tools, result = asyncio.run(go())
    (tool,) = tools.tools
    assert tool.name == "get_jira_issue" and tool.output_schema is not None
    assert calls == [("get_jira_issue", GetIssueInput, {"issue_key": "KAN-7"})]
    assert result.structured_content["data"] == {"echo": {"issue_key": "KAN-7"}}
