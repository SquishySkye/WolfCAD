# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Bauteil-Katalog des KI-Entwurfs: von Hand geschriebene Generatoren für häufige Teile.

Sprachmodelle können frei formuliert keine stimmige Geometrie entwerfen (Tests in Runde 110/111: aus einem Ventilator
wurden Klötze). Was sie zuverlässig können, ist verstehen, welches Teil gemeint ist und welche Maße genannt sind. Deshalb:
Das Modell wählt nur Teil und Maße, die Form kommt aus den Generatoren hier. Ergebnis sind normale Timeline-Schritte.

Neues Teil: Generator `_build_x(builder, values)` schreiben und unten in `PARTS` eintragen. Fehlende Maße füllt die
Vorgabe, deshalb reicht auch „ich will einen Ventilator“. Zusammenhängende Maße (z. B. Bohrung kleiner als Außenmaß) prüft
der Generator selbst und meldet einen `PlanError`.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from ..core import extras as ex
from ..core import gears as gr
from ..core import sketch as sk
from ..core import solids
from .plan import PlanBuilder, PlanError, _count, _number, _outline, extract_json_object

NEW = "Neuer Körper"
JOIN = "Vereinigen"


@dataclass(frozen=True)
class Parameter:
    """Ein Maß oder eine Anzahl eines Teils. `text` nennt es dem Modell und dem Nutzer."""
    name: str
    text: str
    default: float
    minimum: float
    maximum: float
    whole: bool = False         # nur ganze Zahlen (Anzahlen)
    unit: str = "mm"
    scales: bool = True         # nicht genannt: wächst mit dem ersten genannten Maß (Wandstärken, Schrauben: nein)


@dataclass(frozen=True)
class Part:
    key: str
    title: str
    words: tuple[str, ...]      # Wortanfänge, an denen das Teil auch ohne Modell erkannt wird (Kleinschreibung)
    description: str            # für das Modell
    parameters: tuple[Parameter, ...]
    build: Callable[[PlanBuilder, dict], None]
    choices: dict = field(default_factory=dict)     # Auswahlwerte: Name -> erlaubte Texte (der erste ist die Vorgabe)
    lists: dict = field(default_factory=dict)       # Listen (z. B. Ausgänge): Name -> Beschreibung fürs Modell
    strong: tuple[str, ...] = ()    # Wörter, die vor allen anderen Treffern gelten („Halterung für ein Regal“ -> Regal)


# --- Helfer -----------------------------------------------------------------------------------------------------------

def _regular_polygon(sides: int, across_corners: float) -> list[list[float]]:
    return [[across_corners / 2 * math.cos(2 * math.pi * i / sides), across_corners / 2 * math.sin(2 * math.pi * i / sides)]
            for i in range(sides)]


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise PlanError(message)


def _circle_of_holes(builder: PlanBuilder, count: int, circle: float, diameter: float, body: str) -> None:
    """Bohrungen gleichmäßig auf einem Lochkreis."""
    for index in range(count):
        angle = 2 * math.pi * index / count
        builder.run([{"op": "hole", "x": circle / 2 * math.cos(angle), "y": circle / 2 * math.sin(angle),
                      "diameter": diameter, "body": body}])


def _newest(builder: PlanBuilder, before: set) -> list[str]:
    """Die Körper, die seit dem Stand `before` entstanden sind."""
    return [name for name in builder.state.bodies if name not in before]


# --- Ventilator -------------------------------------------------------------------------------------------------------

def _blade_section(builder: PlanBuilder, radius: float, chord: float, pitch: float, thickness: float, height: float):
    """Querschnitt eines Flügels als Skizze auf einer Ebene quer zum Flügel (schlankes Sechseck, angestellt um `pitch`).
    Sechs Punkte reichen: Die Erhebung glättet über die Länge, und alle Schnitte haben dieselbe Eckenzahl."""
    angle = math.radians(pitch)
    points = []
    for along, across in ((-0.5, 0.0), (-0.25, 0.5), (0.25, 0.5), (0.5, 0.0), (0.25, -0.5), (-0.25, -0.5)):
        x, y = along * chord, across * thickness
        points.append((x * math.cos(angle) - y * math.sin(angle), height + x * math.sin(angle) + y * math.cos(angle)))
    return builder.add(sk.Sketch(plane="YZ", offset=radius, entities=_outline(points)))


def _impeller(builder: PlanBuilder, diameter: float, blades: int, pitch: float, hub: float, hub_height: float) -> str:
    """Lüfterrad um die Z-Achse: Nabe plus verdrehte Flügel (innen steil, außen flach wie bei echten Lüftern)."""
    known = set(builder.state.bodies)
    builder.add(solids.Cylinder(diameter=hub, height=hub_height, operation=NEW))
    hub_body = _newest(builder, known)[0]
    tip = diameter / 2
    root = hub / 2 * 0.85           # beginnt in der Nabe, damit das Vereinigen eine satte Verbindung findet
    span = tip - root
    # Sehne: wächst nach außen, nimmt an der Spitze wieder ab; begrenzt, damit sich Nachbarflügel nicht berühren
    widest = min(2 * math.pi * (root + span * 0.75) / blades * 0.75, span * 0.75)
    thickness = max(diameter * 0.012, 1.2)
    sections = [_blade_section(builder, root + span * share, widest * width, pitch + steep, thickness, hub_height / 2)
                for share, width, steep in ((0.0, 0.45, 15.0), (0.4, 0.85, 6.0), (0.75, 1.0, 0.0), (1.0, 0.65, -6.0))]
    known = set(builder.state.bodies)
    builder.add(solids.Loft(sketch=sections[0].name, sketch2=sections[1].name, sketch3=sections[2].name,
                            more=[sections[3].name], operation=NEW))
    blade_body = _newest(builder, known)[0]
    builder.add(solids.CircularPattern(body=blade_body, axis="Z", count=blades, angle=360.0, operation=JOIN))
    builder.add(solids.CombineBodies(target=hub_body, tools=[blade_body], operation=JOIN))
    return hub_body


def _build_fan(builder: PlanBuilder, values: dict) -> None:
    diameter, blades = values["durchmesser"], int(values["fluegel"])
    pitch, hub = values["anstellwinkel"], values["nabe"]
    _need(hub < diameter * 0.6, "Die Nabe muss deutlich kleiner sein als das Lüfterrad.")
    hub_height = hub * 0.6
    _impeller(builder, diameter, blades, pitch, hub, hub_height)
    if values["art"] == "lüfterrad":
        return
    # Motor hinter dem Rad, Gitter darum, alles mit der Achse nach vorn gedreht und auf den Standfuß gesetzt
    rotor = builder.last_body or next(reversed(builder.state.bodies))
    motor = hub * 1.5
    behind = diameter * 0.015       # Luft zwischen Rad und Motor
    known = set(builder.state.bodies)
    builder.add(solids.Cylinder(diameter=motor, height=motor, offset=-motor - behind, operation=NEW))
    motor_body = _newest(builder, known)[0]
    height = values["hoehe"]
    wire = max(diameter * 0.008, 1.0)
    gap = diameter * 0.04
    cage = diameter + gap * 2
    _need(height > cage / 2 + 10, "Die Höhe muss größer sein als der halbe Gitterdurchmesser.")
    guard = _build_guard(builder, cage, hub_height + gap * 1.5, -gap * 1.5, wire)
    # Nur die eigenen Teile drehen: Ein schon vorhandenes Modell des Nutzers bleibt, wo es ist
    for name in (rotor, motor_body, guard):
        builder.add(solids.MoveBody(body=name, pivot=solids.MOVE_PIVOTS[1], angle_x=90.0, move_z=height))
    # Hals und Fuß tragen den Motor von unten (nach dem Drehen liegt er bei positivem Y)
    known = set(builder.state.bodies)
    neck_y = motor / 2 + behind
    builder.add(solids.Cylinder(diameter=values["fuss"], height=diameter * 0.05, center_y=neck_y, operation=NEW))
    stand = _newest(builder, known)[0]
    builder.add(solids.Cylinder(diameter=max(hub * 0.35, 6.0), height=height, center_y=neck_y, operation=NEW))
    neck = _newest(builder, known | {stand})[0]
    builder.add(solids.CombineBodies(target=stand, tools=[neck], operation=JOIN))
    builder.last_body = stand


def _build_guard(builder: PlanBuilder, cage: float, front: float, back: float, wire: float) -> str:
    """Schutzgitter um die Z-Achse: Ringe und Speichen vorn und hinten, Stege am Rand. Alles wird zu einem Körper."""
    known = set(builder.state.bodies)
    for height in (front, back):
        builder.add(ex.Torus(center_z=height, diameter=cage, section=wire * 2, operation=NEW))
        for share in (0.4, 0.7):
            builder.add(ex.Torus(center_z=height, diameter=cage * share, section=wire, operation=NEW))
    first_ring = _newest(builder, known)[0]
    # Eine Speiche je Seite vom inneren Bereich bis zum Außenring, im Kreis wiederholt
    inner = cage * 0.19             # beginnt am innersten Ring (Durchmesser 0.4 × Gitter)
    for height in (front, back):
        before = set(builder.state.bodies)
        builder.add(solids.Box(length=cage / 2 - inner, width=wire, height=wire, center_x=(cage / 2 + inner) / 2,
                               offset=height - wire / 2, operation=NEW))
        builder.add(solids.CircularPattern(body=_newest(builder, before)[0], axis="Z", count=12, angle=360.0, operation=NEW))
    # Stege verbinden vorderes und hinteres Gitter am Rand
    before = set(builder.state.bodies)
    builder.add(solids.Box(length=wire * 2, width=wire * 2, height=front - back, center_x=cage / 2, offset=back, operation=NEW))
    builder.add(solids.CircularPattern(body=_newest(builder, before)[0], axis="Z", count=6, angle=360.0, operation=NEW))
    builder.add(solids.CombineBodies(target=first_ring, tools=[name for name in _newest(builder, known) if name != first_ring],
                                     operation=JOIN))
    return first_ring


# --- Gehäuse, Behälter ------------------------------------------------------------------------------------------------

