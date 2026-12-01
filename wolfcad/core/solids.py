# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Eigene Volumen-Werkzeuge nach dem Vorbild von Fusion 360: Grundkörper, Drehen,
Verschieben, Kombinieren, Spiegeln und Schale.

Alle Längen sind Millimeter, Winkel Grad. Körper werden über ihren Namen gewählt;
"Alle" steht für alle veränderbaren Körper.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

from OCP.Bnd import Bnd_Box
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.BRepOffset import BRepOffset_MakeOffset, BRepOffset_Skin
from OCP.GeomAbs import GeomAbs_Intersection
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_GTransform, BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeSolid,
    BRepBuilderAPI_MakeWire,
    BRepBuilderAPI_RightCorner, BRepBuilderAPI_Transform,
)
from OCP.BRepLib import BRepLib
from OCP.Geom import Geom_CylindricalSurface
from OCP.Geom2d import Geom2d_Line
from OCP.BRepGProp import BRepGProp
from OCP.BRepOffsetAPI import (
    BRepOffsetAPI_DraftAngle, BRepOffsetAPI_MakeOffsetShape, BRepOffsetAPI_MakePipeShell,
    BRepOffsetAPI_MakeThickSolid,
    BRepOffsetAPI_ThruSections,
)
from OCP.BRepTools import BRepTools, BRepTools_WireExplorer
from OCP.BRepPrimAPI import (
    BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakeHalfSpace,
    BRepPrimAPI_MakePrism,
    BRepPrimAPI_MakeRevol, BRepPrimAPI_MakeSphere,
)
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Line, GeomAbs_Plane
from OCP.GProp import GProp_GProps
from OCP.gp import gp_Ax1, gp_Ax2, gp_Ax3, gp_Dir, gp_Dir2d, gp_GTrsf, gp_Pln, gp_Pnt, gp_Pnt2d, gp_Trsf, gp_Vec, gp_XYZ
from OCP.TopAbs import (
    TopAbs_EDGE, TopAbs_FACE, TopAbs_IN, TopAbs_REVERSED, TopAbs_SHELL, TopAbs_SOLID, TopAbs_WIRE,
)
from OCP.TopoDS import TopoDS, TopoDS_Compound, TopoDS_Iterator, TopoDS_Shape
from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.TopExp import TopExp_Explorer
from OCP.collections import List_TopoDS_Shape

from . import exchange
from . import features as ft
from . import guard
from . import sketch
from .features import ALL_BODIES, OPERATIONS, BuildState, Feature, FeatureError

AXES = {"X": (1, 0, 0), "Y": (0, 1, 0), "Z": (0, 0, 1)}
REVOLVE_AXES = ("X-Achse der Skizze", "Y-Achse der Skizze")
NO_SKETCH = "(keine)"       # Auswahl für eine nicht benutzte, wahlfreie Skizze
COMBINE_OPERATIONS = ("Vereinigen", "Ausschneiden", "Schnittmenge")
# Drehpunkt beim Verschieben (Drehen und Skalieren); „Gesetzter Punkt“ steht in MoveBody.pivot_point (Runde 117)
MOVE_PIVOTS = ("Körpermitte", "Ursprung", "Gesetzter Punkt")
_PATTERN_LIMIT = 500    # größte Zahl von Exemplaren eines Musters
# Offene Seite einer Schale: Bezeichnung -> Richtung, in der die entfernte Fläche liegt
OPENINGS = {
    "Oben (+Z)": (0, 0, 1), "Unten (−Z)": (0, 0, -1), "Rechts (+X)": (1, 0, 0),
    "Links (−X)": (-1, 0, 0), "Hinten (+Y)": (0, 1, 0), "Vorne (−Y)": (0, -1, 0),
}


def _in_plane(axes: gp_Ax2, x: float, y: float) -> gp_Pnt:
    """Punkt mit den Ebenenkoordinaten (x, y) im Raum."""
    point = (gp_Vec(axes.Location().XYZ()) + gp_Vec(axes.XDirection().XYZ()) * x
             + gp_Vec(axes.YDirection().XYZ()) * y)
    return gp_Pnt(point.XYZ())


@dataclass
class Box(Feature):
    """Quader auf einer Ebene, mittig um (center_x, center_y)."""

    plane: str = "XY"
    offset: float = 0.0
    center_x: float = 0.0
    center_y: float = 0.0
    length: float = 40.0
    width: float = 20.0
    height: float = 10.0
    operation: str = OPERATIONS[0]
    frame: list = field(default_factory=list)   # Lage der Körperfläche, auf der er aufgezogen wurde (statt Hauptebene)
    base: str = ft.NO_BASE      # Konstruktionsebene, auf der er steht – er wandert mit, wenn sie sich ändert

    KIND = "Quader"

    def axes(self, state: BuildState) -> gp_Ax2:
        """Die Ebene, auf der der Quader steht: Hauptebene, gemerkte Körperfläche oder Konstruktionsebene."""
        return sketch.placed_axes(state, self.plane, self.offset, self.frame, self.base)

    def apply(self, state: BuildState) -> None:
        if self.length <= 0 or self.width <= 0 or abs(self.height) < 1e-9:
            raise FeatureError("Länge und Breite müssen größer als 0 sein, die Höhe ungleich 0")
        axes = self.axes(state)
        corner = _in_plane(axes, self.center_x - self.length / 2, self.center_y - self.width / 2)
        if self.height < 0:     # negative Höhe: der Quader wächst unter die Ebene
            corner = corner.Translated(gp_Vec(axes.Direction().XYZ()) * self.height)
        frame = gp_Ax2(corner, axes.Direction(), axes.XDirection())
        solid = BRepPrimAPI_MakeBox(frame, self.length, self.width, abs(self.height)).Shape()
        ft._combine(state, solid, self.operation)


@dataclass
class Cylinder(Feature):
    """Zylinder, dessen Grundkreis auf einer Ebene liegt."""

    plane: str = "XY"
    offset: float = 0.0
    center_x: float = 0.0
    center_y: float = 0.0
    diameter: float = 20.0
    height: float = 10.0
    operation: str = OPERATIONS[0]
    frame: list = field(default_factory=list)   # Lage der Körperfläche, auf der er aufgezogen wurde (statt Hauptebene)
    base: str = ft.NO_BASE      # Konstruktionsebene, auf der er steht – er wandert mit, wenn sie sich ändert

    KIND = "Zylinder"

    def axes(self, state: BuildState) -> gp_Ax2:
        """Die Ebene, auf der der Zylinder steht: Hauptebene, gemerkte Körperfläche oder Konstruktionsebene."""
        return sketch.placed_axes(state, self.plane, self.offset, self.frame, self.base)

    def apply(self, state: BuildState) -> None:
        if self.diameter <= 0 or abs(self.height) < 1e-9:
            raise FeatureError("Der Durchmesser muss größer als 0 sein, die Höhe ungleich 0")
        axes = self.axes(state)
        direction = axes.Direction() if self.height > 0 else axes.Direction().Reversed()
        frame = gp_Ax2(_in_plane(axes, self.center_x, self.center_y), direction)
        solid = BRepPrimAPI_MakeCylinder(frame, self.diameter / 2, abs(self.height)).Shape()
        ft._combine(state, solid, self.operation)


@dataclass
class Sphere(Feature):
    """Kugel um einen Mittelpunkt im Raum."""

    center_x: float = 0.0
    center_y: float = 0.0
    center_z: float = 0.0
    diameter: float = 20.0
    operation: str = OPERATIONS[0]
    # Konstruktionsebene, auf der die Kugel sitzt: der Mittelpunkt zählt dann in den Richtungen der Ebene
    # (x, y in der Ebene, z längs ihrer Normale) und wandert mit ihr
    base: str = ft.NO_BASE

    KIND = "Kugel"

    def centre(self, state: BuildState) -> gp_Pnt:
        """Der Mittelpunkt im Raum – frei oder bezogen auf die Konstruktionsebene `base`."""
        if self.base in ("", ft.NO_BASE):
            return gp_Pnt(self.center_x, self.center_y, self.center_z)
        axes = sketch.placed_axes(state, "XY", 0.0, [], self.base)
        return _in_plane(axes, self.center_x, self.center_y).Translated(gp_Vec(axes.Direction().XYZ()) * self.center_z)

    def apply(self, state: BuildState) -> None:
        if self.diameter <= 0:
            raise FeatureError("Der Durchmesser muss größer als 0 sein")
        centre = self.centre(state)
        solid = BRepPrimAPI_MakeSphere(centre, self.diameter / 2).Shape()
        ft._combine(state, solid, self.operation)


@dataclass
class Revolve(Feature):
    """Dreht das Profil einer Skizze um eine Achse der Skizzenebene."""

    sketch: str = ""
    axis: str = REVOLVE_AXES[1]
    angle: float = 360.0
    operation: str = OPERATIONS[0]
    regions: str = ft.PROFILE_MODES[0]
    region_points: list = field(default_factory=list)   # je gewähltem Bereich ein Punkt in seinem Inneren
    extent: str = "Eine Seite"      # wie Fusion: eine Seite, symmetrisch oder zwei Seiten (REVOLVE_EXTENTS)
    angle2: float = 90.0            # Winkel der zweiten Seite (nur „Zwei Seiten“)

    KIND = "Drehen"

    def apply(self, state: BuildState) -> None:
        if self.sketch not in state.profiles or self.sketch not in state.frames:
            raise FeatureError(f"Skizze '{self.sketch}' ist nicht (mehr) vorhanden")
        if not 0 < abs(self.angle) <= 360:
            raise FeatureError("Der Winkel muss zwischen 0 und 360 Grad liegen")
        frame = state.frames[self.sketch]
        if self.axis in state.axes:
            # um eine Konstruktionsachse (z. B. eine Körperkante oder die Achse einer Bohrung)
            point, direction = state.axes[self.axis]
            around = gp_Ax1(gp_Pnt(*point), gp_Dir(*direction))
        elif self.axis in REVOLVE_AXES:
            direction = frame.XDirection() if self.axis == REVOLVE_AXES[0] else frame.YDirection()
            around = gp_Ax1(frame.Location(), direction)
        else:
            raise FeatureError(f"Achse '{self.axis}' ist nicht (mehr) vorhanden")
        if self.extent not in REVOLVE_EXTENTS:
            raise FeatureError(f"Unbekannte Richtung '{self.extent}'")
        profile = ft.profile_of(state, self.sketch, self.regions, self.region_points)
        total, back = self.angle, 0.0
        if self.extent == REVOLVE_EXTENTS[1]:
            back = self.angle / 2                   # symmetrisch: zur Hälfte auf jede Seite
        elif self.extent == REVOLVE_EXTENTS[2]:
            if not 0 < abs(self.angle2) <= 360 or abs(self.angle) + abs(self.angle2) > 360 + 1e-9:
                raise FeatureError("Beide Winkel zusammen dürfen höchstens 360 Grad sein")
            back, total = abs(self.angle2), abs(self.angle) + abs(self.angle2)
        if back:
            # Profil um den rückwärtigen Winkel zurückdrehen, dann in einem Zug über den ganzen Winkel drehen
            turn = gp_Trsf()
            turn.SetRotation(around, -math.radians(back))
            profile = BRepBuilderAPI_Transform(profile, turn, True).Shape()
        maker = BRepPrimAPI_MakeRevol(profile, around, math.radians(total))
        try:
            solid = maker.Shape()
        except Exception as error:
            raise FeatureError("Das Profil darf die Drehachse nicht schneiden") from error
        if not TopExp_Explorer(solid, TopAbs_SOLID).More():
            raise FeatureError("Beim Drehen entstand kein Volumen (Profil liegt auf der Achse?)")
        ft._combine(state, solid, self.operation)


def _outline(state: BuildState, sketch_name: str):
    """Äußerer Umriss des (ersten) Profilbereichs einer Skizze als geschlossener Draht."""
    if sketch_name not in state.profiles:
        raise FeatureError(f"Skizze '{sketch_name}' fehlt oder hat kein geschlossenes Profil")
    faces = ft.faces_of(ft.profile_of(state, sketch_name, ft.PROFILE_MODES[0]))
    if not faces:
        raise FeatureError(f"Skizze '{sketch_name}' hat kein geschlossenes Profil")
    return BRepTools.OuterWire_s(faces[0])


def _inner_wires(state: BuildState, sketch_name: str) -> list:
    """Die Löcher des (ersten) Profilbereichs einer Skizze als geschlossene Drähte."""
    face = ft.faces_of(ft.profile_of(state, sketch_name, ft.PROFILE_MODES[0]))[0]
    outer = BRepTools.OuterWire_s(face)
    wires = []
    explorer = TopExp_Explorer(face, TopAbs_WIRE)
    while explorer.More():
        if not explorer.Current().IsSame(outer):
            wires.append(TopoDS.Wire(explorer.Current()))
        explorer.Next()
    return wires


def _path_wire(state: BuildState, sketch_name: str):
    """Die Kurven einer Skizze als ein zusammenhängender Draht (Pfad für Sweep)."""
    if sketch_name in state.curves:
        source = state.curves[sketch_name]
    elif sketch_name in state.profiles:
        return _outline(state, sketch_name)     # Rechteck-/Kreisskizze: ihr Umriss ist der Pfad
    else:
        raise FeatureError(f"Pfadskizze '{sketch_name}' ist nicht (mehr) vorhanden")
    edges = List_TopoDS_Shape()
    explorer = TopExp_Explorer(source, TopAbs_EDGE)
    while explorer.More():
        edges.Append(explorer.Current())
        explorer.Next()
    maker = BRepBuilderAPI_MakeWire()
    maker.Add(edges)
    if not maker.IsDone():
        raise FeatureError("Der Pfad muss ein zusammenhängender Linienzug ohne Verzweigung sein")
    return maker.Wire()


SWEEP_PLACEMENTS = ("Wie gezeichnet", "An den Pfadanfang setzen")
# Führungsschiene wie in Fusion („Pfad + Führungsschiene“): das Profil wächst/schrumpft so, dass es die Schiene
# berührt, oder es wird nur nach ihr ausgerichtet (gedreht), behält aber seine Größe
GUIDE_MODES = ("Skalieren", "Nur ausrichten")


def _to_path_start(profile, normal: tuple, spine) -> gp_Trsf:
    """Bewegung, die ein Profil mittig an den Anfang des Pfads setzt und quer zu seiner Richtung dreht."""
    properties = GProp_GProps()
    BRepGProp.LinearProperties_s(profile, properties)
    centre = properties.CentreOfMass()
    walker = BRepTools_WireExplorer(TopoDS.Wire(spine))
    curve = BRepAdaptor_Curve(walker.Current())
    reversed_edge = walker.Current().Orientation() == TopAbs_REVERSED
    start, tangent = gp_Pnt(), gp_Vec()
    curve.D1(curve.LastParameter() if reversed_edge else curve.FirstParameter(), start, tangent)
    if reversed_edge:
        tangent.Reverse()
    if tangent.Magnitude() < 1e-12:
        raise FeatureError("Die Richtung des Pfads an seinem Anfang ließ sich nicht bestimmen")
    move = gp_Trsf()
    facing = gp_Vec(*normal)
    axis = facing.Crossed(tangent)
    if axis.Magnitude() > 1e-9:
        # um den Profilmittelpunkt drehen, bis die Profilnormale längs des Pfads zeigt
        move.SetRotation(gp_Ax1(centre, gp_Dir(axis)), facing.Angle(tangent))
    shift = gp_Trsf()
    shift.SetTranslation(gp_Vec(centre, start))
    return shift.Multiplied(move)


def face_middle(face) -> tuple[tuple, tuple]:
    """Ein Punkt mitten auf einer (auch gekrümmten) Fläche und dort die Normale nach außen."""
    surface = BRepAdaptor_Surface(face)
    u = (surface.FirstUParameter() + surface.LastUParameter()) / 2
    v = (surface.FirstVParameter() + surface.LastVParameter()) / 2
    point, along_u, along_v = gp_Pnt(), gp_Vec(), gp_Vec()
    surface.D1(u, v, point, along_u, along_v)
    normal = along_u.Crossed(along_v)
    if normal.Magnitude() < 1e-12:
        raise FeatureError("An dieser Fläche ließ sich keine Richtung bestimmen")
    normal.Normalize()
    if face.Orientation() == TopAbs_REVERSED:
        normal.Reverse()
    return (point.X(), point.Y(), point.Z()), (normal.X(), normal.Y(), normal.Z())


@dataclass
class ConstructionAxis(Feature):
    """Konstruktionsachse: eine Gerade durch zwei Punkte (z. B. eine Körperkante oder die Achse einer Bohrung).

    Sie erzeugt keine Geometrie; Drehen und Kreismuster können sich um sie drehen.
    """

    start: list = field(default_factory=lambda: [0.0, 0.0, 0.0])
    end: list = field(default_factory=lambda: [0.0, 0.0, 10.0])

    KIND = "Achse"

    def apply(self, state: BuildState) -> None:
        direction = [b - a for a, b in zip(self.start, self.end)]
        length = math.sqrt(sum(c * c for c in direction))
        if length < 1e-9:
            raise FeatureError("Die beiden Punkte der Achse fallen zusammen")
        state.axes[self.name] = (tuple(float(c) for c in self.start), tuple(c / length for c in direction))


def axis_of_face(face) -> tuple[list, list] | None:
    """Achse einer zylindrischen oder kegeligen Fläche als zwei Punkte (über ihre Länge); None bei anderen Flächen."""
    surface = BRepAdaptor_Surface(face)
    kind = surface.GetType()
    if kind == GeomAbs_Cylinder:
        axis = surface.Cylinder().Axis()
    elif kind == GeomAbs_Cone:
        axis = surface.Cone().Axis()
    else:
        return None
    origin, along = axis.Location(), axis.Direction()
    low, high = surface.FirstVParameter(), surface.LastVParameter()
    if kind == GeomAbs_Cone:
        # beim Kegel misst der Parameter längs der Mantellinie: auf die Achse umrechnen
        factor = math.cos(surface.Cone().SemiAngle())
        low, high = low * factor, high * factor
    point = lambda t: [origin.X() + along.X() * t, origin.Y() + along.Y() * t, origin.Z() + along.Z() * t]
    return point(low), point(high)


@dataclass
class Sweep(Feature):
    """Zieht das Profil einer Skizze entlang des Linienzugs einer zweiten Skizze.

    Das Profil sollte am Anfang des Pfads und quer zu ihm liegen. Ecken im Pfad werden
    scharf ausgeführt. Löcher im Profil ergeben Hohlräume entlang des Pfads (z. B. ein Rohr).
    """

    sketch: str = ""
    path: str = ""
    operation: str = OPERATIONS[0]
    placement: str = SWEEP_PLACEMENTS[0]        # Profil lassen, wo es gezeichnet ist, oder an den Pfadanfang setzen
    guide: str = NO_SKETCH                      # Skizze mit der Führungsschiene (NO_SKETCH: nur Pfad)
    guide_mode: str = GUIDE_MODES[0]
    # --- seit Runde 96 (Fusion-Funktionen, nur ohne Führungsschiene) ---
    distance: float = 1.0       # Anteil des Pfads (0 … 1), wie Fusions Schieber „Abstand“
    twist: float = 0.0          # Verdrehung des Profils über die ganze Länge (Grad)
    taper: float = 0.0          # Verjüngung (Grad): das Profil wird längs des Pfads um tan(Winkel)·Länge kleiner

    KIND = "Sweep"

    def apply(self, state: BuildState) -> None:
        if self.sketch == self.path:
            raise FeatureError("Profil und Pfad müssen verschiedene Skizzen sein")
        if self.placement not in SWEEP_PLACEMENTS:
            raise FeatureError(f"Unbekannte Lage des Profils '{self.placement}'")
        if self.guide_mode not in GUIDE_MODES:
            raise FeatureError(f"Unbekannte Art der Führung '{self.guide_mode}'")
        rail = None
        if self.guide not in ("", NO_SKETCH):
            if self.guide in (self.sketch, self.path):
                raise FeatureError("Die Führungsschiene braucht eine eigene Skizze (nicht Profil oder Pfad)")
            rail = _path_wire(state, self.guide)
        if not 0.0 < self.distance <= 1.0:
            raise FeatureError("Der Abstand ist der Anteil des Pfads: größer als 0 und höchstens 1")
        if not -60.0 < self.taper < 60.0:
            raise FeatureError("Die Verjüngung liegt zwischen −60 und 60 Grad")
        profile, spine = _outline(state, self.sketch), _path_wire(state, self.path)
        if self.distance < 1.0:
            spine = _partial_wire(spine, self.distance)
        holes = _inner_wires(state, self.sketch)
        if self.placement == SWEEP_PLACEMENTS[1]:
            # Profil mittig an den Anfang des Pfads setzen und quer zu ihm drehen
            move = _to_path_start(profile, state.normals[self.sketch], spine)
            profile = TopoDS.Wire(BRepBuilderAPI_Transform(profile, move, True).Shape())
            holes = [TopoDS.Wire(BRepBuilderAPI_Transform(hole, move, True).Shape()) for hole in holes]
        shaped = abs(self.twist) > 1e-9 or abs(self.taper) > 1e-9
        if shaped and rail is not None:
            raise FeatureError("Verdrehung und Verjüngung gehen nur ohne Führungsschiene")
        sweep = (lambda wire: _twisted_sweep(spine, wire, self.twist, self.taper)) if shaped else \
            (lambda wire: self._swept(spine, wire, rail, self.guide_mode))
        solid = sweep(profile)
        if solid is None or not TopExp_Explorer(solid, TopAbs_SOLID).More():
            raise FeatureError("Beim Sweep entstand kein Volumen (Profil zu groß für die Kurven des Pfads?"
                               + (" Berührt das Profil am Anfang die Führungsschiene?)" if rail else ")"))
        # Löcher im Profil: jedes wird ebenfalls entlang des Pfads gezogen und herausgeschnitten
        for hole in holes:
            core = sweep(hole)
            if core is None:
                raise FeatureError("Ein Loch im Profil ließ sich nicht entlang des Pfads ziehen")
            solid = ft._boolean(BRepAlgoAPI_Cut, solid, core)
        ft._combine(state, solid, self.operation)

    @staticmethod
    def _swept(spine, wire, rail=None, mode: str = GUIDE_MODES[0]):
        """Volumen eines geschlossenen Drahts, entlang des Pfads gezogen (None, wenn es nicht gelingt).

        Mit Führungsschiene: beim Skalieren bleibt die Schiene Rand der Fläche (das Profil wächst mit,
        gleiche Längenanteile auf Pfad und Schiene gehören zusammen); sonst richtet sie das Profil nur aus.
        """
        from OCP.BRepFill import BRepFill_ContactOnBorder, BRepFill_NoContact
        try:
            pipe = BRepOffsetAPI_MakePipeShell(spine)
            pipe.SetTransitionMode(BRepBuilderAPI_RightCorner)
            if rail is not None:
                if mode == GUIDE_MODES[0]:
                    pipe.SetMode(rail, True, BRepFill_ContactOnBorder)
                else:
                    pipe.SetMode(rail, False, BRepFill_NoContact)
            pipe.Add(wire)
            pipe.Build()
            return pipe.Shape() if pipe.IsDone() and pipe.MakeSolid() else None
        except Exception as error:
            raise FeatureError("Der Sweep ließ sich mit diesem Profil und Pfad nicht bilden") from error


def _partial_wire(wire, fraction: float):
    """Der Anfang eines Drahts bis zum Längenanteil `fraction` (Sweep „Abstand“): ganze Kanten, die letzte
    gekürzt."""
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.GCPnts import GCPnts_AbscissaPoint
    from OCP.BRepAdaptor import BRepAdaptor_CompCurve
    total = GCPnts_AbscissaPoint.Length_s(BRepAdaptor_CompCurve(TopoDS.Wire(wire)))
    wanted, used = total * fraction, 0.0
    maker = BRepBuilderAPI_MakeWire()
    explorer = BRepTools_WireExplorer(TopoDS.Wire(wire))
    while explorer.More() and used < wanted - 1e-9:
        edge = explorer.Current()
        curve = BRepAdaptor_Curve(edge)
        length = GCPnts_AbscissaPoint.Length_s(curve)
        if used + length <= wanted + 1e-9:
            maker.Add(edge)
        else:
            # die letzte Kante bis zur gewünschten Länge kürzen (in Laufrichtung des Drahts)
            reverse = edge.Orientation() == TopAbs_REVERSED
            first, last = curve.FirstParameter(), curve.LastParameter()
            rest = wanted - used
            if reverse:
                cut = GCPnts_AbscissaPoint(curve, -rest, last).Parameter()
                piece = BRepBuilderAPI_MakeEdge(BRep_Tool.Curve_s(edge, 0.0, 1.0), cut, last).Edge()
                piece.Reverse()
            else:
                cut = GCPnts_AbscissaPoint(curve, rest, first).Parameter()
                piece = BRepBuilderAPI_MakeEdge(BRep_Tool.Curve_s(edge, 0.0, 1.0), first, cut).Edge()
            maker.Add(piece)
        used += length
        explorer.Next()
    if not maker.IsDone():
        raise FeatureError("Der Pfad ließ sich nicht kürzen")
    return maker.Wire()


