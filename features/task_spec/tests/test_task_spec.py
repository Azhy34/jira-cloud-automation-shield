"""task_spec: strict schemas for goal / task / subtask, the description codec and the create_jira_issue input."""

import pytest
from pydantic import TypeAdapter, ValidationError

from features.task_spec import (
    CONTRACTS, MARKER, TOOL_NAMES, CreateIssueSpecInput, EpicSpec, SpecInput, Step, SubtaskSpec, TaskSpec,
    read_spec, render_description,
)
from shields.tier_router import OPERATION_TIERS, Tier

ADAPTER = TypeAdapter(SpecInput)


def step(**over):
    return {"tool": "get_jira_issue", "purpose": "Read the goal first", "expected": "ok=true and the goal spec", **over}


def epic(**over):
    return {"level": "epic", "outcome": "The new tool is connected to the backend", "scope_in": ["API client"],
            "acceptance_criteria": ["Calls succeed on staging"], **over}


def task(**over):
    return {"level": "task", "outcome": "The client is written and tested", "acceptance_criteria": ["Tests pass"],
            "steps": [step()], **over}


def subtask(**over):
    return {"level": "subtask", "outcome": "Error handling is covered", "acceptance_criteria": ["Timeouts are retried"],
            "steps": [step()], **over}


# ---------------------------------------------------------------- schemas

@pytest.mark.parametrize("payload, model", [(epic(), EpicSpec), (task(), TaskSpec), (subtask(), SubtaskSpec)])
def test_the_level_picks_the_model(payload, model):
    assert isinstance(ADAPTER.validate_python(payload), model)


@pytest.mark.parametrize("payload", [
    epic(scop_in=["typo"]),                         # a misspelled field is an error, not a silently dropped value
    task(estimate="3d"),                            # a field that does not exist
    task(steps=[step(argz={})]),                    # extra field inside a step
])
def test_unknown_fields_are_rejected(payload):
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ADAPTER.validate_python(payload)


@pytest.mark.parametrize("tool", ["delete_issue", "invented_tool", "request_restricted_operation", "", "Search_Jira_Issues"])
def test_a_step_can_only_name_a_tool_the_server_really_has(tool):
    with pytest.raises(ValidationError, match="tool"):
        Step(**step(tool=tool))


@pytest.mark.parametrize("payload", [
    epic(acceptance_criteria=[]),
    epic(scope_in=[]),
    task(acceptance_criteria=[]),
    task(steps=[]),
    task(steps=[step()] * 11),
    task(depends_on=["kan-1"]),
    task(depends_on=["KAN1"]),
    subtask(steps=[step()] * 6),
    task(outcome="short"),
    task(level="epic"),                             # a task payload under the epic level lacks the epic fields
    {"outcome": "no level given at all", "acceptance_criteria": ["x y z"]},
])
def test_incomplete_or_oversized_specs_are_rejected(payload):
    with pytest.raises(ValidationError):
        ADAPTER.validate_python(payload)


def test_every_listed_tool_is_a_read_or_guarded_tool_with_a_checked_endpoint():
    assert len(set(TOOL_NAMES)) == len(TOOL_NAMES) == 10
    for contract in CONTRACTS:
        assert OPERATION_TIERS[contract.name] in (Tier.T1_READ, Tier.T2_GUARDED)  # T3/T4 never appear in a plan
        assert contract.endpoint.split()[-1].startswith("/rest/api/3/")
    assert "request_restricted_operation" not in TOOL_NAMES


# ---------------------------------------------------------------- codec

@pytest.mark.parametrize("payload", [epic(scope_out=["billing"], constraints=["no new deps"], prior_decisions=["REST not gRPC"]),
                                     task(depends_on=["KAN-2", "KAN-3"]), subtask()])
def test_a_spec_survives_the_trip_through_a_description(payload):
    spec = ADAPTER.validate_python(payload)
    text = render_description(spec, context="Background: asked in the Monday sync.")

    assert text.startswith("Background: asked in the Monday sync.")
    assert f"Outcome: {spec.outcome}" in text and MARKER in text
    assert read_spec(text) == (spec.model_dump(), None)


def test_a_description_without_a_spec_is_not_a_broken_spec():
    assert read_spec("Just a plain description.\nOutcome: something") == (None, None)
    assert read_spec("") == (None, None)


def test_the_reader_works_with_and_without_the_code_fences():
    text = render_description(ADAPTER.validate_python(task()))
    without_fences = "\n".join(line for line in text.splitlines() if line.strip() != "```")  # what ADF flattening yields
    assert read_spec(text) == read_spec(without_fences)
    assert read_spec(without_fences)[0]["level"] == "task"


@pytest.mark.parametrize("mutate, reason", [
    (lambda t: t.replace(MARKER, "[task-spec v9]"), "unsupported spec version"),
    (lambda t: t.split(MARKER)[0] + MARKER, "no JSON follows"),
    (lambda t: t.replace('"level":"task"', '"level":"story"'), "does not match the schema"),
    (lambda t: t.replace('"steps":[', '"steps":[{"tool":"nope","purpose":"xxx","expected":"yyy"},'), "does not match the schema"),
])
def test_a_spec_that_is_present_but_unreadable_says_why_instead_of_looking_absent(mutate, reason):
    text = render_description(ADAPTER.validate_python(task()))
    spec, error = read_spec(mutate(text))
    assert spec is None and reason in error


def test_a_spec_too_large_for_a_description_is_refused():
    big = task(acceptance_criteria=["x" * 300] * 15, steps=[step(purpose="p" * 200, expected="e" * 300)] * 10)
    with pytest.raises(ValueError, match="description limit"):
        render_description(ADAPTER.validate_python(big), context="c" * 30000)


# ---------------------------------------------------------------- create_jira_issue input

def create(issue_type, spec, parent_key=None, **over):
    return CreateIssueSpecInput(summary="Connect the tool", issue_type=issue_type, parent_key=parent_key, spec=spec, **over)


def test_the_spec_level_must_match_the_issue_type_and_parent():
    assert create("Epic", epic()).spec.level == "epic"
    assert create("Task", task(), "KAN-1").spec.level == "task"
    assert create("Subtask", subtask(), "KAN-2").spec.level == "subtask"

    for issue_type, spec, parent, message in [
        ("Task", epic(), "KAN-1", "belongs to issue_type 'Epic'"),
        ("Epic", task(), None, "belongs to issue_type 'Task'"),
        ("Epic", epic(), "KAN-1", "no parent_key"),
        ("Task", task(), None, "needs parent_key"),
        ("Subtask", subtask(), None, "needs parent_key"),
    ]:
        with pytest.raises(ValidationError, match=message):
            create(issue_type, spec, parent)


def test_without_a_spec_the_input_behaves_as_before():
    plain = CreateIssueSpecInput(summary="Plain ticket", description="just text")
    assert plain.spec is None and plain.description_for_jira() == "just text"


def test_with_a_spec_the_description_is_context_plus_readable_plus_machine_copy():
    item = create("Task", task(), "KAN-1", description="Background line")
    text = item.description_for_jira()
    assert text.splitlines()[0] == "Background line"
    assert read_spec(text)[0]["outcome"] == "The client is written and tested"
