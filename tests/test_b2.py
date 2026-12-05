"""B2 tools: the vectorized segmenter in tools/b2_eval equals vision/action.TemporalSegmenter; every recorded
motion has a B2 label."""
import numpy as np

from tools.b2_data import B2_MOTION
from tools.b2_eval import runs
from vision.action import TemporalSegmenter


def _reference(ts, hit, min_dur, max_gap):
    seg, ev = TemporalSegmenter(min_dur, max_gap), []
    for t, h in zip(ts, hit):
        ev += seg.update("S1", float(t), ("glasses_touch", 1.0) if h else None)
        ev += seg.advance(float(t))
    ev += seg.flush()
    return [(e.t_start, e.t_end) for e in ev]


def test_runs_matches_temporal_segmenter():
    rng = np.random.default_rng(0)
    for _ in range(200):
        ts = np.cumsum(rng.uniform(0.08, 0.14, 300))
        hit = rng.random(300) < rng.uniform(0.1, 0.9)
        md, mg = float(rng.choice([0.0, 0.3, 0.8])), float(rng.choice([0.11, 0.2, 0.5]))
        assert [(float(a), float(b)) for a, b in runs(ts, hit, md, mg)] == _reference(ts, hit, md, mg)


def test_motion_labels():
    assert B2_MOTION["chin_rest"] is False and B2_MOTION["exam_activity"] is None
    assert all(B2_MOTION[m] for m in ("single_press", "double_press", "temple_adjust", "temple_scratch",
                                      "ear_touch", "bridge_adjust", "eye_rub"))
