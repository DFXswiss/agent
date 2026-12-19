"""The PostgreSQL step of the work image (images/workvm/provision.sh, images/README.md "CI toolchains").

It must never remove a cluster or its data: it fails closed before the install when the build VM holds any PostgreSQL
configuration or data, tells postgresql-common not to create a cluster before the package arrives, and fails when a
cluster exists afterwards all the same. A clean second run passes again. The block runs here in isolation: its
constant lines name directories of the test, and fake `apt-get`, `pg_lsclusters`, `pg_dropcluster` and `systemctl`
record what they were asked."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PROVISION = ROOT / "images" / "workvm" / "provision.sh"
CONSTANTS = {
    "PG_CONF_DIR": "/etc/postgresql-common/createcluster.d",
    "PG_ETC_ROOT": "/etc/postgresql",
    "PG_DATA_ROOT": "/var/lib/postgresql",
    "PG_LIB_ROOT": "/usr/lib/postgresql",
}


def block() -> str:
    text = PROVISION.read_text(encoding="utf-8")
    found = re.search(r"^# BEGIN postgresql.*?\n(.*?)^# END postgresql$", text, re.MULTILINE | re.DOTALL)
    assert found is not None
    return found.group(1)


class Vm:
    """A build VM in a directory: the PostgreSQL places, the fakes and their record."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls = root / "calls"
        self.clusters = root / "clusters"  # the lines pg_lsclusters -h prints
        self.bin = root / "bin"
        self.bin.mkdir()
        self.paths = {name: root / value.lstrip("/") for name, value in CONSTANTS.items()}
        (root / "versions.json").write_text(json.dumps({"postgresql": "16"}), encoding="utf-8")
        self.clusters.write_text("", encoding="utf-8")
        lib = self.paths["PG_LIB_ROOT"]
        conf = self.paths["PG_CONF_DIR"]
        fakes = {
            # The package: it checks that the setting came first, then installs the binaries; with AUTOCREATE it
            # creates a cluster all the same (a postgresql-common that ignores the setting).
            "apt-get": f'echo "apt-get $*" >>{self.calls}\n'
            f'grep -qx "create_main_cluster = false" {conf}/90-workvm.conf || exit 70\n'
            f"mkdir -p {lib}/16/bin\nfor t in initdb postgres pg_ctl; do printf '#!/bin/sh\\n' >{lib}/16/bin/$t; "
            f"chmod +x {lib}/16/bin/$t; done\n"
            f'if [ -n "${{AUTOCREATE:-}}" ]; then echo "16 main 5432 online postgres" >{self.clusters}; fi\n',
            "pg_lsclusters": f"cat {self.clusters}\n",
            "pg_dropcluster": f'echo "pg_dropcluster $*" >>{self.calls}\n',
            "systemctl": f'echo "systemctl $*" >>{self.calls}\n',
        }
        for name, body in fakes.items():
            path = self.bin / name
            path.write_text(f"#!/bin/sh\n{body}", encoding="utf-8")
            path.chmod(0o755)

    def script(self) -> Path:
        text = block()
        for name, value in CONSTANTS.items():
            line = f"{name}={value}"
            assert text.count(f"{line}\n") == 1
            text = text.replace(f"{line}\n", f"{name}={self.paths[name]}\n")
        helpers = (
            "set -euo pipefail\n"
            'log() { echo "workvm-image: $*"; }\n'
            'die() { echo "workvm-image: $*" >&2; exit 1; }\n'
            f"version() {{ python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "
            f'{self.root}/versions.json "$1"; }}\n'
        )
        path = self.root / "postgresql.sh"
        path.write_text(helpers + text, encoding="utf-8")
        return path

    def run(self, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(self.script())],
            env={"PATH": f"{self.bin}:/usr/bin:/bin", **env},
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    def recorded(self) -> list[str]:
        return self.calls.read_text(encoding="utf-8").splitlines() if self.calls.exists() else []

    def tree(self) -> list[str]:
        places = ("etc", "var", "usr")
        return sorted(
            str(p.relative_to(self.root)) for p in self.root.rglob("*") if p.relative_to(self.root).parts[0] in places
        )


