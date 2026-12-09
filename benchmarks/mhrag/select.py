# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Draw the evaluation questions again from MultiHop-RAG and check them against questions.json.

The draw is stratified by question type: quotas proportional to the type distribution of the whole file (largest remainder,
ties broken by alphabetical type order), then a draw without replacement per type with random.Random(seed), types in
alphabetical order. A question is excluded when its id is one of the development ids (dev-ids.json) or when its text, lower-cased
and with whitespace collapsed, equals the text of a development question. The dataset is not part of this repository: download
MultiHopRAG.json from https://github.com/yixuantt/MultiHop-RAG and pass its path. No network access is used here.

usage: python select.py PATH/TO/MultiHopRAG.json [--n 222] [--seed 20261205]
"""
from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import argparse
import collections
import hashlib
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATASET_SHA256 = "03cfb4926461f868684903aadc8024447bdda5bb3f6804741424cce338515bff"  # MultiHopRAG.json, also in SHA256SUMS


def is_yes_no(item: dict) -> bool:
    return item["answer"].strip().lower().rstrip(".") in ("yes", "no")


def draw(questions: list[dict], dev_ids: set[int], n: int, seed: int) -> list[int]:
    dev_text = {" ".join(questions[i]["query"].lower().split()) for i in dev_ids}
    pool = [i for i, x in enumerate(questions) if i not in dev_ids and " ".join(x["query"].lower().split()) not in dev_text]
    types = collections.Counter(x["question_type"] for x in questions)
    raw = {t: n * c / len(questions) for t, c in types.items()}
    quota = {t: int(v) for t, v in raw.items()}
    for t in sorted(raw, key=lambda t: (-(raw[t] - quota[t]), t))[: n - sum(quota.values())]:
        quota[t] += 1
    rng = random.Random(seed)
    chosen: list[int] = []
    for t in sorted(types):
        idx = [i for i in pool if questions[i]["question_type"] == t]
        assert len(idx) >= quota[t], (t, len(idx), quota[t])
        chosen.extend(sorted(rng.sample(idx, quota[t])))
    print(f"pool {len(pool)} of {len(questions)} (excluded {len(questions) - len(pool)}); quota {dict(sorted(quota.items()))}")
    return sorted(chosen)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("dataset", help="path to MultiHopRAG.json")
    ap.add_argument("--n", type=int, default=222)
    ap.add_argument("--seed", type=int, default=20261205)
    ap.add_argument("--questions", default=str(HERE / "questions.json"))
    ap.add_argument("--dev-ids", default=str(HERE / "dev-ids.json"))
    a = ap.parse_args()
    raw = Path(a.dataset).read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    if sha != DATASET_SHA256:
        print(f"FAIL: sha256 of the dataset is {sha}, expected {DATASET_SHA256}")
        return 1
    print("dataset sha256 ok")
    questions = json.loads(raw)
    dev_ids = set(json.loads(Path(a.dev_ids).read_text(encoding="utf8")))
    ids = draw(questions, dev_ids, a.n, a.seed)
    assert not set(ids) & dev_ids
    kept = json.loads(Path(a.questions).read_text(encoding="utf8"))
    expect = [{"qid": i, "question_type": questions[i]["question_type"], "gold_yes_no": is_yes_no(questions[i])} for i in ids]
    print(f"drawn {len(ids)} ids; questions.json has {len(kept)}")
    if kept != expect:
        print("FAIL: questions.json differs from the new draw")
        return 1
    print("OK: the draw reproduces questions.json exactly (ids, types and yes/no flags)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