def _twisted_sweep(spine, wire, twist: float, taper: float):
    """Sweep mit Verdrehung und Verjüngung (Fusion: Verdrehungswinkel, Verjüngungswinkel): Kopien des Profils
    entlang des Pfads, jede in einem verdrehungsarm mitgeführten Rahmen, um die Pfadrichtung gedreht und kleiner
    skaliert, dann zu einem Körper verbunden. Das Profil muss am Pfadanfang quer zum Pfad liegen."""
    from OCP.BRepAdaptor import BRepAdaptor_CompCurve
    from OCP.GCPnts import GCPnts_AbscissaPoint
    curve = BRepAdaptor_CompCurve(TopoDS.Wire(spine))
    length = GCPnts_AbscissaPoint.Length_s(curve)
    if length < 1e-9:
        raise FeatureError("Der Pfad hat keine Länge")
    # Größe des Profils für die Verjüngung: halbe Diagonale seines Hüllquaders
    box = Bnd_Box()
    BRepBndLib.Add_s(wire, box)
    half = math.sqrt(box.SquareExtent()) / 2 or 1.0
    count = int(min(120, max(8, length / 2.0, abs(twist) / 10.0)))
    first, last = curve.FirstParameter(), curve.LastParameter()

    def frame_at(parameter):
        point, tangent = gp_Pnt(), gp_Vec()
        curve.D1(parameter, point, tangent)
        return point, tangent.Normalized()

    origin, tangent = frame_at(first)
    helper = gp_Vec(0, 0, 1) if abs(tangent.Z()) < 0.9 else gp_Vec(1, 0, 0)
    normal = (helper - tangent * helper.Dot(tangent)).Normalized()
    start = gp_Ax3(origin, gp_Dir(tangent.XYZ()), gp_Dir(normal.XYZ()))
    maker = BRepOffsetAPI_ThruSections(True, False)
    for number in range(count + 1):
        share = number / count
        parameter = GCPnts_AbscissaPoint(curve, length * share, first).Parameter() if number < count else last
        point, tangent = frame_at(parameter)
        # Rahmen verdrehungsarm weiterführen: die bisherige Normale senkrecht zur neuen Tangente stellen
        normal = (normal - tangent * normal.Dot(tangent))
        if normal.Magnitude() < 1e-9:
            normal = gp_Vec(start.XDirection().XYZ())
        normal.Normalize()
        place = gp_Trsf()
        place.SetTransformation(gp_Ax3(point, gp_Dir(tangent.XYZ()), gp_Dir(normal.XYZ())), start)
        turn = gp_Trsf()
        turn.SetRotation(gp_Ax1(origin, start.Direction()), math.radians(twist * share))
        scale = max(0.02, 1.0 - length * share * math.tan(math.radians(taper)) / half)
        shrink = gp_Trsf()
        shrink.SetScale(origin, scale)
        moved = BRepBuilderAPI_Transform(wire, place.Multiplied(turn.Multiplied(shrink)), True).Shape()
        maker.AddWire(TopoDS.Wire(moved))
    maker.CheckCompatibility(False)
    maker.Build()
    if not maker.IsDone():
        raise FeatureError("Der verdrehte bzw. verjüngte Sweep ließ sich nicht bilden")
    return maker.Shape()


@dataclass
class Loft(Feature):
    """Erhebung: verbindet die Profile mehrerer Skizzen zu einem Körper.

    Die Skizzen liegen üblicherweise auf versetzten Ebenen; verbunden wird in der angegebenen Reihenfolge. Wie in
    Fusion (Runde 93) beliebig viele Profile (`more` nach den ersten dreien), auf Wunsch geschlossen (vom letzten
    Profil zurück zum ersten, z. B. ein Ring) und mit geraden statt weichen Übergängen.
    """

    sketch: str = ""
    sketch2: str = ""
    sketch3: str = NO_SKETCH
    operation: str = OPERATIONS[0]
    more: list = field(default_factory=list)    # weitere Profilskizzen nach den ersten dreien
    closed: bool = False                        # geschlossen: zurück zum ersten Profil
    ruled: bool = False                         # gerade Übergänge zwischen den Profilen (sonst weich)
    # Mittellinie wie Fusion (Runde 96): Skizze mit einer Kurve, entlang der die Profile ineinander übergehen
    centerline: str = NO_SKETCH
    # Runde 107 wie Fusion: die Querschnitte in der Reihenfolge des Anklickens, auch Körperflächen und einzelne
    # Skizzenbereiche – {"art": "flaeche", "punkt": […]}, {"art": "bereich", "skizze": …, "punkt": […]} oder
    # {"art": "skizze", "skizze": …}. Ältere Entwürfe nutzen weiter sketch, sketch2, sketch3 und more.
    sections: list = field(default_factory=list)

    KIND = "Erhebung"

    def parameters(self) -> list:
        """Die alten Skizzenfelder nur für Schritte zeigen, die sie noch benutzen."""
        hidden = () if self.sketch and not self.sections else ("sketch", "sketch2", "sketch3", "more")
        return [item for item in super().parameters() if item.name not in hidden]

    def _wires(self, state: BuildState) -> list:
        """Die Querschnitte als geschlossene Drähte, in ihrer Reihenfolge."""
        if not self.sections:
            names = [name for name in (self.sketch, self.sketch2, self.sketch3, *self.more)
                     if name and name != NO_SKETCH]
            if not names:
                raise FeatureError(LOFT_PICK_MESSAGE)
            if len(names) < 2 or len(set(names)) != len(names):
                raise FeatureError("Die Erhebung braucht mindestens zwei verschiedene Skizzen")
            if self.centerline in names:
                raise FeatureError("Die Mittellinie braucht eine eigene Skizze")
            return [_outline(state, name) for name in names]
        if len(self.sections) < 2:
            raise FeatureError(LOFT_PICK_MESSAGE)
        return [_section_wire(state, entry, self.centerline) for entry in self.sections]

    def apply(self, state: BuildState) -> None:
        wires = self._wires(state)
        if self.closed and len(wires) < 3:
            raise FeatureError("Eine geschlossene Erhebung braucht mindestens drei Profile")
        if self.centerline not in ("", NO_SKETCH):
            ft._combine(state, _loft_along(_path_wire(state, self.centerline), wires), self.operation)
            return
        try:
            maker = BRepOffsetAPI_ThruSections(True, self.ruled)    # Volumen; weich oder gerade Übergänge
            for wire in wires + (wires[:1] if self.closed else []):
                maker.AddWire(wire)
            maker.CheckCompatibility(True)
            maker.Build()
            solid = maker.Shape() if maker.IsDone() else None
        except FeatureError:
            raise
        except Exception as error:
            raise FeatureError("Die Erhebung ließ sich zwischen diesen Profilen nicht bilden") from error
        if solid is None or not TopExp_Explorer(solid, TopAbs_SOLID).More():
            raise FeatureError("Bei der Erhebung entstand kein Volumen (liegen die Profile in einer Ebene?)")
        ft._combine(state, solid, self.operation)


LOFT_PICK_MESSAGE = "Bitte mindestens zwei Profile oder Körperflächen anklicken"


def _section_wire(state: BuildState, entry: dict, centerline: str = NO_SKETCH):
    """Umriss eines Querschnitts der Erhebung: Körperfläche, einzelner Skizzenbereich oder ganze Skizze."""
    art = entry.get("art")
    if art == "flaeche":
        for shape in state.bodies.values():
            for face in ft.faces_of(shape):
                if math.dist(ft.face_point(face), entry["punkt"]) <= ft.SELECTION_TOLERANCE:
                    return BRepTools.OuterWire_s(face)
        raise FeatureError("Eine gewählte Körperfläche der Erhebung ist nicht mehr vorhanden")
    name = entry.get("skizze", "")
    if name == centerline:
        raise FeatureError("Die Mittellinie braucht eine eigene Skizze")
    if art == "bereich":
        if name not in state.profiles:
            raise FeatureError(f"Skizze '{name}' fehlt oder hat kein geschlossenes Profil")
        faces = ft.faces_of(ft.profile_of(state, name, ft.PROFILE_MODES[2], [entry["punkt"]]))
        return BRepTools.OuterWire_s(faces[0])
    return _outline(state, name)


def _loft_along(spine, wires):
    """Profile entlang einer Mittellinie verbinden (Profilzug des Kerns mit mehreren Querschnitten)."""
    try:
        pipe = BRepOffsetAPI_MakePipeShell(spine)
        for wire in wires:
            pipe.Add(wire, False, False)        # die Profile bleiben, wo sie gezeichnet sind
        pipe.Build()
        if pipe.IsDone() and pipe.MakeSolid():
            return pipe.Shape()
    except Exception:
        pass
    raise FeatureError("Die Erhebung ließ sich entlang dieser Mittellinie nicht bilden "
                       "(liegen die Profile quer zur Linie und in ihrer Reihenfolge?)")


HOLE_HEADS = ("Ohne Senkung", "Zylindersenkung", "Kegelsenkung")


@dataclass
class Hole(Feature):
    """Bohrung senkrecht zu einer Ebene: auf der beim Aufruf gewählten Körperfläche oder,
    ohne Auswahl, auf einer Hauptebene. Tiefe 0 bohrt durch alle getroffenen Körper."""

    plane: str = "XY"
    offset: float = 0.0
    frame: list = field(default_factory=list)   # Lage der gewählten Fläche (siehe sketch.frame_axes)
    position_x: float = 0.0
    position_y: float = 0.0
    diameter: float = 6.0
    depth: float = 0.0
    base: str = ft.NO_BASE      # Konstruktionsebene, von der aus gebohrt wird (statt Hauptebene/Fläche)
    head: str = "Ohne Senkung"  # Senkung für den Schraubenkopf (siehe HOLE_HEADS)
    head_diameter: float = 11.0
    head_depth: float = 6.0     # Tiefe der Zylindersenkung
    head_angle: float = 90.0    # Senkwinkel der Kegelsenkung in Grad (ganzer Öffnungswinkel)
    # Gewindebohrung wie in Fusion: ohne, nach Durchmesser oder eine Normgröße (die dann den Durchmesser bestimmt)
    tapped: str = "Ohne Gewinde"
    # Wie in Fusion: eine Bohrung an jedem Punkt dieser Skizze (NO_SKETCH: eine Bohrung an position_x/-y)
    points_sketch: str = NO_SKETCH

    # neu angelegt ohne Fläche/Skizzenpunkte: wartet auf den Klick auf eine Fläche (nicht im Ursprung bohren)
    require_pick: bool = False
    # Runde 96 wie Fusion: Bohrspitze eines Sacklochs – flach oder kegelig mit dem Spitzenwinkel des Bohrers
    drill_point: str = "Flach"         # DRILL_POINTS
    drill_angle: float = 118.0

    KIND = "Bohrung"

    def parameters(self) -> list:
        return [item for item in super().parameters() if item.name != "require_pick"]

    def bore(self) -> float:
        """Durchmesser der Bohrung: bei einer gewählten Gewindegröße deren Nenndurchmesser."""
        if self.tapped in THREAD_PITCHES:
            return float(self.tapped[1:].split(" × ")[0].replace(",", "."))
        return self.diameter

    def apply(self, state: BuildState) -> None:
        if self.require_pick and not self.frame and self.base == ft.NO_BASE \
                and self.points_sketch == NO_SKETCH:
            raise FeatureError(ft.PICK_FACES_MESSAGE)
        if self.points_sketch not in ("", NO_SKETCH):
            self._apply_at_points(state)
            return
        if self.tapped not in TAP_OPTIONS:
            raise FeatureError(f"Unbekannte Gewindeart '{self.tapped}'")
        diameter = self.bore()
        if diameter <= 0 or self.depth < 0:
            raise FeatureError("Der Durchmesser muss größer als 0 sein, die Tiefe nicht negativ")
        axes = sketch.placed_axes(state, self.plane, self.offset, self.frame, self.base)
        start = _in_plane(axes, self.position_x, self.position_y)
        into = axes.Direction().Reversed()      # gebohrt wird gegen die Flächennormale
        depth = self.depth
        if depth == 0:
            # Durchgangsbohrung: lang genug für das ganze Modell, etwas über der Fläche beginnend
            bounds = [_bounds(body) for body in state.bodies.values()]
            if not bounds:
                raise FeatureError("Für die Bohrung fehlt ein vorhandener Körper")
            reach = 2 * max(math.dist(b[:3], b[3:]) for b in bounds) + 2
            if self.frame:
                # Auf einer Körperfläche: in den Körper hinein, knapp über der Fläche beginnend
                depth = reach
                start = start.Translated(gp_Vec(axes.Direction().XYZ()) * 1.0)
            else:
                # Von einer Haupt- oder Konstruktionsebene aus: durch alles, auf beiden Seiten der Ebene
                depth = 2 * reach
                start = start.Translated(gp_Vec(axes.Direction().XYZ()) * reach)
        tool = BRepPrimAPI_MakeCylinder(gp_Ax2(start, into), diameter / 2, depth).Shape()
        if self.drill_point not in DRILL_POINTS:
            raise FeatureError(f"Unbekannte Bohrspitze '{self.drill_point}'")
        if self.depth > 0 and self.drill_point == DRILL_POINTS[1]:
            if not 30 <= self.drill_angle <= 180:
                raise FeatureError("Der Spitzenwinkel liegt zwischen 30 und 180 Grad")
            if self.drill_angle < 180:
                # Kegel unten am Sackloch: Radius bis 0 über die Länge, die der Spitzenwinkel ergibt
                tip = diameter / 2 / math.tan(math.radians(self.drill_angle / 2))
                bottom = start.Translated(gp_Vec(into.XYZ()) * depth)
                cone = BRepPrimAPI_MakeCone(gp_Ax2(bottom, into), diameter / 2, 0.0, tip).Shape()
                tool = ft._boolean(BRepAlgoAPI_Fuse, tool, cone)
        ft._combine(state, tool, "Ausschneiden")
        if self.tapped != TAP_OPTIONS[0]:
            self._tap(state, start, into, diameter)
        if self.head not in HOLE_HEADS:
            raise FeatureError(f"Unbekannte Senkung '{self.head}'")
        if self.head != HOLE_HEADS[0]:
            if self.head_diameter <= diameter:
                raise FeatureError("Der Senkdurchmesser muss größer sein als der Bohrungsdurchmesser")
            # Die Senkung beginnt an der Fläche selbst; ein Stück darüber sorgt für einen sauberen Schnitt
            surface = _in_plane(axes, self.position_x, self.position_y)
            above = surface.Translated(gp_Vec(axes.Direction().XYZ()) * 1.0)
            if self.head == HOLE_HEADS[1]:
                if self.head_depth <= 0:
                    raise FeatureError("Die Senktiefe muss größer als 0 sein")
                sink = BRepPrimAPI_MakeCylinder(gp_Ax2(above, into), self.head_diameter / 2,
                                                self.head_depth + 1.0).Shape()
            else:
                if not 10 <= self.head_angle <= 170:
                    raise FeatureError("Der Senkwinkel muss zwischen 10 und 170 Grad liegen")
                # Kegelsenkung: je mm Tiefe wird der Radius um tan(halber Senkwinkel) kleiner;
                # 1 mm über der Fläche beginnt der Kegel entsprechend breiter
                slope = math.tan(math.radians(self.head_angle / 2))
                deep = (self.head_diameter - diameter) / 2 / slope
                sink = BRepPrimAPI_MakeCone(gp_Ax2(above, into), self.head_diameter / 2 + slope,
                                            diameter / 2, deep + 1.0).Shape()
            ft._combine(state, sink, "Ausschneiden")

    def _apply_at_points(self, state: BuildState) -> None:
        """Bohrt an jedem Skizzenpunkt der gewählten Skizze, senkrecht zu deren Ebene."""
        points = state.sketch_points.get(self.points_sketch)
        if not points:
            raise FeatureError(f"Die Skizze '{self.points_sketch}' enthält keine Skizzenpunkte")
        axes = state.frames[self.points_sketch]
        normal, xdir = axes.Direction(), axes.XDirection()
        bounds = [_bounds(body) for body in state.bodies.values()]
        if not bounds:
            raise FeatureError("Für die Bohrung fehlt ein vorhandener Körper")
        reach = 2 * max(math.dist(b[:3], b[3:]) for b in bounds) + 2
        lay = lambda point: [*point, normal.X(), normal.Y(), normal.Z(), xdir.X(), xdir.Y(), xdir.Z()]
        for where in points:
            # dieselbe Bohrung, aber auf einer gedachten Fläche durch den Punkt (Lage wie eine Körperfläche)
            single = replace(self, points_sketch=NO_SKETCH, base=ft.NO_BASE, offset=0.0, position_x=0.0,
                             position_y=0.0, frame=lay(where))
            if self.depth == 0:
                # Durchgang: auf beiden Seiten der Skizzenebene durch alles (die Skizze kann auch unter
                # dem Körper liegen); eine Senkung sitzt danach wie gewohnt an der Skizzenebene
                far = tuple(c + n * reach for c, n in zip(where, (normal.X(), normal.Y(), normal.Z())))
                replace(single, frame=lay(far), depth=2 * reach, head=HOLE_HEADS[0]).apply(state)
                if self.head == HOLE_HEADS[0]:
                    continue
                single = replace(single, depth=1e-3, tapped=TAP_OPTIONS[0])
            single.apply(state)

    def _tap(self, state: BuildState, start, into, diameter: float) -> None:
        """Schneidet das Innengewinde in die Wand der eben gebohrten Bohrung (jedes getroffenen Körpers)."""
        size = self.tapped if self.tapped in THREAD_PITCHES else THREAD_SIZES[0]
        axis = gp_Vec(into.XYZ())
        walls = []
        for name, body in state.bodies.items():
            for face in ft.faces_of(body):
                surface = BRepAdaptor_Surface(TopoDS.Face(face))
                if surface.GetType() != GeomAbs_Cylinder or abs(surface.Cylinder().Radius() - diameter / 2) > 1e-6:
                    continue
                # gleiche Achse: parallel und durch den Startpunkt der Bohrung
                cylinder = surface.Cylinder().Axis()
                offset = gp_Vec(start, cylinder.Location())
                if gp_Vec(cylinder.Direction().XYZ()).Crossed(axis).Magnitude() < 1e-9 and \
                        offset.Crossed(axis).Magnitude() < 1e-6:
                    walls.append((name, list(ft.face_point(face))))
        if not walls:
            raise FeatureError("Die Bohrung trifft keinen Körper – dort lässt sich kein Gewinde schneiden")
        for name, point in walls:
            Thread(body=name, face_points=[point], size=size).apply(state)


@dataclass
class MoveBody(Feature):
    """Verschiebt, dreht und skaliert Körper (wie Fusions „Verschieben/Kopieren“).

    Gedreht und skaliert wird um den Drehpunkt: die Mitte der gewählten Körper (neu angelegte Schritte) oder – wie
    in Entwürfen vor Runde 81 – den Ursprung. Reihenfolge: skalieren, drehen, verschieben.
    """

    body: str = ALL_BODIES
    move_x: float = 0.0
    move_y: float = 0.0
    move_z: float = 0.0
    axis: str = "Z"
    angle: float = 0.0
    copy: bool = False          # wie Fusion „Kopie erstellen“: das Original bleibt stehen
    # Vorgabe „Ursprung“: so rechnen gespeicherte Entwürfe ohne dieses Feld wie bisher. Die Werkzeugleiste legt neue
    # Schritte mit „Körpermitte“ an (drehen/skalieren an Ort und Stelle, wie in Fusion).
    pivot: str = MOVE_PIVOTS[1]
    # Runde 117 wie Fusion „Drehpunkt festlegen“: im Modell gesetzter Punkt (Ecke, Kantenmitte, Flächenmitte, Stelle auf
    # Kante, Skizzenlinie oder Körper). Er liegt im Stand VOR der Bewegung; ohne Punkt gilt die Körpermitte.
    pivot_point: list = field(default_factory=list)
    scale: float = 1.0          # gleichmäßig skalieren (1 = unverändert)
    # Runde 82: wie Fusion um jede Achse drehen (Grad, um die Weltachsen durch den Drehpunkt). Gedreht wird erst um X,
    # dann Y, dann Z, danach wie bisher um `axis` mit `angle` (alte Schritte haben nur diesen einen Winkel).
    angle_x: float = 0.0
    angle_y: float = 0.0
    angle_z: float = 0.0
    # Runde 95 wie Fusion „Punkt zu Punkt“: der Körper wird so verschoben, dass `from_point` auf `to_point` liegt
    # (beide im Modell angeklickt; Eckpunkt, Kreismitte oder Stelle auf einer Fläche) – zusätzlich zu x/y/z
    move_type: str = "Frei"            # MOVE_TYPES
    from_point: list = field(default_factory=list)
    to_point: list = field(default_factory=list)
    # Nutzerwunsch 2026-11-12, wie Fusion: das Kreuz richtet sich am gesetzten Drehpunkt aus (Fläche → Z entlang der
    # Normale, Kante → X entlang der Kante, Kreis → Z entlang der Achse). Sechs Zahlen: X-Richtung, dann Z-Richtung.
    # Leer = Weltachsen (alle älteren Schritte). Mit Ausrichtung gelten move_x/y/z und alle Drehwinkel in diesen
    # Achsen; „Punkt zu Punkt“ bleibt ein Weg zwischen zwei Weltpunkten.
    pivot_frame: list = field(default_factory=list)
    # Nutzerwunsch 2026-11-26 wie Fusion „Punkt zu Position“: der Startpunkt landet an dieser Weltposition (mm)
    position_x: float = 0.0
    position_y: float = 0.0
    position_z: float = 0.0

    KIND = "Verschieben"

    # Reihenfolge im Eigenschaftenfeld wie in Fusions „Verschieben/Kopieren“: Auswahl, Verschiebungsart, dann die
    # Felder dieser Art; „Kopie erstellen“ steht unten
    _ORDER = ("body", "move_type", "from_point", "to_point", "position_x", "position_y", "position_z",
              "move_x", "move_y", "move_z", "axis", "angle", "angle_x", "angle_y", "angle_z",
              "pivot", "pivot_point", "scale", "copy")

    def parameters(self) -> list:
        """Ohne den Winkel, der dieselbe Achse wie `axis`/`angle` dreht – sonst stünde im Eigenschaftenfeld zweimal
        „Drehen um Z“ (neue Schritte drehen um Z über `angle`)."""
        doubled = f"angle_{self.axis.lower()}"
        rank = {name: number for number, name in enumerate(self._ORDER)}
        # die Ausrichtung entsteht nur durch das Setzen im Modell und hat kein eigenes Feld
        shown = sorted((item for item in super().parameters() if item.name != "pivot_frame"),
                       key=lambda item: rank.get(item.name, len(rank)))
        if getattr(self, doubled, 0.0):
            return shown                    # wirkt mit (z. B. nach dem Umstellen der Achse): dann zeigen
        return [item for item in shown if item.name != doubled]

    def point_mode(self) -> bool:
        """Wird ein Punkt im Modell angeklickt (Punkt zu Punkt, Punkt zu Position)?"""
        return self.move_type in MOVE_POINT_TYPES

    def _target(self) -> list:
        """Wohin der Startpunkt soll: der angeklickte Zielpunkt bzw. die eingetippte Position; leer = noch offen."""
        if self.move_type == MOVE_TYPES[1]:
            return list(self.to_point[:3]) if len(self.to_point) >= 3 else []
        if self.move_type == MOVE_TYPES[4]:
            return [self.position_x, self.position_y, self.position_z]
        return []

    def _axis_values(self, world: gp_Vec) -> dict:
        """Ein Weg in Weltkoordinaten als move_x/y/z (entlang der Achsen des Kreuzes)."""
        axes = self.axes()
        return {f"move_{name.lower()}": world.Dot(gp_Vec(axes[name])) for name in "XYZ"}

    def start_point_changes(self, state: BuildState, chosen: list[str], spot) -> dict:
        """Änderungen für einen (neu) angeklickten Startpunkt, OHNE dass der Körper springt (Nutzer 2026-11-26).

        `spot` liegt im angezeigten, schon bewegten Stand. Gespeichert wird der Punkt vor der Bewegung, der jetzt bei
        `spot` liegt; der bisherige Weg geht in move_x/y/z (Punkt zu Punkt, Ziel noch offen) bzw. in die Position
        (Punkt zu Position: die Position ist zunächst genau dort, wo der Punkt gerade steht)."""
        current = self.transform(state, chosen)
        spot = gp_Pnt(*[float(c) for c in spot[:3]])
        start = spot.Transformed(current.Inverted())
        changes = {"from_point": [start.X(), start.Y(), start.Z()]}
        if self.move_type == MOVE_TYPES[4]:
            changes.update(position_x=spot.X(), position_y=spot.Y(), position_z=spot.Z(),
                           move_x=0.0, move_y=0.0, move_z=0.0)
        else:
            turned = self._turned(state, chosen)
            changes["to_point"] = []
            changes.update(self._axis_values(gp_Vec(start.Transformed(turned), spot)))
        return changes

    def target_point_changes(self, spot) -> dict:
        """Änderungen für einen (neu) angeklickten Zielpunkt: der Startpunkt landet genau dort (wie Fusion)."""
        return {"to_point": [float(c) for c in spot[:3]], "move_x": 0.0, "move_y": 0.0, "move_z": 0.0}

    def axes(self) -> dict:
        """Die Achsen des Kreuzes als {"X": gp_Dir, "Y": …, "Z": …}: die gesetzte Ausrichtung, sonst die Welt."""
        if len(self.pivot_frame) >= 6:
            x_dir = gp_Dir(*[float(c) for c in self.pivot_frame[:3]])
            z_dir = gp_Dir(*[float(c) for c in self.pivot_frame[3:6]])
            return {"X": x_dir, "Y": z_dir.Crossed(x_dir), "Z": z_dir}
        return {name: gp_Dir(*direction) for name, direction in AXES.items()}

    def has_set_pivot(self) -> bool:
        """Gilt ein im Modell gesetzter Drehpunkt?"""
        return self.pivot == MOVE_PIVOTS[2] and len(self.pivot_point) >= 3

    def _turned(self, state: BuildState, chosen: list[str]) -> gp_Trsf:
        """Der Teil der Bewegung um den Drehpunkt: erst skalieren, dann drehen."""
        if self.axis not in AXES:
            raise FeatureError(f"Unbekannte Achse '{self.axis}'")
        if self.pivot not in MOVE_PIVOTS:
            raise FeatureError(f"Unbekannter Drehpunkt '{self.pivot}'")
        if self.scale <= 0:
            raise FeatureError("Der Skalierfaktor muss größer als 0 sein")
        centre = gp_Pnt(0, 0, 0)
        if self.has_set_pivot():
            centre = gp_Pnt(*[float(c) for c in self.pivot_point[:3]])
        elif self.pivot != MOVE_PIVOTS[1] and chosen:
            # „Körpermitte“, auch solange bei „Gesetzter Punkt“ noch kein Punkt gewählt ist
            centre = bodies_centre([state.bodies[name] for name in chosen])
        scaling = gp_Trsf()
        if abs(self.scale - 1.0) > 1e-12:
            scaling.SetScale(centre, self.scale)
        rotation = gp_Trsf()
        axes = self.axes()          # Weltachsen oder die am Drehpunkt gesetzte Ausrichtung
        for axis, angle in (("X", self.angle_x), ("Y", self.angle_y), ("Z", self.angle_z), (self.axis, self.angle)):
            if abs(angle) > 1e-12:
                turn = gp_Trsf()
                turn.SetRotation(gp_Ax1(centre, axes[axis]), math.radians(angle))
                rotation = turn.Multiplied(rotation)        # die spätere Drehung wirkt auf das schon Gedrehte
        return rotation.Multiplied(scaling)

    def _point_shift(self, turned: gp_Trsf) -> gp_Vec:
        """Punkt zu Punkt: der Weg, der den (gedrehten/skalierten) Startpunkt auf den Zielpunkt bringt; sonst null."""
        if self.move_type not in MOVE_TYPES:
            raise FeatureError(f"Unbekannte Art '{self.move_type}'")
        target = self._target()
        if len(self.from_point) >= 3 and target:
            start = gp_Pnt(*[float(c) for c in self.from_point[:3]]).Transformed(turned)
            return gp_Vec(start, gp_Pnt(*[float(c) for c in target]))
        return gp_Vec(0, 0, 0)

    def point_shift(self, state: BuildState, chosen: list[str]) -> tuple[float, float, float]:
        """Der Weg aus „Punkt zu Punkt“ als Zahlen: das Verschiebe-Kreuz muss ihn mitgehen."""
        shift = self._point_shift(self._turned(state, chosen))
        return shift.X(), shift.Y(), shift.Z()

    def transform(self, state: BuildState, chosen: list[str]) -> gp_Trsf:
        """Gesamte Bewegung: skalieren und drehen um den Drehpunkt, dann verschieben."""
        turned = self._turned(state, chosen)
        shift = gp_Trsf()
        shift.SetTranslation(self.shift_vector() + self._point_shift(turned))
        return shift.Multiplied(turned)

    def shift_vector(self) -> gp_Vec:
        """move_x/y/z als Weg in Weltkoordinaten (entlang der Achsen des Kreuzes)."""
        axes = self.axes()
        return (gp_Vec(axes["X"]) * self.move_x + gp_Vec(axes["Y"]) * self.move_y
                + gp_Vec(axes["Z"]) * self.move_z)

    def moved_to_pivot(self, state: BuildState, chosen: list[str], spot, pivot: str = MOVE_PIVOTS[2],
                       frame: list | None = None) -> dict:
        """Änderungen, die den Drehpunkt auf den angezeigten Punkt `spot` legen, OHNE dass der Körper springt.

        `spot` liegt im gerade angezeigten (schon bewegten) Stand. Wie in Fusion wandert beim Umsetzen nur das Kreuz:
        der neue Drehpunkt ist der Punkt vor der Bewegung, der jetzt bei `spot` liegt, und die Verschiebung wird so
        angepasst, dass die Gesamtbewegung für jeden Punkt gleich bleibt (ein Drehpunkt ändert sie sonst)."""
        current = self.transform(state, chosen)
        point = gp_Pnt(*[float(c) for c in spot[:3]]).Transformed(current.Inverted())
        changes = {"pivot": pivot, "pivot_point": [point.X(), point.Y(), point.Z()]}
        if frame is not None and list(frame) != list(self.pivot_frame):
            # neue Ausrichtung (`frame` liegt im angezeigten Stand): die bisherige Drehung in den neuen Achsen
            # ausdrücken, damit der Körper nicht springt
            changes.update(_angles_in_frame(self, state, chosen, current, frame))
        moved = replace(self, move_x=0.0, move_y=0.0, move_z=0.0, **changes).transform(state, chosen)
        rest = gp_Vec(point.Transformed(moved), point.Transformed(current))
        axes = replace(self, **changes).axes()
        return {**changes, "move_x": rest.Dot(gp_Vec(axes["X"])), "move_y": rest.Dot(gp_Vec(axes["Y"])),
                "move_z": rest.Dot(gp_Vec(axes["Z"]))}

    def apply(self, state: BuildState) -> None:
        chosen = list(ft.select_bodies(state, self.body))
        transform = self.transform(state, chosen)
        if self.copy:
            # Kopien an der neuen Stelle, die Originale bleiben (Gruppen bewegen sich dabei nicht)
            for name in chosen:
                state.add_body(BRepBuilderAPI_Transform(state.bodies[name], transform, True, True).Shape())
            return
        # Körper einer starren Gruppe gehen mit (auch über mehrere Gruppen hinweg)
        for name in chosen:
            for members in state.rigid_groups.values():
                if name in members:
                    chosen += [member for member in members if member in state.bodies and member not in chosen]
        for name in chosen:
            state.move_body(name, transform)        # gefärbte Flächen wandern mit


