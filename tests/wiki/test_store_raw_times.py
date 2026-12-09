# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What a raw copy says of when its text happened and when its version was made (`event_at`, `event_day`, the time its original was
changed, the time it was filed), and nothing when it does not say or cannot be read."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from pathlib import Path

import pytest

from llmw2 import Origin
from llmw2.bundle.store import WikiStore


@pytest.fixture
def store(bundle: Path) -> WikiStore:
    wiki = WikiStore(bundle, actor="llmw2/test")
    wiki.init()
    return wiki


def test_the_event_time_a_raw_copy_was_saved_with_is_read_back(store: WikiStore) -> None:
    raw = store.save_raw("Text.", title="Memo", resource=None, event_at="2026-03-01T10:00:00.000000+00:00")

    assert store.raw_event_at(raw) == "2026-03-01T10:00:00.000000+00:00"


def test_a_raw_copy_with_no_event_time_or_none_at_all_has_no_event_time(store: WikiStore) -> None:
    raw = store.save_raw("Text.", title="Memo", resource=None)

    assert store.raw_event_at(raw) is None
    assert store.raw_event_at("/raw/not-there.md") is None


def test_the_day_an_event_happened_is_read_from_the_raw_copy_and_a_copy_with_none_has_none(store: WikiStore) -> None:
    dated = store.save_raw("Text.", title="Dated", resource=None, event_at="2026-03-01T23:30:00.000000+00:00", event_day="2026-03-02")
    plain = store.save_raw("Other text.", title="Plain", resource=None)

    assert store.raw_day(dated) == "2026-03-02"
    assert store.raw_day(plain) is None
    assert store.raw_day("/raw/not-there.md") is None


@pytest.mark.parametrize("path", ["/notes/a.md", "/raw/../index.md", "raw/a.md"])
def test_the_day_is_asked_of_a_raw_copy_only_never_of_another_file_or_a_path_out_of_the_folder(store: WikiStore, path: str) -> None:
    assert store.raw_day(path) is None


def test_the_version_time_of_a_copy_is_when_its_original_was_last_changed_in_utc(store: WikiStore) -> None:
    origin = Origin("local", "", "a.txt", modified="2026-05-04T12:20:30+02:00")
    raw = store.save_raw("Text.", title="Report", resource=None, origin=origin)

    assert store.raw_version_at(raw) == "2026-05-04T10:20:30"


def test_a_modified_time_with_no_zone_is_taken_as_utc_and_z_is_utc(store: WikiStore) -> None:
    naive = store.save_raw("One.", title="One", resource=None, origin=Origin("local", "", "1", modified="2026-05-04T10:20:30"))
    zulu = store.save_raw("Two.", title="Two", resource=None, origin=Origin("local", "", "2", modified="2026-05-04T10:20:30Z"))

    assert store.raw_version_at(naive) == store.raw_version_at(zulu) == "2026-05-04T10:20:30"


def test_a_modified_time_that_is_not_a_time_gives_no_version_time(store: WikiStore) -> None:
    raw = store.save_raw("Text.", title="Report", resource=None, origin=Origin("local", "", "a.txt", modified="last tuesday"))

    assert store.raw_version_at(raw) is None


def test_a_copy_with_an_original_that_says_no_time_or_a_resource_has_no_version_time(store: WikiStore) -> None:
    from_origin = store.save_raw("One.", title="One", resource=None, origin=Origin("local", "", "1"))
    from_resource = store.save_raw("Two.", title="Two", resource="https://example.com/two")

    assert store.raw_version_at(from_origin) is None and store.raw_version_at(from_resource) is None


def test_a_copy_with_no_original_was_made_when_it_was_filed_and_its_name_says_when(store: WikiStore) -> None:
    raw = store.save_raw("Text.", title="Memo", resource=None)
    stamp = Path(raw).name[:15]  # 20260504-102030

    assert store.raw_version_at(raw) == f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}T{stamp[9:11]}:{stamp[11:13]}:{stamp[13:15]}"


@pytest.mark.parametrize("path", ["/raw/not-a-filed-name.md", "/raw/20260504-102030-../x.md", "/raw/20260504-102030-gone.md"])
def test_a_name_not_made_by_the_store_or_a_copy_that_is_gone_has_no_version_time(store: WikiStore, path: str) -> None:
    assert store.raw_version_at(path) is None
