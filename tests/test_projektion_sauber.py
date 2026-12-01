"""Saubere Projektion von Körperkanten in Skizzen (2026-11-16).

Fehlerbild beim Nutzer: Mehrere Skizzen an derselben Stelle machten die Skizze „verglitcht“ und lasteten den PC
aus. Ursache: Jede freie Kurve wurde stur in feste Stücke zerlegt; lag eine neue Skizze auf einer Fläche, deren
Rand selbst aus solchen Stücken entstanden war, vervielfachte sich das (1216 Mini-Linien mit je einer FIX-Bedingung,
doppelt deckungsgleich, falsch gefüllte Bereiche, Neuprojektion samt Löser bei jeder Neuberechnung).
"""

import math

from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
from OCP.GC import GC_MakeArcOfCircle
from OCP.GeomAPI import GeomAPI_PointsToBSpline
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.collections import Array1_gp_Pnt as TColgp_Array1OfPnt

from wolfcad.core import sketch as sk
from wolfcad.core.features import feature_from_dict

XY = gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1), gp_Dir(1, 0, 0))


def _bspline_edge(points):
    """Kante als BSpline durch die Punkte (wie sie nach Booleans aus Linienzügen entstehen)."""
    array = TColgp_Array1OfPnt(1, len(points))
    for number, (x, y) in enumerate(points, start=1):
        array.SetValue(number, gp_Pnt(x, y, 0))
    return BRepBuilderAPI_MakeEdge(GeomAPI_PointsToBSpline(array, 1, 1).Curve()).Edge()


def _arc_points(radius, start, end, count):
    return [(radius * math.cos(math.radians(start + (end - start) * k / count)),
             radius * math.sin(math.radians(start + (end - start) * k / count))) for k in range(count + 1)]


def test_gerade_bspline_wird_eine_linie():
    edge = _bspline_edge([(0, 0), (0.1, 0), (0.2, 0), (0.3, 0)])
    result = sk.project_edges([edge], XY)
    assert [e[0] for e in result] == ["Linie"]


def test_kette_kurzer_bspline_stuecke_auf_kreis_wird_ein_bogen():
    # 48 Stücke von etwa 0,3 mm auf einem Kreis mit Radius 11 – genau wie in der Fläche des Nutzers
    points = _arc_points(11.0, 0.0, 75.0, 48)
    edges = [_bspline_edge([a, b]) for a, b in zip(points, points[1:])]
    result = sk.project_edges(edges, XY)
    assert len(result) == 1 and result[0][0] == "Bogen"
    assert abs(result[0][3] - 11.0) < 1e-3


def test_alte_zerlegung_bleibt_fuer_alte_skizzen():
    points = _arc_points(11.0, 0.0, 75.0, 4)
    edges = [_bspline_edge([a, b]) for a, b in zip(points, points[1:])]
    assert len(sk.project_edges(edges, XY, legacy=True)) == 4 * 24


def test_rechteck_bleibt_rechteck():
    # Die vier Ecken eines Rechtecks liegen immer auf einem Kreis – daraus darf kein Bogen werden
    corners = [(0, 0), (49, 0), (49, 20), (0, 20), (0, 0)]
    lines = [sk.line(*a, *b) for a, b in zip(corners, corners[1:])]
    assert sorted(e[0] for e in sk.tidy_projection(lines)) == ["Linie"] * 4


def test_deckungsgleiche_linien_nur_einmal_und_ketten_trotz_rundungsresten():
    points = _arc_points(11.0, 0.0, 75.0, 24)
    lines = [sk.line(*a, *b) for a, b in zip(points, points[1:])]
    # doppelt (einmal umgekehrt) und mit Enden, die um 1 µm abweichen
    twins = [sk.line(e[3] + 1e-6, e[4], e[1], e[2] - 1e-6) for e in lines]
    result = sk.tidy_projection(lines + twins)
    assert len(result) == 1 and result[0][0] == "Bogen"


def test_skizze_aus_altem_entwurf_laedt_mit_alter_projektion():
    old = feature_from_dict({"kind": "Skizze", "name": "Skizze1"})
    assert old.projection == 1
    assert sk.Sketch(name="Skizze2").projection == 2
    assert "projection" not in [f.name for f in sk.Sketch(name="Skizze3").parameters()]


def test_echter_bogen_bleibt_bogen():
    arc = BRepBuilderAPI_MakeEdge(GC_MakeArcOfCircle(gp_Pnt(5, 0, 0), gp_Pnt(0, 5, 0), gp_Pnt(-5, 0, 0)).Value()).Edge()
    result = sk.project_edges([arc], XY)
    assert [e[0] for e in result] == ["Bogen"]
