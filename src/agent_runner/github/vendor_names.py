"""No vendor or model names of AI in what the platform writes to GitHub (ADR-657): pure functions, no GitHub.

The owner's rule of 2026-12-04 is permanent: no text the platform writes to GitHub names a vendor or a model of AI,
carries a "Generated with" footer or a co-author trailer of AI. `findings(text)` lists every place that breaks it;
`refusal(field, found)` is the sentence a session reads to correct its text. Two places call it:

- the pre-checks of the operations that write a text (`text_gate.vendor_free`, the `github.commit` pre-check): a
  refusal is `params_invalid` with the pointer of the field, before anything reaches GitHub;
- the GitHub client (`client.GitHubClient.request`), for every write request whose body carries a text (`outgoing`):
  the backstop of every write path, also those without a pre-check (a rebase that replays commit messages, a merge
  commit of the keeper, a tag, a release, a commit status, a check run). It raises `client.TextRefused`.

**What counts** (`TERMS`): the names of vendors and model families of AI. Distinctive names (`PREFIX_TERMS`) count
at the start of a word, whatever follows (a product name glued to it, a model name joined with a hyphen); names that
are also words of English (`WORD_TERMS`) count as whole words, a version number may follow. The three letters of the
chat model family count with a version only: the bare letters also name a partition table. Case does not matter.
Before matching, the text is normalised (`normalised`): compatibility forms and precomposed letters are decomposed
(NFKD: full-width letters, accented letters), invisible characters (`INVISIBLE`: format characters, variation
selectors, combining marks and so accents) are removed, and the listed letters that look like Latin ones
(`_LOOKALIKE`) are read as Latin, so a name disguised with them still counts. A name glued after a letter or a digit
does not count: there it is part of another word (`misanthropic`).

**Footers and trailers.** A line that starts (after marks such as an emoji or `-`) with `Generated with`, `Generated
by` or `Generated using` is a footer (`generated_footer`), whatever it names. A `Co-authored-by:` trailer that names
AI - a name of `TERMS` or an address at a vendor of AI (`AI_DOMAINS`) - is `ai_co_author`; the trailers the platform
writes for the people who instructed a task (`github.commit` `co_authors`) stay allowed, unless the person's GitHub
login itself reads as such a name: the rule has no exception list, so that trailer is refused with its cause
(`commit.trailers`), and the owner decides about the case.

**The one exception** (KONZEPT E-80, the owner's decision of 2026-12-11): an A38 review record names the model its
review session ran with. `github.a38_models` verifies that model against the platform's record of the session and
hands on its three texts (provider, label, model ID); only those, and only in the record's title, lane and
machine-block lines, are let through (`masked`: in the pre-check through `text_gate`, in the backstop through
`PERMITTED`, which `comments.comment` sets for its one request). Any other name, also in the same comment, is refused.

**What is not judged**: the content of files (blobs and trees of a commit), names of branches and refs, and every
text that is read from GitHub. Nothing is rewritten and there is no exception list besides the verified model of an
A38 review record (above): a text that must name such a word
(a path, a branch) is refused, and the owner decides about the case.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from agent_cli.a38_review import REVIEW_BEGIN, REVIEW_END

CODES = ("ai_name", "generated_footer", "ai_co_author")
"""Every reason of a refusal, in the order a refusal names them."""

PREFIX_TERMS = (
    "claude",
    "anthropic",
    "openai",
    "chatgpt",
    "deepseek",
    "deepmind",
    "mixtral",
    "midjourney",
)
"""Names that count at the start of a word, whatever follows."""
WORD_TERMS = (
    "opus",
    "fable",
    "sonnet",
    "haiku",
    "gemini",
    "copilot",
    "mistral",
    "llama",
    "grok",
    "qwen",
    "codex",
    "mythos",
    "xai",
)
"""Names that are also words: they count as whole words, a version number may follow."""
TERMS = PREFIX_TERMS + WORD_TERMS + ("gpt",)
AI_DOMAINS = ("anthropic.com", "openai.com", "deepseek.com", "mistral.ai", "x.ai")
"""Mail domains of vendors of AI: a co-author trailer with an address there names AI."""

_LOOKALIKE = {
    # Cyrillic
    0x0430: "a",
    0x0435: "e",
    0x043E: "o",
    0x0440: "p",
    0x0441: "c",
    0x0443: "y",
    0x0445: "x",
    0x0456: "i",
    0x0458: "j",
    0x04BB: "h",
    0x0501: "d",
    0x0410: "A",
    0x0415: "E",
    0x041E: "O",
    0x0420: "P",
    0x0421: "C",
    0x0425: "X",
    0x0406: "I",
    0x041D: "H",
    0x041A: "K",
    0x041C: "M",
    0x0422: "T",
    0x0412: "B",
    0x0455: "s",
    0x0405: "S",
    0x04CF: "l",
    # Greek
    0x03BF: "o",
    0x03B1: "a",
    0x03B9: "i",
    0x03C1: "p",
    0x03BD: "v",
    0x03B5: "e",
    0x03C5: "u",
    0x039F: "O",
    0x0391: "A",
    0x0399: "I",
    0x03A1: "P",
    0x039A: "K",
    0x0397: "H",
    0x0395: "E",
    0x03A4: "T",
    0x039D: "N",
    0x039C: "M",
    0x03A7: "X",
    # Latin letters that no decomposition leads back to their base letter
    0x0131: "i",
    0x0142: "l",
    # hyphens and dashes (U+2010 to U+2015, the minus sign) read as the ASCII hyphen
    **dict.fromkeys((*range(0x2010, 0x2016), 0x2212), "-"),
}
"""The listed letters that look like Latin ones (Cyrillic, Greek, the dotless i, the l with stroke), read as those,
and every dash read as a hyphen. The table is a list, not every confusable of Unicode: a new one is one more entry."""

_START = r"(?<![a-z0-9])"
_NAME = re.compile(
    _START
    + r"(?:"
    + r"(?P<prefix>"
    + "|".join(PREFIX_TERMS)
    + r")"
    + r"|(?P<word>"
    + "|".join(WORD_TERMS)
    + r")(?![a-z])"
    + r"|(?P<gpt>gpt)[\s-]?\d"  # a version, also after a space or a hyphen (every dash reads as one)
    + r")",
    re.IGNORECASE,
)
_FOOTER = re.compile(r"^[^A-Za-z0-9]*generated\s+(?:with|by|using)\b", re.IGNORECASE)
_TRAILER = re.compile(r"^\s*co-authored-by\s*:", re.IGNORECASE)
_DOMAIN = re.compile(
    r"@(?:[a-z0-9-]+\.)*(?:" + "|".join(re.escape(domain) for domain in AI_DOMAINS) + r")\b", re.IGNORECASE
)
EXCERPT = 40
"""Characters of the line shown around a finding."""
LIMIT = 1024
"""The longest refusal sentence (`text_rules.MESSAGE_LIMIT`)."""
SHOWN = 5
"""Findings a refusal names; it says how many more there are."""


@dataclass(frozen=True)
class Finding:
    """One place of a text that breaks the rule: its code (`CODES`), the line and column (from 1) in the original
    text, and the word or line found."""

    code: str
    line: int
    column: int
    found: str


INVISIBLE = frozenset({"Cf", "Mn", "Me"})
"""Unicode categories dropped before matching: format characters (zero-width space, joiners, soft hyphen) and the
marks that print nothing of their own or only over the letter before them (variation selectors, the combining grapheme
joiner, accents, enclosing marks)."""


def normalised(text: str) -> tuple[str, list[int]]:
    """`text` as it is matched (module docstring) and, for every character of it, the index of the original character
    it comes from."""
    out: list[str] = []
    origin: list[int] = []
    for index, char in enumerate(text):
        # decomposed first, so a precomposed accented letter loses its accent as the same letter with a combining one
        for piece in unicodedata.normalize("NFKD", char).translate(_LOOKALIKE):
            if unicodedata.category(piece) in INVISIBLE:
                continue  # zero-width space, joiners, soft hyphen, direction marks, variation selectors, accents
            out.append(piece)
            origin.append(index)
    return "".join(out), origin


def _position(text: str, index: int) -> tuple[int, int]:
    """Line and column (from 1) of the original index."""
    line = text.count("\n", 0, index) + 1
    start = text.rfind("\n", 0, index) + 1
    return line, index - start + 1


def _names(text: str) -> Iterator[Finding]:
    plain, origin = normalised(text)
    for match in _NAME.finditer(plain):
        first = origin[match.start()]
        last = origin[match.end() - 1] + 1
        line, column = _position(text, first)
        yield Finding("ai_name", line, column, text[first:last])


PERMITTED: ContextVar[frozenset[str]] = ContextVar("vendor_names_permitted", default=frozenset())
"""The verified model texts of the A38 review record the running block posts (`github.a38_models`, KONZEPT E-80): the
only exception of the rule, read by `outgoing` for the backstop of the GitHub client."""


@contextmanager
def permitting(names: frozenset[str]) -> Iterator[None]:
    """`PERMITTED` set to `names` for the block, and reset after it, also when it raises."""
    token = PERMITTED.set(names)
    try:
        yield
    finally:
        PERMITTED.reset(token)


RECORD_PREFIXES = (
    "First review with ",
    "Second review with ",
    "Erster Review mit ",
    "Zweiter Review mit ",
    "Provider: ",
    "Model: ",
    "Model number: ",
)
"""The lines of an A38 review record that name its model: a title or a lane's `Provider:`, `Model:`, `Model number:`
line, each exactly the prefix and one verified text (`masked`)."""
_RECORD_FIELD = re.compile(r'"(?:provider|model|model_number)"\s*:\s*"([^"\\]*)"')
"""A model field of the record's machine block; its whole value must be one verified text."""


