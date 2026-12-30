"""Phase 3A tests: fixture determinism, staged QR decoder, and Cam 2 HMI integration."""

import json
from pathlib import Path
import time

import cv2
import numpy as np
import pytest

from comms.mentor_session import ProtocolError
from qr.staged_decoder import (
    DECODER_PROFILE_FULL,
    DECODER_PROFILE_LEAN,
    QR_ATTEMPT_LIMIT,
    QUALITY_BLURRY,
    QUALITY_GOOD,
    QUALITY_LOW_CONTRAST,
    STATUS_DETECTED_UNREADABLE,
    STATUS_INVALID_PAYLOAD,
    STATUS_NOT_FOUND,
    STATUS_VALID,
    StagedQRDecoder,
    assess_image_quality,
    validate_payload,
)
from tools.qr_benchmark import _make_raw_decoders, benchmark_manifest, benchmark_real_dir
from tools.qr_fixture_gen import render_qr_label
from tools.unified_hmi.arbiter import HardwareArbiter
from tools.unified_hmi.profile_store import _validate_vision_prefs
from tools.unified_hmi.vision_service import VisionService

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"


def test_fixtures_dev_eval_separated_and_complete():
    dev_m = json.loads((FIXTURES / "qr_dev" / "manifest.json").read_text(encoding="utf-8"))
    eval_m = json.loads((FIXTURES / "qr_eval" / "manifest.json").read_text(encoding="utf-8"))
    assert dev_m["seed"] != eval_m["seed"]
    assert dev_m["frozen"] is False
    assert eval_m["frozen"] is True
    assert (FIXTURES / "qr_real").is_dir()

    dev_payloads = {i["expected_payload"] for i in dev_m["images"] if i["expected_status"] == "VALID_QR"}
    eval_payloads = {i["expected_payload"] for i in eval_m["images"] if i["expected_status"] == "VALID_QR"}
    assert dev_payloads.isdisjoint(eval_payloads)

    for m in (dev_m, eval_m):
        ppms = {i["ppm"] for i in m["images"] if i["category"] == "small_qr_ppm"}
        assert ppms == {1, 2, 3, 4, 6}
        branded_flags = {i["branded"] for i in m["images"] if i["expected_status"] == "VALID_QR"}
        assert branded_flags == {False, True}


def test_fixtures_hard_frozen_disjoint_and_zero_false_accepts():
    dev_m = json.loads((FIXTURES / "qr_dev" / "manifest.json").read_text(encoding="utf-8"))
    eval_m = json.loads((FIXTURES / "qr_eval" / "manifest.json").read_text(encoding="utf-8"))
    hard_m = json.loads((FIXTURES / "qr_hard" / "manifest.json").read_text(encoding="utf-8"))
    assert hard_m["frozen"] is True
    assert hard_m["seed"] not in (dev_m["seed"], eval_m["seed"])
    other_payloads = {
        i["expected_payload"]
        for m in (dev_m, eval_m)
        for i in m["images"]
        if i["expected_status"] == "VALID_QR"
    }
    hard_payloads = {i["expected_payload"] for i in hard_m["images"] if i["expected_status"] == "VALID_QR"}
    assert hard_payloads.isdisjoint(other_payloads)
    branded_flags = {i["branded"] for i in hard_m["images"] if i["expected_status"] == "VALID_QR"}
    assert branded_flags == {False, True}

    dec = StagedQRDecoder(time_budget_ms=80.0, duplicate_cooldown_s=0.0)
    def staged_runner(frame):
        r = dec.decode(frame, camera_session_id=1, frame_seq=1, parcel_boundary_id="hard", enable_multiframe=False)
        return r.raw_text, r.status != STATUS_NOT_FOUND, r.latency_ms, r.budget_exceeded

    res = benchmark_manifest(FIXTURES / "qr_hard", {"staged_hybrid": staged_runner})
    assert res["decoders"]["staged_hybrid"]["incorrectly_accepted_total"] == 0


