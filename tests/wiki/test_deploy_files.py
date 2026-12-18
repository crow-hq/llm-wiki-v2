# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The files that deploy the wiki: what Docker publishes, what the workflows run, what the security policy supports."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import re
from pathlib import Path

from llmw2 import __version__

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))


def test_docker_compose_publishes_the_port_on_this_machine_unless_told_otherwise() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert '"${OKF_HOST:-127.0.0.1}:${OKF_PORT:-8000}:8000"' in compose
    assert re.search(r"^\s+OKF_ALLOWED_HOSTS: \${OKF_ALLOWED_HOSTS:-localhost}", compose, re.MULTILINE)
    assert "no login" in compose  # the file says how to open it, and that doing so needs a proxy with one


def test_the_starter_env_file_says_how_to_open_the_wiki_to_a_network() -> None:
    env = (ROOT / ".env.example").read_text(encoding="utf-8")

    assert "OKF_HOST=0.0.0.0" in env and "OKF_ALLOWED_HOSTS=" in env and "reverse proxy" in env


def test_every_action_of_the_release_and_ci_workflows_is_pinned_to_a_commit() -> None:
    uses = [
        (workflow.name, line.strip())
        for workflow in (ROOT / ".github" / "workflows" / name for name in ("ci.yml", "release.yml"))
        for line in workflow.read_text(encoding="utf-8").splitlines()
        if "uses:" in line
    ]

    assert uses
    assert [u for u in uses if not re.search(r"@[0-9a-f]{40}\s+# v\d", u[1])] == []


def test_twine_runs_at_a_pinned_version() -> None:
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")

    assert re.search(r"uvx --from \"twine==\d+(\.\d+)+\" twine", release)
    assert "uvx twine" not in release


def test_the_security_policy_supports_the_current_line() -> None:
    policy = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    line = ".".join(__version__.split(".")[:2]) + ".x"

    assert f"| {line} | yes |" in policy
