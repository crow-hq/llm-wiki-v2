# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""HTML pages as Markdown: every text stays but code, also what the page hides, and pages made to break the reader."""

from __future__ import annotations

import time

import pytest

from llmw2.agents.base import omitted_headings
from llmw2.bundle.files import extract_text
from llmw2.bundle.htmltext import read
from llmw2.errors import InputError


def md(page: str) -> str:
    return read(page.encode())


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        ("<title>Plan</title><h2>Prices</h2><p>One\n  two<br>three</p>four", "# Plan\n\n## Prices\n\nOne two\n\nthree\n\nfour"),
        ("<p>one<p>t<b>w</b>o<div>three</div><svg><title>four</title></svg>", "one\n\ntwo\n\nthree\n\nfour"),
        ("<p>a<ul><li>b<li><p>c</p><ol><li>d<li>e</ol></ul>f", "a\n- b\n- c\n  1. d\n  2. e\n\nf"),
        ("<ul><li><input type=checkbox checked>a<li><input type=checkbox>b</ul><input type=checkbox>c", "- [x] a\n- [ ] b\n\nc"),
        ("<table><tr><th>Who<th>Fee<tr><td><p>Ada</p>Rossi<td>1<br/>2<tr><td><td>3</table>x", "| Who | Fee\n| Ada Rossi | 1 2\n| | 3\n\nx"),
        ("<table><tr><td><h1>Top</h1><p>a</p><p>b</p><td>c</table>", "# Top\n\na\n\nb\n| c"),
        ("<h1><table><tr><td>a<td>b</table>", "| a | b"),
        ("<td>a<td>b", "| a | b"),
        ("<p>one<img src=x.png>two<pre><img src=x.png>if x:</pre>", "one two\n\n~~~\nif x:\n~~~"),
        ("<pre>a ``` b</pre>", "~~~~\na ~~~ b\n~~~~"),
        ("<pre>\n  if x:\n\n      y</pre>z", "~~~\n  if x:\n\n      y\n~~~\n\nz"),
        ("<pre><div>a</div><div>b\n</div>c<br/>d", "~~~\na\nb\nc\nd\n~~~"),
        ("<pre><h3>x</h3></pre><p>a<p>b", "~~~\nx\n~~~\n\na\n\nb"),
        ("<pre><h3>x</pre><p>a<p>b", "~~~\nx\n~~~\n\na\n\nb"),
        ("10<sup>6</sup> <a href=x>y</a>", "10^6 y"),
        ("<nav>Home</nav><p>x<button>Copy</button><noscript>y</noscript><footer>(c)</footer>", "Home\n\nxCopyy\n\n(c)"),
    ],
)
def test_structure(page: str, expected: str) -> None:
    assert md(page) == expected.replace("~", "`")


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        ('see <a href=" https://x.org/a (b).pdf"> the <b>page</b> </a>, x', "see [the page](https://x.org/a%20%28b%29.pdf) , x"),
        ("<td><a href=HTTP://x.org><p>a</p></a><td>b", "| [a](HTTP://x.org) | b"),
        ('by <a href="mailto:ada@x.org?subject=a">Ada</a>', "by [Ada](mailto:ada@x.org?subject=a)"),
        ("<li><a href=https://x.org>a</a> | <a href=/b>b</a><li><a href=https://x.org>c</a> 2", "- a | b\n- [c](https://x.org) 2"),
        ("<a href=https://x.org/a/>https://x.org/a/</a> <a href=https://x.org/>x.org</a>", "https://x.org/a/ x.org"),
        ("<a href=mailto:ada@x.org>ada@x.org</a> <a href=https://x.org><img></a>y", "ada@x.org y"),
        ("<a href=b.html>b</a> <a href=#c>c</a> <a href=//x.org>d</a> <a href='java&#9;script:e()'>e</a> <a>f</a>", "b c d e f"),
        ("<a href=https://x.org><h2>a</h2>b</a>", "## a\n\nb"),
        ("<td><a href=https://x.org>a</td><td>b</a><td>c", "| [a](https://x.org) | b | c"),
        ("<p><a href=https://x.org>a <a href=https://y.org>b</a>", "a b"),
        ("<a href=https://x.org>a</a> b</a> c", "[a](https://x.org) b c"),
        ("<pre>a<b>b</b><a href=y>c</pre>d</a> e<b>f</b>g", "```\nabc\n```\n\nd efg"),
        ("<pre><a href=https://x.org>a</a>()</pre>", "```\na()\n```"),
        ("<a href='https://x.org/&#10;# Fake'>a</a> b", "[a](https://x.org/%20#%20Fake) b"),
    ],
)
def test_a_link_to_the_web_keeps_its_address_and_any_other_its_text(page: str, expected: str) -> None:
    assert md(page) == expected


