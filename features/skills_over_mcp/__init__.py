"""Feature: Skills over MCP (SEP-2640). Import only from here, never from the submodules."""

from .extension import EXTENSION_ID, SkillsExtension
from .loader import LoadedSkill, load_skills

__all__ = ["EXTENSION_ID", "LoadedSkill", "SkillsExtension", "load_skills"]