def masked(text: str, permitted: frozenset[str]) -> str:
    """`text` with each `permitted` text blanked by spaces (same length, so lines and columns stay) only where an A38
    review record names its model (KONZEPT E-80): a line that is exactly a record line (`RECORD_PREFIXES` and one
    verified text, nothing before or after it but blanks), and a model field of the machine block whose whole value is
    one verified text (`_RECORD_FIELD`, between the guard's markers). A name glued to a verified text, a record-like
    line with more text, and every other place keep the rule unchanged."""
    if not permitted:
        return text
    exact = {prefix + name: prefix for prefix in RECORD_PREFIXES for name in permitted}

    def blank(match: re.Match[str]) -> str:
        value = match.group(1)
        return match.group(0).replace(value, " " * len(value)) if value in permitted else match.group(0)

    out: list[str] = []
    inside = False
    for line in text.split("\n"):
        inside = inside or REVIEW_BEGIN in line
        kept = line
        stripped = line.strip()
        if inside:
            kept = _RECORD_FIELD.sub(blank, line)
        elif stripped in exact:
            start = line.index(stripped) + len(exact[stripped])
            size = len(stripped) - len(exact[stripped])
            kept = line[:start] + " " * size + line[start + size :]
        inside = inside and REVIEW_END not in line
        out.append(kept)
    return "\n".join(out)


