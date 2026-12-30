"""Shared camera discovery, capability probing, and lifecycle registry for Unified HMI.

Design goals:
- Lightweight OS-native enumeration (Windows DirectShow + Media Foundation via pure stdlib
  ``ctypes``) separated from expensive OpenCV resolution/FPS/FOURCC capability probing.
- Canonical device identity derived from PnP device instance paths so DirectShow and Media
  Foundation sightings of the same physical camera deduplicate into one registry entry.
- Explicit device states: ``AVAILABLE``, ``IN_USE``, ``BUSY``, ``DISCONNECTED``, ``ERROR``.
- Never opens or probes an actively owned camera, never silently switches devices, and never
  auto-starts streams.
"""

from __future__ import annotations

import os
from threading import Event, RLock, Thread
import time
import uuid

import cv2

from comms.mentor_session import ProtocolError
from tools.live_core import DEFAULT_CAPABILITY_FOURCCS, DEFAULT_CAPABILITY_MODES


STATE_AVAILABLE = "AVAILABLE"
STATE_IN_USE = "IN_USE"
STATE_BUSY = "BUSY"
STATE_DISCONNECTED = "DISCONNECTED"
STATE_ERROR = "ERROR"

DEFAULT_PROBE_TIMEOUT_S = 2.5
DEFAULT_WATCHER_INTERVAL_S = 3.0

_S_OK = 0
_S_FALSE = 1
_RPC_E_CHANGED_MODE = 0x80010106
_COINIT_MULTITHREADED = 0x0
_CLSCTX_INPROC_SERVER = 0x1
_VT_BSTR = 8
_MF_VERSION = (0x0002 << 16) | 0x0070


def normalize_device_id(raw_path, friendly_name="", backend="", occurrence_idx=0):
    """Build a stable canonical ID across capture backends.

    On Windows, DirectShow ``DevicePath`` and Media Foundation ``SymbolicLink`` share the
    same ``\\\\?\\<bus>#<hw_id>#<instance>`` prefix before ``#{<interface-guid>}``. Stripping
    the prefix and interface class GUID collapses both backends to one canonical ``pnp:`` ID.
    Virtual/software filters without a PnP path fall back to ``name:<lower>#<occ>``.
    """
    if isinstance(raw_path, str):
        p = raw_path.strip()
        if p:
            low = p.lower()
            if low.startswith("\\\\?\\"):
                low = low[4:]
            elif low.startswith("//?/"):
                low = low[4:]
            if "#{" in low:
                low = low.split("#{", 1)[0]
            return f"pnp:{low}"
    clean_name = " ".join(str(friendly_name or "").strip().lower().split())
    if not clean_name:
        clean_name = f"{str(backend or 'cam').lower()}_{int(occurrence_idx)}"
    return f"name:{clean_name}#{int(occurrence_idx)}"


def _decode_fourcc(value):
    try:
        v = int(value or 0)
    except (TypeError, ValueError):
        return ""
    if v <= 0:
        return ""
    chars = []
    for shift in (0, 8, 16, 24):
        b = (v >> shift) & 0xFF
        if 32 <= b <= 126:
            chars.append(chr(b))
        else:
            return ""
    return "".join(chars)


def _read_cap_mode(cap):
    w = int(round(float(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)))
    h = int(round(float(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)))
    fps = round(float(cap.get(cv2.CAP_PROP_FPS) or 0.0), 2)
    fourcc = _decode_fourcc(cap.get(cv2.CAP_PROP_FOURCC))
    return {"width": w, "height": h, "fps": fps, "fourcc": fourcc}


def _backend_flag(backend_name):
    b = str(backend_name or "").lower()
    if b == "dshow" and hasattr(cv2, "CAP_DSHOW"):
        return cv2.CAP_DSHOW
    if b == "msmf" and hasattr(cv2, "CAP_MSMF"):
        return cv2.CAP_MSMF
    return getattr(cv2, "CAP_ANY", 0)


