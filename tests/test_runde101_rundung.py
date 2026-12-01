"""Runde 101 (Nutzermeldung): Drücken/Ziehen an einer Eckrundung wie in Fusion – mit „Tangentialer Kette“ wandert
die ganze Seitenwand samt Rundungen, ohne Kette bleibt es beim bisherigen Versatz nur der Rundung."""
import math

import pytest
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.GeomAbs import GeomAbs_Cylinder
from OCP.TopoDS import TopoDS

from wolfcad.core import features as ft, solids
from wolfcad.core.features import BuildState


def _rounded_block(radius: float = 5.0):
    """Quader 40 × 30 × 20 mit gerundeten senkrechten Kanten (wie eine extrudierte Skizze mit Rundungen)."""
    box = BRepPrimAPI_MakeBox(40, 30, 20).Shape()
    maker = BRepFilletAPI_MakeFillet(box)
    for edge in ft.unique_edges(box):
        curve = BRepAdaptor_Curve(TopoDS.Edge(edge))
        a, b = curve.Value(curve.FirstParameter()), curve.Value(curve.LastParameter())
        if abs(a.X() - b.X()) < 1e-9 and abs(a.Y() - b.Y()) < 1e-9:
            maker.Add(radius, TopoDS.Edge(edge))
    return maker.Shape()


def _press(body, chain: bool, distance: float = -1.0):
    corner = next(face for face in ft.faces_of(body) if BRepAdaptor_Surface(face).GetType() == GeomAbs_Cylinder)
    state = BuildState()
    state.bodies["K"] = body
    solids.PressPull(body="K", distance=distance, face_points=[list(ft.face_point(corner))],
                     tangent_chain=chain).apply(state)
    return state.bodies["K"]


def test_tangent_chain_offsets_whole_wall():
    body = _rounded_block()
    result = _press(body, chain=True)
    expected = (38 * 28 - 4 * (16 - math.pi * 4)) * 20          # Umriss 1 mm kleiner, Rundungen R 4
    assert ft.is_valid(result)
    assert solids._volume(result) == pytest.approx(expected, rel=1e-6)


def test_tangent_chain_collects_all_side_faces_but_not_caps():
    body = _rounded_block()
    corner = next(face for face in ft.faces_of(body) if BRepAdaptor_Surface(face).GetType() == GeomAbs_Cylinder)
    chain = solids.tangent_chain(body, [corner])
    assert len(chain) == 8                                       # 4 Seiten + 4 Rundungen, Deckel nicht


def test_without_chain_only_the_round_moves():
    body = _rounded_block()
    change = solids._volume(_press(body, chain=False)) - solids._volume(body)
    assert -400 < change < 0                                    # nur an der einen Rundung


def test_old_documents_keep_their_result():
    assert solids.PressPull().tangent_chain is False             # ohne Eintrag im Entwurf: wie bisher
