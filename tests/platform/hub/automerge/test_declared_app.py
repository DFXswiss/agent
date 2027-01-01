"""The declared class `feature_off` of DFXswiss/app (`agent_hub.automerge.declared`, ADR-1276 addendum of 2026-12-21):
camelCase switches in one flat file per environment, read through `src/config/feature-flags.ts`. The fixtures are the
switch files and `feature-flags.ts` of DFXswiss/app `develop` at 4ac256830f95e962c20a5b1275412f60001080df, where
`walletExpertMode`, `walletAssetIcons` and `walletOnchainIcon` are on in `dev` and off in `stg` and `prd`. Every other
repository keeps the layout `features/v1` (`test_declared.py`); GitHub is an in-memory read."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agent_hub import repo_names
from agent_hub.automerge import declared
from agent_hub.automerge.declared import Changed
from agent_hub.automerge.rules.paths import ChangeClass
from agent_hub.pulls.github_app import GitHubAppError

APP = "DFXswiss/app"
HEAD = "a" * 40
BASE = "b" * 40
MERGE_BASE = "c" * 40
FIXTURES = Path(__file__).parent / "fixtures" / "app"
STG = (FIXTURES / "stg.json").read_text(encoding="utf-8")
PRD = (FIXTURES / "prd.json").read_text(encoding="utf-8")
NAMES = (FIXTURES / "feature-flags.ts.txt").read_text(encoding="utf-8")
CLASSES = {"tests": ChangeClass(("src/**/__tests__/**",))}
STG_PATH, PRD_PATH, NAMES_PATH = declared.APP_STG_PATH, declared.APP_PRD_PATH, declared.APP_NAMES_PATH
CODE = [Changed("src/components/wallet/expert.tsx"), Changed("src/__tests__/expert.test.tsx")]
SWITCH_FILES = [Changed(STG_PATH), Changed(PRD_PATH), Changed("src/config/features/dev.json")]
NEW_ENTRY = "  'walletNewView', // passkey wallet: the new view; off means the old one"


def feature(*names: str) -> str:
    return "<details>\n\n- Auto-merge class: `feature_off`\n" + "".join(f"- Feature flag: `{n}`\n" for n in names)


def edited(text: str, **values: bool | None) -> str:
    """The switch file with `values` set (None removes the switch), in the file's own form."""
    data = json.loads(text)
    for name, value in values.items():
        if value is None:
            data.pop(name, None)
        else:
            data[name] = value
    return json.dumps(data, indent=2) + "\n"


def with_entry(text: str, line: str = NEW_ENTRY) -> str:
    """`feature-flags.ts` with one more line at the end of `FEATURE_FLAG_NAMES`."""
    return text.replace("\n] as const;\n", f"\n{line}\n] as const;\n", 1)


class Read:
    """GitHub as `declared` reads it: files by path and ref, and the comparison of the base with the head."""

    def __init__(self, files: dict[tuple[str, str], Any] | None = None, compare: Any = None, repo: str = APP) -> None:
        self.files = files if files is not None else {(STG_PATH, HEAD): STG, (PRD_PATH, HEAD): PRD}
        self.compare = {"merge_base_commit": {"sha": MERGE_BASE}} if compare is None else compare
        self.repo = repo
        self.asked: list[tuple[str, str]] = []

    async def file(self, repo: str, path: str, ref: str) -> Any:
        assert repo == self.repo
        self.asked.append((path, ref))
        found = self.files.get((path, ref))
        if isinstance(found, Exception):
            raise found
        return found

    async def get(self, path: str, params: Any = None) -> Any:
        assert path == f"/repos/{self.repo}/compare/{BASE}...{HEAD}"
        if isinstance(self.compare, Exception):
            raise self.compare
        return self.compare


def base_files(**more: Any) -> dict[tuple[str, str], Any]:
    """The fixtures at the head and at the merge base, with `more` by `(path, ref)` over them."""
    files: dict[tuple[str, str], Any] = {
        (STG_PATH, HEAD): STG, (PRD_PATH, HEAD): PRD, (NAMES_PATH, HEAD): NAMES,
        (STG_PATH, MERGE_BASE): STG, (PRD_PATH, MERGE_BASE): PRD, (NAMES_PATH, MERGE_BASE): NAMES,
    }  # fmt: skip
    files.update(more.get("files", {}))
    return files


