"""Resource declarations of the scripts a work VM runs (13-work-vm.md section 2.1, ADR-390): the format in every
place (script header, `package.json`, Makefile), strict errors naming file and line, the resolution of the command
and its wrappers, and the choice of the size. Pure: the workspace is a dictionary."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence

import pytest

from agent_runner.workvm import resources
from agent_runner.workvm.manager import SIZE_ORDER, SIZES
from agent_runner.workvm.resources import Choice, DeclarationError, Need, TooLarge

SCRIPT = b"#!/bin/bash\n# agent-resources: cpus=8 memory=16GiB\nset -e\n"
LARGE = Need(8, 16384, None, ("ci.sh:2",))


class Workspace:
    """A workspace of files; `reads` records every batch of paths asked for."""

    def __init__(self, files: Mapping[str, bytes]) -> None:
        self.files = dict(files)
        self.reads: list[list[str]] = []

    async def read(self, paths: Sequence[str]) -> Mapping[str, bytes]:
        self.reads.append(list(paths))
        return {path: self.files[path] for path in paths if path in self.files}


def declared(command: str, files: Mapping[str, bytes], cwd: str = "/workspace") -> Need | None:
    return asyncio.run(resources.declared(command, cwd, Workspace(files).read))


def need(cpus: int, memory_mib: int, *sources: str, disk: int | None = None) -> Need:
    return Need(cpus, memory_mib, disk, tuple(sources))


# -- the format --------------------------------------------------------------------------------------------------------


def test_parse_reads_every_key_and_unit() -> None:
    assert resources.parse("cpus=8 memory=16GiB disk=100GiB", "a.sh", 3) == need(8, 16384, "a.sh:3", disk=100)
    assert resources.parse("  memory=512MiB   cpus=1 ", "a.sh", 1) == need(1, 512, "a.sh:1")


@pytest.mark.parametrize(
    ("text", "detail"),
    [
        ("", "it names no value; write cpus=<n> memory=<n>GiB"),
        ("cpus=8", "memory is missing"),
        ("memory=8GiB", "cpus is missing"),
        ("cpus=8 memory=16GiB GiB", "'GiB' is not key=value (cpus=8, memory=16GiB, disk=100GiB)"),
        ("cpus: 8", "'cpus:' is not key=value (cpus=8, memory=16GiB, disk=100GiB)"),
        ("cpus=8 cpus=4 memory=1GiB", "cpus is given twice"),
        ("cpus=8 memory=1GiB gpus=1", "unknown key gpus (allowed: cpus, memory, disk)"),
        ("cpus=8x memory=1GiB", "cpus must be a whole number from 1 to 256"),
        ("cpus=0 memory=1GiB", "cpus must be a whole number from 1 to 256"),
        ("cpus=257 memory=1GiB", "cpus must be a whole number from 1 to 256"),
        ("cpus=8 memory=16", "memory needs the unit MiB or GiB (memory=16GiB)"),
        ("cpus=8 memory=16gb", "memory needs the unit MiB or GiB (memory=16GiB)"),
        ("cpus=8 memory=0MiB", "memory must be from 1MiB to 4096GiB"),
        ("cpus=8 memory=4097GiB", "memory must be from 1MiB to 4096GiB"),
        ("cpus=8 memory=1GiB disk=100", "disk must be from 1GiB to 65536GiB (disk=100GiB)"),
        ("cpus=8 memory=1GiB disk=0GiB", "disk must be from 1GiB to 65536GiB (disk=100GiB)"),
        ("cpus=8 memory=1GiB disk=65537GiB", "disk must be from 1GiB to 65536GiB (disk=100GiB)"),
        # a number far too long for every bound (and for `int`) is an error, not a crash
        ("cpus=" + "9" * 5000 + " memory=1GiB", "the number of cpus is too large"),
        ("cpus=8 memory=1" + "0" * 13 + "GiB", "the number of memory is too large"),
    ],
)
def test_an_invalid_declaration_names_the_file_and_the_line(text: str, detail: str) -> None:
    with pytest.raises(DeclarationError) as caught:
        resources.parse(text, "scripts/ci.sh", 4)
    assert str(caught.value) == f"Invalid resource declaration in scripts/ci.sh:4: {detail}"
    assert (caught.value.path, caught.value.line, caught.value.detail) == ("scripts/ci.sh", 4, detail)


@pytest.mark.parametrize(
    "line",
    [
        "# agent-resources: cpus=8 memory=16GiB",
        "// agent-resources: cpus=8 memory=16GiB",
        "-- agent-resources: cpus=8 memory=16GiB",
        "; agent-resources: cpus=8 memory=16GiB",
        "% agent-resources: cpus=8 memory=16GiB",
        "/* agent-resources: cpus=8 memory=16GiB */",
        " * agent-resources: cpus=8 memory=16GiB",
        "<!-- agent-resources: cpus=8 memory=16GiB -->",
        "' agent-resources: cpus=8 memory=16GiB",
        "rem agent-resources: cpus=8 memory=16GiB",
        "REM agent-resources: cpus=8 memory=16GiB",
        "## agent-resources:   cpus=8   memory=16GiB",
        "\t#agent-resources:cpus=8 memory=16GiB",
    ],
)
def test_a_header_comment_declares_in_every_comment_style(line: str) -> None:
    data = f"#!/usr/bin/env thing\n{line}\nbody\n".encode()
    assert resources.header("x", data) == need(8, 16384, "x:2")


@pytest.mark.parametrize(
    "line",
    [
        "agent-resources: cpus=8 memory=16GiB",  # not a comment (code, a YAML key)
        'print("agent-resources: cpus=8 memory=16GiB")',
        "# see agent-resources: below",  # the keyword is not right after the marker
        "# agent-resources-docs explains the format",  # another word
        "remark agent-resources: cpus=8 memory=16GiB",
    ],
)
def test_lines_that_are_no_declaration_are_not_read(line: str) -> None:
    assert resources.header("x", f"{line}\n".encode()) is None


@pytest.mark.parametrize(
    "data",
    [
        b"# agent-resources cpus=8 memory=16GiB\n",  # no colon
        b"# agent-resources= cpus=8 memory=16GiB\n",
        b"# Agent-Resources: cpus=8 memory=16GiB\n",
        b"# AGENT-RESOURCES cpus=8 memory=16GiB\n",
        b"# agent-resources\n",
    ],
)
def test_a_declaration_written_wrongly_is_an_error(data: bytes) -> None:
    with pytest.raises(DeclarationError, match=r"x:1: write agent-resources: in lower case with a colon"):
        resources.header("x", data)


def test_a_byte_order_mark_does_not_hide_the_first_line() -> None:
    data = b"\xef\xbb\xbf# agent-resources: cpus=8 memory=16GiB\n"
    assert resources.header("x", data) == need(8, 16384, "x:1")


def test_only_the_first_lines_are_read_and_two_declarations_are_an_error() -> None:
    late = b"\n" * resources.HEADER_LINES + b"# agent-resources: cpus=8 memory=16GiB\n"
    assert resources.header("x", late) is None
    twice = b"# agent-resources: cpus=8 memory=16GiB\n# agent-resources: cpus=2 memory=2GiB\n"
    with pytest.raises(DeclarationError, match=r"x:2: a second declaration \(the first is line 1\)"):
        resources.header("x", twice)
    with pytest.raises(DeclarationError, match=r"x:1: memory is missing"):
        resources.header("x", b"# agent-resources: cpus=8\n")


def package_json(**document: object) -> bytes:
    return json.dumps(document, indent=2).encode()


def test_package_json_names_the_entry_of_the_script() -> None:
    data = package_json(
        scripts={"test": "jest", "build": "tsc"},
        **{"agent-resources": {"test": "cpus=8 memory=16GiB", "build": "cpus=2 memory=4GiB"}},
    )
    found, command = resources.package("web/package.json", data, "test")
    assert command == "jest"
    assert found is not None
    assert found.sources == ("web/package.json:7",)
    assert (found.cpus, found.memory_mib) == (8, 16384)
    assert resources.package("web/package.json", data, "lint") == (None, None)
    # a byte-order mark is no part of the file (as for a script's header)
    marked, command = resources.package("web/package.json", b"\xef\xbb\xbf" + data, "test")
    assert command == "jest"
    assert marked == found


def test_package_json_without_entries_gives_the_command() -> None:
    assert resources.package("p", package_json(scripts={"test": "bash t.sh"}), "test") == (None, "bash t.sh")
    assert resources.package("p", package_json(scripts={"test": 1}), "test") == (None, None)
    assert resources.package("p", package_json(scripts=[]), "test") == (None, None)
    assert resources.package("p", package_json(**{"agent-resources": None}), "test") == (None, None)


def test_package_json_that_is_no_object_has_nothing() -> None:
    assert resources.package("p", b"{not json", "test") == (None, None)
    assert resources.package("p", b"[1, 2]", "test") == (None, None)


def test_invalid_package_json_entries_are_errors() -> None:
    with pytest.raises(DeclarationError, match=r"p:2: \"agent-resources\" must be an object"):
        resources.package("p", package_json(**{"agent-resources": "cpus=8 memory=1GiB"}), "test")
    with pytest.raises(DeclarationError, match=r"p:3: the entry \"test\" must be a text"):
        resources.package("p", package_json(**{"agent-resources": {"test": 8}}), "test")
    # every entry is checked, also one of another script
    with pytest.raises(DeclarationError, match=r"p:4: memory is missing"):
        resources.package(
            "p", package_json(**{"agent-resources": {"test": "cpus=1 memory=1GiB", "e2e": "cpus=4"}}), "test"
        )


def test_line_of_falls_back_to_the_start() -> None:
    assert resources._line_of("a\nb\n", "zzz", after=2) == 2


MAKEFILE = b"""# agent-resources: cpus=2 memory=4GiB
.PHONY: test lint