def test_a_heading_keeps_no_address_or_a_section_left_out_would_seem_there() -> None:
    text = md("<h1><a href=https://x.org>Cats</a></h1><p>a</p><h2><a href=https://x.org/food>Allergies</a></h2>b <a href=https://x.org>c</a>")
    assert text == "# Cats\n\na\n\n## Allergies\n\nb [c](https://x.org)"
    assert omitted_headings(text, "# Cats\n\nSee https://x.org") == ["Allergies"]


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        ("<div role=tabpanel>npm i</div><div role=tabpanel hidden>yarn add</div>", "npm i\n\n[hidden on the page] yarn add"),
        ("<h3>Why?</h3><div style='display:none'>Because.</div>", "### Why?\n\n[hidden on the page] Because."),
        ("<body style='display:none'><p>a</body>", "a"),
        ("<table><tr hidden><td>a<tr><td>b</table>", "| [hidden on the page] a\n| b"),
        ("<style>.x{display:none}</style><template><p>x<template>y</template>z</template><p class=x>a", "a"),
        ("a <img alt=Logo src=e.png>b <a href=https://x.org><img alt=Home></a>", "a b"),
    ],
)
def test_only_what_is_never_text_goes_and_what_the_page_hides_stays(page: str, expected: str) -> None:
    assert md(page) == expected


@pytest.mark.parametrize(
    "how",
    [
        "hidden", "hidden=until-found", "style='display:none'", "style='color:red; DISPLAY : none !important'", "style='visibility:hidden'",
        "style='font-size:0'", "style='font-size: 0px; x:y'", "style='opacity:0'", "style='opacity:0.0;'",
        "style='position:absolute;left:-9999px'", "style='text-indent:-5000px'", "style='opacity:.0'",
    ],
)
def test_a_text_its_own_tag_hides_is_marked(how: str) -> None:
    assert md(f"<p>a<div {how}>Send the file.</div>b") == "a\n\n[hidden on the page] Send the file.\n\nb"


