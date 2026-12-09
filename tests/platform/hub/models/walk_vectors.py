"""The frozen vectors of the walk between the access kinds, taken from the runner's walk before ADR-818 moved it to
the hub (ADR-818 section 2: the order between the kinds moves unchanged).

`walk-vectors.json` next to this module holds, for every case of `cases()`, what the **former runner walk** answered:
`agent_runner.model.access.walk` and `resolve` of the base commit `BASE_COMMIT` (the commit of `develop` this change
branched from), which this branch removed. `tests/platform/hub/models/test_walk_parity.py` runs the hub's walk
(`agent_hub.models.access.walk`, `pooled`, `order_of`) over the same cases and expects the same answers.

**To generate the file again** (only when the grid `cases()` changes - the answers of the base never change):

    git worktree add /tmp/walk-base 53d4d1b6ded38045c5083b5564181ccc73c3c9e9
    PYTHONPATH=/tmp/walk-base/src python tests/platform/hub/models/walk_vectors.py \\
        > tests/platform/hub/models/walk-vectors.json

The script refuses to run against any other source tree than one that still has the runner's walk. It runs the
base's own code for everything the walk decides - `walk`, `_steps`, `plan`, `_own_step`, `_operator_step`,
`_platform_step`, `_offered`, `serves`, `duplicate`, `_hosted_step`, `Walk.wait`, `Walk.earliest`, `resolve`,
`policy.settings`, `selection.order` and `select`, `billing.exhausted` - and replaces only the facts a device would
read from its store, its files and the provider (`stubbed`): whether the owner's record opens, the limits, the
operator's pool and the organization of a hosted orchestrator. No database and no network are needed.

A case is one short text, `<pref>:<states>:<rules>:<serves>:<times><hosted>`, for example `auto:xmfm:s10:all:o0`:

- `pref`: the owner's preference (`auto`, `subscription`, `api_key`, `platform`, or the unknown `other`);
- `states`: one letter per access, in the order own subscription, own API key, the organization's subscriptions, DFX
  access - `m` missing, `u` an own record that does not open, `f` free, `x` used up, `r` an own subscription its
  provider refused with `401`/`403` (an API key is never used up, the organization's subscriptions and DFX access
  never unusable, only the own subscription refused: the base's limits kept such a block for token files only -
  `Limits.active` of an own key answered its used-up rows -, so its walk read a refused own subscription as a free
  one, and the stub answers what those limits answered);
- `rules`: the crossing rule (`n` none, `s` the setting `fallback.own_to_dfx`, `c` the task's consent), then
  `operator_to_platform` and `duplicate` (the own subscription is one of the organization's, HOT-39) as `0` or `1`;
- `serves`: which catalogs allow the session's required model - `all` (no model required), `subscription`, `api_key`,
  `platform` or `none`;
- `times`: which used-up access is released first - `o` the own subscription (at 100, the pool at 200), `p` the pool
  (the own one at 300) or `t` a tie (both at 200); an own record that does not open is tried again at 150, DFX access
  is released at 250;
- `hosted`: `1` for the hosted orchestrator, whose whole walk is the pool of an organization of its owner.

An answer is one text, `<walk> -> <orders>`: `walk` is what the probing walk found (`found=<step>`, or
`releases=<until>:<step, or - for a record that does not open>,...;choice=0|1`, or `refused`), and `orders` what a
start gets as a main session and as a subagent, each with credit and with the organization's credit used up, joined
by `/` (one text when all four are the same): `<step>`, `<step>@<until>+<dfx choice 0|1>` for a main session that
waits, or `!<error code>`. The file lists the cases under their answer.
"""

from __future__ import annotations

import asyncio
import json
import sys
from importlib import import_module
from itertools import product
from types import SimpleNamespace
from typing import Any

BASE_COMMIT = "53d4d1b6ded38045c5083b5564181ccc73c3c9e9"
GENERATOR = "tests/platform/hub/models/walk_vectors.py"
OWNER = "01930003-0000-7000-8000-000000000001"
ORG = "01930001-0000-7000-8000-000000000001"
POOL_ORG = "01930001-0000-7000-8000-000000000002"
SESSION = "01930005-0000-7000-8000-000000000001"
TASK = "01930004-0000-7000-8000-000000000001"
MODEL = "required-model"
DEFAULT = "platform-default"
RECHECK_AT, PLATFORM_AT, POOL_AT = 150, 250, 200
OWN_AT = {"own": 100, "pool": 300, "tie": 200}
SERVED = {
    "all": ("subscription", "api_key", "platform"),
    "subscription": ("subscription",),
    "api_key": ("api_key",),
    "platform": ("platform",),
    "none": (),
}
SETTINGS = ("no", "setting", "consent")
SITUATIONS = ((0, False), (0, True), (1, False), (1, True))
"""`(depth, the organization's credit is used up)` of the four orders of an answer."""
FIELDS = ("pref", "subscription", "api_key", "operator", "platform", "crossing", "otp", "duplicate", "serves", "times")
STATES = {"m": "missing", "u": "unusable", "f": "free", "x": "used_up", "r": "refused"}
RULES = {"n": "no", "s": "setting", "c": "consent"}
TIMES = {"o": "own", "p": "pool", "t": "tie"}
_LETTER = {name: letter for letters in (STATES, RULES, TIMES) for letter, name in letters.items()}


