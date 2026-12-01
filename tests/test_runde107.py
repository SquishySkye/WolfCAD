"""Runde 107: Rundungspfeil zeigt dorthin, wohin die Rundung wächst; Erhebung auch aus Körperflächen und Bereichen."""
import pytest
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

from wolfcad.core import features as ft, sketch as sk, solids
from wolfcad.core.features import BuildState
from wolfcad.core.timeline import Timeline
from wolfcad.gui import handles


def _cylinder(radius, height, z=0.0):
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, z), gp_Dir(0, 0, 1)), radius, height).Shape()


def _arrow_at(body, radius, z):
    """Pfeil an der Kreiskante mit diesem Radius und dieser Höhe: (Richtung, Fußpunkt)."""
    for edge in ft._sharp_edges(body):
        x, y, height = ft.edge_point(edge)
        if abs(height - z) < 1e-6 and abs((x * x + y * y) ** 0.5 - radius) < 1e-6:
            foot, direction = handles._edge_arrow(body, TopoDS.Edge(edge))
            return direction, foot
    raise AssertionError("Kante nicht gefunden")


def _radial_and_z(direction, foot):
    """Anteil nach außen (von der Achse weg) und nach oben."""
    length = (foot[0] ** 2 + foot[1] ** 2) ** 0.5
    return (direction[0] * foot[0] + direction[1] * foot[1]) / length, direction[2]


def test_ring_arrow_goes_into_the_wall_not_along_it():
    ring = BRepAlgoAPI_Cut(_cylinder(30, 20), _cylinder(25, 30, -1)).Shape()
    outward, up = _radial_and_z(*_arrow_at(ring, 30, 20))       # Außenkante oben: nach innen und unten
    assert outward == pytest.approx(-0.7071, abs=1e-3) and up == pytest.approx(-0.7071, abs=1e-3)
    outward, up = _radial_and_z(*_arrow_at(ring, 25, 20))       # Innenkante oben: Wand liegt außen, also nach außen
    assert outward == pytest.approx(0.7071, abs=1e-3) and up == pytest.approx(-0.7071, abs=1e-3)


def test_inner_corner_arrow_points_outwards_into_the_air():
    step = BRepAlgoAPI_Fuse(_cylinder(40, 10), _cylinder(20, 10, 10)).Shape()
    outward, up = _radial_and_z(*_arrow_at(step, 20, 10))       # Innenecke: die Rundung wächst in die Luft
    assert outward == pytest.approx(0.7071, abs=1e-3) and up == pytest.approx(0.7071, abs=1e-3)
    outward, up = _radial_and_z(*_arrow_at(step, 40, 10))       # Außenkante: ins Material
    assert outward == pytest.approx(-0.7071, abs=1e-3) and up == pytest.approx(-0.7071, abs=1e-3)


def _two_faces():
    """Zwei Quader unterschiedlicher Höhe; ihre Oberseiten sind die Querschnitte."""
    state = BuildState()
    state.bodies["A"] = BRepPrimAPI_MakeBox(10, 10, 10).Shape()
    box = BRepPrimAPI_MakeBox(gp_Pnt(30, 0, 0), 10, 10, 30).Shape()
    state.bodies["B"] = box
    return state, {"art": "flaeche", "punkt": [5.0, 5.0, 10.0]}, {"art": "flaeche", "punkt": [35.0, 5.0, 30.0]}


def test_loft_between_two_body_faces():
    state, first, second = _two_faces()
    before = sum(solids._volume(shape) for shape in state.bodies.values())
    solids.Loft(sections=[first, second], operation="Neuer Körper").apply(state)
    assert len(state.bodies) == 3
    added = sum(solids._volume(shape) for shape in state.bodies.values()) - before
    assert added == pytest.approx(10 * 10 * (((30 ** 2 + 20 ** 2) ** 0.5) * 20 / (30 ** 2 + 20 ** 2) ** 0.5), rel=0.02)


def test_loft_asks_for_selection_while_incomplete():
    state, first, _second = _two_faces()
    for feature in (solids.Loft(), solids.Loft(sections=[first])):
        with pytest.raises(ft.FeatureError, match="anklicken"):
            feature.apply(state)


def test_loft_from_sketch_region_and_face_and_old_form_still_work():
    timeline = Timeline()
    timeline.add(solids.Box(length=20, width=20, height=10))
    timeline.add(sk.Sketch(name="S", plane="XY", offset=30.0, entities=[sk.circle(0, 0, 5), sk.circle(0, 0, 2)]))
    regions = sk.regions_2d(timeline.state.profiles["S"], timeline.state.frames["S"])
    ring = next(region for region in regions if abs(region["point"][0]) + abs(region["point"][1]) > 2.0)
    timeline.add(solids.Loft(sections=[{"art": "flaeche", "punkt": [0.0, 0.0, 10.0]},
                                       {"art": "bereich", "skizze": "S", "punkt": list(ring["point"])}],
                             operation="Neuer Körper"))
    assert not timeline.errors and len(timeline.state.bodies) == 2
    # alter Entwurf: zwei Skizzen über die alten Felder
    timeline = Timeline()
    timeline.add(sk.Sketch(name="A", entities=[sk.circle(0, 0, 5)]))
    timeline.add(sk.Sketch(name="B", plane="XY", offset=20.0, entities=[sk.circle(0, 0, 3)]))
    timeline.add(solids.Loft(sketch="A", sketch2="B", operation="Neuer Körper"))
    assert not timeline.errors and len(timeline.state.bodies) == 1
    assert "sketch" in {item.name for item in timeline.features[-1].parameters()}
    assert "sketch" not in {item.name for item in solids.Loft().parameters()}