def findings(text: str, permitted: frozenset[str] = frozenset()) -> list[Finding]:
    """Every place of `text` that breaks the rule, in the order of the text (module docstring); `permitted`: the
    verified model texts of an A38 review record (`masked`)."""
    text = masked(text, permitted)
    found = list(_names(text))
    for number, line in enumerate(text.split("\n"), 1):
        plain = normalised(line)[0]
        if _FOOTER.match(plain):
            found.append(Finding("generated_footer", number, 1, line.strip()))
        elif _TRAILER.match(plain) and (_NAME.search(plain) or _DOMAIN.search(plain)):
            found.append(Finding("ai_co_author", number, 1, line.strip()))
    return sorted(found, key=lambda item: (item.line, item.column, CODES.index(item.code)))


def _excerpt(value: str) -> str:
    text = " ".join(value.split())
    return text if len(text) <= EXCERPT else text[: EXCERPT - 3] + "..."


def _ascii(text: str) -> str:
    return "".join(char if " " <= char <= "~" else "?" for char in text)


def refusal(where: str, found: list[Finding]) -> str:
    """The refusal of `found` in the text `where` names (`title`, `body`, `message`, ...): `vendor_names=<codes>`,
    then each place with its line and column, then the fix; printable ASCII, at most `LIMIT` characters."""
    codes = sorted({item.code for item in found}, key=CODES.index)
    places = []
    for item in found[:SHOWN]:
        what = {
            "ai_name": "names AI",
            "generated_footer": "is a generated-with footer",
            "ai_co_author": "is a co-author trailer of AI",
        }[item.code]
        places.append(f'{where} line {item.line} column {item.column}: "{_excerpt(item.found)}" {what}')
    more = f" (and {len(found) - SHOWN} more)" if len(found) > SHOWN else ""
    text = (
        f"vendor_names={','.join(codes)}: "
        + "; ".join(places)
        + more
        + ". The platform writes no name of a vendor or model of AI to GitHub, no generated-with footer and no"
        " co-author trailer of AI (ADR-657); remove them from the text and send it again. Only an A38 review record"
        " names a model: the one its review session ran with, in its title and lane fields (KONZEPT E-80)."
    )
    text = _ascii(text)
    return text if len(text) <= LIMIT else text[: LIMIT - 3] + "..."


