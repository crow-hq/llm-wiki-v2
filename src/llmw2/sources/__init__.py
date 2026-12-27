# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Sources that feed the wiki and keep it in step: the connector protocol, `sync`, and a local-folder connector."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from llmw2.sources.base import Change, ChangeBatch, SourceConnector
from llmw2.sources.local import LocalFolderSource
from llmw2.sources.notes import ImportReport, import_notes
from llmw2.sources.sync import SyncReport, documents, estimate, sync

__all__ = [
    "Change",
    "ChangeBatch",
    "ImportReport",
    "LocalFolderSource",
    "SourceConnector",
    "SyncReport",
    "documents",
    "estimate",
    "import_notes",
    "sync",
]