def _build_enclosure(builder: PlanBuilder, values: dict) -> None:
    length, width, height, wall = values["laenge"], values["breite"], values["hoehe"], values["wand"]
    _need(wall * 2 < min(length, width) and wall < height, "Die Wand ist zu dick für dieses Gehäuse.")
    builder.run([{"op": "box", "length": length, "width": width, "height": height, "operation": "new", "id": "unterteil"},
                 {"op": "shell", "thickness": wall, "open": ">Z", "body": "unterteil"}])
    screw = values["schraube"]
    inset = max(screw * 1.2, wall + screw)
    corners = [(sx * (length / 2 - inset), sy * (width / 2 - inset)) for sx in (1, -1) for sy in (1, -1)]
    if screw > 0:
        # Schraubdome in den Ecken: von der Bodenplatte bis knapp unter den Rand
        for x, y in corners:
            builder.run([{"op": "cylinder", "diameter": screw * 2.5, "height": height - wall, "x": x, "y": y, "z": wall,
                          "operation": "join"}])
        for x, y in corners:
            builder.run([{"op": "hole", "x": x, "y": y, "diameter": screw * 0.85, "depth": height - wall, "body": "unterteil"}])
    if values["deckel"] >= 1:
        # Der Deckel liegt neben dem Unterteil, damit beide zu sehen und getrennt druckbar sind
        offset = width + 10.0
        builder.run([{"op": "box", "length": length, "width": width, "height": wall, "y": offset, "operation": "new", "id": "deckel"}])
        if screw > 0:
            for x, y in corners:
                builder.run([{"op": "hole", "x": x, "y": y + offset, "diameter": screw * 1.1, "body": "deckel"}])


def _build_container(builder: PlanBuilder, values: dict) -> None:
    """Becher, Vase, Stifthalter: offener Behälter mit runder oder eckiger Grundform."""
    size, height, wall, sides = values["durchmesser"], values["hoehe"], values["wand"], int(values["ecken"])
    _need(wall * 2 < size * 0.8 and wall < height, "Die Wand ist zu dick für diesen Behälter.")
    if sides < 3:
        builder.run([{"op": "cylinder", "diameter": size, "height": height, "operation": "new", "id": "b"}])
    else:
        builder.run([{"op": "extrude", "distance": height, "operation": "new", "id": "b",
                      "profile": [{"type": "polygon", "points": _regular_polygon(sides, size)}]}])
    builder.run([{"op": "shell", "thickness": wall, "open": ">Z", "body": "b"}])


# --- Bleche und Profile -----------------------------------------------------------------------------------------------

def _build_bracket(builder: PlanBuilder, values: dict) -> None:
    long_leg, short_leg, width, thick = values["schenkel1"], values["schenkel2"], values["breite"], values["dicke"]
    _need(thick < min(long_leg, short_leg), "Die Dicke muss kleiner sein als die Schenkel.")
    builder.run([{"op": "box", "length": long_leg, "width": width, "height": thick, "operation": "new", "id": "w"},
                 {"op": "box", "length": thick, "width": width, "height": short_leg - thick,
                  "x": -long_leg / 2 + thick / 2, "z": thick, "operation": "join"}])
    count, hole = int(values["bohrungen"]), values["bohrung"]
    if count:
        _need(hole < width, "Die Bohrung ist breiter als der Winkel.")
        start, end = -long_leg / 2 + thick + hole * 1.5, long_leg / 2 - hole * 1.5
        _need(start < end, "Der lange Schenkel ist zu kurz für diese Bohrungen.")
        for index in range(count):
            x = (start + end) / 2 if count == 1 else start + (end - start) * index / (count - 1)
            builder.run([{"op": "hole", "x": x, "y": 0, "diameter": hole, "on": "<Z", "body": "w"}])


def _build_profile(builder: PlanBuilder, values: dict) -> None:
    """U-, L-, T- oder I-Profil: Querschnitt als Linienzug, in Längsrichtung (X) aufgezogen."""
    width, height, thick, length = values["breite"], values["hoehe"], values["dicke"], values["laenge"]
    _need(thick * 2 < min(width, height), "Die Wand ist zu dick für dieses Profil.")
    half = width / 2
    shapes = {
        "u": [(-half, 0), (half, 0), (half, height), (half - thick, height), (half - thick, thick), (-half + thick, thick),
              (-half + thick, height), (-half, height)],
        "l": [(-half, 0), (half, 0), (half, thick), (-half + thick, thick), (-half + thick, height), (-half, height)],
        "t": [(-half, height), (-half, height - thick), (-thick / 2, height - thick), (-thick / 2, 0), (thick / 2, 0),
              (thick / 2, height - thick), (half, height - thick), (half, height)],
        "i": [(-half, 0), (half, 0), (half, thick), (thick / 2, thick), (thick / 2, height - thick), (half, height - thick),
              (half, height), (-half, height), (-half, height - thick), (-thick / 2, height - thick), (-thick / 2, thick),
              (-half, thick)],
    }
    # Auf der YZ-Ebene ist Skizzen-x = Welt-Y und Skizzen-y = Welt-Z, die Normale zeigt längs +X
    sketch = builder.add(sk.Sketch(plane="YZ", offset=-length / 2, entities=_outline(shapes[values["form"]])))
    from ..core import features as ft
    builder.add(ft.Extrude(sketch=sketch.name, distance=length, operation=NEW))


def _build_plate(builder: PlanBuilder, values: dict) -> None:
    length, width, thick, hole, margin = values["laenge"], values["breite"], values["dicke"], values["bohrung"], values["randabstand"]
    columns, rows = int(values["spalten"]), int(values["reihen"])
    builder.run([{"op": "box", "length": length, "width": width, "height": thick, "operation": "new", "id": "p"}])
    if hole > 0 and columns and rows:
        _need(margin * 2 < min(length, width) and hole / 2 < margin, "Die Bohrungen passen mit diesem Randabstand nicht auf die Platte.")
        for column in range(columns):
            for row in range(rows):
                x = 0.0 if columns == 1 else -length / 2 + margin + (length - 2 * margin) * column / (columns - 1)
                y = 0.0 if rows == 1 else -width / 2 + margin + (width - 2 * margin) * row / (rows - 1)
                builder.run([{"op": "hole", "x": x, "y": y, "diameter": hole, "body": "p"}])
    if values["fase"] > 0:
        builder.run([{"op": "chamfer", "distance": values["fase"], "edges": "top", "body": "p"}])


# --- Drehteile --------------------------------------------------------------------------------------------------------

def _build_flange(builder: PlanBuilder, values: dict) -> None:
    disc, thick, hub, hub_height, bore = values["durchmesser"], values["dicke"], values["nabe"], values["nabenhoehe"], values["bohrung"]
    circle, count, hole = values["lochkreis"], int(values["loecher"]), values["lochdurchmesser"]
    _need(bore < hub < disc, "Es muss gelten: Bohrung < Nabe < Scheibe.")
    _need(count == 0 or hub < circle - hole and circle + hole < disc, "Der Lochkreis passt nicht zwischen Nabe und Rand.")
    builder.run([{"op": "cylinder", "diameter": disc, "height": thick, "operation": "new", "id": "f"}])
    if hub_height > 0:
        builder.run([{"op": "cylinder", "diameter": hub, "height": hub_height, "z": thick, "operation": "join"}])
    if bore > 0:
        builder.run([{"op": "hole", "diameter": bore, "body": "f", "x": 0, "y": 0}])
    _circle_of_holes(builder, count, circle, hole, "f")


def _build_sleeve(builder: PlanBuilder, values: dict) -> None:
    outer, inner, length, chamfer = values["aussen"], values["innen"], values["laenge"], values["fase"]
    _need(inner < outer, "Der Innendurchmesser muss kleiner sein als der Außendurchmesser.")
    _need(chamfer * 2 < outer - inner, "Die Fase ist breiter als die Wand.")
    builder.run([{"op": "cylinder", "diameter": outer, "height": length, "operation": "new", "id": "h"},
                 {"op": "hole", "x": 0, "y": 0, "diameter": inner, "body": "h"}])
    if chamfer > 0:
        builder.run([{"op": "chamfer", "distance": chamfer, "edges": "all", "body": "h"}])


def _build_gear(builder: PlanBuilder, values: dict) -> None:
    builder.add(gr.Gear(gear_type=gr.GEAR_TYPES[0], module=values["modul"], teeth=int(values["zaehne"]),
                        thickness=values["breite"], bore=values["bohrung"], operation=NEW))


def _build_bolt(builder: PlanBuilder, values: dict) -> None:
    """Sechskantschraube ohne geschnittenes Gewinde (M-Größe als Schaftdurchmesser, Kopfmaße nach DIN 933 gerundet)."""
    diameter, length = values["durchmesser"], values["laenge"]
    across_flats = diameter * 1.6
    head = diameter * 0.65
    corners = across_flats / math.cos(math.radians(30))
    builder.run([{"op": "extrude", "distance": head, "operation": "new", "id": "s",
                  "profile": [{"type": "polygon", "points": _regular_polygon(6, corners)}]},
                 {"op": "cylinder", "diameter": diameter, "height": length, "z": head, "operation": "join"},
                 {"op": "chamfer", "distance": diameter * 0.1, "edges": "top", "body": "s"}])


def _build_nut(builder: PlanBuilder, values: dict) -> None:
    diameter = values["durchmesser"]
    across_flats = diameter * 1.6
    corners = across_flats / math.cos(math.radians(30))
    builder.run([{"op": "extrude", "distance": diameter * 0.8, "operation": "new", "id": "m",
                  "profile": [{"type": "polygon", "points": _regular_polygon(6, corners)}]},
                 {"op": "hole", "x": 0, "y": 0, "diameter": diameter * 0.85, "body": "m"}])


def _build_pulley(builder: PlanBuilder, values: dict) -> None:
    """Riemenscheibe/Rolle mit V-Nut als Drehteil."""
    outer, width, bore, groove = values["durchmesser"], values["breite"], values["bohrung"], values["nut"]
    _need(groove < (outer - bore) / 2 and groove * 2 < width, "Die Nut ist zu tief für diese Scheibe.")
    radius = outer / 2
    builder.run([{"op": "revolve", "operation": "new", "id": "r", "points": [
        [bore / 2, 0], [radius, 0], [radius, width / 2 - groove], [radius - groove, width / 2],
        [radius, width / 2 + groove], [radius, width], [bore / 2, width]]}])


