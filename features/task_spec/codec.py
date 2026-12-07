"""A spec as the text of a Jira description, and back.

The description carries two views of one model: readable lines for people, then the marker `[task-spec v1]` and the
compact JSON the agent reads. Both are rendered from the same model, so they agree when written; only the JSON is
read back. If someone edits the readable lines in Jira the JSON stays the truth.
"""

import json
from typing import Any, Dict, Optional, Tuple

from pydantic import TypeAdapter, ValidationError

from .models import EpicSpec, SpecInput, SubtaskSpec, TaskSpec

MARKER = "[task-spec v1]"
MARKER_PREFIX = "[task-spec v"
MAX_DESCRIPTION = 32000  # the limit CreateIssueInput puts on a description

_ADAPTER = TypeAdapter(SpecInput)


def _bullets(title: str, items: list) -> list:
    return [f"{title}:", *[f"- {item}" for item in items]] if items else []


def _human_lines(spec) -> list:
    lines = [f"Outcome: {spec.outcome}"]
    if isinstance(spec, EpicSpec):
        lines += _bullets("Scope in", spec.scope_in) + _bullets("Scope out", spec.scope_out)
        lines += _bullets("Constraints", spec.constraints) + _bullets("Prior decisions", spec.prior_decisions)
    lines += _bullets("Acceptance criteria", spec.acceptance_criteria)
    if isinstance(spec, (TaskSpec, SubtaskSpec)):
        lines.append("Steps:")
        lines += [f"{i}. {s.tool}: {s.purpose}. Expected: {s.expected}" for i, s in enumerate(spec.steps, 1)]
    if isinstance(spec, TaskSpec) and spec.depends_on:
        lines.append("Depends on: " + ", ".join(spec.depends_on))
    return lines


def render_description(spec, context: str = "") -> str:
    """Description text for create_jira_issue: optional free context, readable lines, marker, fenced JSON."""
    parts = []
    if context.strip():
        parts.append(context.strip())
    parts += _human_lines(spec)
    parts += [MARKER, "```", spec.model_dump_json(), "```"]
    text = "\n".join(parts)
    if len(text) > MAX_DESCRIPTION:
        raise ValueError(f"the spec renders to {len(text)} characters, the description limit is {MAX_DESCRIPTION}: shorten it")
    return text


def read_spec(description: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """(spec as a dict, None) when the description holds a valid spec; (None, None) when it has none;
    (None, reason) when it has one that cannot be read, so the caller never mistakes a broken spec for no spec."""
    lines = (description or "").splitlines()
    marker_at = next((i for i, line in enumerate(lines) if line.strip().startswith(MARKER_PREFIX)), None)
    if marker_at is None:
        return None, None
    if lines[marker_at].strip() != MARKER:
        return None, f"unsupported spec version in '{lines[marker_at].strip()}': this server reads {MARKER}"
    payload = next((line.strip() for line in lines[marker_at + 1:] if line.strip().startswith("{")), None)
    if payload is None:
        return None, "the spec marker is present but no JSON follows it"
    try:
        return _ADAPTER.validate_json(payload).model_dump(), None
    except (ValidationError, json.JSONDecodeError) as exc:
        first = exc.errors()[0] if isinstance(exc, ValidationError) and exc.errors() else None
        where = ".".join(str(p) for p in first["loc"]) if first else "json"
        return None, f"the stored spec does not match the schema ({where}): fix it with update_jira_issue"