def test_fixture_render_is_deterministic():
    a, ma = render_qr_label("https://kiloarm.qd.je/p/PKG-0000DEV00001", ppm=4, branded=True)
    b, mb = render_qr_label("https://kiloarm.qd.je/p/PKG-0000DEV00001", ppm=4, branded=True)
    assert np.array_equal(a, b)
    assert ma == mb
    assert ma["logo_modules"] in (5, 7)
    assert ma["total_symbol_px_with_qz"] == (ma["modules_count"] + 8) * ma["ppm"]


def test_staged_decoder_meets_phase3a_acceptance_on_frozen_eval():
    raw_decoders = _make_raw_decoders()
    base_res = benchmark_manifest(FIXTURES / "qr_eval", {"cv2_baseline": raw_decoders["cv2_baseline"]})
    base_deg = base_res["decoders"]["cv2_baseline"]["degraded"]["success_rate_pct"]

    dec = StagedQRDecoder(time_budget_ms=80.0, duplicate_cooldown_s=0.0)
    def staged_runner(frame):
        r = dec.decode(frame, camera_session_id=1, frame_seq=1, parcel_boundary_id="eval", enable_multiframe=False)
        return r.raw_text, r.status != STATUS_NOT_FOUND, r.latency_ms, r.budget_exceeded

    staged_res = benchmark_manifest(FIXTURES / "qr_eval", {"staged": staged_runner})
    d = staged_res["decoders"]["staged"]
    assert d["clean"]["success_rate_pct"] == 100.0
    assert d["degraded"]["success_rate_pct"] >= 85.0
    if base_deg < 85.0:
        assert d["degraded"]["success_rate_pct"] - base_deg >= 15.0
    assert d["incorrectly_accepted_total"] == 0


def test_validate_payload_strict_never_guesses():
    origin_map = {"HN": "A", "HCM": "B", "DN": "C"}
    assert validate_payload("https://kiloarm.qd.je/p/PKG-0123456789AB", origin_to_zone=origin_map)[0] == STATUS_VALID
    assert validate_payload("P001|HN", origin_to_zone=origin_map)[0] == STATUS_VALID
    assert validate_payload("", origin_to_zone=origin_map)[0] == STATUS_NOT_FOUND
    for bad in (
        "https://evil.example/p/PKG-0123456789AB",
        "http://kiloarm.qd.je/p/PKG-0123456789AB",
        "https://kiloarm.qd.je/p/PKG-0000ILOU0099",
        "P001|XX",
        "P001",
        "a|b|c",
        "|HN",
        "NOT_A_PARCEL",
    ):
        assert validate_payload(bad, origin_to_zone=origin_map)[0] == STATUS_INVALID_PAYLOAD


def test_quality_assessment_labels():
    clean, _ = render_qr_label("P001|HN", ppm=6, branded=False)
    clean_canvas = np.full((300, 300, 3), 255, dtype=np.uint8)
    h, w = clean.shape[:2]
    clean_canvas[40:40 + h, 40:40 + w] = clean
    assert assess_image_quality(clean_canvas).label == QUALITY_GOOD

    low_c = np.clip(clean_canvas.astype(np.float32) * 0.12 + 130.0, 0, 255).astype(np.uint8)
    assert assess_image_quality(low_c).label == QUALITY_LOW_CONTRAST

    blurry = cv2.GaussianBlur(clean_canvas, (15, 15), 5.0)
    assert assess_image_quality(blurry).label == QUALITY_BLURRY


def test_time_budget_and_detected_unreadable_status():
    blank = np.full((240, 320, 3), 255, dtype=np.uint8)
    dec = StagedQRDecoder(time_budget_ms=0.001, duplicate_cooldown_s=0.0)
    res = dec.decode(blank, camera_session_id=1, frame_seq=1, parcel_boundary_id="p1")
    assert res.status == STATUS_NOT_FOUND
    assert res.budget_exceeded is True

    # Detected quad with unreadable payload should return QR_DETECTED_UNREADABLE
    dec2 = StagedQRDecoder(time_budget_ms=80.0, use_zxing=False, duplicate_cooldown_s=0.0)
    fake_bounds = np.array([[[10, 10], [80, 10], [80, 80], [10, 80]]], dtype=np.float32)
    dec2._run_cv2 = lambda _img: ("", fake_bounds)
    dec2._run_aruco = lambda _img: ("", fake_bounds)
    res2 = dec2.decode(blank, camera_session_id=1, frame_seq=2, parcel_boundary_id="p1", enable_multiframe=False)
    assert res2.status == STATUS_DETECTED_UNREADABLE