def _build_knob(builder: PlanBuilder, values: dict) -> None:
    """Drehknopf: geriffelter Griff, oben gefast, unten Bohrung für die Achse."""
    diameter, height, axle, ribs = values["durchmesser"], values["hoehe"], values["bohrung"], int(values["rillen"])
    _need(axle < diameter * 0.7, "Die Achsbohrung ist zu groß für den Knopf.")
    outline = []
    for index in range(ribs * 2):
        radius = diameter / 2 if index % 2 == 0 else diameter / 2 * 0.93
        angle = math.pi * index / ribs
        outline.append([radius * math.cos(angle), radius * math.sin(angle)])
    builder.run([{"op": "extrude", "distance": height, "operation": "new", "id": "k", "profile": [{"type": "polygon", "points": outline}]},
                 {"op": "hole", "x": 0, "y": 0, "diameter": axle, "depth": height * 0.7, "on": "<Z", "body": "k"}])


# --- Lüfteradapter ----------------------------------------------------------------------------------------------------

# Lochabstand der gängigen Gehäuselüfter (Mitte zu Mitte, mm)
_FAN_SPACING = {40: 32.0, 50: 40.0, 60: 50.0, 70: 60.0, 80: 71.5, 92: 82.5, 120: 105.0, 140: 124.5, 200: 154.0}


def _fan_spacing(size: float, stated: float) -> float:
    """Genannter Lochabstand, sonst der genormte; zwischen den Normgrößen anteilig wie beim nächstgrößeren Lüfter."""
    if stated > 0:
        return stated
    nearest = min(_FAN_SPACING, key=lambda known: abs(known - size))
    return _FAN_SPACING[nearest] * size / nearest


def _loft_circles(builder: PlanBuilder, circles: list[tuple[float, float, float, float]], operation: str) -> None:
    """Erhebung gerader Kegelstücke durch Kreise (x, y, z, Durchmesser). Gerade Übergänge, weil eine weiche Fläche durch
    einen Flansch hindurch ausbeulen und die Wand dort dünner machen würde."""
    names = [builder.add(sk.Sketch(offset=z, entities=[["Kreis", x, y, diameter / 2]])).name for x, y, z, diameter in circles]
    builder.add(solids.Loft(sketch=names[0], sketch2=names[1], sketch3=names[2] if len(names) > 2 else solids.NO_SKETCH,
                            more=names[3:], ruled=True, operation=operation))


def _build_fan_adapter(builder: PlanBuilder, values: dict) -> None:
    size, wall, flange, length = values["luefter1"], values["wand"], values["flansch"], values["laenge"]
    shift_x, shift_y, screw = values["versatz_x"], values["versatz_y"], values["schraube"]
    to_hose = values["ausgang"] == "schlauch"
    spacing = _fan_spacing(size, values["lochabstand1"])
    # Luftkanal so groß wie die Lüfteröffnung: Rahmen 120 mm hat rund 114 mm Öffnung
    inlet = size * 0.95
    if to_hose:
        outer_out = values["schlauch"]
        outlet = outer_out - 2 * wall
        _need(outlet > 2, "Der Schlauch ist für diese Wand zu dünn.")
    else:
        outlet = values["luefter2"] * 0.95
        outer_out = outlet + 2 * wall
    builder.run([{"op": "box", "length": size, "width": size, "height": flange, "operation": "new", "id": "adapter"}])
    _need(wall < size * 0.1, "Die Wand ist zu dick für diesen Lüfter.")
    _need(hole_fits(size, spacing, screw), f"Die Schraubenlöcher ragen über den {size:g}-mm-Flansch hinaus.")
    top = flange + length
    # Außenhaut des Übergangs, an beiden Enden etwas in den Nachbarn hinein, damit das Vereinigen sicher greift
    _loft_circles(builder, [(0.0, 0.0, flange * 0.5, inlet + 2 * wall), (shift_x, shift_y, top, outer_out)], JOIN)
    if to_hose:
        builder.run([{"op": "cylinder", "diameter": outer_out, "height": values["stutzen"], "x": shift_x, "y": shift_y, "z": top,
                      "operation": "join"}])
        end = top + values["stutzen"]
    else:
        second = values["luefter2"]
        spacing2 = _fan_spacing(second, values["lochabstand2"])
        _need(hole_fits(second, spacing2, screw), f"Die Schraubenlöcher ragen über den {second:g}-mm-Flansch hinaus.")
        builder.run([{"op": "box", "length": second, "width": second, "height": flange, "x": shift_x, "y": shift_y, "z": top,
                      "operation": "join"}])
        end = top + flange
    # Luftweg innen, an beiden Enden etwas über den Körper hinaus: Sonst bliebe eine hauchdünne Haut stehen
    _loft_circles(builder, [(0.0, 0.0, -1.0, inlet), (0.0, 0.0, flange, inlet), (shift_x, shift_y, top, outlet),
                            (shift_x, shift_y, end + 1.0, outlet)], "Ausschneiden")
    name = builder.ids["adapter"]
    for sign_x in (1, -1):
        for sign_y in (1, -1):
            builder.run([{"op": "hole", "x": sign_x * spacing / 2, "y": sign_y * spacing / 2, "diameter": screw, "depth": flange,
                          "on": "<Z", "body": name}])
            if not to_hose:
                builder.run([{"op": "hole", "x": shift_x + sign_x * spacing2 / 2, "y": shift_y + sign_y * spacing2 / 2, "diameter": screw,
                              "depth": flange, "on": ">Z", "body": name}])
    builder.last_body = name


def hole_fits(size: float, spacing: float, hole: float) -> bool:
    """Liegt das Schraubenloch ganz auf der quadratischen Platte (ohne den Rand zu durchbrechen)?"""
    return spacing + hole < size


# --- Zahnradmechanismus -----------------------------------------------------------------------------------------------

def _mesh_angle(teeth_before: int, angle_before: float, teeth: int) -> float:
    """Drehwinkel eines Rads, das rechts (+X) neben seinem Vorgänger steht, damit Zahn in Lücke greift.

    In Teilungen gerechnet: a = Lage des Vorgängers bei 0°, b = Lage dieses Rads bei 180° (0 = Zahnmitte). Drehen sich die
    Räder gegenläufig, bleibt a + b gleich; kämmen sie, muss es eine halbe Teilung sein (Zahn gegenüber Lücke)."""
    a = (-angle_before * teeth_before / 360.0) % 1.0
    return 180.0 - (0.5 - a) * 360.0 / teeth


def _build_gear_train(builder: PlanBuilder, values: dict) -> None:
    module, width, bore = values["modul"], values["breite"], values["bohrung"]
    teeth = [int(values["zaehne1"]), int(values["zaehne2"])] + ([int(values["zaehne3"])] if values["zaehne3"] else [])
    smallest_root = min(teeth) * module / 2 - 1.25 * module
    _need(bore / 2 < smallest_root - module * 0.3, "Die Bohrung ist zu groß für das kleinste Zahnrad.")
    plate_on = values["grundplatte"] >= 1
    plate = values["plattendicke"] if plate_on else 0.0
    washer = 0.5 if plate_on else 0.0       # Luft zwischen Platte und Rad, damit sich die Räder frei drehen
    centres, position = [], 0.0
    for index, count in enumerate(teeth):
        if index:
            position += module * (teeth[index - 1] + count) / 2     # Achsabstand: Summe der Teilkreisradien
        centres.append(position)
    angle = 0.0
    for index, count in enumerate(teeth):
        if index:
            angle = _mesh_angle(teeth[index - 1], angle, count)
        known = set(builder.state.bodies)
        builder.add(gr.Gear(gear_type=gr.GEAR_TYPES[0], module=module, teeth=count, thickness=width, bore=bore,
                            center_x=centres[index], center_z=plate + washer, backlash=module * 0.05, operation=NEW))
        name = _newest(builder, known)[0]
        if angle:
            builder.add(solids.MoveBody(body=name, pivot=solids.MOVE_PIVOTS[0], angle_z=angle))
    if not plate_on:
        return
    # Grundplatte mit Achsen; die Achsen haben Spiel in der Bohrung, damit das Getriebe nach dem Druck läuft
    outer = [module * (count + 2) / 2 for count in teeth]
    start, end = centres[0] - outer[0] - 5, centres[-1] + outer[-1] + 5
    height = max(outer) * 2 + 10
    known = set(builder.state.bodies)
    builder.add(solids.Box(length=end - start, width=height, height=plate, center_x=(start + end) / 2, operation=NEW))
    base = _newest(builder, known)[0]
    if bore > 1:
        tall = washer + width + 1.0
        for centre in centres:
            builder.run([{"op": "cylinder", "diameter": bore - 0.4, "height": tall, "x": centre, "y": 0, "z": plate, "operation": "new", "id": "achse"}])
            builder.add(solids.CombineBodies(target=base, tools=[builder.ids["achse"]], operation=JOIN))
    builder.last_body = base


# --- Regalhalter ------------------------------------------------------------------------------------------------------

def _xz_extrude(builder: PlanBuilder, points: list, width: float, centre_y: float, operation: str) -> None:
    """Linienzug in der XZ-Ebene, quer (längs Y) aufgezogen und mittig um `centre_y`. Die Ebene XZ zeigt nach -Y, Skizzen-x
    ist Welt-X und Skizzen-y Welt-Z; der Ebenenversatz wirkt längs der Normale, daher das Minuszeichen."""
    from ..core import features as ft
    sketch = builder.add(sk.Sketch(plane="XZ", offset=-(centre_y + width / 2), entities=_outline(points)))
    builder.add(ft.Extrude(sketch=sketch.name, distance=width, operation=operation))


def _build_shelf_bracket(builder: PlanBuilder, values: dict) -> None:
    """Wand bei x = 0, Auflage oben in +X. Die Rippen liegen an den Seiten, damit die Schrauben in der Mitte frei bleiben."""
    depth, height, width, thick, hole = values["tiefe"], values["hoehe"], values["breite"], values["dicke"], values["bohrung"]
    _need(thick * 3 < min(depth, height), "Das Material ist zu dick für diesen Halter.")
    _need(hole + thick * 2 < width, "Die Bohrung passt nicht zwischen die Rippen.")
    known = set(builder.state.bodies)
    _xz_extrude(builder, [(0, 0), (thick, 0), (thick, height - thick), (depth, height - thick), (depth, height), (0, height)], width, 0.0, NEW)
    name = _newest(builder, known)[0]
    share = values["rippe"] / 100.0
    if share > 0:
        rib = [(thick, height - thick), (thick + (depth - thick) * share, height - thick), (thick, height - thick - (height - thick) * share)]
        for side in (1, -1):
            _xz_extrude(builder, rib, thick, side * (width - thick) / 2, JOIN)
    for count, start, end, make in (
            (int(values["loecher_regal"]), thick + hole * 1.5, depth - hole * 1.5,
             lambda place: {"on": ">Z", "x": place, "y": 0}),
            # Auf der Rückseite (<X) zeigt die Skizzen-y-Achse nach unten: Welt-Z = -y
            (int(values["loecher_wand"]), hole * 1.5, height - thick - hole * 1.5,
             lambda place: {"on": "<X", "x": 0, "y": -place})):
        if not count:
            continue
        _need(start < end, "Der Schenkel ist zu kurz für diese Bohrungen.")
        for index in range(count):
            place = (start + end) / 2 if count == 1 else start + (end - start) * index / (count - 1)
            builder.run([{"op": "hole", "diameter": hole, "depth": thick, "body": name, **make(place)}])
    builder.last_body = name


