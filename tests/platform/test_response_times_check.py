"""`scripts/response_times_check.py` passes only when every route of the hub has a measurement at most 72 hours old,
names every measurement over 100 ms without judging it, and measures nothing."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "response_times_check.py"
NOW = datetime(2026, 12, 27, 12, tzinfo=UTC)
HEADER = "endpoint,duration_ms,measured_at"
A, B, WS = "GET /a", "PUT /b/{id}", "GET /ws"
FRESH = "2026-12-27T11:00:00.000Z"
LIMIT = "2026-12-24T12:00:00.000Z"
"""Exactly 72 hours before `NOW`."""
ROWS = (f"{A},3.0,{FRESH}", f"{B},100.0,{LIMIT}", f"{WS},5.0,{FRESH}")


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("response_times_check_under_test", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = load()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A checkout with three routes, one of them a WebSocket."""
    routes = tmp_path / check.times.ROUTES
    routes.mkdir(parents=True)
    listed = (("GET", "/a", "GET_a"), ("PUT", "/b/{id}", "PUT_b_id"), ("WEBSOCKET", "/ws", "WEBSOCKET_ws"))
    for method, path, name in listed:
        row = f"| {method} | `{path}` | anon | plain | not measured |"
        (routes / f"{name}.md").write_text(
            f"| Method | Path | Auth | Kind | State |\n|---|---|---|---|---|\n{row}\n", encoding="utf-8"
        )
    return tmp_path


def judged(root: Path, *rows: str, header: str = HEADER) -> int:
    path = root / "docs/platform/measurements/response-times.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join((header, *rows)) + "\n", encoding="utf-8")
    return int(check.main(["--root", str(root), "--json", str(root / "out.json")], NOW))


def out(root: Path) -> dict[str, object]:
    found: dict[str, object] = json.loads((root / "out.json").read_text(encoding="utf-8"))
    return found


