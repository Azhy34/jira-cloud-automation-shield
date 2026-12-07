"""Skills over MCP (SEP-2640): skill validation, digests, capability declaration, skills/list, skills/get, resources."""

import asyncio
import hashlib
from pathlib import Path
from typing import Literal

import pytest
from mcp.client import Client
from mcp.server.mcpserver import MCPServer
from mcp.shared.exceptions import MCPError
from mcp_types import INVALID_PARAMS, Request

from features.skills_over_mcp import EXTENSION_ID, SkillsExtension, load_skills
from features.skills_over_mcp.models import GetSkillParams, GetSkillResult, ListSkillsParams, ListSkillsResult


class ListSkillsRequest(Request[ListSkillsParams, Literal["skills/list"]]):
    method: Literal["skills/list"] = "skills/list"
    params: ListSkillsParams = ListSkillsParams()


class GetSkillRequest(Request[GetSkillParams, Literal["skills/get"]]):
    method: Literal["skills/get"] = "skills/get"
    params: GetSkillParams


def write_skill(root: Path, name: str, description: str = "Does a thing. Use when asked.", body: str = "# Body\n",
                frontmatter_name: str = None, newline: str = "\n") -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    text = f"---\nname: {frontmatter_name or name}\ndescription: \"{description}\"\n---\n\n{body}"
    (folder / "SKILL.md").write_bytes(text.replace("\n", newline).encode("utf-8"))
    return folder


def sha(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


# ---------------------------------------------------------------- loader

def test_loader_reads_skills_with_digest_of_raw_bytes_and_all_files(tmp_path):
    folder = write_skill(tmp_path, "alpha", newline="\r\n")  # CRLF on purpose: the digest must be of the raw bytes
    (folder / "references").mkdir()
    (folder / "references" / "guide.md").write_text("details\n", encoding="utf-8", newline="\n")
    (folder / ".hidden").write_text("secret", encoding="utf-8")

    (skill,) = load_skills(tmp_path)

    assert skill.entry.uri == "skill://alpha/SKILL.md"
    assert skill.entry.frontmatter["name"] == "alpha"
    assert [r.uri for r in skill.entry.resources] == ["skill://alpha/SKILL.md", "skill://alpha/references/guide.md"]
    skill_md = next(r for r in skill.entry.resources if r.uri.endswith("SKILL.md"))
    raw = (folder / "SKILL.md").read_bytes()
    assert b"\r\n" in raw
    assert (skill_md.digest, skill_md.size) == (sha(raw), len(raw))
    assert skill.files["skill://alpha/SKILL.md"].encode("utf-8") == raw  # what is served hashes to what is declared


def test_loader_ignores_folders_that_are_not_skills(tmp_path):
    write_skill(tmp_path, "alpha")
    (tmp_path / "notes").mkdir()
    (tmp_path / ".git").mkdir()
    assert [s.name for s in load_skills(tmp_path)] == ["alpha"]
    assert load_skills(tmp_path / "missing") == []


def test_loader_rejects_a_skill_file_with_the_wrong_case_instead_of_skipping_the_folder(tmp_path):
    folder = write_skill(tmp_path, "alpha")
    (folder / "SKILL.md").rename(folder / "skill.md")
    with pytest.raises(ValueError, match="named exactly SKILL.md"):
        load_skills(tmp_path)


@pytest.mark.parametrize("name, kwargs, message", [
    ("alpha", {"frontmatter_name": "beta"}, "must equal the folder name"),
    ("Alpha", {}, "lowercase"),
    ("al--pha", {}, "single hyphens"),
    ("-alpha", {}, "single hyphens"),
    ("alpha", {"description": "x" * 1025}, "limit is 1024"),
    ("alpha", {"description": " "}, "'description' is required"),
])
def test_loader_rejects_invalid_skills_naming_the_folder(tmp_path, name, kwargs, message):
    write_skill(tmp_path, name, **kwargs)
    with pytest.raises(ValueError, match=message):
        load_skills(tmp_path)


def test_loader_rejects_missing_frontmatter_and_binary_files(tmp_path):
    (tmp_path / "plain").mkdir()
    (tmp_path / "plain" / "SKILL.md").write_text("# no frontmatter\n", encoding="utf-8")
    with pytest.raises(ValueError, match="frontmatter"):
        load_skills(tmp_path)

    other = tmp_path / "other"
    other.mkdir()
    folder = write_skill(other, "bin")
    (folder / "blob.dat").write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ValueError, match="not UTF-8"):
        load_skills(other)


