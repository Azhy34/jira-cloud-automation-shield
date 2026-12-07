"""Input of create_jira_issue once it can carry a spec: the old fields plus `spec`, with the level checked against
the issue type so the two cannot disagree."""

from typing import Annotated, Any, Optional

from pydantic import ValidationError, WrapValidator, model_validator

from shields.tool_inputs import CreateIssueInput

from .codec import MARKER_PREFIX, render_description
from .models import SpecInput

LEVEL_ISSUE_TYPE = {"epic": "Epic", "task": "Task", "subtask": "Subtask"}


def _leave_invalid_for_the_input_guard(value: Any, handler) -> Any:
    try:
        return handler(value)
    except ValidationError:
        return value


# Type of the tool's `spec` parameter. It publishes the same JSON Schema as SpecInput, but does not let the SDK
# reject a bad value on its own: that would bypass the server pipeline, so the agent would get no hint and no
# trace_id and nothing would be logged. CreateIssueSpecInput validates the value strictly right after.
SpecArgument = Annotated[Optional[SpecInput], WrapValidator(_leave_invalid_for_the_input_guard)]


class CreateIssueSpecInput(CreateIssueInput):
    spec: Optional[SpecInput] = None

    @model_validator(mode="after")
    def spec_matches_the_issue(self) -> "CreateIssueSpecInput":
        if self.spec is None:
            return self
        wanted = LEVEL_ISSUE_TYPE[self.spec.level]
        if self.issue_type != wanted:
            raise ValueError(f"a '{self.spec.level}' spec belongs to issue_type '{wanted}', got '{self.issue_type}'")
        if self.spec.level == "epic" and self.parent_key:
            raise ValueError("an Epic has no parent_key")
        if self.spec.level != "epic" and not self.parent_key:
            raise ValueError(f"a {wanted} needs parent_key: the Epic for a task, the task for a subtask")
        if MARKER_PREFIX in self.description:
            raise ValueError("description already holds a spec block, which would shadow `spec`: send only free context")
        render_description(self.spec, self.description)  # raises when the result would not fit in a description
        return self

    def description_for_jira(self) -> str:
        """The text to store: the plain description as given, or context + readable spec + machine copy."""
        return self.description if self.spec is None else render_description(self.spec, self.description)