def test_it_passes_with_every_route_measured_and_says_until_when(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A measurement of exactly 72 hours still counts: there is no margin."""
    assert judged(root, *ROWS) == 0
    first = capsys.readouterr().out.splitlines()[0]
    assert first == ("All 3 routes measured within 72 h; 0 over 100 ms; valid until 2026-12-27T12:00:00Z")
    assert out(root) == {
        "schema": "response-times-check/v1",
        "verdict": "passed",
        "message": first,
        "now": "2026-12-27T12:00:00.000Z",
        "max_age_hours": 72,
        "routes": 3,
        "oldest": LIMIT,
        "valid_until": "2026-12-27T12:00:00.000Z",
        "reasons": {},
        "over_budget": {},
        "rows_without_route": [],
    }


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        (None, "no_row"),
        (f"{B},0,0", "not_measured"),
        (f"{B},3.0,2026-12-24T11:59:59.999Z", "too_old"),
        (f"{B},3.0,2026-12-27T12:00:00.001Z", "future"),
        (f"{B},,", "unreadable"),
        (f"{B},3.0,0", "unreadable"),
        (f"{B},0,{FRESH}", "unreadable"),
        (f"{B},fast,{FRESH}", "unreadable"),
        (f"{B},3.0,yesterday", "unreadable"),
        (f"{B},3.0,0001-01-01T00:00:00+01:00", "unreadable"),
        (f"{B},3.0,{FRESH},more", "unreadable"),
        (f"{B},3.0,{FRESH}\n{B},3.0,{FRESH}", "unreadable"),
    ],
)
def test_each_reason_does_not_pass_and_names_the_route(
    root: Path, capsys: pytest.CaptureFixture[str], row: str | None, reason: str
) -> None:
    assert judged(root, ROWS[0], *([row] if row else []), ROWS[2]) == 1
    found = out(root)
    assert found["reasons"] == {reason: [B]}
    assert found["valid_until"] is None
    printed = capsys.readouterr().out
    assert printed.startswith(f"Response times: 1 {check.REASONS[reason][0]}; oldest ")
    assert f"## 1 {check.REASONS[reason][0]}\n\nWhat to do: {check.REASONS[reason][1]}.\n\n- `{B}`\n" in printed


def test_a_file_without_a_measurement_has_no_oldest_one(root: Path) -> None:
    assert judged(root, f"{A},0,0", f"{B},0,0", f"{WS},0,0") == 1
    assert out(root)["message"] == "Response times: 3 not measured; no measurement; 0 over 100 ms"


def test_a_duration_over_the_bound_is_named_and_does_not_decide(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert judged(root, f"{A},100.1,{FRESH}", *ROWS[1:]) == 0
    assert out(root)["over_budget"] == {A: "100.1"}
    printed = capsys.readouterr().out
    assert "; 1 over 100 ms; valid until " in printed.splitlines()[0]
    assert f"## 1 over 100 ms\n\nThey do not decide this check.\n\n- `{A}`: 100.1 ms\n" in printed


def test_a_duration_over_the_bound_is_named_beside_a_reason_as_well(root: Path) -> None:
    assert judged(root, f"{A},900.0,2026-12-01T00:00:00.000Z", *ROWS[1:]) == 1
    assert out(root)["reasons"] == {"too_old": [A]}
    assert out(root)["over_budget"] == {A: "900.0"}


def test_a_row_without_a_route_is_named_and_does_not_decide(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert judged(root, "POST (unmatched),900.0,2026-01-01T00:00:00.000Z", *ROWS) == 0
    assert out(root)["rows_without_route"] == ["POST (unmatched)"]
    assert (
        "## 1 rows without a route\n\nThey do not decide this check.\n\n- `POST (unmatched)`" in capsys.readouterr().out
    )


def test_blank_lines_between_the_rows_change_no_verdict(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert judged(root, *ROWS) == 0
    dense, text = out(root), capsys.readouterr().out
    assert judged(root, "\n\n".join(ROWS)) == 0
    assert (out(root), capsys.readouterr().out) == (dense, text)


def test_what_cannot_be_read_is_not_judged(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert judged(root, *ROWS, header="endpoint,ms,at") == 2
    assert out(root)["verdict"] == "error"
    assert judged(root, *ROWS, f'"{A}') == 2
    (root / check.times.ROUTES / "GET_c.md").write_text("no table\n", encoding="utf-8")
    assert judged(root, *ROWS) == 2
    (root / "docs/platform/measurements/response-times.csv").unlink()
    assert check.main(["--root", str(root)], NOW) == 2
    assert capsys.readouterr().out.splitlines()[-1].startswith("Not judged: ")
    assert not (root / "docs/platform/measurements/response-times.csv").exists()


def test_it_writes_no_file_without_the_option(root: Path) -> None:
    judged(root, *ROWS)
    (root / "out.json").unlink()
    assert check.main(["--root", str(root)], NOW) == 0
    assert not (root / "out.json").exists()


def test_the_message_fits_a_commit_status_with_every_reason() -> None:
    names = [f"GET /{number}" for number in range(999)]
    verdict = check.Verdict(NOW, 999, dict.fromkeys(check.REASONS, names), NOW, dict.fromkeys(names, "101.0"), [])
    assert len(check.message(verdict)) <= check.MESSAGE
    many = check.Verdict(NOW, 9999, dict.fromkeys(check.REASONS, names * 2), NOW, dict.fromkeys(names, "101.0"), [])
    assert len(check.message(many)) == check.MESSAGE


def test_a_verdict_that_cannot_be_written_is_not_judged(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    judged(root, *ROWS)
    capsys.readouterr()
    assert check.main(["--root", str(root), "--json", str(root / "gone" / "out.json")], NOW) == 2
    assert capsys.readouterr().out.startswith("Not judged: ")


def test_it_judges_a_commit_and_runs_nothing_of_it(
    root: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]
) -> None:
    judged(root, *ROWS)
    (root / "out.json").unlink()
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    for args in (("init", "-q"), ("add", "."), ("commit", "-q", "-m", "one")):
        subprocess.run(["git", "-C", str(root), *identity, *args], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "config", "uploadpack.allowFilter", "true"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "uploadpack.allowAnySHA1InWant", "true"], check=True)
    head = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    judged(root, f"{A},0,0")  # the checkout moved on; the commit counts
    capsys.readouterr()
    answer = tmp_path_factory.mktemp("answer") / "out.json"
    options = ["--url", root.as_uri(), "--json", str(answer)]
    assert check.main(["--commit", head, *options], NOW) == 0
    assert json.loads(answer.read_text("utf-8"))["routes"] == 3
    assert check.main(["--commit", "f" * 40, *options], NOW) == 2
    assert json.loads(answer.read_text("utf-8"))["verdict"] == "error"
    assert "Not judged: commit ffffffff could not be fetched" in capsys.readouterr().out
    assert check.main(["--commit", "develop", *options], NOW) == 2


def test_it_judges_the_repository_alone_without_the_project() -> None:
    """`python3 -I` from another directory: the file and the routes of the repository are readable, whatever their
    age; a file that is not complete never fails this test."""
    done = subprocess.run([sys.executable, "-I", str(SCRIPT)], cwd="/", capture_output=True, text=True, check=False)
    assert done.returncode in (0, 1), done.stdout + done.stderr
    assert "unreadable" not in done.stdout.splitlines()[0]
