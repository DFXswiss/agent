"""HOT-60: a work image carries the state of its sources in its name, and an image of other sources is noticed.

The image of the work VMs in operation was the one of 2026-11-25 for every release after: the release built the golden
again, never the work image, and nothing said that it was outdated - HOT-45 never reached the VMs."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from agent_runner.doctor import checks
from agent_runner.workvm import image

REPO_IMAGES = Path(__file__).resolve().parents[4] / "images"


def tree(root: Path) -> Path:
    images = root / "images"
    (images / "workvm" / "files").mkdir(parents=True)
    (images / "provision").mkdir()
    (images / "workvm.yaml").write_text("vmType: vz\n", encoding="utf-8")
    (images / "workvm" / "provision.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    (images / "workvm" / "files" / "workvm-job").write_text("helper 1\n", encoding="utf-8")
    (images / "no-auto-updates-check.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    (images / "golden.yaml").write_text("vmType: vz\n", encoding="utf-8")
    (images / "provision" / "install.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    versions = {"node": "24.1.0", "node_tarball_url": "u", "node_tarball_sha256": "s", "claude_code": "2.1.330"}
    (images / "versions.json").write_text(json.dumps(versions), encoding="utf-8")
    return images


def test_the_tag_is_stable_and_follows_exactly_the_work_images_sources(tmp_path: Path) -> None:
    images = tree(tmp_path)
    tag = image.source_tag(images)
    assert re.fullmatch(r"[0-9a-f]{12}", tag)
    assert image.source_tag(images) == tag
    # what the golden alone is made of changes nothing: no work image build for a golden change
    (images / "golden.yaml").write_text("vmType: qemu\n", encoding="utf-8")
    (images / "provision" / "install.sh").write_text("#!/bin/bash\necho\n", encoding="utf-8")
    versions = json.loads((images / "versions.json").read_text(encoding="utf-8"))
    (images / "versions.json").write_text(json.dumps({**versions, "claude_code": "2.1.331"}), encoding="utf-8")
    (images / "workvm" / "x.pyc").write_bytes(b"cache")
    assert image.source_tag(images) == tag
    # every source of the work image changes it
    seen = {tag}
    changes: list[tuple[Path, str]] = [
        (images / "workvm" / "files" / "workvm-job", "helper 2\n"),
        (images / "workvm" / "files" / "workvm-jobs.slice", "[Slice]\n"),
        (images / "workvm.yaml", "vmType: vz\ncpus: 2\n"),
        (images / "no-auto-updates-check.sh", "#!/bin/bash\nexit 0\n"),
        (images / "versions.json", json.dumps({**versions, "node": "24.2.0"})),
        (images / "versions.json", json.dumps({**versions, "node": "24.2.0", "node24": "24.24.1"})),
        (
            images / "versions.json",
            json.dumps({**versions, "node": "24.2.0", "node24": "24.24.1", "node24_tarball_sha256": "t"}),
        ),
        (images / "workvm" / "files" / "workvm-node", "#!/bin/bash\n"),
    ]
    for path, content in changes:
        path.write_text(content, encoding="utf-8")
        found = image.source_tag(images)
        assert found not in seen
        seen.add(found)


@pytest.mark.parametrize(
    ("name", "tag"),
    [
        ("dfx-wimg-20261202-0123456789ab", "0123456789ab"),
        ("wimg-20261202-0123456789ab", "0123456789ab"),
        ("dfx-wimg-20261125-20f7d8", None),  # an image before HOT-60: a random suffix
        ("dfx-wimg-v1", None),  # a `--name` build
        ("dfx-wimg-20261202-0123456789AB", None),
    ],
)
def test_the_tag_is_read_back_from_the_name(name: str, tag: str | None) -> None:
    assert image.tag_of(name) == tag


@pytest.mark.parametrize(
    ("ready", "state"),
    [
        ("dfx-wimg-20261202-0123456789ab", image.CURRENT),
        ("dfx-wimg-20261202-ba9876543210", image.OUTDATED),
        ("dfx-wimg-20261125-20f7d8", image.OUTDATED),
        (None, image.MISSING),
    ],
)
def test_freshness(ready: str | None, state: str) -> None:
    assert image.freshness("0123456789ab", ready) == state


def test_the_repositorys_own_tree_has_a_tag_and_the_pins_its_provisioning_reads() -> None:
    assert image.own_tag(REPO_IMAGES / "workvm.yaml") == image.source_tag(REPO_IMAGES)
    provision = (REPO_IMAGES / "workvm" / "provision.sh").read_text(encoding="utf-8")
    assert set(re.findall(r"\$\(version ([a-z_0-9]+)\)", provision)) == set(image.SOURCE_PINS)
    assert image.own_tag(Path("/nonexistent/images/workvm.yaml")) is None


@pytest.mark.parametrize(
    ("slots", "tag", "ready", "expected"),
    [
        (0, "0123456789ab", None, ("ok", "off", None)),
        (4, None, "dfx-wimg-20261125-20f7d8", ("warn", "source_unreadable", None)),
        (4, "0123456789ab", None, ("warn", "no_image", "0123456789ab")),
        (
            4,
            "0123456789ab",
            "dfx-wimg-20261125-20f7d8",
            ("warn", "outdated", "dfx-wimg-20261125-20f7d8:source=0123456789ab"),
        ),
        (4, "0123456789ab", "dfx-wimg-20261202-0123456789ab", ("ok", "current", "dfx-wimg-20261202-0123456789ab")),
    ],
)
def test_doctor_names_an_outdated_work_image(
    slots: int, tag: str | None, ready: str | None, expected: tuple[str, str, str | None]
) -> None:
    found = checks.check_workvm_image(checks.StoreFacts(reachable=True, work_image=ready), slots, tag)
    assert (found.name, found.result, found.detail, found.value) == ("workvm_image", *expected)


@pytest.mark.parametrize("facts", [checks.StoreFacts(), checks.StoreFacts(exists=False)])
def test_doctor_does_not_guess_the_work_image_without_the_store(facts: checks.StoreFacts) -> None:
    """Review 2 of HOT-60: a store that cannot be read (or none yet) knows no image; that is `unknown`, not
    `no_image` with the remedy to build one."""
    found = checks.check_workvm_image(facts, 4, "0123456789ab")
    assert (found.name, found.result, found.detail, found.value) == ("workvm_image", "warn", "unknown", None)
