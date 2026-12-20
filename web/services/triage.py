# web/services/triage.py
"""GPS Triage — skeleton-track extraction for queued, not-yet-downloaded clips.

When GPS_TRIAGE is on, the sync worker calls :func:`run_pass` each cycle
(before draining downloads). For each pending front-camera clip we read its
embedded GPS track straight off the camera over HTTP byte-range requests
(reusing ``parse_moov`` + the spike-filtering ``generate_gpx``), write a
skeleton ``$RECORDINGS/.triage/<filename>.gpx`` sidecar, and record the
result on the queue row (``triaged_at`` / ``gps_points``).

The skeletons feed the archive journey view (see web/routers/archive.py); the
real per-clip sidecar written on download supersedes them.
"""
from __future__ import annotations

import http.client
import logging
import os
import shutil
import socket
import threading
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor

import viofosync_lib as vfs

from ..db import Database
from .naming import gps_lens_sql, newest_capture_sql

log = logging.getLogger("viofosync.triage")

# The camera's HTTP server resets above ~3 concurrent connections.
MAX_CONCURRENCY = 3
# How often run_pass reports progress so the UI can fill the journey map in
# during a long full-backlog pass (one report per this many triaged clips).
PROGRESS_EVERY = 20
# Stop a full-backlog pass after this many consecutive read failures — that
# many in a row means the camera dropped (car drove off), and every remaining
# read would otherwise block to timeout. The skipped clips stay un-triaged and
# retry on the next cycle once the camera is back.
ABORT_AFTER_FAILURES = 8

# Give up triaging a single clip after this many *unreadable* read failures
# (camera answered but the clip can't be decoded). Camera-offline failures
# never count, so a car that drove away does not exhaust this budget.
TRIAGE_MAX_ATTEMPTS = 5

# Per-clip backoff between unreadable retries, indexed by prior attempt count
# (1st retry waits steps[0], etc.). Mirrors the download backoff schedule.
# IMPORTANT: these values are duplicated in the SQL CASE in select_targets —
# update both together.
_TRIAGE_BACKOFF_S = (10, 30, 120, 600)


def _is_offline_error(exc: Exception) -> bool:
    """True if the failure is a camera-unreachable condition (no completed
    HTTP exchange) rather than a clip-specific read problem. An HTTPError
    means the camera answered with a status, so it is NOT offline."""
    if isinstance(exc, urllib.error.HTTPError):
        return False
    # A mid-transfer short body (http.client.IncompleteRead, and our own
    # TruncatedRead) is deliberately treated as *unreadable* (returns False
    # here), not offline — the camera did respond, so crediting one attempt
    # per mid-transfer drop is acceptable.
    return isinstance(exc, (
        urllib.error.URLError,
        socket.timeout,
        TimeoutError,
        http.client.RemoteDisconnected,
        ConnectionError,
    ))


# Don't triage a clip until its recording window has surely closed, or we read
# a half-written file with no GPS yet and cache a wrong gps_points=0 that's
# never revisited. Parking clips are time-lapse (~30 real min observed); normal
# and RO clips are <=60 s.
TRIAGE_SETTLE_S = 120            # normal / RO: 60 s clip + margin
TRIAGE_SETTLE_PARKING_S = 1860   # parking time-lapse window (~31 min)

# States whose ``.triage`` skeleton must be kept on disk. This is the single
# source of truth shared with the geofence detector (geofence._DETECT_STATES):
# a skipped clip keeps its skeleton so re-evaluation still sees the full home
# dwell. 'done'/'gone' clips are superseded by the real sidecar / never return,
# so their skeletons are swept.
SKELETON_KEEP_STATES = ("pending", "failed", "skipped", "downloading")


def triage_dir(recordings: str) -> str:
    return os.path.join(recordings, ".triage")


def skeleton_path(recordings: str, filename: str) -> str:
    return os.path.join(triage_dir(recordings), filename + ".gpx")