# --- Elektrikbox ------------------------------------------------------------------------------------------------------

# Seite -> (Fläche, Maß, das die Wandlänge bestimmt). Skizzen-x ist laut PlanBuilder.side_frame längs der Wand immer die
# positive Weltrichtung (X bzw. Y), „position“ bedeutet also auf gegenüberliegenden Wänden dieselbe Weltkoordinate.
_WALLS = {"vorne": ("<Y", "laenge"), "hinten": (">Y", "laenge"), "links": ("<X", "breite"), "rechts": (">X", "breite")}


def _opening_size(opening: dict) -> tuple[float, float]:
    """Breite und Höhe einer Öffnung; `_number` meldet fehlende oder falsche Angaben verständlich."""
    if opening.get("form", "rund") == "eckig":
        return _number(opening, "breite", positive=True), _number(opening, "hoehe", positive=True)
    diameter = _number(opening, "durchmesser", positive=True)
    return diameter, diameter


def _cut_opening(builder: PlanBuilder, body: str, side: str, x: float, y: float, opening: dict, wall: float) -> None:
    """Öffnung genau durch diese eine Wand schneiden (Tiefe = Wand), damit die gegenüberliegende heil bleibt."""
    if opening.get("form", "rund") == "eckig":
        width, height = _opening_size(opening)
        builder.run([{"op": "extrude", "on": side, "body": body, "distance": wall, "operation": "cut",
                      "profile": [{"type": "rect", "x": x, "y": y, "width": width, "height": height}]}])
    else:
        builder.run([{"op": "hole", "on": side, "body": body, "x": x, "y": y, "diameter": _opening_size(opening)[0], "depth": wall}])


def _spread(opening: dict, wall_length: float, size: float) -> list[float]:
    """Mitten der Öffnungen längs der Wand: gleichmäßig verteilt oder im genannten Abstand um `position`."""
    count = _count(opening, "anzahl", 1)
    centre = _number(opening, "position", 0.0)
    if "abstand" in opening:
        gap = _number(opening, "abstand", positive=True)
        _need(gap > size, f"Der Abstand {gap:g} ist kleiner als die Öffnung {size:g}.")
    else:
        gap = wall_length / (count + 1)
    return [centre + gap * (index - (count - 1) / 2) for index in range(count)]


def _build_electric_box(builder: PlanBuilder, values: dict) -> None:
    length, width, height, wall = values["laenge"], values["breite"], values["hoehe"], values["wand"]
    screw = values["schraube"]
    _need(wall * 2 < min(length, width) and wall < height, "Die Wand ist zu dick für diese Box.")
    builder.run([{"op": "box", "length": length, "width": width, "height": height, "operation": "new", "id": "unterteil"},
                 {"op": "shell", "thickness": wall, "open": ">Z", "body": "unterteil"}])
    tub = builder.ids["unterteil"]
    # Erst die Öffnungen, dann Dome und Laschen: `on` misst die Außenseite am Körper, und Laschen würden sie verschieben
    inset = max(screw * 1.2, wall + screw) if screw > 0 else 0.0
    keep_clear = inset + screw * 1.25 if screw > 0 else wall
    lid_offset = width + 10.0
    lid_openings = []
    for opening in values.get("ausgaenge", []):
        if not isinstance(opening, dict):
            raise PlanError("Jeder Ausgang muss ein Objekt sein.")
        opening = {"op": "Ausgang", **opening}
        side = opening.get("seite", "vorne")
        size_x, size_y = _opening_size(opening)
        if side in ("deckel", "boden"):
            x_places = _spread(opening, length, size_x)
            y = _number(opening, "y", 0.0)
            for x in x_places:
                _need(abs(x) + size_x / 2 + wall <= length / 2 and abs(y) + size_y / 2 + wall <= width / 2,
                      f"Die Öffnung bei x={x:g} passt nicht auf {side}.")
                if side == "boden":
                    _cut_opening(builder, tub, "<Z", x, -y, opening, wall)
                else:
                    lid_openings.append((x, y + lid_offset, opening))
            continue
        if side not in _WALLS:
            raise PlanError(f"Unbekannte Seite „{side}“; erlaubt sind vorne, hinten, links, rechts, deckel, boden.")
        face, measure = _WALLS[side]
        wall_length = values[measure]
        z = _number(opening, "z", height / 2 + wall / 2)
        _need(wall + size_y / 2 <= z <= height - size_y / 2, f"Die Öffnung auf der Seite {side} passt in der Höhe nicht (z = {z:g}).")
        for along in _spread(opening, wall_length, size_x):
            _need(abs(along) + size_x / 2 + wall <= wall_length / 2, f"Die Öffnung bei {along:g} passt nicht in die Wand {side}.")
            _need(abs(along) + size_x / 2 <= wall_length / 2 - keep_clear,
                  f"Die Öffnung bei {along:g} auf der Seite {side} trifft den Schraubdom in der Ecke.")
            _cut_opening(builder, tub, face, along, _side_y(face, z), opening, wall)
    corners = [(sx * (length / 2 - inset), sy * (width / 2 - inset)) for sx in (1, -1) for sy in (1, -1)]
    if screw > 0:
        for x, y in corners:
            builder.run([{"op": "cylinder", "diameter": screw * 2.5, "height": height - wall, "x": x, "y": y, "z": wall, "operation": "join"}])
        for x, y in corners:
            builder.run([{"op": "hole", "x": x, "y": y, "diameter": screw * 0.85, "depth": height - wall, "on": ">Z", "body": tub}])
    if values["laschen"] >= 1:
        hole = values["laschenloch"]
        reach = hole * 2.5
        thick = max(wall * 1.5, 3.0)
        for sign in (1, -1):
            x = sign * (length / 2 + reach / 2 - wall / 2)
            builder.run([{"op": "box", "length": reach + wall, "width": min(width * 0.5, reach * 2), "height": thick, "x": x, "operation": "join"}])
            builder.run([{"op": "hole", "x": sign * (length / 2 + reach / 2), "y": 0, "diameter": hole, "depth": thick, "on": "<Z", "body": tub}])
    # Der Deckel liegt neben dem Unterteil: So sieht man beide und kann sie getrennt drucken
    builder.run([{"op": "box", "length": length, "width": width, "height": wall, "y": lid_offset, "operation": "new", "id": "deckel"}])
    lid = builder.ids["deckel"]
    if screw > 0:
        for x, y in corners:
            builder.run([{"op": "hole", "x": x, "y": y + lid_offset, "diameter": screw * 1.1, "body": lid}])
    for x, y, opening in lid_openings:
        _cut_opening(builder, lid, ">Z", x, y, opening, wall)
    builder.last_body = tub


def _side_y(face: str, z: float) -> float:
    """Skizzen-y einer Seitenwand für die Welthöhe z: Auf >Y und <X zeigt Skizzen-y nach unten (Normale × x-Richtung)."""
    return -z if face in (">Y", "<X") else z


# --- Hülle für ein Gerät ----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Device:
    """Maße eines Geräts im geschlossenen Zustand (Länge = längste Seite der Grundfläche). `checked`: mit einer Quelle
    abgeglichen, sonst aus dem Gedächtnis – der Nutzer sieht den Unterschied in der Zusammenfassung."""
    title: str
    aliases: tuple[str, ...]
    length: float
    width: float
    height: float
    checked: bool = False


# Reihenfolge egal: Es gewinnt der längste passende Name („new 3ds xl“ vor „3ds xl“ vor „3ds“)
DEVICES = (
    Device("Nintendo 3DS", ("3ds",), 134.0, 74.0, 21.0, True),
    Device("Nintendo 3DS XL", ("3ds xl", "3dsxl"), 156.0, 93.0, 22.0),
    Device("New Nintendo 3DS", ("new 3ds", "new nintendo 3ds", "neuer 3ds", "neue 3ds"), 142.0, 80.6, 21.6, True),
    Device("New Nintendo 3DS XL", ("new 3ds xl", "new nintendo 3ds xl", "neuer 3ds xl", "neue 3ds xl"), 160.0, 93.5, 21.5, True),
    Device("Nintendo 2DS", ("2ds",), 144.0, 127.0, 20.3, True),
    Device("New Nintendo 2DS XL", ("2ds xl", "new 2ds xl"), 160.0, 86.4, 21.5, True),
    Device("Nintendo Switch", ("switch",), 239.0, 102.0, 13.9),
    Device("Nintendo Switch OLED", ("switch oled",), 242.0, 102.0, 13.9),
    Device("Nintendo Switch Lite", ("switch lite",), 208.0, 91.1, 13.9),
    Device("Steam Deck", ("steam deck", "steamdeck"), 298.0, 117.0, 49.0),
)
# Wörter, die eine Hülle für etwas meinen. „Case“ allein ist mehrdeutig, „Case für …“ nicht.
_SLEEVE_WORDS = re.compile(r"\b(hülle|huelle|schutzhülle|schutzhuelle|etui|schutzcase|schutzbox|tragebox|cover)\b|"
                           r"\b(case|tasche)\s+(für|fuer|for)\b", re.I)


def find_device(text: str) -> Device | None:
    """Das genannte Gerät; Namen zählen nur als ganze Wörter, damit z. B. „switch“ in „Lichtswitchbox“ nicht trifft."""
    lowered = " ".join(text.lower().split())
    best = None
    for device in DEVICES:
        for alias in device.aliases:
            if re.search(rf"(?<![\w]){re.escape(alias)}(?![\w])", lowered) and (best is None or len(alias) > best[0]):
                best = (len(alias), device)
    return best[1] if best else None


def _is_sleeve_request(text: str) -> bool:
    """Geht es um eine Hülle für ein bestimmtes Gerät? Dann darf das Gerät nicht unter den Tisch fallen."""
    return bool(_SLEEVE_WORDS.search(text)) or (find_device(text) is not None)