def strings(value: object, where: str) -> Iterator[tuple[str, str]]:
    """Every text inside `value` (a string, or strings in lists and objects) with the name of its place
    (`labels[1]`, `output.summary`)."""
    if isinstance(value, str):
        yield where, value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield from strings(item, f"{where}.{key}" if where else str(key))
    elif isinstance(value, list | tuple):
        for index, item in enumerate(value):
            yield from strings(item, f"{where}[{index}]")


def first_refusal(fields: Mapping[str, Any], permitted: frozenset[str] = frozenset()) -> tuple[str, str] | None:
    """The first field of `fields` (name -> value) that breaks the rule, as `(name, refusal)`; None when none does;
    `permitted` as for `findings`."""
    for name, value in fields.items():
        for where, text in strings(value, name):
            found = findings(text, permitted)
            if found:
                return where.split(".", 1)[0].split("[", 1)[0], refusal(where, found)
    return None


_REPO = r"/repos/[^/]+/[^/]+"
OUTGOING: tuple[tuple[str, re.Pattern[str], tuple[str, ...]], ...] = (
    ("POST", re.compile(_REPO + r"/pulls"), ("title", "body")),
    ("PATCH", re.compile(_REPO + r"/pulls/\d+"), ("title", "body")),
    ("POST", re.compile(_REPO + r"/pulls/\d+/reviews"), ("body", "comments")),
    ("POST", re.compile(_REPO + r"/pulls/\d+/comments"), ("body",)),
    ("PATCH", re.compile(_REPO + r"/pulls/comments/\d+"), ("body",)),
    ("PUT", re.compile(_REPO + r"/pulls/\d+/merge"), ("commit_title", "commit_message")),
    ("POST", re.compile(_REPO + r"/issues"), ("title", "body", "labels")),
    ("PATCH", re.compile(_REPO + r"/issues/\d+"), ("title", "body", "labels")),
    ("POST", re.compile(_REPO + r"/issues/\d+/comments"), ("body",)),
    ("PATCH", re.compile(_REPO + r"/issues/comments/\d+"), ("body",)),
    ("POST", re.compile(_REPO + r"/issues/\d+/labels"), ("labels",)),
    ("POST", re.compile(_REPO + r"/git/commits"), ("message",)),
    ("POST", re.compile(_REPO + r"/git/tags"), ("tag", "message")),
    ("POST", re.compile(_REPO + r"/releases"), ("tag_name", "name", "body")),
    ("PATCH", re.compile(_REPO + r"/releases/\d+"), ("tag_name", "name", "body")),
    ("POST", re.compile(_REPO + r"/statuses/[0-9a-fA-F]+"), ("description", "context")),
    ("POST", re.compile(_REPO + r"/check-runs"), ("name", "output")),
    ("PATCH", re.compile(_REPO + r"/check-runs/\d+"), ("name", "output")),
    ("POST", re.compile(_REPO + r"/commits/[0-9a-fA-F]+/comments"), ("body",)),
    ("POST", re.compile(_REPO + r"/pulls/\d+/comments/\d+/replies"), ("body",)),
    ("PUT", re.compile(_REPO + r"/contents/.+"), ("message",)),
    ("DELETE", re.compile(_REPO + r"/contents/.+"), ("message",)),
    ("POST", re.compile(_REPO + r"/merges"), ("commit_message",)),
    ("POST", re.compile(_REPO + r"/labels"), ("name", "description")),
    ("PATCH", re.compile(_REPO + r"/labels/[^/]+"), ("new_name", "description")),
    ("POST", re.compile(_REPO + r"/milestones"), ("title", "description")),
    ("PATCH", re.compile(_REPO + r"/milestones/\d+"), ("title", "description")),
    ("PUT", re.compile(_REPO + r"/issues/\d+/labels"), ("labels",)),
    ("PUT", re.compile(_REPO + r"/pulls/\d+/reviews/\d+"), ("body",)),
    ("PUT", re.compile(_REPO + r"/pulls/\d+/reviews/\d+/dismissals"), ("message",)),
    ("POST", re.compile(_REPO + r"/pulls/\d+/reviews/\d+/events"), ("body",)),
    ("PATCH", re.compile(_REPO), ("description",)),
    ("POST", re.compile(r"(?:/api)?/graphql"), ("query", "variables")),
)
"""The GitHub write requests that carry a text, and the fields of their body that hold it; GraphQL by its query and
the values of its variables except node IDs (`texts_of`). Blobs and trees (the content of files) and refs are not
among them. A request to a path that is not listed is not judged: a test compares this list with every write request
of `agent_runner` (`NO_TEXT` there names those without a text), so a new one cannot be added without its row."""

