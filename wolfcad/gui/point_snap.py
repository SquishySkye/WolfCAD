# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Punktfang im Modell (Runde 117): findet zum Mauszeiger den passenden Raumpunkt für Drehpunkt und Punkt zu Punkt.

Gefangen wird wie in Fusion in dieser Rangfolge, jeweils nur innerhalb einer Fangweite in Bildpunkten:

1. Ecken, Kreismitten, Endpunkte und Punkte von Skizzen
2. Kantenmitten, Mitten von Skizzenlinien, Flächenmitten
3. eine freie Stelle auf einer Kante oder Skizzenlinie
4. sonst die freie Stelle auf der Körperfläche unter dem Mauszeiger

Verdeckte Punkte zählen nicht: Man setzt nur, was man sieht (zum Beispiel keine Mitte der Rückseite durch den Körper).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepGProp import BRepGProp
from OCP.GeomAbs import GeomAbs_Plane
from OCP.GProp import GProp_GProps
from OCP.TopoDS import TopoDS

from ..core import features as ft
from . import mesh, picking

# Rangstufen der Fangpunkte: kleinere Stufe geht vor
_RANK_EXACT, _RANK_MIDDLE = 0, 1
_CURVE_REACH = 0.7                  # Kanten und Linien fangen enger als Punkte, sonst käme man nie frei auf eine Fläche
_MAX_CHECKED = 8                    # so viele nahe Punkte werden höchstens auf Verdeckung geprüft (je Mausbewegung)
_HIDDEN_MARGIN = 0.005              # Anteil der Entfernung, um den ein Punkt hinter einer Fläche liegen darf


@dataclass
class Targets:
    """Fangbares einer Form; die Felder sind gleich lang wie `points` bzw. `segments`."""

    points: np.ndarray              # n × 3
    labels: list                    # Bezeichnung je Punkt („Ecke“, „Kantenmitte“ …)
    ranks: np.ndarray               # Rangstufe je Punkt
    depths: np.ndarray              # so weit darf der Punkt hinter der Oberfläche liegen (Kreismitte einer Rundung)
    segments: np.ndarray            # m × 2 × 3: Kanten bzw. Linien als Stücke
    segment_label: str              # Bezeichnung einer freien Stelle darauf


@dataclass
class Snap:
    """Gefundener Punkt samt Bezeichnung für die Anzeige."""

    point: tuple
    label: str


def _face_centre(face) -> tuple | None:
    """Mitte einer Fläche: bei ebenen der Flächenschwerpunkt, bei gekrümmten die Mitte des Parameterbereichs (der
    Schwerpunkt läge dort nicht auf der Fläche, bei einem Zylindermantel zum Beispiel auf der Achse)."""
    single = TopoDS.Face(face)
    surface = BRepAdaptor_Surface(single)
    if surface.GetType() == GeomAbs_Plane:
        properties = GProp_GProps()
        BRepGProp.SurfaceProperties_s(single, properties)
        found = properties.CentreOfMass()
    else:
        found = surface.Value((surface.FirstUParameter() + surface.LastUParameter()) / 2,
                              (surface.FirstVParameter() + surface.LastVParameter()) / 2)
    return found.X(), found.Y(), found.Z()


def _collect(shape, segments: np.ndarray, vertex_label: str, middle_label: str, curve_label: str,
             with_faces: bool) -> Targets:
    """Gemeinsamer Aufbau für Körper und Skizzenteile."""
    points, labels, ranks, depths = [], [], [], []

    def add(point, label: str, rank: int, depth: float = 0.0) -> None:
        points.append(list(point))
        labels.append(label)
        ranks.append(rank)
        depths.append(depth)

    for vertex in ft.unique_vertices(shape):
        found = BRep_Tool.Pnt_s(vertex)
        add((found.X(), found.Y(), found.Z()), vertex_label, _RANK_EXACT)
    for centre, radius, _axis in ft.circle_centers(shape):
        add(centre, "Kreismitte", _RANK_EXACT, radius)
    for edge in ft.unique_edges(shape):
        add(ft.edge_point(edge), middle_label, _RANK_MIDDLE)
    if with_faces:
        for face in ft.faces_of(shape):
            add(_face_centre(face), "Flächenmitte", _RANK_MIDDLE)
    return Targets(np.array(points, dtype=float).reshape(-1, 3), labels, np.array(ranks, dtype=int),
                   np.array(depths, dtype=float), segments.astype(float).reshape(-1, 2, 3), curve_label)


def body_targets(shape, segments: np.ndarray) -> Targets:
    """Fangbares eines Körpers; `segments` sind die Kantenstücke aus seiner Zerlegung für die Treffersuche."""
    return _collect(shape, segments, "Ecke", "Kantenmitte", "Auf Kante", with_faces=True)


def sketch_targets(shape) -> Targets:
    """Fangbares eines Skizzenteils: Endpunkte, Mitten und freie Stellen seiner Linien."""
    return _collect(shape, mesh.lines(shape), "Skizzenpunkt", "Linienmitte", "Auf Skizzenlinie", with_faces=False)


