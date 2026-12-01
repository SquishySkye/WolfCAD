# SPDX-License-Identifier: GPL-3.0-or-later
"""Druckkosten: Material aus dem G-Code, Strom aus Zeit × Leistung × Preis."""

import pytest

from wolfcad.printing import costs, gcode


@pytest.mark.parametrize("text,hours", [("8h 0m 24s", 8 + 24 / 3600), ("1d 2h 30m", 26.5), ("45m 0s", 0.75), ("12s", 12 / 3600)])
def test_duration(text, hours):
    assert costs.duration_hours(text) == pytest.approx(hours)


def test_unreadable_duration():
    assert costs.duration_hours("") is None and costs.duration_hours("bald") is None


def test_several_filaments_are_added():
    assert costs.total_of("1.20, 0.35") == pytest.approx(1.55)
    assert costs.total_of("") is None


def test_estimate_real_numbers():
    """Werte eines echten K2-Plus-Drucks: 8 h bei 250 W und 0,35 €/kWh sind 2 kWh, also 0,70 €."""
    cost = costs.estimate({"Druckzeit": "8h 0m 0s", "Kosten": "1.72"}, 250.0, 0.35)
    assert cost.kwh == pytest.approx(2.0) and cost.electricity == pytest.approx(0.70) and cost.total == pytest.approx(2.42)
    assert costs.describe(cost) == "Material 1,72 €  +  Strom 0,70 € (2,00 kWh)  =  2,42 €"


def test_missing_price_is_said_and_not_shown_as_free():
    text = costs.describe(costs.estimate({"Druckzeit": "1h", "Kosten": "0.00"}, 100.0, 0.5))
    assert "kein Preis" in text and "=" not in text


def test_missing_values():
    assert "keine Angabe" in costs.describe(costs.estimate({}, 100.0, 0.5))
    assert costs.estimate({}, 100.0, 0.5).total is None


def test_values_come_from_slicer_output(tmp_path):
    path = tmp_path / "plate.gcode"
    path.write_text("G1 X1 Y1 E1\n; filament used [g] = 122.89\n; filament cost = 1.72\n"
                    "; estimated printing time (normal mode) = 8h 0m 24s\n")
    cost = costs.estimate(gcode.read(path).info, 250.0, 0.35)
    assert cost.material == pytest.approx(1.72) and cost.hours == pytest.approx(8 + 24 / 3600)
