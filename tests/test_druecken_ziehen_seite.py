"""Nutzerbild 2026-11-12: Drücken/Ziehen an einer ebenen Seitenfläche eines Kastens mit gerundeten Ecken wählte über
die tangentiale Kette die ganze Außenwand rundherum. Ab Geometriestufe 4 wandert nur die gewählte Seite; die
angrenzenden Eckrundungen behalten ihren Radius, die Nachbarseiten werden länger bzw. kürzer."""

from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.GeomAbs import GeomAbs_Cylinder
from OCP.gp import gp_Pnt

from wolfcad.core import features as ft, solids
from wolfcad.core.features import BuildState


def _rounded_tray():
    """Kasten 40×30×10, senkrechte Ecken mit r = 3 gerundet, oben eine Tasche (wie das Gehäuse des Nutzers)."""
    box = BRepPrimAPI_MakeBox(40, 30, 10).Shape()
    fillet = BRepFilletAPI_MakeFillet(box)
    for edge in ft.unique_edges(box):
        if abs(BRepAdaptor_Curve(edge).Line().Direction().Z()) > 0.99:
            fillet.Add(3.0, edge)
    pocket = BRepPrimAPI_MakeBox(gp_Pnt(5, 5, 2), 30, 20, 10).Shape()
    return ft._boolean(BRepAlgoAPI_Cut, fillet.Shape(), pocket)


def _front(body):
    return next(face for face in ft.faces_of(body) if abs(ft.face_point(face)[1]) < 1e-6)


def _radii(body):
    return sorted(round(BRepAdaptor_Surface(face).Cylinder().Radius(), 6) for face in ft.faces_of(body)
                  if BRepAdaptor_Surface(face).GetType() == GeomAbs_Cylinder)


def test_hervorhebung_nur_die_gewaehlte_seite():
    body = _rounded_tray()
    assert len(solids.tangent_chain(body, [_front(body)])) > 1         # die alte Kette lief rundherum
    assert len(solids.pull_faces(body, [_front(body)], True, 4)) == 1
    assert len(solids.pull_faces(body, [_front(body)], True, 3)) > 1   # ältere Schritte zeigen weiter die Kette


def _pull(distance: float, level: int):
    state = BuildState()
    body = _rounded_tray()
    state.bodies["Körper1"] = body
    step = solids.PressPull(body="Körper1", distance=distance, tangent_chain=True,
                            face_points=[list(ft.face_point(_front(body)))])
    previous = ft.geometry_level()
    ft.set_geometry_level(level)
    try:
        step.apply(state)
    finally:
        ft.set_geometry_level(previous)
    return body, state.bodies["Körper1"]


def test_ziehen_verlaengert_nur_eine_seite_und_behaelt_die_rundungen():
    body, result = _pull(5.0, 4)
    assert ft.is_valid(result)
    low_x, low_y, _, high_x, high_y, _ = solids._bounds(result)
    assert abs(low_y + 5.0) < 1e-3 and abs(high_y - 30.0) < 1e-3      # nur die Vorderseite ist gewandert
    assert abs(low_x) < 1e-3 and abs(high_x - 40.0) < 1e-3            # Breite unverändert
    assert abs(solids._volume(result) - solids._volume(body) - 40 * 10 * 5) < 1e-3
    assert _radii(result) == [3.0] * 4                                 # alle Ecken weiter r = 3


def test_druecken_verkuerzt_nur_eine_seite():
    body, result = _pull(-2.0, 4)
    assert ft.is_valid(result)
    assert abs(solids._bounds(result)[1] - 2.0) < 1e-3
    assert abs(solids._volume(body) - solids._volume(result) - 40 * 10 * 2) < 1e-3
    assert _radii(result) == [3.0] * 4
