"""U-HUB-pulls-read: the `ci_counts` of a page of pull requests are decoded from their JSON texts in one `json.loads`
(`agent_hub.pulls.read._ci_counts`, ADR-1191), each row's own value, `null` for a row without them."""

from __future__ import annotations

from agent_hub.pulls import read


def _row(counts: str | None) -> list[object]:
    """A row of `PULL_COLUMNS` with the JSON text `counts` at the place of `ci_counts`."""
    found: list[object] = [None] * read.PULL_WIDTH
    found[24] = counts
    return found


def test_each_row_keeps_its_own_counts() -> None:
    """Fails when a row gets another row's counts, a row without counts gets a value, or the order changes."""
    rows = [_row('{"success": 3, "failure": 1}'), _row(None), _row("{}"), _row('{"pending": 2}')]
    assert read._ci_counts(rows) == [{"success": 3, "failure": 1}, None, {}, {"pending": 2}]
    assert read._ci_counts([]) == []