def _build_device_case(builder: PlanBuilder, values: dict) -> None:
    """Zweiteilige Schutzhülle um ein Gerät: Unterteil mit Innenrand, Deckel mit passender Stufe, Griffmulde zum Öffnen.

    Die Tasche ist so groß wie das Gerät plus Spiel. Geschlossen ergeben die Taschen von Unterteil und Deckel zusammen genau
    die Gerätehöhe plus Spiel; der Rand liegt außerhalb der Tasche und nimmt dem Gerät keinen Platz."""
    device_l, device_w, device_h = values["laenge"], values["breite"], values["hoehe"]
    _need(device_l > 0 and device_w > 0 and device_h > 0,
          "Für dieses Gerät kenne ich die Maße nicht. Bitte Länge, Breite und Höhe mit angeben, z. B. „Hülle für … 150x80x20“.")
    wall, play = values["wand"], values["spiel"]
    _need(wall >= 1.2, "Für den Rand zwischen den Teilen braucht die Wand mindestens 1,2 mm.")
    pocket_l, pocket_w = device_l + 2 * play, device_w + 2 * play
    outer_l, outer_w = pocket_l + 2 * wall, pocket_w + 2 * wall
    pocket_h = device_h + play
    deep, shallow = pocket_h * 0.6, pocket_h * 0.4
    lip_width, lip_height, fit = wall / 2, min(2.0, shallow * 0.8), 0.15     # `fit`: Luft zwischen Rand und Stufe
    corner = min(wall * 1.5, 4.0)
    pocket = {"type": "rect", "x": 0.0, "y": 0.0, "width": pocket_l, "height": pocket_w}

    builder.run([{"op": "box", "length": outer_l, "width": outer_w, "height": wall + deep, "operation": "new", "id": "unterteil"},
                 {"op": "fillet", "radius": corner, "edges": "vertical", "body": "unterteil"},
                 {"op": "extrude", "on": ">Z", "body": "unterteil", "distance": deep, "operation": "cut", "profile": [pocket]},
                 {"op": "extrude", "on": ">Z", "body": "unterteil", "distance": lip_height, "operation": "join", "profile": [
                     {"type": "rect", "x": 0.0, "y": 0.0, "width": pocket_l + 2 * lip_width, "height": pocket_w + 2 * lip_width}, pocket]}])
    # Griffmulde vorn: Sie schneidet Wand und Rand ein, damit man den Deckel mit dem Daumen abheben kann
    notch = min(pocket_l * 0.3, 30.0)
    top = wall + deep
    builder.run([{"op": "extrude", "on": "<Y", "body": "unterteil", "distance": wall, "operation": "cut", "profile": [
        {"type": "rect", "x": 0.0, "y": top - 1.0 + lip_height / 2 + 0.5, "width": notch, "height": lip_height + 3.0}]}])
    # Der Deckel liegt offen neben dem Unterteil (so lässt er sich ohne Stützen drucken)
    offset = outer_w + 10.0
    lid_pocket = {"type": "rect", "x": 0.0, "y": offset, "width": pocket_l, "height": pocket_w}
    recess = {"type": "rect", "x": 0.0, "y": offset, "width": pocket_l + 2 * (lip_width + fit), "height": pocket_w + 2 * (lip_width + fit)}
    builder.run([{"op": "box", "length": outer_l, "width": outer_w, "height": wall + shallow, "y": offset, "operation": "new", "id": "deckel"},
                 {"op": "fillet", "radius": corner, "edges": "vertical", "body": "deckel"},
                 {"op": "extrude", "on": ">Z", "body": "deckel", "distance": shallow, "operation": "cut", "profile": [lid_pocket]},
                 {"op": "extrude", "on": ">Z", "body": "deckel", "distance": lip_height, "operation": "cut", "profile": [recess, lid_pocket]}])
    builder.last_body = builder.ids["unterteil"]


# --- Figuren ----------------------------------------------------------------------------------------------------------

def _limb(builder: PlanBuilder, stations: list[tuple[float, float, float, float]]) -> None:
    """Weiches Körperteil durch Kreise (x, y, z, Durchmesser) auf waagerechten Ebenen, ins Vorhandene vereinigt."""
    names = [builder.add(sk.Sketch(offset=z, entities=[["Kreis", x, y, diameter / 2]])).name for x, y, z, diameter in stations]
    builder.add(solids.Loft(sketch=names[0], sketch2=names[1], sketch3=names[2] if len(names) > 2 else solids.NO_SKETCH,
                            more=names[3:], operation=JOIN))


def _ball(builder: PlanBuilder, x: float, y: float, z: float, diameter: float) -> None:
    builder.run([{"op": "sphere", "x": x, "y": y, "z": z, "diameter": diameter, "operation": "join"}])


def _build_figure(builder: PlanBuilder, values: dict) -> None:
    """Stilisierte Figur aus glatten Formen, ein zusammenhängender Körper auf einem Sockel und damit druckbar. Maße sind
    Anteile der Gesamthöhe; das Gesicht von vorn ist -Y. Feinheiten entstehen danach von Hand mit dem Werkzeug „Formen“."""
    height = values["hoehe"]
    scale = height / 100.0
    if values["art"] == "zauberer":
        _wizard(builder, scale)
    else:
        _person(builder, scale)


def _wizard(builder: PlanBuilder, s: float) -> None:
    """Zauberer: Gewand, Spitzhut mit geknickter Spitze, langer Bart und Stab."""
    builder.run([{"op": "cylinder", "diameter": 44 * s, "height": 3 * s, "operation": "new", "id": "figur"}])
    # Gewand als Drehteil: am Boden ausgestellt, zur Schulter schmal
    builder.run([{"op": "revolve", "operation": "join", "points": [
        [0, 2 * s], [17 * s, 2 * s], [15 * s, 12 * s], [11 * s, 30 * s], [9.5 * s, 45 * s], [10 * s, 54 * s], [7 * s, 60 * s], [0, 61 * s]]}])
    # Gürtel und Kopf
    builder.add(ex.Torus(center_z=38 * s, diameter=20.4 * s, section=2 * s, operation=JOIN))
    _ball(builder, 0, 0, 67 * s, 14 * s)
    # Nase und Augenbrauen geben dem Gesicht eine Richtung
    _ball(builder, 0, -6.6 * s, 66.5 * s, 2.6 * s)
    _ball(builder, -2.8 * s, -5.9 * s, 69 * s, 2.2 * s)
    _ball(builder, 2.8 * s, -5.9 * s, 69 * s, 2.2 * s)
    # Haare fallen hinten bis auf die Schultern, der Bart läuft vorn lang und spitz aus
    _limb(builder, [(0, 2.5 * s, 56 * s, 9 * s), (0, 3.5 * s, 62 * s, 14 * s), (0, 2 * s, 68 * s, 13 * s)])
    _limb(builder, [(0, -8.5 * s, 36 * s, 2 * s), (0, -8.8 * s, 46 * s, 7 * s), (0, -7.8 * s, 56 * s, 10.5 * s), (0, -5.6 * s, 64 * s, 9 * s)])
    # Hut: breite Krempe, dann eine sich verjüngende, nach hinten geknickte Spitze
    builder.run([{"op": "revolve", "operation": "join", "points": [
        [0, 70 * s], [8 * s, 70.5 * s], [15 * s, 70 * s], [15 * s, 71 * s], [8 * s, 72.5 * s], [0, 72.5 * s]]}])
    _limb(builder, [(0, 0, 71.5 * s, 14 * s), (0, 0.5 * s, 80 * s, 9 * s), (0, 2.5 * s, 89 * s, 5 * s), (0, 6.5 * s, 96 * s, 1.5 * s)])
    # Arm mit Ärmel zum Stab (Stab rechts), zweiter Arm hängt am Körper
    _limb(builder, [(15 * s, -6 * s, 40 * s, 6 * s), (15 * s, -4 * s, 45 * s, 7 * s), (13 * s, -1.5 * s, 51 * s, 6.5 * s), (9 * s, 0, 57 * s, 5.5 * s)])
    _limb(builder, [(-12.5 * s, -2 * s, 30 * s, 5.5 * s), (-12.5 * s, -1 * s, 38 * s, 6.5 * s), (-11 * s, 0, 48 * s, 6.5 * s), (-8.5 * s, 0, 57 * s, 5.5 * s)])
    _ball(builder, 15 * s, -6 * s, 39 * s, 5 * s)
    _ball(builder, -12.5 * s, -2 * s, 29.5 * s, 4.6 * s)
    # Stab: steht auf dem Sockel, Knauf oben. Die Hand liegt am Stab, sonst hinge er beim Druck frei
    builder.run([{"op": "cylinder", "diameter": 2.4 * s, "height": 78 * s, "x": 15 * s, "y": -8 * s, "z": 2 * s, "operation": "join"}])
    _ball(builder, 15 * s, -8 * s, 81 * s, 5.5 * s)


def _person(builder: PlanBuilder, s: float) -> None:
    """Allgemeine Menschfigur in Standpose."""
    builder.run([{"op": "cylinder", "diameter": 40 * s, "height": 3 * s, "operation": "new", "id": "figur"}])
    for side in (1, -1):
        # Fuß, Bein, Arm je Seite
        builder.run([{"op": "box", "length": 8 * s, "width": 14 * s, "height": 3 * s, "x": side * 6 * s, "y": -2.5 * s, "z": 2.5 * s, "operation": "join"}])
        _limb(builder, [(side * 6 * s, 0, 4 * s, 6 * s), (side * 6 * s, 0, 26 * s, 7.5 * s), (side * 5.5 * s, 0, 48 * s, 10 * s)])
        _limb(builder, [(side * 15.5 * s, 0, 40 * s, 4.2 * s), (side * 15 * s, 0, 58 * s, 5.5 * s), (side * 12.5 * s, 0, 76 * s, 6.5 * s)])
        _ball(builder, side * 15.5 * s, 0, 39 * s, 5.5 * s)
    _limb(builder, [(0, 0, 44 * s, 17 * s), (0, 0, 60 * s, 19 * s), (0, 0, 76 * s, 22 * s), (0, 0, 80 * s, 12 * s)])
    builder.run([{"op": "cylinder", "diameter": 6 * s, "height": 6 * s, "z": 79 * s, "operation": "join"}])
    _ball(builder, 0, 0, 91 * s, 16 * s)


# --- Getränkehalter ---------------------------------------------------------------------------------------------------