def test_cooldown_attempt_limit_and_multiframe_scope():
    label, _ = render_qr_label("P001|HN", ppm=5, branded=False)
    frame = np.full((320, 320, 3), 255, dtype=np.uint8)
    frame[50:50 + label.shape[0], 50:50 + label.shape[1]] = label

    dec = StagedQRDecoder(time_budget_ms=80.0, duplicate_cooldown_s=2.0)
    r1 = dec.decode(frame, camera_session_id=1, frame_seq=1, parcel_boundary_id="parcel-A", frame_id="fid-1", now_s=10.0)
    assert r1.status == STATUS_VALID
    assert r1.cooldown_suppressed is False
    assert r1.frame_id == "fid-1"
    assert r1.backend_attempt_count == 1
    assert r1.attempt_limit == QR_ATTEMPT_LIMIT

    # Duplicate inside cooldown window is suppressed
    r2 = dec.decode(frame, camera_session_id=1, frame_seq=2, parcel_boundary_id="parcel-A", frame_id="fid-2", now_s=10.5)
    assert r2.status == STATUS_VALID
    assert r2.cooldown_suppressed is True
    assert r2.backend_attempt_count == 2

    # After cooldown expires, no longer suppressed
    r3 = dec.decode(frame, camera_session_id=1, frame_seq=3, parcel_boundary_id="parcel-A", frame_id="fid-3", now_s=13.0)
    assert r3.cooldown_suppressed is False
    assert r3.backend_attempt_count == 3

    # Fourth frame caps reported backend_attempt_count at QR_ATTEMPT_LIMIT (3)
    r4 = dec.decode(frame, camera_session_id=1, frame_seq=4, parcel_boundary_id="parcel-A", frame_id="fid-4", now_s=16.0)
    assert r4.backend_attempt_count == QR_ATTEMPT_LIMIT

    # Changing parcel boundary resets attempt count and cooldown
    r5 = dec.decode(frame, camera_session_id=1, frame_seq=5, parcel_boundary_id="parcel-B", frame_id="fid-5", now_s=16.1)
    assert r5.cooldown_suppressed is False
    assert r5.backend_attempt_count == 1


def test_multiframe_recovery_preserves_original_frame_identity():
    label, _ = render_qr_label("P001|HN", ppm=5, branded=False)
    sharp = np.full((320, 320, 3), 255, dtype=np.uint8)
    sharp[50:50 + label.shape[0], 50:50 + label.shape[1]] = label
    unreadable_flat = np.full((320, 320, 3), 180, dtype=np.uint8)  # sharpness 0.0 < sharp

    dec = StagedQRDecoder(time_budget_ms=120.0, duplicate_cooldown_s=0.0)
    orig_named = dec._run_named

    # Frame 1 fails on its initial pass (simulated transient miss), so it is buffered with its identity.
    dec._run_named = lambda _name, _img: ("", None)
    r1 = dec.decode(sharp, camera_session_id=7, frame_seq=42, parcel_boundary_id="box-7", frame_id="orig-fid", now_s=1.0)
    assert r1.status == STATUS_NOT_FOUND

    # Frame 2 is unreadable (sharpness 0.0); Stage 3 must unconditionally recover frame 1 with original identity.
    dec._run_named = orig_named
    r2 = dec.decode(unreadable_flat, camera_session_id=7, frame_seq=43, parcel_boundary_id="box-7", frame_id="flat-fid", now_s=1.1)
    assert r2.recovered_from_prior_frame is True
    assert r2.camera_session_id == 7
    assert r2.frame_seq == 42
    assert r2.frame_id == "orig-fid"
    assert r2.parcel_boundary_id == "box-7"
    assert r2.status == STATUS_VALID

    # Buffer frame 1 again under box-7, then switch parcel boundary -> must NOT recover across boundary.
    dec._run_named = lambda _name, _img: ("", None)
    dec.decode(sharp, camera_session_id=7, frame_seq=44, parcel_boundary_id="box-7", frame_id="old-box-fid", now_s=1.2)
    dec._run_named = orig_named
    r_new_parcel = dec.decode(unreadable_flat, camera_session_id=7, frame_seq=45, parcel_boundary_id="box-8", frame_id="new-box-fid", now_s=1.3)
    assert r_new_parcel.recovered_from_prior_frame is False
    assert r_new_parcel.status == STATUS_NOT_FOUND

    # Buffer under session 7, then switch camera session -> must NOT recover across session.
    dec._run_named = lambda _name, _img: ("", None)
    dec.decode(sharp, camera_session_id=7, frame_seq=46, parcel_boundary_id="box-8", frame_id="old-sess-fid", now_s=1.4)
    dec._run_named = orig_named
    r_new_sess = dec.decode(unreadable_flat, camera_session_id=8, frame_seq=1, parcel_boundary_id="box-8", frame_id="new-sess-fid", now_s=1.5)
    assert r_new_sess.recovered_from_prior_frame is False
    assert r_new_sess.status == STATUS_NOT_FOUND