def check(
    read: Read,
    body: object,
    changed: list[Changed] | None,
    *,
    repo: str = APP,
    confirmed: tuple[str | None, str | None] | None = None,
    migration_files: object = False,
) -> tuple[str, str | None]:
    """The check of a head whose reviews confirm the declared class (`confirmed` None: the class of the text)."""
    found = declared.declaration(body, declared.layout_of(repo).name_re)
    name = found.name if isinstance(found, declared.Declaration) else None
    return asyncio.run(
        declared.check(
            read,
            repo,
            {"body": body, "base": {"sha": BASE}},
            HEAD,
            changed=changed,
            classes=CLASSES,
            migration_files=migration_files,
            confirmed=(name, name) if confirmed is None else confirmed,
        )
    )


# ---------------------------------------------------------------------------------------------- the layout


@pytest.mark.parametrize(
    ("repo", "layout"),
    [
        ("DFXswiss/app", declared.APP),
        ("dfxswiss/APP", declared.APP),  # a full name on GitHub has no case
        ("DFXswiss/agent", declared.FEATURES_V1),
        ("DFXswiss/packages", declared.FEATURES_V1),
        ("DFXswiss/app-fork", declared.FEATURES_V1),
        ("someone/app", declared.FEATURES_V1),
        ("o/r", declared.FEATURES_V1),
    ],
)
def test_the_layout_is_the_hubs_constant_by_repository(repo: str, layout: declared.Layout) -> None:
    assert declared.layout_of(repo) is layout


def test_the_layout_follows_a_renamed_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    renamed = repo_names.Former("dfxswiss/app", "dfxswiss/wallet", datetime(2027, 1, 1, tzinfo=UTC))
    monkeypatch.setattr(repo_names._Known, "rows", (renamed,))
    assert declared.layout_of("DFXswiss/Wallet") is declared.layout_of(APP) is declared.APP
    # a bug fix changes no switch file there, as before the rename
    read = Read(repo="DFXswiss/Wallet")
    changed = [*CODE, Changed(PRD_PATH)]
    assert check(read, "Auto-merge class: bugfix", CODE, repo="DFXswiss/Wallet") == ("bugfix", None)
    assert check(read, "Auto-merge class: bugfix", changed, repo="DFXswiss/Wallet") == ("none", "class_paths")


def test_the_real_switch_files_read() -> None:
    switches = declared.app_switches_of(STG, PRD)
    assert switches is not None
    assert len(switches) == 43
    for name in ("walletExpertMode", "walletAssetIcons", "walletOnchainIcon"):
        assert switches[name] == {"stg": False, "prd": False}
    assert switches["walletTradePages"] == {"stg": True, "prd": True}
    assert declared.names_outside(NAMES) is not None


@pytest.mark.parametrize(
    ("body", "repo", "found"),
    [
        (feature("walletExpertMode"), APP, declared.Declaration("feature_off", ("walletExpertMode",))),
        (feature("walletAssetIcons", "walletOnchainIcon"), APP,
         declared.Declaration("feature_off", ("walletAssetIcons", "walletOnchainIcon"))),
        (feature("wallet_expert_mode"), APP, "class_declaration"),  # snake_case is not the app's form
        (feature("WalletExpertMode"), APP, "class_declaration"),
        (feature("wallet-expert"), APP, "class_declaration"),
        (feature("x" * 65), APP, "class_declaration"),
        (feature("walletExpertMode"), "DFXswiss/agent", "class_declaration"),  # every other repository: unchanged
        (feature("new_view"), "DFXswiss/agent", declared.Declaration("feature_off", ("new_view",))),
    ],
)  # fmt: skip
def test_the_form_of_a_switch_name_follows_the_layout(body: str, repo: str, found: object) -> None:
    assert declared.declaration(body, declared.layout_of(repo).name_re) == found


def test_a_camelcase_switch_in_another_repository_stays_out_of_form() -> None:
    read = Read(repo="DFXswiss/agent")
    assert check(read, feature("walletExpertMode"), CODE, repo="DFXswiss/agent") == ("none", "class_declaration")
    assert read.asked == []


# ---------------------------------------------------------------------------------------------- switches that hold


@pytest.mark.parametrize("names", [("walletExpertMode",), ("walletAssetIcons", "walletOnchainIcon")])
def test_a_real_switch_off_on_staging_and_production(names: tuple[str, ...]) -> None:
    read = Read()
    assert check(read, feature(*names), CODE) == ("feature_off", None)
    assert read.asked == [(STG_PATH, HEAD), (PRD_PATH, HEAD)]  # unchanged files: no merge base read


