import pytest
from fuzzy import controller
from fuzzy.controller import assess


@pytest.mark.parametrize("ff", [False, True])
def test_heavy_low_conf_rejects(ff):
    assert assess(4.8, 0.2, force_fallback=ff)[0] > 60


@pytest.mark.parametrize("ff", [False, True])
def test_light_high_conf_low_risk(ff):
    assert assess(0.3, 0.95, force_fallback=ff)[0] < 40


@pytest.mark.parametrize("ff", [False, True])
def test_bag_softer_grip(ff):
    assert assess(1, 0.9, "bag", ff)[1] < assess(1, 0.9, "box", ff)[1]


def test_engine_reported():
    assess(1, 0.9, force_fallback=True)
    assert controller.engine == "fallback"
    assess(1, 0.9)
    assert controller.engine == "skfuzzy"
