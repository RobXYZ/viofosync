"""Group a capture's per-camera clips into one pair.

A capture records one file per lens. The lenses usually share the
filename's timestamp, but some cameras (seen on an A229 Plus 2ch in
parking mode) stamp them a second or two apart. Clips of the same kind
whose timestamps lie within ``PAIR_TOLERANCE_S`` of each other belong to
one capture; consecutive captures are a clip length (60-180 s) apart, so
the tolerance can't join two of them.

Pure functions — no DB or HTTP. Used by the archive day view, the queued
placeholders it merges in, and the export pairer.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TypeVar

T = TypeVar("T")

# Largest timestamp difference, in seconds, between lenses of one capture.
PAIR_TOLERANCE_S = 3


def same_capture(ts_a: int, ts_b: int) -> bool:
    """True when two timestamps are close enough to be one capture."""
    return abs(ts_a - ts_b) <= PAIR_TOLERANCE_S


def group_captures(
    items: Iterable[T],
    *,
    timestamp: Callable[[T], int],
    kind: Callable[[T], str],
    slot: Callable[[T], str],
) -> list[tuple[int, str, dict[str, T]]]:
    """Group items into captures: ``[(key_ts, kind, {slot: item}), ...]``
    sorted by ``(key_ts, kind)``.

    Items are taken in timestamp order (ties keep input order). Each joins
    the newest group of its kind whose earliest timestamp is within the
    tolerance and whose slot is still empty; otherwise it starts a group.
    ``key_ts`` is the group's earliest timestamp. A filled slot is never
    overwritten: a second clip for it starts a group of its own, so it stays
    visible instead of being dropped.
    """
    groups: list[tuple[int, str, dict[str, T]]] = []
    open_by_kind: dict[str, list[tuple[int, str, dict[str, T]]]] = {}
    for item in sorted(items, key=timestamp):
        ts, k, s = timestamp(item), kind(item), slot(item)
        target = None
        # Groups of a kind are opened in timestamp order, so walk back from
        # the newest and stop at the first one out of reach.
        for g in reversed(open_by_kind.get(k, ())):
            if ts - g[0] > PAIR_TOLERANCE_S:
                break
            if s not in g[2]:
                target = g
                break
        if target is None:
            target = (ts, k, {})
            open_by_kind.setdefault(k, []).append(target)
            groups.append(target)
        target[2][s] = item
    groups.sort(key=lambda g: (g[0], g[1]))
    return groups
