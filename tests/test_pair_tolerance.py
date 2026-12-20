"""Same-capture clips pair even when the lenses' timestamps differ slightly.

Some cameras (seen on an A229 Plus 2ch, parking mode low-bitrate) stamp the
front and rear files of one capture a second or two apart. Every pairer groups
clips through ``pairing.group_captures``, which joins clips of the same kind
within ``PAIR_TOLERANCE_S`` of each other, one clip per slot.
"""
from __future__ import annotations

import datetime as _dt
import types

from web.db import Database
from web.routers import archive
from web.services.exporter import ExportWorker
from web.services.pairing import PAIR_TOLERANCE_S, group_captures, same_capture

T0 = int(_dt.datetime(2026, 6, 18, 2, 36, 51).timestamp())
DAY = "2026-06-18"


def _item(camera, ts, kind="normal"):
    return {"camera": camera, "timestamp": ts, "event_type": kind}


def _group(items):
    return group_captures(
        items,
        timestamp=lambda c: c["timestamp"],
        kind=lambda c: c["event_type"],
        slot=lambda c: "front" if c["camera"].endswith("F") else "rear",
    )


# --- the helper -----------------------------------------------------------


def test_tolerance_is_a_few_seconds():
    assert 2 <= PAIR_TOLERANCE_S < 60


def test_exact_timestamps_pair():
    (key, kind, slots), = _group([_item("F", T0), _item("R", T0)])
    assert key == T0
    assert kind == "normal"
    assert set(slots) == {"front", "rear"}


def test_parking_skew_rear_later_pairs():
    f, r = _item("PF", T0, "parking"), _item("PR", T0 + 2, "parking")
    (key, kind, slots), = _group([f, r])
    assert key == T0
    assert kind == "parking"
    assert slots == {"front": f, "rear": r}


def test_parking_skew_rear_earlier_pairs_keyed_on_earliest():
    f, r = _item("PF", T0, "parking"), _item("PR", T0 - 1, "parking")
    (key, _, slots), = _group([f, r])
    assert key == T0 - 1
    assert slots == {"front": f, "rear": r}


def test_input_order_does_not_matter():
    items = [_item("R", T0 + 1), _item("F", T0)]
    assert _group(items) == _group(list(reversed(items)))


def test_skew_beyond_tolerance_does_not_pair():
    groups = _group([_item("F", T0), _item("R", T0 + PAIR_TOLERANCE_S + 1)])
    assert len(groups) == 2


def test_consecutive_captures_stay_apart():
    # Two 3-minute parking captures, each with a skewed rear.
    items = [
        _item("PF", T0, "parking"), _item("PR", T0 + 2, "parking"),
        _item("PF", T0 + 180, "parking"), _item("PR", T0 + 181, "parking"),
    ]
    groups = _group(items)
    assert [g[0] for g in groups] == [T0, T0 + 180]
    assert all(set(g[2]) == {"front", "rear"} for g in groups)
    assert groups[1][2]["rear"]["timestamp"] == T0 + 181


def test_filled_slot_is_not_overwritten():
    first, second = _item("F", T0), _item("F", T0 + 1)
    groups = _group([first, second, _item("R", T0 + 1)])
    # The second front starts its own group; neither front is dropped.
    fronts = [g[2]["front"] for g in groups]
    assert first in fronts and second in fronts
    assert len(groups) == 2


def test_kinds_stay_apart():
    groups = _group([_item("F", T0, "normal"), _item("R", T0 + 1, "parking")])
    assert len(groups) == 2


def test_same_capture():
    assert same_capture(T0, T0 + PAIR_TOLERANCE_S)
    assert same_capture(T0, T0 - PAIR_TOLERANCE_S)
    assert not same_capture(T0, T0 + PAIR_TOLERANCE_S + 1)


# --- archive day view -----------------------------------------------------


def _req(db, *, gps_triage):
    snap = types.SimpleNamespace(gps_triage=gps_triage)
    provider = types.SimpleNamespace(get=lambda: snap)
    state = types.SimpleNamespace(db=db, settings_provider=provider)
    return types.SimpleNamespace(app=types.SimpleNamespace(state=state))


def _seed_clip(db, filename, *, camera, ts, seq, kind="parking"):
    with db.write() as c:
        c.execute(
            "INSERT INTO clip_index "
            "(path, basename, group_name, timestamp, camera, sequence, "
            " event_type, size_bytes, has_gpx, gps_examined, scanned_at, locked) "
            "VALUES (?,?,?,?,?,?,?,1,0,1,?,0)",
            (f"/rec/{DAY}/{filename}", filename, DAY, ts, camera, seq, kind, ts),
        )


