"""Shared fixtures: no network, no real credentials. The import path and the temp trace dir come from the root conftest.py."""

import json

import pytest

BASE = "https://example.atlassian.net"


@pytest.fixture
def client():
    from client.jira_client import JiraCloudClient
    return JiraCloudClient(BASE, "bot@example.com", "test-token")


@pytest.fixture
def traces():
    """Returns a function that lists the JSON trace entries written to the trace file during the test."""
    from shields.tracer import trace_log_file, logger
    start = trace_log_file.stat().st_size if trace_log_file.exists() else 0

    def _entries():
        for handler in logger.handlers:
            handler.flush()
        with open(trace_log_file, encoding="utf-8") as f:
            f.seek(start)
            return [json.loads(line) for line in f if line.strip()]
    return _entries


def issue(key: str, summary: str, status: str = "To Do", category: str = "new") -> dict:
    return {
        "id": key.split("-")[1],
        "key": key,
        "fields": {
            "summary": summary,
            "status": {"name": status, "statusCategory": {"key": category}},
            "issuetype": {"name": "Task"},
        },
    }
