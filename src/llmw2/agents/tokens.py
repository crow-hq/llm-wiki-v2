# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""An upper bound of the tokens of a text, from the text alone, with no tokenizer: what keeps the prompt of an answer within the window
of a model that cuts the start of a prompt in silence (Ollama). The bound is never under the count of the tokenizers of Granite 4.1,
Gemma 4 and MiniCPM5 on the texts of `tests/wiki/data` (30 languages and kinds of text, `benchmarks/token_counts` makes the counts), nor on
the 2,147 prompts of the answer measured with them. It is not tight: on English or Italian prose it is 1.4 to 1.7 times what they count.

A kind of text it does not cover is a known limit: the tests say which.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import math
import re

TOKENS_PER_PIECE = 1.6  # a run of letters, a digit or a mark: up to this many tokens (the most measured is 1.5, on Italian)
CHARS_PER_TOKEN = 3.5  # no tokenizer packs more characters than this in a token over a text of English
FOREIGN_CHARS_PER_TOKEN = 2.0  # a Latin text of another language, with no accent to tell it by (Dutch, Italian without accents)
ACCENTED_CHARS_PER_TOKEN = 2.0  # Latin text with a few accented letters (Italian, French, Spanish, German)
HEAVY_ACCENT_CHARS_PER_TOKEN = 1.7  # Latin text of many (Czech, Polish, Turkish: over HEAVY_SHARE of its letters)
ACCENTED_SHARE = 0.003  # the share of non-ASCII letters from which a Latin text counts as accented
HEAVY_SHARE = 0.05
ENGLISH_SHARE = 0.10  # a Latin text with less function words of English than this share of its words (and 20 words at least) is foreign
LONG_RUN = 13  # an unbroken run of letters and digits this long (a hash, a base64 block, an identifier) is counted by its characters
DIGIT_TOKENS, LONG_CHAR_TOKENS = 1.0, 0.85  # in it, a digit takes a token (Gemma's) and another character up to this many
WIDE_FROM = 0x0370  # from Greek on, a character takes up to this many tokens (a byte-level BPE takes more than one for it)
WIDE_TOKENS = 1.5
ASTRAL_FROM = 0x10000  # emoji and the rare ideographs: up to 4 bytes, a token for each in the worst case
ASTRAL_TOKENS = 4.0

_PIECE = re.compile(r"[^\W\d_]+|\d|[^\w\s]|_")
_RUN = re.compile(rf"[^\W_]{{{LONG_RUN},}}|(?:(?![^\W_]{{{LONG_RUN},}})\S)+")
_WORDY = re.compile(r"[^\W_]+")  # letters and digits only
_WORD = re.compile(r"[a-z']+")
_ENGLISH = frozenset(
    (
        "the", "of", "and", "to", "in", "is", "that", "for", "it", "as", "was", "with", "on", "by", "are", "at", "from", "be", "this",
        "not",
        "or", "an", "his", "her", "their", "which", "have", "has", "were", "had", "but", "they", "you", "we", "he", "she", "its", "also",
        "been", "who", "will", "would", "can",
    )
)


def token_bound(text: str) -> int:
    """A number of tokens the text does not exceed in any of the tokenizers measured (see the module's text)."""
    if not text:
        return 0
    wide, latin, per = 0.0, text, CHARS_PER_TOKEN
    if not text.isascii():
        wide = sum(ASTRAL_TOKENS if ord(c) >= ASTRAL_FROM else WIDE_TOKENS for c in text if ord(c) >= WIDE_FROM)
        latin = "".join(c if ord(c) < WIDE_FROM else " " for c in text)
        if letters := [c for c in latin if c.isalpha()]:
            share = sum(ord(c) >= 0x80 for c in letters) / len(letters)
            if share > ACCENTED_SHARE:
                per = HEAVY_ACCENT_CHARS_PER_TOKEN if share > HEAVY_SHARE else ACCENTED_CHARS_PER_TOKEN
    if per == CHARS_PER_TOKEN and _foreign(latin):
        per = FOREIGN_CHARS_PER_TOKEN
    pieces = 0.0
    for run in _RUN.findall(latin):
        if _WORDY.fullmatch(run) and len(run) >= LONG_RUN:
            digits = sum(c.isdigit() for c in run)
            pieces += (DIGIT_TOKENS * digits + LONG_CHAR_TOKENS * (len(run) - digits)) / TOKENS_PER_PIECE
        else:
            pieces += len(_PIECE.findall(run))
    return math.ceil(max(TOKENS_PER_PIECE * pieces, len(latin) / per) + wide)


def _foreign(text: str) -> bool:
    """Whether a text of letters and words (not data) is of no English: under ENGLISH_SHARE of its words are function words of English."""
    words = _WORD.findall(text.lower())
    if len(words) < 20:
        return False
    marks = sum(1 for c in text if not c.isspace() and not c.isalpha())
    shown = sum(1 for c in text if not c.isspace())
    return marks / max(1, shown) < 0.4 and sum(w in _ENGLISH for w in words) / len(words) < ENGLISH_SHARE