KW = dict(time_from=None, time_to=None, driving=True, parking=True, ro=True)


def test_get_day_pairs_skewed_parking_clips(tmp_path):
    db = Database(str(tmp_path / "v.db"))
    _seed_clip(db, "2026_0618_023651_020753PF.MP4", camera="PF", ts=T0, seq=20753)
    _seed_clip(db, "2026_0618_023653_020755PR.MP4", camera="PR", ts=T0 + 2, seq=20755)
    out = archive.get_day(_req(db, gps_triage=False), DAY, **KW)
    (pair,) = out["clips"]
    assert pair["timestamp"] == T0
    assert pair["event_type"] == "parking"
    assert pair["sequence"] == 20753  # the front's
    assert pair["front"]["camera"] == "PF"
    assert pair["rear"]["camera"] == "PR"


def test_get_day_keeps_consecutive_skewed_captures_apart(tmp_path):
    db = Database(str(tmp_path / "v.db"))
    _seed_clip(db, "a_PF.MP4", camera="PF", ts=T0, seq=1)
    _seed_clip(db, "a_PR.MP4", camera="PR", ts=T0 - 1, seq=2)
    _seed_clip(db, "b_PF.MP4", camera="PF", ts=T0 + 180, seq=3)
    _seed_clip(db, "b_PR.MP4", camera="PR", ts=T0 + 182, seq=4)
    out = archive.get_day(_req(db, gps_triage=False), DAY, **KW)
    # Newest first.
    assert [p["timestamp"] for p in out["clips"]] == [T0 + 180, T0 - 1]
    assert all(p["front"] and p["rear"] for p in out["clips"])


def test_get_day_merges_skewed_remote_rear(tmp_path, monkeypatch):
    db = Database(str(tmp_path / "v.db"))
    _seed_clip(db, "a_PF.MP4", camera="PF", ts=T0, seq=1)
    placeholder = {
        "remote": True, "timestamp": T0 + 2, "sequence": 0,
        "event_type": "parking", "locked": 0, "iso": "",
        "front": None, "rear": {"remote": True, "filename": "a_PR.MP4",
                                "state": "pending", "locked": 0},
        "tele": None, "interior": None,
    }
    monkeypatch.setattr(archive, "remote_day_clips", lambda *a, **k: [placeholder])
    out = archive.get_day(_req(db, gps_triage=True), DAY, **KW)
    (pair,) = out["clips"]
    assert pair["front"]["camera"] == "PF"
    assert pair["rear"]["remote"] is True


def test_remote_day_clips_groups_skewed_lenses(tmp_path, monkeypatch):
    """remote_day_clips pairs its rows through the same helper. The SQL that
    picks qualifying rows is exercised elsewhere; here the rows are given."""
    rows = [
        {"filename": "a_PF.MP4", "source_dir": "/DCIM/Movie/Parking",
         "camera": "PF", "event_type": "parking", "recorded_at": T0,
         "triaged_at": 1, "gps_points": 3, "state": "pending",
         "skip_reason": None, "locked": 0},
        {"filename": "a_PR.MP4", "source_dir": "/DCIM/Movie/Parking",
         "camera": "PR", "event_type": "parking", "recorded_at": T0 + 1,
         "triaged_at": None, "gps_points": None, "state": "pending",
         "skip_reason": None, "locked": 0},
    ]

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, *a, **k):
            return types.SimpleNamespace(fetchall=lambda: rows)

    db = types.SimpleNamespace(conn=_Conn)
    (pair,) = archive.remote_day_clips(db, DAY)
    assert pair["timestamp"] == T0
    assert pair["front"]["filename"] == "a_PF.MP4"
    assert pair["rear"]["filename"] == "a_PR.MP4"


# --- exporter ---------------------------------------------------------------


def test_exporter_pairs_skewed_clips():
    f = {**_item("PF", T0, "parking"), "path": "/x/f.MP4"}
    r = {**_item("PR", T0 + 2, "parking"), "path": "/x/r.MP4"}
    f2 = {**_item("PF", T0 + 180, "parking"), "path": "/x/f2.MP4"}
    r2 = {**_item("PR", T0 + 179, "parking"), "path": "/x/r2.MP4"}
    pairs = ExportWorker._pair_clips([r2, f, f2, r])
    assert [p["front"]["path"] for _, p in pairs] == ["/x/f.MP4", "/x/f2.MP4"]
    assert [p["rear"]["path"] for _, p in pairs] == ["/x/r.MP4", "/x/r2.MP4"]