def test_cam2_rate_cap_preview_independence_and_profile_guards():
    arb = HardwareArbiter()
    vis = VisionService(arb)
    try:
        # Cam 1 strictly rejects Cam 2 QR config keys
        for bad_kw in (
            {"qr_process_fps_limit": 8.0},
            {"qr_time_budget_ms": 50.0},
            {"qr_cooldown_s": 1.0},
        ):
            with pytest.raises(ProtocolError, match="Parcel Inspection"):
                vis.configure_slot("cam1", **bad_kw)

        with pytest.raises(ProtocolError, match="Parcel Inspection"):
            _validate_vision_prefs({"cam1": {"qr_process_fps_limit": 8.0}})

        valid_prefs = _validate_vision_prefs({"cam2": {"qr_process_fps_limit": 8.0, "qr_time_budget_ms": 60.0, "qr_cooldown_s": 1.5}})
        assert valid_prefs["cam2"]["qr_process_fps_limit"] == 8.0
        assert valid_prefs["cam2"]["qr_time_budget_ms"] == 60.0
        assert valid_prefs["cam2"]["qr_cooldown_s"] == 1.5

        vis.configure_slot("cam2", qr_process_fps_limit=10.0, qr_time_budget_ms=80.0, preview_fps_limit=30.0)
        vis.start_slot("cam2", "synthetic", fps=30)
        time.sleep(2.2)
        st = vis.slot_status("cam2")
        m = st["measured"]
        assert m["capture_fps"] >= 20.0
        min_expected = 0.9 * min(m["capture_fps"], m["preview_fps_limit"])
        assert m["preview_fps"] >= min_expected
        assert m["process_fps"] <= 11.5
        assert m["qr_max_backlog_depth"] <= 1
        assert st["qr_meta"]["status"] == STATUS_VALID
        assert st["qr_meta"]["method"] != "none"
        assert st["qr_meta"]["quality"] in (QUALITY_GOOD, QUALITY_BLURRY, QUALITY_LOW_CONTRAST)
    finally:
        vis.close()


def test_frame_id_dedup_enhanced_flag_and_external_hint():
    label, _ = render_qr_label("https://kiloarm.qd.je/p/PKG-0123456789AB", ppm=5, branded=False)
    frame = np.full((320, 320, 3), 255, dtype=np.uint8)
    frame[40:40 + label.shape[0], 40:40 + label.shape[1]] = label

    dec = StagedQRDecoder(time_budget_ms=80.0, duplicate_cooldown_s=2.0)
    # Hint followed by server decode with SAME frame_id counts as ONE attempt
    h = dec.validate_external_hint(
        "https://kiloarm.qd.je/p/PKG-0123456789AB",
        camera_session_id=1, frame_seq=1, parcel_boundary_id="b1", frame_id="shared-1", now_s=10.0,
    )
    assert h.status == STATUS_VALID
    assert h.backend_attempt_count == 1
    assert h.stage == "browser_fast_path"

    s = dec.decode(
        frame, camera_session_id=1, frame_seq=1, parcel_boundary_id="b1", frame_id="shared-1", now_s=10.1, enhanced=False,
    )
    assert s.status == STATUS_VALID
    assert s.cooldown_suppressed is True
    assert s.backend_attempt_count == 1

    # Invalid external hint is strictly rejected
    bad = dec.validate_external_hint(
        "https://evil.example/p/PKG-0123456789AB",
        camera_session_id=1, frame_seq=2, parcel_boundary_id="b1", frame_id="shared-2", now_s=10.2,
    )
    assert bad.status == STATUS_INVALID_PAYLOAD
    assert bad.public_id is None
    assert bad.server_verified is False
    assert bad.method == "browser_hint"
    assert bad.backend_attempt_count == 2
    with pytest.raises(ValueError, match="not server-verified"):
        h.to_backend_scan()


