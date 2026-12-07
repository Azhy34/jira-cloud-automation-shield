"""Tracing ids and log safety.

The id an agent receives in ServiceResult.trace_id must lead to the log record and to the trace file; a failed call
must not read like a success; secrets must not survive redaction; on stdio nothing but the protocol may reach stdout.
"""

import asyncio
import json
import logging
import re
import time

import pytest
import requests
import requests_mock
from mcp.client import Client
from opentelemetry import trace as otel
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from client.jira_client import JiraCloudClient
from conftest import BASE
from mcp_server import jira_mcp
from observability import redaction
from observability.otel_setup import setup_tracing
from shields.tracer import JiraTracer

SEARCH = f"{BASE}/rest/api/3/search/jql"
COMMENTS = f"{BASE}/rest/api/3/issue/KAN-9/comment"
HEX32 = re.compile(r"[0-9a-f]{32}")
ATLASSIAN_TOKEN = "ATATT3xFfGF0" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0" * 4 + "=AB12CD34"


@pytest.fixture(autouse=True)
def test_client(monkeypatch):
    monkeypatch.setattr(jira_mcp, "get_client", lambda: JiraCloudClient(BASE, "bot@example.com", "test-token"))


@pytest.fixture
def restore_logging(monkeypatch):
    """configure_logging() replaces the root handlers and the registered secrets: put both back after the test."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    monkeypatch.setattr(redaction, "_exact_secrets", {})
    yield
    root.handlers[:] = handlers
    root.setLevel(level)
    logging.captureWarnings(False)


def call(tool, arguments):
    async def go():
        async with Client(jira_mcp.mcp) as client:
            return (await client.call_tool(tool, arguments)).structured_content

    return asyncio.run(go())


def tool_records(caplog):
    return [r for r in caplog.records if r.name == "jira_automation_shield"]


# ---------------------------------------------------------------- the id the agent gets leads to the evidence

def test_trace_id_returned_to_the_agent_is_in_the_log_record_and_the_trace_file(caplog, traces):
    with caplog.at_level(logging.INFO, logger="jira_automation_shield"), requests_mock.Mocker() as m:
        m.get(SEARCH, json={"issues": [], "isLast": True})
        result = call("search_jira_issues", {"jql": "project = KAN"})

    (record,) = tool_records(caplog)
    assert result["trace_id"].startswith("trc-")
    assert record.trace_id == result["trace_id"]
    assert HEX32.fullmatch(record.otel_trace_id)
    (entry,) = [e for e in traces() if e["trace_id"] == result["trace_id"]]
    assert entry["otel_trace_id"] == record.otel_trace_id  # trace file <-> log record <-> span, both directions


def test_the_tool_span_carries_the_trace_id_the_agent_received():
    exporter = InMemorySpanExporter()
    setup_tracing("tests", exporter=exporter)
    with requests_mock.Mocker() as m:
        m.get(SEARCH, json={"issues": [], "isLast": True})
        result = call("search_jira_issues", {"jql": "project = KAN"})

    spans = [s for s in exporter.get_finished_spans() if s.attributes.get("jira.trace_id") == result["trace_id"]]
    assert len(spans) == 1 and spans[0].attributes["gen_ai.tool.name"] == "search_jira_issues"


def test_without_a_jira_call_the_agent_gets_the_otel_trace_id_and_the_log_says_the_same(caplog):
    with caplog.at_level(logging.INFO, logger="jira_automation_shield"):
        result = call("create_jira_issue", {"summary": "two\nlines", "description": ""})  # fails the input guard

    (record,) = tool_records(caplog)
    assert result["ok"] is False and HEX32.fullmatch(result["trace_id"])
    assert record.trace_id == result["trace_id"] == record.otel_trace_id
    assert record.ok is False and record.latency_ms >= 0


# ---------------------------------------------------------------- failures are logged as failures, with the cause

@pytest.mark.parametrize("mock", [
    {"status_code": 503, "text": "unavailable"},
    {"status_code": 404, "json": {"errorMessages": ["Issue does not exist"]}},
    {"exc": requests.ConnectTimeout("timed out")},
])
def test_a_failed_jira_call_is_logged_as_a_failure_with_its_status_and_the_agent_id(caplog, mock):
    with caplog.at_level(logging.INFO, logger="jira_automation_shield"), requests_mock.Mocker() as m:
        m.get(COMMENTS, **mock)
        result = call("get_jira_comments", {"issue_key": "KAN-9"})

    (record,) = tool_records(caplog)
    assert result["ok"] is False
    assert record.levelno == logging.WARNING
    assert "failed" in record.getMessage() and "completed" not in record.getMessage()
    assert record.ok is False
    assert record.status_code == result["error"]["status_code"]
    assert record.trace_id == result["trace_id"]


def test_a_blocked_restricted_operation_is_logged_with_ok_latency_and_the_agent_id(caplog):
    with caplog.at_level(logging.INFO, logger="jira_automation_shield"):
        result = call("request_restricted_operation", {"operation": "delete_issue", "arguments": {"issue_key": "KAN-1"}})

    (record,) = tool_records(caplog)
    assert result["ok"] is False
    assert record.ok is False and record.latency_ms >= 0 and record.tier == result["tier"]
    assert record.trace_id == result["trace_id"]


# ---------------------------------------------------------------- the trace file

def test_trace_entry_names_the_issue_and_measures_real_latency():
    ctx = JiraTracer.start_trace("get_issue", "/rest/api/3/issue/KAN-4")
    time.sleep(0.03)
    entry = JiraTracer.end_trace(ctx, 200, resource_key="KAN-4")

    assert entry["resource_key"] == "KAN-4"  # an issue key is an identifier, not a credential
    assert entry["latency_ms"] >= 20  # time.time() ticks about every 15 ms on Windows and reported 0.0


def test_trace_entry_has_the_otel_trace_id_only_inside_a_span():
    outside = JiraTracer.end_trace(JiraTracer.start_trace("op", "/x"), 200)
    with otel.get_tracer("tests").start_as_current_span("tool") as span:
        inside = JiraTracer.end_trace(JiraTracer.start_trace("op", "/x"), 200)

    assert outside["otel_trace_id"] is None
    assert inside["otel_trace_id"] == f"{span.get_span_context().trace_id:032x}"


# ---------------------------------------------------------------- secrets

@pytest.mark.parametrize("text", [
    f"token {ATLASSIAN_TOKEN} end",
    f"Authorization: Bearer {ATLASSIAN_TOKEN}",
    f"https://x.atlassian.net/rest/api/3/myself?foo={ATLASSIAN_TOKEN}",
    f"Basic error body: {ATLASSIAN_TOKEN}",
])
def test_atlassian_api_tokens_are_masked_wherever_they_appear(text):
    out = redaction.redact_text(text)
    assert "ATATT" not in out and "AB12CD34" not in out and "A1b2C3d4" not in out


def test_the_issue_key_in_a_log_extra_is_not_masked():
    assert redaction.sanitize({"issue_key": "KAN-1", "resource_key": "KAN-2"}) == {"issue_key": "KAN-1", "resource_key": "KAN-2"}
    assert redaction.sanitize({"api_key": "x" * 12}) == {"api_key": redaction.MASK}  # real keys stay masked


# ---------------------------------------------------------------- logging setup per transport

def test_stdio_logs_go_to_stderr_never_to_stdout(capsys, restore_logging):
    jira_mcp.configure_logging(http=False)
    logging.getLogger("jira_automation_shield").warning("hello from stdio")

    captured = capsys.readouterr()
    assert captured.out == ""  # stdout is the protocol channel
    assert "hello from stdio" in captured.err


def test_stdio_masks_the_token_from_the_environment_even_though_it_has_no_known_format(monkeypatch, restore_logging):
    monkeypatch.setenv("JIRA_API_TOKEN", "opaque-token-with-no-known-prefix-123")
    jira_mcp.configure_logging(http=False)

    assert "opaque-token" not in redaction.redact_text("Jira said: opaque-token-with-no-known-prefix-123")


def test_http_logs_are_json_lines_on_stdout_with_the_ids(capsys, restore_logging):
    jira_mcp.configure_logging(http=True)
    logging.getLogger("jira_automation_shield").info("hello", extra={"trace_id": "trc-12345678", "otel_trace_id": "a" * 32})

    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["message"] == "hello" and line["trace_id"] == "trc-12345678" and line["otel_trace_id"] == "a" * 32
    assert line["serviceContext"]["service"] == jira_mcp.SERVICE_NAME
