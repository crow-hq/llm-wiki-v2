# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Keys and passwords that a form gives away, masked before a text is saved or read by a model."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import re

MASK = "[masked]"

# The start a service gives its keys, kept (it says whose the key was), and the rest. Only starts that belong to keys: this runs on what
# the memory's tools give too, where an id or a path taken for a key would be lost.
_KEY = re.compile(
    r"(?<![A-Za-z0-9_])(?:"
    r"(?P<a>sk-|[sr]k_(?:live|test)_|whsec_|xai-|gsk_|pplx-|nvapi-|r8_|hf_|npm_|pypi-|gh[pousr]_|github_pat_|gl(?:pat|dt|rt|ptt)-|"
    r"xox[abeoprs]-|xapp-|ya29\.|GOCSPX-|do[op]_v1_|shp(?:at|ca|pa|ss)_|sq0[a-z]{3}-|lin_api_|figd_|ntn_|dckr_pat_|tskey-|HRKU-|AIza)"
    r"(?P<tail>[A-Za-z0-9_-]{16,})"
    r"|(?P<b>AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])"
    r"|(?P<c>SG\.)[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"
    r"|(?<!/)(?P<d>eyJ)[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    r"|(?P<f>[0-9]{8,10}:)AA[A-Za-z0-9_-]{33}(?![A-Za-z0-9_-])"
    r"|(?P<e>[Bb]earer )(?P<bearer>[A-Za-z0-9_.~+/-]{20,}=*)"
    r")"
)
_RUN = re.compile(r"(?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z0-9]{10,}")  # letters and digits in one piece: no word, no name in parts
_PRIVATE = re.compile(r"(-----BEGIN [A-Z ]{0,40}PRIVATE KEY(?: BLOCK)?-----)[^-]{1,20000}(-----END)")
# scheme://user:password@host; curl -u user:password; ?api_key=…
_ADDRESS = re.compile(r"(://[^\s/:@\[\]]{0,200}:)([^\s/@]{1,300})(?=@[\w\[])")
_CURL = re.compile(r"(\bcurl\b[^\n]{0,300}?\s(?:-u|--user)[ =]?[\"']?[^\s:\"']{1,200}:)([^\s\"']{1,300})")
_QUERY = re.compile(r"([?&](?:api_?key|access_?token|auth_?token|client_?secret|token|secret|password)=)([^&\s)\"'<>\];,]{8,300})", re.I)
_AWS = re.compile(r"(?<![A-Za-z0-9/+])(?=[A-Za-z/+]*[0-9])(?![0-9a-fA-F]{40})[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+=])")  # the one of an AKIA id
_HOLE = re.compile(  # what a guide writes where the value goes
    r"[<{\[%$*].*|(?:my|your|the|some)?[-_]?(?:db)?[-_]?(?:pass(?:word)?|passwd|pwd|pw|secret|token|key|api[-_]?key)|"
    r"x{3,}|\.{2,}|…|change[-_]?me", re.I
)
_STARTS = (  # most texts have none of these: a quick look
    "sk-", "sk_", "rk_", "whsec_", "xai-", "gsk_", "pplx-", "nvapi-", "r8_", "hf_", "npm_", "pypi-", "ghp_", "gho_", "ghu_", "ghs_",
    "ghr_", "github_pat_", "glpat-", "gldt-", "glrt-", "glptt-", "xox", "xapp-", "ya29.", "GOCSPX-", "dop_", "doo_", "shp", "sq0",
    "lin_api_", "figd_", "ntn_", "dckr_pat_", "tskey-", "AIza", "AKIA", "ASIA", "SG.", "HRKU-", "eyJ", "earer ", ":AA",
)


def masked(text: str) -> str:
    """`text` with `[masked]` in place of each key whose form says what it is: a key that starts as a known service's do, a private key, a
    signed token, the password in an address or in a `curl` command. What a guide writes where a value goes (`<token>`, `$PASSWORD`) stays.
    A password written in plain words is not seen: nothing in its form tells it from the rest."""
    if "PRIVATE KEY" in text:
        text = _PRIVATE.sub(lambda m: f"{m[1]}{MASK}{m[2]}", text)
    for form, sign in ((_ADDRESS, "@"), (_CURL, "curl"), (_QUERY, "=")):
        if sign in text:
            text = form.sub(_value, text)
    if not any(start in text for start in _STARTS):
        return text
    found = _KEY.sub(_key, text)
    return _AWS.sub(MASK, found) if f"AKIA{MASK}" in found or f"ASIA{MASK}" in found else found


def _value(m: re.Match[str]) -> str:
    user = m[1][3:-1] if m[1].startswith("://") else None  # postgres:postgres is the default a guide gives, no secret
    return m[0] if _HOLE.fullmatch(m[2]) or m[2] == user else m[1] + MASK


def _key(m: re.Match[str]) -> str:
    said = m["tail"] or m["bearer"]
    if said is not None and not _RUN.search(said):
        return m[0]
    return f"{m['a'] or m['b'] or m['c'] or m['d'] or m['f'] or m['e']}{MASK}"