@pytest.fixture
def vm(tmp_path: Path) -> Vm:
    return Vm(tmp_path)


def test_every_place_that_names_the_major_follows_the_pin() -> None:
    """The smoke test and scripts/agent_ci_check.py name the major literally; a changed pin must change them too."""
    import ast

    from agent_runner.workvm import image

    pin = json.loads((ROOT / "images" / "versions.json").read_text(encoding="utf-8"))["postgresql"]
    assert f"/usr/lib/postgresql/{pin}/bin/initdb --version" in image.TOOLCHAINS_CHECK
    assert re.findall(r"/usr/lib/postgresql/(\d+)/", image.TOOLCHAINS_CHECK) == [pin, pin]
    tree = ast.parse((ROOT / "scripts" / "agent_ci_check.py").read_text(encoding="utf-8"))
    found = [
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == ["PG_VERSION"]
    ]
    assert found == [pin]


def test_the_block_never_drops_a_cluster() -> None:
    assert "pg_dropcluster" not in block()
    assert "rm " not in block()
    assert "pg_dropcluster" not in PROVISION.read_text(encoding="utf-8")


def test_a_clean_vm_installs_without_a_cluster_and_a_second_run_passes(vm: Vm) -> None:
    for _ in range(2):
        done = vm.run()
        assert done.returncode == 0, done.stderr
    calls = vm.recorded()
    assert [c for c in calls if c.startswith("apt-get")] == [
        "apt-get install -y -q --no-install-recommends postgresql-16 postgresql-contrib postgresql-common"
    ] * 2
    assert calls.count("systemctl disable --now postgresql.service") == 2
    assert not [c for c in calls if c.startswith("pg_dropcluster")]
    conf = vm.paths["PG_CONF_DIR"] / "90-workvm.conf"
    assert conf.read_text(encoding="utf-8") == "create_main_cluster = false\n"


@pytest.mark.parametrize(
    "existing",
    [
        "PG_DATA_ROOT/16/main/PG_VERSION",  # the data of a cluster
        "PG_ETC_ROOT/16/main/postgresql.conf",  # the configuration of a cluster
        "PG_DATA_ROOT/15/main/base/1/112",  # another major's data
    ],
)
def test_existing_data_or_configuration_fails_closed_before_the_install(vm: Vm, existing: str) -> None:
    name, _, rest = existing.partition("/")
    path = vm.paths[name] / rest
    path.parent.mkdir(parents=True)
    path.write_text("keep me\n", encoding="utf-8")
    before = vm.tree()
    done = vm.run()
    assert done.returncode == 1
    assert "refusing to touch it" in done.stderr
    assert vm.recorded() == []  # no apt-get, no drop, no systemctl
    assert vm.tree() == before
    assert path.read_text(encoding="utf-8") == "keep me\n"


def test_empty_version_directories_are_no_data(vm: Vm) -> None:
    (vm.paths["PG_DATA_ROOT"] / "16").mkdir(parents=True)
    (vm.paths["PG_ETC_ROOT"] / "16").mkdir(parents=True)
    done = vm.run()
    assert done.returncode == 0, done.stderr


def test_a_listed_cluster_fails_closed_and_is_not_dropped(vm: Vm) -> None:
    vm.clusters.write_text("16 main 5432 down postgres /var/lib/postgresql/16/main\n", encoding="utf-8")
    done = vm.run()
    assert done.returncode == 1
    assert "holds a PostgreSQL cluster" in done.stderr
    assert vm.recorded() == []


def test_a_cluster_the_package_creates_all_the_same_fails_the_build_and_stays(vm: Vm) -> None:
    done = vm.run(AUTOCREATE="1")
    assert done.returncode == 1
    assert "the package created a PostgreSQL cluster" in done.stderr
    calls = vm.recorded()
    assert not [c for c in calls if c.startswith(("pg_dropcluster", "systemctl"))]
    assert vm.clusters.read_text(encoding="utf-8").strip()  # nothing removed it