def _build_drink_holder(builder: PlanBuilder, values: dict) -> None:
    """Becher mit Boden, der ein Getränk aufnimmt: mit Wandplatte oder als Ständer, wahlweise mit Schlitz für den Henkel.
    `durchmesser` ist das Innenmaß, also das Getränk plus etwas Luft."""
    inner, height, wall, slot = values["durchmesser"], values["hoehe"], values["wand"], values["griff"]
    outer = inner + 2 * wall
    floor = wall
    _need(slot < inner * 0.8, "Der Henkelschlitz ist breiter als der Halter.")
    builder.run([{"op": "cylinder", "diameter": outer, "height": height + floor, "operation": "new", "id": "halter"},
                 {"op": "hole", "x": 0, "y": 0, "diameter": inner, "depth": height, "on": ">Z", "body": "halter"}])
    if slot > 0:
        # Schlitz vorn, von oben bis knapp über den Boden: Skizzen-y auf der Vorderseite ist die Welthöhe
        reach = height * 0.8
        builder.run([{"op": "extrude", "on": "<Y", "body": "halter", "distance": outer / 2, "operation": "cut", "profile": [
            {"type": "rect", "x": 0.0, "y": floor + height - reach / 2 + 1.0, "width": slot, "height": reach + 2.0}]}])
    if values["befestigung"] == "wand":
        hole, plate = values["schraube"], max(wall, 3.0)
        # Platte breiter als der Becher: Die Schrauben liegen außerhalb und bleiben mit dem Schrauber erreichbar
        wide = outer + hole * 6
        builder.run([{"op": "box", "length": wide, "width": plate, "height": height + floor, "y": outer / 2 - wall / 2 + plate / 2,
                      "operation": "join"}])
        for side in (1, -1):
            builder.run([{"op": "hole", "on": ">Y", "body": "halter", "x": side * (outer / 2 + hole * 1.5), "y": -(height + floor) / 2,
                          "diameter": hole, "depth": plate}])
    else:
        builder.run([{"op": "cylinder", "diameter": outer * 1.5, "height": 4.0, "operation": "join"},
                     {"op": "hole", "x": 0, "y": 0, "diameter": inner, "depth": height, "on": ">Z", "body": "halter"}])


# --- Katalog ----------------------------------------------------------------------------------------------------------

def _p(name, text, default, minimum, maximum, whole=False, unit="mm", scales=True) -> Parameter:
    return Parameter(name, text, default, minimum, maximum, whole, unit, scales)


PARTS = {part.key: part for part in (
    Part("fan", "Ventilator", ("ventilator", "lüfter", "luefter", "lüfterrad", "luefterrad", "flügelrad", "propeller", "rotor", "fan", "windrad"),
         "Fan. art: \"standventilator\" = complete desk fan with stand, motor and guard; \"lüfterrad\" = only the rotor/impeller/propeller.",
         (_p("durchmesser", "Raddurchmesser", 200, 20, 1000), _p("fluegel", "Flügel", 5, 2, 12, True, "Stück"),
          _p("anstellwinkel", "Anstellwinkel", 30, 5, 60, unit="°"), _p("nabe", "Nabendurchmesser", 40, 5, 200),
          _p("hoehe", "Gesamthöhe bis zur Achse", 300, 40, 2000), _p("fuss", "Fußdurchmesser", 180, 20, 800)),
         _build_fan, {"art": ("standventilator", "lüfterrad")}),
    Part("enclosure", "Gehäuse", ("gehäuse", "gehaeuse", "kiste", "schachtel", "box", "kasten", "enclosure"),
         "Closed box with wall, optional lid; not for a case around a named device (use device_case) (deckel 1/0) and screw posts in the corners (schraube = screw diameter, 0 = none).",
         (_p("laenge", "Länge", 100, 10, 1000), _p("breite", "Breite", 60, 10, 1000), _p("hoehe", "Höhe", 40, 5, 1000),
          _p("wand", "Wand", 2, 0.4, 20), _p("schraube", "Schraubendurchmesser", 3, 0, 12),
          _p("deckel", "Deckel (1 = ja)", 1, 0, 1, True, "")), _build_enclosure),
    Part("container", "Behälter", ("becher", "tasse", "vase", "stifthalter", "behälter", "behaelter", "topf", "dose", "cup", "container"),
         "Open container, cup, vase or pen holder. ecken: 0 = round, otherwise number of sides (6 = hexagonal). durchmesser is across the corners.",
         (_p("durchmesser", "Durchmesser", 70, 5, 1000), _p("hoehe", "Höhe", 90, 5, 1000), _p("wand", "Wand", 3, 0.4, 30),
          _p("ecken", "Ecken (0 = rund)", 0, 0, 12, True, "")), _build_container),
    Part("bracket", "Winkel", ("winkel", "bracket", "halter", "halterung", "konsole"),
         "L-shaped angle bracket from sheet: two legs, width, thickness, optional holes in the long leg.",
         (_p("schenkel1", "langer Schenkel", 60, 5, 1000), _p("schenkel2", "kurzer Schenkel", 40, 5, 1000),
          _p("breite", "Breite", 30, 3, 500), _p("dicke", "Dicke", 4, 0.5, 50),
          _p("bohrungen", "Bohrungen", 2, 0, 12, True, "Stück"), _p("bohrung", "Bohrungsdurchmesser", 6, 1, 50)), _build_bracket),
    Part("profile", "Profil", ("profil", "u-profil", "l-profil", "t-profil", "i-profil", "schiene", "träger", "traeger"),
         "Long profile with U, L, T or I cross-section (form).",
         (_p("laenge", "Länge", 100, 2, 5000), _p("breite", "Breite", 40, 2, 1000), _p("hoehe", "Höhe", 25, 2, 1000),
          _p("dicke", "Wandstärke", 3, 0.4, 100)), _build_profile, {"form": ("u", "l", "t", "i")}),
    Part("plate", "Platte", ("platte", "montageplatte", "grundplatte", "blech", "plate"),
         "Flat plate with a grid of holes. spalten x reihen holes; 2x2 are the four corners, 0 = no holes. randabstand is measured from the edge to the hole centre.",
         (_p("laenge", "Länge", 80, 2, 3000), _p("breite", "Breite", 50, 2, 3000), _p("dicke", "Dicke", 5, 0.4, 200),
          _p("bohrung", "Bohrungsdurchmesser", 5, 0, 100), _p("randabstand", "Randabstand", 8, 0.5, 500),
          _p("spalten", "Spalten", 2, 0, 20, True, "Stück"), _p("reihen", "Reihen", 2, 0, 20, True, "Stück"),
          _p("fase", "Fase oben", 0, 0, 20)), _build_plate),
    Part("flange", "Flansch", ("flansch", "flange", "nabenscheibe", "lochscheibe"),
         "Round flange: disc, hub on top, centre bore, holes on a bolt circle.",
         (_p("durchmesser", "Scheibe", 100, 10, 2000), _p("dicke", "Dicke", 10, 1, 200), _p("nabe", "Nabe", 40, 2, 1500),
          _p("nabenhoehe", "Nabenhöhe", 30, 0, 500), _p("bohrung", "Mittelbohrung", 20, 0, 1000),
          _p("lochkreis", "Lochkreis", 80, 5, 2000), _p("loecher", "Löcher", 6, 0, 36, True, "Stück"),
          _p("lochdurchmesser", "Lochdurchmesser", 8, 1, 100)), _build_flange),
    Part("sleeve", "Hülse", ("hülse", "huelse", "abstandshülse", "buchse", "distanz", "rohr", "sleeve", "spacer"),
         "Tube, spacer or bushing with optional chamfer.",
         (_p("aussen", "Außendurchmesser", 12, 1, 1000), _p("innen", "Innendurchmesser", 6, 0.5, 990),
          _p("laenge", "Länge", 20, 0.5, 2000), _p("fase", "Fase", 0, 0, 20)), _build_sleeve),
    Part("gear", "Zahnrad", ("zahnrad", "ritzel", "gear"), "Spur gear.",
         (_p("zaehne", "Zähne", 20, 6, 200, True, "Stück"), _p("modul", "Modul", 2, 0.3, 20),
          _p("breite", "Breite", 10, 1, 300), _p("bohrung", "Bohrung", 6, 0, 500)), _build_gear),
    Part("bolt", "Schraube", ("schraube", "bolt", "screw"), "Hex head bolt without cut thread. durchmesser = shaft (M6 = 6).",
         (_p("durchmesser", "Schaftdurchmesser", 6, 1, 60), _p("laenge", "Schaftlänge", 30, 2, 500)), _build_bolt),
    Part("nut", "Mutter", ("mutter", "sechskantmutter", "nut"), "Hex nut without cut thread (M6: durchmesser 6).",
         (_p("durchmesser", "Gewindedurchmesser", 6, 1, 60),), _build_nut),
    Part("pulley", "Riemenscheibe", ("riemenscheibe", "rolle", "seilrolle", "pulley"), "Pulley wheel with a V groove and centre bore.",
         (_p("durchmesser", "Durchmesser", 50, 8, 1000), _p("breite", "Breite", 16, 3, 300), _p("bohrung", "Bohrung", 8, 1, 500),
          _p("nut", "Nuttiefe", 5, 0.5, 100)), _build_pulley),
    Part("knob", "Drehknopf", ("knopf", "drehknopf", "griff", "knob"), "Ribbed control knob with an axle hole from below.",
         (_p("durchmesser", "Durchmesser", 30, 5, 200), _p("hoehe", "Höhe", 18, 3, 200), _p("bohrung", "Achsbohrung", 6, 1, 100),
          _p("rillen", "Rillen", 18, 4, 60, True, "Stück")), _build_knob),
    Part("device_case", "Hülle für ein Gerät", ("hülle", "huelle", "schutzhülle", "etui", "schutzcase"),
         "Protective two-part case that fits a specific device. geraet: the device named by the user. laenge, breite, hoehe are the "
         "DEVICE sizes, not the case; give them only if the user stated them.",
         (_p("laenge", "Gerät Länge", 0, 0, 1000, scales=False), _p("breite", "Gerät Breite", 0, 0, 1000, scales=False),
          _p("hoehe", "Gerät Höhe", 0, 0, 500, scales=False), _p("wand", "Wand", 2.4, 1.2, 10, scales=False),
          _p("spiel", "Spiel rundum", 0.5, 0, 5, scales=False)), _build_device_case),
    Part("figure", "Figur", ("figur", "figürchen", "statue", "statuette", "miniatur", "zauberer", "magier", "gandalf", "merlin", "wizard",
                             "mensch", "person", "männchen"),
         "Stylised standing figure on a base. art: \"zauberer\" = wizard (Gandalf, Merlin, mage) with hat, beard and staff; \"mensch\" = plain person. "
         "hoehe is the total height.",
         (_p("hoehe", "Gesamthöhe", 100, 20, 1000),), _build_figure, {"art": ("zauberer", "mensch")}),
    Part("drink_holder", "Getränkehalter", ("getränkehalter", "getraenkehalter", "getränkehalterung", "flaschenhalter", "flaschenhalterung",
                                            "dosenhalter", "becherhalter", "tassenhalter", "cupholder", "getränk", "getraenk"),
         "Drink, bottle, can or cup holder. durchmesser = inside diameter (drink plus a little air). befestigung: \"wand\" = screwed to a wall, "
         "\"stand\" = stands on a table. griff = width of a slot for a cup handle, 0 = none.",
         (_p("durchmesser", "Innendurchmesser", 72, 20, 300), _p("hoehe", "Höhe", 70, 10, 400), _p("wand", "Wand", 3, 0.8, 15, scales=False),
          _p("griff", "Henkelschlitz", 0, 0, 200, scales=False), _p("schraube", "Schraubenloch", 4.5, 2, 12, scales=False)),
         _build_drink_holder, {"befestigung": ("wand", "stand")}),
    Part("fan_adapter", "Lüfteradapter", ("lüfteradapter", "luefteradapter", "adapter", "lüfterhalter", "reduzierung", "absaugadapter", "schlauch", "schlauchadapter"),
         "Air duct adapter from a computer fan to a smaller or larger fan or to a round hose. ausgang: \"lüfter\" = second fan flange, "
         "\"schlauch\" = round hose stub. lochabstand values 0 = standard spacing of that fan size.",
         (_p("luefter1", "Lüfter Eingang", 120, 30, 250, scales=False), _p("luefter2", "Lüfter Ausgang", 80, 30, 250, scales=False),
          _p("schlauch", "Schlauchdurchmesser außen", 50, 8, 250, scales=False), _p("stutzen", "Stutzenlänge", 25, 3, 200, scales=False),
          _p("laenge", "Länge des Übergangs", 40, 3, 400, scales=False), _p("wand", "Wand", 2, 0.6, 10, scales=False),
          _p("flansch", "Flanschdicke", 3, 1, 20, scales=False), _p("versatz_x", "Versatz X", 0, -200, 200, scales=False),
          _p("versatz_y", "Versatz Y", 0, -200, 200, scales=False), _p("schraube", "Schraubenloch", 4.3, 1.5, 10, scales=False),
          _p("lochabstand1", "Lochabstand Eingang", 0, 0, 250, scales=False),
          _p("lochabstand2", "Lochabstand Ausgang", 0, 0, 250, scales=False)),
         _build_fan_adapter, {"ausgang": ("lüfter", "schlauch")}),
    Part("gear_train", "Zahnradmechanismus", ("mechanismus", "zahnradmechanismus", "getriebe", "zahnradgetriebe", "zahnräder", "zahnraeder",
                                             "übersetzung", "uebersetzung", "gearbox"),
         "Gear train: two or three meshing spur gears in a row at the exact centre distance, optional base plate with axles. "
         "zaehne3 0 = only two gears. For a ratio like 3:1 choose zaehne2 = 3 * zaehne1.",
         (_p("zaehne1", "Zähne Rad 1", 15, 6, 200, True, "Stück"), _p("zaehne2", "Zähne Rad 2", 30, 6, 200, True, "Stück"),
          _p("zaehne3", "Zähne Rad 3 (0 = keins)", 0, 0, 200, True, "Stück"), _p("modul", "Modul", 2, 0.3, 20, scales=False),
          _p("breite", "Zahnbreite", 10, 1, 300, scales=False), _p("bohrung", "Bohrung", 5, 0, 200, scales=False),
          _p("grundplatte", "Grundplatte (1 = ja)", 1, 0, 1, True, ""), _p("plattendicke", "Plattendicke", 5, 1, 50, scales=False)),
         _build_gear_train),
    Part("shelf_bracket", "Regalhalter", ("regalhalter", "regalträger", "regaltraeger", "regalwinkel", "wandhalter", "wandkonsole"),
         "Shelf bracket: wall leg and shelf leg with two side ribs, screw holes in both legs.",
         (_p("tiefe", "Auflage (Regaltiefe)", 150, 20, 1000), _p("hoehe", "Wandschenkel", 120, 20, 1000), _p("breite", "Breite", 40, 8, 300),
          _p("dicke", "Materialdicke", 5, 1, 40, scales=False), _p("loecher_wand", "Löcher Wand", 2, 0, 12, True, "Stück"),
          _p("loecher_regal", "Löcher Auflage", 2, 0, 12, True, "Stück"), _p("bohrung", "Bohrungsdurchmesser", 5, 1.5, 30, scales=False),
          _p("rippe", "Rippenlänge in Prozent (0 = keine)", 80, 0, 100, unit="%")), _build_shelf_bracket, strong=("regal",)),
    Part("electric_box", "Elektrikbox", ("elektrikbox", "elektrobox", "elektrik", "elektro", "verteilerdose", "verteilerkasten", "abzweigdose",
                                        "abzweigkasten", "schaltkasten", "schaltschrank", "anschlussdose", "anschlussbox", "klemmkasten",
                                        "kabelbox", "kabeldose", "junction", "ausgäng", "ausgang", "kabelausg"),
         "Electrical box with lid and openings (outlets, cable glands, sockets, switches) in its walls.",
         (_p("laenge", "Länge (X)", 120, 20, 1000), _p("breite", "Breite (Y)", 80, 20, 1000), _p("hoehe", "Höhe (Z)", 50, 10, 1000),
          _p("wand", "Wand", 2.5, 0.8, 20, scales=False), _p("schraube", "Deckelschraube (0 = keine)", 3, 0, 8, scales=False),
          _p("laschen", "Befestigungslaschen (1 = ja)", 0, 0, 1, True, ""), _p("laschenloch", "Laschenbohrung", 5, 2, 15, scales=False)),
         _build_electric_box,
         lists={"ausgaenge": 'list of openings. Each: {"seite": "vorne"|"hinten"|"links"|"rechts"|"deckel"|"boden", "form": "rund"|"eckig", '
                             '"durchmesser": d, "breite": w, "hoehe": h, "anzahl": n, "abstand": spacing between centres, '
                             '"position": centre along the wall measured from the middle of the wall (towards +X or +Y), '
                             '"z": centre height above the floor}. Use durchmesser for rund, breite and hoehe for eckig. '
                             'Leave out what the user did not state: several openings spread evenly, height defaults to the middle.'}),
)}


