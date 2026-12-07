"""Pipeline stage 0: the seat map from the first seconds of the exam camera (vision.seats: auto).

Examinees are seated when the exam starts and stay put (vision/seats.py), so the people the camera sees during
the first `vision.seat_init.seconds` define the seats:
  1. per frame, the anchor of every detected person (vision/seats.py anchor: shoulder midpoint, else bbox centre);
  2. K = the most common person count over those frames (a person missed in one frame does not remove a seat);
  3. K seat centres: k-medians of all anchors, started from a frame with K people;
  4. seat polygons = the Voronoi cells of the centres, clipped to the frame: every point of the image belongs to
     the nearest seat. This needs no margin constant, and a person who leans stays in their own seat as long as
     they stay nearer to their own centre than to a neighbour's.
Seats are named S1..SK by the centre's x (left to right in the image). The result is written next to the run
outputs (seat_init.json) so the demo view and the report show which seats the system set up.
"""
from __future__ import annotations

from collections import Counter
from typing import Optional

import cv2
import numpy as np

from common.events import Person
from vision.seats import anchor

KMEDIANS_ITERS = 10   # analysis choice: assignment/median updates until the centres settle (they do in 2-3 here)


def seat_centres(frames: list[list[tuple[float, float]]]) -> np.ndarray:
    """K seat centres from per-frame anchor lists (K = the modal count)."""
    counts = Counter(len(f) for f in frames if f)
    if not counts:
        return np.zeros((0, 2))
    k = counts.most_common(1)[0][0]
    pts = np.array([p for f in frames for p in f], float)
    c = np.array(next(f for f in frames if len(f) == k), float)
    for _ in range(KMEDIANS_ITERS):
        lab = np.argmin(((pts[:, None, :] - c[None, :, :]) ** 2).sum(-1), axis=1)
        c = np.array([np.median(pts[lab == j], axis=0) if (lab == j).any() else c[j] for j in range(k)])
    return c[np.argsort(c[:, 0])]


def voronoi_seats(centres: np.ndarray, width: int, height: int) -> dict[str, list[list[float]]]:
    """Voronoi cells of the centres clipped to the frame -> {S1: polygon, ...} in centre order."""
    if len(centres) == 1:
        return {"S1": [[0, 0], [width, 0], [width, height], [0, height]]}
    sub = cv2.Subdiv2D((-4 * width, -4 * height, 9 * width, 9 * height))   # room so outer cells close
    for x, y in centres:
        sub.insert((float(x), float(y)))
    facets, fcentres = sub.getVoronoiFacetList([])
    frame = np.array([[0, 0], [width, 0], [width, height], [0, height]], np.float32)
    seats = {}
    for i, (x, y) in enumerate(centres):
        j = int(np.argmin([(fx - x) ** 2 + (fy - y) ** 2 for fx, fy in fcentres]))
        cell = np.asarray(facets[j], np.float32)
        _, clipped = cv2.intersectConvexConvex(cell, frame)
        seats[f"S{i + 1}"] = [[round(float(px), 1), round(float(py), 1)] for px, py in clipped.reshape(-1, 2)]
    return seats


class SeatInit:
    """Collects anchors until `seconds` of video have passed, then returns the seat map once."""

    def __init__(self, seconds: float, kpt_conf: float):
        self.seconds, self.kpt_conf = seconds, kpt_conf
        self.t0: Optional[float] = None
        self.frames: list[list[tuple[float, float]]] = []
        self.shape: Optional[tuple[int, int]] = None

    def add(self, ts: float, persons: list[Person], frame_wh: tuple[int, int]) -> Optional[dict]:
        self.t0 = ts if self.t0 is None else self.t0
        self.shape = frame_wh
        self.frames.append([anchor(p, self.kpt_conf) for p in persons])
        if ts - self.t0 < self.seconds:
            return None
        c = seat_centres(self.frames)
        if not len(c):
            self.t0, self.frames = None, []          # nobody seen yet: keep looking
            return None
        return voronoi_seats(c, *frame_wh)

    def summary(self, seats: dict) -> dict:
        counts = Counter(len(f) for f in self.frames)
        return {"frames": len(self.frames), "seconds": self.seconds, "person_counts": dict(sorted(counts.items())),
                "seats": seats}
