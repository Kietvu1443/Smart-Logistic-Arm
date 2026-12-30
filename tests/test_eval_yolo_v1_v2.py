from tools import eval_yolo_v1_v2 as ev


def test_evaluate_slice_and_background_fp():
    records = [
        {"gt": [(10, 10, 50, 50)], "preds": [(10, 10, 50, 50, 0.9)], "condition": "normal"},
        {"gt": [(10, 10, 50, 50)], "preds": [(10, 10, 50, 50, 0.8), (100, 100, 120, 120, 0.4)], "condition": "damaged"},
    ]
    m = ev.evaluate_slice(records, conf_thr=0.25)
    assert m["gt_boxes"] == 2
    assert m["recall"] == 1.0
    assert m["precision"] == round(2 / 3, 4)
    assert m["map50"] > 0.9

    bg = [
        {"gt": [], "preds": [(0, 0, 20, 20, 0.6)], "condition": "background"},
        {"gt": [], "preds": [(0, 0, 20, 20, 0.1)], "condition": "background"},
    ]
    bfp = ev.evaluate_background_fps(bg, conf_thr=0.25)
    assert bfp["bg_images"] == 2
    assert bfp["fp_images"] == 1
    assert bfp["fp_boxes"] == 1
    assert bfp["fp_image_rate"] == 0.5
    assert bfp["max_fp_conf"] == 0.6


def test_evaluate_localization_failures():
    recs = [
        {"stem": "a", "box_size": "3x2", "condition": "normal", "gt": [(0, 0, 100, 100)], "preds": [(0, 0, 80, 100, 0.9)]},
        {"stem": "b", "box_size": "4x4", "condition": "damaged", "gt": [(0, 0, 100, 100)], "preds": [(0, 0, 70, 100, 0.8)]},
        {"stem": "c", "box_size": "6x3", "condition": "normal", "gt": [(0, 0, 100, 100)], "preds": []},
    ]
    lf = ev.evaluate_localization_failures(recs, conf_thr=0.25, low_iou_thr=0.75)
    assert lf["fn_count"] == 1 and lf["fn_stems_sample"] == ["c"]
    assert lf["low_iou_count"] == 1 and lf["low_iou_matches"][0]["stem"] == "b"
    assert lf["min_matched_iou"] == 0.7


def test_format_report_md():
    fake = {
        "V1": {
            "weights": "models/best.pt",
            "manifest_sha256": "abc123",
            "slices": {
                "overall_all": {"images": 10, "gt_boxes": 9, "precision": 0.9, "recall": 0.8, "map50": 0.85, "map50_95": 0.7, "mean_iou": 0.82},
            },
            "background_fp": {"bg_images": 1, "fp_images": 0, "fp_boxes": 0, "fp_image_rate": 0.0, "max_fp_conf": 0.0},
            "latency_ms": {"cpu": {"mean_ms": 20.0, "median_ms": 19.5, "p95_ms": 22.0}},
        }
    }
    md = ev.format_report_md(fake)
    assert "V1" in md and "overall_all" in md and "Background False Positives" in md
