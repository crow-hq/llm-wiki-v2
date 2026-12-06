# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Recompute every MultiHop-RAG figure of the benchmark section from questions.json and outputs.jsonl alone.

Rules. An answerable question counts as right when the judge's verdict is CORRECT; a null question (type null_query) when the
verdict is ABSTAIN. An empty answer or an error is wrong, always. A pair (arm, reader, question) with no row is left out.
Primary comparison: for each question d_q = mean over the three readers of (CROW right - BM25 right); the estimate is the mean of
d_q, the 95% interval a paired bootstrap over questions (10,000 resamples, seed 20261206), the p-value a two-sided sign-permutation
test on d_q (10,000 permutations, seed 20261207, add-one). Holm: the plan had two primary comparisons; the other one had
p = 0.131, larger than the BM25 one, so the Holm value for BM25 is min(1, 2 * p).
Descriptive extras (yes/no split, net score) use a normal-approximation interval, mean +/- 1.96 standard errors, with no test.

usage: python score.py [--questions questions.json] [--outputs outputs.jsonl] [--out score-results.json]
"""
from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import argparse
import collections
import json
import random
import statistics as st
from pathlib import Path

HERE = Path(__file__).resolve().parent
READERS = ["ds", "glm", "mini"]
READER_NAMES = {"ds": "DeepSeek V4.1 Flash", "glm": "GLM 5.3 Flash", "mini": "GPT-4o mini"}
B, SEED_BOOT, SEED_PERM = 10000, 20261206, 20261207
OTHER_PRIMARY_P = 0.131  # p of the plan's second primary comparison; larger than the BM25 one, so BM25's Holm factor is 2


def boot_ci(d, seed=SEED_BOOT, n=B):
    rng = random.Random(seed)
    k = len(d)
    if not k:
        return (float("nan"), float("nan"))
    ms = sorted(sum(d[rng.randrange(k)] for _ in range(k)) / k for _ in range(n))
    return (ms[int(0.025 * n)], ms[int(0.975 * n) - 1])


def perm_p(d, seed=SEED_PERM, n=B):
    rng = random.Random(seed)
    k = len(d)
    if not k:
        return float("nan")
    obs = abs(sum(d) / k)
    hit = sum(1 for _ in range(n) if abs(sum(x if rng.random() < 0.5 else -x for x in d) / k) >= obs - 1e-12)
    return (hit + 1) / (n + 1)


def qtile(v, q):
    v = sorted(v)
    return v[min(len(v) - 1, int(q * (len(v) - 1) + 0.5))] if v else float("nan")


def normal_ci(d):
    m = sum(d) / len(d)
    se = st.stdev(d) / len(d) ** 0.5
    return {"diff": round(100 * m, 4), "ci95": [round(100 * (m - 1.96 * se), 4), round(100 * (m + 1.96 * se), 4)], "n": len(d)}


def pct(x):
    return round(100 * sum(x) / len(x), 2) if x else None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--questions", default=str(HERE / "questions.json"))
    ap.add_argument("--outputs", default=str(HERE / "outputs.jsonl"))
    ap.add_argument("--out", default="score-results.json")
    a = ap.parse_args()
    qlist = json.loads(Path(a.questions).read_text(encoding="utf8"))
    qids = [x["qid"] for x in qlist]
    qtype = {x["qid"]: x["question_type"] for x in qlist}
    yes_no = {x["qid"]: x["gold_yes_no"] for x in qlist}
    rows: dict[tuple[str, str], dict[int, dict]] = collections.defaultdict(dict)
    for line in Path(a.outputs).read_text(encoding="utf8").splitlines():
        if line.strip():
            r = json.loads(line)
            rows[(r["arm"], r["reader"])][r["qid"]] = r

    def verdict(arm, rd, q):
        r = rows.get((arm, rd), {}).get(q)
        return None if r is None else r["verdict"]

    def correct(arm, rd, q):
        v = verdict(arm, rd, q)
        if v is None or v == "UNJUDGED":
            return None
        return int(v == ("ABSTAIN" if qtype[q] == "null_query" else "CORRECT"))

    answerable = [q for q in qids if qtype[q] != "null_query"]
    nulls = [q for q in qids if qtype[q] == "null_query"]
    res: dict = {"n_questions": len(qids), "n_answerable": len(answerable), "n_null": len(nulls),
                 "types": dict(sorted(collections.Counter(qtype.values()).items()))}

    # right per arm and reader, and the mean over the three readers
    acc = {}
    for (arm, rd) in sorted(rows):
        c = [x for x in (correct(arm, rd, q) for q in qids) if x is not None]
        acc[f"{arm}/{rd}"] = {"n": len(c), "right": sum(c), "pct": pct(c), "empty": sum(1 for q in qids if verdict(arm, rd, q) == "EMPTY")}
    for arm in ("crow", "bm25"):
        acc[f"{arm}/mean"] = {"pct": round(sum(acc[f"{arm}/{rd}"]["pct"] for rd in READERS) / 3, 2)}
    res["right"] = acc

    def contrast(sa, sb, readers, with_p=False):
        d, excl = [], 0
        for q in qids:
            ca = [correct(sa, rd, q) for rd in readers]
            cb = [correct(sb, rd, q) for rd in readers]
            if None in ca or None in cb:
                excl += 1
                continue
            d.append(sum(x - y for x, y in zip(ca, cb, strict=True)) / len(readers))
        lo, hi = boot_ci(d)
        out = {"n": len(d), "excluded": excl, "diff": round(100 * sum(d) / len(d), 4), "ci95": [round(100 * lo, 4), round(100 * hi, 4)]}
        if with_p:
            out["p_raw"] = perm_p(d)
        return out

    prim = contrast("crow", "bm25", READERS, with_p=True)
    prim["p_holm"] = round(min(1.0, 2 * prim["p_raw"]), 4)  # Holm over two comparisons; see the module docstring
    res["primary_crow_minus_bm25"] = prim
    res["per_reader_crow_minus_bm25"] = {rd: contrast("crow", "bm25", [rd]) for rd in READERS}

    # where the gain is: yes/no gold answers against the other answerable questions
    yn = [q for q in answerable if yes_no[q]]
    other = [q for q in answerable if not yes_no[q]]

    def split(qs, arm_a="crow", arm_b="bm25"):
        d = [sum((verdict(arm_a, rd, q) == "CORRECT") - (verdict(arm_b, rd, q) == "CORRECT") for rd in READERS) / 3 for q in qs]
        return {"n_questions": len(qs), "crow_pct": pct([int(verdict(arm_a, rd, q) == "CORRECT") for rd in READERS for q in qs]),
                "bm25_pct": pct([int(verdict(arm_b, rd, q) == "CORRECT") for rd in READERS for q in qs]), **normal_ci(d)}

    def net(arm, rd, q):
        v = verdict(arm, rd, q)
        if qtype[q] == "null_query":
            return 1 if v == "ABSTAIN" else -1
        return {"CORRECT": 1, "WRONG": -1}.get(v, 0)

    d_net = [sum(net("crow", rd, q) - net("bm25", rd, q) for rd in READERS) / 3 for q in qids]
    res["yes_no_split"] = {"yes_no": split(yn), "other_answerable": split(other), "net_score_crow_minus_bm25": normal_ci(d_net)}

    # abstentions on answerable questions, and what CROW does where BM25 abstained on a yes/no question
    abst = {arm: sum(1 for rd in READERS for q in answerable if verdict(arm, rd, q) == "ABSTAIN") for arm in ("crow", "bm25")}
    pairs = [(rd, q) for rd in READERS for q in yn if verdict("bm25", rd, q) == "ABSTAIN"]
    cc = collections.Counter(verdict("crow", rd, q) for rd, q in pairs)
    res["abstentions_on_answerable"] = {"pairs": len(answerable) * len(READERS), **abst,
                                        "bm25_abstained_on_yes_no": {"n": len(pairs), "crow_verdicts": dict(cc),
                                                                     "crow_right_pct": round(100 * cc["CORRECT"] / len(pairs))}}

    # by type, mean of the three readers
    by_type = {}
    for t in sorted(set(qtype.values())):
        qs = [q for q in qids if qtype[q] == t]
        right = {arm: pct([c for rd in READERS for q in qs if (c := correct(arm, rd, q)) is not None]) for arm in ("crow", "bm25")}
        by_type[t] = {"n": len(qs), **right}
    res["by_type_mean_of_readers"] = by_type

    # confident wrong answers (WRONG on answerable), null questions that were not abstained, empty answers
    bad = {}
    for arm in ("crow", "bm25"):
        for rd in READERS:
            wrong = [q for q in answerable if verdict(arm, rd, q) == "WRONG"]
            bad[f"{arm}/{rd}"] = {
                "confident_wrong": len(wrong), "of": len(answerable), "pct": round(100 * len(wrong) / len(answerable), 1),
                "null_not_abstained": sum(1 for q in nulls if verdict(arm, rd, q) in ("CORRECT", "WRONG")), "of_null": len(nulls),
                "empty_answers": sum(1 for q in qids if verdict(arm, rd, q) == "EMPTY")}
    cw = [(rd, q) for rd in READERS for q in answerable if verdict("crow", rd, q) == "WRONG"]
    bad["crow_all_readers"] = {"confident_wrong": len(cw), "by_type": dict(collections.Counter(qtype[q] for _, q in cw)),
                               "with_yes_no_gold": sum(1 for _, q in cw if yes_no[q])}
    res["confident_wrong_and_nulls"] = bad

    # tokens per question (the whole call chain of the arm, summed per question) and latency
    cost = {}
    for (arm, rd), d in sorted(rows.items()):
        v = [r["latency_ms"] for r in d.values() if not r["error"]]
        cost[f"{arm}/{rd}"] = {"tokens_in_per_question": round(sum(r["tokens_in"] for r in d.values()) / len(d)),
                               "tokens_out_per_question": round(sum(r["tokens_out"] for r in d.values()) / len(d)),
                               "latency_p50_s": round(qtile(v, 0.5) / 1000, 1), "latency_p95_s": round(qtile(v, 0.95) / 1000, 1),
                               "latency_p50_ms": round(qtile(v, 0.5)), "latency_p95_ms": round(qtile(v, 0.95)),
                               "median_answer_chars": st.median(len(r["answer"]) for r in d.values())}
    res["tokens_and_latency"] = cost
    pc = [r["prompt_chars"] for rd in READERS for r in rows[("crow", rd)].values() if r.get("prompt_chars")]
    cx = [r["context_chars"] for rd in READERS for r in rows[("bm25", rd)].values() if r.get("context_chars")]
    res["crow_prompt_chars"] = {"median": round(st.median(pc)), "min": min(pc), "max": max(pc), "n": len(pc)}
    res["bm25_context_chars"] = {"median": round(st.median(cx)), "n": len(cx)} if cx else None

    # search alone: CROW's search hits with the plain reader prompt (GLM only)
    if ("crowsearch", "glm") in rows:
        res["crowsearch_glm"] = {
            "right_pct": acc["crowsearch/glm"]["pct"],
            "minus_bm25": contrast("crowsearch", "bm25", ["glm"]),
            "minus_crow": contrast("crowsearch", "crow", ["glm"]),
        }

    Path(a.out).write_text(json.dumps(res, indent=1, ensure_ascii=False) + "\n", encoding="utf8")
    report(res)


def f1(x):
    return f"{x:+.1f}"


def ci(s: dict) -> str:
    """A difference and its 95% interval, as the benchmark section writes them."""
    return f"{f1(s['diff'])} [{f1(s['ci95'][0])}, {f1(s['ci95'][1])}]"


def report(res: dict) -> None:
    r, p = res["right"], res["primary_crow_minus_bm25"]
    print(f"questions {res['n_questions']} ({res['n_answerable']} answerable, {res['n_null']} null); types {res['types']}\n")
    print("right (%)               " + "".join(f"{READER_NAMES[rd]:>22}" for rd in READERS) + f"{'mean':>10}")
    for arm in ("crow", "bm25"):
        print(f"{arm:<24}" + "".join(f"{r[f'{arm}/{rd}']['pct']:>22.1f}" for rd in READERS) + f"{r[f'{arm}/mean']['pct']:>10.1f}")
    pr = res["per_reader_crow_minus_bm25"]
    print("difference (CROW-BM25)  " + "".join(f"{ci(pr[rd]):>22}" for rd in READERS))
    print(f"primary: {ci(p)} n={p['n']}  p raw = {p['p_raw']:.4f}  p Holm (2 x p) = {p['p_holm']}\n")
    ys = res["yes_no_split"]
    for k in ("yes_no", "other_answerable"):
        s = ys[k]
        print(f"{k} ({s['n_questions']}): CROW {s['crow_pct']}  BM25 {s['bm25_pct']}  diff {ci(s)}")
    s = ys["net_score_crow_minus_bm25"]
    print(f"net score CROW-BM25: {ci(s)}\n")
    ab = res["abstentions_on_answerable"]
    print(f"abstentions on {ab['pairs']} answerable pairs: CROW {ab['crow']}, BM25 {ab['bm25']}")
    b = ab["bm25_abstained_on_yes_no"]
    print(f"where BM25 abstained on yes/no ({b['n']}): CROW verdicts {b['crow_verdicts']}, right {b['crow_right_pct']}%\n")
    types = res["by_type_mean_of_readers"].items()
    print("by type (mean of readers): " + "; ".join(f"{t} CROW {v['crow']} BM25 {v['bm25']}" for t, v in types) + "\n")
    bd = res["confident_wrong_and_nulls"]
    for arm in ("crow", "bm25"):
        wrong = [(rd, bd[f"{arm}/{rd}"]) for rd in READERS]
        print(f"confident wrong {arm}: " + ", ".join(f"{rd} {c['confident_wrong']} ({c['pct']}%)" for rd, c in wrong))
    nulls = [(rd, bd[f"crow/{rd}"]["null_not_abstained"], bd[f"bm25/{rd}"]["null_not_abstained"]) for rd in READERS]
    print("null not abstained CROW/BM25: " + ", ".join(f"{rd} {c}/{b}" for rd, c, b in nulls))
    print("empty answers CROW: " + ", ".join(f"{rd} {bd[f'crow/{rd}']['empty_answers']}" for rd in READERS))
    print(f"CROW confident wrong, all readers: {bd['crow_all_readers']}\n")
    tl = res["tokens_and_latency"]
    for arm in ("crow", "bm25"):
        cells = [(rd, tl[f"{arm}/{rd}"]) for rd in READERS]
        print(f"{arm} tokens in/out per question: " + ", ".join(
            f"{rd} {c['tokens_in_per_question']:,}/{c['tokens_out_per_question']:,}" for rd, c in cells))
        print(f"{arm} latency p50/p95 (s): " + ", ".join(f"{rd} {c['latency_p50_s']}/{c['latency_p95_s']}" for rd, c in cells))
    print(f"CROW prompt chars: {res['crow_prompt_chars']}; BM25 context chars: {res['bm25_context_chars']}")
    cs = res.get("crowsearch_glm")
    if cs:
        m, c = cs["minus_bm25"], cs["minus_crow"]
        print(f"\nsearch alone (GLM): right {cs['right_pct']}%  vs BM25 {ci(m)}  vs CROW {ci(c)}")


if __name__ == "__main__":
    main()
