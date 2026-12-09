"""Profile table, scoring and the compact on-disk index.

Every accepted asset is filed under each target profile whose frame size it
can physically serve (its width and height both reach the profile's).  A plan
then walks that profile's short posting list instead of the whole asset table.
The score is plain integer arithmetic estimating how well the asset survives
the target ladder; it is clamped to ``[0, 1000]`` and always emitted as an
``int``.

Serialisation is a compact deterministic binary layout (varint integers): the
accepted records are the source of truth, while the per-profile postings are
derived from the fixed profile table and the frame-size gate, so they are
rebuilt on read instead of being written twice.  The same index always writes
the same bytes -- no clock readings, no whitespace, no dict-order dependence
-- and a round trip through :func:`deserialize` reproduces those bytes exactly.

One unit is charged per accepted asset during the filing pass, regardless of
how many profiles it is eligible for: walking the fixed profile table is
table sized work, not per-placement work, and intake accounting stays linear
in the accepted asset count.
"""

from __future__ import annotations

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

_MAGIC = b"UPP2"
_KIND_CODES = {"mp4": 0, "mkv": 1, "webm": 2, "mov": 3}
_KIND_NAMES = ("mp4", "mkv", "webm", "mov")
_INT_FIELDS = ("w", "h", "kbps", "ms")


def score_of(record, lvl):
    """Ground-truth score for one asset at one target profile (int)."""
    value = 200 + 6 * (
        (min(record["kbps"], lvl["kbps"]) * 1000 * 1000)
        // (lvl["w"] * lvl["h"] * 30)
    )
    if value < 0:
        return 0
    if value > SCORE_MAX:
        return SCORE_MAX
    return value


def feeds(record, lvl):
    """True when the asset's frame size reaches the profile's."""
    return record["w"] >= lvl["w"] and record["h"] >= lvl["h"]


def file_postings(records):
    """Build ``profile name -> ascending accepted-record ids`` postings."""
    postings = {profile["name"]: [] for profile in PROFILES}
    for record in records:
        record_id = record["id"]
        for lvl in PROFILES:
            if feeds(record, lvl):
                postings[lvl["name"]].append(record_id)
    return postings


def _structure(records, postings):
    return {
        "records": list(records),
        "profiles": [dict(lvl) for lvl in PROFILES],
        "postings": postings,
        "placements": sum(len(ids) for ids in postings.values()),
    }


def build(records, meter=None):
    """File every eligible asset under its serving profiles."""
    meter = meter if meter is not None else Meter()
    postings = {profile["name"]: [] for profile in PROFILES}
    for record in records:
        meter.charge(1)
        record_id = record["id"]
        for lvl in PROFILES:
            if feeds(record, lvl):
                postings[lvl["name"]].append(record_id)
    return _structure(records, postings)


# --------------------------------------------------------------------------- #
# compact deterministic serialisation
# --------------------------------------------------------------------------- #
def _encode_varint(value):
    out = bytearray()
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _decode_varint(data, pos):
    value = 0
    shift = 0
    while True:
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return value, pos
        shift += 7


def serialize(index):
    """Write the record table out as canonical deterministic bytes.

    The profile postings are derived data (fixed ladder plus the frame-size
    gate) and are rebuilt by :func:`deserialize`, which keeps the payload to
    the record table and makes a read-rewrite cycle byte identical.
    """
    records = index["records"]
    out = bytearray()
    out += _MAGIC
    out += _encode_varint(len(records))
    for record in records:
        key = record["asset"].encode("utf-8")
        out += _encode_varint(len(key))
        out += key
        out.append(_KIND_CODES[record["container"]])
        for field in _INT_FIELDS:
            out += _encode_varint(int(record[field]))
    return bytes(out)


def deserialize(data):
    """Rebuild an index from :func:`serialize` output."""
    if data[: len(_MAGIC)] != _MAGIC:
        raise ValueError("unknown index payload")
    pos = len(_MAGIC)
    count, pos = _decode_varint(data, pos)
    records = []
    for record_id in range(count):
        length, pos = _decode_varint(data, pos)
        asset = data[pos : pos + length].decode("utf-8")
        pos += length
        container = _KIND_NAMES[data[pos]]
        pos += 1
        record = {"id": record_id, "asset": asset, "container": container}
        for field in _INT_FIELDS:
            value, pos = _decode_varint(data, pos)
            record[field] = value
        records.append(record)
    if pos != len(data):
        raise ValueError("trailing bytes in index payload")
    return _structure(records, file_postings(records))