def test_dev_only_switch_values_are_not_guarded() -> None:
    """Switching the feature on for `dev` (or `loc`, `test`) changes nothing on staging and production."""
    changed = [*CODE, Changed("src/config/features/dev.json"), Changed("src/config/features/loc.json")]
    assert check(Read(), feature("walletExpertMode"), changed) == ("feature_off", None)


def test_a_new_switch_off_on_staging_and_production() -> None:
    files = base_files(
        files={
            (STG_PATH, HEAD): edited(STG, walletNewView=False),
            (PRD_PATH, HEAD): edited(PRD, walletNewView=False),
            (NAMES_PATH, HEAD): with_entry(NAMES),
        }
    )
    read = Read(files)
    assert check(read, feature("walletNewView"), [*CODE, *SWITCH_FILES, Changed(NAMES_PATH)]) == ("feature_off", None)
    assert set(read.asked) == {(p, r) for p in (STG_PATH, PRD_PATH, NAMES_PATH) for r in (HEAD, MERGE_BASE)}


def test_a_removed_switch_that_was_off() -> None:
    names = "\n".join(line for line in NAMES.split("\n") if not line.startswith("  'walletOnchainIcon',"))
    assert names != NAMES
    files = base_files(
        files={
            (STG_PATH, HEAD): edited(STG, walletOnchainIcon=None),
            (PRD_PATH, HEAD): edited(PRD, walletOnchainIcon=None),
            (NAMES_PATH, HEAD): names,
        }
    )
    changed = [*CODE, *SWITCH_FILES, Changed(NAMES_PATH)]
    assert check(Read(files), feature("walletAssetIcons"), changed) == ("feature_off", None)


# ---------------------------------------------------------------------------------------------- switches that fail


@pytest.mark.parametrize(
    ("head", "reason"),
    [
        ((STG, edited(PRD, walletExpertMode=True)), "switch_on"),  # on in production
        ((edited(STG, walletExpertMode=True), PRD), "switch_on"),  # on in staging
    ],
)
def test_a_declared_switch_on_in_staging_or_production(head: tuple[str, str], reason: str) -> None:
    read = Read({(STG_PATH, HEAD): head[0], (PRD_PATH, HEAD): head[1]})
    assert check(read, feature("walletExpertMode"), CODE) == ("none", reason)


@pytest.mark.parametrize(
    "names",
    [("walletTradePages",), ("walletExpertMode", "walletTradePages"), ("serviceNotice",)],
)
def test_a_switch_that_is_on_in_production_is_no_feature_off(names: tuple[str, ...]) -> None:
    assert check(Read(), feature(*names), CODE) == ("none", "switch_on")


def test_an_unknown_switch_does_not_read() -> None:
    assert check(Read(), feature("walletNoSuchSwitch"), CODE) == ("none", "switch_unread")


@pytest.mark.parametrize(
    ("stg", "prd"),
    [
        # the pull request switches another switch on in production
        (STG, edited(PRD, walletAssetIcons=True)),
        # it switches another switch on in staging
        (edited(STG, walletOnchainIcon=True), PRD),
        # it switches a switch off in production (a change of production as well)
        (edited(STG, walletTradePages=False), edited(PRD, walletTradePages=False)),
        # a new switch that is on in staging
        (edited(STG, walletNewView=True), edited(PRD, walletNewView=False)),
        # a removed switch that was on in production
        (edited(STG, walletTradePages=None), edited(PRD, walletTradePages=None)),
    ],
)
def test_a_change_of_a_staging_or_production_value(stg: str, prd: str) -> None:
    files = base_files(files={(STG_PATH, HEAD): stg, (PRD_PATH, HEAD): prd})
    assert check(Read(files), feature("walletExpertMode"), [*CODE, *SWITCH_FILES]) == ("none", "switch_on")