def test_lean_and_full_profiles_selectable_and_zero_false_accepts():
    with pytest.raises(ValueError, match="Unsupported decoder profile"):
        StagedQRDecoder(profile="invalid")

    for prof in (DECODER_PROFILE_LEAN, DECODER_PROFILE_FULL):
        dec = StagedQRDecoder(time_budget_ms=80.0, duplicate_cooldown_s=0.0, profile=prof)
        def runner(frame):
            r = dec.decode(frame, camera_session_id=1, frame_seq=1, parcel_boundary_id="p", enable_multiframe=False)
            assert r.profile == prof
            assert r.server_verified is True
            return r.raw_text, r.status != STATUS_NOT_FOUND, r.latency_ms, r.budget_exceeded

        res = benchmark_manifest(FIXTURES / "qr_hard", {prof: runner})
        assert res["decoders"][prof]["incorrectly_accepted_total"] == 0


def test_cam2_frame_age_ms_high_resolution_nonzero():
    arb = HardwareArbiter()
    vis = VisionService(arb)
    try:
        vis.configure_slot("cam2", qr_process_fps_limit=10.0, qr_time_budget_ms=80.0, preview_fps_limit=30.0)
        vis.start_slot("cam2", "synthetic", fps=30)
        time.sleep(1.5)
        m = vis.slot_status("cam2")["measured"]
        age_stats = m["frame_age_stats_ms"]
        assert age_stats["mean"] > 0.0
        assert age_stats["max"] > 0.0
        assert m["frame_age_ms"] > 0.0
    finally:
        vis.close()


def test_qr_print_frozen_split_and_real_labels_template(tmp_path):
    prt_m = json.loads((FIXTURES / "qr_print" / "manifest.json").read_text(encoding="utf-8"))
    assert prt_m["frozen"] is True
    assert prt_m["seed"] not in (3001, 9007, 17023)
    assert prt_m["false_accepts"] == 0
    assert prt_m["total_images"] == 108

    # Verify qr_real/labels.json template loads and matches filenames containing test IDs.
    template_path = FIXTURES / "qr_real" / "labels.json"
    template = json.loads(template_path.read_text(encoding="utf-8"))
    assert template["non_production"] is True
    assert template["hostname"] == "qr.example.test"
    assert len(template["by_test_id"]) == 12

    real_dir = tmp_path / "qr_real_sim"
    real_dir.mkdir()
    (real_dir / "labels.json").write_text(json.dumps(template), encoding="utf-8")
    tid = "PKG-TEST4A000001"
    label, _ = render_qr_label(f"https://qr.example.test/p/{tid}", ppm=4, branded=False)
    cv2.imwrite(str(real_dir / f"{tid}_640x480.png"), label)
    dec = StagedQRDecoder(hostname="qr.example.test", mode="dynamic", duplicate_cooldown_s=0.0)
    res = benchmark_real_dir(
        real_dir,
        {"lean": lambda img: (
            (r := dec.decode(img, camera_session_id=1, frame_seq=1, parcel_boundary_id="r", enable_multiframe=False)).raw_text,
            r.status != STATUS_NOT_FOUND,
            r.latency_ms,
            r.budget_exceeded,
        )},
    )
    assert res["present"] is True
    assert res["labeled_images"] == 1
    assert res["decoders"]["lean"]["correct"] == 1
    assert res["decoders"]["lean"]["incorrectly_accepted"] == 0