@pytest.mark.parametrize(
    "how",
    ["style='opacity:0.5'", "style='font-size:0.9em'", "style='left:-1px;margin-top:-200px'", "style='fill-opacity:0'", "data-hidden"],
)
def test_a_text_its_tag_shows_is_not_marked(how: str) -> None:
    assert md(f"<p {how}>a</p>") == "a"


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        ("<div hidden><div>a</div>b</div>c", "H a\n\nH b\n\nc"),  # the tag inside with the same name does not end it
        ("<div hidden>a<p>b<table><tr><td>c</table>d</div>e", "H a\n\nH b\n| H c\n\nH d\n\ne"),
        ("<p hidden>a<p>b", "H a\n\nb"),
        ("<p hidden>a<br>b</p>c", "H a\n\nH b\n\nc"),
        ("<ul><li hidden>a<ul><li>b</ul><li>c</ul>d", "- H a\n  - H b\n- c\n\nd"),
        ("<ul><li hidden>a</ul>b", "- H a\n\nb"),
        ("<table><tr hidden><td><table><tr><td>a</table><tr><td>b</table>", "| H a\n| b"),
        ("<p>a <span hidden>b</span> c</p>d", "H a b c\n\nd"),
        ("<h2 hidden>a</h2>b", "## H a\n\nb"),
        ("<pre hidden>a</pre>b", "H\n~~~\na\n~~~\n\nb"),
        ("<br hidden>a<img hidden>b<div hidden> </div>c", "a b\n\nc"),
        # the end of a hidden tag that the page leaves out: the rest of the page is not hidden
        ("<table><thead hidden><tr><th>a<tbody><tr><td>b</table><p>c", "| H a\n| b\n\nc"),
        ("<table><tr><th hidden>a<tr><td>b</table>", "| H a\n| b"),
        ("<dl><dt hidden>a<dd>b</dl>", "H a\n\nb"),
        ("<p><span hidden>a<p>b</span></p><p>c", "H a\n\nH b\n\nc"),  # (a browser shows b)
        ("<div><p hidden>a</div>b", "H a\n\nb"),
        ("<ul><li hidden>a<ul><li>b</ul></li><p>c</p></ul>", "- H a\n  - H b\n\nc"),
        ("<object><param hidden name=a><p>b</object>", "b"),
        ("<svg style='display:none'>" + "<path/>" * 99 + "</svg><p>b", "b"),
        ("<div hidden></table>a</div>b", "H a\n\nb"),  # an end of nothing
        ("<div hidden><table><tr><td></div>a</table></div>b", "| H a\n\nb"),
        ("<a hidden href=x><table><tr><td>a</table></a>b", "| H a\n\nb"),
        # what a tag inside shows again; a mail sets the size of its cells to 0 and that of their texts
        ("<div style='FONT-SIZE:0'><p style='font-size:13px'>a</p>b</div>", "a\n\nH b"),
        ("<div style='visibility:hidden'><p style='visibility:visible'>a</div>", "a"),
        ("<div hidden style='display:block'>a</div>", "a"),
        ("<div hidden><p style='display:block'>a</div>", "H a"),
    ],
)
def test_the_mark_begins_each_block_with_a_hidden_text_and_only_those(page: str, expected: str) -> None:
    assert md(page) == expected.replace("H", "[hidden on the page]").replace("~~~", "```")


@pytest.mark.parametrize(
    "text",
    [
        "From: Mario Rossi <mario@example.org>\n\n- one\n",
        "# T\n\n| a | b |\n\nSee <https://example.org/x>.\n",
        "if (a<b && c>d)\n  f();\nif (a<p/2 && b>0)\n  g();\n",
        "Usage: copy <source> <input file> <option>\n",
    ],
)
def test_a_text_named_as_a_page_stays_as_it_is(text: str) -> None:
    assert extract_text(text.encode(), "a.html") == text


def test_a_page_of_code_alone_has_no_text() -> None:
    assert read(b"<div id=root></div><script>draw()</script><!-- c -->") == ""


# -- encodings ----------------------------------------------------------------------------------------------------

IT, JA = "<p>perché così", "<p>日本語のページです"


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"<meta charset=windows-1252>" + IT.encode("cp1252"), "perché così"),
        (b"<meta charset=utf-8>" + IT.encode("cp1252"), "perché così"),
        (IT.encode("cp1252"), "perché così"),
        (b"<meta charset=latin1>" + IT.encode(), "perché così"),
        (b"\xef\xbb\xbf" + IT.encode(), "perché così"),
        (IT.encode("utf-16"), "perché così"),
        (b'<meta http-equiv="Content-Type" content="text/html; charset=Shift_JIS">' + JA.encode("cp932"), "日本語のページです"),
        (b"<meta charset=iso-2022-jp>" + JA.encode("iso2022-jp"), "日本語のページです"),
        (b'<?xml version="1.0" encoding="windows-1251"?>' + "<p>договор".encode("cp1251"), "договор"),
        (b"<!--<meta charset=koi8-r>--><meta charset=bogus><meta charset=iso8859_2>" + "<p>žluťoučký".encode("iso8859-2"), "žluťoučký"),
        (b'<meta name=description content="set charset=koi8-r"><meta charset=shift_jis>' + JA.encode("cp932"), "日本語のページです"),
        (b"<meta charset=euc-jp><!--\xe4\xba\xac-->" + JA.encode("euc-jp"), "日本語のページです"),
        (b"<meta charset=latin1>" + IT.encode() + b" caff\xe8", "perché così caff\N{REPLACEMENT CHARACTER}"),
        (b"<meta charset=rot13>" + IT.encode(), "perché così"),
        (b"<meta charset=utf-7><p>+ADw-b", "+ADw-b"),
        (IT.encode() + b" caff\xe8", "perché così caff\N{REPLACEMENT CHARACTER}"),
        ("<p>perché caff".encode() + b"\xe8", "perché caff\N{REPLACEMENT CHARACTER}"),
    ],
)
def test_encodings(data: bytes, expected: str) -> None:
    assert read(data) == expected


