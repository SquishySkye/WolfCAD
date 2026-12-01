# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Konstruktionswerkzeuge nach Fusion-Vorbild: Ebenen, Achsen und Punkte, die aus angeklickten Bezügen entstehen.

Anders als die ältere „Ebene“ mit festgehaltener Lage merken sich diese Schritte ihre Bezüge (`refs`) und bestimmen die
Lage bei jeder Neuberechnung neu – ändert sich früher in der Timeline der Körper, wandert die Ebene mit.

Ein Bezug ist ein JSON-fähiges Wörterbuch, damit er mit dem Entwurf gespeichert werden kann:

    {"type": "vertex", "body": Name, "at": [x, y, z]}   Eckpunkt oder Kreismitte eines Körpers
    {"type": "edge",   "body": Name, "at": [x, y, z]}   Kante (Merkpunkt wie bei Rundungen)
    {"type": "face",   "body": Name, "at": [x, y, z]}   Fläche (Merkpunkt wie bei Rundungen)
    {"type": "plane",  "name": "XY"}                    Hauptebene
    {"type": "base",   "name": Name}                    Konstruktionsebene
    {"type": "point",  "name": Name}                    Konstruktionspunkt
    {"type": "free",   "at": [x, y, z]}                 feste Stelle (z. B. ein Skizzenpunkt)
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.GCPnts import GCPnts_AbscissaPoint
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line, GeomAbs_Plane, GeomAbs_Sphere, GeomAbs_Torus
from OCP.GeomAPI import GeomAPI_ExtremaCurveCurve, GeomAPI_IntCS
from OCP.Geom import Geom_Plane
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec

from . import features as ft
from . import sketch
from .features import BuildState, Feature, FeatureError
from .solids import axis_of_face

Vector = tuple[float, float, float]
# Zwei Richtungen gelten darunter als parallel (Betrag des Kreuzprodukts zweier Einheitsvektoren)
_PARALLEL = 1e-9
# Die Bezüge liegen im Modell (1 µm genügt, damit Rundungsfehler nicht als Abstand zählen)
_TOUCHING = 1e-3


# --- kleine Rechenhelfer ----------------------------------------------------------------------------------------------

def _xyz(point) -> Vector:
    return (float(point.X()), float(point.Y()), float(point.Z()))


def _cross(a: Vector, b: Vector) -> Vector:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot(a: Vector, b: Vector) -> float:
    return sum(x * y for x, y in zip(a, b))


def _unit(a: Vector) -> Vector:
    length = math.sqrt(_dot(a, a))
    if length < 1e-12:
        raise FeatureError("Die Bezüge legen keine Richtung fest")
    return tuple(c / length for c in a)


def _axes_from_frame(frame: list) -> gp_Ax2:
    return gp_Ax2(gp_Pnt(*frame[0:3]), gp_Dir(*frame[3:6]), gp_Dir(*frame[6:9]))


def _frame_of(axes: gp_Ax2) -> list:
    """Lage einer Ebene als neun Zahlen (Ursprung, Normale, x-Richtung) wie bei `sketch.frame_axes`."""
    return [*_xyz(axes.Location()), *_xyz(axes.Direction()), *_xyz(axes.XDirection())]


def _shifted(axes: gp_Ax2, distance: float) -> gp_Ax2:
    """Dieselbe Ebene, um `distance` längs ihrer Normale verschoben."""
    normal = axes.Direction()
    return gp_Ax2(axes.Location().Translated(gp_Vec(normal.XYZ()) * float(distance)), normal, axes.XDirection())


# --- Bezüge auflösen --------------------------------------------------------------------------------------------------

def _shape_of(state: BuildState, ref: dict):
    name = ref.get("body", "")
    shape = state.bodies.get(name, state.surfaces.get(name))
    if shape is None:
        raise ft.missing_body(name) if name else FeatureError("Der Bezug nennt keinen Körper")
    return shape


def _edge(state: BuildState, ref: dict):
    """Die Kante zum Bezug; der Merkpunkt läuft über `find_by_points` mit, wenn sich der Körper früher ändert."""
    found = ft.find_by_points(ft.unique_edges(_shape_of(state, ref)), ft.edge_point, [ref["at"]], "Kante")
    return TopoDS.Edge(found[0])


