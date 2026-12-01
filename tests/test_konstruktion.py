# SPDX-License-Identifier: GPL-3.0-or-later
"""Konstruktionswerkzeuge aus Bezügen: richtige Lage, Folgen bei Änderungen, verständliche Fehler."""

import math

import pytest

from wolfcad.core import construct as cn
from wolfcad.core import features as ft
from wolfcad.core import solids
from wolfcad.core.timeline import Timeline


def _block():
    """Quader 40×26×12 mittig auf XY; die Oberseite liegt auf z = 12."""
    timeline = Timeline()
    timeline.add(solids.Box(length=40, width=26, height=12, operation="Neuer Körper"))
    return timeline, next(iter(timeline.state.bodies))


def _vertex(body, x, y, z):
    return {"type": "vertex", "body": body, "at": [x, y, z]}


def _edge(body, x, y, z):
    return {"type": "edge", "body": body, "at": [x, y, z]}


def _face(body, x, y, z):
    return {"type": "face", "body": body, "at": [x, y, z]}


def _add(timeline, feature):
    timeline.add(feature)
    assert not timeline.errors, timeline.errors
    return feature


def _normal(axes):
    return (axes.Direction().X(), axes.Direction().Y(), axes.Direction().Z())


def _location(axes):
    return (axes.Location().X(), axes.Location().Y(), axes.Location().Z())


def test_plane_through_three_points_lies_on_the_top_face():
    timeline, body = _block()
    plane = _add(timeline, cn.PlaneThreePoints(refs=[_vertex(body, -20, -13, 12), _vertex(body, 20, -13, 12),
                                                     _vertex(body, 20, 13, 12)]))
    axes = timeline.state.planes[plane.name]
    assert abs(_normal(axes)[2]) == pytest.approx(1.0)
    assert _location(axes)[2] == pytest.approx(12.0)


def test_plane_through_three_points_follows_the_body():
    """Wird der Körper früher in der Timeline höher, wandert die Ebene mit (das kann die alte feste Ebene nicht)."""
    timeline, body = _block()
    plane = _add(timeline, cn.PlaneThreePoints(refs=[_vertex(body, -20, -13, 12), _vertex(body, 20, -13, 12),
                                                     _vertex(body, 20, 13, 12)]))
    timeline.features[0].height = 15.0
    timeline.recompute(0)
    assert not timeline.errors
    assert _location(timeline.state.planes[plane.name])[2] == pytest.approx(15.0)


def test_three_points_on_a_line_report_an_error():
    timeline, body = _block()
    timeline.add(cn.PlaneThreePoints(refs=[{"type": "free", "at": [0, 0, 0]}, {"type": "free", "at": [1, 0, 0]},
                                           {"type": "free", "at": [2, 0, 0]}]))
    assert "Geraden" in next(iter(timeline.errors.values()))


def test_three_points_accept_construction_points():
    timeline, _body = _block()
    from wolfcad.core import extras as ex
    names = [_add(timeline, ex.ConstructionPoint(x=x, y=y, z=5.0)).name for x, y in ((0, 0), (9, 0), (0, 9))]
    plane = _add(timeline, cn.PlaneThreePoints(refs=[{"type": "point", "name": name} for name in names]))
    assert _location(timeline.state.planes[plane.name])[2] == pytest.approx(5.0)


def test_plane_through_two_parallel_edges_is_the_diagonal_plane():
    timeline, body = _block()
    plane = _add(timeline, cn.PlaneTwoEdges(refs=[_edge(body, 0, -13, 12), _edge(body, 0, 13, 0)]))
    normal = _normal(timeline.state.planes[plane.name])
    assert normal[0] == pytest.approx(0.0)
    assert abs(normal[1] / normal[2]) == pytest.approx(12 / 26)


def test_skew_edges_report_an_error():
    timeline, body = _block()
    timeline.add(cn.PlaneTwoEdges(refs=[_edge(body, 0, -13, 12), _edge(body, 20, 13, 6)]))
    assert "windschief" in next(iter(timeline.errors.values()))


def test_midplane_between_opposite_faces_and_main_plane():
    timeline, body = _block()
    plane = _add(timeline, cn.MidPlane(refs=[_face(body, 0, 0, 12), _face(body, 0, 0, 0)]))
    assert _location(timeline.state.planes[plane.name])[2] == pytest.approx(6.0)
    timeline_b, body_b = _block()
    plane_b = _add(timeline_b, cn.MidPlane(refs=[_face(body_b, 0, 0, 12), {"type": "plane", "name": "XY"}]))
    assert _location(timeline_b.state.planes[plane_b.name])[2] == pytest.approx(6.0)


def test_tangent_plane_touches_the_cylinder_at_the_click():
    timeline = Timeline()
    timeline.add(solids.Cylinder(diameter=20, height=30, operation="Neuer Körper"))
    body = next(iter(timeline.state.bodies))
    plane = _add(timeline, cn.TangentPlane(refs=[_face(body, 10, 0, 15)]))
    axes = timeline.state.planes[plane.name]
    assert abs(_normal(axes)[0]) == pytest.approx(1.0, abs=1e-6)
    assert _location(axes)[0] == pytest.approx(10.0, abs=1e-6)


