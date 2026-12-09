"""Run summary.

The summary is the only thing most operators look at, so it stays small and
flat: the exact contracted counter set plus the busiest containers as
``[name, count]`` pairs.  It holds no clock readings and no host specific
values, so the same state renders to the same bytes on every replay and two
independently built batches with identical lines produce identical summaries.
"""

from __future__ import annotations

import json

_TOP_CONTAINERS = 3


def build(state):
    """Collect the counters for a run."""
    stats = state["stats"]

    per_container = {}
    for record in state["records"]:
        name = record["container"]
        per_container[name] = per_container.get(name, 0) + 1
    busiest = sorted(per_container.items(), key=lambda pair: (-pair[1], pair[0]))[:_TOP_CONTAINERS]

    accepted = int(stats.get("accepted", len(state["records"])))
    rejected = int(stats.get("rejected", 0))
    cache = state["cache"]
    return {
        "assets": accepted,
        "rejected": rejected,
        "reject_reasons": dict(stats.get("reject_reasons", {})),
        "total": int(stats.get("total", accepted + rejected)),
        "placements": int(state["index"].get("placements", 0)),
        "plans": int(stats.get("plans", 0)),
        "candidates": int(stats.get("candidates", 0)),
        "cache_hits": int(cache.hits),
        "cache_misses": int(cache.misses),
        "top_containers": [[name, count] for name, count in busiest],
        "schema": "1",
    }


def render(report):
    """Render a summary as deterministic text."""
    return json.dumps(report, indent=1)
