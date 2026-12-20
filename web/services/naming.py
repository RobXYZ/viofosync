"""Camera facade for the web layer + export filename derivation.

Pure functions — no DB or HTTP. Two roles:

1. The web app's view of the camera registry
   (viofosync_lib/cameras.py): re-exports plus the derived
   per-camera export job types (``join_<channel>``, ``pip``/
   ``pip_<channel>``) with their letter/partner/main tables, and
   the timeline channel order/labels.

2. Download filenames for joined/PiP exports: ``build_basename``
   turns a set of clips plus a camera label into a stem like
   ``2024-03-15_1430-1502_front_4clips``; ``export_download_name``
   maps an export job type to a label and appends ``.mp4``,
   falling back to ``{instance}_export_{id}.mp4`` (legacy
   ``viofosync_export_{id}.mp4`` when the instance name is unset)
   when the source clips are gone (retention) or the type is
   unknown. (Original, un-joined clips keep their dashcam
   basenames — they don't go through this module.) Timestamps are
   unix seconds formatted in local time, matching how the archive
   UI renders clip times (web/routers/archive.py).
"""
from __future__ import annotations

import datetime as _dt
import json as _json
import re
from typing import List

from viofosync_lib.cameras import (  # noqa: F401 — re-exported
    CAMERAS,
    GPS_CAMERA_LETTER,
    channel_of,
    is_gps_camera,
    pair_slot_of,
)

from .pairing import PAIR_TOLERANCE_S

# --- Per-camera export job types, derived from the registry ----------
#
# Join types exist for every camera (``join_front`` … ``join_interior``).
# PiP types pair the front camera with one partner: the legacy ``pip``
# is front-main + rear inset; ``pip_<channel>`` makes the partner
# fullscreen with the front inset. Adding a camera in
# viofosync_lib/cameras.py extends all of these automatically.

JOIN_LETTER_FOR_TYPE = {
    f"join_{c.channel}": c.letter for c in CAMERAS
}

_PARTNERS = [c.channel for c in CAMERAS if c.channel != "front"]

# job type -> the non-front slot it pairs with
PIP_PARTNER_FOR_TYPE = {"pip": "rear"} | {
    f"pip_{ch}": ch for ch in _PARTNERS
}

# job type -> which side is fullscreen
PIP_MAIN_FOR_TYPE = {"pip": "front"} | {
    f"pip_{ch}": ch for ch in _PARTNERS
}

# Everything enqueue()/the route accept, except "timeline" which has
# its own entry point.
EXPORT_JOB_TYPES = (*JOIN_LETTER_FOR_TYPE, *PIP_PARTNER_FOR_TYPE)

# Export job type -> camera label used in the filename.
LABEL_FOR_TYPE = {
    f"join_{c.channel}": c.channel for c in CAMERAS
} | {"pip": "pip-front"} | {
    f"pip_{ch}": f"pip-{ch}" for ch in _PARTNERS
}


_INSTANCE_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


def instance_slug(name: str) -> str:
    """Filename-safe form of the instance name: runs of unsafe chars
    collapse to ``_``; if nothing usable survives, fall back to the
    default so the legacy export filename never goes empty. Case
    variants of the default name normalise to the canonical
    ``viofosync``."""
    slug = _INSTANCE_SLUG_RE.sub("_", name or "").strip("._-")
    if not slug or slug.lower() == "viofosync":
        return "viofosync"
    return slug


