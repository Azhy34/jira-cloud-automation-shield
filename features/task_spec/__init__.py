"""Feature: strict specs for goals (Epic), tasks and subtasks. Import only from here, never from the submodules.

create_jira_issue takes a `spec` built from these models, so its JSON Schema tells the agent every field and
every tool a step may name; get_jira_issue hands the spec back parsed.
"""

from .codec import MARKER, read_spec, render_description
from .create_input import CreateIssueSpecInput, SpecArgument
from .models import EpicSpec, SpecInput, Step, SubtaskSpec, TaskSpec
from .registry import CONTRACTS, TOOL_NAMES

__all__ = [
    "CONTRACTS", "CreateIssueSpecInput", "EpicSpec", "MARKER", "SpecArgument", "SpecInput", "Step", "SubtaskSpec",
    "TOOL_NAMES", "TaskSpec", "read_spec", "render_description",
]
