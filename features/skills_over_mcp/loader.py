"""Reads a directory of Agent Skills, validates each against the Agent Skills spec and fingerprints its files.

A malformed skill raises ``ValueError`` naming the folder, so the server never starts with a skill
silently missing.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .models import SkillEntry, SkillResource

SKILL_FILE = "SKILL.md"
NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")  # Agent Skills spec: no leading, trailing or double hyphen
NAME_MAX = 64
DESCRIPTION_MAX = 1024
FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
IGNORED_PARTS = {"__pycache__"}


@dataclass(frozen=True)
class LoadedSkill:
    name: str
    entry: SkillEntry
    files: dict[str, str]  # file URI -> text exactly as read from disk (no newline translation)


def parse_frontmatter(text: str, where: str) -> dict[str, Any]:
    match = FRONTMATTER_RE.match(text)
    if not match:
        raise ValueError(f"{where}: SKILL.md must start with a YAML frontmatter block between '---' lines")
    try:
        data = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"{where}: invalid YAML frontmatter ({exc})") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{where}: frontmatter must be a YAML mapping")
    return json.loads(json.dumps(data, default=str))  # JSON-safe copy (dates and similar become strings)


def _validate_frontmatter(folder: str, frontmatter: dict[str, Any]) -> None:
    name = frontmatter.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name) or len(name) > NAME_MAX:
        raise ValueError(
            f"skill folder '{folder}': frontmatter 'name' must be 1-{NAME_MAX} chars of lowercase letters, "
            f"digits and single hyphens (got {name!r})"
        )
    if name != folder:
        raise ValueError(f"skill folder '{folder}': frontmatter name '{name}' must equal the folder name")
    description = frontmatter.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ValueError(f"skill folder '{folder}': frontmatter 'description' is required")
    if len(description) > DESCRIPTION_MAX:
        raise ValueError(
            f"skill folder '{folder}': description is {len(description)} chars, the limit is {DESCRIPTION_MAX}"
        )


def load_skills(skills_dir: Path) -> list[LoadedSkill]:
    """Reads every ``<skills_dir>/<name>/SKILL.md`` skill. Folders without a SKILL.md are not skills."""
    loaded: list[LoadedSkill] = []
    if not skills_dir.is_dir():
        return loaded
    for skill_dir in sorted((p for p in skills_dir.iterdir() if p.is_dir() and not p.name.startswith(".")), key=lambda p: p.name):
        file_names = {p.name for p in skill_dir.iterdir() if p.is_file()}
        if SKILL_FILE not in file_names:
            if any(n.lower() == SKILL_FILE.lower() for n in file_names):
                raise ValueError(f"skill folder '{skill_dir.name}': the skill file must be named exactly {SKILL_FILE}")
            continue
        root = skill_dir.resolve()
        name = skill_dir.name
        files: dict[str, str] = {}
        resources: list[SkillResource] = []
        # Sorted by the POSIX path string: Path ordering is case-insensitive on Windows, which would
        # make the file order in skills/list depend on the operating system.
        for path in sorted((p for p in skill_dir.rglob("*") if p.is_file()), key=lambda p: p.relative_to(skill_dir).as_posix()):
            rel = path.relative_to(skill_dir)
            if any(part.startswith(".") or part in IGNORED_PARTS for part in rel.parts):
                continue
            if not path.resolve().is_relative_to(root):
                raise ValueError(f"skill folder '{name}': {rel.as_posix()} points outside the skill directory")
            raw = path.read_bytes()
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError(f"skill folder '{name}': {rel.as_posix()} is not UTF-8 text") from exc
            uri = f"skill://{name}/{rel.as_posix()}"
            files[uri] = text
            resources.append(SkillResource(uri=uri, digest=f"sha256:{hashlib.sha256(raw).hexdigest()}", size=len(raw)))
        skill_uri = f"skill://{name}/{SKILL_FILE}"
        frontmatter = parse_frontmatter(files[skill_uri], f"skill folder '{name}'")
        _validate_frontmatter(name, frontmatter)
        loaded.append(LoadedSkill(name, SkillEntry(uri=skill_uri, frontmatter=frontmatter, resources=resources), files))
    return loaded