# agent-resources: cpus=16 memory=32GiB disk=200GiB
test-heavy: build
\tpytest -n 16

lint:
\truff check .
# agent-resources: cpus=8 memory=16GiB
test:
\t# agent-resources: cpus=64 memory=1GiB
\tpytest
"""


def test_makefile_declaration_above_the_target_or_the_files_own() -> None:
    assert resources.makefile("Makefile", MAKEFILE, ["test-heavy"]) == need(16, 32768, "Makefile:4", disk=200)
    assert resources.makefile("Makefile", MAKEFILE, ["test"]) == need(8, 16384, "Makefile:10")
    assert resources.makefile("Makefile", MAKEFILE, ["lint"]) == need(2, 4096, "Makefile:1")
    assert resources.makefile("Makefile", MAKEFILE, ["generated"]) == need(2, 4096, "Makefile:1")
    merged = resources.makefile("Makefile", MAKEFILE, ["lint", "test"])
    assert merged == need(8, 16384, "Makefile:1", "Makefile:10")


def test_makefile_default_goal() -> None:
    assert resources.makefile("Makefile", MAKEFILE, []) == need(16, 32768, "Makefile:4", disk=200)
    goal = b".DEFAULT_GOAL := test\n" + MAKEFILE
    assert resources.makefile("Makefile", goal, []) == need(8, 16384, "Makefile:11")
    patterns = b"%.o: %.c\n\tcc $<\n# agent-resources: cpus=4 memory=8GiB\nall:\n\ttrue\n"
    assert resources.makefile("Makefile", patterns, []) == need(4, 8192, "Makefile:3")


def test_makefile_without_rules_or_declarations() -> None:
    assert resources.makefile("Makefile", b"# agent-resources: cpus=4 memory=8GiB\nX := 1\n", []) == need(
        4, 8192, "Makefile:1"
    )
    assert resources.makefile("Makefile", b"all:\n\ttrue\n", ["all"]) is None
    # the header declaration sits directly above a rule: it is that rule's, not the file's
    attached = b"# agent-resources: cpus=16 memory=32GiB\ntest:\n\ttrue\nlint:\n\ttrue\n"
    assert resources.makefile("Makefile", attached, ["lint"]) is None
    # a variable assignment with colons is no rule: the default goal stays `test`
    assigned = b"VAR ::= 1\nOTHER := 2\n# agent-resources: cpus=4 memory=8GiB\ntest:\n\ttrue\n"
    assert resources.makefile("Makefile", assigned, []) == need(4, 8192, "Makefile:3")
    # a comment in the recipe of `build` is shell, not the block above `test`
    recipe = b"build:\n\tmake deps\n\t# agent-resources: cpus=16 memory=32GiB\ntest:\n\tpytest\n"
    assert resources.makefile("Makefile", recipe, ["test"]) is None
    with pytest.raises(DeclarationError, match=r"Makefile:2: a second declaration"):
        resources.makefile(
            "Makefile", b"# agent-resources: cpus=1 memory=1GiB\n# agent-resources: cpus=1 memory=1GiB\nt:\n", ["t"]
        )


# -- paths -------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cwd", "expected"),
    [
        ("/workspace", ""),
        ("/workspace/", ""),
        ("/workspace/a/b", "a/b"),
        ("/workspace/a/../b", "b"),
        ("/tmp", None),
        ("/workspace/../etc", None),
        ("/workspace/a/../../root", None),
        ("workspace", None),
    ],
)
def test_relative(cwd: str, expected: str | None) -> None:
    assert resources.relative(cwd) == expected
    assert resources.relative("/workspacex") is None


@pytest.mark.parametrize(
    ("base", "path", "expected"),
    [
        ("", "a.sh", "a.sh"),
        ("repo", "./scripts/a.sh", "repo/scripts/a.sh"),
        ("repo", "..", ""),
        ("repo", "../..", None),
        ("", "../x", None),
        ("repo", "/workspace/x.sh", "x.sh"),
        ("repo", "/usr/bin/x", None),
        ("repo", "~/x.sh", None),
        ("repo", "$HOME/x.sh", None),
        ("repo", "", None),
        (None, "a.sh", None),
    ],
)
def test_join(base: str | None, path: str, expected: str | None) -> None:
    assert resources.join(base, path) == expected


# -- the command -------------------------------------------------------------------------------------------------------


def test_a_script_named_by_its_interpreter_or_its_path() -> None:
    files = {"ci.sh": SCRIPT, "tools/run.py": b"# agent-resources: cpus=4 memory=8GiB\n"}
    for command in (
        "bash ci.sh",
        "sh -e ci.sh",
        "bash -o pipefail ci.sh",
        "bash +x ci.sh",
        "bash --norc ci.sh",
        "bash -eo pipefail ci.sh",
        "bash -O extglob ci.sh",
        "./ci.sh",
    ):
        assert declared(command, files) == LARGE, command
    assert declared("python3 tools/run.py", files) == need(4, 8192, "tools/run.py:1")
    # an interpreter's word without an extension or a `/` names a directory or a module: it is not read
    workspace = Workspace({"app": b"", "tools/app": b"# agent-resources: cpus=2 memory=2GiB\n"})
    for command in ("python app", "bash app", "python tools/app", "node ./server", "python src/app"):
        assert asyncio.run(resources.declared(command, "/workspace", workspace.read)) is None, command
    assert workspace.reads == []
    # a shell cannot run a directory: its script with a `/` is read without an extension
    assert declared("bash tools/app", workspace.files) == need(2, 2048, "tools/app:1")
    assert declared("python -u -W ignore tools/run.py --flag", files) == need(4, 8192, "tools/run.py:1")
    # `-I` (isolated mode) takes no argument; `-X` and `-W` take one
    assert declared("python3 -I tools/run.py", files) == need(4, 8192, "tools/run.py:1")
    assert declared("python -I -X dev -W error tools/run.py", files) == need(4, 8192, "tools/run.py:1")
    assert declared("/workspace/tools/run.py", files, cwd="/workspace/x") == need(4, 8192, "tools/run.py:1")


def test_commands_without_a_resolvable_script_have_no_declaration() -> None:
    files = {"ci.sh": SCRIPT}
    for command in (
        "jest --coverage",
        "bash",
        "bash -c",
        "bash -o",
        "python",
        "python -c 'print(1)'",
        "python -",
        "python -m http.server",
        "python -m",
        "node -e 'x'",
        "node --inspect",
        "bash missing.sh",
        "/usr/local/bin/tool",
        "echo 'open quote",
        "",
    ):
        assert declared(command, files) is None, command


def test_bash_c_resolves_its_text_and_depth_is_bounded() -> None:
    files = {"ci.sh": SCRIPT}
    assert declared("bash -c 'bash ci.sh'", files) == LARGE
    assert declared("bash -ec 'bash ci.sh'", files) == LARGE
    nested = "bash ci.sh"
    for _ in range(resources.MAX_DEPTH + 1):
        nested = f"bash -c {json.dumps(nested)}"
    assert declared(nested, files) is None


def test_interpreters() -> None:
    files = {"a.ts": b"// agent-resources: cpus=4 memory=8GiB\n"}
    found = need(4, 8192, "a.ts:1")
    for command in (
        "deno run --allow-all a.ts",
        "bun run a.ts",
        "node -r ts-node/register a.ts",
        "npx tsx a.ts",
        "tsx a.ts",
    ):
        assert declared(command, files) == found, command


def test_operators_cd_subshells_and_redirections() -> None:
    files = {"repo/ci.sh": SCRIPT, "other/x.sh": b"# agent-resources: cpus=2 memory=32GiB disk=100GiB\n"}
    assert declared("cd repo && bash ci.sh > out.log 2>&1", files) == need(8, 16384, "repo/ci.sh:2")
    assert declared("cd repo; ./ci.sh | tee log", files) == need(8, 16384, "repo/ci.sh:2")
    assert declared("(cd other && bash x.sh) && cd repo && bash ci.sh", files) == Need(
        8, 32768, 100, ("other/x.sh:1", "repo/ci.sh:2")
    )
    assert declared("(cd other) && bash ci.sh", files, cwd="/workspace/repo") == need(8, 16384, "repo/ci.sh:2")
    assert declared("cd && bash repo/ci.sh", files) is None  # the home directory: unknown
    assert declared("pushd repo\nbash ci.sh", files) == need(8, 16384, "repo/ci.sh:2")
    assert declared("bash ci.sh < input", files, cwd="/tmp") is None
    assert declared("bash ci.sh)", files, cwd="/workspace/repo") == need(8, 16384, "repo/ci.sh:2")
    # an absolute path inside the workspace does not need the working directory
    assert declared("bash /workspace/repo/ci.sh", files, cwd="/tmp") == need(8, 16384, "repo/ci.sh:2")
    assert declared("cd /workspace/repo && ./ci.sh", files, cwd="/tmp") == need(8, 16384, "repo/ci.sh:2")
    # popd and cd - go back
    both = Need(8, 32768, 100, ("other/x.sh:1", "repo/ci.sh:2"))
    assert declared("pushd other; bash x.sh; popd; cd repo; bash ci.sh", files) == both
    assert declared("cd other && cd repo && cd - && bash x.sh", files) == need(2, 32768, "other/x.sh:1", disk=100)
    assert declared("popd; bash repo/ci.sh", files) is None  # an empty stack: unknown
    # a brace group and a compound command keep the directory of the shell
    assert declared("{ cd repo && bash ci.sh; }", files) == need(8, 16384, "repo/ci.sh:2")
    assert declared("{ cd repo; } && bash ci.sh", files) == need(8, 16384, "repo/ci.sh:2")
    assert declared("if true; then cd repo; fi; bash ci.sh", files) == need(8, 16384, "repo/ci.sh:2")
    # the options of cd and pushd are no directory; a number is a directory unless it is a redirection's descriptor
    for command in (
        "cd -P repo && ./ci.sh",
        "cd -- repo && ./ci.sh",
        "cd -L -P -- repo && ./ci.sh",
        "pushd -n repo; ./ci.sh",
    ):
        assert declared(command, files) == need(8, 16384, "repo/ci.sh:2"), command
    dated = {"2024/ci.sh": SCRIPT}
    assert declared("cd 2024 >/dev/null && ./ci.sh", dated) == need(8, 16384, "2024/ci.sh:2")
    assert declared("cd 2024 2>/dev/null && ./ci.sh", dated) == need(8, 16384, "2024/ci.sh:2")
    assert declared("cd 2024 2>/dev/null&& ./ci.sh", dated) == need(8, 16384, "2024/ci.sh:2")


def test_comments_line_continuations_and_here_documents() -> None:
    files = {"ci.sh": SCRIPT, "big.sh": b"# agent-resources: cpus=16 memory=32GiB\n"}
    for command in (
        "# run the tests\n./ci.sh",
        "echo $# && ./ci.sh",
        "curl -s http://example.test/#frag; ./ci.sh",
        "./ci.sh # ./big.sh is only a comment",
        "bash \\\n  ci.sh",
        "cat <<EOF > note.txt\n./big.sh\nEOF\n./ci.sh",
        "cat <<-'END' | tee x\n\t./big.sh\n\tEND\n./ci.sh",
        "cat <<A <<B\n./big.sh\nA\n./big.sh\nB\n./ci.sh",
        "cat <<<'./big.sh'; ./ci.sh",
        # a quote in the text of a here-document is no quote of the command
        "cat <<EOF > note.txt\nit's fine\nEOF\n./ci.sh",
        'cat <<"END"\nsay "hi\nEND\n./ci.sh',
        "cat <<\\EOF; echo '<<NOT' # <<NOR\nit's\nEOF\n./ci.sh",
        "cat <<'E O'\n'\nE O\n./ci.sh",
        r'echo "a\"<<X"; cat <<EOF' + "\n'\nEOF\n./ci.sh",
        # a quote in a comment is no quote; a quoted `#` or operator is text, not a comment or an operator
        "bash ci.sh # don't forget",
        "# it's the CI\nbash ci.sh",
        "echo '#' && bash ci.sh",
        'echo "# x" && bash ci.sh',
        "echo '&& ./big.sh' ')' && bash ci.sh",
        'echo "a\\\nb" "\\$x \\` \\\\ \\q" && bash ci.sh',
        "echo a\\ b ''; bash c\\i.sh",
        "echo x;# ./big.sh\nbash ci.sh",
        # operators written together are each their own (`)>`: the sub-shell closes, then the redirection)
        "(cd sub && true)>log; bash ci.sh",
        "(cd sub)2>&1|tee log&&bash ci.sh",
        "(cat)<<EOF\n./big.sh\nEOF\n./ci.sh",
        "true&>log;bash ci.sh",
        # a substitution runs on its own and is a word of the command around it, which goes on after it
        "diff <(cd sub && true) x; bash ci.sh",
        "echo $(pwd) ./big.sh; bash ci.sh",
        "cat <(sort a) ./big.sh >(tee log) ; bash ci.sh",
        "$(which bash) ./big.sh; bash ci.sh",
        "VERSION=$(cat VERSION) bash ci.sh",
        "echo $(echo ')' \"(\" \\)) ./big.sh; bash ci.sh",
        "echo $((1<<2)) ./big.sh\nbash ci.sh",  # arithmetic: no command and no here-document
        "echo $(bash ci.sh)",
        'echo "$(cat x)" `pwd` ./big.sh; bash ci.sh',
        "cat <<EOF\n./big.sh\nEOF",  # nothing after the here-document
    ):
        expected = None if command.endswith("EOF") else LARGE
        assert declared(command, files) == expected, command
    assert declared("cat <(bash ci.sh)", files) == LARGE
    assert declared("echo $(pwd; bash ci.sh", files) is None  # an open parenthesis: the shell refuses it
    assert declared("echo $(echo 'open) ; bash ci.sh", files) is None
    assert declared("cat <<EOF\n./ci.sh", files) is None  # a here-document without its end is all text
    assert declared("cat <<A <<B\n./ci.sh\nA\n./ci.sh", files) is None  # the second one never ends
    assert declared("echo 'open; bash ci.sh", files) is None  # an open quote: the shell refuses it
    assert declared('echo "open \\" bash ci.sh', files) is None
    assert declared("bash ci.sh \\", files) == LARGE  # a backslash at the very end


def test_prefixes_are_skipped() -> None:
    files = {"ci.sh": SCRIPT}
    for command in (
        "CI=1 FOO=bar bash ci.sh",
        "sudo -E -u root bash ci.sh",
        "env -u HOME CI=1 bash ci.sh",
        "nice -n 10 bash ci.sh",
        "timeout 600 bash ci.sh",
        "timeout -s KILL 600 bash ci.sh",
        "time nohup exec command bash ci.sh",
        "uv run --with pytest bash ci.sh",
        "poetry run bash ci.sh",
    ):
        assert declared(command, files) == LARGE, command
    assert declared("=x bash ci.sh", files) is None  # `=x` is a command word, not an assignment
    assert declared("uv sync", files) is None


def test_npm_yarn_and_pnpm_scripts() -> None:
    entry = {"agent-resources": {"test": "cpus=8 memory=16GiB", "e2e": "cpus=16 memory=32GiB"}}
    files = {
        "web/package.json": package_json(scripts={"test": "vitest", "e2e": "playwright", "ci": "bash ci.sh"}, **entry),
        "web/ci.sh": b"# agent-resources: cpus=4 memory=8GiB\n",
    }
    test = need(8, 16384, "web/package.json:8")
    for command in (
        "cd web && npm test",
        "cd web && npm t",
        "cd web && npm tst -- --coverage",
        "cd web && npm --silent test",
        "npm --prefix web run test",
        "npm --prefix=web run-script test",
        "npm -C web run test",
        "cd web && yarn test",
        "yarn --cwd web run test",
        "pnpm --dir web test",
        "pnpm --dir=web run test",
        "npm test --prefix web",
        "npm run test --prefix=web",
        "npm run --prefix web test",
        "npm --prefix web test -- --prefix elsewhere",
        "npm --loglevel silent --prefix web test",
        "cd web && yarn --network-timeout 100000 test",
    ):
        assert declared(command, files) == test, command
    assert declared("cd web && yarn e2e", files) == need(16, 32768, "web/package.json:9")
    assert declared("cd web && npm run ci", files) == need(4, 8192, "web/ci.sh:1")  # the script's own command


def test_package_commands_without_a_declaration() -> None:
    files = {"package.json": package_json(scripts={"start": "node server.js", "lint": "eslint ."})}
    for command in (
        "npm ci",
        "npm install",
        "npm run",
        "npm run lint",
        "npm start",
        "yarn",
        "yarn add left-pad",
        "npm --workspace web run test",
        "pnpm -r test",
        "npm --prefix ../.. run test",
        "cd missing && npm test",
    ):
        assert declared(command, files) is None, command


def test_make_targets_and_options() -> None:
    files = {
        "Makefile": MAKEFILE,
        "sub/GNUmakefile": b"# agent-resources: cpus=4 memory=8GiB\nall:\n",
        "mk/ci.mk": MAKEFILE,
    }
    heavy = need(16, 32768, "Makefile:4", disk=200)
    assert declared("make test-heavy", files) == heavy
    assert declared("make -j 8 -o build V=1 test-heavy", files) == heavy
    assert declared("make --jobs 8 test-heavy", files) == heavy
    assert declared("make -C sub", files) == need(4, 8192, "sub/GNUmakefile:1")
    assert declared("make -Csub", files) == need(4, 8192, "sub/GNUmakefile:1")
    assert declared("make --directory=sub", files) == need(4, 8192, "sub/GNUmakefile:1")
    assert declared("make --directory sub", files) == need(4, 8192, "sub/GNUmakefile:1")
    assert declared("make -f mk/ci.mk test", files) == need(8, 16384, "mk/ci.mk:10")
    assert declared("make -fmk/ci.mk test", files) == need(8, 16384, "mk/ci.mk:10")
    assert declared("make --file=mk/ci.mk test", files) == need(8, 16384, "mk/ci.mk:10")
    assert declared("make --makefile mk/ci.mk lint", files) == need(2, 4096, "mk/ci.mk:1")
    assert declared("make -C missing all", files) is None
    assert declared("make -C ../.. all", files) is None


def test_pytest_configuration_files() -> None:
    header = b"# agent-resources: cpus=8 memory=16GiB\n"
    files = {
        "pyproject.toml": header + b"[tool.pytest.ini_options]\naddopts = '-q'\n",
        "pkg/pyproject.toml": b"[project]\nname = 'pkg'\n",  # no pytest section: pytest looks further up
        "ci/pytest.ini": b"; agent-resources: cpus=4 memory=8GiB\n[pytest]\n",
        "t/tox.ini": b"# agent-resources: cpus=2 memory=2GiB\n[pytest]\n",
        "s/setup.cfg": b"# agent-resources: cpus=1 memory=1GiB\n[tool:pytest]\n",
        "n/tox.ini": b"[tox]\n",
    }
    assert declared("pytest -q", files, cwd="/workspace/pkg/src") == need(8, 16384, "pyproject.toml:1")
    assert declared("python -m pytest tests", files) == need(8, 16384, "pyproject.toml:1")
    assert declared("pytest -c ci/pytest.ini", files) == need(4, 8192, "ci/pytest.ini:1")
    assert declared("py.test --config-file=ci/pytest.ini", files) == need(4, 8192, "ci/pytest.ini:1")
    assert declared("pytest", files, cwd="/workspace/t") == need(2, 2048, "t/tox.ini:1")
    assert declared("pytest", files, cwd="/workspace/s") == need(1, 1024, "s/setup.cfg:1")
    assert declared("pytest -c", files) is None
    assert declared("pytest", files, cwd="/tmp") is None
    assert declared("pytest", {"n/tox.ini": b"[tox]\n"}, cwd="/workspace/n") is None


def test_pytest_starts_from_its_path_arguments_like_pytest() -> None:
    files = {
        "repos/x/pytest.ini": b"# agent-resources: cpus=4 memory=8GiB\n[pytest]\n",
        "repos/y/pytest.ini": b"# agent-resources: cpus=2 memory=2GiB\n[pytest]\n",
        "pytest.ini": b"# agent-resources: cpus=1 memory=1GiB\n[pytest]\n",
    }
    x = need(4, 8192, "repos/x/pytest.ini:1")
    assert declared("pytest repos/x/tests", files) == x
    assert declared("pytest -k slow -m 'not live' repos/x/tests/test_a.py::test_b", files) == x
    assert declared("pytest -n 4 --tb short repos/x/tests repos/x/more", files) == x
    # the value of an option pytest's list here does not know is no path
    assert declared("pytest --reruns 3 --html report.html repos/x/tests", files) == x
    assert declared("pytest --html reports/r.html repos/x/tests/", files) == x
    assert declared("pytest --cov-config repos/.coveragerc repos/x/tests", files) == x
    assert declared("pytest tests", files) == need(1, 1024, "pytest.ini:1")  # tests/ has none: upwards
    assert declared("pytest repos/x repos/y", files) == need(1, 1024, "pytest.ini:1")  # their common ancestor
    assert declared("pytest repos/x .", files) == need(1, 1024, "pytest.ini:1")
    # `--rootdir` sets the rootdir, not the configuration file (as pytest)
    assert declared("pytest --rootdir repos/y repos/x", files) == x
    assert declared("pytest --rootdir=repos/y", files) == need(1, 1024, "pytest.ini:1")
    assert declared("pytest --rootdir", files) == need(1, 1024, "pytest.ini:1")
    assert declared("pytest /tmp/tests", files) is None
    assert declared("pytest ../outside", files) is None
    # a bare name is a path when nothing looks more like one (pytest takes every argument that exists)
    bare = {**files, "tests/pytest.ini": b"# agent-resources: cpus=8 memory=16GiB\n[pytest]\n"}
    assert declared("pytest tests", bare) == need(8, 16384, "tests/pytest.ini:1")
    assert declared("python -I -m pytest -q tests", bare) == need(8, 16384, "tests/pytest.ini:1")
    assert declared("pytest tests repos/x/t", bare) == x  # a word that looks like a path wins
    assert declared("pytest --reruns 3 tests", bare) == need(8, 16384, "tests/pytest.ini:1")  # a number is none
    assert declared("pytest -p no:cacheprovider tests k=v", bare) == need(8, 16384, "tests/pytest.ini:1")


def test_one_read_per_wrapper_level() -> None:
    workspace = Workspace({"a/pytest.ini": b"[pytest]\n"})
    asyncio.run(resources.declared("pytest", "/workspace/a/b", workspace.read))
    [paths] = workspace.reads
    assert paths[:2] == ["a/b/pytest.ini", "a/b/.pytest.ini"]
    assert paths[-1] == "setup.cfg"


def test_an_invalid_declaration_of_a_wrapped_script_is_raised() -> None:
    with pytest.raises(DeclarationError, match=r"ci.sh:1: cpus is missing"):
        declared("cd /workspace && bash ci.sh", {"ci.sh": b"# agent-resources: memory=1GiB\n"})


# -- the size ----------------------------------------------------------------------------------------------------------


def choose(need: Need | None, max_size: str = "xlarge", floor: str | None = None) -> Choice:
    return resources.choose(need, SIZES, SIZE_ORDER, max_size=max_size, floor=floor)


def test_the_smallest_size_that_gives_every_value() -> None:
    assert choose(need(4, 8192, "a:1")).size == "standard"
    assert choose(need(5, 1024, "a:1")).size == "large"
    assert choose(need(1, 8193, "a:1")).size == "large"
    assert choose(need(1, 1024, "a:1", disk=101)).size == "xlarge"
    assert choose(need(16, 32768, "a:1", disk=200)).size == "xlarge"
    assert resources.smallest(need(17, 1, "a:1"), SIZES, SIZE_ORDER) is None


def test_no_declaration_is_standard_and_shown() -> None:
    choice = choose(None)
    assert (choice.size, choice.reason) == ("standard", "not_declared")
    assert choice.body() == {
        "declared": None,
        "size": "standard",
        "reason": "not_declared",
        "message": "No resource declaration - standard 4 CPU / 8 GiB.",
    }
    assert choose(None, floor="large").message() == "No resource declaration - large 8 CPU / 16 GiB."


def test_a_declared_choice_and_its_floor() -> None:
    choice = choose(LARGE)
    assert choice.body() == {
        "declared": {"cpus": 8, "memory_mib": 16384, "disk_gib": None, "sources": ["ci.sh:2"]},
        "size": "large",
        "reason": "declared",
        "message": "Resource declaration ci.sh:2: cpus=8 memory=16GiB - large 8 CPU / 16 GiB.",
    }
    assert choose(LARGE, floor="xlarge").size == "xlarge"  # never smaller than what was asked for
    assert choose(LARGE, floor="standard").size == "large"


def test_an_enlarged_choice_names_the_vm_that_was_too_small() -> None:
    choice = resources.enlarged(choose(LARGE), "standard")
    assert choice.reason == "enlarged"
    assert choice.message() == (
        "Resource declaration ci.sh:2: cpus=8 memory=16GiB - the standard work VM was too small;"
        " a large 8 CPU / 16 GiB VM is used instead."
    )


def test_a_declaration_larger_than_the_device_fails_loud() -> None:
    with pytest.raises(TooLarge) as caught:
        choose(need(16, 1024, "big.sh:2"), max_size="large")
    assert str(caught.value) == (
        "The resource declaration big.sh:2 (cpus=16 memory=1GiB) needs more than its largest work VM,"
        " large (8 CPU / 16 GiB / 100 GiB disk)."
    )
    with pytest.raises(TooLarge, match=r"\(cpus=64 memory=1000MiB disk=300GiB\)"):
        choose(need(64, 1000, "x:1", disk=300))


def test_merge_text_and_messages() -> None:
    merged = need(2, 1024, "a:1", disk=10).merge(need(1, 2048, "b:1", "a:1"))
    assert merged == Need(2, 2048, 10, ("a:1", "b:1"))
    assert need(1, 1536, "a:1").text() == "cpus=1 memory=1536MiB"
    odd = Choice("standard", "declared", need(1, 1536, "a:1"), 4, 1536)
    assert odd.message() == "Resource declaration a:1: cpus=1 memory=1536MiB - standard 4 CPU / 1.5 GiB."
    many = need(1, 1, *(f"s{index}:1" for index in range(20)))
    assert len(many.merge(many).sources) == resources.MAX_SOURCES
    assert resources.larger("large", "standard", SIZE_ORDER)
    assert not resources.larger("standard", "standard", SIZE_ORDER)


def test_printable() -> None:
    assert resources.printable("Datei Prüfung.sh") == "Datei Pr?fung.sh"
    long = resources.printable("x" * 2000)
    assert len(long) == resources.MESSAGE_LIMIT
    assert long.endswith("...")