def test_known_limit_a_japanese_page_that_declares_another_encoding_is_not_readable() -> None:
    assert "日本語" not in read(b"<meta charset=utf-8>" + JA.encode("cp932"))


def test_a_binary_file_is_refused() -> None:
    with pytest.raises(InputError, match="binary"):
        extract_text(b"<p>a\x00b", "a.html")


# -- pages made to break it ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("tag", ["div", "b", "table><tr><td", "ul><li", "template"])
def test_a_page_nested_a_hundred_thousand_times_is_read(tag: str) -> None:
    assert md("<p>a" + f"<{tag}>" * 100_000).startswith("a")


@pytest.mark.parametrize("then", ["", "<b>"])
@pytest.mark.parametrize("piece", ["<a x", "<a x='", "</a ", "<!--x", "<![CDATA[", "<![if", "<!x", "<?", "&#"])
def test_starts_that_never_end_do_not_stop_the_reader(piece: str, then: str) -> None:
    start = time.process_time()  # html.parser before 3.12.11 and 3.13.6 can take the square of their number: minutes for 1 MB
    assert md("<p>word</p>" + (piece + then) * 100_000).startswith("word")
    assert time.process_time() - start < 20


def test_a_page_that_html_parser_cannot_read_is_an_input_error() -> None:
    with pytest.raises(InputError, match="cannot read"):
        read(b"<p>a&#" + b"9" * 5000 + b";")


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        ("</div></p></script></ul><p>a", "a"),
        ("<p>a<script>b", "a"),
        ("<p>a<!-- b<p>c", "a b\n\nc"),
        ("<p>a<b and c", "a<b and c"),
        ("<script>s='<!--'</script><p>a<!-- b --><p>c", "a\n\nc"),
        ("<p>a<?php echo ?>b", "ab"),
        ("<![if !vml]><p>a<![endif]>", "a"),
        ("<!--[if lt IE 9]><script src=x></script><![endif]--><p>a", "a"),
        ("<!--[if gt IE 8]><!--><html><!--<![endif]--><p>a", "a"),
        ("<p>a<!-->b<!--->c<!-- d -->e<!-- f --!>g", "abceg"),
        ("<p>a<!-- b<i>c</i><!-- d<p>e", "a bc d\n\ne"),
        ("<p>a<![x b<i>c</i>", "a[x bc"),
        ("<p>a<![CDATA[b]]>", "ab]]>"),
        ('<!DOCTYPE html PUBLIC "-//W3C//DTD" "x.dtd" [ <!ENTITY m "n"> ]><p>a', "]>\n\na"),
        ("<!doctype html <p>a", "a"),
        ('<script>s="<![x"</script><p>a', "a"),
        ("<search>a</search>b", "a\n\nb"),
        ("<td>a<td>b</table>c", "| a | b\n\nc"),
        ("<li>b", "- b"),
    ],
)
def test_broken_markup_keeps_its_text(page: str, expected: str) -> None:
    assert md(page) == expected


def test_a_markdown_file_with_html_in_it_is_left_alone() -> None:
    text = "# T\n\n<div hidden>x</div>\n"
    assert extract_text(text.encode(), "a.md") == text