def _face(state: BuildState, ref: dict):
    found = ft.find_by_points(ft.faces_of(_shape_of(state, ref)), ft.face_point, [ref["at"]], "Fläche")
    return TopoDS.Face(found[0])


def resolve_point(state: BuildState, ref: dict) -> Vector:
    """Raumpunkt eines Punktbezugs. Eckpunkte folgen dem Körper: gewählt wird der nächstgelegene Punkt (Ecke oder
    Kreismitte), die gemerkte Stelle wird nachgeführt."""
    kind = ref.get("type")
    if kind == "free":
        return tuple(float(c) for c in ref["at"])
    if kind == "point":
        if ref["name"] not in state.points:
            raise FeatureError(f"Konstruktionspunkt '{ref['name']}' ist nicht (mehr) vorhanden")
        return tuple(float(c) for c in state.points[ref["name"]])
    if kind == "vertex":
        shape = _shape_of(state, ref)
        candidates = [_xyz(BRep_Tool.Pnt_s(TopoDS.Vertex(v))) for v in ft.unique_vertices(shape)]
        candidates += [tuple(float(c) for c in centre) for centre, _radius, _axis in ft.circle_centers(shape)]
        if not candidates:
            raise FeatureError(f"Körper '{ref.get('body')}' hat keine Eckpunkte mehr")
        nearest = min(candidates, key=lambda point: math.dist(point, ref["at"]))
        ref["at"] = list(nearest)
        return nearest
    raise FeatureError(f"Bezug der Art '{kind}' ist kein Punkt")


def resolve_plane(state: BuildState, ref: dict) -> gp_Ax2:
    """Lage eines Ebenenbezugs: Hauptebene, Konstruktionsebene oder ebene Körperfläche."""
    kind = ref.get("type")
    if kind == "plane":
        return ft._plane_axes(ref["name"], 0.0)
    if kind == "base":
        if ref["name"] not in state.planes:
            raise FeatureError(f"Konstruktionsebene '{ref['name']}' ist nicht (mehr) vorhanden")
        return state.planes[ref["name"]]
    if kind == "face":
        frame = sketch.face_frame(_face(state, ref))
        if frame is None:
            raise FeatureError("Hier wird eine ebene Fläche gebraucht")
        return _axes_from_frame(frame)
    raise FeatureError(f"Bezug der Art '{kind}' ist keine Ebene")


def _straight(edge) -> tuple[Vector, Vector]:
    """Anfangspunkt und Richtung einer geraden Kante; sonst eine verständliche Fehlermeldung."""
    curve = BRepAdaptor_Curve(edge)
    if curve.GetType() != GeomAbs_Line:
        raise FeatureError("Hier wird eine gerade Kante gebraucht")
    line = curve.Line()
    return _xyz(line.Location()), _xyz(line.Direction())


class _Datum(Feature):
    """Gemeinsamer Teil aller Schritte mit Bezügen. Die Bezüge stehen nicht im Eigenschaftenfeld: gewählt wird im
    Modell, Zahlen wie Abstand und Winkel bleiben dort einstellbar."""

    SLOTS: tuple = ()

    def parameters(self) -> list:
        return [item for item in super().parameters() if item.name != "refs"]

    def _refs(self) -> list:
        """Die Bezüge, sofern vollständig (beim Anlegen stellt die Oberfläche das sicher, alte Dateien evtl. nicht)."""
        if len(self.refs) != len(self.SLOTS):
            raise FeatureError(f"{self.KIND}: Es fehlen Bezüge (nötig sind {len(self.SLOTS)})")
        return self.refs


# --- Ebenen -----------------------------------------------------------------------------------------------------------

class _Plane(_Datum):
    """Ebene aus Bezügen. `base_axes` liefert die Lage ohne Versatz – der Griff in der Ansicht setzt dort an."""

    def base_axes(self, state: BuildState) -> gp_Ax2:
        raise NotImplementedError

    def apply(self, state: BuildState) -> None:
        state.planes[self.name] = _shifted(self.base_axes(state), getattr(self, "offset", 0.0))