# Arten des Verschiebens (Fusion: Verschiebungsart). Die ersten beiden gibt es seit Runde 95; neue Arten kommen hinten
# dazu, damit gespeicherte Schritte ihre Art behalten. Gerechnet wird bei allen gleich (siehe MoveBody.transform):
# die Art bestimmt nur, welche Felder und Griffe angeboten werden und wohin der Startpunkt soll.
MOVE_TYPES = ("Frei", "Punkt zu Punkt", "Verschieben", "Drehen", "Punkt zu Position")
MOVE_POINT_TYPES = (MOVE_TYPES[1], MOVE_TYPES[4])
# Reihenfolge der Knöpfe im Eigenschaftenfeld (wie Fusion)
MOVE_TYPE_ORDER = (MOVE_TYPES[0], MOVE_TYPES[2], MOVE_TYPES[3], MOVE_TYPES[1], MOVE_TYPES[4])
_FREE, _TRANSLATE, _ROTATE = MOVE_TYPES[0], MOVE_TYPES[2], MOVE_TYPES[3]
# Feld -> Arten, bei denen es im Eigenschaftenfeld steht (Körper, Art und „Kopie erstellen“ stehen immer da)
MOVE_TYPE_FIELDS = {
    "move_x": (_FREE, _TRANSLATE), "move_y": (_FREE, _TRANSLATE), "move_z": (_FREE, _TRANSLATE),
    "axis": (_FREE, _ROTATE), "angle": (_FREE, _ROTATE),
    "angle_x": (_FREE,), "angle_y": (_FREE,), "angle_z": (_FREE,), "scale": (_FREE,),
    "pivot": (_FREE, _TRANSLATE, _ROTATE), "pivot_point": (_FREE, _TRANSLATE, _ROTATE),
    "from_point": MOVE_POINT_TYPES, "to_point": (MOVE_TYPES[1],),
    "position_x": (MOVE_TYPES[4],), "position_y": (MOVE_TYPES[4],), "position_z": (MOVE_TYPES[4],),
}


def _angles_in_frame(feature: "MoveBody", state: BuildState, chosen: list, current: gp_Trsf, frame: list) -> dict:
    """Winkel um die Achsen der neuen Ausrichtung `frame`, die dieselbe Drehung ergeben wie `current`.

    Die Achsen werden so gespeichert, wie sie angezeigt werden (in Weltrichtungen): das Kreuz liegt danach genau an
    der angeklickten Fläche bzw. Kante. Gedreht wird um X, dann Y, dann Z (wie _turned): R = Rz·Ry·Rx in den neuen
    Achsen; daraus folgen die drei Winkel. Ältere Einzelachsen (axis/angle) gehen darin auf.
    """
    rotation = gp_Trsf()
    rotation.SetRotationPart(current.GetRotation())
    stored = [float(c) for c in frame[:6]]          # [] = zurück zu den Weltachsen
    axes = replace(feature, pivot_frame=stored).axes()
    columns = [axes["X"], axes["Y"], axes["Z"]]
    # M = Fᵀ · R · F: die Drehung in den neuen Achsen ausgedrückt
    turned = [gp_Vec(column).Transformed(rotation) for column in columns]
    m = [[turned[col].Dot(gp_Vec(columns[row])) for col in range(3)] for row in range(3)]
    pitch = math.asin(max(-1.0, min(1.0, -m[2][0])))
    roll = math.atan2(m[2][1], m[2][2])
    yaw = math.atan2(m[1][0], m[0][0])
    return {"pivot_frame": stored, "axis": "Z", "angle": math.degrees(yaw), "angle_z": 0.0,
            "angle_x": math.degrees(roll), "angle_y": math.degrees(pitch)}


def pivot_frame_at(shape: TopoDS_Shape, point, face=None) -> list:
    """Ausrichtung des Kreuzes für einen im Modell gesetzten Drehpunkt (wie Fusion), sechs Zahlen X- und Z-Richtung.

    - auf einer Kreiskante bzw. deren Mitte: Z entlang der Kreisachse
    - auf einer geraden Kante: X entlang der Kante, Z entlang der Normale der Fläche unter der Maus (bzw. einer
      anliegenden Fläche)
    - sonst (Fläche, Flächenmitte, Ecke): Z entlang der Normale der Fläche unter der Maus
    Ohne Fläche und Kante bleiben die Weltachsen ([])."""
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepLProp import BRepLProp_SLProps
    from OCP.ShapeAnalysis import ShapeAnalysis_Surface
    spot = gp_Pnt(*[float(c) for c in point[:3]])
    vertex = BRepBuilderAPI_MakeVertex(spot).Vertex()

    def distance_to(item) -> float:
        measure = BRepExtrema_DistShapeShape(vertex, item)
        return measure.Value() if measure.IsDone() else float("inf")

    def normal_of(single) -> gp_Dir | None:
        single = TopoDS.Face(single)
        surface = BRep_Tool.Surface_s(single)
        uv = ShapeAnalysis_Surface(surface).ValueOfUV(spot, 1e-6)
        props = BRepLProp_SLProps(BRepAdaptor_Surface(single), uv.X(), uv.Y(), 1, 1e-6)
        if not props.IsNormalDefined():
            return None
        normal = props.Normal()
        return normal.Reversed() if single.Orientation() == TopAbs_REVERSED else normal

    tolerance = 1e-4
    z_dir = x_dir = None
    # Kreismitte: die Mitte liegt nicht auf der Kante, deshalb über die Kreismitten suchen
    for edge in ft.unique_edges(shape):
        curve = BRepAdaptor_Curve(edge)
        if curve.GetType() == GeomAbs_Circle and curve.Circle().Location().Distance(spot) < tolerance:
            z_dir = curve.Circle().Axis().Direction()
            break
    if z_dir is None:
        on_edge = next((edge for edge in ft.unique_edges(shape) if distance_to(edge) < tolerance), None)
        if on_edge is not None:
            curve = BRepAdaptor_Curve(on_edge)
            if curve.GetType() == GeomAbs_Circle:
                z_dir = curve.Circle().Axis().Direction()
            elif curve.GetType() == GeomAbs_Line:
                x_dir = curve.Line().Direction()
                if face is None:
                    face = next((single for single in ft.faces_of(shape)
                                 if any(on_edge.IsSame(other) for other in ft.unique_edges(single))), None)
    if z_dir is None and face is not None and distance_to(face) < 1e-3:
        z_dir = normal_of(face)
    if z_dir is None:
        return [] if x_dir is None else _frame_from(x_dir, None)
    return _frame_from(x_dir, z_dir)


def body_frame(shape: TopoDS_Shape) -> list:
    """Ausrichtung des Verschiebe-Kreuzes nach dem Körper selbst (Nutzerwunsch 2026-11-12): Z entlang der Normale
    seiner größten ebenen Fläche (zur Welt-Oberseite gedreht), X entlang der längsten geraden Kante dieser Fläche.
    [] (Weltachsen), wenn der Körper keine ebene Fläche hat oder ohnehin achsparallel liegt."""
    planar = [face for face in ft.faces_of(shape) if BRepAdaptor_Surface(TopoDS.Face(face)).GetType() == GeomAbs_Plane]
    if not planar:
        return []
    largest = max(planar, key=_face_area)
    _point, normal = _plane_of(largest)
    z_vec = gp_Vec(normal)
    if z_vec.Z() < -1e-9 or (abs(z_vec.Z()) <= 1e-9 and z_vec.X() + z_vec.Y() < 0):
        z_vec.Reverse()             # „oben“ bleibt oben: die größte Fläche ist oft die Unterseite
    lines = [edge for edge in ft.unique_edges(largest) if BRepAdaptor_Curve(edge).GetType() == GeomAbs_Line]
    x_dir = None
    if lines:
        longest = max(lines, key=lambda edge: BRepAdaptor_Curve(edge).LastParameter()
                      - BRepAdaptor_Curve(edge).FirstParameter())
        x_vec = gp_Vec(BRepAdaptor_Curve(longest).Line().Direction())
        # die Kante so herum, dass sie eher nach Welt-+X (sonst +Y) zeigt: Werte wie gewohnt positiv nach rechts
        if x_vec.X() < -1e-9 or (abs(x_vec.X()) <= 1e-9 and x_vec.Y() < 0):
            x_vec.Reverse()
        x_dir = gp_Dir(x_vec)
    frame = _frame_from(x_dir, gp_Dir(z_vec))
    world = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
    if all(abs(a - b) < 1e-9 for a, b in zip(frame, world)):
        return []                   # achsparallel: wie bisher Weltachsen (ohne Eintrag im Schritt)
    return frame


def _frame_from(x_dir, z_dir) -> list:
    """Rechtwinklige Ausrichtung aus einer Z-Richtung und (falls passend) einer X-Richtung; fehlt X, wird die
    Welt-X-Achse auf die Ebene gelegt (bzw. Welt-Y, wenn Z fast entlang X zeigt)."""
    if z_dir is None:
        # nur eine Kantenrichtung: X entlang der Kante, Z möglichst nach Welt-Z
        z_dir = gp_Dir(0, 0, 1) if abs(x_dir.Z()) < 0.9 else gp_Dir(0, 1, 0)
    z_vec = gp_Vec(z_dir)
    candidates = ([gp_Vec(x_dir)] if x_dir is not None else []) + [gp_Vec(1, 0, 0), gp_Vec(0, 1, 0)]
    for candidate in candidates:
        flat = candidate - z_vec * candidate.Dot(z_vec)
        if flat.Magnitude() > 1e-6:
            x_vec = flat.Normalized()
            break
    return [x_vec.X(), x_vec.Y(), x_vec.Z(), z_vec.X(), z_vec.Y(), z_vec.Z()]


def bodies_centre(shapes: list) -> gp_Pnt:
    """Gemeinsamer Volumenschwerpunkt mehrerer Körper (Drehpunkt beim Verschieben)."""
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    total = GProp_GProps()
    for shape in shapes:
        single = GProp_GProps()
        BRepGProp.VolumeProperties_s(shape, single)
        total.Add(single)
    return total.CentreOfMass()


@dataclass
class CombineBodies(Feature):
    """Kombinieren wie in Fusion: ein Zielkörper wird mit einem oder mehreren Werkzeugkörpern verrechnet; die
    Werkzeugkörper entfallen (außer bei „Werkzeugkörper behalten“)."""

    target: str = ""
    tool: str = ""              # ältere Entwürfe: genau ein Werkzeugkörper (neu: `tools`)
    operation: str = COMBINE_OPERATIONS[0]
    keep_tool: bool = False     # wie Fusion „Werkzeuge behalten“: die Werkzeugkörper bleiben stehen
    tools: list = field(default_factory=list)   # Werkzeugkörper (in der Ansicht nacheinander angeklickt)

    KIND = "Kombinieren"

    def parameters(self) -> list:
        return [item for item in super().parameters() if item.name != "tool"]

    def tool_names(self) -> list[str]:
        """Die Werkzeugkörper: die neue Liste, sonst der eine Körper älterer Entwürfe."""
        return list(self.tools) if self.tools else ([self.tool] if self.tool else [])

    def apply(self, state: BuildState) -> None:
        operations = {"Vereinigen": BRepAlgoAPI_Fuse, "Ausschneiden": BRepAlgoAPI_Cut,
                      "Schnittmenge": BRepAlgoAPI_Common}
        if self.operation not in operations:
            raise FeatureError(f"Unbekannte Operation '{self.operation}'")
        if not self.target:
            raise FeatureError("Zielkörper anklicken, danach die Werkzeugkörper")
        tools = self.tool_names()
        if not tools:
            raise FeatureError("Jetzt die Werkzeugkörper anklicken, die mit dem Zielkörper verrechnet werden")
        if self.target in tools:
            raise FeatureError("Ziel- und Werkzeugkörper müssen verschieden sein")
        for name in (self.target, *tools):
            if name not in state.bodies or name in state.frozen:
                raise FeatureError(f"Körper '{name}' ist nicht vorhanden oder nicht veränderbar")
        result = state.bodies[self.target]
        for name in tools:
            result = ft._boolean(operations[self.operation], result, state.bodies[name])
        if not self.keep_tool:
            for name in tools:
                del state.bodies[name]
        if TopExp_Explorer(result, TopAbs_SOLID).More():
            state.bodies[self.target] = result
        else:
            del state.bodies[self.target]   # nichts übrig geblieben


@dataclass
class MirrorBody(Feature):
    """Spiegelt Körper an einer Hauptebene; die Kopie wird ein neuer Körper oder mit dem
    Original vereinigt."""

    body: str = ALL_BODIES
    plane: str = "YZ"
    offset: float = 0.0
    operation: str = OPERATIONS[0]
    frame: list = field(default_factory=list)   # gewählte ebene Körperfläche als Spiegelebene (wie Teilen)
    base: str = ft.NO_BASE      # Konstruktionsebene als Spiegelebene
    # wie Fusion (Runde 95): Körper oder Features spiegeln – bei Features wird ihre Wirkung (Bohrung, Rippe,
    # Rundung …) gespiegelt am vorhandenen Körper wiederholt, angepasst neu berechnet oder als Kopie
    object_type: str = "Körper"        # PATTERN_OBJECTS (steht weiter unten in dieser Datei)
    source_feature: str = ""
    compute: str = "Angepasst"         # PATTERN_COMPUTE

    KIND = "Spiegeln"

    def apply(self, state: BuildState) -> None:
        # wie Fusion: an einer Hauptebene, einer gewählten ebenen Körperfläche oder einer Konstruktionsebene
        axes = sketch.placed_axes(state, self.plane, self.offset, self.frame, self.base)
        mirror = gp_Trsf()
        mirror.SetMirror(gp_Ax2(axes.Location(), axes.Direction()))
        if self.object_type == PATTERN_OBJECTS[1]:
            _pattern(self, state, [mirror])
            return
        if self.operation not in OPERATIONS[:2]:
            raise FeatureError("Spiegeln erzeugt einen neuen Körper oder vereinigt mit dem Original")
        names = ft.select_bodies(state, self.body)
        if self.operation != "Vereinigen":
            _check_body_count(state, len(names))
        for name in names:
            # Zerlegung mitkopieren: die Anzeige muss die Kopie nicht neu zerlegen
            copy = BRepBuilderAPI_Transform(state.bodies[name], mirror, True, True).Shape()
            if self.operation == "Vereinigen":
                state.bodies[name] = ft._boolean(BRepAlgoAPI_Fuse, state.bodies[name], copy)
            else:
                state.add_body(copy)


# Obergrenze der Körperzahl: Spiegeln/Muster mit „Neuer Körper“ auf „Alle“ verdoppeln bei jeder Wiederholung die
# Körper – nach wenigen Schritten wären es Tausende und das Programm hinge minutenlang (Zufallstest Startwert 46)
MAX_BODIES = 1000


def _check_body_count(state: BuildState, new: int) -> None:
    """Meldet einen Fehler, bevor ein Werkzeug mehr als MAX_BODIES Körper erzeugen würde."""
    if len(state.bodies) + new > MAX_BODIES:
        raise FeatureError(f"Das ergäbe {len(state.bodies) + new} Körper (höchstens {MAX_BODIES}) – "
                           f"bitte einen einzelnen Körper statt „Alle“ wählen oder „Vereinigen“")


PATTERN_OBJECTS = ("Körper", "Features")
# Felder, die nur zu einem Objekttyp gehören (das Formular zeigt nur die passenden)
PATTERN_OBJECT_FIELDS = {"body": ("Körper",), "operation": ("Körper",), "source_feature": ("Features",),
                         "compute": ("Features",)}
# Berechnung wie in Fusion: „Angepasst“ rechnet das Feature an jeder Stelle neu (es passt sich der Geometrie dort an,
# z. B. „Bis Fläche“ oder eine Durchgangsbohrung bei anderer Wandstärke); „Identisch“ kopiert nur seine Wirkung
PATTERN_COMPUTE = ("Angepasst", "Identisch")
# Verteilung wie Fusion (Runde 95): Abstand je Exemplar oder Ausdehnung (Abstand gilt für das ganze Muster)
PATTERN_DISTRIBUTIONS = ("Abstand", "Ausdehnung")


def skipped_items(text: str) -> set[int]:
    """Unterdrückte Exemplare (Fusion: Exemplare unterdrücken) aus einer Liste wie „3, 5-7“ (1 = Original)."""
    found: set[int] = set()
    for part in str(text).replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if "-" in part:
                low, high = (int(value) for value in part.split("-", 1))
                found.update(range(min(low, high), max(low, high) + 1))
            else:
                found.add(int(part))
        except ValueError:
            raise FeatureError(f"„{part}“ ist keine Exemplarnummer (z. B. „3, 5-7“)") from None
    return found


def _pattern(feature, state: BuildState, transforms: list) -> None:
    """Führt ein Muster aus: Körper kopieren oder die Wirkung eines Features wiederholen."""
    if feature.object_type not in PATTERN_OBJECTS:
        raise FeatureError(f"Unbekannter Objekttyp '{feature.object_type}'")
    if feature.object_type == PATTERN_OBJECTS[0]:
        _copies(state, feature.body, transforms, feature.operation)
    elif getattr(feature, "compute", PATTERN_COMPUTE[0]) == PATTERN_COMPUTE[0]:
        _feature_recomputed(state, feature.source_feature, transforms)
    else:
        _feature_copies(state, feature.source_feature, transforms)


def _feature_recomputed(state: BuildState, source: str, transforms: list) -> None:
    """Rechnet das Feature `source` an jeder Musterstelle neu (Fusion: Berechnung „Angepasst“).

    Statt das Feature selbst zu verschieben (seine Eingaben – Skizze, Fläche, Ebene – lassen sich nicht allgemein
    verschieben), wird das Modell um die Gegenbewegung verschoben, das Feature dort unverändert ausgeführt und
    das Ergebnis zurückbewegt. Für das Feature sieht das aus, als läge es an der Musterstelle.
    """
    if source not in state.history:
        raise FeatureError("Für „Muster von Features“ ein früheres Feature wählen, das Körper verändert hat")
    original = state.history[source][2]
    for transform in transforms:
        back = transform.Inverted()
        shifted = state.copy()
        shifted.bodies = {name: BRepBuilderAPI_Transform(body, back, True).Shape() for name, body in state.bodies.items()}
        try:
            original.apply(shifted)
        except FeatureError as error:
            raise FeatureError(f"An einer Musterstelle scheitert '{source}': {error}") from error
        for name, body in shifted.bodies.items():
            moved = BRepBuilderAPI_Transform(body, transform, True, True).Shape()     # mit Zerlegung
            if name in state.bodies:
                if name not in state.frozen:
                    state.bodies[name] = moved
            else:
                state.add_body(moved)       # das Feature hat dort einen neuen Körper erzeugt


def _feature_copies(state: BuildState, source: str, transforms: list) -> None:
    """Wiederholt, was das Feature `source` am Modell geändert hat, an jeder Musterstelle.

    Die Wirkung ergibt sich aus dem Körperstand vor und nach dem Feature: weggenommenes Material
    (z. B. eine Bohrung, eine Tasche) wird an der verschobenen Stelle ebenfalls weggenommen,
    hinzugefügtes (z. B. ein Zapfen) dort ebenfalls angefügt. Hat das Feature einen neuen Körper
    erzeugt, entsteht je Stelle eine Kopie als neuer Körper.
    """
    if source not in state.history:
        raise FeatureError("Für „Muster von Features“ ein früheres Feature wählen, das Körper verändert hat")
    before, after = state.history[source][:2]
    removed, added, created = [], [], []
    for name, shape in after.items():
        if name not in before:
            created.append(shape)
            continue
        if shape is before[name]:
            continue                    # dieser Körper blieb unverändert
        cut = ft._boolean(BRepAlgoAPI_Cut, before[name], shape)
        grown = ft._boolean(BRepAlgoAPI_Cut, shape, before[name])
        if _volume(cut) > 1e-9:
            removed.append((name, cut))
        if _volume(grown) > 1e-9:
            added.append((name, grown))
    for name, shape in before.items():
        if name not in after:
            raise FeatureError(f"'{source}' hat Körper entfernt oder vereinigt – das lässt sich nicht als Muster wiederholen")
    if not (removed or added or created):
        raise FeatureError(f"'{source}' hat am Modell nichts verändert")
    _check_body_count(state, len(created) * len(transforms))
    for transform in transforms:
        move = lambda shape: BRepBuilderAPI_Transform(shape, transform, True, True).Shape()     # mit Zerlegung
        for name, material in removed:
            if name in state.bodies and name not in state.frozen:
                state.bodies[name] = ft._boolean(BRepAlgoAPI_Cut, state.bodies[name], move(material))
        for name, material in added:
            if name in state.bodies and name not in state.frozen:
                state.bodies[name] = ft._boolean(BRepAlgoAPI_Fuse, state.bodies[name], move(material))
        for shape in created:
            state.add_body(move(shape))


def _copies(state: BuildState, body: str, transforms: list, operation: str) -> None:
    """Erzeugt je Körper und Abbildung eine Kopie: als neue Körper oder mit dem Original vereinigt."""
    if operation not in OPERATIONS[:2]:
        raise FeatureError("Ein Muster erzeugt neue Körper oder vereinigt mit dem Original")
    names = ft.select_bodies(state, body)
    if operation != "Vereinigen":
        _check_body_count(state, len(names) * len(transforms))
    for name in names:
        original = state.bodies[name]
        for transform in transforms:
            # Zerlegung mitkopieren: bei hunderten Musterkopien entfällt das Neuzerlegen für die Anzeige
            copy = BRepBuilderAPI_Transform(original, transform, True, True).Shape()
            if operation == "Vereinigen":
                state.bodies[name] = ft._boolean(BRepAlgoAPI_Fuse, state.bodies[name], copy)
            else:
                state.add_body(copy)


