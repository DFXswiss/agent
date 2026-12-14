"""CON-01 for the App form of the credential body `github` (ADR-681): every valid case fits the schema, every invalid
case - built (`app_form.INVALID`) or generated (`app_form.mutations`) - is refused, by the Python harness, the Ajv
harness (`contracts/tools/validate.mjs`) and the runner's `app.app_of` alike (`app_form.py`; the cases are built, see
there)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import app
from tests.platform.contracts.app_form import INVALID as BUILT
from tests.platform.contracts.app_form import REQUIRED, REQUIRED_APP, VALID, every_invalid
from tests.platform.contracts.harness import CONTRACTS, NPM_HINT, Contracts, load_json

SCHEMA = "credentials/github.json"
INVALID = every_invalid()
AJV = """
import { loadContracts } from %s;
const cases = JSON.parse(await new Promise((done) => {
  let text = "";
  process.stdin.on("data", (part) => (text += part)).on("end", () => done(text));
}));
const contracts = loadContracts();
const fits = {};
for (const [name, body] of Object.entries(cases)) fits[name] = contracts.validate(%s, body).length === 0;
console.log(JSON.stringify(fits));
"""


@pytest.mark.parametrize("name", sorted(VALID))
def test_a_valid_app_form_fits_and_is_an_app(contracts: Contracts, name: str) -> None:
    assert contracts.errors(SCHEMA, VALID[name]) == []
    assert app.app_of(VALID[name]) is not None


@pytest.mark.parametrize("name", sorted(INVALID))
def test_an_invalid_app_form_is_refused_by_the_schema_and_app_of(contracts: Contracts, name: str) -> None:
    assert contracts.errors(SCHEMA, INVALID[name]), name
    assert app.app_of(INVALID[name]) is None, name


def test_the_ajv_harness_agrees() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.fail("node is required for the contract harness (07-testing.md section 7 prerequisites)")
    if not (CONTRACTS / "node_modules" / "ajv").is_dir():
        pytest.fail(NPM_HINT)
    script = AJV % (json.dumps((CONTRACTS / "tools" / "validate.mjs").as_uri()), json.dumps(SCHEMA))
    cases = {**{f"valid:{k}": v for k, v in VALID.items()}, **{f"invalid:{k}": v for k, v in INVALID.items()}}
    done = subprocess.run(
        [node, "--input-type=module", "-e", script],
        input=json.dumps(cases),
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    fits = json.loads(done.stdout)
    assert fits == {name: name.startswith("valid:") for name in cases}


def test_without_the_npm_packages_the_ajv_check_names_the_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "CONTRACTS", tmp_path)
    with pytest.raises(pytest.fail.Exception) as failed:
        test_the_ajv_harness_agrees()
    assert str(failed.value) == NPM_HINT


def test_the_required_fields_are_the_schemas() -> None:
    form = load_json(CONTRACTS / SCHEMA)["$defs"]["app_form"]
    assert set(form["required"]) == set(REQUIRED)
    assert set(form["properties"]["app"]["required"]) == set(REQUIRED_APP)


def test_each_built_invalid_case_differs_from_a_valid_body_in_one_place() -> None:
    """Each built invalid case is the basic body with one change, so it is refused for that change alone."""
    basic = VALID["basic"]

    def changes(body: dict[str, Any]) -> int:
        nested = isinstance(body.get("app"), dict)
        top = {
            key
            for key in basic.keys() | body.keys()
            if not (key == "app" and nested) and basic.get(key) != body.get(key)
        }
        if not nested:
            return len(top)
        old, new = basic["app"], body["app"]
        return len(top) + len({key for key in old.keys() | new.keys() if old.get(key, "-") != new.get(key, "-")})

    assert {name: changes(body) for name, body in BUILT.items()} == dict.fromkeys(BUILT, 1)
