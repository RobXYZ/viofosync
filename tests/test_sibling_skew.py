"""The SQL that ties a capture's lenses together tolerates timestamp skew.

Some cameras (seen on an A229 Plus 2ch in parking mode) stamp the front and
rear files of one capture a second or two apart. The GPS-sibling match
(triage gate, GPS badge, archive placeholders) and the newest-capture guard
treat lenses within ``pairing.PAIR_TOLERANCE_S`` of each other as one
capture, the same rule the Python pairers use.
"""
from __future__ import annotations

import datetime as _dt
import sqlite3
import time
import types

from viofosync_lib import IncompleteRecording
from web.db import Database
from web.routers import archive
from web.services import queue as q
from web.services import triage
from web.services.naming import capture_epoch_sql
from web.services.sync_worker import run_recording_status_release

# One parking capture whose rear is stamped 2 s after the front, the next
# capture three minutes later.
PF = "2026_0618_023651_020753PF.MP4"
PR = "2026_0618_023653_020755PR.MP4"
PF_NEXT = "2026_0618_023951_020757PF.MP4"
PR_NEXT = "2026_0618_023950_020759PR.MP4"
DAY = "2026-06-18"
TS = int(_dt.datetime(2026, 6, 18, 2, 36, 51).timestamp())


def _seed(db, filename, **cols):
    now = int(time.time())
    base = dict(
        source_dir="/DCIM/Movie/Parking", camera=filename[-6:-4].strip("_0123456789"),
        event_type="parking" if filename[-6] == "P" else "normal",
        state="pending", enqueued_at=now, recorded_at=now - 10_000,
    )
    base.update(cols)
    keys = ",".join(base)
    marks = ",".join("?" * len(base))
    with db.write() as c:
        c.execute(
            f"INSERT INTO download_queue (filename,{keys}) VALUES (?,{marks})",
            (filename, *base.values()),
        )


def _set(db, filename, **cols):
    sets = ", ".join(f"{k}=?" for k in cols)
    with db.write() as c:
        c.execute(
            f"UPDATE download_queue SET {sets} WHERE filename=?",
            (*cols.values(), filename),
        )


def _row(db, filename):
    with db.conn() as c:
        return dict(c.execute(
            "SELECT * FROM download_queue WHERE filename=?", (filename,)
        ).fetchone())


# --- capture_epoch_sql ----------------------------------------------------


def _epoch(filename):
    c = sqlite3.connect(":memory:")
    try:
        return c.execute(f"SELECT {capture_epoch_sql(':n')}", {"n": filename}).fetchone()[0]
    finally:
        c.close()


def test_epoch_counts_seconds():
    assert _epoch(PR) - _epoch(PF) == 2
    assert _epoch(PF_NEXT) - _epoch(PF) == 180


def test_epoch_is_layout_agnostic():
    assert {
        _epoch(n) for n in (
            "2026_0628_133416_0001F.MP4",
            "20260628_133416_0001F.MP4",
            "2026_0628133416_0001F.MP4",
            "20260628133416_000123.MP4",
        )
    } == {_epoch("2026_0628_133416_0001F.MP4")}


def test_epoch_crosses_a_minute():
    assert _epoch("2026_0618_023700_0002PR.MP4") - _epoch(
        "2026_0618_023659_0001PF.MP4") == 1


# --- triage gate ----------------------------------------------------------


def test_skewed_rear_is_gated_until_front_triaged(tmp_path):
    db = Database(str(tmp_path / "v.db"))
    _seed(db, PF)
    _seed(db, PR)
    assert q.next_pending(db, triage_gate=True) is None
    _set(db, PF, triaged_at=int(time.time()), gps_points=5)
    assert q.next_pending(db, triage_gate=True) is not None


def test_rear_earlier_than_front_is_gated(tmp_path):
    db = Database(str(tmp_path / "v.db"))
    _seed(db, PF_NEXT)
    _seed(db, PR_NEXT)  # 1 s before its front
    assert q.next_pending(db, triage_gate=True) is None


def test_gate_does_not_reach_the_next_capture(tmp_path):
    db = Database(str(tmp_path / "v.db"))
    _seed(db, PR, triaged_at=None)
    _seed(db, PF_NEXT)  # pending triage, three minutes later
    item = q.next_pending(db, triage_gate=True)
    assert item is not None and item.filename == PR


def test_gate_keeps_parking_and_normal_apart(tmp_path):
    db = Database(str(tmp_path / "v.db"))
    _seed(db, "2026_0618_023651_0001F.MP4")    # normal front, pending triage
    _seed(db, "2026_0618_023652_0002PR.MP4")   # parking rear 1 s later
    item = q.next_pending(db, triage_gate=True)
    assert item is not None and item.filename.endswith("PR.MP4")


def test_gate_finds_the_sibling_by_primary_key(tmp_path):
    """The gate's sibling lookup is a rowid search, not a scan of every
    pending row per pending row."""
    db = Database(str(tmp_path / "v.db"))
    with db.conn() as c:
        plan = [r[3] for r in c.execute(
            "EXPLAIN QUERY PLAN SELECT 1 FROM download_queue dq "
            "WHERE dq.state='pending' AND NOT EXISTS ("
            f"SELECT 1 FROM download_queue f WHERE {q.GPS_SIBLING_SQL} "
            "AND f.state='pending' AND f.triaged_at IS NULL)"
        )]
    assert any("SEARCH f USING INTEGER PRIMARY KEY" in p for p in plan), plan
    assert any("idx_queue_capture_epoch" in p for p in plan), plan