# ---------------------------------------------------------------- over the wire

@pytest.fixture
def served(tmp_path):
    folder = write_skill(tmp_path, "alpha", newline="\r\n")
    (folder / "references").mkdir()
    (folder / "references" / "guide.md").write_text("details\n", encoding="utf-8", newline="\n")
    write_skill(tmp_path, "beta")
    return MCPServer("test", extensions=[SkillsExtension(tmp_path)]), tmp_path


def test_extension_is_declared_with_the_resources_capability(served):
    server, _ = served

    async def go():
        async with Client(server) as client:
            return client.server_capabilities

    caps = asyncio.run(go())
    assert caps.extensions == {EXTENSION_ID: {}}  # no directoryRead: resources/directory/read is not implemented
    assert caps.resources is not None


def test_skills_list_and_get_describe_every_file_with_digest_and_size(served):
    server, root = served

    async def go():
        async with Client(server) as client:
            listed = await client.session.send_request(ListSkillsRequest(), ListSkillsResult)
            got = await client.session.send_request(
                GetSkillRequest(params=GetSkillParams(uri="skill://alpha/SKILL.md")), GetSkillResult)
            return listed, got

    listed, got = asyncio.run(go())
    assert [s.frontmatter["name"] for s in listed.skills] == ["alpha", "beta"]
    assert listed.next_cursor is None
    alpha = next(s for s in listed.skills if s.frontmatter["name"] == "alpha")
    assert got.skill == alpha
    assert {r.uri for r in alpha.resources} == {"skill://alpha/SKILL.md", "skill://alpha/references/guide.md"}
    for r in alpha.resources:
        raw = (root / r.uri.removeprefix("skill://")).read_bytes()
        assert (r.digest, r.size) == (sha(raw), len(raw))


def test_skill_md_resource_carries_the_frontmatter_name_and_description(served):
    server, _ = served

    async def go():
        async with Client(server) as client:
            return (await client.list_resources()).resources

    by_uri = {str(r.uri): r for r in asyncio.run(go())}
    skill_md = by_uri["skill://alpha/SKILL.md"]
    assert (skill_md.name, skill_md.description, skill_md.mime_type) == ("alpha", "Does a thing. Use when asked.", "text/markdown")
    assert by_uri["skill://alpha/references/guide.md"].name == "alpha/references/guide.md"


def test_every_listed_file_is_readable_as_a_resource_and_hashes_to_its_digest(served):
    server, _ = served

    async def go():
        async with Client(server) as client:
            listed = await client.session.send_request(ListSkillsRequest(), ListSkillsResult)
            out = []
            for skill in listed.skills:
                for r in skill.resources:
                    content = (await client.read_resource(r.uri)).contents[0].text
                    out.append((r, content))
            return out

    files = asyncio.run(go())
    assert len(files) == 3
    for resource, text in files:
        data = text.encode("utf-8")
        assert (sha(data), len(data)) == (resource.digest, resource.size)


def test_unknown_skill_bad_cursor_and_path_traversal_are_refused_as_invalid_params(served):
    server, _ = served

    async def go():
        async with Client(server) as client:
            codes = []
            for call in (
                client.session.send_request(
                    GetSkillRequest(params=GetSkillParams(uri="skill://nope/SKILL.md")), GetSkillResult),
                client.session.send_request(  # a supporting file is not a skill: params.uri must name a SKILL.md
                    GetSkillRequest(params=GetSkillParams(uri="skill://alpha/references/guide.md")), GetSkillResult),
                client.session.send_request(
                    ListSkillsRequest(params=ListSkillsParams(cursor="x")), ListSkillsResult),
                client.read_resource("skill://alpha/../../.env"),
                client.read_resource("skill://alpha/references/../../beta/SKILL.md"),
            ):
                with pytest.raises(MCPError) as exc:
                    await call
                codes.append(exc.value.code)
            return codes

    assert asyncio.run(go()) == [INVALID_PARAMS] * 5  # SEP-2640: -32602, the code resources/read uses for unknown resources