@pytest.mark.parametrize(
    "stg",
    [
        None,  # the file is not there
        "{",
        "[]",
        "null",
        STG.replace('"walletExpertMode": false', '"walletExpertMode": 0'),
        STG.replace('"walletExpertMode": false', '"walletExpertMode": "false"'),
        STG.replace('"walletExpertMode": false', '"walletExpertMode": null'),
        STG.replace('"walletExpertMode": false', '"walletExpertMode": {"on": false}'),
        STG.replace('"walletExpertMode": false', '"walletExpertMode": false,\n  "walletExpertMode": false'),
        STG.replace('"walletExpertMode": false', '"walletExpertMode": false,\n  "wallet_expert_mode": false'),
        edited(STG, walletAssetIcons=None),  # staging and production name different switches
        edited(STG, walletOnlyInStaging=False),
    ],
)
def test_switch_files_out_of_form_do_not_read(stg: str | None) -> None:
    read = Read({(STG_PATH, HEAD): stg, (PRD_PATH, HEAD): PRD})
    assert check(read, feature("walletExpertMode"), CODE) == ("none", "switch_unread")


def test_a_repeated_key_with_another_value_is_ambiguous() -> None:
    prd = PRD.replace('"walletExpertMode": false', '"walletExpertMode": false,\n  "walletExpertMode": true')
    assert declared.app_flags_of(prd) is None
    assert check(Read({(STG_PATH, HEAD): STG, (PRD_PATH, HEAD): prd}), feature("walletExpertMode"), CODE) == (
        "none",
        "switch_unread",
    )


def test_a_switch_file_that_does_not_read_fails_closed() -> None:
    read = Read({(STG_PATH, HEAD): STG, (PRD_PATH, HEAD): GitHubAppError("unavailable", 502)})
    assert check(read, feature("walletExpertMode"), CODE) == ("none", "switch_unread")


@pytest.mark.parametrize("path", [STG_PATH, PRD_PATH])
def test_a_removed_or_renamed_switch_file_does_not_read(path: str) -> None:
    files = base_files(files={(path, HEAD): None})
    for changed in ([*CODE, Changed(path)], [*CODE, Changed("src/config/features/old.json", previous=path)]):
        assert check(Read(files), feature("walletExpertMode"), changed) == ("none", "switch_unread")


@pytest.mark.parametrize("compare", [GitHubAppError("unavailable", 502), {"merge_base_commit": None}, []])
def test_a_merge_base_that_does_not_read_fails_closed(compare: Any) -> None:
    read = Read(base_files(), compare)
    assert check(read, feature("walletExpertMode"), [*CODE, Changed(PRD_PATH)]) == ("none", "switch_unread")
    assert check(Read(base_files(), compare), feature("walletExpertMode"), [*CODE, Changed(NAMES_PATH)]) == (
        "none",
        "switch_unread",
    )


@pytest.mark.parametrize("path", [STG_PATH, PRD_PATH, NAMES_PATH])
def test_the_budget_is_raised(path: str) -> None:
    """A failure of the budget (`rules.read.HOLDING`) is never a failing value: the build of the facts stops."""
    files = base_files(files={(path, HEAD): GitHubAppError("rate_limited", 403)})
    with pytest.raises(GitHubAppError, match="rate_limited"):
        check(Read(files), feature("walletExpertMode"), [*CODE, Changed(NAMES_PATH)])


# ---------------------------------------------------------------------------------------------- feature-flags.ts


@pytest.mark.parametrize(
    "head",
    [
        # production loads the file of dev: every switch of dev goes on there without a change of prd.json
        NAMES.replace("prd: exactFeatureFlags(prd)", "prd: exactFeatureFlags(dev)"),
        # a build without an environment loads dev
        NAMES.replace("? 'loc' : 'prd'", "? 'loc' : 'dev'"),
        # a switch is set in code
        NAMES + "FeatureFlags.walletExpertMode = true;\n",
        # a line inside the list that is no entry
        with_entry(NAMES, "  ...(['walletExpertMode'] as const),"),
        with_entry(NAMES, "  'walletNewView', 'walletOther',"),
        with_entry(NAMES, "  'wallet_new_view',"),
        # a comment that a JavaScript line terminator ends early
        with_entry(NAMES, "  'walletNewView', // a\u2028export const X = 1;"),
        with_entry(NAMES, "  'walletNewView', // a\u2029export const X = 1;"),
        with_entry(NAMES, "  'walletNewView', // a\rexport const X = 1;"),
        with_entry(NAMES, "  'walletNewView', /* block */"),
        # the list is not there, or twice
        NAMES.replace("export const FEATURE_FLAG_NAMES = [", "export const FEATURE_FLAG_NAMES = ([", 1),
        NAMES.replace("] as const;", "];", 1),
        NAMES + "export const FEATURE_FLAG_NAMES = [\n] as const;\n",
        NAMES.replace("\n", "\r\n"),
    ],
)
def test_feature_flags_changed_outside_its_list_is_no_declared_class(head: str) -> None:
    files = base_files(files={(NAMES_PATH, HEAD): head})
    assert check(Read(files), feature("walletExpertMode"), [*CODE, Changed(NAMES_PATH)]) == ("none", "class_paths")


