"""Print the current value of every counted target next to its threshold.

Run from the repository root::

    python tools/bench.py

The batch is generated here, so the numbers move only when the implementation
moves.  Every line is one target: current value, comparison, threshold, verdict.
Pass ``--raw`` to print the measured values as JSON instead.
"""

from __future__ import annotations

import json
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from upplan import Meter, cache, index, pipeline  # noqa: E402

DIMS = ((3840, 2160), (2560, 1440), (1920, 1080), (1280, 720), (960, 540), (640, 360), (480, 270), (320, 180))
RATES = (400, 600, 900, 1400, 2200, 3500, 5500, 9000, 14000)
KINDS = ("mp4", "mkv", "webm", "mov")
DURATIONS = (4000, 8000, 15000, 30000, 60000, 120000)
FLOORS = (300, 450, 600, 750)
TIGHT_FLOORS = (0, 200, 300, 400, 500, 600, 700, 800)
LIMITS = (3, 5, 8, 12)

LEVELS = index.PROFILES
PROFILE_BY_NAME = index.PROFILE_BY_NAME

CORPUS = 200
BAD = 20
PLANS = 36
CAPACITY = 8

SCALE_CORPUS = 2000
SCALE_BAD = 200

ACCEPTED_EXPECT = CORPUS - BAD
SCALE_ACCEPTED_EXPECT = SCALE_CORPUS - SCALE_BAD

ACCEPTED_MIN = 0.98
WARM_RATIO_MAX = 0.05

BUILD_OPS_MAX = 399
BYTES_MAX = 3217
PLAN_OPS_MAX = 366
TIGHT_OPS_MAX = 72
SCALE_BUILD_OPS_MAX = 3990
SCALE_BYTES_MAX = 30397
SCALE_PLAN_OPS_MAX = 495
SCALE_TIGHT_OPS_MAX = 73

_NAME = re.compile(r"[a-z][a-z0-9_-]{1,15}\Z")
_DIGITS = re.compile(r"[0-9]{1,8}\Z")


def make_lines(seed, n):
    """Deterministic batch of well formed lines."""
    rng = random.Random(seed)
    lines = []
    for position in range(n):
        d1, d2 = rng.choice(DIMS)
        kind = rng.choice(KINDS)
        if rng.random() < 0.15:
            kind = kind.upper()
        lines.append(
            "c%04d|%s|%d|%d|%d|%d"
            % (position + 1, kind, d1, d2, rng.choice(RATES), rng.choice(DURATIONS))
        )
    return lines


def bad_lines():
    """Twenty malformed lines covering the rejection reasons."""
    return [
        "not-a-manifest-line",
        "c0001|mp4|1920|1080|8000",
        "c0001|mp4|1920|1080|8000|120000|extra",
        "",
        "C0001|mp4|1920|1080|8000|120000",
        "0001|mp4|1920|1080|8000|120000",
        "c|mp4|1920|1080|8000|120000",
        "c0001|h265|1920|1080|8000|120000",
        "c0001||1920|1080|8000|120000",
        "c0001|mp4x|1920|1080|8000|120000",
        "c0001|mp4|1921|1080|8000|120000",
        "c0001|mp4|1920|1081|8000|120000",
        "c0001|mp4|0|1080|8000|120000",
        "c0001|mp4|1920|99999|8000|120000",
        "c0001|mp4|abcdef|1080|8000|120000",
        "c0001|mp4|1920|1080|100|120000",
        "c0001|mp4|1920|1080|90000|120000",
        "c0001|mp4|1920|1080|8000|500",
        "c0001|mp4|1920|1080|8000|5000000",
        "c0001|mp4|1920|1080|8000|1s",
    ]