def test_front_is_its_own_sibling(tmp_path):
    """A GPS lens a second from another capture's front still answers for
    itself: a triaged front isn't held by a neighbour's pending triage."""
    db = Database(str(tmp_path / "v.db"))
    _seed(db, "2026_0618_023651_0001PF.MP4")  # pending triage
    _seed(db, "2026_0618_023652_0002PF.MP4", triaged_at=1, gps_points=3)
    item = q.next_pending(db, triage_gate=True)
    assert item is not None and item.filename == "2026_0618_023652_0002PF.MP4"


# --- GPS badge (sibling join) --------------------------------------------


def _state_for(items, fn):
    return next(it["gps_state"] for it in items if it["filename"] == fn)


def test_badge_implied_from_skewed_front(tmp_path):
    db = Database(str(tmp_path / "v.db"))
    _seed(db, PF, triaged_at=int(time.time()), gps_points=9)
    _seed(db, PR)
    items = q.list_page(db, per_page=100)["items"]
    assert _state_for(items, PR) == "ok"


def test_sibling_join_never_duplicates_rows(tmp_path):
    db = Database(str(tmp_path / "v.db"))
    _seed(db, "2026_0618_023651_0001PF.MP4", triaged_at=1, gps_points=1)
    _seed(db, "2026_0618_023652_0002PF.MP4", triaged_at=1, gps_points=0)
    _seed(db, "2026_0618_023653_0003PR.MP4")
    items = q.list_page(db, per_page=100)["items"]
    assert len(items) == 3
    # The rear takes the nearest front.
    assert _state_for(items, "2026_0618_023653_0003PR.MP4") == "none"


# --- newest-capture guard -------------------------------------------------


def test_active_guard_holds_skewed_lenses_of_newest(tmp_path):
    db = Database(str(tmp_path / "v.db"))
    _seed(db, PF_NEXT, triaged_at=1)
    _seed(db, PR_NEXT, triaged_at=1)  # 1 s older than the newest front
    assert q.next_pending(db, active_guard=True) is None


def test_active_guard_frees_previous_capture(tmp_path):
    db = Database(str(tmp_path / "v.db"))
    _seed(db, PR, triaged_at=1)
    _seed(db, PF_NEXT, triaged_at=1)
    item = q.next_pending(db, active_guard=True)
    assert item is not None and item.filename == PR


def test_release_covers_skewed_lenses(tmp_path):
    db = Database(str(tmp_path / "v.db"))
    _seed(db, PF_NEXT)
    _seed(db, PR_NEXT)
    _seed(db, PF)
    assert run_recording_status_release(db, recording_state=0) == 2
    assert _row(db, PR_NEXT)["remote_complete"] == 1
    assert _row(db, PF)["remote_complete"] is None


def test_select_targets_skips_front_when_its_rear_is_newest(tmp_path):
    db = Database(str(tmp_path / "v.db"))
    _seed(db, PF)
    _seed(db, PR)  # newest file, 2 s after the front
    assert PF not in {t["filename"] for t in triage.select_targets(db)}


def test_triage_defers_front_when_its_rear_is_newest(tmp_path, monkeypatch):
    db = Database(str(tmp_path / "v.db"))
    _seed(db, PF)
    _seed(db, PR)
    monkeypatch.setattr(
        triage.vfs, "extract_remote_gps_points",
        lambda *a, **k: (_ for _ in ()).throw(IncompleteRecording("x")),
    )
    triage.triage_one(db, "http://cam", _row(db, PF), str(tmp_path), timeout=5)
    after = _row(db, PF)
    assert after["triaged_at"] is None      # still recording, not no-GPS
    assert after["triage_attempts"] == 0


# --- archive placeholders -------------------------------------------------


def test_remote_rear_qualifies_via_skewed_front_row(tmp_path):
    db = Database(str(tmp_path / "v.db"))
    _seed(db, PF, recorded_at=TS, triaged_at=1, gps_points=4)
    _seed(db, PR, recorded_at=TS + 2)
    (pair,) = archive.remote_day_clips(db, DAY)
    assert pair["front"]["filename"] == PF
    assert pair["rear"]["filename"] == PR


def test_remote_rear_qualifies_via_skewed_downloaded_front(tmp_path):
    db = Database(str(tmp_path / "v.db"))
    with db.write() as c:
        c.execute(
            "INSERT INTO clip_index "
            "(path, basename, group_name, timestamp, camera, sequence, "
            " event_type, size_bytes, has_gpx, gps_examined, scanned_at, locked) "
            "VALUES (?,?,?,?,?,?,?,1,1,1,?,0)",
            (f"/rec/{DAY}/{PF}", PF, DAY, TS, "PF", 20753, "parking", TS),
        )
    _seed(db, PR, recorded_at=TS + 2)
    (pair,) = archive.remote_day_clips(db, DAY)
    assert pair["rear"]["filename"] == PR

    # And get_day merges it into the downloaded pair.
    snap = types.SimpleNamespace(gps_triage=True)
    state = types.SimpleNamespace(
        db=db, settings_provider=types.SimpleNamespace(get=lambda: snap))
    req = types.SimpleNamespace(app=types.SimpleNamespace(state=state))
    out = archive.get_day(req, DAY, time_from=None, time_to=None,
                          driving=True, parking=True, ro=True)
    (merged,) = out["clips"]
    assert merged["front"]["basename"] == PF
    assert merged["rear"]["remote"] is True


def test_remote_rear_of_next_capture_does_not_qualify(tmp_path):
    db = Database(str(tmp_path / "v.db"))
    _seed(db, PF, recorded_at=TS, triaged_at=1, gps_points=4)
    _seed(db, "2026_0618_023955_0009PR.MP4", recorded_at=TS + 184)
    clips = archive.remote_day_clips(db, DAY)
    assert all(c["rear"] is None for c in clips)
