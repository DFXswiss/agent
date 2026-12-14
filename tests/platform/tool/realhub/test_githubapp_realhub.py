"""A GitHub App as the company account against the real hub (ADR-681): `github connect --org --app-id` reads the App
from the GitHub double, seals the body on the tool for the organization's devices and stores it with `app {app_id,
slug}` through the hub's own checks - refused while a device of the organization has not announced `github.app`,
then kept in `github_app`, named in the metadata `github accounts` reads, and removed by a later version without an
App (a reconnect through the device with a token)."""

from __future__ import annotations

import itertools
import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_doubles.github.server import GitHubDouble
from agent_platform.githubapp import API_ENV
from tests.platform.runner.credentials.kit import github_port
from tests.platform.tool.test_githubapp import APP_ID, BOT, BOT_ID, SLUG, generate_keys, world

from .support import RealHub, online, pair, person, run_ok
from .test_identities_realhub import COMPANY, connect, device_reads

_PORTS = itertools.count(4)
FEATURES = ["github.identities", "github.enablement"]


@pytest.fixture
def github() -> Iterator[tuple[GitHubDouble, dict[str, Any]]]:
    keys = generate_keys()
    double = GitHubDouble(port=github_port(next(_PORTS)), clock=time.time, public_url=None).start()
    double.seed(world(keys["public"]))
    yield double, keys
    double.stop()


def test_a_github_app_as_company_account(
    real: RealHub, github: tuple[GitHubDouble, dict[str, Any]], tmp_path: Path
) -> None:
    double, keys = github
    key_file = tmp_path / "app.pem"
    key_file.write_text(keys["app"], encoding="ascii")
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    device, _seq = real.fleet.platform_device()
    real.fleet.platform.post({"type": "org_platform_access", "org": org, "granted": True})
    run_ok(ada.tool, "device", "assign", "--wg", wg)
    online(real, device)  # a connection goes to the device the hub prefers, an online one (#656)
    argv = ("github", "connect", "--org", org, "--app-id", str(APP_ID), "--private-key", str(key_file))
    env = {API_ENV: double.url}
    # an old runner never holds a record it cannot use
    real.fleet.execute("UPDATE hub.device SET features = %s WHERE id = %s", FEATURES, device.id)
    code, refused = ada.tool.run(*argv, env=env)
    assert (code, refused["hub_error"], refused["devices"]) == (1, "peer_outdated", [device.id])
    assert real.fleet.rows("SELECT count(*) FROM hub.credential") == [(0,)]
    real.fleet.execute("UPDATE hub.device SET features = %s WHERE id = %s", [*FEATURES, "github.app"], device.id)
    code, connected = ada.tool.run(*argv, env=env)
    assert code == 0, connected
    identity = connected["identity_id"]
    assert (connected["login"], connected["slug"], connected["app_id"], connected["version"]) == (BOT, SLUG, APP_ID, 1)
    assert "PRIVATE KEY" not in json.dumps(connected)
    # the hub keeps the public part only; the device opens the App form
    assert real.fleet.rows("SELECT identity_id::text, app_id, slug FROM hub.github_app") == [(identity, APP_ID, SLUG)]
    body = device_reads(real, device, org, identity, ada)
    assert isinstance(body, dict)
    shown = (body["source"], body["login"], body["user_id"], body["app"]["private_key"])
    assert shown == ("app", BOT, BOT_ID, keys["app"])
    (detail,) = real.fleet.rows("SELECT detail FROM hub.audit WHERE action = 'credential.put'")[0]
    assert (detail["app_id"], detail["app_slug"]) == (APP_ID, SLUG)
    # `github accounts` names the App and the workgroups it is enabled for
    run_ok(ada.tool, "github", "enable", "--identity", identity, "--wg", wg)
    (entry,) = run_ok(ada.tool, "github", "accounts")["identities"]
    assert (entry["kind"], entry["slug"], entry["app_id"], entry["wg_ids"]) == ("github_app", SLUG, APP_ID, [wg])
    # a reconnect with a token through the device: the App goes
    again = connect(real, ada, device, org, "--identity", identity)
    assert (again["identity_id"], again["version"]) == (identity, 2)
    assert device_reads(real, device, org, identity, ada) == COMPANY
    assert real.fleet.rows("SELECT count(*) FROM hub.github_app") == [(0,)]
    (entry,) = run_ok(ada.tool, "github", "accounts")["identities"]
    assert "kind" not in entry
