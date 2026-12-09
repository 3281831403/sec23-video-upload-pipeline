"""profile scoring and filing.

Every accepted asset is filed under each target profile, so a request can walk
the short list for its profile instead of the whole asset table.  The score is a
plain estimate of how well the asset survives the target.

Serialisation writes the whole structure out as JSON with one space of
indentation: easy to inspect by hand, which matters while the profile table is
still moving.

One unit is charged per asset and profile placement.
"""

from __future__ import annotations

import json
import time

from . import Meter

PROFILES = (
    {"name": "p240", "w": 320, "h": 180, "kbps": 400},
    {"name": "p360", "w": 640, "h": 360, "kbps": 800},
    {"name": "p540", "w": 960, "h": 540, "kbps": 1500},
    {"name": "p720", "w": 1280, "h": 720, "kbps": 2800},
    {"name": "p1080", "w": 1920, "h": 1080, "kbps": 5500},
    {"name": "p1440", "w": 2560, "h": 1440, "kbps": 9000},
)

PROFILE_BY_NAME = {profile["name"]: profile for profile in PROFILES}

SCORE_MAX = 1000

_MAGIC = "UPP1"


def score_of(record, lvl):
    """Estimated score for one asset at one profile."""
    return round(200 + 6 * ((record["kbps"] * 1000 * 1000) // (lvl["w"] * lvl["h"] * 30)), 3)


def feeds(record, lvl):
    """True when the asset can be handled at this profile."""
    return True


def _structure(records, postings):
    return {
        "records": list(records),
        "profiles": [dict(lvl) for lvl in PROFILES],
        "postings": postings,
        "placements": sum(len(ids) for ids in postings.values()),
    }


def build(records, meter=None):
    """File every asset under every profile; one unit per placement."""
    meter = meter if meter is not None else Meter()
    postings = {profile["name"]: [] for profile in PROFILES}
    for record in records:
        for lvl in PROFILES:
            meter.charge(1)
            postings[lvl["name"]].append(record["id"])
    return _structure(records, postings)


def serialize(index):
    """Write the index out as bytes."""
    payload = {
        "magic": _MAGIC,
        "written_at": round(time.time(), 6),
        "records": index["records"],
        "postings": index["postings"],
    }
    return json.dumps(payload, indent=1).encode("utf-8")


def deserialize(data):
    """Rebuild an index from :func:`serialize` output."""
    payload = json.loads(data.decode("utf-8"))
    if payload.get("magic") != _MAGIC:
        raise ValueError("unknown index payload")
    postings = {name: list(ids) for name, ids in payload["postings"].items()}
    return _structure(payload["records"], postings)