def select_targets(
    db: Database, *, limit: int | None = None, now: int | None = None,
) -> list[dict]:
    """Pending front-camera rows not yet triaged and past their recording
    settle window, newest first.

    Clips are deferred until their recording window has surely closed so we
    don't read a half-written file with no GPS yet and cache a wrong
    gps_points=0 that is never revisited (``triaged_at IS NULL`` prevents
    re-triage). NULL ``recorded_at`` bypasses the gate (legacy rows).

    Clips at or past ``TRIAGE_MAX_ATTEMPTS`` unreadable failures are excluded
    (they have given up); clips that failed recently wait out a per-attempt
    backoff mirroring ``_TRIAGE_BACKOFF_S`` before they are selected again.

    ``limit=None`` (the default) returns the entire un-triaged backlog so one
    pass can triage everything before the download drain runs — otherwise the
    long drain starves triage and the journey map never fills in. SQLite
    treats ``LIMIT -1`` as unbounded.

    Only the GPS-bearing lens is triaged: Viofo embeds the GPS track in one
    stream (the front), and the other lenses of the same capture share it, so
    triaging just that one covers the whole group. Which lens that is comes
    from the camera registry via ``naming.gps_lens_sql`` (compact suffix-less
    names are single-channel and count as the GPS lens), not a hard-coded
    letter; the sibling clips still show as placeholder tiles."""
    if now is None:
        now = int(time.time())
    with db.conn() as c:
        rows = c.execute(
            f"SELECT id, filename, source_dir, remote_size, recorded_at "
            f"FROM download_queue "
            f"WHERE state='pending' AND triaged_at IS NULL "
            f"AND {gps_lens_sql()} "
            f"AND NOT ({newest_capture_sql('filename')} "
            f"  AND remote_complete IS NULL) "
            f"AND (recorded_at IS NULL OR ? - recorded_at >= "
            f"     (CASE WHEN event_type='parking' THEN ? ELSE ? END)) "
            f"AND triage_attempts < ? "
            f"AND (triage_last_attempt_at IS NULL OR ? - triage_last_attempt_at "
            f"     >= (CASE triage_attempts WHEN 1 THEN 10 WHEN 2 THEN 30 "
            f"         WHEN 3 THEN 120 ELSE 600 END)) "
            f"ORDER BY recorded_at DESC, id DESC LIMIT ?",
            (now, TRIAGE_SETTLE_PARKING_S, TRIAGE_SETTLE_S,
             TRIAGE_MAX_ATTEMPTS, now,
             -1 if limit is None else limit),
        ).fetchall()
    return [dict(r) for r in rows]


def has_pending_targets(db: Database, *, now: int | None = None) -> bool:
    """True if any clip still needs triage *right now* — the same predicate as
    :func:`select_targets` (settled, un-triaged, under the give-up cap, past
    its backoff). The sync cycle uses this to hold downloads until triage is
    complete: a clip that is merely deferred (still settling) or given up does
    not count, so the drain isn't blocked forever."""
    return bool(select_targets(db, limit=1, now=now))


def _write_skeleton(recordings: str, filename: str, gpx: str) -> str:
    d = triage_dir(recordings)
    os.makedirs(d, exist_ok=True)
    final = skeleton_path(recordings, filename)
    tmp = final + ".part"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(gpx)
        os.replace(tmp, final)
    except OSError:
        # Don't leave a half-written .part behind (sweep_orphans only
        # cleans .gpx files).
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return final


def triage_one(
    db: Database, base_url: str, row: dict, recordings: str, *, timeout: float
) -> int:
    """Triage one queued clip. Returns the number of GPS points found
    (0 = no fix, -1 = read error). Sets ``triaged_at`` + ``gps_points`` on
    success/no-fix so a fixless clip is never re-attempted; a read error
    leaves the row untriaged for a later retry."""
    filename = row["filename"]
    rec = vfs.Recording(
        filename=filename,
        filepath=row["source_dir"] or "",
        size=row.get("remote_size"),
        timecode=None,
        datetime=None,
        attr=None,
    )
    try:
        points = vfs.extract_remote_gps_points(base_url, rec, timeout=timeout)
    except vfs.IncompleteRecording:
        # No finalized moov yet. If this is the unconfirmed newest capture it
        # is still recording — defer without burning an attempt (attempts stay
        # 0 so the backoff CASE rechecks in ~600 s and has_pending_targets
        # stays quiet). An older clip with no moov is truncated-final: mark it
        # no-GPS so its pair's download gate releases.
        now = int(time.time())
        with db.conn() as c:
            in_newest = c.execute(
                f"SELECT {newest_capture_sql('filename')} FROM download_queue "
                f"WHERE id=?", (row["id"],)
            ).fetchone()[0]
        is_unconfirmed_newest = bool(in_newest) and not row.get("remote_complete")
        with db.write() as c:
            if is_unconfirmed_newest:
                c.execute(
                    "UPDATE download_queue SET triage_last_attempt_at=? "
                    "WHERE id=?", (now, row["id"]),
                )
            else:
                c.execute(
                    "UPDATE download_queue SET triaged_at=?, gps_points=0 "
                    "WHERE id=?", (now, row["id"]),
                )
        log.info("triage deferred (recording in progress) for %s", filename)
        return -1
    except Exception as e:
        if _is_offline_error(e):
            # Camera unreachable (car drove away) — not the clip's fault.
            # Leave the row untriaged with no attempt bump; it retries
            # whenever the camera returns.
            log.info("triage skipped (camera offline) for %s: %s", filename, e)
        else:
            # Camera answered but the clip can't be triaged (HTTP error,
            # corrupt/truncated data) — count toward the give-up cap.
            now = int(time.time())
            with db.write() as c:
                c.execute(
                    "UPDATE download_queue SET "
                    "triage_attempts=triage_attempts+1, "
                    "triage_last_attempt_at=? WHERE id=?",
                    (now, row["id"]),
                )
            log.info("triage failed (clip unreadable) for %s: %s", filename, e)
        return -1
    if points:
        gpx = vfs.generate_gpx(points, os.path.basename(filename) + ".gpx")
        _write_skeleton(recordings, filename, gpx)
    now = int(time.time())
    with db.write() as c:
        c.execute(
            "UPDATE download_queue SET triaged_at=?, gps_points=? WHERE id=?",
            (now, len(points), row["id"]),
        )
    return len(points)


