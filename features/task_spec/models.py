"""Strict schemas for the three levels of work: goal (Epic), task and subtask.

Every model forbids unknown fields, so a hallucinated field name is an error the agent can correct instead of
a value that is silently dropped. The Jira description holds a machine-readable copy of the spec, see codec.py.
"""

from typing import Annotated, List, Literal, Union

from pydantic import BaseModel, ConfigDict, Field

from shields.tool_inputs import ISSUE_KEY_PATTERN

from .registry import TOOL_NAMES, catalog_text

ToolName = Literal[TOOL_NAMES]  # a closed set: a tool the server does not have cannot be named


class Step(BaseModel):
    """One action the work will take, and what must be true afterwards. Arguments are decided at execution time,
    when the issue keys exist; the tool's own input guard validates them then."""

    model_config = ConfigDict(extra="forbid")

    tool: ToolName = Field(..., description="The tool this step calls. Options:\n" + catalog_text())
    purpose: str = Field(..., min_length=3, max_length=200, description="Why this step is needed")
    expected: str = Field(..., min_length=3, max_length=300,
                          description="The observable result that tells you the step worked, e.g. 'ok=true and the key of the new issue'")


class _Spec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: str = Field(..., min_length=10, max_length=500, description="What is true when this work is done, checkable by a reviewer")
    acceptance_criteria: List[Annotated[str, Field(min_length=3, max_length=300)]] = Field(
        ..., min_length=1, max_length=15, description="Each item is one checkable statement; done only when all hold")


class EpicSpec(_Spec):
    """A goal: the big task. Its child tasks are the to-do list; they are not repeated here."""

    level: Literal["epic"] = "epic"
    scope_in: List[Annotated[str, Field(min_length=3, max_length=300)]] = Field(..., min_length=1, max_length=10)
    scope_out: List[Annotated[str, Field(min_length=3, max_length=300)]] = Field(default_factory=list, max_length=10)
    constraints: List[Annotated[str, Field(min_length=3, max_length=300)]] = Field(default_factory=list, max_length=10)
    prior_decisions: List[Annotated[str, Field(min_length=3, max_length=300)]] = Field(default_factory=list, max_length=10)


class TaskSpec(_Spec):
    """One step of a goal: 1-2 days, verifiable on its own."""

    level: Literal["task"] = "task"
    steps: List[Step] = Field(..., min_length=1, max_length=10)
    depends_on: List[Annotated[str, Field(pattern=ISSUE_KEY_PATTERN)]] = Field(
        default_factory=list, max_length=10, description="Keys of tasks that must be Done first (also link them with Blocks)")


class SubtaskSpec(_Spec):
    """A part of one task that is still too big for a single sitting."""

    level: Literal["subtask"] = "subtask"
    steps: List[Step] = Field(..., min_length=1, max_length=5)


SpecInput = Annotated[Union[EpicSpec, TaskSpec, SubtaskSpec], Field(discriminator="level")]
