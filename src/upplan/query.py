"""Request validation and result assembly.

A request is accepted only when it is a mapping with exactly the three
documented keys: a known profile name, an integer score floor inside
``[0, 1000]`` (booleans rejected) and an integer limit inside ``[1, 50]``.
Rejection carries a short reason code and never touches the cache, the meter
or the run statistics -- validation runs before any work is charged.

Assembly walks the posting list for the requested profile -- only assets
whose frame size serves the level are on it -- keeps rows that clear the score
floor, orders them best first with the asset name as the deterministic tie
breaker and trims to the limit.  One unit is charged per emitted hit, so a
limit-one request costs at most one unit on a cold store; a resident answer
costs nothing.  The cache keeps the canonical answer and every call receives
an isolated copy (new list with fresh hit dicts), so a caller that sorts,
trims, clears or rewrites the returned list can never corrupt the resident
answer or change what a later identical request returns.
"""

from __future__ import annotations

from . import Meter
from . import index as index_mod

SCORE_MAX = index_mod.SCORE_MAX
LIMIT_MAX = 50

_FIELDS = ("profile", "min_score", "limit")


def validate(spec):
    """Return ``(ok, reason)`` for a request."""
    if not isinstance(spec, dict):
        return False, "bad_spec"
    if set(spec) != set(_FIELDS):
        return False, "bad_keys"
    name = spec["profile"]
    if not isinstance(name, str) or name not in index_mod.PROFILE_BY_NAME:
        return False, "bad_profile"
    floor = spec["min_score"]
    if not isinstance(floor, int) or isinstance(floor, bool):
        return False, "bad_score"
    if not (0 <= floor <= SCORE_MAX):
        return False, "bad_score"
    limit = spec["limit"]
    if not isinstance(limit, int) or isinstance(limit, bool):
        return False, "bad_limit"
    if not (1 <= limit <= LIMIT_MAX):
        return False, "bad_limit"
    return True, ""


def _hit(record, name, score):
    return {
        "id": record["asset"],
        "profile": name,
        "score": score,
        "kbps": record["kbps"],
    }


def _copy_hits(hits):
    """Return an isolated answer: a fresh list of fresh hit dicts.

    Hit values are all immutable scalars, so copying the dicts is enough to
    separate every mutable cell a caller can touch from the cached canonical
    answer.
    """
    return [dict(hit) for hit in hits]


def run(index, cache, spec, meter=None):
    """Assemble the hits for a validated request."""
    meter = meter if meter is not None else Meter()
    name = spec["profile"]
    limit = spec["limit"]
    floor = spec["min_score"]
    lvl = index_mod.PROFILE_BY_NAME[name]

    resident = cache.get(spec)
    if resident is not None:
        return _copy_hits(resident)

    records = index["records"]
    picked = []
    for record_id in index["postings"][name]:
        record = records[record_id]
        score = index_mod.score_of(record, lvl)
        if score < floor:
            continue
        picked.append((score, record))
    # Stable sort with a total key: equal scores break on asset name, and
    # equal (score, asset) rows keep acceptance order, exactly like the
    # independent reference reading.
    picked.sort(key=lambda pair: (-pair[0], pair[1]["asset"]))
    hits = [_hit(record, name, score) for score, record in picked[:limit]]
    meter.charge(len(hits))
    cache.put(spec, hits)
    return _copy_hits(hits)