def system_prompt() -> str:
    """Anweisung ans Modell: nur Teil und Maße bestimmen, nicht konstruieren."""
    lines = []
    for part in PARTS.values():
        names = [f"{item.name} ({item.text}, {item.unit or 'number'}, default {item.default:g})" for item in part.parameters]
        names += [f'{name}: one of {list(allowed)}' for name, allowed in part.choices.items()]
        names += [f"{name}: {text}" for name, text in part.lists.items()]
        lines.append(f'- "{part.key}": {part.description} Parameters: {"; ".join(names)}')
    return ("You read a request for a part (usually German) and pick the matching entry of this catalogue.\n"
            'Answer with one JSON object only: {"part": key, "params": {name: value}, "extras": [text, ...]}.\n'
            '"extras" lists everything the user asks for that these params cannot express: an extra mount, clip, cutout, '
            'shape or feature. It is empty only if the catalogue part covers the whole request.\n'
            "Put only sizes the user really stated into params; leave everything else out, defaults fill the gaps.\n"
            "A diameter stays a diameter, never halve it. Numbers without a unit are millimetres; convert cm to mm.\n"
            'If the catalogue has no entry for exactly the thing named, answer {"part": null}. Never pick the nearest entry, '
            "a drink holder is not a flange. Never invent another key.\n\nCatalogue:\n" + "\n".join(lines))


# Wörter, die viele Teile meinen können: Sie helfen, wenn das Modell nichts erkennt, überstimmen es aber nicht
_GENERIC_WORDS = {"box", "kiste", "kasten", "case", "halter", "halterung", "griff", "rolle", "blech", "adapter", "rohr", "lüfter", "luefter",
                  "dose", "topf", "knopf", "platte", "profil", "schiene", "fan", "mensch", "person"}
# „Halterung für einen Monitor“ nennt ein Ding, das der Katalog nicht kennt: Das darf kein allgemeiner Winkel werden
_HOLDER_FOR = re.compile(r"\b(halter|halterung)\s+(für|fuer|for)\b", re.I)


