# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Runde 117: gesetzter Drehpunkt beim Verschieben, Rundung und Fase über mehrere Körper."""

import math

import pytest

from wolfcad.core import features as ft
from wolfcad.core import solids
from wolfcad.core.timeline import Timeline
from wolfcad.gui import handles


def _centre(shape) -> tuple:
    point = solids.bodies_centre([shape])
    return point.X(), point.Y(), point.Z()


def _box_timeline() -> Timeline:
    timeline = Timeline()
    timeline.add(solids.Box(length=20, width=10, height=10))
    return timeline


def test_rotation_keeps_the_set_pivot_in_place():
    """Dreht man um eine Ecke, bleibt diese Ecke stehen; der Schwerpunkt läuft um sie herum."""
    timeline = _box_timeline()
    corner = [10.0, 5.0, 10.0]
    timeline.add(solids.MoveBody(pivot=solids.MOVE_PIVOTS[2], pivot_point=corner, angle_z=90.0))
    assert not timeline.errors
    x, y, z = _centre(next(iter(timeline.state.bodies.values())))
    # Schwerpunkt (0, 0, 5) relativ zur Ecke: (-10, -5) → um 90° gedreht (5, -10)
    assert math.isclose(x, 15.0, abs_tol=1e-6) and math.isclose(y, -5.0, abs_tol=1e-6) and math.isclose(z, 5.0, abs_tol=1e-6)


def test_scale_uses_the_set_pivot():
    timeline = _box_timeline()
    timeline.add(solids.MoveBody(pivot=solids.MOVE_PIVOTS[2], pivot_point=[10.0, 0.0, 5.0], scale=2.0))
    x, _y, _z = _centre(next(iter(timeline.state.bodies.values())))
    assert math.isclose(x, -10.0, abs_tol=1e-6)     # vom Punkt x=10 aus doppelt so weit weg


def test_set_pivot_without_point_acts_like_body_centre():
    timeline = _box_timeline()
    timeline.add(solids.MoveBody(pivot=solids.MOVE_PIVOTS[2], angle_z=90.0))
    assert not timeline.errors
    x, y, _z = _centre(next(iter(timeline.state.bodies.values())))
    assert math.isclose(x, 0.0, abs_tol=1e-6) and math.isclose(y, 0.0, abs_tol=1e-6)


@pytest.mark.parametrize("kind", ["Frei", "Punkt zu Punkt"])
def test_changing_the_pivot_does_not_move_the_body(kind):
    """Umsetzen des Drehpunkts bei schon gedrehtem Körper: nur das Kreuz wandert, die Bewegung bleibt gleich."""
    timeline = _box_timeline()
    points = {"from_point": [1.0, 2.0, 3.0], "to_point": [30.0, 0.0, 0.0]} if kind != "Frei" else {}
    move = solids.MoveBody(pivot=solids.MOVE_PIVOTS[0], angle_z=30.0, angle_x=15.0, move_x=7.0, scale=1.5,
                           move_type=kind, **points)
    timeline.add(move)
    index = len(timeline.features) - 1
    start = _centre(next(iter(timeline.state.bodies.values())))
    before = timeline.state_before(index)
    spot = (12.0, -3.0, 4.0)        # angezeigter Punkt im schon bewegten Stand
    changes = move.moved_to_pivot(before, list(before.bodies), spot)
    timeline.update(index, **changes)
    assert not timeline.errors
    end = _centre(next(iter(timeline.state.bodies.values())))
    assert all(math.isclose(a, b, abs_tol=1e-6) for a, b in zip(start, end))
    # das Kreuz sitzt genau auf dem angezeigten Punkt (Runde 119: bei „Punkt zu Punkt“ gibt es wie in Fusion kein
    # Kreuz – dort wird im Modell geklickt)
    found = handles.handles_for(timeline.features[index], timeline.state_before(index), timeline.state)
    if kind != "Frei":
        assert found == []
        return
    arrow = next(handle for handle in found if handle.parameter == "move_x")
    assert all(math.isclose(arrow.tip()[i], spot[i], abs_tol=1e-6) for i in range(3))


def test_old_documents_keep_their_pivot():
    """Gespeicherte Schritte ohne das neue Feld rechnen wie bisher um den Ursprung."""
    data = solids.MoveBody(angle=90.0).to_dict()
    data.pop("pivot_point")
    timeline = _box_timeline()
    timeline.add(solids.MoveBody(**{key: value for key, value in data.items() if key not in ("kind", "type")}))
    assert timeline.features[-1].pivot == solids.MOVE_PIVOTS[1] and not timeline.features[-1].pivot_point


def _two_boxes() -> Timeline:
    timeline = Timeline()
    timeline.add(solids.Box(length=20, width=20, height=10, operation="Neuer Körper"))
    timeline.add(solids.Box(length=20, width=20, height=10, center_x=50, operation="Neuer Körper"))
    assert len(timeline.state.bodies) == 2
    return timeline


# Oberkante vorn je Körper, dazu die Oberkante rechts des ersten
_FIRST, _FIRST_RIGHT, _SECOND = [0.0, -10.0, 10.0], [10.0, 0.0, 10.0], [50.0, -10.0, 10.0]


@pytest.mark.parametrize("tool", [ft.Fillet(radius=2.0), ft.Chamfer(distance=2.0)], ids=["Rundung", "Fase"])
def test_edges_of_several_bodies_change_each_body(tool):
    timeline = _two_boxes()
    volumes = {name: ft._shape_volume(shape) for name, shape in timeline.state.bodies.items()}
    tool.edge_points = [list(_FIRST), list(_FIRST_RIGHT), list(_SECOND)]
    tool.require_pick = True
    timeline.add(tool)
    assert not timeline.errors
    after = {name: ft._shape_volume(shape) for name, shape in timeline.state.bodies.items()}
    removed = {name: volumes[name] - after[name] for name in volumes}
    first, second = removed.values()
    assert first > second > 0      # zwei Kanten am ersten Körper, eine am zweiten


def test_selection_sets_across_bodies_keep_their_own_radius():
    timeline = _two_boxes()
    volumes = {name: ft._shape_volume(shape) for name, shape in timeline.state.bodies.items()}
    timeline.add(ft.Fillet(radius=1.0, edge_points=[list(_FIRST)], require_pick=True,
                           sets=[{"radius": 3.0, "edge_points": [list(_SECOND)]}]))
    assert not timeline.errors
    removed = [volumes[name] - ft._shape_volume(shape) for name, shape in timeline.state.bodies.items()]
    # Querschnitt der Rundung (1 - π/4)·r² × Länge 20
    assert math.isclose(removed[0], (1 - math.pi / 4) * 1.0 * 20, rel_tol=1e-3)
    assert math.isclose(removed[1], (1 - math.pi / 4) * 9.0 * 20, rel_tol=1e-3)


def test_handles_of_edges_on_the_second_body():
    timeline = _two_boxes()
    timeline.add(ft.Fillet(radius=1.0, edge_points=[list(_SECOND), list(_FIRST)], require_pick=True))
    index = len(timeline.features) - 1
    found = handles.handles_for(timeline.features[index], timeline.state_before(index), timeline.state)
    assert found and found[0].base[0] == pytest.approx(50.0)      # Pfeil an der zuerst gewählten Kante


def test_missing_edge_still_reports_an_error():
    timeline = _two_boxes()
    timeline.add(ft.Fillet(radius=1.0, edge_points=[[500.0, 0.0, 0.0]], require_pick=True))
    assert timeline.errors