def test_plane_at_angle_starts_in_the_neighbouring_face_and_turns_around_the_edge():
    timeline, body = _block()
    plane = _add(timeline, cn.PlaneAtAngle(refs=[_edge(body, 0, -13, 12)]))
    assert _normal(timeline.state.planes[plane.name])[0] == pytest.approx(0.0)
    assert min(abs(_normal(timeline.state.planes[plane.name])[1]),
               abs(_normal(timeline.state.planes[plane.name])[2])) == pytest.approx(0.0, abs=1e-9)
    before = _normal(timeline.state.planes[plane.name])
    plane.angle = 30.0
    timeline.recompute(0)
    after = _normal(timeline.state.planes[plane.name])
    assert sum(a * b for a, b in zip(before, after)) == pytest.approx(math.cos(math.radians(30)))
    assert after[0] == pytest.approx(0.0)       # die Kante liegt längs X und bleibt in der Ebene


def test_axes():
    timeline = Timeline()
    timeline.add(solids.Cylinder(diameter=20, height=30, operation="Neuer Körper"))
    body = next(iter(timeline.state.bodies))
    side = ft.faces_of(timeline.state.bodies[body])
    side_point = next(ft.face_point(face) for face in side if abs(ft.face_point(face)[2] - 15) < 1e-3)
    axis = _add(timeline, cn.AxisThroughCylinder(refs=[_face(body, *side_point)]))
    assert abs(timeline.state.axes[axis.name][1][2]) == pytest.approx(1.0)

    meeting = _add(timeline, cn.AxisTwoPlanes(refs=[{"type": "plane", "name": "XY"}, {"type": "plane", "name": "YZ"}]))
    origin, along = timeline.state.axes[meeting.name]
    assert abs(along[1]) == pytest.approx(1.0) and origin == pytest.approx((0, 0, 0))

    timeline_b, block = _block()
    through = _add(timeline_b, cn.AxisTwoPoints(refs=[_vertex(block, -20, -13, 12), _vertex(block, 20, 13, 0)]))
    assert sum(c * c for c in timeline_b.state.axes[through.name][1]) == pytest.approx(1.0)
    edge = _add(timeline_b, cn.AxisThroughEdge(refs=[_edge(block, 0, -13, 12)]))
    assert abs(timeline_b.state.axes[edge.name][1][0]) == pytest.approx(1.0)


def test_parallel_planes_have_no_axis():
    timeline, body = _block()
    timeline.add(cn.AxisTwoPlanes(refs=[_face(body, 0, 0, 12), {"type": "plane", "name": "XY"}]))
    assert "parallel" in next(iter(timeline.errors.values()))


def test_points():
    timeline, body = _block()
    at = _add(timeline, cn.PointAtVertex(refs=[_vertex(body, 20, 13, 12)]))
    assert timeline.state.points[at.name] == pytest.approx((20, 13, 12))
    cross = _add(timeline, cn.PointTwoEdges(refs=[_edge(body, 0, -13, 12), _edge(body, 20, 0, 12)]))
    assert timeline.state.points[cross.name] == pytest.approx((20, -13, 12), abs=1e-6)
    three = _add(timeline, cn.PointThreePlanes(refs=[_face(body, 0, 0, 12), _face(body, 20, 0, 6), _face(body, 0, 13, 6)]))
    assert timeline.state.points[three.name] == pytest.approx((20, 13, 12), abs=1e-6)
    pierce = _add(timeline, cn.PointEdgeAndPlane(refs=[_edge(body, 20, -13, 6), {"type": "plane", "name": "XY"}]))
    assert timeline.state.points[pierce.name] == pytest.approx((20, -13, 0), abs=1e-6)
    along = _add(timeline, cn.PointAlongPath(refs=[_edge(body, 0, -13, 12)], position=0.25))
    assert timeline.state.points[along.name][1:] == pytest.approx((-13, 12))
    assert abs(timeline.state.points[along.name][0]) == pytest.approx(10.0)


def test_point_at_centre_of_circle_and_sphere():
    timeline = Timeline()
    timeline.add(solids.Cylinder(center_x=5, diameter=20, height=30, operation="Neuer Körper"))
    timeline.add(solids.Sphere(center_x=50, diameter=20, operation="Neuer Körper"))
    cylinder, ball = list(timeline.state.bodies)
    rim = next(ft.edge_point(edge) for edge in ft.unique_edges(timeline.state.bodies[cylinder])
               if abs(ft.edge_point(edge)[2] - 30) < 1e-6)
    centre = _add(timeline, cn.PointAtCentre(refs=[_edge(cylinder, *rim)]))
    assert timeline.state.points[centre.name] == pytest.approx((5, 0, 30), abs=1e-6)
    skin = ft.face_point(ft.faces_of(timeline.state.bodies[ball])[0])
    middle = _add(timeline, cn.PointAtCentre(refs=[_face(ball, *skin)]))
    assert timeline.state.points[middle.name] == pytest.approx((50, 0, 0), abs=1e-6)


def test_all_tools_survive_saving_and_loading():
    timeline, body = _block()
    _add(timeline, cn.PlaneThreePoints(refs=[_vertex(body, -20, -13, 12), _vertex(body, 20, -13, 12),
                                             _vertex(body, 20, 13, 12)], offset=4.0))
    copy = Timeline.from_document(timeline.to_document())
    assert not copy.errors
    plane = next(iter(copy.state.planes.values()))
    assert _location(plane)[2] == pytest.approx(16.0)


def test_tools_are_registered_and_start_at_zero():
    for tool in cn.TOOLS:
        assert ft.FEATURE_CLASSES[tool.KIND] is tool
        fresh = tool()
        for name in ("offset", "angle", "position"):
            assert getattr(fresh, name, 0.0) == 0.0
        assert not [item for item in fresh.parameters() if item.name == "refs"]
