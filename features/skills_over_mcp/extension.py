"""Skills over MCP (SEP-2640, status Final) for MCP Python SDK 2.3.x.

What the standard asks of a server, and where it is done:

* declare the ``io.modelcontextprotocol/skills`` extension -> ``SkillsExtension.identifier`` / ``settings()``,
  advertised by ``MCPServer(extensions=[...])``; the required ``resources`` capability is always declared by
  ``MCPServer`` (it serves ``resources/list``), and a test pins it;
* answer ``skills/list`` and ``skills/get``  -> ``SkillsExtension.methods()``;
* serve every skill file as an ordinary resource ``skill://<name>/<file>`` -> ``resources()``;
* the last URI segment equals the frontmatter ``name`` and follows the Agent Skills naming rules,
  every file carries a SHA-256 digest and a byte size -> ``loader.load_skills()``.

SDK 2.3.0 ships the generic ``Extension`` mechanism but not the built-in ``mcp.server.skills.Skills``
extension (merged to the SDK's main branch, not released). When a release includes it, this feature
can be replaced by it; the wire behaviour is the same.

Resources are registered from the enumerated file list, so there is no URI template to attack:
``skill://x/../../.env`` simply does not exist.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server.context import ServerRequestContext
from mcp.server.extension import Extension, MethodBinding, ResourceBinding
from mcp.server.mcpserver.resources import TextResource
from mcp.shared.exceptions import MCPError
from mcp_types import INVALID_PARAMS

from .loader import load_skills
from .models import GetSkillParams, GetSkillResult, ListSkillsParams, ListSkillsResult

EXTENSION_ID = "io.modelcontextprotocol/skills"


class SkillsExtension(Extension):
    """Serves a directory of Agent Skills as SEP-2640 skills (skills/list, skills/get, skill:// resources)."""

    identifier = EXTENSION_ID

    def __init__(self, skills_dir: Path) -> None:
        self._skills = load_skills(skills_dir)
        self._by_uri = {s.entry.uri: s for s in self._skills}

    def settings(self) -> dict[str, Any]:
        return {}  # no optional features: resources/directory/read is not implemented (directoryRead stays false)

    def resources(self) -> list[ResourceBinding]:
        bindings: list[ResourceBinding] = []
        for skill in self._skills:
            for uri, text in skill.files.items():
                if uri == skill.entry.uri:  # SEP-2640: the SKILL.md resource carries the frontmatter name and description
                    name, description = skill.name, skill.entry.frontmatter["description"]
                else:
                    name, description = uri.removeprefix("skill://"), f"Agent Skill '{skill.name}': {uri.rsplit('/', 1)[-1]}"
                bindings.append(ResourceBinding(TextResource(
                    uri=uri,  # type: ignore[arg-type]  # pydantic coerces str -> AnyUrl
                    name=name,
                    description=description,
                    mime_type="text/markdown" if uri.endswith(".md") else "text/plain",
                    text=text,
                )))
        return bindings

    def methods(self) -> list[MethodBinding]:
        return [
            MethodBinding("skills/list", ListSkillsParams, self._list_skills),
            MethodBinding("skills/get", GetSkillParams, self._get_skill),
        ]

    async def _list_skills(self, ctx: ServerRequestContext[Any, Any], params: ListSkillsParams) -> ListSkillsResult:
        if params.cursor:  # this server never issues a cursor: everything fits in one page
            raise MCPError(code=INVALID_PARAMS, message="invalid cursor: skills/list returns a single page")
        return ListSkillsResult(skills=[s.entry for s in self._skills])

    async def _get_skill(self, ctx: ServerRequestContext[Any, Any], params: GetSkillParams) -> GetSkillResult:
        skill = self._by_uri.get(params.uri)
        if skill is None:
            raise MCPError(code=INVALID_PARAMS, message=f"unknown skill: {params.uri}")
        return GetSkillResult(skill=skill.entry)