def build_basename(clips: List[dict], label: str) -> str:
    """Stem (no extension) for a set of clips and a camera label.

    Same day  -> ``2024-03-15_1430-1502_front_4clips``
    One clip  -> ``2024-03-15_1430_front_1clip`` (range collapses)
    Spans days-> ``2024-03-15_to_2024-03-17_front_12clips`` (no times)
    """
    times = sorted(
        _dt.datetime.fromtimestamp(c["timestamp"]) for c in clips
    )
    start, end = times[0], times[-1]
    n = len(times)
    count = f"{n}clip" if n == 1 else f"{n}clips"

    if start.date() == end.date():
        day = start.strftime("%Y-%m-%d")
        if start.strftime("%H%M") == end.strftime("%H%M"):
            stamp = f"{day}_{start.strftime('%H%M')}"
        else:
            stamp = (
                f"{day}_{start.strftime('%H%M')}-{end.strftime('%H%M')}"
            )
    else:
        stamp = (
            f"{start.strftime('%Y-%m-%d')}_to_{end.strftime('%Y-%m-%d')}"
        )
    return f"{stamp}_{label}_{count}"


def parse_clip_ids(raw: str) -> List[int]:
    """Read the export_jobs.clip_ids JSON column, which is either a
    bare list (legacy) or ``{"clip_ids": [...], "encoder": ...}``.

    Best-effort: returns ``[]`` on bad JSON, an unexpected shape, or
    non-integer ids rather than raising — the download path that
    relies on it degrades to the legacy filename instead of 500ing.
    """
    try:
        data = _json.loads(raw)
        if isinstance(data, dict):
            data = data.get("clip_ids", [])
        if not isinstance(data, list):
            return []
        return [int(x) for x in data]
    except (ValueError, TypeError):
        return []


def export_download_name(
    job_type: str, clips: List[dict], job_id: int,
    instance_name: str = "viofosync",
) -> str:
    """Filename for an export download. Best-effort: falls back to
    the legacy name when there's nothing to derive from."""
    label = LABEL_FOR_TYPE.get(job_type)
    if not label or not clips:
        return f"{instance_slug(instance_name)}_export_{job_id}.mp4"
    return f"{build_basename(clips, label)}.mp4"


# --- Filename-derived SQL fragments ---------------------------------------
#
# Two on-disk filename layouts exist:
#   standard: ``YYYY_MMDD_HHMMSS_NNNN[PE]?<letter>.MP4``
#   compact:  ``YYYYMMDDHHMMSS_NNNNNN.MP4`` — some single-channel units list
#             recordings with no datetime separators and no camera suffix;
#             the sole lens is the GPS-bearing one.
# Discriminators: standard has ``_`` at position 5 and a camera letter at -5;
# compact has digits in both places. The GPS letter is interpolated rather
# than bound (it is a one-character registry constant, not user input) so the
# fragments carry no SQL parameters — callers can't get param order wrong.


def suffixless_sql(col: str = "filename") -> str:
    """SQL: the name is compact/suffix-less (a digit where the camera
    letter would sit)."""
    return f"substr({col}, -5, 1) BETWEEN '0' AND '9'"


def gps_lens_sql(col: str = "filename") -> str:
    """SQL: the clip is the GPS-bearing lens — the registry's GPS letter,
    or a suffix-less single-channel name (which IS that lens)."""
    return (
        f"(upper(substr({col}, -5, 1)) = '{GPS_CAMERA_LETTER}' "
        f"OR {suffixless_sql(col)})"
    )


def camera_letter_sql(col: str = "filename") -> str:
    """SQL: the clip's camera letter; suffix-less names default to the
    GPS lens."""
    return (
        f"CASE WHEN {suffixless_sql(col)} THEN '{GPS_CAMERA_LETTER}' "
        f"ELSE upper(substr({col}, -5, 1)) END"
    )


def is_ro_source(source_dir: str | None) -> bool:
    """True when a queue ``source_dir`` puts the clip in the dashcam's RO
    (locked) folder.

    ``source_dir`` is the listing filepath verbatim, so it is
    ``/DCIM/Movie/RO/X.MP4`` in HTML listing mode but
    ``A:\\DCIM\\Movie\\RO\\X.MP4`` in XML listing mode; either separator
    counts, as does a path that ends at the RO folder itself.
    :func:`ro_source_sql` is the SQL twin — keep the two in step."""
    norm = (source_dir or "").replace("\\", "/").upper()
    return "/RO/" in norm or norm.endswith("/RO")