PATH_ORIENTATIONS = ("Gleich ausgerichtet", "Am Pfad ausgerichtet")


@dataclass
class PathPattern(Feature):
    """Muster entlang einer Kurve: Kopien gleichmäßig verteilt auf dem Pfad einer Skizze.

    Die erste Kopie ist das Original am Pfadanfang; „Am Pfad ausgerichtet“ dreht jede Kopie mit der Richtung
    des Pfads mit (wie in Fusion).
    """

    object_type: str = PATTERN_OBJECTS[0]  # Körper oder Features (wie in Fusion: „Objekttyp“)
    body: str = ALL_BODIES
    source_feature: str = ""            # bei „Features“: das Feature, dessen Wirkung wiederholt wird
    compute: str = PATTERN_COMPUTE[0]   # bei „Features“: je Stelle neu berechnen oder Wirkung kopieren
    path: str = ""
    count: float = 5.0
    orientation: str = PATH_ORIENTATIONS[0]
    operation: str = OPERATIONS[0]
    skip: str = ""                  # unterdrückte Exemplare, z. B. „3, 5“ (1 = Original am Pfadanfang, Runde 95)

    KIND = "Muster entlang Pfad"

    def apply(self, state: BuildState) -> None:
        from OCP.BRepAdaptor import BRepAdaptor_CompCurve
        from OCP.GCPnts import GCPnts_UniformAbscissa
        count = round(self.count)
        if count < 2:
            raise FeatureError("Das Muster braucht mindestens zwei Exemplare")
        if count > _PATTERN_LIMIT:
            raise FeatureError(f"Das Muster ist auf {_PATTERN_LIMIT} Exemplare begrenzt")
        if self.orientation not in PATH_ORIENTATIONS:
            raise FeatureError(f"Unbekannte Ausrichtung '{self.orientation}'")
        curve = BRepAdaptor_CompCurve(TopoDS.Wire(_path_wire(state, self.path)))
        sampler = GCPnts_UniformAbscissa(curve, count, curve.FirstParameter(), curve.LastParameter())
        if not sampler.IsDone() or sampler.NbPoints() < 2:
            raise FeatureError("Auf diesem Pfad lassen sich die Kopien nicht verteilen")

        def place(parameter: float) -> tuple:
            point, tangent = gp_Pnt(), gp_Vec()
            curve.D1(parameter, point, tangent)
            return point, tangent

        origin, first_tangent = place(sampler.Parameter(1))
        transforms = []
        skipped = skipped_items(self.skip)
        for number in range(2, sampler.NbPoints() + 1):
            point, tangent = place(sampler.Parameter(number))
            move = gp_Trsf()
            move.SetTranslation(gp_Vec(origin, point))
            if self.orientation == PATH_ORIENTATIONS[1]:
                # um den Pfadpunkt drehen, bis die Anfangsrichtung des Pfads in seine Richtung dort zeigt
                axis = first_tangent.Crossed(tangent)
                if axis.Magnitude() > 1e-9:
                    turn = gp_Trsf()
                    turn.SetRotation(gp_Ax1(point, gp_Dir(axis)), first_tangent.Angle(tangent))
                    move = turn.Multiplied(move)
            if number not in skipped:
                transforms.append(move)
        if not transforms:
            raise FeatureError("Alle Exemplare sind unterdrückt")
        _pattern(self, state, transforms)


@dataclass
class DeleteFace(Feature):
    """Fläche löschen wie in Fusion: entfernt gewählte Flächen (z. B. Verrundungen, Fasen, Bohrungen) und schließt
    die Lücke mit den Nachbarflächen."""

    body: str = ALL_BODIES
    face_points: list = field(default_factory=list)     # Merkpunkte der gewählten Flächen

    KIND = "Fläche löschen"

    def apply(self, state: BuildState) -> None:
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Defeaturing
        if not self.face_points:
            raise FeatureError("Vor dem Werkzeug die Flächen anklicken, die entfernt werden sollen")
        names = ft.select_bodies(state, self.body)
        if self.body == ALL_BODIES:
            # Flächen an mehreren Körpern (Entf mit Rahmenauswahl): je Körper nur die Merkpunkte, die dort liegen
            grouped = {}
            for marker in self.face_points:
                owner = next((name for name in names if any(
                    math.dist(ft.face_point(face), marker[:3]) <= ft.SELECTION_TOLERANCE
                    for face in ft.faces_of(state.bodies[name]))), None)
                if owner is None:
                    raise FeatureError("Eine gewählte Fläche ist im Modell nicht mehr vorhanden")
                grouped.setdefault(owner, []).append(marker)
        else:
            grouped = {name: self.face_points for name in names}
        for name, markers in grouped.items():
            faces = ft.find_by_points(ft.faces_of(state.bodies[name]), ft.face_point, markers, "Fläche")
            state.bodies[name] = remove_faces(state.bodies[name], faces)


@dataclass
class MoveFace(Feature):
    """Fläche verschieben wie in Fusion (Verschieben mit Objekttyp „Flächen“): gewählte Flächen wandern um
    (move_x, move_y, move_z), die Nachbarflächen passen sich an.

    Bilden die Flächen eine geschlossene Form im Körper (Bohrung, Tasche, Zapfen, Rippe …), wird diese Form
    als Ganzes versetzt (und gedreht). Eine ebene Außenfläche (z. B. die Oberseite eines Quaders) wird durch ihre
    verschobene bzw. gekippte Ebene ersetzt; ein Anteil der Verschiebung in ihrer eigenen Ebene ändert an ihr nichts.
    Gedreht wird um eine Achse durch die Mitte der gewählten Flächen, danach verschoben.
    """

    body: str = ALL_BODIES
    face_points: list = field(default_factory=list)     # Merkpunkte der gewählten Flächen
    move_x: float = 0.0
    move_y: float = 0.0
    move_z: float = 5.0
    rotate_axis: str = "Z"
    rotate_angle: float = 0.0

    KIND = "Fläche verschieben"

    def transform(self) -> gp_Trsf:
        """Drehung um die Achse durch die Mitte der gewählten Flächen, dann Verschiebung."""
        if self.rotate_axis not in AXES:
            raise FeatureError(f"Unbekannte Drehachse '{self.rotate_axis}'")
        centre = gp_Pnt(*[sum(p[i] for p in self.face_points) / len(self.face_points) for i in range(3)])
        turn = gp_Trsf()
        turn.SetRotation(gp_Ax1(centre, gp_Dir(*AXES[self.rotate_axis])), math.radians(self.rotate_angle))
        move = gp_Trsf()
        move.SetTranslation(gp_Vec(self.move_x, self.move_y, self.move_z))
        return move.Multiplied(turn)

    def apply(self, state: BuildState) -> None:
        if not self.face_points:
            raise FeatureError("Vor dem Werkzeug die Flächen anklicken, die verschoben werden sollen")
        shift = gp_Vec(self.move_x, self.move_y, self.move_z)
        turning = abs(self.rotate_angle % 360.0) > 1e-9
        if shift.Magnitude() < 1e-9 and not turning:
            raise FeatureError("Verschiebung und Drehung dürfen nicht beide 0 sein")
        move = self.transform()
        for name in ft.select_bodies(state, self.body):
            body = state.bodies[name]
            faces = ft.find_by_points(ft.faces_of(body), ft.face_point, self.face_points, "Fläche")
            filled = _without_faces(body, faces)
            hollow = solid = None
            if filled is not None:
                # Die Form, die die Flächen bilden: was beim Entfernen der Flächen dazukommt (z. B. die Bohrung)
                # bzw. wegfällt (z. B. ein Zapfen) – sie wird versetzt wieder eingesetzt
                hollow = ft._boolean(BRepAlgoAPI_Cut, filled, body)
                solid = ft._boolean(BRepAlgoAPI_Cut, body, filled)
                if _volume(hollow) <= 1e-9 and _volume(solid) <= 1e-9:
                    filled = None       # nichts geschlossen (z. B. Außenfläche): wie eine Außenfläche behandeln
            if filled is not None:
                result = filled
                if _volume(hollow) > 1e-9:
                    result = ft._boolean(BRepAlgoAPI_Cut, result, BRepBuilderAPI_Transform(hollow, move, True).Shape())
                if _volume(solid) > 1e-9:
                    result = ft._boolean(BRepAlgoAPI_Fuse, result, BRepBuilderAPI_Transform(solid, move, True).Shape())
            else:
                # Außenflächen: nur ebene Flächen, die längs ihrer Normale wandern (wie Drücken/Ziehen)
                if any(sketch.face_frame(face) is None for face in faces):
                    raise FeatureError("Diese gekrümmte Fläche lässt sich nicht verschieben – sie umschließt keine "
                                       "eigene Form im Körper")
                result = body
                for face in faces:
                    normal = gp_Vec(*sketch.face_frame(face)[3:6])
                    if turning:
                        result = _tilted_face(result, face, normal, move)
                        continue
                    along = shift.Dot(normal)
                    if abs(along) < 1e-9:
                        raise FeatureError("Die Verschiebung liegt in der Ebene der Fläche und ändert an ihr nichts")
                    prism = BRepPrimAPI_MakePrism(face, normal * along).Shape()
                    result = ft._boolean(BRepAlgoAPI_Fuse if along > 0 else BRepAlgoAPI_Cut, result, prism)
            if not TopExp_Explorer(result, TopAbs_SOLID).More() or _volume(result) <= 1e-9:
                raise FeatureError("Das Verschieben würde den Körper vollständig entfernen")
            merged = ShapeUpgrade_UnifySameDomain(result, True, True, False)
            merged.Build()
            state.bodies[name] = merged.Shape()


def _tilted_face(body, face, normal: gp_Vec, move: gp_Trsf):
    """Ersetzt eine ebene Außenfläche durch ihre bewegte (gekippte) Ebene – nur in der Säule über und unter ihr.

    In der Säule wird der Körper erst weit nach außen aufgefüllt, dann alles jenseits der neuen Ebene entfernt.
    Teile des Körpers außerhalb der Säule bleiben unberührt.
    """
    reach = 2 * math.dist(_bounds(body)[:3], _bounds(body)[3:]) + 10.0
    centre = gp_Pnt(*ft.face_point(face))
    plane = gp_Pln(centre, gp_Dir(normal.XYZ())).Transformed(move)
    new_normal = gp_Vec(plane.Axis().Direction().XYZ())
    if new_normal.Dot(normal) <= 1e-6:
        raise FeatureError("Die Fläche würde so weit gedreht, dass sie nach innen zeigt (höchstens knapp 90°)")
    # die Säule ist so weit wie die gekippte Ebene über der Fläche ausweichen kann: gerade, längs der alten Normale
    start = BRepBuilderAPI_Transform(face, _translation(normal * -reach), True).Shape()
    column = BRepPrimAPI_MakePrism(start, normal * (2 * reach)).Shape()
    grown = ft._boolean(BRepAlgoAPI_Fuse, body, BRepPrimAPI_MakePrism(face, normal * reach).Shape())
    keep = plane.Location().Translated(new_normal * -1.0)       # die Seite der neuen Ebene, die im Körper liegt
    beyond_half = BRepPrimAPI_MakeHalfSpace(BRepBuilderAPI_MakeFace(plane).Face(), keep).Solid()
    outside = ft._boolean(BRepAlgoAPI_Cut, column, beyond_half)     # Säule jenseits der neuen Ebene
    return ft._boolean(BRepAlgoAPI_Cut, grown, outside)


def _translation(vector: gp_Vec) -> gp_Trsf:
    move = gp_Trsf()
    move.SetTranslation(vector)
    return move