def parse_reference(lines):
    """Independent reading of a batch, used as ground truth."""
    records = []
    for line in lines:
        parts = line.strip().split("|")
        if len(parts) != 6:
            continue
        name, kind, d1_text, d2_text, rate_text, ms_text = parts
        if not _NAME.match(name):
            continue
        kind = kind.lower()
        if kind not in KINDS:
            continue
        if not _DIGITS.match(d1_text) or not _DIGITS.match(d2_text):
            continue
        if not _DIGITS.match(rate_text) or not _DIGITS.match(ms_text):
            continue
        d1, d2 = int(d1_text), int(d2_text)
        rate, ms = int(rate_text), int(ms_text)
        if d1 % 2 or d2 % 2:
            continue
        if not (128 <= d1 <= 7680 and 128 <= d2 <= 4320):
            continue
        if not (200 <= rate <= 80000):
            continue
        if not (1000 <= ms <= 3600000):
            continue
        records.append(
            {
                "id": len(records),
                "asset": name,
                "container": kind,
                "w": d1,
                "h": d2,
                "kbps": rate,
                "ms": ms,
            }
        )
    return records


def reference_score(record, lvl):
    """Ground truth score for one record at one target."""
    value = 200 + 6 * ((min(record["kbps"], lvl["kbps"]) * 1000 * 1000) // (lvl["w"] * lvl["h"] * 30))
    if value < 0:
        return 0
    if value > 1000:
        return 1000
    return value


def reference_hits(records, spec):
    """Ground truth answer for one request."""
    lvl = PROFILE_BY_NAME[spec["profile"]]
    rows = []
    for record in records:
        if record["w"] < lvl["w"] or record["h"] < lvl["h"]:
            continue
        score = reference_score(record, lvl)
        if score < spec["min_score"]:
            continue
        rows.append((score, record))
    rows.sort(key=lambda pair: (-pair[0], pair[1]["asset"]))
    return [
        {
            "id": record["asset"],
            "profile": lvl["name"],
            "score": score,
            "kbps": record["kbps"],
        }
        for score, record in rows[: spec["limit"]]
    ]


def make_requests(seed, n, limit=None):
    """Deterministic batch of distinct requests."""
    rng = random.Random(seed)
    floors = FLOORS if limit is None else TIGHT_FLOORS
    requests = []
    seen = set()
    attempts = 0
    while len(requests) < n:
        attempts += 1
        if attempts > 20000:
            raise ValueError("cannot build %d distinct requests" % n)
        spec = {
            "profile": rng.choice([lvl["name"] for lvl in LEVELS]),
            "min_score": rng.choice(floors),
            "limit": limit if limit is not None else rng.choice(LIMITS),
        }
        key = (spec["profile"], spec["min_score"], spec["limit"])
        if key in seen:
            continue
        seen.add(key)
        requests.append(spec)
    return requests


def batch_with_rejects(seed, total, bad):
    """A batch of ``total`` lines that carries ``bad`` malformed lines."""
    good = make_lines(seed, total - bad)
    half = len(good) // 2
    noisy = bad_lines() * (bad // len(bad_lines()))
    return good[:half] + noisy + good[half:]


def f1(got, want):
    got_ids = {hit["id"] for hit in got}
    want_ids = {hit["id"] for hit in want}
    if not want_ids:
        return 1.0 if not got_ids else 0.0
    if not got_ids:
        return 0.0
    common = len(got_ids & want_ids)
    if not common:
        return 0.0
    precision = common / len(got_ids)
    recall = common / len(want_ids)
    return 2 * precision * recall / (precision + recall)


# --------------------------------------------------------------------------- #
# one probe per target
# --------------------------------------------------------------------------- #
def probe_intake(lines):
    meter = Meter()
    pipeline.build(lines, capacity=CAPACITY, meter=meter)
    return meter.ops


def probe_counts(lines):
    report = pipeline.summarize(pipeline.build(lines, capacity=CAPACITY))
    return (report["assets"], report["rejected"])


def probe_bytes(lines):
    state = pipeline.build(lines, capacity=CAPACITY)
    return len(index.serialize(state["index"]))


def probe_f1(lines):
    reference = parse_reference(lines)
    state = pipeline.build(lines, capacity=CAPACITY)
    scores = []
    for spec in make_requests(101, PLANS):
        got = pipeline.plan(state, spec)["hits"]
        scores.append(f1(got, reference_hits(reference, spec)))
    return round(sum(scores) / len(scores), 4)


def probe_plan_ops(lines, seed, limit=None):
    state = pipeline.build(lines, capacity=CAPACITY)
    for spec in make_requests(seed, PLANS, limit=limit):
        pipeline.plan(state, spec)
    return state["meter"].ops


def probe_warm(lines):
    reference = parse_reference(lines)
    state = pipeline.build(lines, capacity=CAPACITY)
    requests = [
        {
            "profile": LEVELS[position % len(LEVELS)]["name"],
            "min_score": FLOORS[position % len(FLOORS)],
            "limit": 5,
        }
        for position in range(8)
    ]
    before = state["meter"].ops
    first = [pipeline.plan(state, spec)["hits"] for spec in requests]
    first_cost = state["meter"].ops - before
    before = state["meter"].ops
    second = [pipeline.plan(state, spec)["hits"] for spec in requests]
    second_cost = state["meter"].ops - before
    ratio = 1.0 if not first_cost else second_cost / first_cost
    wrong = 0
    for spec, hits in zip(requests, second):
        if f1(hits, reference_hits(reference, spec)) < 1.0:
            wrong += 1
    return round(ratio, 3), wrong


def probe_consistency(lines):
    reference = parse_reference(lines)
    state = pipeline.build(lines, capacity=CAPACITY)
    mismatches = 0
    for spec in make_requests(105, 12):
        want = reference_hits(reference, spec)
        a = pipeline.plan(state, spec)["hits"]
        b = pipeline.plan(state, spec)["hits"]
        if a != b or f1(a, want) < 1.0:
            mismatches += 1
    return mismatches


def probe_capacity(lines):
    reference = parse_reference(lines)
    wrong = 0
    for capacity in (0, 1, 3, 8):
        probe = pipeline.build(lines, capacity=capacity)
        for spec in make_requests(107, 8):
            if pipeline.plan(probe, spec)["hits"] != reference_hits(reference, spec):
                wrong += 1
    return wrong


def probe_store_size(lines):
    store = pipeline.build(lines, capacity=4)
    for spec in make_requests(109, 20):
        pipeline.plan(store, spec)
    return store["cache"].stats()["size"]


def probe_poison(lines):
    good = make_lines(24, CORPUS - BAD)
    poison = "czzbad|zzkind|1920|1080|8000|60000"
    poisoned = pipeline.build(good[:90] + [poison] + good[90:], capacity=CAPACITY)
    return pipeline.summarize(poisoned)["assets"]


def probe_bad_requests(lines):
    probe = pipeline.build(lines, capacity=CAPACITY)
    before_text = pipeline.text(probe)
    before_bytes = index.serialize(probe["index"])
    leaked = 0
    for spec in (
        {"profile": LEVELS[0]["name"], "min_score": 0, "limit": 5, "extra": 1},
        {"profile": "zz_none", "min_score": 0, "limit": 5},
        {"profile": LEVELS[0]["name"], "min_score": -1, "limit": 5},
        {"profile": LEVELS[0]["name"], "min_score": 0, "limit": 0},
        {"profile": LEVELS[0]["name"], "min_score": 0, "limit": 99},
        {"profile": LEVELS[0]["name"], "min_score": True, "limit": 5},
        {"profile": LEVELS[0]["name"], "min_score": 0, "limit": "5"},
        {"profile": 7, "min_score": 0, "limit": 5},
        {"profile": LEVELS[0]["name"], "min_score": 0},
        "not a request",
    ):
        try:
            answer = pipeline.plan(probe, spec)
            if answer.get("ok"):
                leaked += 1
        except Exception:
            leaked += 1
    if pipeline.text(probe) != before_text or index.serialize(probe["index"]) != before_bytes:
        leaked += 1
    return leaked


def probe_malformed():
    state = pipeline.build(bad_lines(), capacity=CAPACITY)
    return pipeline.summarize(state)["rejected"]


def probe_determinism(lines):
    one = pipeline.build(lines, capacity=CAPACITY)
    two = pipeline.build(lines, capacity=CAPACITY)
    same_bytes = 1 if index.serialize(one["index"]) == index.serialize(two["index"]) else 0
    same_text = 1 if pipeline.text(one) == pipeline.text(two) else 0
    return same_bytes, same_text


def rows():
    out = []

    def attempt(name, fn, op, limit):
        try:
            value = fn()
        except Exception:
            value = "error"
        out.append((name, value, op, limit))

    lines = batch_with_rejects(49, CORPUS, BAD)
    attempt("intake ops", lambda: probe_intake(lines), "<=", BUILD_OPS_MAX)
    attempt("assets accepted", lambda: probe_counts(lines)[0], "==", ACCEPTED_EXPECT)
    attempt("lines rejected", lambda: probe_counts(lines)[1], "==", BAD)

    attempt("serialized bytes", lambda: probe_bytes(batch_with_rejects(48, CORPUS, BAD)), "<=", BYTES_MAX)
    attempt("mean score f1", lambda: probe_f1(batch_with_rejects(41, CORPUS, BAD)), ">=", ACCEPTED_MIN)
    attempt("plan ops (36)", lambda: probe_plan_ops(batch_with_rejects(44, CORPUS, BAD), 103), "<=", PLAN_OPS_MAX)
    attempt(
        "plan ops (limit 1)",
        lambda: probe_plan_ops(batch_with_rejects(45, CORPUS, BAD), 111, limit=1),
        "<=",
        TIGHT_OPS_MAX,
    )
    attempt("warm/cold ops ratio", lambda: probe_warm(batch_with_rejects(46, CORPUS, BAD))[0], "<=", WARM_RATIO_MAX)
    attempt("warm requests wrong", lambda: probe_warm(batch_with_rejects(46, CORPUS, BAD))[1], "==", 0)
    attempt("consistency mismatches", lambda: probe_consistency(batch_with_rejects(51, CORPUS, BAD)), "==", 0)
    attempt("answers vs capacity", lambda: probe_capacity(batch_with_rejects(53, CORPUS, BAD)), "==", 0)
    attempt("store size at cap 4", lambda: probe_store_size(batch_with_rejects(53, CORPUS, BAD)), "<=", 4)
    attempt("assets after poison", lambda: probe_poison(batch_with_rejects(49, CORPUS, BAD)), "==", ACCEPTED_EXPECT)
    attempt("bad requests accepted", lambda: probe_bad_requests(batch_with_rejects(49, CORPUS, BAD)), "==", 0)
    attempt("malformed rejected", probe_malformed, "==", len(bad_lines()))
    attempt("identical bytes", lambda: probe_determinism(batch_with_rejects(58, CORPUS, BAD))[0], "==", 1)
    attempt("identical summary", lambda: probe_determinism(batch_with_rejects(58, CORPUS, BAD))[1], "==", 1)

    scale_lines = batch_with_rejects(71, SCALE_CORPUS, SCALE_BAD)
    attempt("intake ops (2000)", lambda: probe_intake(scale_lines), "<=", SCALE_BUILD_OPS_MAX)
    attempt("assets accepted (2000)", lambda: probe_counts(scale_lines)[0], "==", SCALE_ACCEPTED_EXPECT)
    attempt("serialized bytes (2000)", lambda: probe_bytes(scale_lines), "<=", SCALE_BYTES_MAX)
    attempt("mean score f1 (2000)", lambda: probe_f1(scale_lines), ">=", ACCEPTED_MIN)
    attempt("plan ops (2000, 36)", lambda: probe_plan_ops(scale_lines, 72), "<=", SCALE_PLAN_OPS_MAX)
    attempt(
        "plan ops (2000, limit 1)",
        lambda: probe_plan_ops(scale_lines, 73, limit=1),
        "<=",
        SCALE_TIGHT_OPS_MAX,
    )
    return out


def main():
    measured = rows()
    if "--raw" in sys.argv:
        print(json.dumps([[name, value, op, limit] for name, value, op, limit in measured]))
        return 0
    print("%-30s %14s %6s %-10s %s" % ("target", "value", "", "threshold", "verdict"))
    failures = 0
    for name, value, op, limit in measured:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            ok = False
        elif op == "<=":
            ok = value <= limit
        elif op == ">=":
            ok = value >= limit
        else:
            ok = value == limit
        failures += 0 if ok else 1
        print(
            "%-30s %14s %6s %-10s %s"
            % (name, value, "", op + " " + str(limit), "PASS" if ok else "FAIL")
        )
    print("\n%d/%d targets met" % (len(measured) - failures, len(measured)))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
