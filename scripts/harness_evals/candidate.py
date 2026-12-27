"""The one place where the harness of a trial is built: by the guest's, runner's and hub's own code of this tree.

What a session of the platform reads at its start is the rules, its context block, the block of its role and the
organization's skills (`agent_guest.harness.render`), and with each prompt the line that names its sender
(`agent_runner.prompts.speaker`). A change of the rules, the role briefs or the way topics and skills reach a session is
a change of that code, so it is measured without a change here; a new input of `render` is passed on in `build`.

The switches of the rules are those the hub's feature file turns on in production: the set measures what sessions
there read.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_guest import harness
from agent_guest import skills as guest_skills
from agent_guest.mcp import load_tools
from agent_guest.schema import SchemaSet
from agent_hub.earlystop import rule as hub_rule
from agent_hub.earlystop import store as hub_store
from agent_hub.earlystop import texts as hub_texts
from agent_hub.profiles import model as hub_profiles
from agent_runner.modes import session_request as modes
from agent_runner.pings import wake
from agent_runner.profiles.model import Profile
from agent_runner.profiles.session_request import harness_line as profile_line
from agent_runner.prompts import speaker
from agent_runner.sessions.harness import MAIN_LIMITS
from agent_runner.subagents import rules as subagents
from harness_evals.cases import REPO_ROOT, Case, digest_of, files_below

RULES = REPO_ROOT / "images" / "harness" / "RULES.md"
TOOLS = REPO_ROOT / "contracts" / "mcp" / "tools"
CONTRACTS = REPO_ROOT / "contracts"
SKILLS_SCHEMA = "guest/sessions-create.request.json#/properties/harness/properties/skills"
"""The skills in the request that starts a session."""
FEATURES = REPO_ROOT / "src" / "agent_hub" / "features.json"
ENVIRONMENT = "prd"
ORG = "019a0000-0000-7000-8000-000000000001"
WORKGROUP = "019a0000-0000-7000-8000-000000000002"
TASK = "019a0000-0000-7000-8000-000000000003"
OWNER = "019a0000-0000-7000-8000-000000000004"
PARENT = "019a0000-0000-7000-8000-000000000005"
SAMPLE_SESSION = "019a0000-0000-7000-8000-000000000006"
OWNER_NAME = "Task owner"
LOGIN = "example-owner"
LIMITS = (5, 0, 0, 0)
"""Subagents: depth 5 and no other limit, the platform's settings in `context_markdown`'s order."""
ROLE_PROFILES = {
    "main": None,
    "subagent": "development",
    "review": "review",
    "orchestrator": hub_profiles.TASK_ORCHESTRATOR,
}
"""The built-in rights profile of each role; a main session has none."""
MAX_NAMED = 10
"""How many faults of a set of skills one message names."""
Skills = Sequence[Mapping[str, Any]]
"""The organization's skills as the start of a session hands them to the guest: a name and every file of each."""


@dataclass(frozen=True)
class Harness:
    """What one session gets besides its prompt."""

    text: str
    speaker: str
    profile: Profile | None
    audience: harness.Audience
    """Who reads the rules, as the guest tells it from the start request."""

    def allows(self, operation: str) -> bool:
        return self.profile is None or operation in self.profile.operations

    @property
    def withheld(self) -> tuple[str, ...]:
        return () if self.profile is None else self.profile.withheld_tools


def profile_of(role: str) -> Profile | None:
    name = ROLE_PROFILES[role]
    if name is None:
        return None
    found = hub_profiles.BUILTIN[name]
    applied = hub_profiles.applied(found)
    return Profile(found.name, found.operations, found.reads, applied.withheld_tools, applied.brief)


def depth_of(role: str) -> int:
    return 0 if role in ("main", "orchestrator") else 1


def audience_of(role: str) -> harness.Audience:
    """A session of `role` as a reader of the rules, from the profile the runner sends to the guest."""
    profile = profile_of(role)
    return harness.Audience.of(depth_of(role), None if profile is None else profile.for_guest(applied=True))


def switches(path: Path = FEATURES) -> frozenset[str]:
    """The switches of the rules that are on in production."""
    features = json.loads(path.read_text(encoding="utf-8"))["features"]
    return frozenset(
        name for name in harness.RULE_SWITCHES if name in features and features[name]["environments"][ENVIRONMENT]
    )


