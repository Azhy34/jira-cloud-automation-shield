"""Schemas of the get_jira_issue tool: the validated input and the one-issue reply."""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from shields.tool_inputs import ISSUE_KEY_PATTERN


class GetIssueInput(BaseModel):
    issue_key: str = Field(..., pattern=ISSUE_KEY_PATTERN)


class JiraIssueLink(BaseModel):
    relation: str = Field(..., description="As Jira words it from this issue's side, e.g. 'is blocked by', 'blocks', 'relates to'")
    link_type: str = Field(..., description="Link type name, e.g. Blocks, Relates, Duplicate")
    key: str
    summary: Optional[str] = None
    status: Optional[str] = None
    done: bool = Field(False, description="True when the linked issue's status category is Done")


class JiraIssueDetail(BaseModel):
    """One work item read in full: the description is the spec, the links say what blocks it."""

    key: str
    summary: str
    status: str
    type: str
    parent: Optional[str] = None
    resolution: Optional[str] = None
    labels: List[str] = Field(default_factory=list)
    description: str = Field("", description="Plain-text description (ADF flattened)")
    links: List[JiraIssueLink] = Field(default_factory=list)
    spec: Optional[Dict[str, Any]] = Field(
        None,
        description="The structured spec stored in the description (level, outcome, acceptance_criteria, steps...). "
                    "null when the issue has none or it cannot be read: see spec_error",
    )
    spec_error: Optional[str] = Field(None, description="Why a spec that is present could not be read; null otherwise")
    open_blockers: List[str] = Field(
        default_factory=list,
        description="Keys of 'Blocks' links that block this issue and are not Done yet. Empty = nothing blocks it",
    )