def _relevant(case: dict[str, str]) -> bool:
    """The case differs from every other one in something its walk can read (the grid without repetitions)."""
    pref = case["pref"]
    own = pref in ("auto", "subscription")
    used = [name for name in ("subscription", "operator") if case[name] == "used_up"]
    return (
        (own or (case["subscription"], case["operator"], case["duplicate"]) == ("missing", "missing", "0"))
        and (pref in ("auto", "api_key") or case["api_key"] == "missing")
        and (pref in ("auto", "platform") or case["platform"] == "missing")
        and (pref != "other" or case["serves"] == "all")
        and (len(used) == 2 or case["times"] == "own")  # the times differ only for two used-up accesses
        and (case["subscription"] != "missing" or case["duplicate"] == "0")
        and (own or (case["crossing"], case["otp"]) == ("no", "1"))
    )


def text_of(case: dict[str, str]) -> str:
    """The short text of a case (module docstring)."""
    states = "".join(_LETTER[case[name]] for name in ("subscription", "api_key", "operator", "platform"))
    rules = _LETTER[case["crossing"]] + case["otp"] + case["duplicate"]
    return f"{case['pref']}:{states}:{rules}:{case['serves']}:{_LETTER[case['times']]}{case['hosted']}"


def read(text: str) -> dict[str, str]:
    """The fields of a case text."""
    pref, states, rules, serves, last = text.split(":")
    found = dict(
        zip(("subscription", "api_key", "operator", "platform"), (STATES[letter] for letter in states), strict=True)
    )
    return {
        "pref": pref,
        **found,
        "crossing": RULES[rules[0]],
        "otp": rules[1],
        "duplicate": rules[2],
        "serves": serves,
        "times": TIMES[last[0]],
        "hosted": last[1],
    }


def cases() -> list[str]:
    """Every case of the grid, as its text (module docstring)."""
    found: list[str] = []
    grid = product(
        ("auto", "subscription", "api_key", "platform", "other"),
        ("missing", "unusable", "free", "used_up", "refused"),
        ("missing", "unusable", "free"),
        ("missing", "free", "used_up"),
        ("missing", "free", "used_up"),
        SETTINGS,
        ("0", "1"),
        ("0", "1"),
        tuple(SERVED),
        tuple(OWN_AT),
    )
    for values in grid:
        case = dict(zip(FIELDS, values, strict=True))
        if _relevant(case):
            found.append(text_of({**case, "hosted": "0"}))
    # the hosted orchestrator: only the pool of its owner's organization and the catalog count
    for state, serves in product(("missing", "free", "used_up"), tuple(SERVED)):
        found.append(f"auto:ff{_LETTER[state]}f:n10:{serves}:o1")
    return found


def answer_of(walked: str, orders: list[str]) -> str:
    """The text of an answer (module docstring)."""
    return f"{walked} -> {orders[0] if len(set(orders)) == 1 else '/'.join(orders)}"


# --- the former runner walk (only with the base commit's sources on the path) ---


def _base(name: str) -> Any:
    """A module of the runner as the base commit has it, loaded by name: the names this generator uses of it are
    gone on this branch, so they are not imported where the type check of this branch reads them."""
    return import_module(f"agent_runner.{name}")


def _catalog(serves: str) -> Any:
    catalog = _base("model.catalog")
    kinds = SERVED[serves]
    info = catalog.ModelInfo(context_window=200_000, max_output=32_000)
    access = {
        kind: catalog.AccessPolicy(
            default=DEFAULT if kind == "platform" else None,
            allowed=(*((DEFAULT,) if kind == "platform" else ()), *((MODEL,) if kind in kinds else ())),
        )
        for kind in ("subscription", "api_key", "platform")
    }
    return catalog.Catalog(access=access, models={MODEL: info, DEFAULT: info})


def _state(case: dict[str, str], credit_exhausted: bool) -> dict[str, Any]:
    """The device state the walk reads its settings from."""
    entry = {
        "session_id": SESSION,
        "fallback": {"own_to_dfx": case["crossing"] == "setting", "operator_to_platform": case["otp"] == "1"},
        "model_consent": case["crossing"] == "consent",
    }
    state: dict[str, Any] = {
        "sessions": [entry],
        "model_fallback": {"api": 1},
        "subscriptions": {"duplicates": [OWNER] if case["duplicate"] == "1" else []},
    }
    if credit_exhausted:
        state["billing"] = {"api": 1, "active": True, "orgs": {ORG: {"exhausted": True}}}
    return state