@dataclass
class PlaneThreePoints(_Plane):
    """Ebene durch drei Punkte (Fusion: Plane Through Three Points). Punkte dürfen Körperecken, Kreismitten,
    Konstruktionspunkte oder Skizzenpunkte sein."""

    refs: list = field(default_factory=list)
    offset: float = 0.0

    KIND = "Ebene durch 3 Punkte"
    SLOTS = ("point", "point", "point")

    def base_axes(self, state: BuildState) -> gp_Ax2:
        frame = sketch.points_frame(*[resolve_point(state, ref) for ref in self._refs()])
        if frame is None:
            raise FeatureError("Die drei Punkte liegen auf einer Geraden")
        return _axes_from_frame(frame)


@dataclass
class PlaneTwoEdges(_Plane):
    """Ebene durch zwei gerade Kanten (Fusion: Plane Through Two Edges); die Kanten müssen in einer Ebene liegen."""

    refs: list = field(default_factory=list)
    offset: float = 0.0

    KIND = "Ebene durch 2 Kanten"
    SLOTS = ("edge", "edge")

    def base_axes(self, state: BuildState) -> gp_Ax2:
        first, second = [_edge(state, ref) for ref in self._refs()]
        (start_a, along_a), (start_b, along_b) = _straight(first), _straight(second)
        between = tuple(b - a for a, b in zip(start_a, start_b))
        normal = _cross(along_a, along_b)
        if _dot(normal, normal) < _PARALLEL:
            # parallele Kanten: Sie spannen die Ebene über ihren Abstand auf
            normal = _cross(along_a, between)
            if _dot(normal, normal) < _PARALLEL:
                raise FeatureError("Die beiden Kanten liegen auf einer Linie")
        elif abs(_dot(_unit(normal), between)) > _TOUCHING:
            raise FeatureError("Die beiden Kanten liegen nicht in einer Ebene (sie sind windschief)")
        return gp_Ax2(gp_Pnt(*start_a), gp_Dir(*_unit(normal)), gp_Dir(*along_a))


@dataclass
class MidPlane(_Plane):
    """Mittelebene (Fusion: Midplane) zwischen zwei Ebenen oder ebenen Flächen; bei schrägen Bezügen die
    winkelhalbierende Ebene."""

    refs: list = field(default_factory=list)
    offset: float = 0.0

    KIND = "Mittelebene"
    SLOTS = ("plane", "plane")

    def base_axes(self, state: BuildState) -> gp_Ax2:
        first, second = [_frame_of(resolve_plane(state, ref)) for ref in self._refs()]
        return _axes_from_frame(sketch.midplane_frame(first, second))


@dataclass
class TangentPlane(_Plane):
    """Tangentialebene (Fusion: Tangent Plane / Plane Tangent to Face at Point): berührt eine gekrümmte Fläche an der
    angeklickten Stelle; der Winkel kippt sie von dort aus um ihre eigene x-Achse."""

    refs: list = field(default_factory=list)
    angle: float = 0.0
    offset: float = 0.0

    KIND = "Tangentialebene"
    SLOTS = ("spot",)

    def base_axes(self, state: BuildState) -> gp_Ax2:
        from .extras import face_normal_at
        ref = self._refs()[0]
        face = ft.nearest_face(_shape_of(state, ref), ref["at"])
        if face is None:
            raise FeatureError("An dieser Stelle liegt keine Fläche mehr")
        found = face_normal_at(face, ref["at"])
        axes = gp_Ax2(gp_Pnt(*found[:3]), gp_Dir(*found[3:]))
        if self.angle:
            turn = gp_Trsf()
            turn.SetRotation(gp_Ax1(axes.Location(), axes.XDirection()), math.radians(self.angle))
            axes = axes.Transformed(turn)
        return axes