_NUMBER = re.compile(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*(mm|cm|m\b|°|grad)?", re.I)
DIMENSIONS = re.compile(r"(\d+(?:[.,]\d+)?)\s*[x×*]\s*(\d+(?:[.,]\d+)?)(?:\s*[x×*]\s*(\d+(?:[.,]\d+)?))?", re.I)


def stated_numbers(request: str) -> list[float]:
    """Die Zahlen, die in der Beschreibung Maße sind. „M3“ und „3DS“ zählen nicht: Da passt keine Zahl im Plan genau.
    Kleine ganze Zahlen ohne Einheit sind meist Anzahlen („4 Löcher“): Vier Eckbohrungen enthalten keine 4."""
    found = []
    for match in _NUMBER.finditer(request):
        if request[match.end():match.end() + 1].isalpha():
            continue    # „3DS“; „2x3“ zählt über das eigene Muster
        value = float(match.group(1).replace(",", "."))
        unit = (match.group(2) or "").lower()
        value *= 10.0 if unit == "cm" else 1000.0 if unit == "m" else 1.0
        if value > 12 or unit or not value.is_integer():
            found.append(value)
    for match in DIMENSIONS.finditer(request):
        found += [float(text.replace(",", ".")) for text in match.groups() if text]
    return list(dict.fromkeys(found))


def _word_matches(key: str, word: str) -> bool:
    """Trifft das Katalogwort dieses Wort? Kurze Wörter nur genau, längere auch als Anfang oder Ende („Tischventilator“).
    Allgemeine Wörter gelten nur ganz: Ein „Getränkehalter“ ist kein Winkel, nur weil er auf „halter“ endet."""
    if key in _GENERIC_WORDS:
        return word == key
    return word == key or (len(key) >= 4 and word.startswith(key)) or (len(key) >= 5 and word.endswith(key))


def _words_of(text: str) -> list[str]:
    return re.findall(r"[\wäöüß-]+", text.lower())


def _strong_hit(part: Part, text: str) -> bool:
    return any(word.startswith(key) for key in part.strong for word in _words_of(text))


def _mentions(part: Part, text: str) -> bool:
    words = _words_of(text)
    return any(_word_matches(key, word) for key in (*part.words, *part.strong) for word in words)


def guess_part(text: str) -> Part | None:
    """Teil anhand der Wörter der Beschreibung (auch ohne Modell)."""
    found = _guess(text)
    return found[0] if found else None


def _guess(text: str) -> tuple[Part, str] | None:
    """Teil und treffendes Wort. Längere Treffer zählen mehr: „Zahnrad“ vor „rad“."""
    words = _words_of(text)
    for part in PARTS.values():
        for key in part.strong:
            if any(word.startswith(key) for word in words):
                return part, key
    best, best_word = None, ""
    for part in PARTS.values():
        for key in part.words:
            if len(key) > len(best_word) and any(_word_matches(key, word) for word in words):
                best, best_word = part, key
    return (best, best_word) if best else None


@dataclass
class Choice:
    """Was aus Beschreibung und Modellantwort geworden ist."""
    part: Part
    values: dict
    stated: set                 # vom Modell genannte Namen; der Rest sind Vorgaben
    problems: list


def read_choice(reply: str, request: str) -> Choice | None:
    """Antwort des Modells prüfen. Ein vom Modell abgelehntes oder erfundenes Teil wird, wenn möglich, aus den Wörtern
    der Beschreibung bestimmt; unpassende Maße fallen auf die Vorgabe und werden gemeldet. None: nichts passt."""
    data = extract_json_object(reply) if reply else {}
    key = data.get("part")
    part = PARTS.get(key) if isinstance(key, str) else None
    guessed = _guess(request)
    # Eine Hülle für ein bestimmtes Gerät steht über allem: Sonst baut „Case für einen 3DS“ ein leeres Gehäuse mit Vorgabemaßen
    if _is_sleeve_request(request) and (part is None or part.key != "device_case"):
        part, data, guessed = PARTS["device_case"], {}, None
    # Sprachmodelle greifen auch bei Unbekanntem zum Nächstbesten (Getränkehalter -> Flansch). Deshalb zählt ihre Wahl nur, wenn
    # die Beschreibung das Teil auch nennt. Lieber ehrlich ablehnen als etwas Falsches bauen; die Maße liest das Modell weiter.
    if part is not None and part.key != "device_case" and not _mentions(part, request):
        part, data = None, {}
    if _HOLDER_FOR.search(request) and not any(_strong_hit(item, request) for item in PARTS.values()):
        return None
    # Die Wörter des Nutzers gehen vor: Sagt jemand „Zahnrad“, ist das kein Flansch, auch wenn das Modell es meint.
    # Allgemeine Wörter wie „Box“ überstimmen es aber nicht („Box mit Kabelausgängen“ darf es als Elektrikbox lesen).
    # Nennt die Beschreibung auch das Teil des Modells, bleibt es dabei: Ein „Getriebe auf einer Grundplatte“ ist keine Platte.
    if guessed is not None and (part is None or (part.key != guessed[0].key and guessed[1] not in _GENERIC_WORDS
                                                 and not _mentions(part, request))):
        part, data = guessed[0], (data if part is None else {})
    if part is None:
        return None
    raw = data.get("params") if isinstance(data.get("params"), dict) else {}
    values, stated, problems = values_for(part, raw, request)
    return Choice(part, values, stated, problems)


def values_for(part: Part, raw: dict, request: str) -> tuple[dict, set, list]:
    """Maße eines Teils aus den Angaben des Modells: geprüft, ergänzt und auf ihre Grenzen beschränkt. Auch der freie
    Entwurf nutzt das, wenn er ein Katalogteil als Baustein einsetzt."""
    values, stated, problems = {}, set(), []
    for item in part.parameters:
        values[item.name] = float(item.default)
        if item.name not in raw:
            continue
        number = raw[item.name]
        if isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(number):
            problems.append(f"{item.text}: „{number}“ ist keine Zahl")
        elif not item.minimum <= number <= item.maximum:
            problems.append(f"{item.text}: {number:g} liegt außerhalb von {item.minimum:g}…{item.maximum:g} {item.unit}")
        else:
            values[item.name] = float(round(number)) if item.whole else float(number)
            stated.add(item.name)
    if part.key == "device_case":
        _fill_device(values, stated, request)
    _scale_defaults(part, values, stated)
    for name in part.lists:
        # Listen prüft der Generator Eintrag für Eintrag: Nur er weiß, was an dieser Stelle passt
        entries = raw.get(name)
        values[name] = entries if isinstance(entries, list) else []
        if values[name]:
            stated.add(name)
    for name, allowed in part.choices.items():
        chosen = raw.get(name)
        if chosen not in allowed:
            chosen = _choice_from_words(part, name, request, raw)
        values[name] = chosen if chosen in allowed else allowed[0]
        if chosen in allowed:
            stated.add(name)
    return values, stated, problems


def uncovered_wishes(reply: str, choice: Choice, request: str) -> list[str]:
    """Was die Beschreibung will, das dieses Katalogteil nicht abdeckt. Dann darf der Katalog nicht bauen: Er würde die
    Wünsche stillschweigend übergehen. Zwei Quellen, weil das Modell solche Wünsche mal vergisst: seine eigene Aufzählung
    und Maße aus dem Text, die in keinem Parameter gelandet sind."""
    data = extract_json_object(reply) if reply else {}
    extras = data.get("extras")
    wishes = [str(item) for item in extras if str(item).strip()] if isinstance(extras, list) else []
    # Das Modell kennt das Teil nicht, und nur ein allgemeines Wort wie „Halter“ passt: Das ist kein Grund für einen Winkel
    guessed = _guess(request)
    if reply and data.get("part") is None and guessed is not None and guessed[1] in _GENERIC_WORDS:
        wishes.append(request)
    numbers: list[float] = []
    _flat_numbers(choice.values, numbers)
    for number in stated_numbers(request):
        if not any(abs(number - value) < 0.01 for value in numbers):
            wishes.append(f"{number:g} mm")
    return wishes


def _flat_numbers(value, into: list) -> None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        into.append(float(value))
    elif isinstance(value, dict):
        for entry in value.values():
            _flat_numbers(entry, into)
    elif isinstance(value, list):
        for entry in value:
            _flat_numbers(entry, into)


def _fill_device(values: dict, stated: set, request: str) -> None:
    """Gerätemaße aus der Liste, wenn sie nicht genannt sind; genannte Maße haben immer Vorrang. Ohne bekanntes Gerät und ohne
    Maße bleiben sie 0, und der Generator fragt nach, statt eine Hülle in erfundener Größe zu bauen."""
    device = find_device(request)
    values["geraet"] = device
    if device is None:
        return
    for name, size in (("laenge", device.length), ("breite", device.width), ("hoehe", device.height)):
        if name not in stated:
            values[name] = size
            stated.add(name)


def _scale_defaults(part: Part, values: dict, stated: set) -> None:
    """Nicht genannte Längen wachsen mit: Bei „Flansch Ø300“ passen Nabe und Lochkreis der Vorgabe sonst nicht mehr
    (Winkel und Anzahlen bleiben). Maßstab ist das erste genannte Längenmaß."""
    first = next((item for item in part.parameters if item.name in stated and item.unit == "mm" and item.default), None)
    if first is None:
        return
    factor = values[first.name] / first.default
    for item in part.parameters:
        if item.name not in stated and item.unit == "mm" and item.scales:
            values[item.name] = min(max(round(item.default * factor, 1), item.minimum), item.maximum)


def _choice_from_words(part: Part, name: str, request: str, raw: dict) -> str | None:
    """Auswahlwert aus der Beschreibung oder den genannten Maßen, falls das Modell keinen nennt. Ohne das fiele z. B. ein
    genannter Schlauchdurchmesser unter den Tisch, weil die Vorgabe einen Lüfterflansch baut."""
    text = request.lower()
    if name == "befestigung" and re.search(r"\b(stand|ständer|tisch|steht|stehend)", text):
        return "stand"
    if name == "art" and part.key == "figure":
        return "mensch" if re.search(r"mensch|person|männchen", text) else "zauberer"
    if name == "ausgang" and ("schlauch" in raw or "stutzen" in raw or re.search(r"schlauch|stutzen|rohr", text)):
        return "schlauch"
    if name == "form":
        found = re.search(r"\b([ulti])[- ]?profil", text)
        return found.group(1) if found else None
    if name == "art" and re.search(r"lüfterrad|luefterrad|propeller|rotor|windrad|flügelrad", text):
        return "lüfterrad"
    return None


def summary(choice: Choice) -> str:
    """Lesbare Zusammenfassung für den Nutzer: So sieht man sofort, welche Maße gelesen und welche ergänzt wurden."""
    device = choice.values.get("geraet")
    source = "abgeglichen mit Herstellerangaben" if device and device.checked else "aus dem Gedächtnis"
    lines = [f"{choice.part.title}: {device.title} ({source}; vor dem Druck bitte nachmessen)" if device else choice.part.title]
    for item in choice.part.parameters:
        mark = "" if item.name in choice.stated else "  (Vorgabe)"
        lines.append(f"  {item.text}: {choice.values[item.name]:g} {item.unit}{mark}".rstrip())
    for name in choice.part.choices:
        lines.append(f"  {name}: {choice.values[name]}" + ("" if name in choice.stated else "  (Vorgabe)"))
    for name in choice.part.lists:
        for entry in choice.values[name]:
            lines.append("  " + _describe_entry(entry))
    return "\n".join(lines)


def _describe_entry(entry) -> str:
    """Ein Listeneintrag lesbar, z. B. „Ausgang vorne: 2 × rund, durchmesser 20“."""
    if not isinstance(entry, dict):
        return f"Ausgang: {entry}"
    head = f"Ausgang {entry.get('seite', 'vorne')}: {entry.get('anzahl', 1)} × {entry.get('form', 'rund')}"
    details = [f"{key} {value}" for key, value in entry.items() if key not in ("seite", "anzahl", "form", "op")]
    return head + (", " + ", ".join(details) if details else "")


def titles() -> str:
    return ", ".join(part.title for part in PARTS.values())
