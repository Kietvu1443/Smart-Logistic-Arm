"""Logic mờ: (cân nặng, độ tin cậy YOLO, loại) -> (risk 0-100, grip %, speed %).

Dùng scikit-fuzzy; nếu import/tính toán lỗi thì dùng luật viết tay (fallback).
`engine` cho biết bộ nào đang chạy: "skfuzzy" hoặc "fallback".
"""
import logging

log = logging.getLogger(__name__)
engine = "skfuzzy"
_sim = None


def _build_skfuzzy():
    import numpy as np
    import skfuzzy as fuzz
    from skfuzzy import control as ctrl

    w = ctrl.Antecedent(np.arange(0, 5.01, 0.05), "weight")
    c = ctrl.Antecedent(np.arange(0, 1.001, 0.01), "conf")
    risk = ctrl.Consequent(np.arange(0, 101, 1), "risk")
    grip = ctrl.Consequent(np.arange(0, 101, 1), "grip")
    speed = ctrl.Consequent(np.arange(0, 101, 1), "speed")

    w["light"] = fuzz.trimf(w.universe, [0, 0, 1.5])
    w["medium"] = fuzz.trimf(w.universe, [1, 2.5, 4])
    w["heavy"] = fuzz.trimf(w.universe, [3, 5, 5])
    c["low"] = fuzz.trimf(c.universe, [0, 0, 0.5])
    c["mid"] = fuzz.trimf(c.universe, [0.3, 0.6, 0.85])
    c["high"] = fuzz.trimf(c.universe, [0.7, 1, 1])
    for out in (risk, grip, speed):
        out["low"] = fuzz.trimf(out.universe, [0, 0, 50])
        out["mid"] = fuzz.trimf(out.universe, [25, 50, 75])
        out["high"] = fuzz.trimf(out.universe, [50, 100, 100])

    rules = [
        ctrl.Rule(w["heavy"] | c["low"], risk["high"]),
        ctrl.Rule(w["medium"] | c["mid"], risk["mid"]),
        ctrl.Rule(w["light"] & c["high"], risk["low"]),
        ctrl.Rule(w["light"], grip["low"]),
        ctrl.Rule(w["medium"], grip["mid"]),
        ctrl.Rule(w["heavy"], grip["high"]),
        ctrl.Rule(w["heavy"] | c["low"], speed["low"]),
        ctrl.Rule(w["medium"] | c["mid"], speed["mid"]),
        ctrl.Rule(w["light"] & c["high"], speed["high"]),
    ]
    return ctrl.ControlSystemSimulation(ctrl.ControlSystem(rules))


def _skfuzzy(weight, conf):
    global _sim
    if _sim is None:
        _sim = _build_skfuzzy()
    _sim.input["weight"] = min(max(weight, 0), 5)
    _sim.input["conf"] = min(max(conf, 0), 1)
    _sim.compute()
    o = _sim.output
    return o["risk"], o["grip"], o["speed"]


def _fallback(weight, conf):
    """Luật đơn giản viết tay, cùng ý nghĩa với bản skfuzzy."""
    risk = 20 + 12 * weight + 60 * (1 - conf) * (1 - conf)
    risk = min(max(risk, 0), 100)
    grip = 20 + 14 * weight
    speed = 100 - 12 * weight - 40 * (1 - conf)
    return risk, grip, min(max(speed, 10), 100)


def assess(weight, conf, cls="box", force_fallback=False):
    """Trả về (risk, grip, speed). `bag` được kẹp nhẹ hơn `box`."""
    global engine
    try:
        if force_fallback:
            raise RuntimeError("forced fallback")
        risk, grip, speed = _skfuzzy(weight, conf)
        engine = "skfuzzy"
    except Exception as e:  # noqa: BLE001 - mọi lỗi skfuzzy đều chuyển sang fallback
        if not force_fallback:
            log.warning("skfuzzy failed (%s), using fallback", e)
        risk, grip, speed = _fallback(weight, conf)
        engine = "fallback"
    if cls == "bag":
        grip *= 0.7
    return float(risk), float(grip), float(speed)