FREE_TEXT_IDS = frozenset({"clientMutationId", "client_mutation_id"})
"""GraphQL variables named like an ID that hold a text the caller chooses freely: judged like every other text."""


def is_id(key: object) -> bool:
    """Whether a GraphQL variable named `key` holds a node ID (`id`, `pullRequestId`, `subject_id`): GitHub's opaque
    value, not a text the session wrote or could correct. `FREE_TEXT_IDS` are no node IDs."""
    if not isinstance(key, str) or key in FREE_TEXT_IDS:
        return False
    return key.lower() == "id" or key.endswith(("Id", "_id", "Ids", "_ids"))


def texts_of(value: object) -> object:
    """`value` without its node IDs (`is_id`), at every depth of its objects and lists."""
    if isinstance(value, Mapping):
        return {key: texts_of(item) for key, item in value.items() if not is_id(key)}
    if isinstance(value, list | tuple):
        return [texts_of(item) for item in value]
    return value


def outgoing(method: str, path: str, body: Mapping[str, object] | None) -> tuple[str, str] | None:
    """The first text of a write request to GitHub that breaks the rule (`first_refusal`), None when it carries none
    or no text (`OUTGOING`); `path` is below the API URL, without a query. A GraphQL request is judged by its query
    text and by its variables without their node IDs (`texts_of`)."""
    if body is None:
        return None
    for verb, pattern, fields in OUTGOING:
        if verb == method.upper() and pattern.fullmatch(path):
            sent = {name: body[name] for name in fields if name in body}
            if "variables" in sent:
                sent["variables"] = texts_of(sent["variables"])
            return first_refusal(sent, PERMITTED.get())
    return None