def test_feature_flags_with_a_new_entry_only() -> None:
    assert declared.names_reason(with_entry(NAMES), NAMES) is None
    assert declared.names_reason(NAMES, NAMES) is None


@pytest.mark.parametrize(("head", "base"), [(None, NAMES), (NAMES, None)])
def test_feature_flags_that_do_not_read(head: str | None, base: str | None) -> None:
    assert declared.names_reason(head, base) == "switch_unread"
    files = base_files(files={(NAMES_PATH, HEAD): head, (NAMES_PATH, MERGE_BASE): base})
    assert check(Read(files), feature("walletExpertMode"), [*CODE, Changed(NAMES_PATH)]) == ("none", "switch_unread")


def test_a_renamed_feature_flags_does_not_read() -> None:
    files = base_files(files={(NAMES_PATH, HEAD): None})
    changed = [*CODE, Changed("src/config/flags.ts", previous=NAMES_PATH)]
    assert check(Read(files), feature("walletExpertMode"), changed) == ("none", "switch_unread")


# ---------------------------------------------------------------------------------------------- paths and reviews


@pytest.mark.parametrize(
    "path",
    [
        "scripts/build.sh",
        "scripts/build-widget.sh",
        # the rest of the production build chain (`npm run build`, `react-app-rewired`, `config-overrides.js`)
        "scripts/generate-version.js",
        "scripts/wallet-html.js",
        "scripts/tailwind-postcss.js",
        "scripts/maplibre-url.js",
        "scripts/deploy-prd-by-hand.sh",
        "scripts/new/anything.js",
        "config-overrides.js",
        "tsconfig.json",
        "tsconfig.build.json",
        "postcss.config.js",
        "tailwind.config.js",
        "start-widget.js",
        "widget.html",
        ".npmrc",
        ".eslintrc.js",
        "babel.config.js",
        ".env.sample",
        ".env",
        ".env.production",
        "src/.env.staging",
        ".github/workflows/prd.yml",
        ".github/auto-merge.json",
        "package.json",
        "package-lock.json",
        "e2e-stack/images/frontend/Dockerfile",
    ],
)
def test_a_feature_may_not_touch_build_ci_or_dependencies(path: str) -> None:
    read = Read()
    assert check(read, feature("walletExpertMode"), [*CODE, Changed(path)]) == ("none", "class_paths")
    assert read.asked == []


SHADOWS = [
    # the production build resolves `./config/feature-flags` with .web.mjs, .mjs, .web.js, .js and .web.ts before .ts
    "src/config/feature-flags.js",
    "src/config/feature-flags.mjs",
    "src/config/feature-flags.web.js",
    "src/config/feature-flags.web.mjs",
    "src/config/feature-flags.web.ts",
    "src/config/feature-flags.tsx",
    "src/config/feature-flags.json",
    "src/config/feature-flags/index.ts",
    # below the switch files only their own .json files
    "src/config/features/prd.js",
    "src/config/features/prd.json.js",
    "src/config/features/stg.ts",
    "src/config/features/nested/prd.json",
    # the app is also built on file systems without case: a case variant is the same file there
    "src/config/features/Prd.json",
    "src/config/features/STG.json",
    "src/config/features/prd.JSON",
    "src/Config/features/prd.json",
    "src/config/Feature-Flags.js",
    "src/Config/feature-flags.js",
    "src/config/feature-flags.TS",
    "SRC/config/feature-flags.ts",
]


@pytest.mark.parametrize(
    "path",
    [
        "Scripts/build.sh",
        "SCRIPTS/generate-version.js",
        "src/.ENV.production",
        "Config-Overrides.JS",
        "e2e-stack/images/frontend/dockerfile",
        ".GitHub/workflows/prd.yml",
        "src/Package.json",
    ],
)
def test_the_build_chain_holds_without_case(path: str) -> None:
    assert check(Read(), feature("walletExpertMode"), [*CODE, Changed(path)]) == ("none", "class_paths")