def _without_faces(body, faces):
    """Der Körper ohne die Flächen, Lücke von den Nachbarn geschlossen (wie „Fläche löschen“); None, wenn das
    nicht geht (z. B. bei einer Außenfläche eines Quaders)."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Defeaturing
    remover = BRepAlgoAPI_Defeaturing()
    remover.SetShape(body)
    for face in faces:
        remover.AddFaceToRemove(face)
    # im Probelauf-Kind seriell: dessen Arbeits-Threads gibt es nach dem Abspalten nicht, parallel verklemmte es
    # sich (Runde 93: „Fläche verschieben“ hing beim Ziehen je Schritt bis zur 45-s-Grenze)
    remover.SetRunParallel(not guard.in_child())
    try:
        remover.Build()
    except Exception:
        return None
    result = remover.Shape() if remover.IsDone() else None
    if result is None or result.IsNull() or not ft.is_valid(result) \
            or not TopExp_Explorer(result, TopAbs_SOLID).More():
        return None
    return result


TARGET_FACE = "Fläche eines anderen Körpers"   # Ersatz durch eine (auch gekrümmte) Körperfläche


@dataclass
class ReplaceFace(Feature):
    """Fläche ersetzen wie in Fusion: eine ebene Körperfläche wird durch eine Konstruktionsebene oder durch eine
    (auch gekrümmte) Fläche eines anderen Körpers ersetzt – der Körper wächst bis zu ihr oder wird an ihr
    abgeschnitten (z. B. eine schräge oder gewölbte Oberseite)."""

    body: str = ALL_BODIES
    face_points: list = field(default_factory=list)     # Merkpunkt der zu ersetzenden Fläche
    target: str = ft.NO_BASE                            # Konstruktionsebene oder TARGET_FACE
    target_body: str = ""                               # bei TARGET_FACE: Körper mit der Ersatzfläche
    target_points: list = field(default_factory=list)   # … und deren Merkpunkt

    KIND = "Fläche ersetzen"

    def apply(self, state: BuildState) -> None:
        if not self.face_points:
            raise FeatureError("Vor dem Werkzeug die Fläche anklicken, die ersetzt werden soll")
        if self.target == TARGET_FACE:
            self._replace_by_face(state)
            return
        if self.target not in state.planes:
            raise FeatureError("Als Ersatz eine Konstruktionsebene oder die Fläche eines anderen Körpers wählen")
        plane = state.planes[self.target]
        for name in ft.select_bodies(state, self.body):
            body = state.bodies[name]
            face = ft.find_by_points(ft.faces_of(body), ft.face_point, self.face_points[:1], "Fläche")[0]
            frame = sketch.face_frame(face)
            if frame is None:
                raise FeatureError("Fläche ersetzen geht nur an ebenen Flächen")
            normal = gp_Vec(*frame[3:6])
            reach = 2 * math.dist(_bounds(body)[:3], _bounds(body)[3:]) + 10.0
            # erst die Fläche weit nach außen ziehen, dann alles jenseits der Ersatzebene abschneiden
            grown = ft._boolean(BRepAlgoAPI_Fuse, body, BRepPrimAPI_MakePrism(face, normal * reach).Shape())
            # behalten wird die Seite der Ebene, die der alten Fläche den Rücken kehrt (entgegen ihrer Außenrichtung)
            facing = normal.Dot(gp_Vec(plane.Direction().XYZ()))
            if abs(facing) < 1e-9:
                raise FeatureError("Die Ersatzebene steht senkrecht zur Fläche – so lässt sie sich nicht ersetzen")
            keep = plane.Location().Translated(gp_Vec(plane.Direction().XYZ()) * (-1.0 if facing > 0 else 1.0))
            half = BRepPrimAPI_MakeHalfSpace(BRepBuilderAPI_MakeFace(gp_Pln(plane.Location(), plane.Direction())).Face(),
                                             keep).Solid()
            result = ft._boolean(BRepAlgoAPI_Common, grown, half)
            if not TopExp_Explorer(result, TopAbs_SOLID).More():
                raise FeatureError("Die Ersatzebene schneidet den Körper nicht sinnvoll")
            merged = ShapeUpgrade_UnifySameDomain(result, True, True, False)
            merged.Build()
            state.bodies[name] = merged.Shape()

    def _replace_by_face(self, state: BuildState) -> None:
        """Ersatz durch eine Körperfläche: die Fläche wird über ihre Ränder hinaus verlängert, der Körper weit
        aufgezogen und an ihr zerteilt; weg fällt das Stück jenseits der Ersatzfläche."""
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
        if self.target_body not in state.bodies or not self.target_points:
            raise FeatureError("Die Ersatzfläche ist nicht (mehr) vorhanden – zwei Flächen wählen: erst die zu "
                               "ersetzende, dann die Ersatzfläche an einem anderen Körper")
        if self.target_body in ft.select_bodies(state, self.body):
            raise FeatureError("Die Ersatzfläche muss an einem anderen Körper liegen")
        replacement = ft.find_by_points(ft.faces_of(state.bodies[self.target_body]), ft.face_point,
                                        self.target_points[:1], "Fläche")[0]
        for name in ft.select_bodies(state, self.body):
            body = state.bodies[name]
            face = ft.find_by_points(ft.faces_of(body), ft.face_point, self.face_points[:1], "Fläche")[0]
            frame = sketch.face_frame(face)
            if frame is None:
                raise FeatureError("Fläche ersetzen geht nur an ebenen Flächen")
            normal = gp_Vec(*frame[3:6])
            reach = 2 * math.dist(_bounds(body)[:3], _bounds(body)[3:]) + 2 * math.dist(
                _bounds(state.bodies[self.target_body])[:3], _bounds(state.bodies[self.target_body])[3:]) + 10.0
            grown = ft._boolean(BRepAlgoAPI_Fuse, body, BRepPrimAPI_MakePrism(face, normal * reach).Shape())
            sheet = extended_face(replacement, reach)
            tools = List_TopoDS_Shape()
            tools.Append(sheet)
            shapes = List_TopoDS_Shape()
            shapes.Append(grown)
            splitter = BRepAlgoAPI_Splitter()
            splitter.SetArguments(shapes)
            splitter.SetTools(tools)
            splitter.Build()
            if not splitter.IsDone():
                raise FeatureError("Die Ersatzfläche ließ sich nicht mit dem Körper verschneiden")
            pieces = []
            explorer = TopExp_Explorer(splitter.Shape(), TopAbs_SOLID)
            while explorer.More():
                pieces.append(explorer.Current())
                explorer.Next()
            # weg fällt das Stück, in dem das äußerste Ende des Aufzugs liegt (jenseits der Ersatzfläche)
            tip = gp_Pnt(*ft.face_point(face)).Translated(normal * (reach - 1.0))
            kept = [piece for piece in pieces
                    if BRepClass3d_SolidClassifier(piece, tip, 1e-6).State() != TopAbs_IN]
            if len(pieces) < 2 or not kept:
                raise FeatureError("Die Ersatzfläche trennt den aufgezogenen Körper nicht – reicht sie über die "
                                   "ganze Fläche?")
            result = kept[0]
            for piece in kept[1:]:
                result = ft._boolean(BRepAlgoAPI_Fuse, result, piece)
            merged = ShapeUpgrade_UnifySameDomain(result, True, True, False)
            merged.Build()
            state.bodies[name] = merged.Shape()


@dataclass
class RectangularPattern(Feature):
    """Wiederholt Körper in einem Raster entlang zweier Achsen (Anzahl jeweils einschließlich Original)."""

    object_type: str = PATTERN_OBJECTS[0]  # Körper oder Features (wie in Fusion: „Objekttyp“)
    body: str = ALL_BODIES
    source_feature: str = ""            # bei „Features“: das Feature, dessen Wirkung wiederholt wird
    compute: str = PATTERN_COMPUTE[0]   # bei „Features“: je Stelle neu berechnen oder Wirkung kopieren
    axis: str = "X"
    count: float = 3.0
    spacing: float = 20.0
    second_axis: str = "Y"
    second_count: float = 1.0
    second_spacing: float = 20.0
    operation: str = OPERATIONS[0]
    # --- seit Runde 95 (Fusion-Funktionen) ---
    distribution: str = PATTERN_DISTRIBUTIONS[0]    # Abstand je Exemplar oder Ausdehnung des ganzen Musters
    symmetric: bool = False         # erste Richtung nach beiden Seiten (wie Fusion „Symmetrisch“)
    second_symmetric: bool = False
    skip: str = ""                  # unterdrückte Exemplare, z. B. „3, 5-7“ (Nummern siehe Hinweis im Feld)

    KIND = "Rechteckiges Muster"

    def _offsets(self, count: int, spacing: float, symmetric: bool) -> list[float]:
        """Lagen der Exemplare längs einer Richtung (0 = Original)."""
        if self.distribution not in PATTERN_DISTRIBUTIONS:
            raise FeatureError(f"Unbekannte Verteilung '{self.distribution}'")
        step = spacing / max(count - 1, 1) if self.distribution == PATTERN_DISTRIBUTIONS[1] else spacing
        steps = range(-(count - 1), count) if symmetric else range(count)
        return [k * step for k in steps]

    def apply(self, state: BuildState) -> None:
        first, second = int(round(self.count)), int(round(self.second_count))
        if first < 1 or second < 1 or first * second < 2:
            raise FeatureError("Das Muster braucht insgesamt mindestens zwei Exemplare")
        if self.axis not in AXES or self.second_axis not in AXES:
            raise FeatureError("Unbekannte Achse")
        firsts = self._offsets(first, self.spacing, self.symmetric)
        seconds = self._offsets(second, self.second_spacing, self.second_symmetric)
        if len(firsts) * len(seconds) > _PATTERN_LIMIT:
            raise FeatureError(f"Das Muster ist auf {_PATTERN_LIMIT} Exemplare begrenzt")
        skipped = skipped_items(self.skip)
        transforms = []
        number = 1                      # Exemplarnummer: 1 ist das Original, dann zeilenweise
        for a in firsts:
            for b in seconds:
                if abs(a) < 1e-12 and abs(b) < 1e-12:
                    continue            # das Original selbst
                number += 1
                if number in skipped:
                    continue            # unterdrücktes Exemplar
                shift = gp_Trsf()
                shift.SetTranslation(gp_Vec(*AXES[self.axis]) * a + gp_Vec(*AXES[self.second_axis]) * b)
                transforms.append(shift)
        if not transforms:
            raise FeatureError("Alle Exemplare sind unterdrückt")
        _pattern(self, state, transforms)


@dataclass
class CircularPattern(Feature):
    """Wiederholt Körper auf einem Kreis um eine Achse durch den Ursprung.

    Bei 360 Grad werden die Exemplare gleichmäßig auf den Vollkreis verteilt, sonst
    liegen das erste und das letzte an den Enden des Winkels.
    """

    object_type: str = PATTERN_OBJECTS[0]  # Körper oder Features (wie in Fusion: „Objekttyp“)
    body: str = ALL_BODIES
    source_feature: str = ""            # bei „Features“: das Feature, dessen Wirkung wiederholt wird
    compute: str = PATTERN_COMPUTE[0]   # bei „Features“: je Stelle neu berechnen oder Wirkung kopieren
    axis: str = "Z"
    count: float = 6.0
    angle: float = 360.0
    operation: str = OPERATIONS[0]
    # --- seit Runde 95 (Fusion-Funktionen) ---
    symmetric: bool = False         # Winkel nach beiden Seiten vom Original (wie Fusion „Symmetrisch“)
    skip: str = ""                  # unterdrückte Exemplare, z. B. „3, 5“ (1 = Original)

    KIND = "Kreisförmiges Muster"

    def apply(self, state: BuildState) -> None:
        count = int(round(self.count))
        if count < 2:
            raise FeatureError("Das Muster braucht mindestens zwei Exemplare")
        if count > _PATTERN_LIMIT:
            raise FeatureError(f"Das Muster ist auf {_PATTERN_LIMIT} Exemplare begrenzt")
        if (self.axis not in AXES and self.axis not in state.axes) or not 0 < abs(self.angle) <= 360:
            raise FeatureError("Achse unbekannt oder Winkel außerhalb von 0 bis 360 Grad")
        # Drehachse: eine der Hauptachsen durch den Ursprung oder eine Konstruktionsachse
        point, direction = state.axes.get(self.axis, ((0.0, 0.0, 0.0), AXES.get(self.axis)))
        full = abs(abs(self.angle) - 360) < 1e-9
        step = self.angle / count if full else self.angle / (count - 1)
        if self.symmetric and not full:
            # symmetrisch: die Exemplare verteilen sich über den Winkel nach beiden Seiten des Originals
            step = 2 * self.angle / (count - 1) if count > 1 else 0.0
            angles = [(index - (count - 1) / 2) * step / 2 for index in range(count)]
            angles = [value for value in angles if abs(value) > 1e-9]
        else:
            angles = [index * step for index in range(1, count)]
        skipped = skipped_items(self.skip)
        transforms = []
        for number, value in enumerate(angles, start=2):
            if number in skipped:
                continue
            rotation = gp_Trsf()
            rotation.SetRotation(gp_Ax1(gp_Pnt(*point), gp_Dir(*direction)), math.radians(value))
            transforms.append(rotation)
        if not transforms:
            raise FeatureError("Alle Exemplare sind unterdrückt")
        _pattern(self, state, transforms)


@dataclass
class Shell(Feature):
    """Höhlt Körper aus. Entfernt werden die gewählten Flächen; ohne Auswahl die Fläche
    auf der angegebenen Seite."""

    body: str = ALL_BODIES
    thickness: float = 2.0
    opening: str = "Oben (+Z)"
    face_points: list = field(default_factory=list)     # Merkpunkte der gewählten Flächen
    direction: str = "Innen"    # wie Fusion: Wand nach innen, nach außen oder beidseitig (siehe SHELL_DIRECTIONS)
    require_pick: bool = False  # neu angelegt: erst mit gewählten Flächen wirksam (ältere Entwürfe: wie früher)

    KIND = "Schale"

    def parameters(self) -> list:
        return [item for item in super().parameters() if item.name != "require_pick"]

    def apply(self, state: BuildState) -> None:
        if self.thickness <= 0:
            raise FeatureError("Die Wandstärke muss größer als 0 sein")
        if self.require_pick and not self.face_points:
            raise FeatureError(ft.PICK_FACES_MESSAGE)
        if self.opening not in OPENINGS:
            raise FeatureError(f"Unbekannte Seite '{self.opening}'")
        if self.direction not in SHELL_DIRECTIONS:
            raise FeatureError(f"Unbekannte Richtung '{self.direction}'")
        direction = OPENINGS[self.opening]
        for name in ft.select_bodies(state, self.body):
            body = state.bodies[name]
            removed = List_TopoDS_Shape()
            if self.face_points:
                for face in ft.find_by_points(ft.faces_of(body), ft.face_point, self.face_points, "Fläche"):
                    removed.Append(face)
            else:
                removed.Append(_outermost_face(body, direction))
            # Eine Wand, die dicker ist als der halbe Körper, kann es nicht geben. Der
            # Geometriekern stürzt bei solchen Werten ab, statt einen Fehler zu melden.
            bounds = _bounds(body)
            if 2 * self.thickness >= min(bounds[i + 3] - bounds[i] for i in range(3)):
                raise FeatureError("Schale nicht möglich – Wandstärke ist für die Geometrie zu groß")
            faces = [removed_face for removed_face in removed]
            if self.direction != SHELL_DIRECTIONS[0]:
                # nach außen (bzw. zur Hälfte): erst um die Wand vergrößern, dann die große Form nach innen aushöhlen
                grow = self.thickness if self.direction == SHELL_DIRECTIONS[1] else self.thickness / 2
                grown = _grown(body, faces, grow)
                if grown is None:
                    raise FeatureError("Schale nach außen nicht möglich – der Körper lässt sich nicht vergrößern")
                body, faces = grown
                removed = List_TopoDS_Shape()
                for face in faces:
                    removed.Append(face)
            result = _shell_by_offset(body, removed, self.thickness) or _shell_by_cavity(
                body, faces, self.thickness)
            if result is None:
                raise FeatureError("Schale nicht möglich – Wandstärke ist für die Geometrie zu groß "
                                   "oder die offene Fläche ist nicht eben")
            state.bodies[name] = result


@dataclass
class Rib(Feature):
    """Rippe: füllt den Raum zwischen den Linien einer Skizze und dem Körper mit einer Wand.

    Jede offene Linie, jeder Bogen oder Spline der Skizze wird in der Skizzenebene quer zu sich bis an den Körper
    verlängert und bekommt die angegebene Dicke (je zur Hälfte auf beiden Seiten der Ebene).
    Die Seite, auf der der Körper liegt, wird selbst gefunden.
    """

    sketch: str = ""
    thickness: float = 3.0
    # Runde 96 wie Fusion: Lage der Dicke zur Skizzenebene und Tiefe (0 = bis zum Körper)
    thickness_side: str = "Symmetrisch"        # RIB_SIDES
    depth: float = 0.0

    KIND = "Rippe"

    def apply(self, state: BuildState) -> None:
        if self.sketch not in state.curves or self.sketch not in state.frames:
            raise FeatureError(f"Skizze '{self.sketch}' fehlt oder enthält keine Linien")
        if self.thickness <= 0:
            raise FeatureError("Die Dicke muss größer als 0 sein")
        if self.thickness_side not in RIB_SIDES:
            raise FeatureError(f"Unbekannte Lage der Dicke '{self.thickness_side}'")
        if self.depth < 0:
            raise FeatureError("Die Tiefe darf nicht negativ sein (0 = bis zum Körper)")
        if not state.bodies:
            raise FeatureError("Für eine Rippe fehlt ein Körper, an den sie anschließt")
        normal = gp_Vec(state.frames[self.sketch].Direction().XYZ())
        bounds = _bounds(state.body)
        reach = 2 * math.dist(bounds[:3], bounds[3:]) + 100.0      # sicher durch das ganze Modell
        ribs = []
        explorer = TopExp_Explorer(state.curves[self.sketch], TopAbs_EDGE)
        while explorer.More():
            edge = TopoDS.Edge(explorer.Current())
            explorer.Next()
            curve = BRepAdaptor_Curve(edge)
            start, end = curve.Value(curve.FirstParameter()), curve.Value(curve.LastParameter())
            if start.Distance(end) < 1e-9:
                raise FeatureError("Eine Rippe braucht offene Linien oder Bögen (keinen geschlossenen Kreis)")
            # Bei Bögen und Splines zählt die Sehne als Richtung; angesetzt wird in der Kurvenmitte
            middle = curve.Value((curve.FirstParameter() + curve.LastParameter()) / 2)
            ribs.append(self._piece(state.body, edge, start, end, normal, reach, middle))
        if not ribs:
            raise FeatureError(f"Skizze '{self.sketch}' enthält keine Linien")
        for rib in ribs:
            ft._combine(state, rib, "Vereinigen")

    def _piece(self, body, edge, start: gp_Pnt, end: gp_Pnt, normal: gp_Vec, reach: float, middle: gp_Pnt):
        """Das Rippenstück zu einer Linie oder Kurve: die Wand zwischen ihr und dem Körper."""
        along = gp_Vec(start, end)
        across = normal.Crossed(along)          # in der Skizzenebene, quer zur Linie bzw. Sehne
        across.Normalize()
        best = None
        for sign in (1.0, -1.0):
            # Fläche in der Skizzenebene, um die halbe Dicke zurückgesetzt und dann aufgedickt
            sheet = BRepPrimAPI_MakePrism(edge, across * (sign * (self.depth or reach))).Shape()
            back = gp_Trsf()
            # Dicke symmetrisch zur Skizzenebene, ganz auf der Normalenseite oder ganz auf der anderen
            shift = {"Symmetrisch": -self.thickness / 2, "Seite 1": 0.0, "Seite 2": -self.thickness}
            back.SetTranslation(normal * shift[self.thickness_side])
            sheet = BRepBuilderAPI_Transform(sheet, back, True).Shape()
            slab = BRepPrimAPI_MakePrism(sheet, normal * self.thickness).Shape()
            pieces = ft._boolean(BRepAlgoAPI_Cut, slab, body)
            # Prüfpunkt mitten in der Wanddicke (bei „Seite 1/2“ liegt die Skizzenebene auf dem Rand der Wand)
            probe = middle.Translated(across * (sign * 1e-3) + normal * (shift[self.thickness_side]
                                                                       + self.thickness / 2))
            pieces_explorer = TopExp_Explorer(pieces, TopAbs_SOLID)
            while pieces_explorer.More():
                piece = pieces_explorer.Current()
                pieces_explorer.Next()
                if BRepClass3d_SolidClassifier(piece, probe, 1e-7).State() != TopAbs_IN:
                    continue
                # Reicht das Stück an der Linie bis ans Ende der Wand, ist auf dieser Seite kein Körper. Mit
                # fester Tiefe: die Seite, auf der der Körper etwas weggenommen hat (dort schließt die Rippe an)
                volume = _volume(piece)
                limit = _volume(slab) * (1.0 - 1e-6) if self.depth else 0.5 * _volume(slab)
                if volume < limit and (best is None or volume < best[0]):
                    best = (volume, piece)
        if best is None:
            raise FeatureError("Die Rippe trifft den Körper nicht – die Linie muss zum Körper hin offen sein")
        return best[1]


RIB_SIDES = ("Symmetrisch", "Seite 1", "Seite 2")
DRILL_POINTS = ("Flach", "Spitz")
THREAD_HANDS = ("Rechts", "Links")     # Gewinderichtung      # Bohrspitze eines Sacklochs (wie Fusion „Bohrspitze“)     # Lage der Rippendicke zur Skizzenebene (wie Fusion)


@dataclass
class Component(Feature):
    """Nimmt einen Körper in eine Komponente auf (Bauteil einer Baugruppe).

    Mehrere Schritte mit demselben Komponentennamen bilden zusammen eine Komponente.
    Werkzeuge mit Körperwahl können danach die ganze Komponente ansprechen, und Gelenke
    bewegen alle ihre Körper gemeinsam.
    """

    body: str = ""
    component: str = ""     # Name der Komponente (leer: der Name dieses Schritts)
    bodies: list = field(default_factory=list)      # weitere Körper derselben Komponente
    parent: str = ft.NO_BASE    # übergeordnete Komponente: macht diese zur Unterbaugruppe

    KIND = "Komponente"

    def apply(self, state: BuildState) -> None:
        name = self.component.strip() or self.name
        if name in state.bodies or name == ALL_BODIES:
            raise FeatureError(f"'{name}' ist schon der Name eines Körpers – bitte einen anderen wählen")
        if self.parent not in ("", ft.NO_BASE):
            # Kein Kreis: die übergeordnete Komponente darf nicht selbst unter dieser hängen
            above, seen = self.parent, set()
            while above and above not in seen:
                if above == name:
                    raise FeatureError("Eine Komponente kann nicht ihre eigene Unterbaugruppe sein")
                seen.add(above)
                above = state.component_parents.get(above, "")
            state.component_parents[name] = self.parent
        for body in dict.fromkeys([self.body, *self.bodies]):
            if body not in state.bodies:
                raise ft.missing_body(body)
            state.components[body] = name


# Farbname -> Rot, Grün, Blau (0 … 1) für das Erscheinungsbild von Körpern
BODY_COLORS = {
    "Grau": (0.62, 0.66, 0.72), "Weiß": (0.92, 0.93, 0.95), "Schwarz": (0.16, 0.17, 0.19),
    "Rot": (0.82, 0.24, 0.22), "Orange": (0.93, 0.52, 0.16), "Gelb": (0.92, 0.80, 0.22),
    "Grün": (0.30, 0.68, 0.36), "Blau": (0.24, 0.48, 0.86), "Violett": (0.58, 0.38, 0.80),
    "Messing": (0.78, 0.63, 0.32), "Kupfer": (0.75, 0.45, 0.30), "Stahl": (0.48, 0.52, 0.58),
}


APPEARANCE_SCOPES = ("Ganzer Körper", "Nur gewählte Flächen")


def nearest_colour(rgb: tuple) -> str:
    """Farbe für einen Farbwert (Rot/Grün/Blau von 0 bis 1): der Name der passenden Programmfarbe oder,
    wenn keine genau passt, der Farbwert selbst als "#rrggbb"."""
    name = min(BODY_COLORS, key=lambda known: math.dist(BODY_COLORS[known], rgb))
    if math.dist(BODY_COLORS[name], rgb) <= 0.01:
        return name
    return "#" + "".join(f"{max(0, min(255, round(part * 255))):02x}" for part in rgb)


def colour_rgb(colour: str) -> tuple | None:
    """Rot/Grün/Blau (0 bis 1) einer Farbe: benannte Programmfarbe oder "#rrggbb"; None, wenn unbekannt."""
    if colour in BODY_COLORS:
        return BODY_COLORS[colour]
    if len(colour) == 7 and colour.startswith("#"):
        try:
            return tuple(int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5))
        except ValueError:
            return None
    return None


@dataclass
class Appearance(Feature):
    """Erscheinungsbild: färbt Körper (oder eine ganze Komponente) in der Ansicht ein."""

    body: str = ALL_BODIES
    color: str = "Blau"
    # Wie in Fusion gilt die Farbe dem ganzen Körper, wenn man nicht ausdrücklich nur Flächen färbt
    scope: str = APPEARANCE_SCOPES[0]
    face_points: list = field(default_factory=list)     # Merkpunkte der beim Aufruf gewählten Flächen

    KIND = "Farbe"

    def apply(self, state: BuildState) -> None:
        if self.color not in BODY_COLORS:
            raise FeatureError(f"Unbekannte Farbe '{self.color}'")
        if self.scope not in APPEARANCE_SCOPES:
            raise FeatureError(f"Unbekannte Auswahl '{self.scope}'")
        names = ft.select_bodies(state, self.body)
        if self.scope == APPEARANCE_SCOPES[1]:
            if not self.face_points:
                raise FeatureError("Für „nur gewählte Flächen“ muss vor dem Werkzeug eine Fläche angeklickt sein")
            # Nur die gewählten Flächen: sie müssen jetzt vorhanden sein und behalten die Farbe,
            # solange es an dieser Stelle eine Fläche gibt
            name = names[0]
            ft.find_by_points(ft.faces_of(state.bodies[name]), ft.face_point, self.face_points, "Fläche")
            kept = [entry for entry in state.face_colors.get(name, []) if list(entry[0]) not in self.face_points]
            state.face_colors[name] = kept + [(tuple(point), self.color) for point in self.face_points]
            return
        for name in names:
            state.colors[name] = self.color
            state.face_colors.pop(name, None)       # die Körperfarbe überdeckt frühere Flächenfarben


JOINT_KINDS = ("Starr", "Drehgelenk", "Schieber")
JOINT_FACING = ("Flächen gegeneinander", "Flächen gleich gerichtet")


def _joint_frame(body, point: list, kind: str = "face") -> tuple[gp_Pnt, gp_Dir]:
    """Bezugspunkt und Richtung der gemerkten Fläche oder Kante.

    Ebene Fläche: Schwerpunkt und Außennormale; Zylinderfläche: Punkt auf der Achse und
    Achsrichtung; Kreiskante: Mittelpunkt und Achse (z. B. der Rand einer Bohrung);
    gerade Kante: ihre Mitte und ihre Richtung.
    """
    if kind == "vertex":
        # Eckpunkt: nur ein Ort, keine eigene Richtung – ausgerichtet wird an der Hochachse
        from OCP.BRep import BRep_Tool
        found = min((BRep_Tool.Pnt_s(vertex) for vertex in ft.unique_vertices(body)),
                    key=lambda place: place.Distance(gp_Pnt(*point)), default=None)
        if found is None or found.Distance(gp_Pnt(*point)) > ft.SELECTION_TOLERANCE:
            raise FeatureError("Der gewählte Eckpunkt ist nicht mehr vorhanden")
        return found, gp_Dir(0, 0, 1)
    if kind == "edge":
        edge = TopoDS.Edge(ft.find_by_points(ft.unique_edges(body), ft.edge_point, [point], "Kante")[0])
        curve = BRepAdaptor_Curve(edge)
        if curve.GetType() == GeomAbs_Circle:
            circle = curve.Circle()
            return circle.Location(), circle.Axis().Direction()
        if curve.GetType() == GeomAbs_Line:
            return gp_Pnt(*ft.edge_point(edge)), curve.Line().Direction()
        raise FeatureError("Als Bezug eines Gelenks taugen nur gerade Kanten und Kreiskanten")
    face = TopoDS.Face(ft.find_by_points(ft.faces_of(body), ft.face_point, [point], "Fläche")[0])
    surface = BRepAdaptor_Surface(face)
    centre = gp_Pnt(*ft.face_point(face))
    if surface.GetType() == GeomAbs_Plane:
        normal = surface.Plane().Axis().Direction()
        return centre, normal.Reversed() if face.Orientation() == TopAbs_REVERSED else normal
    if surface.GetType() == GeomAbs_Cylinder:
        axis = surface.Cylinder().Axis()
        along = gp_Vec(axis.Location(), centre).Dot(gp_Vec(axis.Direction().XYZ()))
        return axis.Location().Translated(gp_Vec(axis.Direction().XYZ()) * along), axis.Direction()
    raise FeatureError("Ein Gelenk braucht ebene Flächen oder Zylinderflächen")


@dataclass
class Joint(Feature):
    """Gelenk: fügt einen Körper (samt seiner Komponente) an einen anderen.

    Beim Anlegen werden zwei Flächen gewählt: die des zu bewegenden Körpers und die des
    Ziels. Der Körper wird so gedreht und verschoben, dass die Flächen mittig aufeinander
    liegen. `offset` ist der Abstand entlang der Zielrichtung, `angle` die Drehung um sie:
    beim Drehgelenk und Schieber sind das die Bewegungen, die das Gelenk frei lässt.
    """

    body: str = ""          # der Körper, der bewegt wird
    target: str = ""        # der Körper, an den er gefügt wird
    joint: str = JOINT_KINDS[0]
    facing: str = JOINT_FACING[0]
    offset: float = 0.0
    angle: float = 0.0
    face_points: list = field(default_factory=list)     # [Bezug am bewegten Körper, Bezug am Ziel]
    kinds: list = field(default_factory=list)           # je Bezug "face" oder "edge" (leer: zwei Flächen)
    # Grenzen der freien Bewegung: Winkel in Grad (Drehgelenk) bzw. Abstand in mm (Schieber); beide 0 = frei
    minimum: float = 0.0
    maximum: float = 0.0
    # Gelenkursprünge statt der Bezüge (Fusion: Gelenk an einem Gelenkursprung): Name oder leer, je Seite
    origin: str = ""            # am bewegten Körper
    target_origin: str = ""     # am Ziel

    KIND = "Gelenk"

    def limits(self) -> tuple[float, float] | None:
        """Die Bewegungsgrenzen (None, wenn keine gesetzt sind oder das Gelenk starr ist)."""
        if self.joint == JOINT_KINDS[0] or self.maximum <= self.minimum:
            return None
        return self.minimum, self.maximum

    def placement(self, state: BuildState) -> tuple[gp_Trsf, gp_Pnt, gp_Dir]:
        """Die Bewegung des Körpers sowie Bezugspunkt und Richtung der Zielfläche."""
        if self.joint not in JOINT_KINDS or self.facing not in JOINT_FACING:
            raise FeatureError("Gelenkart oder Ausrichtung unbekannt")
        for name in (self.body, self.target):
            if name not in state.bodies:
                raise ft.missing_body(name)
        if self.target in state.moving_with(self.body):
            raise FeatureError("Die beiden Flächen müssen zu verschiedenen Körpern bzw. Komponenten gehören")
        origins = [self.origin if self.origin != ft.NO_BASE else "",
                   self.target_origin if self.target_origin != ft.NO_BASE else ""]
        points = (list(self.face_points) + [[], []])[:2]
        if any(not origins[i] and not points[i] for i in range(2)):
            raise FeatureError("Für ein Gelenk müssen zwei Flächen (oder Gelenkursprünge) gewählt sein")
        limits = self.limits()
        moving = self.angle if self.joint == JOINT_KINDS[1] else self.offset
        if limits is not None and not limits[0] - 1e-9 <= moving <= limits[1] + 1e-9:
            raise FeatureError(f"Das Gelenk steht außerhalb seiner Grenzen ({limits[0]:g} … {limits[1]:g})")
        kinds = self.kinds if len(self.kinds) == 2 else ["face", "face"]
        frames = []
        for side, body in enumerate((self.body, self.target)):
            if origins[side]:
                # Gelenkursprung: gespeicherter Punkt mit Richtung, er muss am richtigen Körper sitzen
                origin = state.joint_origins.get(origins[side])
                if origin is None:
                    raise FeatureError(f"Gelenkursprung '{origins[side]}' ist nicht (mehr) vorhanden")
                if origin["body"] not in state.moving_with(body):
                    raise FeatureError(f"Gelenkursprung '{origins[side]}' gehört nicht zu Körper '{body}'")
                frames.append((gp_Pnt(*origin["point"]), gp_Dir(*origin["normal"])))
            else:
                frames.append(_joint_frame(state.bodies[body], points[side], kinds[side]))
        (own_point, own_normal), (goal_point, goal_normal) = frames
        wanted = goal_normal.Reversed() if self.facing == JOINT_FACING[0] else goal_normal
        if "vertex" in kinds:
            # Punkt auf Punkt (oder Punkt auf Fläche): der Körper wird nur verschoben, nicht gedreht
            wanted = own_normal
        # 1. um den eigenen Bezugspunkt in die gewünschte Richtung drehen
        turn = gp_Trsf()
        if own_normal.IsOpposite(wanted, 1e-9):
            # genau entgegengesetzt: halbe Drehung um irgendeine Achse quer dazu
            helper = gp_Dir(1, 0, 0) if abs(own_normal.X()) < 0.9 else gp_Dir(0, 1, 0)
            turn.SetRotation(gp_Ax1(own_point, own_normal.Crossed(helper)), math.pi)
        elif not own_normal.IsEqual(wanted, 1e-9):
            turn.SetRotation(gp_Ax1(own_point, own_normal.Crossed(wanted)), own_normal.Angle(wanted))
        # 2. auf den Zielpunkt schieben, um den Abstand von der Zielfläche abgerückt
        place = goal_point.Translated(gp_Vec(goal_normal.XYZ()) * self.offset)
        shift = gp_Trsf()
        shift.SetTranslation(gp_Vec(own_point, place))
        # 3. um die Zielrichtung drehen
        spin = gp_Trsf()
        spin.SetRotation(gp_Ax1(goal_point, goal_normal), math.radians(self.angle))
        return spin.Multiplied(shift.Multiplied(turn)), goal_point, goal_normal

    def apply(self, state: BuildState) -> None:
        transform, _point, _normal = self.placement(state)
        for name in state.moving_with(self.body):
            state.move_body(name, transform)        # gefärbte Flächen wandern mit


def section_face(shape, axis: tuple, offset: float):
    """Die Schnittfläche eines Körpers mit der Ebene senkrecht zu `axis` im Abstand `offset` vom Ursprung.

    None, wenn die Ebene den Körper nicht trifft.
    """
    normal = gp_Dir(*axis)
    plane = gp_Pln(gp_Pnt(*(c * offset for c in axis)), normal)
    bounds = _bounds(shape)
    reach = math.dist(bounds[:3], bounds[3:]) + abs(offset) + 10.0
    sheet = BRepBuilderAPI_MakeFace(plane, -reach, reach, -reach, reach).Face()
    try:
        cut = ft._boolean(BRepAlgoAPI_Common, sheet, shape)
    except FeatureError:
        return None
    return cut if TopExp_Explorer(cut, TopAbs_FACE).More() else None


def interferences(state: BuildState, names: list[str] | None = None) -> list[tuple[str, str, float]]:
    """Kollisionen: alle Körperpaare, die sich durchdringen, mit dem gemeinsamen Volumen in mm³.

    Körper derselben Komponente dürfen sich berühren oder überlappen (z. B. Schaft und Kopf) und
    werden nicht gemeldet.
    """
    names = [name for name in (names or list(state.bodies)) if name in state.bodies]
    found = []
    # Hüllquader und Volumen einmal je Körper (nicht je Paar); nach x-Anfang sortiert, damit nur Paare geprüft
    # werden, die sich in x überhaupt überlappen (bei 1000 Körpern sonst eine halbe Million Paare)
    bounds = {name: _bounds(state.bodies[name]) for name in names}
    volumes: dict[str, float] = {}
    ordered = sorted(names, key=lambda name: bounds[name][0])
    rank = {name: number for number, name in enumerate(names)}       # ursprüngliche Reihenfolge der Meldungen
    pairs = []
    for position, first in enumerate(ordered):
        for second in ordered[position + 1:]:
            if bounds[second][0] > bounds[first][3]:
                break           # alle weiteren beginnen noch weiter rechts
            a, b = bounds[first], bounds[second]
            if any(a[i] > b[i + 3] or b[i] > a[i + 3] for i in (1, 2)):
                continue        # die umschließenden Quader treffen sich nicht
            pairs.append((first, second) if rank[first] < rank[second] else (second, first))
    def common_volume(pair: tuple[str, str]) -> float:
        """Volumen der Schnittmenge eines Paars (0, wenn der Kern sie nicht rechnen kann)."""
        try:
            common = ft._boolean(BRepAlgoAPI_Common, state.bodies[pair[0]], state.bodies[pair[1]])
        except FeatureError:
            return 0.0
        return _volume(common) if TopExp_Explorer(common, TopAbs_SOLID).More() else 0.0

    known: dict[tuple[str, str], float] = {}            # ohne Boolesche Rechnung schon bekannte Schnittmengen
    todo = []                                            # Paare, die wirklich gerechnet werden müssen
    for first, second in sorted(pairs, key=lambda pair: (rank[pair[0]], rank[pair[1]])):
        if state.components.get(first) and state.components.get(first) == state.components.get(second):
            continue
        a, b = bounds[first], bounds[second]
        # deckungsgleiche Körper (z. B. mehrfach gespiegelt): gleiche Hülle und gleiches Volumen – die
        # Schnittmenge ist der ganze Körper, ohne die teure Boolesche Rechnung
        for name in (first, second):
            if name not in volumes:
                volumes[name] = _volume(state.bodies[name])
        if max(abs(x - y) for x, y in zip(a, b)) < 1e-6 and abs(volumes[first] - volumes[second]) < 1e-6 * max(volumes[first], 1.0):
            known[(first, second)] = volumes[first]
        else:
            todo.append((first, second))
    # Viele Paare (Zufallstest: Abbruch nach 30 s): die voneinander unabhängigen Schnittmengen auf mehrere Prozesse
    # verteilen; gelingt das nicht, wie bisher der Reihe nach
    from . import guard
    measured = guard.run_parallel(common_volume, todo) if len(todo) >= ft.PARALLEL_BOOLEAN_MIN else None
    if measured is None:
        measured = [common_volume(pair) for pair in todo]
    known.update(zip(todo, measured))
    for pair in sorted(known, key=lambda pair: (rank[pair[0]], rank[pair[1]])):
        if known[pair] > 1e-6:
            found.append((pair[0], pair[1], known[pair]))
    return found


SPLIT_KEEP = ("Beide Teile", "Nur die Seite in Pfeilrichtung", "Nur die Gegenseite")
REVOLVE_EXTENTS = ("Eine Seite", "Symmetrisch", "Zwei Seiten")    # wie Fusions Drehen
SCALE_REFERENCES = ("Körpermitte", "Ursprung")
DRAFT_NEUTRAL = ("Unten (Fuß bleibt)", "Oben (Kopf bleibt)", "Mitte")
# Seiten der Schräge wie Fusion (Runde 96): eine Seite, symmetrisch oder zwei Seiten mit eigenem Winkel – bei zwei
# Seiten werden die Wände an der neutralen Ebene geteilt und neigen sich von ihr weg (Trennebene eines Gussteils)
DRAFT_SIDES = ("Eine Seite", "Symmetrisch", "Zwei Seiten")


@dataclass
class SplitBody(Feature):
    """Teilt Körper an einer Ebene: einer Hauptebene oder der beim Aufruf gewählten Körperfläche,
    jeweils um einen Abstand versetzt. Der Teil in Richtung der Ebenennormale behält den Namen."""

    body: str = ALL_BODIES
    plane: str = "XY"
    offset: float = 0.0
    frame: list = field(default_factory=list)   # Lage der gewählten Fläche (siehe sketch.frame_axes)
    keep: str = SPLIT_KEEP[0]
    base: str = ft.NO_BASE      # Konstruktionsebene als Trennebene (statt Hauptebene/Fläche)
    tool: str = ""              # wie Fusion: ein Körper oder Flächenkörper als Trennwerkzeug (statt der Ebene)
    # Runde 82: einzelne (auch gekrümmte) Flächen eines Körpers oder Flächenkörpers als Trennwerkzeug –
    # Körper bzw. Flächenkörper und die Merkpunkte seiner Flächen
    tool_body: str = ""
    tool_points: list = field(default_factory=list)
    extend: bool = True         # wie Fusions „Trennwerkzeug verlängern“: Flächen über ihre Ränder hinaus fortsetzen
    # Nutzerwunsch 2026-11-12 wie Fusion: Skizzenprofile als Trennwerkzeug – ihre Umrisse laufen senkrecht zur
    # Skizzenebene durch die Körper (je gewähltem Bereich ein Punkt in seinem Inneren, wie bei der Extrusion)
    tool_sketch: str = ""
    tool_regions: list = field(default_factory=list)

    KIND = "Teilen"

    def apply(self, state: BuildState) -> None:
        if self.keep not in SPLIT_KEEP:
            raise FeatureError(f"Unbekannte Auswahl '{self.keep}'")
        if self.tool_points:
            self._split_by_faces(state)
            return
        if self.tool_sketch:
            self._split_by_sketch(state)
            return
        if not self.plane and not self.frame and self.base == ft.NO_BASE and not (self.tool and self.tool != ft.NO_BASE):
            # neu angelegt (Werkzeugleiste): wartet wie Fusion auf das Trennwerkzeug, statt an einer Vorgabe-Ebene
            # zu schneiden
            raise FeatureError("Trennwerkzeug anklicken: Körperfläche, Skizzenprofil oder Ebene")
        if self.tool and self.tool != ft.NO_BASE:
            self._split_by_tool(state)
            return
        axes = sketch.placed_axes(state, self.plane, self.offset, self.frame, self.base)
        normal = axes.Direction()
        face = BRepBuilderAPI_MakeFace(gp_Pln(axes.Location(), normal)).Face()
        # Halbraum auf der Seite, in die die Normale zeigt
        beyond = axes.Location().Translated(gp_Vec(normal.XYZ()) * 1.0)
        half = BRepPrimAPI_MakeHalfSpace(face, beyond).Solid()
        cut_any = False
        for name in ft.select_bodies(state, self.body):
            body = state.bodies[name]
            ahead = ft._boolean(BRepAlgoAPI_Common, body, half)
            behind = ft._boolean(BRepAlgoAPI_Cut, body, half)
            if not (TopExp_Explorer(ahead, TopAbs_SOLID).More() and TopExp_Explorer(behind, TopAbs_SOLID).More()):
                continue        # die Ebene läuft an diesem Körper vorbei
            cut_any = True
            # Jedes getrennte Stück wird ein eigener Körper (wie Fusion) – auch wenn eine Seite der Ebene aus
            # mehreren Teilen besteht (z. B. Wände und ein Einbau, wenn der Boden abgetrennt wird)
            if self.keep == SPLIT_KEEP[2]:
                ft.store_pieces(state, name, behind)
            else:
                ft.store_pieces(state, name, ahead)
                if self.keep == SPLIT_KEEP[0]:
                    ft.store_pieces(state, state.add_body(behind), behind)
        if not cut_any:
            raise FeatureError("Die Trennebene schneidet keinen der Körper")

    def _split_by_tool(self, state: BuildState) -> None:
        """Teilen mit einem Werkzeugkörper (dessen Flächen trennen) oder Flächenkörper; alle Teile werden Körper.
        Das Werkzeug selbst bleibt stehen (wie in Fusion)."""
        tool = state.bodies.get(self.tool) if self.tool in state.bodies else state.surfaces.get(self.tool)
        if tool is None:
            raise ft.missing_body(self.tool)
        targets = [name for name in ft.select_bodies(state, self.body) if name != self.tool]
        if self._split_bodies(state, targets, [tool]):
            return
        if self.extend and self.tool in state.surfaces:
            # Ein Flächenkörper, der nicht ganz durch den Körper reicht, trennt erst verlängert (Runde 82; vorher
            # war das ein Fehler – bestehende Entwürfe rechnen also wie bisher)
            reach = _reach(state, targets, tool)
            if self._split_bodies(state, targets, [extended_face(face, reach) for face in ft.faces_of(tool)]):
                return
        raise FeatureError("Das Trennwerkzeug teilt keinen der Körper")

    def _split_by_faces(self, state: BuildState) -> None:
        """Teilen an gewählten Flächen eines Körpers oder Flächenkörpers (eben oder gekrümmt). Verlängert reicht
        die Fläche über ihre Ränder hinaus (Ebene unbegrenzt, Zylinder ringsum und der Länge nach) – so trennt z. B.
        die Mantelfläche eines Bolzens die Platte, durch die er steckt."""
        source = state.bodies.get(self.tool_body)
        if source is None:
            source = state.surfaces.get(self.tool_body)
        if source is None:
            raise FeatureError("Der Körper mit der Trennfläche ist nicht (mehr) vorhanden – die Fläche neu "
                               "anklicken") if self.tool_body else FeatureError("Eine Trennfläche anklicken")
        faces = ft.find_by_points(ft.faces_of(source), ft.face_point, self.tool_points, "Fläche")
        targets = ft.select_bodies(state, self.body)
        if self.extend:
            reach = _reach(state, targets, source)
            tools = [extended_face(face, reach) for face in faces]
        else:
            tools = list(faces)
        if not self._split_bodies(state, targets, tools):
            hint = "" if self.extend else " – „Trennwerkzeug verlängern“ einschalten?"
            raise FeatureError("Die Trennfläche teilt keinen der Körper" + hint)

    def _split_by_sketch(self, state: BuildState) -> None:
        """Teilen an Skizzenprofilen: die Umrisse der gewählten Bereiche (samt Löchern) werden senkrecht zur
        Skizzenebene nach beiden Seiten durch alle Zielkörper gezogen und trennen dort."""
        if self.tool_sketch not in state.profiles or self.tool_sketch not in state.normals:
            raise FeatureError(f"Skizze '{self.tool_sketch}' ist nicht (mehr) vorhanden – das Profil neu anklicken")
        if not self.tool_regions:
            raise FeatureError("Ein Skizzenprofil als Trennwerkzeug anklicken")
        profile = ft.profile_of(state, self.tool_sketch, ft.PROFILE_MODES[2], self.tool_regions)
        targets = ft.select_bodies(state, self.body)
        reach = _reach(state, targets, profile)
        normal = gp_Vec(*state.normals[self.tool_sketch]).Normalized()
        back = gp_Trsf()
        back.SetTranslation(normal * -reach)
        tools = []
        for edge in ft.unique_edges(profile):
            # Kante zurückversetzen und über die doppelte Reichweite ziehen: eine Wand quer durch alles
            start = BRepBuilderAPI_Transform(edge, back, True).Shape()
            tools.append(BRepPrimAPI_MakePrism(start, normal * (2 * reach)).Shape())
        if not self._split_bodies(state, targets, tools):
            raise FeatureError("Das Skizzenprofil teilt keinen der Körper")

    def _split_bodies(self, state: BuildState, targets: list[str], tools: list) -> bool:
        """Zerteilt jeden Zielkörper mit den Werkzeugformen; das erste Stück behält den Namen, die übrigen werden
        neue Körper. „Behalten“ wirkt hier nicht (ohne Ebene gibt es keine Pfeilrichtung). True, wenn etwas
        geteilt wurde."""
        split_any = False
        for name in targets:
            pieces = _split_pieces(state.bodies[name], tools)
            if len(pieces) < 2:
                continue            # das Werkzeug trennt diesen Körper nicht
            split_any = True
            state.bodies[name] = pieces[0]
            for piece in pieces[1:]:
                state.add_body(piece)
        return split_any


def _split_pieces(body: TopoDS_Shape, tools: list) -> list:
    """Die Volumenstücke, in die die Werkzeugformen (Körper, Flächen) den Körper zerlegen (leer bei Fehlschlag)."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
    splitter = BRepAlgoAPI_Splitter()
    arguments, tool_list = List_TopoDS_Shape(), List_TopoDS_Shape()
    arguments.Append(body)
    for tool in tools:
        tool_list.Append(tool)
    splitter.SetArguments(arguments)
    splitter.SetTools(tool_list)
    splitter.Build()
    if not splitter.IsDone():
        return []
    pieces = []
    explorer = TopExp_Explorer(splitter.Shape(), TopAbs_SOLID)
    while explorer.More():
        pieces.append(explorer.Current())
        explorer.Next()
    return pieces


