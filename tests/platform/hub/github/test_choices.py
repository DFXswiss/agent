"""U-HUB-github (ADR-078 section 3, ADR-113, E-58): `GET /v1/me/github-identities` serves per workgroup the records a
task there may choose and the one "Automatic" acts with (`choices`), so neither the web client nor the agent tool
computes them. The answer of the scene below is the committed fixture
`contracts/fixtures/api/github-identities-list.response/valid/choices.json` (with fixed names for the IDs), which the
web client's tests render and the agent tool's tests print."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from tests.platform.hub.github.support import Studio

FIXTURE = (
    Path(__file__).resolve().parents[4] / "contracts/fixtures/api/github-identities-list.response/valid/choices.json"
)


def _choices(studio: Studio) -> dict[str, Any]:
    listed = studio.scene.writer.browser.get("/v1/me/github-identities").json()["choices"]
    return {item["wg_id"]: item for item in listed}


def _default_wg(studio: Studio) -> str:
    return str(studio.rows("SELECT default_wg FROM hub.org WHERE id = %s", studio.org)[0][0])


def produce(path: Path, answer: object) -> None:
    """With `AGENT_WRITE_FIXTURES=1` the test writes the fixture it compares with (after a change of the answer)."""
    if os.environ.get("AGENT_WRITE_FIXTURES") == "1":
        path.write_text(json.dumps(answer, indent=2) + "\n")


def named(answer: object, names: dict[str, str]) -> object:
    """The answer with every ID of `names` replaced by its fixed name."""
    text = json.dumps(answer)
    for real, name in names.items():
        text = text.replace(real, name)
    return json.loads(text)


def test_the_hub_serves_the_choice_of_each_workgroup(studio: Studio) -> None:
    """The writer's own record and the company record enabled for the workgroup, the workgroup's default as
    "Automatic"; the answer is the shared fixture."""
    scene = studio.scene
    studio.announce()
    own = studio.created(scene.writer)["header"]["id"]
    company = studio.created_company()["header"]["id"]
    assert studio.enable(company).status_code == 200
    assert (
        scene.writer.browser.put(f"/v1/github-defaults/wg/{scene.wg}", json={"identity_id": company}).status_code == 200
    )
    answer = scene.writer.browser.get("/v1/me/github-identities").json()
    names = {
        own: "01930050-0000-7000-8000-000000000050",
        company: "01930051-0000-7000-8000-000000000051",
        scene.writer.id: "0193000a-0000-7000-8000-00000000000a",
        studio.org: "01930001-0000-7000-8000-000000000001",
        scene.wg: "01930002-0000-7000-8000-000000000002",
        _default_wg(studio): "01930003-0000-7000-8000-000000000003",
    }
    produce(FIXTURE, named(answer, names))
    assert named(answer, names) == json.loads(FIXTURE.read_text())
    choices = _choices(studio)
    # a task of another owner offers the company record alone (ADR-628: never the caller's own record)
    assert choices[scene.wg] == {
        "wg_id": scene.wg,
        "usable": [own, company],
        "usable_others": [company],
        "automatic": company,
    }
    # a workgroup the company record is not enabled for offers the own record only, "Automatic" is the own account
    assert choices[_default_wg(studio)] == {
        "wg_id": _default_wg(studio),
        "usable": [own],
        "usable_others": [],
        "automatic": None,
    }


def test_automatic_falls_back_to_the_organization_default(studio: Studio) -> None:
    scene = studio.scene
    studio.announce()
    company = studio.created_company()["header"]["id"]
    assert studio.enable(company).status_code == 200
    put = scene.admin.browser.put(f"/v1/github-defaults/org/{studio.org}", json={"identity_id": company})
    assert put.status_code == 200
    choices = _choices(studio)
    assert choices[scene.wg] == {
        "wg_id": scene.wg,
        "usable": [company],
        "usable_others": [company],
        "automatic": company,
    }
    # the organization's default acts only where it is enabled
    assert choices[_default_wg(studio)] == {
        "wg_id": _default_wg(studio),
        "usable": [],
        "usable_others": [],
        "automatic": None,
    }


def test_a_private_organization_offers_the_own_records_only(studio: Studio) -> None:
    scene = studio.scene
    studio.announce()
    own = studio.created(scene.writer)["header"]["id"]
    company = studio.created_company()["header"]["id"]
    assert studio.enable(company).status_code == 200
    assert (
        scene.writer.browser.put(f"/v1/github-defaults/wg/{scene.wg}", json={"identity_id": company}).status_code == 200
    )
    studio.execute("UPDATE hub.org SET private = true WHERE id = %s", studio.org)
    assert _choices(studio)[scene.wg] == {"wg_id": scene.wg, "usable": [own], "usable_others": [], "automatic": None}
    # a person outside the organization lists no workgroup of it
    listed = scene.stranger.browser.get("/v1/me/github-identities").json()["choices"]
    assert not {item["wg_id"] for item in listed} & {scene.wg, _default_wg(studio)}