@dataclass
class PlaneAtAngle(_Plane):
    """Ebene im Winkel (Fusion: Plane at Angle): enthält eine gerade Kante und ist um sie gedreht. Bei 0° liegt sie in
    der angrenzenden ebenen Fläche der Kante, sonst in der Hauptebene, die der Kante am besten entspricht."""

    refs: list = field(default_factory=list)
    angle: float = 0.0

    KIND = "Ebene im Winkel"
    SLOTS = ("edge",)

    def hinge(self, state: BuildState) -> tuple[Vector, Vector]:
        """Punkt und Richtung der Kante, um die sich die Ebene dreht (auch für den Winkelgriff)."""
        return _straight(_edge(state, self._refs()[0]))

    def _start_normal(self, state: BuildState, start: Vector, along: Vector) -> Vector:
        ref = self.refs[0]
        for face in ft.faces_of(_shape_of(state, ref)):
            surface = BRepAdaptor_Surface(TopoDS.Face(face))
            if surface.GetType() != GeomAbs_Plane:
                continue
            frame = sketch.face_frame(TopoDS.Face(face))
            if frame is None:
                continue
            normal = tuple(frame[3:6])
            offset = tuple(a - b for a, b in zip(ref["at"], frame[0:3]))
            if abs(_dot(normal, along)) < _TOUCHING and abs(_dot(normal, offset)) < _TOUCHING:
                return normal       # diese Fläche enthält die Kante
        # gekrümmte Nachbarflächen: senkrecht zur Kante die Richtung wählen, die am ehesten nach oben zeigt
        helper = (0.0, 0.0, 1.0) if abs(along[2]) < 0.9 else (0.0, 1.0, 0.0)
        return _unit(_cross(_cross(along, helper), along))

    def base_axes(self, state: BuildState) -> gp_Ax2:
        start, along = self.hinge(state)
        axes = gp_Ax2(gp_Pnt(*start), gp_Dir(*self._start_normal(state, start, along)), gp_Dir(*along))
        if self.angle:
            turn = gp_Trsf()
            turn.SetRotation(gp_Ax1(gp_Pnt(*start), gp_Dir(*along)), math.radians(self.angle))
            axes = axes.Transformed(turn)
        return axes


# --- Achsen -----------------------------------------------------------------------------------------------------------

@dataclass
class AxisThroughCylinder(_Datum):
    """Achse durch Zylinder, Kegel oder Bohrung (Fusion: Axis Through Cylinder/Cone/Torus)."""

    refs: list = field(default_factory=list)

    KIND = "Achse durch Zylinder"
    SLOTS = ("face",)

    def apply(self, state: BuildState) -> None:
        points = axis_of_face(_face(state, self._refs()[0]))
        if points is None:
            raise FeatureError("Hier wird eine zylindrische oder kegelige Fläche gebraucht")
        start, end = points
        state.axes[self.name] = (tuple(start), _unit(tuple(b - a for a, b in zip(start, end))))


@dataclass
class AxisTwoPlanes(_Datum):
    """Achse durch zwei Ebenen (Fusion: Axis Through Two Planes): ihre Schnittgerade."""

    refs: list = field(default_factory=list)

    KIND = "Achse durch 2 Ebenen"
    SLOTS = ("plane", "plane")

    def apply(self, state: BuildState) -> None:
        first, second = [resolve_plane(state, ref) for ref in self._refs()]
        normal_a, normal_b = _xyz(first.Direction()), _xyz(second.Direction())
        along = _cross(normal_a, normal_b)
        if _dot(along, along) < _PARALLEL:
            raise FeatureError("Die beiden Ebenen sind parallel und schneiden sich nicht")
        # Den Punkt der Schnittgeraden bestimmen: Lösung der beiden Ebenengleichungen, die dem Ursprung am nächsten ist
        d_a, d_b = _dot(normal_a, _xyz(first.Location())), _dot(normal_b, _xyz(second.Location()))
        squared = _dot(along, along)
        part_a, part_b = _cross(normal_b, along), _cross(along, normal_a)
        point = tuple((d_a * a + d_b * b) / squared for a, b in zip(part_a, part_b))
        state.axes[self.name] = (point, _unit(along))


@dataclass
class AxisTwoPoints(_Datum):
    """Achse durch zwei Punkte (Fusion: Axis Through Two Points)."""

    refs: list = field(default_factory=list)

    KIND = "Achse durch 2 Punkte"
    SLOTS = ("point", "point")

    def apply(self, state: BuildState) -> None:
        start, end = [resolve_point(state, ref) for ref in self._refs()]
        if math.dist(start, end) < 1e-9:
            raise FeatureError("Die beiden Punkte fallen zusammen")
        state.axes[self.name] = (start, _unit(tuple(b - a for a, b in zip(start, end))))