def ro_source_sql(col: str = "source_dir") -> str:
    """SQL twin of :func:`is_ro_source` (``LIKE`` is already
    case-insensitive for ASCII)."""
    norm = f"replace({col}, '\\', '/')"
    return f"({norm} LIKE '%/RO/%' OR {norm} LIKE '%/RO')"


def event_type_sql(col: str = "filename") -> str:
    """SQL: ``'parking'`` / ``'event'`` / ``'normal'`` from the filename's
    event prefix — the byte before the camera letter, which is ``P``, ``E``,
    or (for normal clips and for suffix-less compact names) a digit.

    Matches what :func:`queue._event_from_filename` stores at enqueue time,
    including leaving RO out: RO is a directory property, not a filename
    one, so it comes from ``source_dir`` instead."""
    prefix = f"upper(substr({col}, -6, 1))"
    return (
        f"CASE {prefix} WHEN 'P' THEN 'parking' "
        f"WHEN 'E' THEN 'event' ELSE 'normal' END"
    )


def is_registry_camera_sql(col: str = "filename") -> str:
    """SQL: the filename's derived camera letter is one the registry knows
    — i.e. the name parses as a recording of a camera we support. Letters
    come from the registry, so adding a camera widens this automatically."""
    letters = "', '".join(c.letter for c in CAMERAS)
    return f"{camera_letter_sql(col)} IN ('{letters}')"


def _stamp14_sql(col: str) -> str:
    """SQL: the filename's 14-digit ``YYYYMMDDHHMMSS`` stamp, normalized
    across every separator layout.

    ``downloaded_filename_re`` makes both datetime separators optional, so
    the stamp occupies 14, 15, or 16 leading characters. Stripping the
    separators out of the first 16 and keeping 14 digits handles all of
    them in one expression — no per-layout branch to add (or forget: the
    branch that took 14 raw characters off an A129 Pro name kept the
    separator and dropped the seconds' last digit, so captures under ten
    seconds apart collapsed onto one key). Anything past the stamp is
    sequence digits, which the truncation discards.
    """
    return f"substr(replace(substr({col}, 1, 16), '_', ''), 1, 14)"


def day_key_sql(col: str = "filename") -> str:
    """SQL: the clip's ``YYYY-MM-DD`` day key from the filename, for every
    layout. Derived from the name rather than ``recorded_at`` so grouping
    is stable for rows missing a timestamp and immune to unixepoch/localtime
    conversion drift."""
    s = _stamp14_sql(col)
    return (
        f"substr({s}, 1, 4) || '-' || substr({s}, 5, 2) "
        f"|| '-' || substr({s}, 7, 2)"
    )


def capture_key_sql(col: str = "filename") -> str:
    """SQL: the clip's 14-digit ``YYYYMMDDHHMMSS`` capture key, normalized
    across every filename layout (raw prefixes don't collate — ``'_'`` sorts
    after ``'9'``). Sequence numbers do not affect it."""
    return _stamp14_sql(col)


def capture_epoch_sql(col: str = "filename") -> str:
    """SQL: the filename's timestamp as integer seconds, for every layout.

    The wall-clock stamp is read as if it were UTC, so the value is not a
    true unix time; it is only for comparing and ordering clips, which it
    does across minute, hour and day boundaries. Derived from the name, not
    ``recorded_at`` (which the XML listing fills from the camera's own TIME
    field), so every row and table agrees. ``db.py`` indexes this
    expression on ``download_queue.filename`` and ``clip_index.basename``;
    the planner matches the index only when the expression is spelled
    exactly as here.
    """
    s = capture_key_sql(col)
    return (
        f"CAST(strftime('%s', substr({s}, 1, 4) || '-' || substr({s}, 5, 2)"
        f" || '-' || substr({s}, 7, 2) || ' ' || substr({s}, 9, 2)"
        f" || ':' || substr({s}, 11, 2) || ':' || substr({s}, 13, 2))"
        f" AS INTEGER)"
    )


