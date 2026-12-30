"""Tests for HardwareArbiter and folder-based ScenarioFolderStore."""

import pytest

from comms.mentor_session import ProtocolError
from tools.unified_hmi.arbiter import HardwareArbiter, OwnerMode, Provenance
from tools.unified_hmi.scenario_store import ScenarioFolderStore


def test_arbiter_ownership_mutual_exclusion_and_stop():
    arb = HardwareArbiter()
    assert arb.owner == OwnerMode.OFFLINE

    assert arb.claim_owner(OwnerMode.AUTO_OPERATIONS) == OwnerMode.AUTO_OPERATIONS
    with pytest.raises(ProtocolError, match="AUTO_OPERATIONS"):
        arb.claim_owner(OwnerMode.MANUAL_TEACHING)

    arb.release_owner(OwnerMode.AUTO_OPERATIONS)
    assert arb.owner == OwnerMode.OFFLINE
    assert arb.claim_owner(OwnerMode.MANUAL_TEACHING) == OwnerMode.MANUAL_TEACHING
    with pytest.raises(ProtocolError, match="MANUAL_TEACHING"):
        arb.claim_owner(OwnerMode.AUTO_OPERATIONS)

    called = []
    arb.register_stop_callback("failing", lambda r: (_ for _ in ()).throw(RuntimeError("boom")))
    arb.register_stop_callback("arm", lambda r: called.append(("arm", r)))
    arb.register_stop_callback("ops", lambda r: called.append(("ops", r)))

    snap = arb.emergency_stop("Operator STOP")
    assert snap["owner"] == OwnerMode.FAULT_STOP
    assert snap["stop_reason"] == "Operator STOP"
    assert ("arm", "Operator STOP") in called
    assert ("ops", "Operator STOP") in called
    assert snap["stop_callbacks"]["failing"]["ok"] is False
    assert snap["stop_callbacks"]["arm"]["ok"] is True

    # Cannot claim while FAULT_STOP latched
    with pytest.raises(ProtocolError, match="Software STOP"):
        arb.claim_owner(OwnerMode.MANUAL_TEACHING)
    with pytest.raises(ProtocolError, match="Reset"):
        arb.clear_stop(can_clear=False)

    snap2 = arb.clear_stop(can_clear=True)
    assert snap2["owner"] == OwnerMode.OFFLINE
    assert snap2["stop_reason"] is None


def test_arbiter_com_port_lock_and_provenance():
    arb = HardwareArbiter()
    assert arb.acquire_port("com12", "arm") == "COM12"
    with pytest.raises(ProtocolError, match="already locked by arm"):
        arb.acquire_port("COM12", "scale")

    assert arb.acquire_port("COM13", "scale") == "COM13"
    arb.release_port("arm")
    assert arb.acquire_port("COM12", "scale") == "COM12"

    arb.set_provenance("arm", Provenance.SIMULATED)
    arb.set_provenance("scale", Provenance.REAL)
    snap = arb.snapshot()
    assert snap["provenance"]["arm"] == Provenance.SIMULATED
    assert snap["provenance"]["scale"] == Provenance.REAL
    with pytest.raises(ProtocolError):
        arb.set_provenance("scale", "FAKE")


def test_scenario_folder_store_crud_and_traversal(tmp_path):
    store = ScenarioFolderStore(tmp_path / "scenarios")
    doc = {
        "version": "2.0",
        "name": "Pick_Demo",
        "steps": [[90, 90, 90, 90, 90, 80], [95, 85, 90, 90, 90, 100]],
        "step_labels": ["Approach", "Grip"],
        "commissioning_waypoints": [
            {"duration_ms": 800, "delay_ms": 100},
            {"duration_ms": 600, "delay_ms": 120},
        ],
    }
    saved = store.save("Pick_Demo", doc)
    assert saved["filename"] == "Pick_Demo.json"
    assert len(saved["entries"]) == 1

    loaded = store.read("Pick_Demo.json")
    assert loaded["scenario"]["steps"] == doc["steps"]
    assert loaded["scenario"]["step_labels"] == ["Approach", "Grip"]

    for bad_name in ("../escape", "..\\escape", "/etc/passwd", "sub/dir", "bad:name", "", "a" * 81):
        with pytest.raises(ProtocolError):
            store.read(bad_name)
        with pytest.raises(ProtocolError):
            store.save(bad_name, doc)

    # Oversized > 8 KiB rejected
    big_doc = {"version": "2.0", "name": "TooBig", "steps": [[90] * 6], "extra": "x" * 9000}
    with pytest.raises(ProtocolError, match="8 KiB"):
        store.save("TooBig", big_doc)

    deleted = store.delete("Pick_Demo")
    assert deleted["deleted"] == "Pick_Demo.json"
    assert store.list_files() == []
