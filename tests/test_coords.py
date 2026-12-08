from vision.coords import px_to_mm


def test_px_to_mm():
    c = {"mm_per_px": 0.5, "origin_x": 10, "origin_y": -20}
    assert px_to_mm(100, 200, c) == (60.0, 80.0)