def read_skills(directory: Path | None) -> Skills:
    """Every skill below `directory` with all its files, in the form the start of a session gets them; `ValueError` for
    a set the start of a session refuses, by its contract or by the guest's own check (`agent_guest.skills.check`)."""
    if directory is None:
        return ()
    if not directory.is_dir():
        raise ValueError(f"there is no directory {directory} with skills")
    found = []
    for skill in sorted(path for path in directory.iterdir() if path.is_dir() and not path.name.startswith(".")):
        files = [{"path": name, "content_b64u": _b64u((skill / name).read_bytes())} for name in files_below(skill)]
        found.append({"name": skill.name, "files": files})
    if not found:
        return ()
    if wrong := SchemaSet(CONTRACTS).errors(SKILLS_SCHEMA, found):
        said = ", ".join(f"{error.pointer or '/'} ({error.keyword})" for error in wrong[:MAX_NAMED])
        raise ValueError(f"the contract of a session's start refuses the skills below {directory}: {said}")
    try:
        guest_skills.check(found)
    except ValueError as error:
        raise ValueError(f"the guest refuses the skills below {directory}: {error}") from None
    return tuple(found)


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def build(case: Case, session_id: str, model_id: str | None, skills: Skills = (), rules: Path = RULES) -> Harness:
    """The harness of a session that works on `case`."""
    child = not case.main_session
    line = (
        speaker.child_line(parent_id=PARENT, user_id=OWNER, name=None, text=case.prompt)
        if child
        else speaker.person_line(
            user_id=OWNER, name=None, same_name=False, via_agent=False, previous=None, text=case.prompt
        )
    )
    profile = profile_of(case.role)
    text = _render(
        role=case.role,
        session_id=session_id,
        model_id=model_id,
        title=str(case.facts["title"]),
        modes_on=list(case.facts["modes"]),
        connected=case.facts["github"] != "none",
        skills=skills,
        rules=rules,
    )
    return Harness(text, line, profile, audience_of(case.role))


def _render(
    *,
    role: str,
    session_id: str,
    model_id: str | None,
    title: str,
    modes_on: list[str],
    connected: bool,
    skills: Skills,
    rules: Path,
) -> str:
    profile = profile_of(role)
    depth = depth_of(role)
    child = depth != 0
    audience = audience_of(role)
    context = harness.context_markdown(
        org=(ORG, "Example organization"),
        workgroup=(WORKGROUP, "Example workgroup", True),
        task=(TASK, title),
        owner=OWNER_NAME,
        rights="write",
        limits=LIMITS,
        github=LOGIN if connected else None,
    )
    if modes_on:
        context += "\n" + modes.harness_line(modes_on)
    if profile is not None:
        context += "\n" + profile_line(profile, depth)
    if child:
        context += "\n" + subagents.harness_line(PARENT, TASK)
    listed = guest_skills.listed(guest_skills.check(skills))
    limits: dict[str, Any] = {**MAIN_LIMITS.body()}
    facts = harness.SessionFacts(
        session_id=session_id,
        task_id=TASK,
        parent_session_id=PARENT if child else None,
        depth=depth,
        model_id=model_id,
        profile_name=audience.profile_name,
        brief=audience.brief,
        operations=audience.operations,
        withheld=audience.withheld,
        **limits,
    )
    return harness.render(harness.load_rules(str(rules)), facts, context, None, listed, switches=switches())


def texts() -> str:
    """The SHA-256 over what a session reads besides its harness, which `version` does not hold: the line of the working
    modes, the wakes, the continuations with the rule that decides them, and the platform's tools."""
    said = {
        "modes": modes.harness_line(["first", "second"]),
        "wakes": [wake.LINE, dict(wake.TEXTS)],
        "rule": [hub_rule.RULE, hub_store.MAX_CONTINUATIONS],
        "continuations": [speaker.PLATFORM + hub_texts.LINE, *map(hub_texts.text, hub_texts.CAUSES)],
        "tools": {name: tool.description for name, tool in load_tools().items()},
        "arguments": digest_of(TOOLS, sorted(path.name for path in TOOLS.glob("*.input.json"))),
    }
    return hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()


def version(skills: Skills = (), rules: Path = RULES) -> str:
    """The harness version of a report: the SHA-256 over the rules with their reference (`Rules.version`, ADR-2944) and
    the rendered harness of every role, for one fixed session, and every file of the skills. Two trees with the same
    version give every session the same rules."""
    found = hashlib.sha256(harness.load_rules(str(rules)).version.encode())
    if skills:
        found.update(json.dumps(guest_skills.digests(guest_skills.check(skills)), sort_keys=True).encode())
    for role in ROLE_PROFILES:
        text = _render(
            role=role,
            session_id=SAMPLE_SESSION,
            model_id=None,
            title="Example task",
            modes_on=[],
            connected=True,
            skills=skills,
            rules=rules,
        )
        found.update(f"{role}\0{len(text)}\0{text}".encode())
    return found.hexdigest()