@dataclass
class AxisThroughEdge(_Datum):
    """Achse durch eine gerade Kante (Fusion: Axis Through Edge)."""

    refs: list = field(default_factory=list)

    KIND = "Achse durch Kante"
    SLOTS = ("edge",)

    def apply(self, state: BuildState) -> None:
        state.axes[self.name] = _straight(_edge(state, self._refs()[0]))


# --- Punkte -----------------------------------------------------------------------------------------------------------

@dataclass
class PointAtVertex(_Datum):
    """Punkt an einem Eckpunkt (Fusion: Point at Vertex), folgt dem Körper bei späteren Änderungen."""

    refs: list = field(default_factory=list)

    KIND = "Punkt am Eckpunkt"
    SLOTS = ("point",)

    def apply(self, state: BuildState) -> None:
        state.points[self.name] = resolve_point(state, self._refs()[0])


@dataclass
class PointTwoEdges(_Datum):
    """Punkt im Schnitt zweier Kanten (Fusion: Point Through Two Edges); die Kanten zählen als unbegrenzt verlängert,
    wenn sie gerade sind."""

    refs: list = field(default_factory=list)

    KIND = "Punkt durch 2 Kanten"
    SLOTS = ("edge", "edge")

    def apply(self, state: BuildState) -> None:
        first, second = [BRepAdaptor_Curve(_edge(state, ref)) for ref in self._refs()]
        low_a, high_a, low_b, high_b = (first.FirstParameter(), first.LastParameter(),
                                        second.FirstParameter(), second.LastParameter())
        # Gerade Kanten dürfen sich auch erst in der Verlängerung treffen (wie bei Fusion)
        reach = 1e5
        if first.GetType() == GeomAbs_Line:
            low_a, high_a = -reach, reach
        if second.GetType() == GeomAbs_Line:
            low_b, high_b = -reach, reach
        curve_a = first.Curve().Curve()
        curve_b = second.Curve().Curve()
        solver = GeomAPI_ExtremaCurveCurve(curve_a, curve_b, low_a, high_a, low_b, high_b)
        if solver.NbExtrema() == 0 or solver.LowerDistance() > _TOUCHING:
            raise FeatureError("Die beiden Kanten schneiden sich nicht")
        point_a, point_b = gp_Pnt(), gp_Pnt()
        solver.NearestPoints(point_a, point_b)
        moved = first.Trsf()
        state.points[self.name] = _xyz(point_a.Transformed(moved))


@dataclass
class PointThreePlanes(_Datum):
    """Punkt im Schnitt dreier Ebenen (Fusion: Point Through Three Planes)."""

    refs: list = field(default_factory=list)

    KIND = "Punkt durch 3 Ebenen"
    SLOTS = ("plane", "plane", "plane")

    def apply(self, state: BuildState) -> None:
        planes = [resolve_plane(state, ref) for ref in self._refs()]
        n_a, n_b, n_c = [_xyz(plane.Direction()) for plane in planes]
        d_a, d_b, d_c = [_dot(_xyz(plane.Direction()), _xyz(plane.Location())) for plane in planes]
        # Cramersche Regel in Vektorform: Nenner ist das Spatprodukt der drei Normalen
        volume = _dot(n_a, _cross(n_b, n_c))
        if abs(volume) < 1e-9:
            raise FeatureError("Die drei Ebenen schneiden sich nicht in genau einem Punkt")
        parts = [_cross(n_b, n_c), _cross(n_c, n_a), _cross(n_a, n_b)]
        state.points[self.name] = tuple((d_a * parts[0][i] + d_b * parts[1][i] + d_c * parts[2][i]) / volume
                                        for i in range(3))


