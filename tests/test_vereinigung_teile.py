"""Nutzerbild 2026-11-12: fünf Profilbereiche gewählt, extrudiert wurde nur einer – beim Vereinigen der aneinander-
liegenden Teile lieferte der Kern in dieser Reihenfolge Volumen 0. `_connected_pieces` prüft das jetzt und weicht aus."""

from OCP.BRep import BRep_Builder
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.TopoDS import TopoDS_Compound
from OCP.gp import gp_Pnt

from wolfcad.core import features as ft, solids


def _row_of_boxes(count: int = 5):
    builder, compound = BRep_Builder(), TopoDS_Compound()
    builder.MakeCompound(compound)
    for number in range(count):
        builder.Add(compound, BRepPrimAPI_MakeBox(gp_Pnt(10 * number, 0, 0), 10, 10, 10).Shape())
    return compound


def test_aneinanderliegende_teile_werden_ein_stueck():
    pieces = ft._connected_pieces(_row_of_boxes())
    assert len(pieces) == 1 and abs(solids._volume(pieces[0]) - 5000) < 1e-6


def test_misslungene_kette_verliert_kein_material(monkeypatch):
    real = ft._boolean
    calls = {"count": 0}

    def flaky(operation, base, tool):
        calls["count"] += 1
        if calls["count"] == 3:             # die dritte Vereinigung der Kette „scheitert“ wie im Nutzerentwurf
            empty = TopoDS_Compound()       # Ergebnis ohne Volumen
            BRep_Builder().MakeCompound(empty)
            return empty
        return real(operation, base, tool)

    monkeypatch.setattr(ft, "_boolean", flaky)
    pieces = ft._connected_pieces(_row_of_boxes())
    assert abs(sum(solids._volume(piece) for piece in pieces) - 5000) < 1e-6
