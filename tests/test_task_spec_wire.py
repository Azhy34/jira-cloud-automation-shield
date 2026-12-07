"""The spec over the wire: the schema the agent sees in create_jira_issue, what Jira receives, what get_jira_issue returns."""

import asyncio
import json
import logging
import re
from pathlib import Path

import pytest
import requests_mock
from mcp.client import Client

from client.jira_client import JiraCloudClient, adf_to_text, text_to_adf
from conftest import BASE, issue
from features.task_spec import TOOL_NAMES, CreateIssueSpecInput, TaskSpec, read_spec
from mcp_server import jira_mcp

SEARCH = f"{BASE}/rest/api/3/search/jql"
CREATE = f"{BASE}/rest/api/3/issue"

TASK_SPEC = {
    "level": "task",
    "outcome": "The client is written and tested",
    "acceptance_criteria": ["Tests pass", "Errors carry the HTTP status"],
    "steps": [
        {"tool": "get_jira_issue", "purpose": "Read the goal", "expected": "ok=true and the goal spec"},
        {"tool": "add_jira_comment", "purpose": "Report the result", "expected": "ok=true and a comment id"},
    ],
    "depends_on": ["KAN-2"],
}


@pytest.fixture(autouse=True)
def test_client(monkeypatch):
    monkeypatch.setattr(jira_mcp, "get_client", lambda: JiraCloudClient(BASE, "bot@example.com", "test-token"))


def call(name, arguments):
    async def go():
        async with Client(jira_mcp.mcp) as client:
            return await client.call_tool(name, arguments)

    return asyncio.run(go())


# ---------------------------------------------------------------- what the agent sees

def test_create_schema_names_every_tool_a_step_may_use_and_only_those():
    tools = asyncio.run(jira_mcp.mcp.list_tools())
    server_tools = {t.name for t in tools}
    create = next(t for t in tools if t.name == "create_jira_issue").input_schema

    step_tools = set(create["$defs"]["Step"]["properties"]["tool"]["enum"])
    assert step_tools == server_tools - {"request_restricted_operation"} == set(TOOL_NAMES)  # cannot drift from the server
    assert set(create["$defs"]) >= {"EpicSpec", "TaskSpec", "SubtaskSpec", "Step"}
    assert create["required"] == ["summary"]


def test_every_json_example_in_the_skills_is_a_valid_create_call():
    """An agent copies these examples, so an example the server would refuse is worse than none."""
    skills = Path(jira_mcp.SKILLS_DIR)
    examples = [block for path in sorted(skills.glob("*/SKILL.md"))
                for block in re.findall(r"```json\r?\n(.*?)```", path.read_text(encoding="utf-8"), re.DOTALL)]

    levels = [CreateIssueSpecInput(**json.loads(block)).spec.level for block in examples]
    assert sorted(levels) == ["epic", "task"]


# ---------------------------------------------------------------- what Jira receives

def test_create_with_a_spec_sends_readable_paragraphs_and_a_code_block_with_the_machine_copy():
    with requests_mock.Mocker() as m:
        m.get(SEARCH, json={"issues": [], "isLast": True})
        m.post(CREATE, status_code=201, json={"id": "10", "key": "KAN-7"})
        result = call("create_jira_issue", {
            "summary": "Write the client", "issue_type": "Task", "parent_key": "KAN-1", "spec": TASK_SPEC,
        }).structured_content

    assert result["ok"] is True and result["data"]["key"] == "KAN-7"
    posted = next(r for r in m.request_history if r.method == "POST").json()["fields"]
    assert posted["parent"] == {"key": "KAN-1"} and posted["issuetype"] == {"name": "Task"}
    kinds = [n["type"] for n in posted["description"]["content"]]
    assert kinds.count("codeBlock") == 1 and kinds.count("paragraph") >= 6
    # what get_jira_issue will later flatten and parse
    assert read_spec(adf_to_text(posted["description"])) == (TaskSpec(**TASK_SPEC).model_dump(), None)


