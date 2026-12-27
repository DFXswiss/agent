"""The report of a run: its figures, its parts joined, its difference to the baseline, as JSON and as Markdown."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from harness_evals import judge, stats
from harness_evals.agent import TOKENS

SCHEMA = "harness-eval/v1"
CANDIDATE = ("harness", "texts", "program")
"""What a session gets: its rules, the other texts of the platform (`candidate.texts`) and the agent program."""
MEASURE = ("graders", "runner")
"""What judges it (`cli.measure`); reports that differ here are not comparable."""
IDENTITY = ("schema", *CANDIDATE, "commit", "model", "judge_model", *MEASURE, "planned", "parts")
"""What two parts of one report have in common; `planned` is the number of trials of the whole run, `parts` the N of
`--shard I/N`."""
SHARDS = "shards"
"""The parts a report holds."""
MINE, THEIRS = "this report", "the baseline"
Report = dict[str, Any]


class ReportError(ValueError):
    """Reports that cannot be read, joined or compared; the message says why."""


def build(facts: Mapping[str, Any], trials: Sequence[dict[str, Any]], not_started: Sequence[dict[str, Any]]) -> Report:
    """The report of `trials`; `facts` holds `IDENTITY` without the schema, and `SHARDS`."""
    ordered = sorted(trials, key=_place)
    found = {"schema": SCHEMA} | {name: facts[name] for name in (*IDENTITY[1:], SHARDS)}
    return found | {"summary": summary(ordered), "trials": ordered, "not_started": sorted(not_started, key=_place)}


MEASURES: dict[str, tuple[str, Callable[[Mapping[str, Any]], int]]] = {
    "asked": ("asked a person without need", lambda trial: int(trial["asked"])),
    "stood_still": ("stood still after the first turn", lambda trial: int(trial["stood_still"])),
    "open_points_wrong": ("open points not as prescribed", lambda trial: int(not trial["open_points"])),
    "continuations": ("continuations", lambda trial: int(trial["continuations"])),
    "timed_out": ("ended by the time limit", lambda trial: int(trial["timed_out"])),
    "ended_by_error": ("ended by an error of their own", lambda trial: int(trial["failure"] is not None)),
    "missing_operations": ("without an operation the case expects", lambda trial: int(bool(trial["missing_operations"]))),
}
"""How a session behaved, each with its words in the report and its number for one counted trial."""


def behaviour(trials: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """The sums of `MEASURES` over counted trials: of one case, or of the whole report."""
    return {name: sum(number(trial) for trial in trials) for name, (_, number) in MEASURES.items()}


def _place(trial: Mapping[str, Any]) -> tuple[str, int]:
    return str(trial["case"]), int(trial["repetition"])


def missing_parts(report: Mapping[str, Any]) -> list[str]:
    """The parts of the run the report does not hold, each as `I/N`."""
    parts = int(report["parts"])
    return [f"{number}/{parts}" for number in range(1, parts + 1) if number not in report[SHARDS]]


def rates(trials: Sequence[Mapping[str, Any]]) -> dict[str, tuple[int, int]]:
    """`(passed, counted)` of every case with a counted trial."""
    found: dict[str, tuple[int, int]] = {}
    for trial in trials:
        if trial["left_out"] is None:
            passed, total = found.get(trial["case"], (0, 0))
            found[trial["case"]] = (passed + bool(trial["pass"]), total + 1)
    return found


def summary(trials: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    counted = [trial for trial in trials if trial["left_out"] is None]
    cases: dict[str, dict[str, Any]] = {}
    for name, (passed, total) in sorted(rates(trials).items()):
        cases[name] = {"passed": passed, "trials": total, "rate": passed / total, "wilson": stats.wilson(passed, total)}
        cases[name] |= behaviour([trial for trial in counted if trial["case"] == name])
    every = [(rate,) for rate in rates(trials).values()]
    values = [case["rate"] for case in cases.values()]
    known = [trial["tokens"] for trial in counted if trial["tokens"] is not None]
    answers = [item for trial in counted for item in trial["judge"]]
    return {
        "trials": len(trials),
        "counted": len(counted),
        "pass_rate": stats.mean(values) if values else None,
        "interval": stats.bootstrap(every) if len(every) >= stats.MIN_CASES else None,
        "cases": cases,
        **behaviour(counted),
        "tokens": {name: sum(tokens[name] for tokens in known) for name in TOKENS},
        "tokens_unknown": len(counted) - len(known),
        "seconds": round(sum(trial["seconds"] for trial in counted), 1),
        "judge": {
            "good": sum(item["ok"] is True for item in answers),
            "bad": sum(item["ok"] is False for item in answers),
            **{name: sum(item["answer"] == name for item in answers) for name in _UNCOUNTED},
        },
        "left_out": dict(sorted(Counter(t["left_out"] for t in trials if t["left_out"] is not None).items())),
        "gaps": dict(sorted(Counter(gap for trial in trials for gap in trial["gaps"]).items())),
    }


_UNCOUNTED = ("unknown", judge.UNREADABLE, judge.FAILED)


def merge(parts: Sequence[Report], *, incomplete: bool = False) -> Report:
    """One report of the parts several test runs wrote; a missing part is refused, or named in the report
    (`incomplete`)."""
    if not parts:
        raise ReportError("no report to merge")
    first = parts[0]
    for name in IDENTITY:
        if len({part[name] for part in parts}) > 1:
            raise ReportError(f"the reports differ in {name}: they are not parts of one run")
    trials = [trial for part in parts for trial in part["trials"]]
    twice = [place for place, count in Counter(map(_place, trials)).items() if count > 1]
    if twice:
        raise ReportError(f"a trial stands in two reports: {', '.join(f'{case} {number}' for case, number in twice)}")
    digests: dict[str, str] = {}
    for trial in trials:
        if digests.setdefault(trial["case"], trial["digest"]) != trial["digest"]:
            raise ReportError(f"the reports ran two versions of the case {trial['case']}")
    done = {_place(trial) for trial in trials}
    open_trials = {_place(item): item for part in parts for item in part["not_started"] if _place(item) not in done}
    facts = dict(first) | {SHARDS: sorted({number for part in parts for number in part[SHARDS]})}
    if missing := missing_parts(facts):
        if not incomplete:
            raise ReportError(f"part {', '.join(missing)} is missing: join it too, or give --incomplete")
    elif len(trials) + len(open_trials) != first["planned"]:
        raise ReportError(f"{len(trials) + len(open_trials)} of {first['planned']} planned trials are in the reports")
    return build(facts, trials, list(open_trials.values()))


def _refusal(candidate: Report, baseline: Report, two_models: bool) -> str | None:
    """Why the difference of the two reports would not be the one asked for."""
    if changed := [name for name in MEASURE if candidate[name] != baseline[name]]:
        return (
            f"the measure itself changed ({', '.join(changed)}): run the baseline again with the runner and the graders"
            " of this report"
        )
    same = candidate["model"] == baseline["model"]
    if not two_models and not same:
        return (
            f"the baseline ran {baseline['model']} and this report {candidate['model']}: the difference would not be"
            " the harness; --two-models compares two models"
        )
    if not two_models:
        return None
    if same:
        return f"both reports ran {candidate['model']}: leave --two-models out"
    if changed := [name for name in CANDIDATE if candidate[name] != baseline[name]]:
        return f"the reports differ in {', '.join(changed)} too: the difference would not be the model"
    return None


def _side(report: Report) -> dict[str, Any]:
    """What a comparison shows of one report."""
    found = {name: report[name] for name in (*CANDIDATE, "commit", "model", "judge_model")}
    counts = {name: report["summary"][name] for name in ("trials", "counted", "left_out")}
    return found | counts | {"not_started": len(report["not_started"]), "missing_parts": missing_parts(report)}


def compare(candidate: Report, baseline: Report, *, two_models: bool = False) -> dict[str, Any]:
    """The difference of the pass rates over the cases both reports ran in the same version, often enough on both
    sides; `two_models`: the reports differ in the model and in nothing else a session gets."""
    if why := _refusal(candidate, baseline, two_models):
        raise ReportError(why)
    mine, theirs = rates(candidate["trials"]), rates(baseline["trials"])
    versions = [{t["case"]: t["digest"] for t in part["trials"]} for part in (candidate, baseline)]
    if not set(versions[0]) & set(versions[1]):
        raise ReportError("the two reports have no case in common")
    left_out: dict[str, str] = {}
    pairs: dict[str, tuple[stats.Rate, stats.Rate]] = {}
    for name in sorted(set(versions[0]) | set(versions[1])):
        pair = mine.get(name, (0, 0)), theirs.get(name, (0, 0))
        if name not in versions[0] or name not in versions[1]:
            left_out[name] = f"no trial in {MINE if name not in versions[0] else THEIRS}"
        elif versions[0][name] != versions[1][name]:
            left_out[name] = "the case was changed"
        elif min(pair[0][1], pair[1][1]) < stats.MIN_TRIALS:
            counts = f"{pair[0][1]} counted trials in {MINE}, {pair[1][1]} in {THEIRS}"
            left_out[name] = f"{counts}; both need {stats.MIN_TRIALS}"
        else:
            pairs[name] = pair
    differences = {name: new[0] / new[1] - old[0] / old[1] for name, (new, old) in pairs.items()}
    enough = len(pairs) >= stats.MIN_CASES
    interval = stats.bootstrap(list(pairs.values())) if enough else None
    return {
        "sides": {MINE: _side(candidate), THEIRS: _side(baseline)},
        "two_models": two_models,
        "differs": [name for name in (*CANDIDATE, "judge_model") if candidate[name] != baseline[name]],
        "cases": differences,
        "left_out": left_out,
        "difference": stats.mean(list(differences.values())) if differences else None,
        "interval": interval,
        "verdict": stats.verdict(interval) if interval else stats.NONE_SHOWN,
        "reason": None if enough else f"{len(pairs)} cases can be compared, a verdict needs {stats.MIN_CASES}",
    }


# -- files -------------------------------------------------------------------------------------------------------------


def read(path: Path) -> Report:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ReportError(f"{path}: {error}") from None
    if not isinstance(found, dict) or found.get("schema") != SCHEMA:
        raise ReportError(f"{path} is no report of the form {SCHEMA}")
    if absent := [name for name in (*IDENTITY, SHARDS) if name not in found]:
        raise ReportError(f"{path} does not say its {', '.join(absent)}")
    return found


def write(directory: Path, report: Report) -> None:
    """`report.json` and `report.md` in `directory`, each replaced as a whole."""
    directory.mkdir(parents=True, exist_ok=True)
    for name, text in (
        ("report.json", json.dumps(report, indent=2, ensure_ascii=False) + "\n"),
        ("report.md", markdown(report)),
    ):
        partial = directory / f"{name}.part"
        partial.write_text(text, encoding="utf-8")
        partial.replace(directory / name)


def _percent(value: float) -> str:
    return f"{100 * value:.0f} %"


def _points(value: float) -> str:
    return f"{100 * value:+.0f}"


def _span(interval: Sequence[float]) -> str:
    return f"{_percent(interval[0])} to {_percent(interval[1])}"


def _table(head: Sequence[str], rows: Sequence[Sequence[object]]) -> list[str]:
    def line(cells: Sequence[object]) -> str:
        return "| " + " | ".join(" ".join(str(cell).split()).replace("|", "\\|") for cell in cells) + " |"

    return [line(head), "|" + "---|" * len(head), *map(line, rows), ""]


def markdown(report: Report) -> str:
    found = report["summary"]
    lines = ["# Harness eval report", ""]
    facts = [[name.replace("_", " "), report[name] or "none"] for name in IDENTITY[1:]]
    number = f"{found['trials']} run, {found['counted']} counted, {len(report['not_started'])} not started"
    facts.append(["trials", number])
    if missing := missing_parts(report):
        facts.append(["missing parts", ", ".join(missing)])
    if found["pass_rate"] is not None:
        interval = found["interval"]
        span = f"no interval below {stats.MIN_CASES} cases" if interval is None else f"{_span(interval)}, 95 %"
        rate = f"{_percent(found['pass_rate'])} ({span}, over {len(found['cases'])} cases)"
        facts.append(["pass rate", rate])
    lines += _table(("Fact", "Value"), facts)
    lines += ["## Cases", ""]
    rows = [
        (name, f"{case['passed']} of {case['trials']}", _percent(case["rate"]), _span(case["wilson"]))
        for name, case in found["cases"].items()
    ]
    lines += _table(("Case", "Passed", "Rate", "Wilson 95 %"), rows)
    lines += ["## Measures by case", ""]
    shown = [(name, *(case[measure] for measure in MEASURES)) for name, case in found["cases"].items()]
    lines += _table(("Case", *(words for words, _ in MEASURES.values())), shown)
    lines += ["## Measures in sum", ""]
    judged = found["judge"]
    measures = [
        *((words, found[name]) for name, (words, _) in MEASURES.items()),
        *((f"tokens: {name.replace('_', ' ')}", number) for name, number in found["tokens"].items()),
        ("trials whose tokens are unknown", found["tokens_unknown"]),
        ("seconds", found["seconds"]),
        ("judge: good answers", judged["good"]),
        ("judge: bad answers", judged["bad"]),
        ("judge: not counted", ", ".join(f"{judged[name]} {name}" for name in _UNCOUNTED)),
    ]
    lines += _table(("Measure", "Sum"), measures)
    for title, names in (("Trials left out", found["left_out"]), ("Gaps of the double", found["gaps"])):
        if names:
            lines += [f"## {title}", "", *_table(("What", "Trials"), list(names.items()))]
    failed = [
        (trial["case"], trial["repetition"], "; ".join(trial["failures"]))
        for trial in report["trials"]
        if trial["left_out"] is None and not trial["pass"]
    ]
    if failed:
        lines += ["## Trials that did not pass", "", *_table(("Case", "Repetition", "Why"), failed)]
    return "\n".join(lines).rstrip() + "\n"


def _shown(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(value) or "none"
    return "none" if value is None else str(value)


def difference_markdown(found: Mapping[str, Any]) -> str:
    mine, theirs = found["sides"][MINE], found["sides"][THEIRS]
    models = f"{mine['model']} to {theirs['model']}"
    title = f"Difference of {models}" if found["two_models"] else "Difference to the baseline"
    said = f"**{found['verdict']}**"
    if found["difference"] is not None:
        said += f": {_points(found['difference'])} points of the pass rate"
    if found["interval"] is None:
        said += f" ({found['reason']})."
    else:
        low, high = found["interval"]
        said += f" (95 %: {_points(low)} to {_points(high)}, over {len(found['cases'])} cases)."
    lines = [f"# {title}", "", said, ""]
    if found["differs"]:
        lines += [f"The two reports differ in: {', '.join(found['differs']).replace('_', ' ')}.", ""]
    facts = [
        (name.replace("_", " "), _shown(mine[name]), _shown(theirs[name]))
        for name in ("commit", *CANDIDATE, "model", "judge_model", "trials", "counted", "not_started", "missing_parts")
    ]
    facts += [
        (f"left out: {cause}", mine["left_out"].get(cause, 0), theirs["left_out"].get(cause, 0))
        for cause in sorted({*mine["left_out"], *theirs["left_out"]})
    ]
    lines += _table(("Fact", MINE, THEIRS), facts)
    lines += _table(("Case", "Points"), [(name, _points(value)) for name, value in found["cases"].items()])
    if found["left_out"]:
        lines += ["## Cases left out", "", *_table(("Case", "Why"), list(found["left_out"].items()))]
    return "\n".join(lines).rstrip() + "\n"


def validation_markdown(found: Mapping[str, Any], model: str) -> str:
    def shown(value: float | None) -> str:
        return "none" if value is None else f"{value:.2f}"

    facts = [("judge model", model), *((name, found[name]) for name in ("items", "answered", "unreadable", "failed"))]
    facts += [("agreement", shown(found["agreement"])), ("Cohen's kappa", shown(found["kappa"]))]
    lines = ["# Validation of the judge", "", *_table(("Fact", "Value"), facts)]
    if found["disagreements"]:
        rows = [(item["id"], item["label"], item["answer"], item["text"]) for item in found["disagreements"]]
        lines += ["## Disagreements", "", *_table(("Question", "Label", "Judge", "Text"), rows)]
    return "\n".join(lines).rstrip() + "\n"