def _reach(state: BuildState, targets: list[str], tool: TopoDS_Shape) -> float:
    """Wie weit eine Trennfläche verlängert werden muss: über alle Zielkörper und das Werkzeug hinweg."""
    reach = 10.0
    for shape in [*(state.bodies[name] for name in targets), tool]:
        bounds = _bounds(shape)
        reach += 2 * math.dist(bounds[:3], bounds[3:])
    return reach


def extended_face(face, reach: float):
    """Die Fläche über ihre Ränder hinaus fortgesetzt (wie Fusions „verlängern“): Ebenen, Zylinder, Kegel … haben
    unbegrenzte Parameter und werden um `reach` erweitert, geschlossene Richtungen (ringsum) ganz genommen;
    Freiformflächen enden an den Grenzen ihrer Fläche."""
    surface = BRep_Tool.Surface_s(TopoDS.Face(face))
    u0, u1, v0, v1 = surface.Bounds()
    fu0, fu1, fv0, fv1 = BRepTools.UVBounds_s(TopoDS.Face(face))
    limit = lambda value, fallback: value if abs(value) < 1e8 else fallback
    return BRepBuilderAPI_MakeFace(surface, limit(u0, fu0 - reach), limit(u1, fu1 + reach),
                                   limit(v0, fv0 - reach), limit(v1, fv1 + reach), 1e-6).Face()


@dataclass
class ScaleBody(Feature):
    """Vergrößert oder verkleinert Körper gleichmäßig um einen Faktor."""

    body: str = ALL_BODIES
    factor: float = 1.5
    reference: str = SCALE_REFERENCES[0]
    # Abweichende Faktoren für Y und Z (0 = wie der Faktor oben, also gleichmäßig)
    factor_y: float = 0.0
    factor_z: float = 0.0

    KIND = "Skalieren"

    def apply(self, state: BuildState) -> None:
        if self.factor <= 0 or self.factor_y < 0 or self.factor_z < 0:
            raise FeatureError("Die Faktoren müssen größer als 0 sein (0 bei Y/Z heißt: wie X)")
        factors = (self.factor, self.factor_y or self.factor, self.factor_z or self.factor)
        if self.reference not in SCALE_REFERENCES:
            raise FeatureError(f"Unbekannter Bezug '{self.reference}'")
        for name in ft.select_bodies(state, self.body):
            body = state.bodies[name]
            centre = gp_Pnt(0, 0, 0)
            if self.reference == SCALE_REFERENCES[0]:
                bounds = _bounds(body)
                centre = gp_Pnt(*((bounds[i] + bounds[i + 3]) / 2 for i in range(3)))
            if factors[0] == factors[1] == factors[2]:
                scaling = gp_Trsf()
                scaling.SetScale(centre, self.factor)
                state.move_body(name, scaling)
                continue
            # Je Achse verschieden: allgemeine Abbildung, die Flächen werden dabei zu Freiformflächen
            stretch = gp_GTrsf()
            for axis, value in enumerate(factors, start=1):
                stretch.SetValue(axis, axis, value)
            origin = (centre.X(), centre.Y(), centre.Z())
            stretch.SetTranslationPart(gp_XYZ(*(origin[i] * (1 - factors[i]) for i in range(3))))
            state.bodies[name] = BRepBuilderAPI_GTransform(body, stretch, True).Shape()


def offset_faces(body: TopoDS_Shape, faces: list, distance: float) -> TopoDS_Shape:
    """Versetzt Flächen eines Körpers um `distance` längs ihrer Normalen; die Nachbarflächen laufen mit (wie Fusions
    „Flächen versetzen“, auch Drücken/Ziehen an gekrümmten Flächen). Positiv = nach außen."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    try:
        # Auf einer Kopie rechnen: der Versatz ändert sonst Toleranzen im übergebenen Körper selbst (der als
        # Zwischenstand der Timeline weiterlebt). Die gewählten Flächen werden in der Kopie wiedergefunden.
        copier = BRepBuilderAPI_Copy(body)
        body = copier.Shape()
        faces = [copier.ModifiedShape(face) for face in faces]
        maker = BRepOffset_MakeOffset()
        maker.Initialize(body, 0.0, 1e-4, BRepOffset_Skin, False, False, GeomAbs_Intersection)
        for face in faces:
            maker.SetOffsetOnFace(TopoDS.Face(face), distance)
        maker.MakeOffsetShape()
        result = maker.Shape() if maker.IsDone() else None
        if result is not None and not TopExp_Explorer(result, TopAbs_SOLID).More():
            # der Versatz liefert nur die Hülle: daraus wieder einen Volumenkörper machen
            shells = TopExp_Explorer(result, TopAbs_SHELL)
            result = _as_solid(shells.Current()) if shells.More() else None
    except Exception as error:
        raise FeatureError("Diese Fläche ließ sich nicht um den Abstand versetzen") from error
    if result is None or result.IsNull() or not TopExp_Explorer(result, TopAbs_SOLID).More():
        raise FeatureError("Diese Fläche ließ sich nicht um den Abstand versetzen")
    if _volume(result) <= 0:
        raise FeatureError("Der Versatz ergibt keinen gültigen Körper (Abstand zu groß?)")
    return result


def remove_faces(body: TopoDS_Shape, faces: list) -> TopoDS_Shape:
    """Entfernt Flächen und schließt die Lücke mit den Nachbarflächen (wie Fusions „Fläche löschen“)."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Defeaturing
    from . import guard
    remover = BRepAlgoAPI_Defeaturing()
    remover.SetShape(body)
    for face in faces:
        remover.AddFaceToRemove(face)
    remover.SetRunParallel(not guard.in_child())     # im Probelauf-Kind seriell (sonst Verklemmen)
    remover.Build()
    result = remover.Shape() if remover.IsDone() else None
    if result is None or result.IsNull() or not ft.is_valid(result) \
            or not TopExp_Explorer(result, TopAbs_SOLID).More():
        raise FeatureError("Diese Flächen lassen sich nicht entfernen – die Nachbarflächen schließen die "
                           "Lücke nicht (z. B. eine Außenfläche eines Quaders)")
    if len(ft.faces_of(result)) == len(ft.faces_of(body)) \
            and abs(_volume(result) - _volume(body)) <= 1e-7 * max(_volume(body), 1.0):
        # der Kern hat die Lücke mit derselben Fläche wieder geschlossen: es wurde nichts entfernt
        raise FeatureError("Diese Flächen lassen sich nicht entfernen – die Nachbarflächen schließen die "
                           "Lücke nicht (z. B. eine Außenfläche eines Quaders)")
    if _outgrows(result, body):
        # Nutzerbild 2026-11-12: Oberseite einer 2-mm-Bodenplatte gelöscht – der Kern verlängerte die Nachbarflächen,
        # bis sie sich 115 mm höher trafen (Volumen ×33). Formal gültig, aber Unsinn; Fusion lehnt das ab.
        raise FeatureError("Diese Flächen lassen sich nicht sinnvoll entfernen – die Nachbarflächen würden weit "
                           "über den Körper hinaus wachsen, um die Lücke zu schließen")
    return result


def _outgrows(result, body) -> bool:
    """Ragt `result` deutlich über den Hüllquader von `body` hinaus?

    Beim Löschen von Rundungen, Fasen, Bohrungen, Taschen oder Zapfen bleibt das Ergebnis innerhalb der bisherigen
    Außenmaße (die Nachbarflächen laufen nur bis zur alten Ecke). Wächst es darüber hinaus, haben sich verlängerte
    Flächen erst weit draußen getroffen. Spielraum: 0,05 mm plus 1 % der Diagonale (Toleranzen des Hüllquaders)."""
    old, new = _bounds(body), _bounds(result)
    diagonal = math.dist(old[:3], old[3:])
    margin = 0.05 + 0.01 * diagonal
    return any(new[i] < old[i] - margin for i in range(3)) or any(new[i] > old[i] + margin for i in range(3, 6))


@dataclass
class PressPull(Feature):
    """Drücken/Ziehen wie in Fusion: zieht Körperflächen heraus (+) oder drückt sie in den Körper (−).

    Ebene Flächen werden längs ihrer Normale verschoben; gekrümmte (z. B. Bohrungswände) werden versetzt.
    Dabei kommt Material hinzu oder fällt weg.
    """

    body: str = ALL_BODIES
    distance: float = 5.0
    face_points: list = field(default_factory=list)     # Merkpunkte der beim Aufruf gewählten Flächen
    # Runde 101, wie Fusions „Tangentiale Kette“: alle Flächen, die glatt an die gewählten anschließen, wandern mit
    # (eine Eckrundung angeklickt → die ganze Seitenwand samt Rundungen wird versetzt, statt eine Kerbe zu fräsen).
    # Aus der Oberfläche gestartet an; ältere Entwürfe ohne den Eintrag rechnen wie bisher.
    tangent_chain: bool = False

    KIND = "Drücken-Ziehen"

    def apply(self, state: BuildState) -> None:
        if not self.face_points:
            raise FeatureError("Für Drücken/Ziehen muss vor dem Werkzeug eine Fläche angeklickt sein")
        if abs(self.distance) < 1e-9:
            raise FeatureError("Der Abstand darf nicht 0 sein")
        for name in ft.select_bodies(state, self.body):
            body = state.bodies[name]
            faces = ft.find_by_points(ft.faces_of(body), ft.face_point, self.face_points, "Fläche")
            result = None
            if self.tangent_chain and ft.geometry_level() >= 5 and _all_planar(faces):
                # Stufe 5 (Nutzer 2026-11-18): nur die gewählten ebenen Seiten wandern – auch an Körpern, deren
                # Rundungen an Kugel-/Torusecken zusammenlaufen. Klappt der Nachbau des Rundungsnetzes nicht, wird
                # nur die gewählte Fläche gezogen, nie mehr die ganze tangentiale Kette rundum.
                result = press_pull_keeping_blend_network(body, faces, self.distance)
                if result is None:
                    result = press_pull(body, faces, self.distance)
                state.bodies[name] = ft.unified(result)
                continue
            if self.tangent_chain and ft.geometry_level() >= 4 and _all_planar(faces):
                # Stufe 4 (Nutzerbild 2026-11-12): eine ebene Seite angeklickt → nur sie wandert, die anschließenden
                # Rundungen behalten ihren Radius, die Nachbarseiten werden länger. Vorher lief die Kette über die
                # Eckrundungen rund um den ganzen Körper und versetzte die komplette Außenwand.
                result = press_pull_keeping_blends(body, faces, self.distance)
            if result is None:
                if self.tangent_chain:
                    faces = tangent_chain(body, faces)
                result = press_pull(body, faces, self.distance)
            if not TopExp_Explorer(result, TopAbs_SOLID).More():
                raise FeatureError("Drücken/Ziehen würde den Körper vollständig entfernen")
            state.bodies[name] = ft.unified(result)


def _face_area(face) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    return props.Mass()


def _plausible_offset(body, result, faces, distance: float, strict: bool) -> bool:
    """Ist das Ergebnis eines Flächenversatzes glaubhaft? Gültiger Volumenkörper, Volumen ändert sich in die
    richtige Richtung und – bei `strict` – ungefähr um Fläche × Abstand. Der Versatz des Geometriekerns liefert an
    verwinkelten Körpern sonst gern Unsinn (negative Riesenvolumen, Nutzerentwurf 2026-10-26)."""
    if result is None or result.IsNull() or not TopExp_Explorer(result, TopAbs_SOLID).More() \
            or not ft.is_valid(result):
        return False
    change = _volume(result) - _volume(body)
    expected = sum(_face_area(face) for face in faces) * distance
    if change * distance <= 0:
        return False                    # gezogen, aber kleiner geworden (oder umgekehrt)
    if strict:
        # gekrümmte Flächen ändern beim Versatz ihre Größe (ein Loch wird enger): großzügige Spanne
        return 0.4 * abs(expected) <= abs(change) <= 2.5 * abs(expected) + 1e-6
    return True


def _offset_closed_form(body, faces, distance: float):
    """Versatz über die Form, die die Flächen umschließen (Bohrung, Tasche, Zapfen …): Flächen entfernen (Lücke
    schließt sich), die umschlossene Form für sich versetzen – an einem einfachen Körper klappt das zuverlässig –
    und wieder einsetzen. None, wenn die Flächen keine geschlossene Form bilden oder der Versatz scheitert."""
    filled = _without_faces(body, faces)
    if filled is None:
        return None
    points = [list(ft.face_point(face)) for face in faces]
    hollow = ft._boolean(BRepAlgoAPI_Cut, filled, body)      # z. B. das Loch als Volumen
    solid = ft._boolean(BRepAlgoAPI_Cut, body, filled)       # z. B. ein Zapfen
    try:
        if _volume(hollow) > 1e-9:
            # die Flächen sind Innenflächen der Form: aus Sicht der Form zeigen sie in die Gegenrichtung
            inner = ft.find_by_points(ft.faces_of(hollow), ft.face_point, points, "Fläche")
            return ft._boolean(BRepAlgoAPI_Cut, filled, offset_faces(hollow, inner, -distance))
        if _volume(solid) > 1e-9:
            outer = ft.find_by_points(ft.faces_of(solid), ft.face_point, points, "Fläche")
            return ft._boolean(BRepAlgoAPI_Fuse, filled, offset_faces(solid, outer, distance))
    except FeatureError:
        return None
    return None


