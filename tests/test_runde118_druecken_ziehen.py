# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Runde 118 (Nutzer 2026-11-18): Drücken/Ziehen einer Seite eines gerundeten Körpers verschiebt nur diese Seite.

Vorher wuchs ein Quader, dessen Rundungen an Kugel-/Torusecken zusammenlaufen, beim Ziehen einer Seite rundum
(die tangentiale Kette nahm alle Seiten mit). Geometriestufe 5 baut das Rundungsnetz mit gleichen Radien nach.
"""

import math

import pytest
from OCP.BRep import BRep_Tool
from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.gp import gp_Pnt
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS

from wolfcad.core import features as ft
from wolfcad.core import solids

_RADIUS = 2.0


def _vertical(edge) -> bool:
    """Senkrechte Kante (beide Enden gleiche x/y)?"""
    first = BRep_Tool.Pnt_s(TopExp.FirstVertex_s(TopoDS.Edge(edge)))
    last = BRep_Tool.Pnt_s(TopExp.LastVertex_s(TopoDS.Edge(edge)))
    return abs(first.X() - last.X()) < 1e-6 and abs(first.Y() - last.Y()) < 1e-6


def _rounded_box(choose) -> object:
    """Quader 40 × 30 × 20 mit gerundeten Kanten (Auswahl über `choose`)."""
    box = BRepPrimAPI_MakeBox(gp_Pnt(-20, -15, 0), gp_Pnt(20, 15, 20)).Shape()
    maker = BRepFilletAPI_MakeFillet(box)
    for edge in ft.unique_edges(box):
        if choose(edge):
            maker.Add(_RADIUS, TopoDS.Edge(edge))
    maker.Build()
    return maker.Shape()


# (Kantenwahl, Querschnitt der Seite x = 20 in mm²): Zuwachs = Abstand × Querschnitt, wenn nur diese Seite wandert
_CASES = {
    "senkrecht": (_vertical, 30 * 20),
    "alle": (lambda edge: True, 30 * 20 - (4 - math.pi) * _RADIUS ** 2),
    "oben_und_senkrecht": (lambda edge: _vertical(edge) or ft.edge_point(edge)[2] > 19,
                           30 * 20 - (4 - math.pi) * _RADIUS ** 2 / 2),
}


@pytest.fixture(autouse=True)
def _current_level():
    ft.set_geometry_level(5)
    yield
    ft.set_geometry_level(5)


@pytest.mark.parametrize("case", sorted(_CASES))
@pytest.mark.parametrize("distance", [5.0, -3.0])
def test_nur_die_gezogene_seite_wandert(case, distance):
    choose, section = _CASES[case]
    body = _rounded_box(choose)
    face = next(f for f in ft.faces_of(body) if abs(ft.face_point(f)[0] - 20) < 1e-6)
    state = ft.BuildState()
    state.bodies["K"] = body
    solids.PressPull(face_points=[list(ft.face_point(face))], distance=distance, tangent_chain=True).apply(state)
    result = state.bodies["K"]
    assert solids._volume(result) - solids._volume(body) == pytest.approx(distance * section, rel=1e-4)
    low_x, low_y, low_z, high_x, high_y, high_z = solids._bounds(result)
    # nur x = 20 wandert; quer dazu bleibt der Körper, wie er war
    assert high_x == pytest.approx(20 + distance, abs=0.02) and low_x == pytest.approx(-20, abs=0.02)
    assert (low_y, high_y, low_z, high_z) == pytest.approx((-15, 15, 0, 20), abs=0.02)
    # die Rundungen bleiben erhalten (gleiche Flächenzahl wie vorher)
    assert len(ft.faces_of(result)) == len(ft.faces_of(body))


def test_alte_stufe_bleibt_wie_sie_war():
    """Schritte aus älteren Entwürfen (Stufe 4) rechnen weiter wie damals – ihre Ergebnisse ändern sich nicht."""
    ft.set_geometry_level(4)
    body = _rounded_box(lambda edge: True)
    face = next(f for f in ft.faces_of(body) if abs(ft.face_point(f)[0] - 20) < 1e-6)
    state = ft.BuildState()
    state.bodies["K"] = body
    solids.PressPull(face_points=[list(ft.face_point(face))], distance=5.0, tangent_chain=True).apply(state)
    # damals: die ganze Kette rundum versetzt (deshalb Stufe 5)
    assert solids._bounds(state.bodies["K"])[1] == pytest.approx(-20, abs=0.05)