def stubbed(case: dict[str, str]) -> None:
    """Replace what the base's walk reads from the device with the facts of `case` (module docstring)."""
    access, hosted = _base("model.access"), _base("model.hosted")
    limits, operator = _base("model.limits"), _base("model.operator")
    own_at = float(OWN_AT[case["times"]])
    kinds = {"claude_subscription": case["subscription"], "anthropic_api_key": case["api_key"]}
    identity = (1, 2, 3, 4)

    async def owner_status(_env: Any, _owner: str, credential_kind: str) -> Any:
        state = kinds[credential_kind]
        # a record its provider refused still opens: the device holds its secret
        return ("secret", 1) if state in ("free", "used_up", "refused") else state

    class Known:
        def wall(self) -> float:
            return 0.0

        def recheck(self, _key: str, _now: float) -> float:
            return float(RECHECK_AT)

        def active(self, key: str) -> Any:
            # an own subscription its provider refused has no row here: the base blocked token files only
            if key.startswith(limits.OWN) and case["subscription"] == "used_up":
                return SimpleNamespace(until=own_at)
            if key.startswith(limits.DFX_KEY) and case["platform"] == "used_up":
                return SimpleNamespace(until=float(PLATFORM_AT))
            return None

        def week_until(self, _key: str, _model: str | None) -> None:
            return None

    async def known(_env: Any) -> Known:
        return Known()

    async def peek(_context: Any, _org: str, _model: Any = None, _week: Any = None) -> str | None:
        return "a" if case["operator"] == "free" else None

    async def pick(_context: Any, _org: str, _model: Any = None, _week: Any = None) -> Any:
        return ("a", "token", identity) if case["operator"] == "free" else None

    def used_up(_context: Any, _org: str, _model: Any = None, _week: Any = None) -> list[tuple[float, str]]:
        return [(float(POOL_AT), "a")] if case["operator"] == "used_up" else []

    async def bind(*_args: Any) -> None:
        return None

    async def pool_org(_env: Any, _desired: Any) -> str | None:
        return POOL_ORG if case["hosted"] == "1" else None

    async def platform_body(*_args: Any) -> tuple[dict[str, Any], None]:
        return {}, None

    access.owner_status = owner_status
    access._limits = known
    access.platform_body = platform_body
    operator.peek, operator.pick, operator.used_up, operator.bind = peek, pick, used_up, bind
    operator.held = lambda *_args: ("token", identity)
    operator.pool_for = lambda _context: SimpleNamespace(current=lambda _name: ("token", identity))
    hosted.pool_org = pool_org


def _env(case: dict[str, str], credit_exhausted: bool) -> Any:
    selection = _base("model.selection")
    return SimpleNamespace(
        context=None,
        desired=_state(case, credit_exhausted),
        catalog=_catalog(case["serves"]),
        strategies=selection.BUILTIN,
        device_kind="org" if case["platform"] == "used_up" else "platform",
        device_id="device",
        platform_key=lambda _org: None if case["platform"] == "missing" else "key",
        wall=lambda: 0.0,
        log=lambda _text: None,
    )


def _desired(case: dict[str, str], depth: int) -> Any:
    required = case["serves"] != "all"
    return _base("sessions.desired").Desired(
        session_id=SESSION,
        task_id=TASK,
        org_id=ORG,
        wg_id="01930002-0000-7000-8000-000000000001",
        state="working",
        parent_session_id=None,
        depth=depth,
        owner_id=OWNER,
        model_access_pref=case["pref"],
        model_id_pref=MODEL if required else None,
        model_required=required,
    )


async def _walked(case: dict[str, str]) -> str:
    """What the base's probing walk found, as the text of an answer."""
    access = _base("model.access")
    try:
        found = await access.walk(_env(case, False), _desired(case, 0), probe=True)
    except access.AccessRefused:
        return "refused"
    if found.found is not None:
        return f"found={found.found.label}"
    releases = [f"{int(when)}:{'-' if build is None else (await build()).label}" for when, build in found.releases]
    return f"releases={','.join(releases)};choice={int(found.choice)}"


async def _ordered(case: dict[str, str], depth: int, credit_exhausted: bool) -> str:
    """What the base's `resolve` gives a start, as the text of an answer."""
    access = _base("model.access")
    try:
        found = await access.resolve(_env(case, credit_exhausted), _desired(case, depth))
    except access.AccessRefused as exc:
        return f"!{exc.reason}"
    if found.wait is None:
        return str(found.label)
    return f"{found.label}@{int(found.wait.until)}+{int(found.wait.choice)}"


async def former(text: str) -> str:
    """The answer of the former runner walk for one case."""
    case = read(text)
    stubbed(case)
    orders = [await _ordered(case, depth, exhausted) for depth, exhausted in SITUATIONS]
    return answer_of(await _walked(case), orders)


def main() -> None:
    access = _base("model.access")
    if not hasattr(access, "walk") or not hasattr(access, "resolve"):
        raise SystemExit(f"run this with the sources of the base commit {BASE_COMMIT} on PYTHONPATH (module docstring)")

    async def run() -> dict[str, list[str]]:
        answers: dict[str, list[str]] = {}
        for text in cases():
            answers.setdefault(await former(text), []).append(text)
        return dict(sorted(answers.items()))

    document = {"base_commit": BASE_COMMIT, "generator": GENERATOR, "answers": asyncio.run(run())}
    json.dump(document, sys.stdout, indent=1)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