@dataclass
class PointAtCentre(_Datum):
    """Punkt in der Mitte eines Kreises, einer Kugel oder eines Torus (Fusion: Point at Center of Circle/Sphere/Torus).
    Bezug ist eine Kreiskante oder eine Kugel-/Torusfläche."""

    refs: list = field(default_factory=list)

    KIND = "Punkt in der Mitte"
    SLOTS = ("round",)

    def apply(self, state: BuildState) -> None:
        ref = self._refs()[0]
        if ref.get("type") == "edge":
            curve = BRepAdaptor_Curve(_edge(state, ref))
            if curve.GetType() != GeomAbs_Circle:
                raise FeatureError("Hier wird eine Kreiskante gebraucht")
            state.points[self.name] = _xyz(curve.Circle().Location())
            return
        surface = BRepAdaptor_Surface(_face(state, ref))
        if surface.GetType() == GeomAbs_Sphere:
            state.points[self.name] = _xyz(surface.Sphere().Location())
        elif surface.GetType() == GeomAbs_Torus:
            state.points[self.name] = _xyz(surface.Torus().Location())
        else:
            raise FeatureError("Hier wird eine Kugel- oder Torusfläche gebraucht")


@dataclass
class PointEdgeAndPlane(_Datum):
    """Punkt, an dem eine Kante eine Ebene durchstößt (Fusion: Point at Edge and Plane). Gerade Kanten zählen als
    verlängert."""

    refs: list = field(default_factory=list)

    KIND = "Punkt Kante und Ebene"
    SLOTS = ("edge", "plane")

    def apply(self, state: BuildState) -> None:
        edge_ref, plane_ref = self._refs()
        edge = _edge(state, edge_ref)
        axes = resolve_plane(state, plane_ref)
        curve = BRepAdaptor_Curve(edge)
        normal, origin = _xyz(axes.Direction()), _xyz(axes.Location())
        if curve.GetType() == GeomAbs_Line:
            start, along = _straight(edge)
            slope = _dot(normal, along)
            if abs(slope) < 1e-9:
                raise FeatureError("Die Kante verläuft parallel zur Ebene")
            distance = _dot(normal, tuple(o - s for o, s in zip(origin, start))) / slope
            state.points[self.name] = tuple(s + a * distance for s, a in zip(start, along))
            return
        solver = GeomAPI_IntCS(curve.Curve().Curve(), Geom_Plane(gp_Pnt(*origin), gp_Dir(*normal)))
        moved = curve.Trsf()
        points = [solver.Point(index + 1).Transformed(moved) for index in range(solver.NbPoints())] \
            if solver.IsDone() else []
        if not points:
            raise FeatureError("Die Kante durchstößt diese Ebene nicht")
        # mehrere Durchstoßpunkte: der an der angeklickten Stelle
        state.points[self.name] = _xyz(min(points, key=lambda p: math.dist(_xyz(p), edge_ref["at"])))


@dataclass
class PointAlongPath(_Datum):
    """Punkt auf einer Kante an einer Stelle zwischen Anfang (0) und Ende (1) ihrer Länge (Fusion: Point Along Path)."""

    refs: list = field(default_factory=list)
    position: float = 0.0

    KIND = "Punkt entlang Pfad"
    SLOTS = ("edge",)

    def apply(self, state: BuildState) -> None:
        if not 0.0 <= self.position <= 1.0:
            raise FeatureError("Die Stelle muss zwischen 0 (Anfang) und 1 (Ende) liegen")
        curve = BRepAdaptor_Curve(_edge(state, self._refs()[0]))
        length = GCPnts_AbscissaPoint.Length_s(curve)
        found = GCPnts_AbscissaPoint(curve, length * self.position, curve.FirstParameter())
        if not found.IsDone():
            raise FeatureError("Auf dieser Kante lässt sich die Stelle nicht bestimmen")
        state.points[self.name] = _xyz(curve.Value(found.Parameter()))


TOOLS = (PlaneThreePoints, PlaneTwoEdges, PlaneAtAngle, TangentPlane, MidPlane, AxisThroughCylinder, AxisTwoPlanes,
         AxisTwoPoints, AxisThroughEdge, PointAtVertex, PointTwoEdges, PointThreePlanes, PointAtCentre,
         PointEdgeAndPlane, PointAlongPath)

for _feature_class in TOOLS:
    ft.FEATURE_CLASSES[_feature_class.KIND] = _feature_class