def points_only(points: list, label: str) -> Targets:
    """Einzelne Punkte ohne Linien (die gesetzten Punkte einer Skizze)."""
    array = np.array(points, dtype=float).reshape(-1, 3)
    return Targets(array, [label] * len(array), np.full(len(array), _RANK_EXACT), np.zeros(len(array)),
                   np.zeros((0, 2, 3)), label)


def _nearest_face_distance(origin, direction, triangles: list) -> float:
    """Entfernung der vordersten Körperfläche längs des Strahls (unendlich, wenn keine getroffen wird)."""
    nearest = np.inf
    for group in triangles:
        found = picking.ray_triangles(origin, direction, group)
        if found:
            nearest = min(nearest, found[1])
    return nearest


def _is_visible(viewport, spot: np.ndarray, depth: float, triangles: list) -> bool:
    """Liegt der Raumpunkt für das Auge frei? Dazu ein eigener Strahl genau durch diesen Punkt."""
    x, y = viewport.project_many(spot.reshape(1, 3))[0]
    if not np.isfinite(x):
        return False
    origin, direction, _pixel = viewport.pick_ray(float(x), float(y))
    along = float((spot - origin) @ direction)
    return _nearest_face_distance(origin, direction, triangles) >= along * (1 - _HIDDEN_MARGIN) - depth - 1e-6


def _closest_on_segments(viewport, x: float, y: float, segments: np.ndarray, reach: float, triangles: list):
    """Nächste sichtbare Stelle auf den Stücken in Bildpunkten: (Abstand, Raumpunkt) oder None.

    Geprüft werden mehrere nahe Stücke: In einer Achsansicht liegt die verdeckte Unterkante im Bild genau auf der
    sichtbaren Oberkante und darf diese nicht verdrängen."""
    if not len(segments):
        return None
    screen = viewport.project_many(segments.reshape(-1, 3)).reshape(-1, 2, 2)
    usable = np.isfinite(screen).all(axis=(1, 2))
    if not usable.any():
        return None
    screen, world = screen[usable], segments[usable]
    start, along = screen[:, 0], screen[:, 1] - screen[:, 0]
    lengths = np.einsum("ij,ij->i", along, along)
    share = np.clip(np.einsum("ij,ij->i", np.array([x, y]) - start, along) / np.maximum(lengths, 1e-9), 0.0, 1.0)
    away = np.linalg.norm(start + along * share[:, None] - np.array([x, y]), axis=1)
    for number in np.argsort(away)[:_MAX_CHECKED]:
        if away[number] > reach:
            break
        # im Bild linear: für diese kurzen Stücke weicht das von der Perspektive nicht sichtbar ab
        spot = world[number, 0] + (world[number, 1] - world[number, 0]) * share[number]
        if _is_visible(viewport, spot, 0.0, triangles):
            return float(away[number]), spot
    return None


def find(viewport, x: float, y: float, groups: list, triangles: list, reach: float) -> Snap | None:
    """Der Fangpunkt am Fensterpunkt (x, y): `groups` sind Targets, `triangles` die Körperzerlegungen (n × 3 × 3)."""
    # 1. und 2. Stufe: Punkte in der Fangweite, innerhalb einer Stufe der nächste
    nearby = []
    for targets in groups:
        if not len(targets.points):
            continue
        screen = viewport.project_many(targets.points)
        away = np.linalg.norm(screen - np.array([x, y]), axis=1)
        for number in np.nonzero(away <= reach)[0]:      # nan (hinter der Kamera) ist nie kleiner
            nearby.append((int(targets.ranks[number]), float(away[number]), targets, int(number)))
    # Gerundet: deckungsgleiche Punkte (Skizzenumriss auf der Körperkante) liegen nur rechnerisch verschieden weit weg –
    # dann bleibt es beim Körper, der vorn in `groups` steht (sort ist stabil)
    nearby.sort(key=lambda item: (item[0], round(item[1])))
    for _rank, _away, targets, number in nearby[:_MAX_CHECKED]:
        spot = targets.points[number]
        if _is_visible(viewport, spot, float(targets.depths[number]), triangles):
            return Snap(tuple(float(c) for c in spot), targets.labels[number])
    # 3. Stufe: eine Stelle auf einer Kante oder Skizzenlinie
    best = None
    for targets in groups:
        found = _closest_on_segments(viewport, x, y, targets.segments, reach * _CURVE_REACH, triangles)
        # „deutlich näher“ aus demselben Grund wie oben: eine Körperkante geht vor der Skizzenlinie, die auf ihr liegt
        if found and (best is None or found[0] < best[0] - 1.0):
            best = (found[0], found[1], targets.segment_label)
    if best is not None:
        return Snap(tuple(float(c) for c in best[1]), best[2])
    # 4. Stufe: frei auf der Körperfläche
    origin, direction, _pixel = viewport.pick_ray(x, y)
    distance = _nearest_face_distance(origin, direction, triangles)
    if np.isfinite(distance):
        return Snap(tuple(float(c) for c in origin + direction * distance), "Auf Fläche")
    return None