@pytest.mark.parametrize("arguments", [
    {"summary": "Write the client", "issue_type": "Task", "parent_key": "KAN-1",
     "spec": {**TASK_SPEC, "steps": [{"tool": "delete_issue", "purpose": "Remove it", "expected": "gone"}]}},
    {"summary": "Write the client", "issue_type": "Task", "parent_key": "KAN-1", "spec": {**TASK_SPEC, "estimate": "3d"}},
    {"summary": "Write the client", "issue_type": "Task", "parent_key": "KAN-1", "spec": {**TASK_SPEC, "acceptance_criteria": []}},
])
def test_a_spec_that_breaks_the_schema_never_reaches_jira_and_is_answered_like_any_bad_input(arguments, caplog):
    with caplog.at_level(logging.INFO, logger="jira_automation_shield"), requests_mock.Mocker() as m:
        result = call("create_jira_issue", arguments).structured_content

    assert m.call_count == 0
    assert result["ok"] is False and result["error"]["status_code"] == 422
    assert "spec" in result["hint"] and result["trace_id"]  # the agent is told what to fix and which call it was
    (record,) = [r for r in caplog.records if r.name == "jira_automation_shield"]
    assert record.trace_id == result["trace_id"] and record.ok is False


def test_a_description_that_already_holds_a_spec_block_is_refused_when_spec_is_given():
    with requests_mock.Mocker() as m:
        result = call("create_jira_issue", {
            "summary": "Write the client", "issue_type": "Task", "parent_key": "KAN-1", "spec": TASK_SPEC,
            "description": "[task-spec v1]\n{\"level\":\"task\"}",
        }).structured_content

    assert result["ok"] is False and "shadow" in result["hint"]
    assert m.call_count == 0


def test_a_spec_that_contradicts_the_issue_type_is_refused_with_a_hint_and_no_request():
    with requests_mock.Mocker() as m:
        result = call("create_jira_issue", {
            "summary": "Write the client", "issue_type": "Task", "spec": TASK_SPEC,   # no parent_key
        }).structured_content

    assert result["ok"] is False and result["error"]["status_code"] == 422
    assert "parent_key" in result["hint"]
    assert m.call_count == 0


# ---------------------------------------------------------------- what the agent reads back

def test_get_jira_issue_returns_the_parsed_spec_and_names_a_broken_one():
    stored = {"summary": "Write the client", "status": {"name": "To Do"}, "issuetype": {"name": "Task"}}
    with requests_mock.Mocker() as m:
        m.post(CREATE, status_code=201, json={"id": "10", "key": "KAN-7"})
        m.get(SEARCH, json={"issues": [], "isLast": True})
        call("create_jira_issue", {"summary": "Write the client", "issue_type": "Task", "parent_key": "KAN-1", "spec": TASK_SPEC})
        description = next(r for r in m.request_history if r.method == "POST").json()["fields"]["description"]

        m.get(f"{CREATE}/KAN-7", json={"id": "10", "key": "KAN-7", "fields": {**stored, "description": description}})
        good = call("get_jira_issue", {"issue_key": "KAN-7"}).structured_content["data"]

        broken = json.loads(json.dumps(description))
        broken["content"][-1]["content"][0]["text"] = '{"level":"task"}'
        m.get(f"{CREATE}/KAN-8", json={"id": "11", "key": "KAN-8", "fields": {**stored, "description": broken}})
        bad = call("get_jira_issue", {"issue_key": "KAN-8"}).structured_content["data"]

        m.get(f"{CREATE}/KAN-9", json=issue("KAN-9", "Plain"))
        plain = call("get_jira_issue", {"issue_key": "KAN-9"}).structured_content["data"]

    assert good["spec"]["steps"][1]["tool"] == "add_jira_comment" and good["spec_error"] is None
    assert bad["spec"] is None and "does not match the schema" in bad["spec_error"]
    assert plain["spec"] is None and plain["spec_error"] is None


# ---------------------------------------------------------------- plain text -> ADF

def test_text_to_adf_makes_a_paragraph_per_line_and_a_code_block_per_fence():
    doc = text_to_adf("first\n\nsecond\n```\n{\"a\":1}\nline 2\n```\nlast")
    assert [n["type"] for n in doc["content"]] == ["paragraph", "paragraph", "codeBlock", "paragraph"]
    assert doc["content"][2]["content"][0]["text"] == '{"a":1}\nline 2'
    assert adf_to_text(doc).split("\n")[:2] == ["first", "second"]


def test_text_to_adf_keeps_the_old_contract_for_empty_and_unclosed_input():
    assert text_to_adf("")["content"] == [{"type": "paragraph", "content": [{"type": "text", "text": " "}]}]
    assert text_to_adf(None)["content"][0]["type"] == "paragraph"
    unclosed = text_to_adf("```\nleft open")
    assert unclosed["content"][0]["type"] == "codeBlock"
