"""Wire schemas of the Skills extension (SEP-2640): skills/list and skills/get."""

from __future__ import annotations

from typing import Any, Literal

from mcp_types import CacheableResult, PaginatedRequestParams, PaginatedResult, RequestParams
from pydantic import BaseModel


class SkillResource(BaseModel):
    uri: str
    digest: str  # "sha256:<hex>" over the raw bytes of the file
    size: int  # byte length of the raw file


class SkillEntry(BaseModel):
    uri: str  # URI of the skill's SKILL.md
    frontmatter: dict[str, Any]
    resources: list[SkillResource]


class ListSkillsParams(PaginatedRequestParams):
    """Parameters for ``skills/list``."""


class GetSkillParams(RequestParams):
    """Parameters for ``skills/get``."""

    uri: str


class ListSkillsResult(PaginatedResult, CacheableResult):
    skills: list[SkillEntry]
    result_type: Literal["complete"] = "complete"


class GetSkillResult(CacheableResult):
    skill: SkillEntry
    result_type: Literal["complete"] = "complete"