def _face_slab(face, distance: float):
    """Der Körper zwischen einer (auch gekrümmten) Fläche und ihrer um `distance` versetzten Kopie (Aufdicken einer
    einzelnen Fläche – das gelingt dem Geometriekern auch dort, wo der Versatz am ganzen Körper scheitert)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    # auf einer Kopie arbeiten: der Versatz passt sonst Toleranzen der geteilten Kanten im Körper selbst an – das
    # verdarb in Versuchen nachfolgende Schritte am selben Körper (ungültige Ergebnisse)
    face = TopoDS.Face(BRepBuilderAPI_Copy(face).Shape())
    single = BRepOffset_MakeOffset()
    single.Initialize(face, distance, 1e-6, BRepOffset_Skin, False, False, GeomAbs_Intersection, True)
    single.MakeOffsetShape()
    if not single.IsDone():
        return None
    slab = single.Shape()
    if abs(_volume(slab)) <= 1e-9:
        return None
    if _volume(slab) < 0:
        slab.Reverse()
    return slab


def _offset_by_slabs(body, faces, distance: float):
    """Gekrümmtes Gegenstück zum Prisma: je Fläche die Scheibe zwischen Fläche und Versatz anfügen (nach außen)
    bzw. herausschneiden (nach innen). Die Ränder der Scheibe stehen senkrecht auf der Fläche – genau richtig, wenn
    die Nachbarflächen senkrecht anschließen (Wand einer Tasche oder Bohrung zwischen Boden und Deckel)."""
    result = body
    try:
        for face in faces:
            slab = _outward_slab(body, TopoDS.Face(face), distance)
            if slab is None:
                return None
            result = ft._boolean(BRepAlgoAPI_Fuse if distance > 0 else BRepAlgoAPI_Cut, result, slab)
    except Exception:
        return None
    return result


def _outward_slab(body, face, distance: float):
    """Die Scheibe auf der richtigen Seite der Fläche: nach außen (distance > 0) die, die außerhalb des Körpers
    liegt, nach innen die im Körper. Welche Seite der Kern „vorn“ nennt, hängt von der Lage der Flächenachsen ab
    (eine Bohrungswand kann ihre Normale zur Achse oder von ihr weg haben) – deshalb wird nachgemessen statt
    geraten. Scheiben, deren Volumen nicht etwa Fläche × Abstand ist, sind überschlagen (Abstand größer als der
    Krümmungsradius, z. B. eine Bohrung zuziehen über ihre Achse hinaus): dann gibt es keine Scheibe."""
    expected = _face_area(face) * abs(distance)
    best, best_inside = None, None
    for side in (abs(distance), -abs(distance)):
        slab = _face_slab(face, side)
        if slab is None or not 0.3 * expected <= _volume(slab) <= 3.0 * expected + 1e-6:
            continue
        inside = _volume(ft._boolean(BRepAlgoAPI_Common, body, slab)) / _volume(slab)
        # nach außen: möglichst wenig im Körper; nach innen: möglichst viel
        score = inside if distance > 0 else 1.0 - inside
        if best is None or score < best_inside:
            best, best_inside = slab, score
    if best is None or best_inside > 0.5:
        return None
    return best


def _check_offset_radius(face, distance: float) -> None:
    """Ein Zylinder- oder Kugelstück lässt sich zu seiner Achse bzw. Mitte hin höchstens um seinen Radius versetzen
    (eine Bohrung Ø 10 kann um weniger als 5 mm enger werden). Weiter gibt es keine Fläche mehr – Fusion meldet
    dann einen Fehler; der Kern rechnete hier teils trotzdem etwas Glaubhaftes aus."""
    from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Sphere
    surface = BRepAdaptor_Surface(face)
    kind = surface.GetType()
    if kind not in (GeomAbs_Cylinder, GeomAbs_Sphere):
        return
    point, normal = face_middle(face)
    if kind == GeomAbs_Cylinder:
        cylinder = surface.Cylinder()
        axis, origin, radius = cylinder.Axis().Direction(), cylinder.Location(), cylinder.Radius()
        offset = gp_Vec(origin, gp_Pnt(*point))
        radial = offset - gp_Vec(axis.XYZ()) * offset.Dot(gp_Vec(axis.XYZ()))
    else:
        sphere = surface.Sphere()
        radius = sphere.Radius()
        radial = gp_Vec(sphere.Location(), gp_Pnt(*point))
    if radial.Magnitude() < 1e-9:
        return
    # neue Krümmung: zeigt die Außennormale von der Achse weg, wächst der Radius beim Herausziehen
    toward = gp_Vec(*normal).Dot(radial.Normalized())
    if radius + distance * toward <= 1e-6:
        raise FeatureError(f"Diese runde Fläche lässt sich höchstens um {radius:.2f} mm zu ihrer Mitte hin "
                           "versetzen – der Abstand ist zu groß")


def tangent_chain(body, faces: list) -> list:
    """Die Flächen samt allen, die über glatte (tangentiale) Kanten an sie anschließen – auch über mehrere Stufen
    (Rundung → Seitenfläche → nächste Rundung …), wie Fusions „Tangentiale Kette“. Scharfe Kanten und Nähte einer
    Fläche mit sich selbst trennen die Kette."""
    sharp_edges = ft._sharp_edges(body)
    all_faces = ft.faces_of(body)
    chain = list(faces)
    todo = list(faces)
    while todo:
        face = todo.pop()
        for edge in ft.unique_edges(face):
            if BRep_Tool.IsClosed_s(TopoDS.Edge(edge), TopoDS.Face(face)) \
                    or any(edge.IsSame(other) for other in sharp_edges):
                continue
            for neighbour in all_faces:
                if any(neighbour.IsSame(known) for known in chain):
                    continue
                if any(edge.IsSame(other) for other in ft.unique_edges(neighbour)):
                    chain.append(neighbour)
                    todo.append(neighbour)
    return chain


def _all_planar(faces: list) -> bool:
    return bool(faces) and all(BRepAdaptor_Surface(TopoDS.Face(face)).GetType() == GeomAbs_Plane for face in faces)


def pull_faces(body, faces: list, chain: bool, level: int) -> list:
    """Die Flächen, die Drücken/Ziehen tatsächlich verschiebt (für die Hervorhebung in der Ansicht): ab Stufe 4 bei
    ebenen Flächen nur diese, sonst mit tangentialer Kette (Stufe 5 ebenso: ebene Seiten ziehen nie die Kette mit)."""
    if not chain or (level >= 4 and _all_planar(faces)):
        return list(faces)
    return tangent_chain(body, faces)


def _plane_of(face):
    """(Punkt, Normale) der ebenen Trägerfläche, Normale in Richtung der Flächenausrichtung (nach außen)."""
    plane = BRepAdaptor_Surface(TopoDS.Face(face)).Plane()
    normal = plane.Axis().Direction()
    if face.Orientation() == TopAbs_REVERSED:
        normal = normal.Reversed()
    return plane.Location(), normal


def _on_plane(face, point, normal, tolerance: float = 1e-6) -> bool:
    """Liegt die (ebene) Fläche in der Ebene durch `point` mit Normale `normal` (Richtung egal)?"""
    surface = BRepAdaptor_Surface(TopoDS.Face(face))
    if surface.GetType() != GeomAbs_Plane:
        return False
    plane = surface.Plane()
    if abs(abs(plane.Axis().Direction().Dot(normal)) - 1) > 1e-9:
        return False
    return abs(gp_Vec(point, plane.Location()).Dot(gp_Vec(normal))) <= tolerance


def _blends_at(body, faces: list) -> list | None:
    """Die Rundungen, die glatt an die gewählten ebenen Flächen anschließen, als (Radius, Ebene der Nachbarfläche
    auf der anderen Seite). None, wenn es keine gibt oder eine nicht von dieser einfachen Art ist (keine
    Zylinderrundung zwischen zwei Ebenen) – dann bleibt es beim bisherigen Weg."""
    sharp = ft._sharp_edges(body)
    all_faces = ft.faces_of(body)
    def neighbours_over(face, edge):
        return [other for other in all_faces if not other.IsSame(face)
                and any(edge.IsSame(e) for e in ft.unique_edges(other))]
    found, seen = [], []
    for face in faces:
        for edge in ft.unique_edges(face):
            if any(edge.IsSame(other) for other in sharp):
                continue
            for blend in neighbours_over(face, edge):
                if any(blend.IsSame(known) for known in seen):
                    continue
                seen.append(blend)
                surface = BRepAdaptor_Surface(TopoDS.Face(blend))
                if surface.GetType() != GeomAbs_Cylinder:
                    return None             # z. B. Kugel-/Torusecke oder Freiform: nicht nachbauen
                # die andere glatte Nachbarfläche der Rundung (nicht die gewählte)
                others = [other for blend_edge in ft.unique_edges(blend)
                          if not BRep_Tool.IsClosed_s(TopoDS.Edge(blend_edge), TopoDS.Face(blend))
                          and not any(blend_edge.IsSame(s) for s in sharp)
                          for other in neighbours_over(blend, blend_edge)
                          if not any(other.IsSame(chosen) for chosen in faces)]
                if len(others) != 1 or BRepAdaptor_Surface(TopoDS.Face(others[0])).GetType() != GeomAbs_Plane:
                    return None
                found.append((surface.Cylinder().Radius(), *_plane_of(others[0])))
    return found or None


def press_pull_keeping_blends(body, faces: list, distance: float):
    """Drücken/Ziehen einer ebenen Seite mit angrenzenden Eckrundungen, wie man es erwartet: die Rundungen werden
    entfernt (scharfe Ecken), die Seite wird verschoben, dann werden dieselben Ecken mit demselben Radius neu
    gerundet. So wandert nur die gewählte Seite; die Nachbarseiten werden länger bzw. kürzer.

    None, wenn das nicht passt (keine solchen Rundungen, Entfernen/Runden scheitert) – der Aufrufer nimmt dann den
    bisherigen Weg."""
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.TopExp import TopExp
    from OCP.collections import IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher
    blends = _blends_at(body, faces)
    if blends is None:
        return None
    planes = [_plane_of(face) for face in faces]
    try:
        sharp_body = remove_faces(body, [blend for blend in _blend_faces(body, faces)])
        # die gewählten Flächen im scharfen Körper wiederfinden (sie sind nur bis zur alten Ecke verlängert)
        moved = [face for face in ft.faces_of(sharp_body) if any(_on_plane(face, p, n) for p, n in planes)]
        if not moved:
            return None
        pulled = press_pull(sharp_body, moved, distance)
        pulled = ft.unified(pulled)
        # die neuen Ecken: Kanten zwischen einer verschobenen Seite und der Nachbarebene einer früheren Rundung
        shifted = [(p.Translated(gp_Vec(n) * distance), n) for p, n in planes]
        edge_faces = IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher()
        TopExp.MapShapesAndAncestors_s(pulled, TopAbs_EDGE, TopAbs_FACE, edge_faces)
        fillet = BRepFilletAPI_MakeFillet(pulled)
        added = 0
        for index in range(1, edge_faces.Size() + 1):
            pair = list(edge_faces.FindFromIndex(index))
            if len(pair) != 2:
                continue
            for first, second in (pair, pair[::-1]):
                if not any(_on_plane(first, p, n) for p, n in shifted):
                    continue
                radius = next((r for r, p, n in blends if _on_plane(second, p, n)), None)
                if radius is not None:
                    fillet.Add(radius, TopoDS.Edge(edge_faces.FindKey(index)))
                    added += 1
                    break
        if added == 0:
            return None
        fillet.Build()
        if not fillet.IsDone():
            return None
        result = fillet.Shape()
    except (FeatureError, Exception):
        return None
    if not ft.is_valid(result) or not TopExp_Explorer(result, TopAbs_SOLID).More():
        return None
    # glaubhaft: Volumen ändert sich in Zugrichtung
    if (_volume(result) - _volume(body)) * distance <= 0:
        return None
    return result


def _smooth_neighbours(body, face, sharp: list, all_faces: list) -> list:
    """Die Flächen, die über eine glatte (tangentiale) Kante an `face` grenzen; Nähte der Fläche zählen nicht."""
    found = []
    for edge in ft.unique_edges(face):
        if BRep_Tool.IsClosed_s(TopoDS.Edge(edge), TopoDS.Face(face)) or any(edge.IsSame(s) for s in sharp):
            continue
        for other in all_faces:
            if other.IsSame(face) or any(other.IsSame(known) for known in found):
                continue
            if any(edge.IsSame(e) for e in ft.unique_edges(other)):
                found.append(other)
    return found


def press_pull_keeping_blend_network(body, faces: list, distance: float):
    """Geometriestufe 5 (Nutzer 2026-11-18: „er macht immer gleich automatisch die ganzen Seiten von einem Körper
    groß, wenn ich nur eine Seite länger ziehen will“): Drücken/Ziehen ebener Seiten eines gerundeten Körpers wie in
    Fusion – nur die gewählten Seiten wandern, alle Rundungen behalten ihren Radius, die Nachbarseiten werden länger.

    Anders als `press_pull_keeping_blends` (nur einzelne Zylinderrundungen zwischen zwei Ebenen) wird das ganze
    Rundungsnetz der tangentialen Kette nachgebaut, auch Kugel- und Torusecken, an denen mehrere Rundungen
    zusammenlaufen (dort gab der alte Weg auf, und die tangentiale Kette versetzte rundum alle Seiten):
      1. alle Rundungsflächen der Kette entfernen (scharfer Körper); je Zylinderrundung Radius + ihre zwei Ebenen merken
      2. die gewählten Seiten verschieben
      3. dieselben Kanten mit denselben Radien in einem Zug neu runden – die Ecken entstehen dabei von selbst
    None, wenn das nicht sicher passt (andere Rundungsarten, Entfernen/Runden scheitert, Ergebnis unglaubhaft)."""
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.GeomAbs import GeomAbs_Sphere, GeomAbs_Torus
    from OCP.TopExp import TopExp
    from OCP.collections import IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher
    sharp = ft._sharp_edges(body)
    all_faces = ft.faces_of(body)
    chain = tangent_chain(body, faces)
    blends = [face for face in chain if not any(face.IsSame(chosen) for chosen in faces)
              and BRepAdaptor_Surface(TopoDS.Face(face)).GetType() != GeomAbs_Plane]
    if not blends:
        return None                 # nichts gerundet: das gewöhnliche Drücken/Ziehen trifft es genau
    records = []                    # (Radius, (Punkt, Normale) der einen Ebene, … der anderen)
    for blend in blends:
        kind = BRepAdaptor_Surface(TopoDS.Face(blend)).GetType()
        if kind in (GeomAbs_Sphere, GeomAbs_Torus):
            continue                # Eckstück: entsteht beim Neurunden der angrenzenden Kanten wieder
        if kind != GeomAbs_Cylinder:
            return None             # Freiform- oder Kegelübergang: nicht sicher nachzubauen
        planes = [other for other in _smooth_neighbours(body, blend, sharp, all_faces)
                  if BRepAdaptor_Surface(TopoDS.Face(other)).GetType() == GeomAbs_Plane]
        if len(planes) != 2:
            return None             # z. B. Rundung zwischen Rundungen (variable Kette): lieber nicht anfassen
        records.append((BRepAdaptor_Surface(TopoDS.Face(blend)).Cylinder().Radius(),
                        _plane_of(planes[0]), _plane_of(planes[1])))
    if not records:
        return None
    chosen_planes = [_plane_of(face) for face in faces]
    try:
        sharp_body = remove_faces(body, blends)
        moved = [face for face in ft.faces_of(sharp_body) if any(_on_plane(face, p, n) for p, n in chosen_planes)]
        if not moved:
            return None
        pulled = ft.unified(press_pull(sharp_body, moved, distance))

        def placed(plane):
            # die gewählten Ebenen liegen nach dem Verschieben um `distance` weiter außen
            point, normal = plane
            if any(_on_plane_point(point, p, n) for p, n in chosen_planes):
                return point.Translated(gp_Vec(normal) * distance), normal
            return plane

        targets = [(radius, placed(first), placed(second)) for radius, first, second in records]
        edge_faces = IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher()
        TopExp.MapShapesAndAncestors_s(pulled, TopAbs_EDGE, TopAbs_FACE, edge_faces)
        fillet = BRepFilletAPI_MakeFillet(pulled)
        added = 0
        for index in range(1, edge_faces.Size() + 1):
            pair = list(edge_faces.FindFromIndex(index))
            if len(pair) != 2:
                continue
            radius = next((r for r, (p1, n1), (p2, n2) in targets
                           if (_on_plane(pair[0], p1, n1) and _on_plane(pair[1], p2, n2))
                           or (_on_plane(pair[0], p2, n2) and _on_plane(pair[1], p1, n1))), None)
            if radius is not None:
                fillet.Add(radius, TopoDS.Edge(edge_faces.FindKey(index)))
                added += 1
        if added == 0:
            return None
        fillet.Build()
        if not fillet.IsDone():
            return None
        result = fillet.Shape()
    except Exception:
        return None
    if not ft.is_valid(result) or not TopExp_Explorer(result, TopAbs_SOLID).More():
        return None
    if (_volume(result) - _volume(body)) * distance <= 0:
        return None                 # Volumen muss sich in Zugrichtung ändern
    if _grew_sideways(body, result, chosen_planes, distance):
        return None
    return result


def _on_plane_point(point, plane_point, normal, tolerance: float = 1e-6) -> bool:
    """Liegt `point` in der Ebene durch `plane_point` mit Normale `normal`?"""
    return abs(gp_Vec(plane_point, point).Dot(gp_Vec(normal))) <= tolerance


def _grew_sideways(body, result, planes: list, distance: float) -> bool:
    """Hat sich der Hüllquader auch quer zu den gezogenen Seiten verändert? Genau das war der Fehler, den Stufe 5
    behebt (eine Seite gezogen → der Körper wurde rundum größer). Achsen, entlang derer eine gewählte Seite zeigt,
    dürfen sich um den Abstand ändern; die übrigen nicht (Spielraum für Toleranzen des Hüllquaders)."""
    old, new = _bounds(body), _bounds(result)
    margin = 0.02 + 1e-4 * math.dist(old[:3], old[3:])
    free = set()
    for _point, normal in planes:
        for axis, value in enumerate((normal.X(), normal.Y(), normal.Z())):
            if abs(value) > 1e-6:
                free.add(axis)
    return any(abs(new[i] - old[i]) > margin or abs(new[i + 3] - old[i + 3]) > margin
               for i in range(3) if i not in free)


def _blend_faces(body, faces: list) -> list:
    """Die Rundungsflächen, die über glatte Kanten direkt an die gewählten Flächen grenzen."""
    sharp = ft._sharp_edges(body)
    result = []
    for face in faces:
        for edge in ft.unique_edges(face):
            if any(edge.IsSame(other) for other in sharp):
                continue
            for other in ft.faces_of(body):
                if other.IsSame(face) or any(other.IsSame(known) for known in result):
                    continue
                if any(edge.IsSame(e) for e in ft.unique_edges(other)):
                    result.append(other)
    return result


def _is_blend(body, faces) -> bool:
    """Ist eine der Flächen eine Rundung, d. h. schließt sie über eine Kante glatt (tangential) an eine Nachbarfläche
    an? Nahtkanten einer Fläche mit sich selbst zählen nicht."""
    sharp_edges = ft._sharp_edges(body)
    for face in faces:
        for edge in ft.unique_edges(face):
            if BRep_Tool.IsClosed_s(TopoDS.Edge(edge), TopoDS.Face(face)):
                continue                    # Naht der Fläche mit sich selbst
            if not any(edge.IsSame(other) for other in sharp_edges):
                return True
    return False


def press_pull(body, faces: list, distance: float):
    """Drücken/Ziehen wie in Fusion: die Flächen wandern um `distance` längs ihrer Normalen (+ nach außen), die
    Nachbarflächen laufen mit – auch an Ecken, wo eine Nachbarfläche schräg steht (Nutzervideo 2026-10-26: Ecken
    blieben offen). Es klappt ganz oder gar nicht: nichts Glaubhaftes gefunden → Fehler, Körper unverändert.

    Wege nacheinander, der erste glaubhafte gewinnt:
      1. Versatz des Geometriekerns am ganzen Körper (Nachbarn verlängert, wie Fusion)
      2. ebene Flächen: Prisma über der Fläche anfügen bzw. herausschneiden (Nachbarn senkrecht = gleiches Ergebnis)
      3. umschlossene Formen (Bohrung, Zapfen): die Form für sich versetzen und wieder einsetzen
      4. gekrümmte Flächen: Scheibe zwischen Fläche und Versatz anfügen bzw. herausschneiden
    """
    planar = all(sketch.face_frame(face) is not None for face in faces)
    for face in faces:
        _check_offset_radius(face, distance)
    try:
        result = offset_faces(body, faces, distance)
    except FeatureError:
        result = None
    # am ganzen Körper nur streng geprüft übernehmen; bei ebenen Flächen liefert das Prisma sonst dasselbe sicherer
    if _plausible_offset(body, result, faces, distance, strict=True):
        return result
    if planar:
        result = body
        for face in faces:
            frame = sketch.face_frame(face)
            # Prisma über der Fläche: nach außen wird es angefügt, nach innen herausgeschnitten
            prism = BRepPrimAPI_MakePrism(face, gp_Vec(*frame[3:6]) * distance).Shape()
            result = ft._boolean(BRepAlgoAPI_Fuse if distance > 0 else BRepAlgoAPI_Cut, result, prism)
        if not TopExp_Explorer(result, TopAbs_SOLID).More():
            raise FeatureError("Drücken/Ziehen würde den Körper vollständig entfernen")
        return result
    # nur für Bohrungen, Taschen, Zapfen: eine Rundung (tangential an ihre Nachbarn) umschließt keine Form –
    # dort „schließt“ das Entfernen nur die Ecke, und der Versatz der Ecke ergab viel zu viel Material
    result = None if _is_blend(body, faces) else _offset_closed_form(body, faces, distance)
    # streng prüfen: an einer Eckrundung „schließt“ das Entfernen der Fläche nur die Ecke, und der Versatz dieser
    # Ecke ergab das Achtfache der erwarteten Menge (Nutzerentwurf, Rundung r = 3 mm, +1 mm → +780 statt ≈ 90 mm³)
    if _plausible_offset(body, result, faces, distance, strict=True):
        return result
    result = _offset_by_slabs(body, faces, distance)
    if _plausible_offset(body, result, faces, distance, strict=False):
        return result
    raise FeatureError("Diese Fläche lässt sich nicht um den Abstand versetzen – der Abstand ist zu groß für die "
                       "umgebende Form oder die Nachbarflächen lassen sich nicht verlängern")


@dataclass
class Draft(Feature):
    """Entformungsschräge: neigt Seitenflächen um einen Winkel gegen die Entformungsrichtung.

    Ohne Auswahl werden alle ebenen Flächen geneigt, die parallel zur Richtung stehen.
    Die neutrale Ebene (dort bleibt der Umriss, wie er ist) liegt am Fuß oder am Kopf des Körpers.
    """

    body: str = ALL_BODIES
    angle: float = 3.0
    axis: str = "Z"
    neutral: str = DRAFT_NEUTRAL[0]
    face_points: list = field(default_factory=list)     # Merkpunkte der gewählten Flächen

    require_pick: bool = False  # neu angelegt: erst mit gewählten Flächen wirksam
    sides: str = "Eine Seite"   # DRAFT_SIDES
    angle2: float = 3.0         # Winkel der zweiten Seite (nur „Zwei Seiten“)

    KIND = "Schräge"

    def parameters(self) -> list:
        return [item for item in super().parameters() if item.name != "require_pick"]

    def _two_sided(self, body, faces, pull, neutral, height, index):
        """Symmetrisch bzw. zwei Seiten: Wände an der neutralen Ebene teilen, jede Hälfte von ihr weg neigen."""
        return _draft_two_sided(self, body, faces, pull, neutral, height, index)

    def apply(self, state: BuildState) -> None:
        if self.require_pick and not self.face_points:
            raise FeatureError(ft.PICK_FACES_MESSAGE)
        if self.axis not in AXES or self.neutral not in DRAFT_NEUTRAL:
            raise FeatureError("Achse oder neutrale Ebene unbekannt")
        if not 0 < abs(self.angle) < 60:
            raise FeatureError("Der Winkel muss zwischen 0 und 60 Grad liegen")
        if self.sides not in DRAFT_SIDES:
            raise FeatureError(f"Unbekannte Seitenwahl '{self.sides}'")
        if self.sides == DRAFT_SIDES[2] and not 0 < abs(self.angle2) < 60:
            raise FeatureError("Der zweite Winkel muss zwischen 0 und 60 Grad liegen")
        pull = gp_Dir(*AXES[self.axis])
        index = "XYZ".index(self.axis)
        names = ft.select_bodies(state, self.body)
        if self.face_points:
            names = names[:1]       # gewählte Flächen gehören zu einem Körper
        for name in names:
            body = state.bodies[name]
            bounds = _bounds(body)
            height = bounds[index] if self.neutral == DRAFT_NEUTRAL[0] else bounds[index + 3] \
                if self.neutral == DRAFT_NEUTRAL[1] else (bounds[index] + bounds[index + 3]) / 2
            origin = [0.0, 0.0, 0.0]
            origin[index] = height
            neutral = gp_Pln(gp_Pnt(*origin), pull)
            if self.face_points:
                faces = ft.find_by_points(ft.faces_of(body), ft.face_point, self.face_points, "Fläche")
            else:
                faces = [face for face in ft.faces_of(body) if _stands_along(face, pull)]
            if not faces:
                raise FeatureError("Es gibt keine Fläche, die sich in dieser Richtung neigen lässt")
            if self.sides != DRAFT_SIDES[0]:
                state.bodies[name] = self._two_sided(body, faces, pull, neutral, height, index)
                continue
            # Die Flächen kippen um ihre Schnittlinie mit der neutralen Ebene: mit dem Fuß als
            # neutraler Ebene wird der Kopf schmaler, mit dem Kopf der Fuß breiter
            angle = math.radians(self.angle)

            def drafted(chosen: list):
                """Körper mit diesen Wänden geneigt; None, wenn der Kern das nicht schafft."""
                try:
                    maker = BRepOffsetAPI_DraftAngle(body)
                    for face in chosen:
                        maker.Add(TopoDS.Face(face), pull, angle, neutral)
                        if not maker.AddDone():
                            return None
                    maker.Build()
                    shape = maker.Shape() if maker.IsDone() else None
                except Exception:
                    return None
                return shape if shape is not None and ft.is_valid(shape) else None

            if self.face_points:
                result = drafted(faces)
                if result is None:
                    raise FeatureError("Die Schräge ließ sich mit diesem Winkel nicht bilden "
                                       "(nur ebene Flächen und Zylinder; angrenzende Rundungen stören)")
            else:
                # ohne Auswahl („alle Seitenwände“): erst alle auf einmal; geht das nicht (z. B. Wände neben einer
                # Rundung), Wand für Wand dazunehmen und nur behalten, was der Kern noch neigen kann
                result = drafted(faces)
                if result is None:
                    accepted = []
                    for face in faces:
                        if drafted([*accepted, face]) is not None:
                            accepted.append(face)
                    result = drafted(accepted) if accepted else None
                if result is None:
                    raise FeatureError("Keine der Seitenwände lässt sich neigen (z. B. wegen angrenzender Rundungen)")
            state.bodies[name] = result


def _draft_two_sided(feature, body, faces, pull: gp_Dir, neutral: gp_Pln, height: float, index: int):
    """Schräge nach beiden Seiten der neutralen Ebene (Trennebene, wie Fusion „Symmetrisch“/„Zwei Seiten“).

    Der Körper wird an der Ebene in zwei Teile geschnitten; jeder Teil wird wie eine einseitige Schräge mit der
    neutralen Ebene als Fuß geneigt (oben in Entformungsrichtung, unten in Gegenrichtung) und danach wieder
    vereinigt. Die Wände nur zu teilen genügt nicht: beide Hälften behalten dieselbe geometrische Ebene, die der
    Kern einmal kippt – die obere Hälfte lief dann einfach mit (Runde 96)."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeHalfSpace
    planes = [BRepAdaptor_Surface(TopoDS.Face(face)).Plane() for face in faces
              if BRepAdaptor_Surface(TopoDS.Face(face)).GetType() == GeomAbs_Plane]
    if not planes:
        raise FeatureError("Die zweiseitige Schräge geht nur an ebenen Wänden")
    plane_face = BRepBuilderAPI_MakeFace(neutral, -1e5, 1e5, -1e5, 1e5).Face()
    location = neutral.Location()
    up = gp_Vec(pull.XYZ())
    second = feature.angle if feature.sides == DRAFT_SIDES[1] else feature.angle2
    parts = []
    for side, direction, angle in ((1.0, pull, feature.angle), (-1.0, pull.Reversed(), second)):
        inside = BRepPrimAPI_MakeHalfSpace(plane_face, location.Translated(up * side)).Solid()
        part = ft._boolean(BRepAlgoAPI_Common, body, inside)
        if part is None or part.IsNull() or not TopExp_Explorer(part, TopAbs_SOLID).More():
            continue                        # die Ebene liegt am Rand: auf dieser Seite gibt es nichts
        maker = BRepOffsetAPI_DraftAngle(part)
        added = 0
        for face in ft.faces_of(part):
            surface = BRepAdaptor_Surface(TopoDS.Face(face))
            if surface.GetType() != GeomAbs_Plane:
                continue
            own = surface.Plane()
            if not any(own.Axis().IsParallel(other.Axis(), 1e-6) and other.Distance(own.Location()) < 1e-6
                       for other in planes):
                continue
            maker.Add(TopoDS.Face(face), direction, math.radians(angle), neutral)
            if not maker.AddDone():
                raise FeatureError("Die Schräge ließ sich mit diesem Winkel nicht bilden")
            added += 1
        if added:
            maker.Build()
            if not maker.IsDone():
                raise FeatureError("Die zweiseitige Schräge ließ sich nicht bilden")
            part = maker.Shape()
        parts.append(part)
    if not parts:
        raise FeatureError("Die neutrale Ebene schneidet den Körper nicht")
    result = parts[0] if len(parts) == 1 else ft._boolean(BRepAlgoAPI_Fuse, parts[0], parts[1])
    result = ft.unified(result)
    if not ft.is_valid(result):
        raise FeatureError("Die zweiseitige Schräge ergab keinen gültigen Körper")
    return result