def _enumerate_windows_dshow():
    """Enumerate DirectShow video input devices in CAP_DSHOW index order (no stream opened)."""
    import ctypes
    import ctypes.wintypes as wt

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wt.DWORD),
            ("Data2", wt.WORD),
            ("Data3", wt.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

        @classmethod
        def from_str(cls, text):
            return cls.from_buffer_copy(uuid.UUID(text).bytes_le)

    class _VARIANT(ctypes.Structure):
        _fields_ = [
            ("vt", wt.WORD),
            ("w1", wt.WORD),
            ("w2", wt.WORD),
            ("w3", wt.WORD),
            ("val", ctypes.c_void_p),
            ("pad", ctypes.c_void_p),
        ]

    ole32 = ctypes.windll.ole32
    oleaut32 = ctypes.windll.oleaut32
    clsid_sys_enum = _GUID.from_str("62be5d10-60eb-11d0-bd3b-00a0c911ce86")
    iid_create_dev_enum = _GUID.from_str("29840822-5b84-11d0-bd3b-00a0c911ce86")
    clsid_video_input = _GUID.from_str("860bb310-5d01-11d0-bd3b-00a0c911ce86")
    iid_property_bag = _GUID.from_str("55272a00-42cb-11ce-8135-00aa004bb851")

    hr_co = ole32.CoInitializeEx(None, _COINIT_MULTITHREADED) & 0xFFFFFFFF
    need_uninit = hr_co in (_S_OK, _S_FALSE)
    if hr_co not in (_S_OK, _S_FALSE, _RPC_E_CHANGED_MODE):
        raise OSError(f"CoInitializeEx failed: 0x{hr_co:08x}")

    devices = []
    dev_enum = ctypes.c_void_p()
    enum_mon = ctypes.c_void_p()
    try:
        hr = ole32.CoCreateInstance(
            ctypes.byref(clsid_sys_enum),
            None,
            _CLSCTX_INPROC_SERVER,
            ctypes.byref(iid_create_dev_enum),
            ctypes.byref(dev_enum),
        ) & 0xFFFFFFFF
        if hr != _S_OK or not dev_enum.value:
            raise OSError(f"DirectShow CoCreateInstance failed: 0x{hr:08x}")
        evt = ctypes.cast(dev_enum, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        create_class_enum = ctypes.WINFUNCTYPE(
            ctypes.c_long,
            ctypes.c_void_p,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p),
            wt.DWORD,
        )(evt[3])
        hr = create_class_enum(dev_enum, ctypes.byref(clsid_video_input), ctypes.byref(enum_mon), 0) & 0xFFFFFFFF
        if hr == _S_FALSE or not enum_mon.value:
            return []
        if hr != _S_OK:
            raise OSError(f"DirectShow CreateClassEnumerator failed: 0x{hr:08x}")

        mvt = ctypes.cast(enum_mon, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        enum_next = ctypes.WINFUNCTYPE(
            ctypes.c_long,
            ctypes.c_void_p,
            wt.ULONG,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wt.ULONG),
        )(mvt[3])
        idx = 0
        while idx < 64:
            mon = ctypes.c_void_p()
            fetched = wt.ULONG(0)
            hr = enum_next(enum_mon, 1, ctypes.byref(mon), ctypes.byref(fetched))
            if hr != _S_OK or not fetched.value or not mon.value:
                break
            try:
                mon_vt = ctypes.cast(mon, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                bind_to_storage = ctypes.WINFUNCTYPE(
                    ctypes.c_long,
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                    ctypes.POINTER(_GUID),
                    ctypes.POINTER(ctypes.c_void_p),
                )(mon_vt[9])
                bag = ctypes.c_void_p()
                name = ""
                dpath = None
                hr_b = bind_to_storage(mon, None, None, ctypes.byref(iid_property_bag), ctypes.byref(bag))
                if hr_b == _S_OK and bag.value:
                    try:
                        bvt = ctypes.cast(bag, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                        bag_read = ctypes.WINFUNCTYPE(
                            ctypes.c_long,
                            ctypes.c_void_p,
                            ctypes.c_wchar_p,
                            ctypes.POINTER(_VARIANT),
                            ctypes.c_void_p,
                        )(bvt[3])
                        for prop in ("FriendlyName", "DevicePath"):
                            v = _VARIANT()
                            oleaut32.VariantInit(ctypes.byref(v))
                            try:
                                if bag_read(bag, prop, ctypes.byref(v), None) == _S_OK and v.vt == _VT_BSTR and v.val:
                                    val_str = ctypes.wstring_at(v.val)
                                    if prop == "FriendlyName":
                                        name = val_str.strip()
                                    else:
                                        dpath = val_str.strip() or None
                            finally:
                                oleaut32.VariantClear(ctypes.byref(v))
                    finally:
                        bvt = ctypes.cast(bag, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(bvt[2])(bag)
                devices.append({
                    "backend": "dshow",
                    "index": idx,
                    "name": name or f"DirectShow Camera {idx}",
                    "device_path": dpath,
                })
                idx += 1
            finally:
                mon_vt = ctypes.cast(mon, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(mon_vt[2])(mon)
        return devices
    finally:
        if enum_mon.value:
            mvt = ctypes.cast(enum_mon, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(mvt[2])(enum_mon)
        if dev_enum.value:
            evt = ctypes.cast(dev_enum, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(evt[2])(dev_enum)
        if need_uninit:
            ole32.CoUninitialize()


def _enumerate_windows_mf():
    """Enumerate Media Foundation video capture devices in CAP_MSMF index order (no stream opened)."""
    import ctypes
    import ctypes.wintypes as wt

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wt.DWORD),
            ("Data2", wt.WORD),
            ("Data3", wt.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

        @classmethod
        def from_str(cls, text):
            return cls.from_buffer_copy(uuid.UUID(text).bytes_le)

    ole32 = ctypes.windll.ole32
    mfplat = ctypes.windll.mfplat
    mf = ctypes.windll.mf

    attr_source_type = _GUID.from_str("c60ac5fe-252a-478f-a0ef-bc8fa5f7cad3")
    attr_source_type_vidcap = _GUID.from_str("8ac3587a-4ae7-42d8-99e0-0a6013eef90f")
    attr_friendly_name = _GUID.from_str("60d0e559-52f8-4fa2-bbce-acdb34a8ec01")
    attr_vidcap_symlink = _GUID.from_str("58f0aad8-22bf-4f8a-bb3d-d2c4978c6e2f")

    hr = mfplat.MFStartup(_MF_VERSION, 0) & 0xFFFFFFFF
    if hr != _S_OK:
        raise OSError(f"MFStartup failed: 0x{hr:08x}")

    attrs = ctypes.c_void_p()
    devices_ptr = ctypes.POINTER(ctypes.c_void_p)()
    count = wt.UINT(0)
    results = []
    try:
        hr = mfplat.MFCreateAttributes(ctypes.byref(attrs), 1) & 0xFFFFFFFF
        if hr != _S_OK or not attrs.value:
            raise OSError(f"MFCreateAttributes failed: 0x{hr:08x}")
        avt = ctypes.cast(attrs, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        set_guid = ctypes.WINFUNCTYPE(
            ctypes.c_long,
            ctypes.c_void_p,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(_GUID),
        )(avt[24])
        hr = set_guid(attrs, ctypes.byref(attr_source_type), ctypes.byref(attr_source_type_vidcap)) & 0xFFFFFFFF
        if hr != _S_OK:
            raise OSError(f"IMFAttributes::SetGUID failed: 0x{hr:08x}")
        hr = mf.MFEnumDeviceSources(attrs, ctypes.byref(devices_ptr), ctypes.byref(count)) & 0xFFFFFFFF
        if hr != _S_OK:
            raise OSError(f"MFEnumDeviceSources failed: 0x{hr:08x}")
        for idx in range(int(count.value)):
            dev = devices_ptr[idx]
            if not dev:
                continue
            dvt = ctypes.cast(dev, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            get_alloc_str = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.POINTER(_GUID),
                ctypes.POINTER(ctypes.c_wchar_p),
                ctypes.POINTER(wt.UINT),
            )(dvt[13])
            release_dev = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(dvt[2])
            try:
                name_p = ctypes.c_wchar_p()
                sym_p = ctypes.c_wchar_p()
                cch = wt.UINT(0)
                name = ""
                sym = None
                if get_alloc_str(dev, ctypes.byref(attr_friendly_name), ctypes.byref(name_p), ctypes.byref(cch)) == _S_OK:
                    try:
                        name = (name_p.value or "").strip()
                    finally:
                        if name_p:
                            ole32.CoTaskMemFree(name_p)
                if get_alloc_str(dev, ctypes.byref(attr_vidcap_symlink), ctypes.byref(sym_p), ctypes.byref(cch)) == _S_OK:
                    try:
                        sym = (sym_p.value or "").strip() or None
                    finally:
                        if sym_p:
                            ole32.CoTaskMemFree(sym_p)
                results.append({
                    "backend": "msmf",
                    "index": idx,
                    "name": name or f"Media Foundation Camera {idx}",
                    "device_path": sym,
                })
            finally:
                release_dev(dev)
        return results
    finally:
        if devices_ptr:
            ole32.CoTaskMemFree(devices_ptr)
        if attrs.value:
            avt = ctypes.cast(attrs, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(avt[2])(attrs)
        mfplat.MFShutdown()


def enumerate_windows_video_devices():
    """Return lightweight OS-native camera sightings from DirectShow and Media Foundation.

    Never opens any video stream. Raises ``RuntimeError`` only if all backends fail.
    """
    sightings = []
    errors = []
    for backend_name, fn in (("dshow", _enumerate_windows_dshow), ("msmf", _enumerate_windows_mf)):
        try:
            sightings.extend(fn())
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{backend_name}: {exc}")
    if errors and not sightings:
        raise RuntimeError("Windows camera enumeration failed — " + "; ".join(errors))
    return sightings


def enumerate_video_devices_default(skip_indices=()):
    """Cross-platform lightweight enumerator (native on Windows, OpenCV fallback elsewhere)."""
    if os.name == "nt":
        return enumerate_windows_video_devices()
    skip = set(skip_indices or ())
    found = []
    logging_mod = getattr(getattr(cv2, "utils", None), "logging", None)
    prev_level = None
    if logging_mod is not None and hasattr(logging_mod, "getLogLevel") and hasattr(logging_mod, "setLogLevel"):
        prev_level = logging_mod.getLogLevel()
        logging_mod.setLogLevel(logging_mod.LOG_LEVEL_ERROR)
    try:
        for i in range(6):
            if i in skip:
                continue
            cap = cv2.VideoCapture(i)
            try:
                if cap.isOpened():
                    found.append({
                        "backend": "default",
                        "index": i,
                        "name": f"Camera {i}",
                        "device_path": None,
                    })
            finally:
                cap.release()
    finally:
        if prev_level is not None:
            logging_mod.setLogLevel(prev_level)
    return found


def probe_single_device_capabilities(
    index,
    backend="dshow",
    *,
    timeout_s=DEFAULT_PROBE_TIMEOUT_S,
    candidate_modes=DEFAULT_CAPABILITY_MODES,
    candidate_fourccs=DEFAULT_CAPABILITY_FOURCCS,
):
    """Probe resolution/FPS/FOURCC modes for ONE camera in a bounded worker thread."""
    outcome = {}
    done = Event()

    def _worker():
        logging_mod = getattr(getattr(cv2, "utils", None), "logging", None)
        prev_level = None
        if logging_mod is not None and hasattr(logging_mod, "getLogLevel") and hasattr(logging_mod, "setLogLevel"):
            prev_level = logging_mod.getLogLevel()
            logging_mod.setLogLevel(logging_mod.LOG_LEVEL_ERROR)
        cap = None
        try:
            flag = _backend_flag(backend)
            cap = cv2.VideoCapture(int(index), flag) if flag else cv2.VideoCapture(int(index))
            if not cap.isOpened():
                outcome["result"] = {
                    "ok": False,
                    "busy": True,
                    "error": f"Camera index {index} ({backend}) could not be opened (may be occupied by another application).",
                }
                return
            default_mode = _read_cap_mode(cap)
            supported = []
            seen_keys = set()
            probe_results = []

            def _record(req, neg):
                key = (neg["width"], neg["height"], round(neg["fps"]), neg["fourcc"])
                if neg["width"] > 0 and neg["height"] > 0 and key not in seen_keys:
                    seen_keys.add(key)
                    supported.append(dict(neg))
                probe_results.append({"requested": req, "negotiated": neg})

            _record(None, default_mode)
            set_fn = getattr(cap, "set", None)
            if callable(set_fn):
                fourcc_list = list(candidate_fourccs) if candidate_fourccs else [None]
                for fourcc in fourcc_list:
                    for w, h, fps in candidate_modes:
                        req = {"width": int(w), "height": int(h), "fps": float(fps), "fourcc": fourcc or ""}
                        try:
                            if fourcc and hasattr(cv2, "VideoWriter_fourcc"):
                                set_fn(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc))
                            set_fn(cv2.CAP_PROP_FRAME_WIDTH, int(w))
                            set_fn(cv2.CAP_PROP_FRAME_HEIGHT, int(h))
                            if fps:
                                set_fn(cv2.CAP_PROP_FPS, float(fps))
                            neg = _read_cap_mode(cap)
                            _record(req, neg)
                        except cv2.error:
                            continue
            res_str = f"{default_mode['width']}x{default_mode['height']}" if default_mode["width"] else ""
            outcome["result"] = {
                "ok": True,
                "busy": False,
                "backend": backend,
                "resolution": res_str,
                "default": default_mode,
                "supported_modes": supported,
                "probe_results": probe_results,
            }
        except Exception as exc:  # noqa: BLE001
            outcome["result"] = {
                "ok": False,
                "busy": False,
                "error": f"Capability probe error: {exc}",
            }
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
            if prev_level is not None:
                logging_mod.setLogLevel(prev_level)
            done.set()

    t = Thread(target=_worker, name=f"cam-probe-{backend}-{index}", daemon=True)
    t.start()
    if not done.wait(timeout=max(0.1, float(timeout_s))):
        return {
            "ok": False,
            "busy": False,
            "error": f"Capability probe timed out after {float(timeout_s):.1f}s.",
        }
    return outcome.get("result", {"ok": False, "busy": False, "error": "Capability probe returned no result."})


def _choose_preferred_backend(backend_indices):
    for b in ("dshow", "msmf", "default"):
        if b in backend_indices:
            return b
    return next(iter(backend_indices.keys()), "")


class CameraRegistry:
    """Thread-safe shared registry of physical and virtual video capture devices."""

    def __init__(
        self,
        *,
        enumerator=None,
        capability_prober=None,
        clock=None,
    ):
        self._lock = RLock()
        self._enumerator = enumerator or enumerate_video_devices_default
        self._prober = capability_prober or probe_single_device_capabilities
        self._clock = clock or time.time

        self._devices: dict[str, dict] = {}
        self._slot_owners: dict[str, str] = {}
        self._discovered = False
        self._last_discovery_ts: float | None = None
        self._discovery_error = ""

        self._scan_state = {
            "state": "idle",
            "in_progress": False,
            "probe_capabilities": False,
            "completed": 0,
            "total": 0,
            "current_device_id": None,
            "current_device_name": "",
            "started_ts": None,
            "finished_ts": None,
            "error": "",
        }
        self._scan_thread: Thread | None = None

        self._watch_stop = Event()
        self._watch_thread: Thread | None = None
        self._watch_provider = None
        self._watch_on_unplug = None

    def _active_slots_dict(self, active_slots_provider):
        if callable(active_slots_provider):
            try:
                return dict(active_slots_provider() or {})
            except Exception:
                return {}
        return {}

    def _sync_owners_from_active(self, active_slots):
        """Reconcile registry ownership records with live VisionService slots."""
        # active_slots: {slot_id: {"device_id": str|None, "index": int|None, "backend": str|None,
        #                          "name": str|None, "resolution": str|None, "negotiated": dict|None}}
        live_slots = set(active_slots.keys())
        for slot_id in list(self._slot_owners.keys()):
            if slot_id not in live_slots:
                dev_id = self._slot_owners.pop(slot_id)
                rec = self._devices.get(dev_id)
                if rec and rec.get("owner_slot") == slot_id:
                    rec["owner_slot"] = None
                    if rec.get("present"):
                        rec["state"] = STATE_AVAILABLE
                    else:
                        rec["state"] = STATE_DISCONNECTED

        for slot_id, info in active_slots.items():
            dev_id = info.get("device_id")
            idx = info.get("index")
            backend = str(info.get("backend") or "dshow").lower()
            if not dev_id and isinstance(idx, int):
                for cid, rec in self._devices.items():
                    if rec.get("present") and (
                        rec.get("backend_indices", {}).get(backend) == idx or rec.get("index") == idx
                    ):
                        dev_id = cid
                        break
                if not dev_id:
                    dev_id = f"index:{backend}:{idx}"
            if not dev_id:
                continue
            prev_id = self._slot_owners.get(slot_id)
            if prev_id and prev_id != dev_id:
                prev_rec = self._devices.get(prev_id)
                if prev_rec and prev_rec.get("owner_slot") == slot_id:
                    prev_rec["owner_slot"] = None
                    prev_rec["state"] = STATE_AVAILABLE if prev_rec.get("present") else STATE_DISCONNECTED
            self._slot_owners[slot_id] = dev_id
            rec = self._devices.get(dev_id)
            if rec is None:
                rec = {
                    "device_id": dev_id,
                    "name": info.get("name") or f"Camera {idx if idx is not None else '?'}",
                    "raw_name": info.get("name") or f"Camera {idx if idx is not None else '?'}",
                    "device_path": None,
                    "backend_indices": {backend: int(idx)} if isinstance(idx, int) else {},
                    "backend": backend,
                    "index": int(idx) if isinstance(idx, int) else None,
                    "present": True,
                    "state": STATE_IN_USE,
                    "owner_slot": slot_id,
                    "resolution": info.get("resolution") or "",
                    "default": dict(info.get("negotiated") or {}),
                    "supported_modes": [dict(info["negotiated"])] if (info.get("negotiated") or {}).get("width") else [],
                    "capabilities_probed": False,
                    "last_error": "",
                    "last_seen_ts": self._clock(),
                }
                self._devices[dev_id] = rec
            else:
                rec["owner_slot"] = slot_id
                rec["state"] = STATE_IN_USE if rec.get("present") else STATE_DISCONNECTED
                if info.get("resolution"):
                    rec["resolution"] = info["resolution"]
                neg = info.get("negotiated")
                if isinstance(neg, dict) and neg.get("width"):
                    rec["default"] = dict(neg)
                    if not rec.get("supported_modes"):
                        rec["supported_modes"] = [dict(neg)]

    def discover(self, active_slots_provider=None, on_active_unplug=None):
        """Run lightweight OS enumeration without opening or probing any camera stream."""
        now = self._clock()
        try:
            raw_sightings = list(self._enumerator() or [])
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self._discovery_error = str(exc)
                self._last_discovery_ts = now
                if active_slots_provider is not None:
                    self._sync_owners_from_active(self._active_slots_dict(active_slots_provider))
                return self.snapshot()

        # Group sightings by canonical device_id; track per-(backend, lower_name) occurrences
        grouped: dict[str, dict] = {}
        occ_counts: dict[tuple[str, str], int] = {}
        for item in raw_sightings:
            if not isinstance(item, dict):
                continue
            backend = str(item.get("backend") or "default").lower()
            try:
                idx = int(item["index"])
            except (KeyError, TypeError, ValueError):
                continue
            name = str(item.get("name") or f"Camera {idx}").strip()
            raw_path = item.get("device_path")
            key_occ = (backend, name.lower())
            occ = occ_counts.get(key_occ, 0)
            occ_counts[key_occ] = occ + 1
            cid = str(item.get("device_id") or "").strip() or normalize_device_id(raw_path, name, backend, occ)
            entry = grouped.get(cid)
            if entry is None:
                grouped[cid] = {
                    "device_id": cid,
                    "raw_name": name,
                    "device_path": raw_path,
                    "backend_indices": {backend: idx},
                }
            else:
                entry["backend_indices"][backend] = idx
                if not entry.get("device_path") and raw_path:
                    entry["device_path"] = raw_path
                if (not entry.get("raw_name") or entry["raw_name"].startswith("Camera ")) and name:
                    entry["raw_name"] = name

        # Disambiguate identical display names across distinct canonical device IDs
        name_totals: dict[str, int] = {}
        for entry in grouped.values():
            low = entry["raw_name"].lower()
            name_totals[low] = name_totals.get(low, 0) + 1
        name_seen: dict[str, int] = {}
        for cid in sorted(grouped.keys()):
            entry = grouped[cid]
            low = entry["raw_name"].lower()
            if name_totals[low] > 1:
                n = name_seen.get(low, 0) + 1
                name_seen[low] = n
                entry["display_name"] = f"{entry['raw_name']} #{n}"
            else:
                entry["display_name"] = entry["raw_name"]

        unplugged_events = []
        with self._lock:
            self._discovery_error = ""
            self._discovered = True
            self._last_discovery_ts = now
            active_slots = self._active_slots_dict(active_slots_provider)
            self._sync_owners_from_active(active_slots)

            seen_ids = set(grouped.keys())
            for cid, g in grouped.items():
                backend_indices = dict(g["backend_indices"])
                pref_backend = _choose_preferred_backend(backend_indices)
                pref_index = backend_indices[pref_backend]
                existing = self._devices.get(cid)
                if existing is None:
                    self._devices[cid] = {
                        "device_id": cid,
                        "name": g["display_name"],
                        "raw_name": g["raw_name"],
                        "device_path": g["device_path"],
                        "backend_indices": backend_indices,
                        "backend": pref_backend,
                        "index": pref_index,
                        "present": True,
                        "state": STATE_AVAILABLE,
                        "owner_slot": None,
                        "resolution": "",
                        "default": {},
                        "supported_modes": [],
                        "capabilities_probed": False,
                        "last_error": "",
                        "last_seen_ts": now,
                    }
                else:
                    was_absent = not existing.get("present", False)
                    existing["name"] = g["display_name"]
                    existing["raw_name"] = g["raw_name"]
                    if g["device_path"]:
                        existing["device_path"] = g["device_path"]
                    existing["backend_indices"] = backend_indices
                    existing["backend"] = pref_backend
                    existing["index"] = pref_index
                    existing["present"] = True
                    existing["last_seen_ts"] = now
                    if existing.get("owner_slot"):
                        existing["state"] = STATE_IN_USE
                    elif was_absent or existing.get("state") == STATE_DISCONNECTED:
                        existing["state"] = STATE_AVAILABLE
                        existing["last_error"] = ""

            for cid, existing in list(self._devices.items()):
                if cid in seen_ids:
                    continue
                was_present = existing.get("present", False)
                existing["present"] = False
                existing["index"] = None
                existing["backend_indices"] = {}
                existing["state"] = STATE_DISCONNECTED
                owner = existing.get("owner_slot")
                if was_present and owner:
                    unplugged_events.append((owner, cid, existing.get("name") or cid))

            # Re-sync active slots in case ownership changed during enumeration
            if active_slots_provider is not None:
                self._sync_owners_from_active(active_slots)

        if callable(on_active_unplug):
            for owner_slot, cid, name in unplugged_events:
                try:
                    on_active_unplug(owner_slot, cid, name)
                except Exception:
                    pass

        return self.snapshot()

    def _find_device_by_backend_index(self, index, backend=None):
        target_b = str(backend or "").lower() if backend else None
        for cid, rec in self._devices.items():
            if not rec.get("present"):
                continue
            bmap = rec.get("backend_indices") or {}
            if target_b and bmap.get(target_b) == index:
                return cid, rec
        for cid, rec in self._devices.items():
            if not rec.get("present"):
                continue
            if rec.get("index") == index or index in (rec.get("backend_indices") or {}).values():
                return cid, rec
        return None, None

    def resolve_device_for_start(
        self,
        slot_id,
        *,
        device_id=None,
        index=None,
        backend=None,
        active_slots_provider=None,
    ):
        """Resolve target physical camera and reject conflicts / disconnected devices.

        Never silently substitutes another camera.
        Returns ``(device_id, name, backend, index)``.
        """
        with self._lock:
            active_slots = self._active_slots_dict(active_slots_provider)
            self._sync_owners_from_active(active_slots)

            rec = None
            resolved_id = str(device_id).strip() if isinstance(device_id, str) and device_id.strip() else None
            if resolved_id:
                rec = self._devices.get(resolved_id)
                if rec is None:
                    raise ProtocolError(f"Camera '{resolved_id}' is not connected.")
                if not rec.get("present"):
                    raise ProtocolError(f"Camera '{rec.get('name') or resolved_id}' is disconnected.")
            else:
                if index is None:
                    raise ProtocolError("Select a camera device before starting.")
                try:
                    idx_int = int(index)
                except (TypeError, ValueError) as exc:
                    raise ProtocolError("Camera index must be an integer.") from exc
                found_id, found_rec = self._find_device_by_backend_index(idx_int, backend=backend)
                if found_rec is not None:
                    resolved_id = found_id
                    rec = found_rec
                else:
                    # Unknown/un-enumerated index: allow direct open only if not conflicting
                    req_b = str(backend or ("dshow" if os.name == "nt" else "default")).lower()
                    for other_slot, other_info in active_slots.items():
                        if other_slot == slot_id:
                            continue
                        if other_info.get("index") == idx_int:
                            raise ProtocolError(f"Camera {idx_int} is already in use by {other_slot}.")
                    return f"index:{req_b}:{idx_int}", f"Camera {idx_int}", req_b, idx_int

            # Check conflict against ALL other active slots (canonical ID + backend/index aliases)
            owner = rec.get("owner_slot")
            if owner and owner != slot_id:
                raise ProtocolError(
                    f"Camera '{rec.get('name') or resolved_id}' (index {rec.get('index')}) is already in use by {owner}."
                )

            bmap = rec.get("backend_indices") or {}
            req_b = str(backend or "").lower()
            if req_b and req_b in bmap:
                chosen_backend = req_b
                chosen_index = int(bmap[req_b])
            else:
                chosen_backend = rec.get("backend") or _choose_preferred_backend(bmap) or "dshow"
                chosen_index = int(rec["index"]) if rec.get("index") is not None else int(index)

            # Secondary alias guard: reject if another slot holds the same (backend, index)
            for other_slot, other_id in self._slot_owners.items():
                if other_slot == slot_id:
                    continue
                if other_id == resolved_id:
                    raise ProtocolError(
                        f"Camera '{rec.get('name') or resolved_id}' (index {chosen_index}) is already in use by {other_slot}."
                    )
                other_rec = self._devices.get(other_id)
                if other_rec:
                    other_bmap = other_rec.get("backend_indices") or {}
                    if other_bmap.get(chosen_backend) == chosen_index:
                        raise ProtocolError(
                            f"Camera '{rec.get('name') or resolved_id}' (index {chosen_index}) is already in use by {other_slot}."
                        )

            return resolved_id, rec.get("name") or f"Camera {chosen_index}", chosen_backend, chosen_index

    def claim_device(self, slot_id, device_id, *, backend, index, name=None, resolution="", negotiated=None):
        with self._lock:
            prev_id = self._slot_owners.get(slot_id)
            if prev_id and prev_id != device_id:
                prev_rec = self._devices.get(prev_id)
                if prev_rec and prev_rec.get("owner_slot") == slot_id:
                    prev_rec["owner_slot"] = None
                    prev_rec["state"] = STATE_AVAILABLE if prev_rec.get("present") else STATE_DISCONNECTED
            self._slot_owners[slot_id] = device_id
            rec = self._devices.get(device_id)
            if rec is None:
                rec = {
                    "device_id": device_id,
                    "name": name or f"Camera {index}",
                    "raw_name": name or f"Camera {index}",
                    "device_path": None,
                    "backend_indices": {str(backend).lower(): int(index)},
                    "backend": str(backend).lower(),
                    "index": int(index),
                    "present": True,
                    "state": STATE_IN_USE,
                    "owner_slot": slot_id,
                    "resolution": resolution or "",
                    "default": dict(negotiated or {}),
                    "supported_modes": [dict(negotiated)] if (negotiated or {}).get("width") else [],
                    "capabilities_probed": False,
                    "last_error": "",
                    "last_seen_ts": self._clock(),
                }
                self._devices[device_id] = rec
            else:
                rec["owner_slot"] = slot_id
                rec["state"] = STATE_IN_USE
                rec["last_error"] = ""
                if resolution:
                    rec["resolution"] = resolution
                if isinstance(negotiated, dict) and negotiated.get("width"):
                    rec["default"] = dict(negotiated)
                    if not rec.get("supported_modes"):
                        rec["supported_modes"] = [dict(negotiated)]

    def release_device(self, slot_id):
        with self._lock:
            dev_id = self._slot_owners.pop(slot_id, None)
            if not dev_id:
                return
            rec = self._devices.get(dev_id)
            if rec and rec.get("owner_slot") == slot_id:
                rec["owner_slot"] = None
                rec["state"] = STATE_AVAILABLE if rec.get("present") else STATE_DISCONNECTED

    def mark_device_busy(self, device_id, error=""):
        with self._lock:
            rec = self._devices.get(device_id)
            if rec and rec.get("present") and not rec.get("owner_slot"):
                rec["state"] = STATE_BUSY
                rec["last_error"] = str(error or "Camera is busy or occupied by another application.")

    def mark_device_error(self, device_id, error=""):
        with self._lock:
            rec = self._devices.get(device_id)
            if rec and not rec.get("owner_slot"):
                rec["state"] = STATE_ERROR
                rec["last_error"] = str(error or "Camera error.")

    def start_async_scan(
        self,
        *,
        probe_capabilities=True,
        active_slots_provider=None,
        on_active_unplug=None,
        per_device_timeout_s=DEFAULT_PROBE_TIMEOUT_S,
    ):
        """Start a non-overlapping background discovery (+ optional capability probe).

        Strictly skips any device currently owned by an active slot so live streams are never
        reopened or interrupted.
        """
        with self._lock:
            if self._scan_state["in_progress"]:
                return {"started": False, "reason": "scan_in_progress", "registry": self.snapshot()}
            self._scan_state = {
                "state": "scanning",
                "in_progress": True,
                "probe_capabilities": bool(probe_capabilities),
                "completed": 0,
                "total": 0,
                "current_device_id": None,
                "current_device_name": "",
                "started_ts": self._clock(),
                "finished_ts": None,
                "error": "",
            }

        def _run():
            try:
                self.discover(active_slots_provider=active_slots_provider, on_active_unplug=on_active_unplug)
                with self._lock:
                    disc_err = self._discovery_error
                    targets = []
                    if probe_capabilities and not disc_err:
                        active_slots = self._active_slots_dict(active_slots_provider)
                        self._sync_owners_from_active(active_slots)
                        active_indices = {
                            (str(info.get("backend") or "dshow").lower(), int(info["index"]))
                            for info in active_slots.values()
                            if isinstance(info.get("index"), int)
                        }
                        for cid, rec in sorted(self._devices.items()):
                            if not rec.get("present") or rec.get("owner_slot"):
                                continue
                            b = rec.get("backend") or "dshow"
                            idx = rec.get("index")
                            if idx is None or (b, int(idx)) in active_indices:
                                continue
                            targets.append((cid, rec.get("name") or f"Camera {idx}", b, int(idx)))
                    self._scan_state["total"] = len(targets)

                for i, (cid, name, backend, idx) in enumerate(targets, 1):
                    # Re-check ownership right before opening so a concurrent Start wins
                    with self._lock:
                        rec = self._devices.get(cid)
                        if not rec or not rec.get("present") or rec.get("owner_slot"):
                            self._scan_state["completed"] = i
                            continue
                        self._scan_state["current_device_id"] = cid
                        self._scan_state["current_device_name"] = name
                    probe = self._prober(idx, backend, timeout_s=per_device_timeout_s)
                    with self._lock:
                        rec = self._devices.get(cid)
                        if rec is not None and not rec.get("owner_slot"):
                            if probe.get("ok"):
                                rec["resolution"] = probe.get("resolution") or rec.get("resolution") or ""
                                rec["default"] = dict(probe.get("default") or {})
                                rec["supported_modes"] = list(probe.get("supported_modes") or [])
                                rec["capabilities_probed"] = True
                                rec["last_error"] = ""
                                if rec.get("present"):
                                    rec["state"] = STATE_AVAILABLE
                            elif probe.get("busy"):
                                rec["state"] = STATE_BUSY
                                rec["last_error"] = str(probe.get("error") or "Camera is busy.")
                            else:
                                rec["state"] = STATE_ERROR
                                rec["last_error"] = str(probe.get("error") or "Capability probe failed.")
                        self._scan_state["completed"] = i

                with self._lock:
                    self._scan_state["in_progress"] = False
                    self._scan_state["state"] = "error" if self._discovery_error else "done"
                    self._scan_state["current_device_id"] = None
                    self._scan_state["current_device_name"] = ""
                    self._scan_state["finished_ts"] = self._clock()
                    self._scan_state["error"] = self._discovery_error
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self._scan_state["in_progress"] = False
                    self._scan_state["state"] = "error"
                    self._scan_state["current_device_id"] = None
                    self._scan_state["current_device_name"] = ""
                    self._scan_state["finished_ts"] = self._clock()
                    self._scan_state["error"] = str(exc)

        t = Thread(target=_run, name="camera-registry-scan", daemon=True)
        with self._lock:
            self._scan_thread = t
        t.start()
        return {"started": True, "registry": self.snapshot()}

    def start_watcher(self, interval_s=DEFAULT_WATCHER_INTERVAL_S, active_slots_provider=None, on_active_unplug=None):
        """Start lightweight periodic OS enumeration for hotplug detection."""
        with self._lock:
            if self._watch_thread is not None and self._watch_thread.is_alive():
                return
            self._watch_stop.clear()
            self._watch_provider = active_slots_provider
            self._watch_on_unplug = on_active_unplug
            period = max(0.5, float(interval_s))

            def _watch_loop():
                while not self._watch_stop.is_set():
                    try:
                        # Skip watcher tick while a full scan is running to avoid redundant work
                        with self._lock:
                            busy_scan = self._scan_state["in_progress"]
                        if not busy_scan:
                            self.discover(
                                active_slots_provider=self._watch_provider,
                                on_active_unplug=self._watch_on_unplug,
                            )
                    except Exception:
                        pass
                    self._watch_stop.wait(timeout=period)

            t = Thread(target=_watch_loop, name="camera-registry-watcher", daemon=True)
            self._watch_thread = t
            t.start()

    def stop_watcher(self, timeout_s=2.0):
        self._watch_stop.set()
        with self._lock:
            wt = self._watch_thread
            self._watch_thread = None
            st = self._scan_thread
        if wt is not None and wt.is_alive():
            wt.join(timeout=timeout_s)
        if st is not None and st.is_alive():
            st.join(timeout=min(timeout_s, 1.0))

    def snapshot(self, active_slots_provider=None):
        with self._lock:
            if active_slots_provider is not None:
                self._sync_owners_from_active(self._active_slots_dict(active_slots_provider))
            items = []
            for rec in self._devices.values():
                items.append({
                    "device_id": rec["device_id"],
                    "name": rec["name"],
                    "device_path": rec["device_path"],
                    "backend": rec["backend"],
                    "backend_indices": dict(rec["backend_indices"]),
                    "index": rec["index"],
                    "present": bool(rec["present"]),
                    "state": rec["state"],
                    "owner_slot": rec["owner_slot"],
                    "resolution": rec["resolution"],
                    "default": dict(rec["default"]),
                    "supported_modes": [dict(m) for m in rec["supported_modes"]],
                    "capabilities_probed": bool(rec["capabilities_probed"]),
                    "last_error": rec["last_error"],
                    "last_seen_ts": rec["last_seen_ts"],
                })
            items.sort(key=lambda d: (
                0 if d["present"] else 1,
                d["index"] if d["index"] is not None else 9999,
                d["name"].lower(),
                d["device_id"],
            ))
            return {
                "cameras": items,
                "scan": dict(self._scan_state),
                "discovery_error": self._discovery_error,
                "last_discovery_ts": self._last_discovery_ts,
                "discovered": bool(self._discovered),
            }
