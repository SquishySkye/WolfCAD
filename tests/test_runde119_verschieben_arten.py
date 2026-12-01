# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Runde 119 (Nutzer 2026-11-26): Verschieben mit allen Arten wie Fusion und Punkte, die sich neu setzen lassen.

- Arten „Verschieben“, „Drehen“ und „Punkt zu Position“ kommen zu „Frei“ und „Punkt zu Punkt“ dazu.
- Ein neu angeklickter Startpunkt lässt den Körper stehen, wo er gerade ist – auch wenn er schon verschoben war.
- Mehrere Körper lassen sich in einem Feld nennen („Körper1, Körper2“), z. B. für eingefügte Kopien.
"""

import pytest
from OCP.gp import gp_Pnt

from wolfcad.core import features as ft
from wolfcad.core import solids
from wolfcad.core import start_values


def _state(*boxes) -> ft.BuildState:
    """Zustand mit Quadern (x0, y0, z0, x1, y1, z1)."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    state = ft.BuildState()
    for number, (x0, y0, z0, x1, y1, z1) in enumerate(boxes, start=1):
        state.bodies[f"Körper{number}"] = BRepPrimAPI_MakeBox(gp_Pnt(x0, y0, z0), gp_Pnt(x1, y1, z1)).Shape()
    return state


def _moved(feature, state) -> ft.BuildState:
    after = state.copy()
    feature.apply(after)
    return after


def _bounds(state, name="Körper1"):
    return solids._bounds(state.bodies[name])


def _shown(feature, state, point):
    """Wo ein Punkt des ursprünglichen Körpers nach dem Schritt angezeigt wird."""
    moved = gp_Pnt(*point).Transformed(feature.transform(state, ft.select_bodies(state, feature.body)))
    return moved.X(), moved.Y(), moved.Z()


def test_neuer_startpunkt_laesst_den_koerper_stehen():
    state = _state((0, 0, 0, 10, 10, 10))
    feature = solids.MoveBody(body="Körper1", move_type="Punkt zu Punkt", move_x=7.0, angle=30.0,
                              pivot=solids.MOVE_PIVOTS[0])
    chosen = ["Körper1"]
    before = _bounds(_moved(feature, state))
    # angezeigte Ecke des schon verschobenen Körpers als neuer Startpunkt
    spot = _shown(feature, state, (10, 10, 10))
    changed = solids.MoveBody(**{**feature.__dict__, **feature.start_point_changes(state, chosen, spot)})
    assert _bounds(_moved(changed, state)) == pytest.approx(before, abs=1e-6)
    assert changed.from_point == pytest.approx([10, 10, 10], abs=1e-6)
    # dann der Zielpunkt: genau diese Ecke landet dort, die Drehung bleibt
    target = (50.0, -5.0, 3.0)
    placed = solids.MoveBody(**{**changed.__dict__, **changed.target_point_changes(target)})
    assert _shown(placed, state, (10, 10, 10)) == pytest.approx(target, abs=1e-6)
    # Startpunkt nochmals neu: wieder kein Sprung
    spot = _shown(placed, state, (0, 0, 0))
    again = solids.MoveBody(**{**placed.__dict__, **placed.start_point_changes(state, chosen, spot)})
    assert _bounds(_moved(again, state)) == pytest.approx(_bounds(_moved(placed, state)), abs=1e-6)


def test_punkt_zu_position():
    state = _state((0, 0, 0, 10, 10, 10))
    feature = solids.MoveBody(body="Körper1", move_type="Punkt zu Position", move_y=4.0)
    spot = _shown(feature, state, (10, 0, 0))
    picked = solids.MoveBody(**{**feature.__dict__,
                                **feature.start_point_changes(state, ["Körper1"], spot)})
    # direkt nach dem Klick steht der Körper unverändert, die Position ist der angeklickte Punkt
    assert _bounds(_moved(picked, state)) == pytest.approx(_bounds(_moved(feature, state)), abs=1e-6)
    assert (picked.position_x, picked.position_y, picked.position_z) == pytest.approx(spot, abs=1e-6)
    placed = solids.MoveBody(**{**picked.__dict__, "position_x": 100.0, "position_y": 0.0, "position_z": 0.0})
    assert _bounds(_moved(placed, state)) == pytest.approx((90, 0, 0, 100, 10, 10), abs=1e-6)
    assert not start_values.is_neutral(placed)


@pytest.mark.parametrize("kind", ["Verschieben", "Drehen"])
def test_neue_arten_rechnen_wie_frei(kind):
    """Die Art bestimmt nur Felder und Griffe; gleiche Werte geben dieselbe Bewegung."""
    state = _state((0, 0, 0, 10, 10, 10))
    values = dict(body="Körper1", move_x=5.0, angle=45.0, pivot=solids.MOVE_PIVOTS[0])
    free = _bounds(_moved(solids.MoveBody(move_type="Frei", **values), state))
    assert _bounds(_moved(solids.MoveBody(move_type=kind, **values), state)) == pytest.approx(free, abs=1e-9)


def test_mehrere_koerper_in_einem_feld():
    state = _state((0, 0, 0, 10, 10, 10), (20, 0, 0, 30, 10, 10), (40, 0, 0, 50, 10, 10))
    assert ft.select_bodies(state, "Körper1, Körper3") == ["Körper1", "Körper3"]
    after = _moved(solids.MoveBody(body="Körper1, Körper3", move_z=5.0), state)
    assert _bounds(after, "Körper1")[2] == pytest.approx(5.0, abs=1e-5)
    assert _bounds(after, "Körper2")[2] == pytest.approx(0.0, abs=1e-5)
    assert _bounds(after, "Körper3")[2] == pytest.approx(5.0, abs=1e-5)
    with pytest.raises(ft.FeatureError):
        ft.select_bodies(state, "Körper1, Körper9")


def test_felder_folgen_der_art():
    """Eigenschaftenfeld: Art direkt nach dem Körper, jede Art hat ihre Felder."""
    names = [item.name for item in solids.MoveBody().parameters()]
    assert names[:2] == ["body", "move_type"] and names[-1] == "copy"
    assert "position_x" in solids.MOVE_TYPE_FIELDS and "to_point" in solids.MOVE_TYPE_FIELDS
    assert set(solids.MOVE_TYPE_ORDER) == set(solids.MOVE_TYPES)
    # gespeicherte Schritte behalten ihre Art: die alten Namen stehen weiter an derselben Stelle
    assert solids.MOVE_TYPES[:2] == ("Frei", "Punkt zu Punkt")
