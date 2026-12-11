"""The orchestrator's Markdown as Telegram HTML and its parts (`agent_runner.telegram.markup`; ADR-706 section 5 as
amended on 2026-12-10): every element OpenClaw and nanobot render, escaping, and parts within Telegram's 4096 UTF-16
units that never cut a tag or a fenced code block. Every rendering is checked against the Bot API double's parser
(`support.telegram_html`), which refuses what Telegram refuses."""

from __future__ import annotations

import random

import pytest

from agent_runner.telegram import markup
from agent_runner.telegram.client import TEXT_MAX_UNITS, split_text, units

from .support import telegram_html

REPORT = """# Bericht: Pull Request #907

## Was sich ändert

Die **Brücke** zeigt jetzt *schreibt …* und sendet _formatierte_ Antworten.

1. Formatierung
   - **fett**, *kursiv*, ~~durchgestrichen~~
   - `inline <code> & mehr`
2. Aufteilung bei 4096 Zeichen

> Hinweis: Die Prüfung läuft noch.
> Bitte warten.

```python
def größe(a: int, b: int) -> bool:
    return a < b and b > 0 & 1
```

| Prüfung | Ergebnis |
|---|---|
| **Lint** | grün |
| `Tests` | 12 < 13 |

Siehe [den Pull Request](https://github.com/DFXswiss/agent/pull/907?tab=files&x=1) für Details.
"""


def visible(text: str) -> str:
    shown = telegram_html(markup.html(text))
    assert shown is not None, markup.html(text)
    return shown