@pytest.mark.parametrize("path", SHADOWS)
@pytest.mark.parametrize("body", [feature("walletExpertMode"), "<details>\n\nAuto-merge class: bugfix\n</details>"])
def test_a_file_the_build_resolves_in_place_of_the_switches(path: str, body: str) -> None:
    for changed in ([*CODE, Changed(path)], [*CODE, Changed(path, previous="src/components/other.ts")]):
        read = Read()
        assert check(read, body, changed) == ("none", "class_paths")
        assert read.asked == []


def test_a_new_json_switch_file_beside_the_others_is_no_shadow() -> None:
    """dev.json, loc.json, test.json or a new environment's file are not guarded and resolve no other import."""
    changed = [*CODE, Changed("src/config/features/test.json"), Changed("src/config/features/qa.json")]
    assert check(Read(), feature("walletExpertMode"), changed) == ("feature_off", None)


def test_shadow_paths_change_nothing_for_another_repository() -> None:
    read = Read(repo="DFXswiss/agent")
    changed = [*CODE, Changed("src/config/feature-flags.js"), Changed("src/config/features/Prd.json")]
    assert check(read, BUGFIX, changed, repo="DFXswiss/agent") == ("bugfix", None)


def test_a_file_moved_away_from_the_top_still_counts() -> None:
    changed = [*CODE, Changed("src/overrides.js", previous="config-overrides.js")]
    assert check(Read(), feature("walletExpertMode"), changed) == ("none", "class_paths")


def test_markdown_at_the_top_is_no_build_file() -> None:
    changed = [*CODE, Changed("README.md"), Changed("CONTRIBUTING.md")]
    assert check(Read(), feature("walletExpertMode"), changed) == ("feature_off", None)


def test_files_at_the_top_change_nothing_for_another_repository() -> None:
    read = Read(repo="DFXswiss/agent")
    changed = [*CODE, Changed("config-overrides.js"), Changed("tsconfig.json")]
    assert check(read, BUGFIX, changed, repo="DFXswiss/agent") == ("bugfix", None)


@pytest.mark.parametrize("path", ["config-overrides.js", "scripts/generate-version.js", "tsconfig.json"])
def test_an_app_bug_fix_changes_no_build_file(path: str) -> None:
    assert check(Read(), BUGFIX, [*CODE, Changed(path)]) == ("none", "class_paths")


@pytest.mark.parametrize("migration_files", [True, None])
def test_a_migration_or_an_unread_migration_fact_is_no_declared_class(migration_files: object) -> None:
    assert check(Read(), feature("walletExpertMode"), CODE, migration_files=migration_files) == ("none", "class_paths")


def test_a_cut_file_list_is_no_declared_class() -> None:
    assert check(Read(), feature("walletExpertMode"), None) == ("none", "class_paths")


@pytest.mark.parametrize(
    "confirmed",
    [(None, None), ("feature_off", None), (None, "feature_off"), ("feature_off", "bugfix"), ("bugfix", "bugfix")],
)
def test_both_reviews_of_the_head_confirm_the_class(confirmed: tuple[str | None, str | None]) -> None:
    assert check(Read(), feature("walletExpertMode"), CODE, confirmed=confirmed) == ("none", "class_unconfirmed")


def test_a_mechanical_failure_is_named_before_a_missing_confirmation() -> None:
    read = Read({(STG_PATH, HEAD): STG, (PRD_PATH, HEAD): edited(PRD, walletExpertMode=True)})
    assert check(read, feature("walletExpertMode"), CODE, confirmed=(None, None)) == ("none", "switch_on")


BUGFIX = "<details>\n\nAuto-merge class: bugfix\n</details>"


@pytest.mark.parametrize(
    "path",
    ["src/config/features/dev.json", STG_PATH, PRD_PATH, "src/config/features/test.json", NAMES_PATH],
)
def test_an_app_bug_fix_changes_no_switch(path: str) -> None:
    read = Read()
    assert check(read, BUGFIX, [*CODE, Changed(path)]) == ("none", "class_paths")
    assert read.asked == []


def test_an_app_bug_fix_with_its_test_still_holds() -> None:
    read = Read()
    assert check(read, BUGFIX, CODE) == ("bugfix", None)
    assert read.asked == []


def test_the_app_paths_change_nothing_for_another_repository() -> None:
    """Every other repository keeps its paths: the app's switch files are ordinary files there."""
    read = Read(repo="DFXswiss/agent")
    changed = [*CODE, Changed("src/config/features/dev.json"), Changed("scripts/build.sh")]
    assert check(read, BUGFIX, changed, repo="DFXswiss/agent") == ("bugfix", None)