def _same_kind_sql(col_a: str, col_b: str) -> str:
    """SQL: both names are parking clips, or neither is — the split the
    Python pairers make (``pairing.group_captures`` keyed on event_type)."""
    return (
        f"(({event_type_sql(col_a)}) = 'parking') "
        f"= (({event_type_sql(col_b)}) = 'parking')"
    )


def same_capture_sql(col_a: str, col_b: str) -> str:
    """SQL: two filenames belong to one capture — same parking/normal kind,
    timestamps within ``pairing.PAIR_TOLERANCE_S`` (some cameras stamp a
    capture's lenses a second or two apart). Range-shaped on ``col_a`` so
    the expression index serves it."""
    a, b = capture_epoch_sql(col_a), capture_epoch_sql(col_b)
    return (
        f"{a} BETWEEN {b} - {PAIR_TOLERANCE_S} AND {b} + {PAIR_TOLERANCE_S}"
        f" AND {_same_kind_sql(col_a, col_b)}"
    )


def _other_lens_sibling_sql(alias: str, row: str) -> str:
    """SQL: ``alias`` is a GPS-bearing lens of ``row``'s capture."""
    a, r = f"{alias}.filename", f"{row}.filename"
    return f"{same_capture_sql(a, r)} AND {gps_lens_sql(a)}"


def gps_sibling_id_sql(row: str = "dq") -> str:
    """Correlated SQL: the id of the GPS-bearing sibling of the
    ``download_queue`` row aliased ``row``, or NULL.

    A GPS-bearing lens (and a compact single-channel name, which is one) is
    its own sibling and answers with its own id without searching. Any other
    lens's sibling is a GPS-bearing lens of the same capture
    (:func:`same_capture_sql`) — matched on the filename's timestamp, never
    on the sequence number, which parking captures give each lens
    separately. Where two match (two fronts within the tolerance), the
    nearest in time wins, then the lowest id.

    The distance is computed in a derived table, not in ORDER BY: SQLite
    3.46 and older can't resolve an outer column referenced from a
    subquery's ORDER BY."""
    r = f"{row}.filename"
    return (
        f"CASE WHEN {gps_lens_sql(r)} THEN {row}.id ELSE ("
        f"SELECT id FROM (SELECT s.id, abs({capture_epoch_sql('s.filename')}"
        f" - {capture_epoch_sql(r)}) AS skew FROM download_queue s "
        f"WHERE {_other_lens_sibling_sql('s', row)}) "
        f"ORDER BY skew, id LIMIT 1) END"
    )


def gps_sibling_sql(alias: str = "f", row: str = "dq") -> str:
    """Correlated SQL: the ``download_queue`` row aliased ``alias`` is the
    GPS-bearing sibling of the row aliased ``row``
    (:func:`gps_sibling_id_sql`). A rowid equality, so the planner looks the
    sibling up by primary key whatever else the query filters on."""
    return f"{alias}.id = {gps_sibling_id_sql(row)}"


def newest_capture_sql(col: str = "filename") -> str:
    """SQL: the clip belongs to the newest capture still on the camera
    (newest non-gone queue row), within ``pairing.PAIR_TOLERANCE_S`` so a
    lens stamped a second or two either side of the newest file counts."""
    return (
        f"{capture_epoch_sql(col)} >= ("
        f"SELECT MAX({capture_epoch_sql('filename')}) FROM download_queue "
        f"WHERE state <> 'gone') - {PAIR_TOLERANCE_S}"
    )


# --- Timeline camera channels -------------------------------------------

# Channel keys/labels come straight from the registry; "other" is the
# fallback channel_of() uses for unrecognised codes. channel_of itself
# lives in viofosync_lib.cameras and is re-exported above.
CHANNEL_ORDER = [c.channel for c in CAMERAS] + ["other"]
CHANNEL_LABELS = {c.channel: c.label for c in CAMERAS} | {
    "other": "Other",
}