def test_a_report_of_the_orchestrator_renders_every_element() -> None:
    rendered = markup.html(REPORT)
    assert telegram_html(rendered) is not None
    assert "<b>Bericht: Pull Request #907</b>" in rendered
    assert "<b>Was sich ändert</b>" in rendered
    assert "Die <b>Brücke</b> zeigt jetzt <i>schreibt …</i> und sendet <i>formatierte</i> Antworten." in rendered
    assert "1. Formatierung\n   • <b>fett</b>, <i>kursiv</i>, <s>durchgestrichen</s>" in rendered
    assert "   • <code>inline &lt;code&gt; &amp; mehr</code>" in rendered
    assert "<blockquote>Hinweis: Die Prüfung läuft noch.\nBitte warten.</blockquote>" in rendered
    assert (
        '<pre><code class="language-python">def größe(a: int, b: int) -&gt; bool:\n'
        "    return a &lt; b and b &gt; 0 &amp; 1</code></pre>"
    ) in rendered
    assert "<pre>Prüfung  Ergebnis\n───────  ────────\nLint     grün\nTests    12 &lt; 13</pre>" in rendered
    assert '<a href="https://github.com/DFXswiss/agent/pull/907?tab=files&amp;x=1">den Pull Request</a>' in rendered
    shown = visible(REPORT)
    for literal in ("**", "##", "```", "~~", "](", "> Hinweis"):
        assert literal not in shown


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("a < b > c & d", "a &lt; b &gt; c &amp; d"),
        ("<b>not a tag</b>", "&lt;b&gt;not a tag&lt;/b&gt;"),
        ("&amp; stays literal", "&amp;amp; stays literal"),
        ("**Größe** über __Maß__", "<b>Größe</b> über <b>Maß</b>"),
        ("*kursiv* und _auch_", "<i>kursiv</i> und <i>auch</i>"),
        ("snake_case_name and file_name.py", "snake_case_name and file_name.py"),
        ("foo_bar baz_ end", "foo_bar baz_ end"),
        ("2 * 3 * 4 = 24", "2 * 3 * 4 = 24"),
        ("~~weg~~", "<s>weg</s>"),
        ("`x<y`", "<code>x&lt;y</code>"),
        ("`**not bold**`", "<code>**not bold**</code>"),
        ("###### klein", "<b>klein</b>"),
        ("# C#", "<b>C#</b>"),
        ("## Titel ##", "<b>Titel</b>"),
        ("***wichtig***", "<b><i>wichtig</i></b>"),
        ("___auch___", "<b><i>auch</i></b>"),
        ("see https://example.com/_foo_/bar*x*", "see https://example.com/_foo_/bar<i>x</i>"),
        ("see https://a.com/blob/`main`/x and more", "see https://a.com/blob/<code>main</code>/x and more"),
        ("https://a.com/```x```", "https://a.com/<code>x</code>"),
        ("**PR https://github.com/o/r/pull/1** done", "<b>PR https://github.com/o/r/pull/1</b> done"),
        ("_see https://example.com/a_", "<i>see https://example.com/a</i>"),
        ("see https://example.com/a.", "see https://example.com/a."),
        ("****x****", "<b>**x</b>**"),
        ("[a](https://x.com/?u,https://y.com)", '<a href="https://x.com/?u,https://y.com">a</a>'),
        ("[see https://y.com/_a_](https://x.com)", '<a href="https://x.com">see https://y.com/_a_</a>'),
        ("https://a.com/x_y_z and _it_", "https://a.com/x_y_z and <i>it</i>"),
        ("[https://a.com/_b_](https://a.com/_b_)", '<a href="https://a.com/_b_">https://a.com/_b_</a>'),
        ("#hashtag ohne Leerzeichen", "#hashtag ohne Leerzeichen"),
        ("- a\n* b\n+ c", "• a\n• b\n• c"),
        ("- a\n  - b\n    - c", "• a\n  • b\n    • c"),
        ("3. drei", "3. drei"),
        ("[Seite](http://example.com/a_b)", '<a href="http://example.com/a_b">Seite</a>'),
        ('[q](https://example.com/?q="x")', '<a href="https://example.com/?q=&quot;x&quot;">q</a>'),
        ("[mail](mailto:team@example.com)", '<a href="mailto:team@example.com">mail</a>'),
        ("[lokal](file:///etc/passwd)", "lokal"),
        ("[js](javascript:alert(1))", "[js](javascript:alert(1))"),
        ("[rel](docs/a.md)", "rel"),
        ("> zitat", "<blockquote>zitat</blockquote>"),
        ("a\n> eins\n>zwei\nb", "a\n<blockquote>eins\nzwei</blockquote>\nb"),
        ("```\nplain\n```", "<pre><code>plain</code></pre>"),
        ("~~~sh\nls\n~~~", '<pre><code class="language-sh">ls</code></pre>'),
        ("````\n```\ninner\n```\n````", "<pre><code>```\ninner\n```</code></pre>"),
        ('```bad"lang\nx\n```', "<pre><code>x</code></pre>"),
        ("```\nnot closed", "```\nnot closed"),
        ("run ```ls -la``` now", "run <code>ls -la</code> now"),
        ("| a | b |\n| c | d |", "| a | b |\n| c | d |"),
        ("x\x00y", "xy"),
    ],
)
def test_elements_and_escaping(written: str, expected: str) -> None:
    assert markup.html(written) == expected


@pytest.mark.parametrize(
    "written",
    [
        REPORT,
        "**a** _b_ ~~c~~ `d`",
        "> **fett im Zitat**",
        "- [link](https://example.com) **x**",
        "| x |\n|---|\n| <y> |",
    ],
)
def test_renderings_of_well_formed_markdown_parse_at_telegram(written: str) -> None:
    assert telegram_html(markup.html(written)) is not None


def test_a_wide_table_keeps_its_columns_aligned() -> None:
    table = "| Name | Wert |\n|:--|--:|\n| 漢字 | 1 |\n| a | 22 |"
    assert markup.html(table) == "<pre>Name  Wert\n────  ────\n漢字  1\na     22</pre>"


def test_a_short_answer_is_one_part() -> None:
    assert markup.parts("**hi**") == [markup.Part("<b>hi</b>", "**hi**")]
    assert markup.parts("") == []
    assert markup.parts("  \n ") == []