def _stands_along(face, direction: gp_Dir) -> bool:
    """Ist die Fläche eben und steht sie parallel zur Richtung (also eine „Seitenwand“)?"""
    surface = BRepAdaptor_Surface(TopoDS.Face(face))
    return surface.GetType() == GeomAbs_Plane and abs(surface.Plane().Axis().Direction().Dot(direction)) < 1e-6


@dataclass
class ImportedStep(Feature):
    """Übernimmt die Volumenkörper einer STEP-Datei als eigene, weiter bearbeitbare Körper.

    Gemerkt wird nur der Pfad; die Datei muss beim Öffnen des Entwurfs noch vorhanden sein.
    """

    source: str = ""        # Pfad der STEP-Datei

    KIND = "STEP-Import"

    def apply(self, state: BuildState) -> None:
        try:
            solids = exchange.read_step(self.source)
        except exchange.ExchangeError as error:
            raise FeatureError(str(error)) from error
        # Farben aus der Datei übernehmen; das Programm kennt feste Farben, also jeweils die ähnlichste
        for solid, (body_colour, painted) in zip(solids, exchange.step_colours(self.source)):
            name = state.add_body(solid)
            if body_colour is not None:
                state.colors[name] = nearest_colour(body_colour)
            if painted:
                state.face_colors[name] = [(ft.face_point(face), nearest_colour(colour)) for face, colour in painted]


# Regelgewinde nach ISO: Nenndurchmesser -> Steigung (mm)
ISO_PITCHES = {1: 0.25, 1.2: 0.25, 1.6: 0.35, 2: 0.4, 2.5: 0.45, 3: 0.5, 4: 0.7, 5: 0.8, 6: 1.0, 8: 1.25,
               10: 1.5, 12: 1.75, 14: 2.0, 16: 2.0, 20: 2.5, 24: 3.0, 30: 3.5, 36: 4.0, 42: 4.5, 48: 5.0,
               56: 5.5, 64: 6.0}
_THREAD_TURNS_LIMIT = 150       # mehr Gänge rechnet der Geometriekern nicht in vertretbarer Zeit


def _thread_label(nominal: float, pitch: float) -> str:
    return f"M{nominal:g} × {pitch:g}".replace(".", ",")


# Wählbare Normgrößen: Regelgewinde und gängige Feingewinde -> Steigung in mm
THREAD_PITCHES = {_thread_label(nominal, pitch): pitch for nominal, pitch in ISO_PITCHES.items()}
THREAD_PITCHES.update({_thread_label(nominal, pitch): pitch for nominal, pitch in
                       ((8, 1.0), (10, 1.0), (10, 1.25), (12, 1.25), (12, 1.5), (16, 1.5), (20, 1.5), (24, 2.0))})
THREAD_SIZES = ("Automatisch (nach Durchmesser)", *sorted(THREAD_PITCHES, key=lambda label: (
    float(label[1:].split(" × ")[0].replace(",", ".")), -THREAD_PITCHES[label])))


TAP_OPTIONS = ("Ohne Gewinde", *THREAD_SIZES)     # Wahl bei der Bohrung: ohne, automatisch oder eine Normgröße


def iso_pitch(diameter: float) -> float:
    """Steigung des Regelgewindes, dessen Nenndurchmesser dem Durchmesser am nächsten liegt."""
    return ISO_PITCHES[min(ISO_PITCHES, key=lambda nominal: abs(nominal - diameter))]


@dataclass
class Thread(Feature):
    """Schneidet ein Gewinde in eine Zylinderfläche: außen auf einem Bolzen oder innen in einer Bohrung.

    Die Gewinderille wird wirklich modelliert (Dreiecksprofil entlang einer Schraubenlinie).
    Steigung 0 wählt das ISO-Regelgewinde zum Durchmesser; Länge 0 bedeutet die ganze Fläche.
    """

    body: str = ALL_BODIES
    pitch: float = 0.0
    length: float = 0.0
    face_points: list = field(default_factory=list)     # Merkpunkt der gewählten Zylinderfläche
    size: str = THREAD_SIZES[0]     # Normgröße; sie legt die Steigung fest, wenn keine eigene eingetragen ist
    hand: str = "Rechts"            # Gewinderichtung wie Fusion: Rechts- oder Linksgewinde (THREAD_HANDS, Runde 96)

    KIND = "Gewinde"

    def chosen_pitch(self, diameter: float) -> float:
        """Die Steigung: eigene Angabe, sonst die der gewählten Normgröße, sonst das Regelgewinde zum Durchmesser."""
        if self.pitch > 0:
            return self.pitch
        if self.size in THREAD_PITCHES:
            return THREAD_PITCHES[self.size]
        return iso_pitch(diameter)

    def apply(self, state: BuildState) -> None:
        if self.pitch < 0 or self.length < 0:
            raise FeatureError("Steigung und Länge dürfen nicht negativ sein")
        if self.size != THREAD_SIZES[0] and self.size not in THREAD_PITCHES:
            raise FeatureError(f"Unbekannte Gewindegröße '{self.size}'")
        name = ft.select_bodies(state, self.body)[0]
        body = state.bodies[name]
        face = self._cylinder_face(body)
        surface = BRepAdaptor_Surface(face)
        cylinder = surface.Cylinder()
        radius = cylinder.Radius()
        pitch = self.chosen_pitch(2 * radius)
        inside = face.Orientation() == TopAbs_REVERSED         # Bohrung: das Material liegt außen
        depth = pitch * (0.5413 if inside else 0.6134)          # Gewindetiefe nach ISO
        if not inside and depth >= radius * 0.9:
            raise FeatureError("Die Steigung ist für diesen Durchmesser zu groß")
        # Bereich der Fläche entlang der Zylinderachse; die Rille läuft an freien Enden über die Fläche hinaus
        low, high = sorted((surface.FirstVParameter(), surface.LastVParameter()))
        start, end = low - pitch, high + pitch
        if 0 < self.length < high - low:
            end = low + self.length
        turns = (end - start) / pitch
        if turns > _THREAD_TURNS_LIMIT:
            raise FeatureError(f"Zu viele Gewindegänge ({turns:.0f}) – Steigung vergrößern oder Länge begrenzen")
        targets = List_TopoDS_Shape()
        targets.Append(body)
        cut = BRepAlgoAPI_Cut()
        cut.SetArguments(targets)
        # endet das Gewinde vor dem Ende der Fläche, läuft die Rille dort aus
        fades = 0 < self.length < high - low
        if self.hand not in THREAD_HANDS:
            raise FeatureError(f"Unbekannte Gewinderichtung '{self.hand}'")
        groove = _thread_groove(cylinder.Position(), radius, pitch, depth, start, end, inside, fades)
        if self.hand == THREAD_HANDS[1]:
            # Linksgewinde: das Spiegelbild der Rechtsrille an einer Ebene durch die Achse
            position = cylinder.Position()
            mirror = gp_Trsf()
            mirror.SetMirror(gp_Ax2(position.Location(), position.XDirection()))
            mirrored = List_TopoDS_Shape()
            for piece in groove:
                mirrored.Append(BRepBuilderAPI_Transform(piece, mirror, True).Shape())
            groove = mirrored
        cut.SetTools(groove)
        cut.SetRunParallel(not guard.in_child())    # parallel deutlich schneller, im Probelauf-Kind seriell
        cut.Build()
        result = cut.Shape() if cut.IsDone() else None
        # Der Schnitt muss Material abgetragen haben, ohne den Körper zu zerstören
        before = _volume(body)
        if (result is None or result.IsNull() or not ft.is_valid(result)
                or not 0.3 * before < _volume(result) < before * (1 - 1e-6)):
            raise FeatureError("Das Gewinde ließ sich an dieser Fläche nicht schneiden")
        state.bodies[name] = result

    def _cylinder_face(self, body):
        """Die gewählte Zylinderfläche; ohne Auswahl die größte Zylinderfläche des Körpers."""
        faces = ft.faces_of(body)
        if self.face_points:
            chosen = ft.find_by_points(faces, ft.face_point, self.face_points[:1], "Fläche")
        else:
            round_faces = [f for f in faces if BRepAdaptor_Surface(TopoDS.Face(f)).GetType() == GeomAbs_Cylinder]
            chosen = sorted(round_faces, key=_area, reverse=True)[:1]
        if not chosen or BRepAdaptor_Surface(TopoDS.Face(chosen[0])).GetType() != GeomAbs_Cylinder:
            raise FeatureError("Für das Gewinde muss eine Zylinderfläche gewählt sein")
        return TopoDS.Face(chosen[0])


def _volume(shape) -> float:
    properties = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, properties)
    return properties.Mass()


def _area(face) -> float:
    properties = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, properties)
    return properties.Mass()


_THREAD_PIECES_PER_TURN = 2     # die Rille wird in Stücken von einer halben Windung gebaut


def _helix_band(position, radius: float, pitch: float, low: float, high: float, start: float, width: float):
    """Geschlossenes Band der Breite `width` auf der Zylinderfläche, das der Schraubenlinie folgt.

    `low`/`high` sind die Drehwinkel (Bogenmaß) an den Enden; beim Winkel 0 liegt die Bandmitte
    auf der Höhe `start`. In der (Winkel, Höhe)-Abwicklung des Zylinders ist das Band ein Parallelogramm.
    """
    surface = Geom_CylindricalSurface(position, radius)

    def corner(angle: float, side: float) -> gp_Pnt2d:
        return gp_Pnt2d(angle, start + pitch * angle / (2 * math.pi) + side * width / 2)

    corners = [corner(low, -1), corner(high, -1), corner(high, 1), corner(low, 1)]
    maker = BRepBuilderAPI_MakeWire()
    for first, second in zip(corners, corners[1:] + corners[:1]):
        line = Geom2d_Line(first, gp_Dir2d(second.X() - first.X(), second.Y() - first.Y()))
        maker.Add(BRepBuilderAPI_MakeEdge(line, surface, 0.0, first.Distance(second)).Edge())
    wire = maker.Wire()
    BRepLib.BuildCurves3d_s(wire)
    return wire


def _thread_groove(position, radius: float, pitch: float, depth: float, start: float, end: float,
                   inside: bool, runout: bool = False) -> List_TopoDS_Shape:
    """Die Gewinderille als Liste kurzer Volumenstücke entlang der Schraubenlinie.

    Jedes Stück verbindet ein breites Band knapp außerhalb des Materials mit einem schmalen
    Band am Gewindegrund (trapezförmiger Querschnitt, Flankenwinkel rund 60°). In einem Stück
    über viele Windungen gebaut, schneidet der Geometriekern die Rille unzuverlässig aus –
    in Stücken von einer halben Windung klappt es.

    Mit `runout` läuft die Rille auf der letzten Windung aus: sie wird dort in Viertelwindungen gebaut,
    jede flacher und schmaler als die vorige, statt mit voller Tiefe abzubrechen.
    """
    # Die Grundseite steht etwas über die Fläche hinaus, bleibt aber schmaler als eine Steigung
    excess = 0.25 * depth
    wide, narrow = pitch * 0.75 * (1 + excess / depth), pitch * 0.04
    base, tip = (radius - excess, radius + depth) if inside else (radius + excess, radius - depth)
    total = (end - start) / pitch * 2 * math.pi
    step = 2 * math.pi / _THREAD_PIECES_PER_TURN
    pieces = List_TopoDS_Shape()
    angle = 0.0
    while angle < total - 1e-9:
        remaining = total - angle
        piece_wide, piece_tip, piece_step = wide, tip, step
        if runout and remaining <= 2 * math.pi + 1e-9:
            # Auslauf: Anteil der vollen Tiefe, der in der Mitte dieses Stücks noch übrig ist
            piece_step = step / 2
            share = max(0.12, (remaining - piece_step / 2) / (2 * math.pi))
            piece_tip = radius + depth * share if inside else radius - depth * share
            piece_wide = narrow + (wide - narrow) * share
        following = min(angle + piece_step, total)
        try:
            maker = BRepOffsetAPI_ThruSections(True, True)      # Volumen mit geraden Flanken
            maker.AddWire(_helix_band(position, base, pitch, angle, following, start, piece_wide))
            maker.AddWire(_helix_band(position, piece_tip, pitch, angle, following, start, narrow))
            maker.CheckCompatibility(False)
            maker.Build()
            pieces.Append(maker.Shape())
        except Exception as error:
            raise FeatureError("Die Gewinderille ließ sich nicht bilden") from error
        angle = following
    return pieces


def _bounds(shape) -> tuple[float, ...]:
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box)
    low, high = box.CornerMin(), box.CornerMax()
    return low.X(), low.Y(), low.Z(), high.X(), high.Y(), high.Z()


def _is_hollowed(result, body) -> bool:
    """Ist `result` ein brauchbar ausgehöhlter `body`: gültig, leichter und nicht größer geworden?"""
    if result is None or not ft.is_valid(result):
        return False
    if not 0 < _volume(result) < _volume(body) * (1 - 1e-9):
        return False
    inner, outer = _bounds(result), _bounds(body)
    grown = any(inner[i] < outer[i] - 1e-6 for i in range(3)) or any(inner[i] > outer[i] + 1e-6 for i in range(3, 6))
    return not grown


SHELL_DIRECTIONS = ("Innen", "Außen", "Beidseitig")


def _grown(body, faces: list, distance: float):
    """Der Körper um `distance` nach außen versetzt, dazu die Flächen, die aus `faces` geworden sind; None, wenn der
    Kern den Versatz nicht schafft."""
    from OCP.BRepOffset import BRepOffset_Skin
    from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeOffsetShape
    from OCP.GeomAbs import GeomAbs_Intersection
    maker = BRepOffsetAPI_MakeOffsetShape()
    try:
        # scharfe Außenkanten wie in Fusion (nicht abgerundet)
        maker.PerformByJoin(body, distance, 1e-3, BRepOffset_Skin, False, False, GeomAbs_Intersection)
        if not maker.IsDone():
            return None
        grown = maker.Shape()
        if _volume(grown) < _volume(body):
            return None                 # falsch herum versetzt
        mapped = []
        for face in faces:
            # je nach Fall meldet der Kern die versetzte Fläche als geändert oder als neu erzeugt
            for result in [*maker.Modified(face), *maker.Generated(face)]:
                mapped.append(result)
        if not mapped:
            return None
        if grown.ShapeType() == TopAbs_SHELL:
            grown = _as_solid(grown)
        return (grown, mapped) if grown is not None else None
    except Exception:
        return None


def _shell_by_offset(body, removed, thickness: float):
    """Aushöhlen mit dem Versatzwerkzeug des Geometriekerns (None, wenn es kein brauchbares Ergebnis gibt).

    Welches Vorzeichen nach innen zeigt, hängt von der Ausrichtung des Körpers ab; bei einem
    Fehlschlag liefert der Kern teils den unveränderten oder einen nach außen verdickten Körper.
    """
    for offset in (-thickness, thickness):
        maker = BRepOffsetAPI_MakeThickSolid()
        try:
            maker.MakeThickSolidByJoin(body, removed, offset, 1e-3)
            maker.Build()
            candidate = maker.Shape() if maker.IsDone() else None
        except Exception:
            candidate = None
        if _is_hollowed(candidate, body):
            return candidate
    return None


def _as_solid(shape):
    """Macht aus einer geschlossenen Hülle einen Volumenkörper mit nach außen zeigenden Flächen.

    Eine offene oder fehlerhafte Hülle ergibt None: `BRepBuilderAPI_MakeSolid` stürzte bei solchen Hüllen
    (verwickelte Modelle, Zufallstest Startwert 11) mit einem Speicherzugriffsfehler ab, statt einen Fehler zu melden.
    Auch eine leere Form ergibt None: Der Versatz meldet z. B. an einem Quader mit Fasen „fertig“ und liefert nichts,
    und schon `ShapeType()` auf einer leeren Form bringt den Geometriekern zum Absturz (Runde 110).
    """
    if shape.IsNull():
        return None
    if shape.ShapeType() != TopAbs_SHELL:
        return shape
    from OCP.BRep import BRep_Tool
    if not BRep_Tool.IsClosed_s(shape) or not ft.is_valid(shape):
        return None
    solid = BRepBuilderAPI_MakeSolid(TopoDS.Shell(shape)).Solid()
    # Negatives Volumen bedeutet: die Flächen zeigen nach innen
    return solid.Reversed() if _volume(solid) < 0 else solid


def _shell_by_cavity(body, faces: list, thickness: float):
    """Ersatzweg: verkleinerten Innenkörper als Hohlraum abziehen und durch ebene Flächen öffnen.

    Der Innenkörper entsteht durch Versatz des ganzen Körpers nach innen. Für jede zu
    entfernende ebene Fläche wird er zusätzlich um die Wandstärke in Richtung dieser Fläche
    verschoben abgezogen; dadurch wird die Wand dort durchbrochen.
    """
    inner = None
    for offset in (-thickness, thickness):
        maker = BRepOffsetAPI_MakeOffsetShape()
        try:
            maker.PerformByJoin(body, offset, 1e-3)
            candidate = _as_solid(maker.Shape()) if maker.IsDone() else None
        except Exception:
            candidate = None
        if candidate is not None and 0 < _volume(candidate) < _volume(body):
            inner = candidate
            break
    if inner is None:
        return None

    result = body
    try:
        result = ft._boolean(BRepAlgoAPI_Cut, result, inner)
        for face in faces:
            surface = BRepAdaptor_Surface(TopoDS.Face(face))
            if surface.GetType() != GeomAbs_Plane:
                return None
            # Nach außen zeigende Normale der Fläche (bei umgekehrter Fläche gedreht)
            normal = surface.Plane().Axis().Direction()
            if face.Orientation() == TopAbs_REVERSED:
                normal = normal.Reversed()
            shift = gp_Trsf()
            shift.SetTranslation(gp_Vec(normal.XYZ()) * (thickness * 1.01))
            opening = BRepBuilderAPI_Transform(inner, shift, True).Shape()
            result = ft._boolean(BRepAlgoAPI_Cut, result, opening)
    except Exception:
        return None
    return result if _is_hollowed(result, body) else None


def _volume(shape) -> float:
    properties = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, properties)
    return properties.Mass()


def _outermost_face(body, direction):
    """Die Fläche, deren Schwerpunkt in der angegebenen Richtung am weitesten außen liegt."""
    best, best_value = None, -math.inf
    explorer = TopExp_Explorer(body, TopAbs_FACE)
    while explorer.More():
        face = explorer.Current()
        properties = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, properties)
        centre = properties.CentreOfMass()
        value = centre.X() * direction[0] + centre.Y() * direction[1] + centre.Z() * direction[2]
        if value > best_value:
            best, best_value = face, value
        explorer.Next()
    if best is None:
        raise FeatureError("Der Körper hat keine Flächen")
    return best


@dataclass
class RemoveBody(Feature):
    """Körper entfernen (Fusion: „Entfernen“ im Browser): der Körper verschwindet ab diesem Schritt aus dem Modell;
    die Schritte davor bleiben, wie sie sind."""

    body: str = ""
    more: list = field(default_factory=list)    # weitere Körper, die im selben Schritt verschwinden (Entf, Rahmen)

    KIND = "Körper entfernen"

    def apply(self, state: BuildState) -> None:
        for name in [self.body, *self.more]:
            # Runde 106: auch Flächen- und Netzkörper (Mehrfachauswahl im Browser)
            table = next((found for found in (state.bodies, state.surfaces, state.meshes) if name in found), None)
            if table is None:
                raise ft.missing_body(name)
            del table[name]
            # alles, was am Körper hing, mit entfernen
            for table in (state.components, state.colors, state.face_colors, state.sheets):
                table.pop(name, None)
            state.helpers.discard(name)


@dataclass
class RemoveSketch(Feature):
    """Skizze entfernen (Fusion: „Entfernen“ im Browser): ab diesem Schritt ist die Skizze aus dem Modell
    verschwunden; was vorher aus ihr entstand (Extrusion, Drehen …), bleibt unverändert."""

    sketch: str = ""
    more: list = field(default_factory=list)    # weitere Skizzen im selben Schritt

    KIND = "Skizze entfernen"

    def apply(self, state: BuildState) -> None:
        for name in [self.sketch, *self.more]:
            if name not in state.frames and name not in state.profiles and name not in state.curves:
                raise FeatureError(f"Skizze '{name}' ist nicht (mehr) vorhanden")
            for table in (state.profiles, state.solid_profiles, state.curves, state.frames, state.normals,
                          state.sketch_points):
                table.pop(name, None)
            # auch die angezeigten Linien, Konstruktionslinien und Texte verschwinden aus der Ansicht
            parts = state.sketch_parts.pop(name, [])
            state.sketch_curves = [shape for shape in state.sketch_curves
                                   if not any(shape.IsSame(part) for part in parts)]
            state.construction_curves = [shape for shape in state.construction_curves
                                         if not any(shape.IsSame(part) for part in parts)]


# --- Körper kopieren und einfügen (auch von Entwurf zu Entwurf) ---------------------------------------------------

CLIPBOARD_FORMAT = "wolfcad-koerper"     # Kennung im Inhalt der Zwischenablage (schützt vor fremdem JSON)


def _pack_shape(shape: TopoDS_Shape) -> str:
    """Form als Text für Zwischenablage und Entwurf: Binärformat des Kerns, zlib, base64."""
    import base64
    import zlib
    return base64.b64encode(zlib.compress(ft._shape_bytes(shape), 6)).decode("ascii")


def _unpack_shape(text: str) -> TopoDS_Shape:
    """Gegenstück zu `_pack_shape`."""
    import base64
    import zlib
    return ft._shape_from_bytes(zlib.decompress(base64.b64decode(text)))


def copy_bodies(state: BuildState, names: list[str], source: str = "") -> dict:
    """Kopiert Körper in einen eigenständigen Inhalt für die Zwischenablage (Fusion: Strg+C im Browser).

    Der Inhalt hängt nicht am Entwurf: die Formen stecken gepackt darin, dazu Farben und einzeln gefärbte Flächen
    je Körper. So lässt er sich in jeden anderen Entwurf einfügen, auch nachdem das Programm beendet wurde."""
    names = [name for name in names if name in state.bodies]
    if not names:
        raise FeatureError("Bitte zuerst einen oder mehrere Körper wählen")
    builder, compound = BRep_Builder(), TopoDS_Compound()
    builder.MakeCompound(compound)
    for name in names:
        builder.Add(compound, state.bodies[name])
    # gemeinsamer Schwerpunkt: Fußpunkt der Verschiebepfeile nach dem Einfügen
    centres = []
    for name in names:
        props = GProp_GProps()
        BRepGProp.VolumeProperties_s(state.bodies[name], props)
        point = props.CentreOfMass()
        centres.append((point.X(), point.Y(), point.Z()))
    centre = [sum(c[i] for c in centres) / len(centres) for i in range(3)]
    bodies = [{"name": name, "color": state.colors.get(name, ""),
               "face_colors": [[list(point), colour] for point, colour in state.face_colors.get(name, [])]}
              for name in names]
    return {"format": CLIPBOARD_FORMAT, "version": 1, "source": source, "bodies": bodies,
            "centre": centre, "data": _pack_shape(compound)}


@dataclass
class PasteBodies(Feature):
    """Körper einfügen (Fusion: Strg+V): legt kopierte Körper als neue, eigenständige Körper an.

    Die Formen sind im Schritt gespeichert (`data`), der Entwurf braucht also weder die Quelldatei noch die
    Zwischenablage. Eingefügt wird an der Originalstelle; die Pfeile verschieben die Kopie von dort aus."""

    source: str = ""        # Entwurf, aus dem kopiert wurde (nur zur Anzeige)
    data: str = ""          # alle Körper als ein Verbund, gepackt mit `_pack_shape`
    bodies: list = field(default_factory=list)     # je Körper: ursprünglicher Name, Farbe, gefärbte Flächen
    centre: list = field(default_factory=list)     # gemeinsamer Schwerpunkt an der Originalstelle
    move_x: float = 0.0
    move_y: float = 0.0
    move_z: float = 0.0

    KIND = "Körper einfügen"

    def parameters(self) -> list:
        # gepackte Formen und Begleitdaten sind keine Eingabefelder
        return [f for f in super().parameters() if f.name not in ("data", "bodies", "centre")]

    def apply(self, state: BuildState) -> None:
        if not self.data:
            raise FeatureError("Die Zwischenablage enthielt keine Körper")
        compound = _unpack_shape(self.data)
        shift = gp_Trsf()
        shift.SetTranslation(gp_Vec(self.move_x, self.move_y, self.move_z))
        # der Iterator liefert die Körper in der Reihenfolge des Kopierens: so passen die Einträge in `bodies`
        parts = TopoDS_Iterator(compound)
        number = 0
        while parts.More():
            name = state.add_body(BRepBuilderAPI_Transform(parts.Value(), shift, True, True).Shape())
            info = self.bodies[number] if number < len(self.bodies) else {}
            if info.get("color"):
                state.colors[name] = info["color"]
            if info.get("face_colors"):
                # Merkpunkte der gefärbten Flächen wandern mit der Verschiebung
                state.face_colors[name] = [(tuple(gp_Pnt(*point).Transformed(shift).Coord()), colour)
                                           for point, colour in info["face_colors"]]
            number += 1
            parts.Next()


# In das Verzeichnis für das Laden gespeicherter Entwürfe eintragen
for _feature_class in (PasteBodies, RemoveBody, RemoveSketch, Box, Cylinder, Sphere, Revolve, Hole, MoveBody, CombineBodies, MirrorBody, Shell,
                       RectangularPattern, CircularPattern, Sweep, Loft, Thread, ImportedStep,
                       SplitBody, ScaleBody, Draft, Rib, Component, Joint, Appearance, PressPull,
                       ConstructionAxis, PathPattern, DeleteFace, ReplaceFace, MoveFace):
    ft.FEATURE_CLASSES[_feature_class.KIND] = _feature_class
