import numpy as np

from vision.seat_init import seat_centres, voronoi_seats
from vision.seats import SeatMap


def test_seat_centres_modal_count_and_voronoi():
    rng = np.random.default_rng(0)
    true = np.array([[150, 780], [620, 840], [760, 700], [990, 760], [1280, 810]], float)
    frames = []
    for i in range(30):
        pts = true + rng.normal(0, 5, true.shape)
        if i % 7 == 0:
            pts = pts[[0, 1, 3, 4]]                  # the far person missed in some frames
        frames.append([tuple(p) for p in pts])
    c = seat_centres(frames)
    assert c.shape == (5, 2)
    assert np.abs(c - true[np.argsort(true[:, 0])]).max() < 6
    seats = voronoi_seats(c, 1620, 1080)
    assert list(seats) == ["S1", "S2", "S3", "S4", "S5"]
    import cv2
    for i, (x, y) in enumerate(true):                # each person's own centre lies in its own seat only
        inside = [name for name, poly in seats.items()
                  if cv2.pointPolygonTest(np.asarray(poly, np.float32).reshape(-1, 1, 2), (float(x), float(y)), False) > 0]
        assert inside == [f"S{i + 1}"]
    area = sum(cv2.contourArea(np.asarray(p, np.float32)) for p in seats.values())
    assert abs(area - 1620 * 1080) < 1620 * 1080 * 1e-3     # the cells tile the frame
    SeatMap(seats, 0.5)                                       # usable as a seat map


def test_single_seat_covers_frame():
    seats = voronoi_seats(np.array([[100.0, 100.0]]), 640, 480)
    assert seats == {"S1": [[0, 0], [640, 0], [640, 480], [0, 480]]}