def test_plain_long_text_is_cut_where_split_text_cuts() -> None:
    text = "word " * 2000
    assert [part.plain for part in markup.parts(text)] == split_text(text)
    assert markup.split_markdown(text) == split_text(text)


def test_a_long_code_block_is_closed_and_opened_again_in_every_part() -> None:
    text = (
        "Einleitung\n\n```python\n" + "".join(f"x_{index} = a < b  # Zeile {index}\n" for index in range(600)) + "```\n"
    )
    found = markup.parts(text)
    assert found[0] == markup.Part("Einleitung\n\n", "Einleitung\n\n")  # the blank line is the preferred cut
    code_parts = found[1:]
    assert len(code_parts) >= 3
    for part in code_parts:
        assert part.html is not None
        assert units(part.html) <= TEXT_MAX_UNITS
        assert units(part.plain) <= TEXT_MAX_UNITS
        assert telegram_html(part.html) is not None
        assert part.html.count("<pre>") == part.html.count("</pre>") == 1
        assert part.plain.startswith("```python\n")
    for part in code_parts[:-1]:
        assert part.plain.endswith("\n```")
    assert code_parts[-1].plain.endswith("```\n")
    code = [line for part in found for line in part.plain.split("\n") if line.startswith("x_")]
    assert len(code) == 600
    assert code[0].startswith("x_0 ")
    assert code[-1].startswith("x_599 ")


def test_html_longer_than_its_markdown_is_cut_again_until_it_fits() -> None:
    """`<` escapes to four characters: a part of 4096 units of Markdown would be far over the bound as HTML, so it is
    cut smaller; no part's HTML is over the bound and nothing is lost."""
    text = ("a<b " * 900 + "\n") * 3
    found = markup.parts(text)
    assert all(part.html is not None and units(part.html) <= TEXT_MAX_UNITS for part in found)
    assert len(found) > len(markup.split_markdown(text))
    assert "".join(part.plain for part in found).replace(" ", "").replace("\n", "") == text.replace(" ", "").replace(
        "\n", ""
    )


def test_one_word_whose_html_is_too_long_is_cut_hard() -> None:
    """One word of `<` with no place to cut: its HTML (four units each) is over the bound, so it is cut at the bound of
    the smaller parts; each part's HTML fits."""
    text = "<" * 3000
    found = markup.parts(text)
    assert len(found) >= 3
    assert all(part.html is not None and units(part.html) <= TEXT_MAX_UNITS for part in found)
    assert "".join(part.plain for part in found) == text


def test_a_part_that_cannot_be_made_to_fit_goes_as_written() -> None:
    """A part whose HTML is over the bound and that cannot be cut smaller than the least part (16 units) goes as
    written, without a parse mode."""
    assert markup.parts("<" * 10, limit=16) == [markup.Part(None, "<" * 10)]
    assert markup.parts("a<" * 8, limit=16) == [markup.Part(None, "a<" * 8)]
    # 16 units whose HTML is 19: the smaller limit would be 5, below the least part
    assert markup.parts("<" + "a" * 15, limit=16) == [markup.Part(None, "<" + "a" * 15)]


def test_characters_outside_the_bmp_count_two_units_and_are_never_cut() -> None:
    text = "\N{GRINNING FACE}" * 3000
    found = markup.parts(text)
    assert [units(part.plain) for part in found] == [4096, 1904]
    assert "".join(part.plain for part in found) == text
    # one unit left before a character of two: it goes to the next part, the part stays within the bound
    odd = "a" + text
    found = markup.parts(odd)
    assert [units(part.plain) for part in found] == [4095, 1906]
    assert "".join(part.plain for part in found) == odd


