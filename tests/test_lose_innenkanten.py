"""Nutzerfehler 2026-11-12: Drei bündige Ösen kombiniert – die zusammengefasste Seitenfläche fehlte in der Ansicht.

Ursache: Eine Öse trug auf ihrer Seitenfläche eine lose Innenkante (Draht nur aus TopAbs_INTERNAL-Kanten). Nach dem
Zusammenfassen der bündigen Seitenflächen (`features.unified`) konnte der Vernetzer die große Fläche mit dieser
Kante nicht zerlegen; sie bekam keine Dreiecke. `unified` entfernt solche losen Innenkanten jetzt.
"""

from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.BRepTools import BRepTools_ReShape
from OCP.TopAbs import TopAbs_INTERNAL, TopAbs_WIRE
from OCP.TopExp import TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Wire
from OCP.gp import gp_Pnt

from wolfcad.core import features as ft


def _box_with_internal_edge(x: float):
    """Quader 10×10×10 bei x mit einer losen Innenkante auf der Fläche y = 0 (wie die Öse aus dem Nutzerentwurf)."""
    box = BRepPrimAPI_MakeBox(gp_Pnt(x, 0, 0), 10, 10, 10).Shape()
    face = next(f for f in ft.faces_of(box)
                if abs(BRep_Tool.Surface_s(f).Value(0, 0).Y()) < 1e-9 and _is_plane_y(f))
    edge = BRepBuilderAPI_MakeEdge(gp_Pnt(x + 3, 0, 5), gp_Pnt(x + 6, 0, 5)).Edge()
    builder = BRep_Builder()
    wire = TopoDS_Wire()
    builder.MakeWire(wire)
    builder.Add(wire, edge.Oriented(TopAbs_INTERNAL))
    rebuilt = TopoDS.Face(face.EmptyCopied())
    explorer = TopExp_Explorer(face, TopAbs_WIRE)
    while explorer.More():
        builder.Add(rebuilt, explorer.Current())
        explorer.Next()
    builder.Add(rebuilt, wire)
    reshape = BRepTools_ReShape()
    reshape.Replace(face, rebuilt)
    return reshape.Apply(box)


def _is_plane_y(face) -> bool:
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    surface = BRepAdaptor_Surface(face)
    return surface.GetType().name.endswith("Plane") and abs(abs(surface.Plane().Axis().Direction().Y()) - 1) < 1e-9


def _wire_count(shape) -> int:
    return sum(1 for face in ft.faces_of(shape) for _ in _wires(face))


def _wires(face):
    explorer = TopExp_Explorer(face, TopAbs_WIRE)
    while explorer.More():
        yield explorer.Current()
        explorer.Next()


def test_unified_entfernt_lose_innenkante_und_alle_flaechen_werden_vernetzt():
    left = _box_with_internal_edge(0)
    right = BRepPrimAPI_MakeBox(gp_Pnt(10, 0, 0), 10, 10, 10).Shape()
    fused = ft._boolean(BRepAlgoAPI_Fuse, left, right)
    result = ft.unified(fused)
    assert ft.is_valid(result)
    assert len(ft.faces_of(result)) == 6                  # wie ein Quader 20×10×10
    assert _wire_count(result) == 6                       # keine lose Innenkante mehr
    BRepMesh_IncrementalMesh(result, 0.05, False, 0.3, False)
    assert all(BRep_Tool.Triangulation_s(face, TopLoc_Location()) is not None for face in ft.faces_of(result))


def test_flaeche_loeschen_lehnt_ueberwachsen_ab():
    """Nutzerbild 2026-11-12 (zweites): Oberseite einer dünnen Platte mit Fasen gelöscht – die Fasen liefen weiter,
    bis sie sich als „Dach“ weit über der Platte trafen. `remove_faces` meldet das jetzt als Fehler."""
    import pytest
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeChamfer

    from wolfcad.core import solids
    from wolfcad.core.features import FeatureError

    plate = BRepPrimAPI_MakeBox(100, 60, 2).Shape()
    chamfer = BRepFilletAPI_MakeChamfer(plate)
    for edge in ft.unique_edges(plate):
        first, last = (BRep_Tool.Pnt_s(v) for v in _ends(edge))
        if abs(first.Z() - 2) < 1e-9 and abs(last.Z() - 2) < 1e-9:      # die vier oberen Kanten
            chamfer.Add(1.0, edge)
    chamfered = chamfer.Shape()
    top = next(f for f in ft.faces_of(chamfered) if abs(ft.face_point(f)[2] - 2) < 1e-6)
    with pytest.raises(FeatureError):
        solids.remove_faces(chamfered, [top])


def _ends(edge):
    from OCP.TopExp import TopExp
    return TopExp.FirstVertex_s(edge), TopExp.LastVertex_s(edge)


def test_flaeche_loeschen_rundung_bleibt_erlaubt():
    """Gegenprobe: eine Kantenrundung löschen bleibt innerhalb der Außenmaße und klappt weiter."""
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from wolfcad.core import solids

    box = BRepPrimAPI_MakeBox(10, 10, 10).Shape()
    fillet = BRepFilletAPI_MakeFillet(box)
    fillet.Add(2.0, ft.unique_edges(box)[0])
    rounded = fillet.Shape()
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    blend = next(f for f in ft.faces_of(rounded) if BRepAdaptor_Surface(f).GetType().name.endswith("Cylinder"))
    result = solids.remove_faces(rounded, [blend])
    assert len(ft.faces_of(result)) == 6