def run_pass(
    db: Database, base_url: str, recordings: str, *, timeout: float,
    cancel_check=None, progress_cb=None,
) -> dict:
    """Triage every un-triaged pending front clip concurrently (<=3), so the
    journey map fully populates before the download drain runs. A read error
    leaves a clip un-triaged for retry next cycle. Returns a summary dict.

    ``cancel_check`` (optional) aborts between clips (pause/stop).
    ``progress_cb(triaged, total, eta_s)`` (optional) is invoked once at the
    start (``0, total, None``) and every ``PROGRESS_EVERY`` clips, so the UI can
    show live progress + ETA during a long full-backlog pass."""
    sweep_orphans(db, recordings)
    targets = select_targets(db)
    if not targets:
        return {"triaged": 0, "with_gps": 0}

    total = len(targets)
    started = time.perf_counter()
    log.info("triage: starting pass — %d clip(s) to triage", total)
    if progress_cb is not None:
        progress_cb(0, total, None)

    triaged = 0
    with_gps = 0

    # Circuit breaker for a mid-pass camera drop: count consecutive read
    # failures (triage_one returns -1 only on an I/O error — a clip with no GPS
    # returns 0 and counts as success). Once tripped, queued _work calls return
    # immediately so the pass finishes promptly instead of timing out on every
    # remaining clip.
    abort = threading.Event()
    fail_streak = {"n": 0}
    fail_lock = threading.Lock()

    def _work(row):
        if abort.is_set() or (cancel_check is not None and cancel_check()):
            return None
        n = triage_one(db, base_url, row, recordings, timeout=timeout)
        with fail_lock:
            if n < 0:
                fail_streak["n"] += 1
                if fail_streak["n"] >= ABORT_AFTER_FAILURES:
                    abort.set()
            else:
                fail_streak["n"] = 0
        return n

    with ThreadPoolExecutor(max_workers=MAX_CONCURRENCY) as ex:
        for n in ex.map(_work, targets):
            if n is None or n < 0:
                continue
            triaged += 1
            if n > 0:
                with_gps += 1
            if triaged % PROGRESS_EVERY == 0:
                elapsed = time.perf_counter() - started
                log.info(
                    "triage: %d/%d clip(s) done (%.0fs elapsed, %.1fs/clip)",
                    triaged, total, elapsed, elapsed / triaged,
                )
                if progress_cb is not None:
                    eta_s = round((total - triaged) * (elapsed / triaged))
                    progress_cb(triaged, total, eta_s)
    elapsed = time.perf_counter() - started
    if abort.is_set():
        log.warning(
            "triage: stopped early after %d consecutive read failures "
            "(camera offline?); remaining clips retry next cycle",
            ABORT_AFTER_FAILURES,
        )
    log.info(
        "triage: pass complete — %d/%d clip(s), %d with GPS, in %.0fs",
        triaged, total, with_gps, elapsed,
    )
    return {"triaged": triaged, "with_gps": with_gps}


def remove_skeleton(recordings: str, filename: str) -> None:
    try:
        os.remove(skeleton_path(recordings, filename))
    except OSError:
        pass


def sweep_orphans(db: Database, recordings: str) -> int:
    """Remove skeleton sidecars whose queue row is no longer in a keep state
    (downloaded, gone, skipped-but-released, or absent). Returns the number
    removed."""
    d = triage_dir(recordings)
    if not os.path.isdir(d):
        return 0
    with db.conn() as c:
        ph = ",".join("?" * len(SKELETON_KEEP_STATES))
        live = {
            r["filename"]
            for r in c.execute(
                f"SELECT filename FROM download_queue "
                f"WHERE state IN ({ph})",
                SKELETON_KEEP_STATES,
            )
        }
    removed = 0
    for entry in os.listdir(d):
        if not entry.endswith(".gpx"):
            continue
        filename = entry[: -len(".gpx")]
        if filename in live:
            continue
        try:
            os.remove(os.path.join(d, entry))
            removed += 1
        except OSError:
            pass
    return removed


def purge_all(db: Database, recordings: str) -> None:
    """Drop the entire .triage cache and clear triage columns (used when
    GPS_TRIAGE is turned off)."""
    shutil.rmtree(triage_dir(recordings), ignore_errors=True)
    with db.write() as c:
        c.execute(
            "UPDATE download_queue SET triaged_at=NULL, gps_points=NULL "
            "WHERE triaged_at IS NOT NULL OR gps_points IS NOT NULL"
        )