def test_only_the_fence_line_fits_cuts_hard_without_reopening() -> None:
    """A fenced block whose fence line alone nearly fills a part: no progress by closing and reopening, so the part is
    cut at the bound and every character arrives in order."""
    for fence in ("```" + "x" * 28, "```" + "x" * 30):  # its line fills the room before the closing fence, or more
        text = fence + "\n" + "y" * 40 + "\n```"
        found = markup.split_markdown(text, limit=36)
        assert "".join(found) == text
        assert all(units(part) <= 36 for part in found)
        assert found[0].startswith(fence + "\n")
    assert found[0] == fence + "\n" + "yy"  # cut at the bound, without a fence of its own


def test_a_cut_inside_a_fence_with_room_reopens_it() -> None:
    text = "```\n" + "line\n" * 20 + "```"
    found = markup.split_markdown(text, limit=40)
    assert all(units(part) <= 40 for part in found)
    assert all(part.startswith("```\n") and part.rstrip().endswith("```") for part in found)
    assert sum(part.count("line") for part in found) == 20


def fences_balanced(part: str) -> bool:
    """Every fenced block the part opens it also closes."""
    return markup._open_fence(part + "\n") is None


def test_a_code_line_longer_than_a_part_keeps_the_block_and_the_prose_after_it() -> None:
    """A log line of 5000 characters in a code block, then prose with emphasis: the line is cut hard inside the block,
    which is closed at the end of each part and opened again; the prose after the block is prose again, rendered."""
    prose = "Summary: **all good**. " + "More **text** here. " * 260
    text = 'Here is the log:\n\n```json\n{"k":"' + "v" * 5000 + '"}\n```\n\n' + prose
    found = markup.parts(text)
    for part in found:
        assert part.html is not None
        assert units(part.html) <= TEXT_MAX_UNITS
        assert units(part.plain) <= TEXT_MAX_UNITS
        assert fences_balanced(part.plain)
        assert telegram_html(part.html) is not None
    code = [part for part in found if part.plain.startswith("```json\n")]
    assert len(code) >= 2  # the line cut hard, and cut again where the HTML of a part is over the bound
    assert all(part.html is not None and part.html.startswith('<pre><code class="language-json">') for part in code)
    after = [part for part in found if "Summary" in part.plain or "More" in part.plain]
    assert after
    for part in after:
        assert "```" not in part.plain
        assert part.html is not None
        assert "**" not in part.html
        assert "<b>text</b>" in part.html
    assert "".join(part.plain for part in found).count("v") == 5000


def test_an_indented_code_block_with_a_long_line_gives_no_empty_part() -> None:
    """A code block inside a list item (an indented fence) right after a cut at a blank line, whose first line is longer
    than a part: no part is only the fence line - every part shows text, parses at Telegram and keeps the block."""
    text = "Steps:\n\n" + "prose word " * 380 + "\n\n   ```bash\n" + "echo " + "x" * 5000 + "\n   ```\n\nDone **ok**."
    found = markup.parts(text)
    for part in found:
        assert part.html is not None
        shown = telegram_html(part.html)
        assert shown is not None
        assert shown.strip()
        assert fences_balanced(part.plain)
    assert "".join(part.plain for part in found).count("x") == 5000
    assert found[-1].html is not None
    assert "<b>ok</b>" in found[-1].html


def test_an_indented_fence_that_makes_no_progress_is_cut_hard() -> None:
    text = "  ```\n" + "y" * 60 + "\n  ```"
    found = markup.split_markdown(text, limit=30)
    assert all(units(part) <= 30 for part in found)
    assert all(fences_balanced(part) for part in found)
    assert found[0].startswith("  ```\nyyy")
    assert "".join(found).count("y") == 60


PIECES = (
    "word ",
    "**bold** ",
    "_it_ ",
    "`a<b` ",
    "~~s~~ ",
    "\n",
    "\n\n",
    "- item\n",
    "  - nested\n",
    "# Head **x**\n",
    "> quote\n",
    "```\n",
    "   ```py\n",
    "~~~\n",
    "x < y & z\n",
    "[l](https://e.com/a?b=1&c=2) ",
    "https://e.com/x_y`k`/z ",
    "**https://e.com/b** ",
    "| a | b |\n|---|---|\n| 1 | 2 |\n",
    "\N{GRINNING FACE}",
    "ä",
    "y" * 40,
)


