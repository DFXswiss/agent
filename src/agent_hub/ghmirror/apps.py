"""Which App a check run is of, as the mirror judges it (ADR-2032, amendment of 2026-12-30).

GitHub names the App of a check run by its ID and its slug, on the run and on its check suite. The mirror asks here
whether what it was told names one App for certain, and nothing else does: every reader of GitHub's own lists keeps the
rule of `agent_hub.dfx_app.display`, so a commit the mirror leaves `unknown` is judged by those readers as before.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.dfx_app import display

ACTIONS = (15368, "github-actions")
"""The App of GitHub Actions."""
ID_END = 2**63
"""The first number no ID reaches (a bigint)."""
SLUG_BYTES = 100
"""The longest slug of an App the mirror reads, in UTF-8 bytes."""


def same_app(one: tuple[object, object], other: tuple[object, object]) -> bool | None:
    """Whether two pairs of an App's ID and slug, each part possibly missing, name the same App: True or False only
    where the parts both know say so, None where they contradict each other or none is known to both. Only None is a
    missing part; an ID 0, an empty slug or a value of another type is a part like any other and equals no App's. A
    caller takes None for whatever holds a head back, never for what lets it pass."""
    ids, slugs = (
        None if a is None or b is None else type(a) is type(b) and a == b for a, b in zip(one, other, strict=True)
    )
    if ids is None or slugs is None:
        return slugs if ids is None else ids
    return ids if ids == slugs else None


def shown(app_id: object, app_slug: object, name: object) -> bool:
    """Whether a check run is a display of the hub (`display.shown`) by all that is known of its App; one whose ID and
    slug contradict each other is none."""
    return display.shown(app_id, app_slug, name) and same_app(display.app(), (app_id, app_slug)) is True


def contested(run: Mapping[str, Any]) -> bool:
    """Whether what the check run of a delivery says about its App, on itself and on its check suite, cannot be true: a
    part is there and unreadable (an ID 0, an empty slug, another type), two parts differ, or an ID and a slug are not
    both of an App the hub knows. A part that is not there (absent or null) says nothing."""
    ids: set[int] = set()
    slugs: set[str] = set()
    suite = run.get("check_suite")
    for found in (run.get("app"), suite.get("app") if isinstance(suite, Mapping) else suite):
        if found is None:
            continue
        if not isinstance(found, Mapping):
            return True
        app_id, slug = found.get("id"), found.get("slug")
        if app_id is not None:
            if type(app_id) is not int or not 0 < app_id < ID_END:
                return True
            ids.add(app_id)
        if slug is not None:
            if not isinstance(slug, str) or not 0 < len(slug.encode("utf-8", "surrogatepass")) <= SLUG_BYTES:
                return True
            slugs.add(slug)
    if len(ids) > 1 or len(slugs) > 1:
        return True
    return bool(ids and slugs) and any((one in ids) is not (name in slugs) for one, name in (display.app(), ACTIONS))