@pytest.mark.parametrize("seed", range(40))
def test_random_markdown_gives_parts_telegram_accepts(seed: int) -> None:
    """Seeded random Markdown of every element at small limits: every part within the bound in both forms, its HTML
    parsed by Telegram with text to show (or it is refused as unparsable and goes as written), and no letter of the
    text lost (the parts add only fence lines)."""
    chooser = random.Random(seed)
    text = "".join(chooser.choice(PIECES) for _ in range(chooser.randint(20, 120)))
    limit = chooser.randint(16, 200)
    found = markup.parts(text, limit=limit)
    for part in found:
        assert units(part.plain) <= limit
        if part.html is not None:
            assert units(part.html) <= limit
            assert "\x00" not in part.html  # no placeholder of held code is left
            shown = telegram_html(part.html)
            assert shown is None or shown.strip()  # unparsable goes as written (the mirror's fallback)
    joined = "".join(part.plain for part in found)
    for letter in ("w", "b", "x", "y", "z", "l", "ä", "\N{GRINNING FACE}"):
        assert joined.count(letter) >= text.count(letter)


def test_a_backtick_fence_line_with_a_further_backtick_opens_no_block() -> None:
    """As CommonMark reads it: such a line is inline code, so no block opens and nothing is closed for it."""
    assert markup._fence("```a`b") is None
    assert markup._fence("~~~a`b") == ("~~~", "a`b")
    assert markup._open_fence("```a`b\nmore\n") is None
    found = markup.split_markdown("```a`b\n" + "z " * 30, limit=20)
    assert found[0] == "```a`b\n"  # cut at its line break like any text: no closing fence added
    assert "".join(found) == "```a`b\n" + "z " * 30


def test_a_fence_line_cut_before_its_end_opens_no_block() -> None:
    """A line that starts like a fence but is cut at the bound before its end is no fence line of the part: it is cut
    there without a closing fence."""
    assert markup.split_markdown("```" + "y" * 50, limit=36) == ["```" + "y" * 33, "y" * 17]


def test_a_part_with_nothing_to_show_goes_as_written() -> None:
    assert markup.parts("```\n```") == [markup.Part(None, "```\n```")]
    assert markup.parts("``` \n\n```") == [markup.Part(None, "``` \n\n```")]


def test_a_block_closed_before_the_cut_is_no_open_block() -> None:
    text = "```\ncode\n```\n" + "word " * 20
    found = markup.split_markdown(text, limit=40)
    assert found[0].startswith("```\ncode\n```")
    assert all(fences_balanced(part) for part in found)
    assert sum(part.count("```") for part in found) == 2  # nothing closed or opened in addition


def test_a_cut_that_moves_out_of_the_block_adds_no_fence() -> None:
    """The cut first falls inside a block that opens late in the window; the smaller window for the closing fence moves
    it before that block: the part ends there without a fence of its own."""
    text = "a" * 30 + "\n" + "```\n" + "b" * 40 + "\n```"
    found = markup.split_markdown(text, limit=38)
    assert found[0] == "a" * 30 + "\n"
    assert all(fences_balanced(part) for part in found)


def test_a_link_whose_target_holds_code_keeps_its_label() -> None:
    assert markup.html("[x](https://a.com/`b`)") == "x"


def test_a_heading_with_bold_is_bold_once() -> None:
    assert markup.html("# Title **bold**") == "<b>Title bold</b>"


def test_the_limit_must_hold_a_fence() -> None:
    with pytest.raises(ValueError, match="the limit"):
        markup.split_markdown("x", limit=15)


def test_escape() -> None:
    assert markup.escape("<a href='x'>&</a>") == "&lt;a href='x'&gt;&amp;&lt;/a&gt;"
