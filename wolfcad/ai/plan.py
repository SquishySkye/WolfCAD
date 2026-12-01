# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Bauplan des KI-Entwurfs: die Antwort eines Modells prüfen und als gewöhnliche Timeline-Schritte anlegen.

Der Bauplan ist eine JSON-Liste von Schritten aus einer festen Auswahl (siehe `STEP_BUILDERS`). Alles andere wird
abgelehnt; die Fehlermeldung geht zurück ans Modell, damit es sich verbessern kann. Weil am Ende normale Features
stehen, lässt sich das Ergebnis wie jedes selbst gebaute Teil in der Timeline ändern.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable

from OCP.Bnd import Bnd_Box
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepBndLib import BRepBndLib
from OCP.GeomAbs import GeomAbs_Line

from ..core import features as ft
from ..core import sketch as sk
from ..core import solids
from ..core.timeline import Timeline

# Grenzen gegen Ausreißer: mehr Schritte oder größere Maße hat kein sinnvolles Teil, und der Geometriekern würde
# bei riesigen Mustern minutenlang rechnen
MAX_STEPS = 60
MAX_SIZE = 100_000.0
MAX_COUNT = 200

_OPERATIONS = {"new": "Neuer Körper", "join": "Vereinigen", "cut": "Ausschneiden", "intersect": "Schnittmenge"}
_SIDES = (">Z", "<Z", ">X", "<X", ">Y", "<Y")
_OPENINGS = {">Z": "Oben (+Z)", "<Z": "Unten (−Z)", ">X": "Rechts (+X)", "<X": "Links (−X)", ">Y": "Hinten (+Y)",
             "<Y": "Vorne (−Y)"}
_EDGE_FILTERS = ("all", "top", "bottom", "vertical")

SYSTEM_PROMPT = """You are a CAD engineer. Turn the user's request into a build plan for a parametric CAD program.
Answer with one JSON object only: {"steps": [ ... ]}. No prose, no comments. All sizes are millimetres, angles degrees.
World axes: X right, Y back, Z up. Build every part completely: holes, recesses and rounded edges count as well.

Each step has "op" and may have "id" (your name for the body it makes, to refer to it later).
Adding material: "operation" says how the shape meets what exists: "new" (separate body), "join" (default),
"cut" (remove material), "intersect".

Steps:
{"op":"box","length":X size,"width":Y size,"height":Z size,"x":0,"y":0,"z":0,"operation":"join"}
  x,y = centre of the base, z = height of the base. The box grows upwards from z.
{"op":"cylinder","diameter":d,"height":h,"x":0,"y":0,"z":0,"operation":"join"}  stands on z, axis along Z.
{"op":"sphere","diameter":d,"x":0,"y":0,"z":0,"operation":"join"}  x,y,z = centre.
{"op":"extrude","profile":[shape,...],"distance":d,"z":0,"operation":"join"}
  Profile on a horizontal plane at height z, pulled upwards by distance. Shapes inside another shape become holes.
  Shapes: {"type":"rect","x":cx,"y":cy,"width":w,"height":h}, {"type":"circle","x":cx,"y":cy,"radius":r},
  {"type":"polygon","points":[[x,y],[x,y],[x,y],...]} (closed automatically).
{"op":"extrude","on":">Z","body":"id","profile":[...],"distance":d,"operation":"cut"}
  Sketch on a side of a body instead: ">Z" top, "<Z" bottom, ">X" ">Y" "<X" "<Y" sides. Profile coordinates are measured
  from the middle axis of the world, so x,y still mean world X,Y on top/bottom. "cut" goes into the body, "join" outwards.
{"op":"revolve","points":[[radius,z],...],"angle":360,"operation":"join"}  Closed outline turned around the Z axis.
{"op":"hole","x":0,"y":0,"diameter":d,"depth":0,"on":">Z","body":"id"}  Drills into that side. depth 0 = all the way through.
{"op":"fillet","radius":r,"edges":"all","body":"id"}  edges: "all","top","bottom","vertical".
{"op":"chamfer","distance":d,"edges":"top","body":"id"}  same edges choice.
{"op":"shell","thickness":t,"open":">Z","body":"id"}  Hollow out, leaving that side open.
{"op":"mirror","plane":"YZ","body":"id","operation":"join"}  plane: "XY","XZ","YZ" through the origin.
{"op":"pattern_rect","axis":"X","count":n,"spacing":s,"axis2":"Y","count2":1,"spacing2":0,"body":"id","operation":"join"}
{"op":"pattern_circular","axis":"Z","count":n,"angle":360,"body":"id","operation":"join"}  Around an axis through the origin.
{"op":"move","x":0,"y":0,"z":0,"rotate_x":0,"rotate_y":0,"rotate_z":0,"copy":false,"body":"id"}
{"op":"combine","target":"id","tools":["id",...],"operation":"join"}

"body" may be an "id", "last" (default, the newest body) or the name of an existing body.
Do the shell before fillets and chamfers (a shell often fails on rounded bodies). Round edges last.
Pattern a detail while it is a separate body, then combine it.
Everything is centred on the world origin: a box of length 80 reaches from x=-40 to x=+40, so its corners are at +-40.
Use the fewest steps that make the part. Never add a box or anything else that was not asked for.

Example: "Plate 80x50x5 with four 5 mm holes in the corners, 8 mm from the edge, top edges chamfered 1 mm"
{"steps":[{"op":"box","length":80,"width":50,"height":5,"id":"plate"},
{"op":"hole","x":32,"y":17,"diameter":5,"body":"plate"},{"op":"hole","x":-32,"y":17,"diameter":5,"body":"plate"},
{"op":"hole","x":32,"y":-17,"diameter":5,"body":"plate"},{"op":"hole","x":-32,"y":-17,"diameter":5,"body":"plate"},
{"op":"chamfer","distance":1,"edges":"top","body":"plate"}]}

Example: "Cup, 70 mm diameter, 90 mm high, 3 mm wall"
{"steps":[{"op":"cylinder","diameter":70,"height":90,"id":"cup"},{"op":"shell","thickness":3,"open":">Z","body":"cup"}]}

Example: "Flange: disc 100x10, hub 40x30 on top, 20 mm bore through everything, six 8 mm holes on an 80 mm circle"
{"steps":[{"op":"cylinder","diameter":100,"height":10,"id":"f"},{"op":"cylinder","diameter":40,"height":30,"z":10},
{"op":"hole","x":0,"y":0,"diameter":20,"body":"f"},
{"op":"hole","x":40,"y":0,"diameter":8,"body":"f"},{"op":"hole","x":20,"y":34.64,"diameter":8,"body":"f"},
{"op":"hole","x":-20,"y":34.64,"diameter":8,"body":"f"},{"op":"hole","x":-40,"y":0,"diameter":8,"body":"f"},
{"op":"hole","x":-20,"y":-34.64,"diameter":8,"body":"f"},{"op":"hole","x":20,"y":-34.64,"diameter":8,"body":"f"}]}

Example: "Angle bracket: legs 50 and 30 mm, 20 wide, 2 thick" (a wall stands on the floor plate, boxes touch and join)
{"steps":[{"op":"box","length":50,"width":20,"height":2,"id":"b"},{"op":"box","length":2,"width":20,"height":28,"x":-24,"z":2}]}
"""

# Grobes Schema für Ollama: erzwingt gültiges JSON mit Schrittliste; die Einzelheiten prüft `build_step`
RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {"steps": {"type": "array", "items": {"type": "object", "properties": {"op": {"type": "string"}},
                                                        "required": ["op"]}}},
    "required": ["steps"],
}


class PlanError(Exception):
    """Der Bauplan passt nicht; der Text wird auch dem Modell zur Verbesserung geschickt."""


# --- Antwort lesen ----------------------------------------------------------------------------------------------------

def extract_steps(reply: str) -> list[dict]:
    """Die Schrittliste aus der Antwort; toleriert Codeblöcke und Text rund um das JSON."""
    text = reply.strip()
    fenced = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    if not text.startswith(("{", "[")):
        start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
        if start < 0:
            raise PlanError("Die Antwort enthält kein JSON.")
        text = text[start:]
    try:
        data, _end = json.JSONDecoder().raw_decode(text)
    except ValueError as error:
        raise PlanError(f"Die Antwort ist kein gültiges JSON: {error}") from error
    steps = data.get("steps") if isinstance(data, dict) else data
    if not isinstance(steps, list) or not steps:
        raise PlanError('Das JSON braucht eine nicht leere Liste "steps".')
    if len(steps) > MAX_STEPS:
        raise PlanError(f"Der Plan hat {len(steps)} Schritte, erlaubt sind {MAX_STEPS}.")
    if not all(isinstance(step, dict) for step in steps):
        raise PlanError('Jeder Eintrag in "steps" muss ein Objekt sein.')
    return steps


def extract_json_object(reply: str) -> dict:
    """Das erste JSON-Objekt der Antwort (auch in Codeblöcken oder mitten im Text); leer, wenn keines lesbar ist."""
    fenced = re.search(r"```(?:json)?\s*(.+?)```", reply, re.S)
    text = fenced.group(1) if fenced else reply
    start = text.find("{")
    if start < 0:
        return {}
    try:
        data, _end = json.JSONDecoder().raw_decode(text[start:])
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _number(step: dict, key: str, default: float | None = None, positive: bool = False) -> float:
    """Zahl aus dem Schritt, geprüft auf Art und Größe (bool zählt in Python als Zahl, hier nicht)."""
    value = step.get(key, default)
    if value is None:
        raise PlanError(f"Schritt '{step.get('op')}': \"{key}\" fehlt.")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise PlanError(f"Schritt '{step.get('op')}': \"{key}\" muss eine Zahl sein, nicht {value!r}.")
    if abs(value) > MAX_SIZE:
        raise PlanError(f"Schritt '{step.get('op')}': \"{key}\" = {value} ist zu groß.")
    if positive and value <= 0:
        raise PlanError(f"Schritt '{step.get('op')}': \"{key}\" muss größer als 0 sein, nicht {value}.")
    return float(value)


def _count(step: dict, key: str, default: int | None = None) -> int:
    value = _number(step, key, default)
    if not 1 <= value <= MAX_COUNT:
        raise PlanError(f"Schritt '{step.get('op')}': \"{key}\" muss zwischen 1 und {MAX_COUNT} liegen.")
    return int(round(value))


def _choice(step: dict, key: str, allowed, default=None) -> str:
    value = step.get(key, default)
    if value not in allowed:
        raise PlanError(f"Schritt '{step.get('op')}': \"{key}\" muss eines von {list(allowed)} sein, nicht {value!r}.")
    return value


def _operation(step: dict, default: str = "join") -> str:
    return _OPERATIONS[_choice(step, "operation", _OPERATIONS, default)]


# --- Bauplan ausführen ------------------------------------------------------------------------------------------------

class PlanBuilder:
    """Legt die Schritte eines Plans nacheinander in der Timeline an und merkt sich, welcher Körper wie heißt."""

    def __init__(self, timeline: Timeline, on_step: Callable[[], None] | None = None):
        self.timeline = timeline
        self.on_step = on_step      # z. B. Ansicht auffrischen, damit das Teil sichtbar wächst
        self.ids: dict[str, str] = {}
        self.last_body: str | None = None

    @property
    def state(self):
        return self.timeline.state

    def run(self, steps: list[dict]) -> None:
        """Alle Schritte anlegen. Beim ersten Fehler Abbruch mit Nummer und Grund (die Timeline setzt der Aufrufer
        zurück, weil spätere Schritte auf den früheren aufbauen)."""
        for number, step in enumerate(steps, 1):
            try:
                self._run_step(step)
            except (PlanError, ft.FeatureError, TypeError, ValueError, KeyError) as error:
                # Auch unerwartete Daten (z. B. eine Liste statt einer Zahl) gehen als Meldung zurück ans Modell
                raise PlanError(f"Schritt {number} ({step.get('op')}): {error}") from error
            if self.on_step is not None:
                self.on_step()

    def _run_step(self, step: dict) -> None:
        builder = STEP_BUILDERS.get(step.get("op"))
        if builder is None:
            raise PlanError(f"Unbekannter Schritt. Erlaubt sind: {', '.join(STEP_BUILDERS)}.")
        before = set(self.state.bodies)
        builder(self, step)
        fresh = [name for name in self.state.bodies if name not in before]
        if fresh:
            self.last_body = fresh[-1]
        if self.last_body not in self.state.bodies:
            # Der gemerkte Körper ist in einem anderen aufgegangen: der jüngste noch vorhandene gilt
            self.last_body = next(reversed(self.state.bodies), None)
        if step.get("id") and self.last_body:
            self.ids[str(step["id"])] = self.last_body

    def add(self, feature: ft.Feature) -> ft.Feature:
        """Schritt anlegen; meldet die Timeline dazu einen Fehler, wird er zum Planfehler."""
        self.timeline.add(feature)
        problem = self.timeline.errors.get(self.timeline.marker - 1)
        if problem:
            raise PlanError(problem)
        return feature

    # --- Bezüge --------------------------------------------------------------------------------------------------

    def body(self, step: dict, key: str = "body") -> str:
        """Der genannte Körper: eigene id, „last“ oder ein vorhandener Name."""
        name = step.get(key, "last")
        if name in ("last", None):
            if self.last_body is None:
                raise PlanError("Es gibt noch keinen Körper – zuerst einen anlegen.")
            return self.last_body
        name = self.ids.get(name, name)
        if name not in self.state.bodies:
            raise PlanError(f'Körper "{name}" gibt es nicht. Vorhanden: {sorted(self.ids) or list(self.state.bodies)}.')
        return name

    def side_frame(self, step: dict) -> list:
        """Lage der Skizzenebene für `"on": ">Z"` usw. als Rahmen (Ursprung, Normale, x-Richtung). Der Ursprung ist
        die Weltachse, die auf die Seite trifft, damit Koordinaten überall dasselbe bedeuten."""
        side = _choice(step, "on", _SIDES)
        low, high = bounds_of(self.state.bodies[self.body(step)])
        axis = "XYZ".index(side[1])
        origin = [0.0, 0.0, 0.0]
        origin[axis] = high[axis] if side[0] == ">" else low[axis]
        normal = [0.0, 0.0, 0.0]
        normal[axis] = 1.0 if side[0] == ">" else -1.0
        # x-Richtung so, dass auf Ober-/Unterseite x weiter Welt-X bedeutet; an den Seiten liegt sie waagerecht
        across = [0.0, 1.0, 0.0] if axis == 0 else [1.0, 0.0, 0.0]
        return [*origin, *normal, *across]

    def edge_points(self, name: str, which: str) -> list:
        """Merkpunkte der Kanten des Körpers, die der Filter nennt („all“ = alle)."""
        shape = self.state.bodies[name]
        low, high = bounds_of(shape)
        reach = max(high[2] - low[2], 1.0) * 1e-3
        found = []
        for edge in ft.unique_edges(shape):
            point = ft.edge_point(edge)
            if which == "top":
                hit = abs(point[2] - high[2]) < reach
            elif which == "bottom":
                hit = abs(point[2] - low[2]) < reach
            elif which == "vertical":
                curve = BRepAdaptor_Curve(edge)
                hit = curve.GetType() == GeomAbs_Line and abs(curve.Line().Direction().Z()) > 0.999
            else:
                hit = True
            if hit:
                found.append(list(point))
        if not found:
            raise PlanError(f'Der Körper hat keine Kanten der Auswahl "{which}".')
        return found


def bounds_of(shape) -> tuple[tuple, tuple]:
    """Genaue Ausdehnung (`solids._bounds` ist nach dem Vernetzen zu groß, hier zählen die echten Flächen)."""
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    low, high = box.CornerMin(), box.CornerMax()
    return (low.X(), low.Y(), low.Z()), (high.X(), high.Y(), high.Z())


def _placement(builder: PlanBuilder, step: dict, z_key: str = "z") -> dict:
    """Ebene eines Grundkörpers oder einer Skizze: Seite eines Körpers (`on`) oder waagerecht auf Höhe `z`."""
    if step.get("on"):
        return {"plane": "XY", "offset": 0.0, "frame": builder.side_frame(step)}
    return {"plane": "XY", "offset": _number(step, z_key, 0.0), "frame": []}


def _profile_entities(step: dict) -> list:
    """Skizzenelemente aus der Formenliste `profile`."""
    shapes = step.get("profile")
    if not isinstance(shapes, list) or not shapes:
        raise PlanError('"profile" braucht mindestens eine Form.')
    entities = []
    for shape in shapes:
        if not isinstance(shape, dict):
            raise PlanError("Jede Form im Profil muss ein Objekt sein.")
        kind = shape.get("type")
        shape = {"op": step.get("op"), **shape}     # für verständliche Meldungen von _number
        if kind == "rect":
            x, y = _number(shape, "x", 0.0), _number(shape, "y", 0.0)
            half_w, half_h = _number(shape, "width", positive=True) / 2, _number(shape, "height", positive=True) / 2
            entities += _outline([(x - half_w, y - half_h), (x + half_w, y - half_h), (x + half_w, y + half_h),
                                  (x - half_w, y + half_h)])
        elif kind == "circle":
            entities.append(["Kreis", _number(shape, "x", 0.0), _number(shape, "y", 0.0),
                             _number(shape, "radius", positive=True)])
        elif kind == "polygon":
            entities += _outline(_points(shape, "points"))
        else:
            raise PlanError(f"Unbekannte Form {kind!r}; erlaubt sind rect, circle, polygon.")
    return entities


def _points(step: dict, key: str) -> list[tuple[float, float]]:
    """Punktliste mit mindestens drei verschiedenen Punkten; ein wiederholter letzter Punkt wird entfernt."""
    raw = step.get(key)
    if not isinstance(raw, list) or len(raw) < 3:
        raise PlanError(f'"{key}" braucht mindestens drei Punkte.')
    points = []
    for entry in raw:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            raise PlanError(f'Jeder Punkt in "{key}" muss [x, y] sein, nicht {entry!r}.')
        points.append((_number({"op": step.get("op"), "v": entry[0]}, "v"), _number({"op": step.get("op"), "v": entry[1]}, "v")))
    if math.dist(points[0], points[-1]) < 1e-9:
        points.pop()
    if len(points) < 3:
        raise PlanError(f'"{key}" braucht mindestens drei verschiedene Punkte.')
    return points


def _outline(points: list[tuple[float, float]]) -> list:
    """Geschlossener Linienzug als Skizzenlinien."""
    return [["Linie", *start, *end] for start, end in zip(points, points[1:] + points[:1])]


# --- die einzelnen Schritte -------------------------------------------------------------------------------------------

def _box(builder: PlanBuilder, step: dict) -> None:
    builder.add(solids.Box(length=_number(step, "length", positive=True), width=_number(step, "width", positive=True),
                           height=_number(step, "height", positive=True), center_x=_number(step, "x", 0.0),
                           center_y=_number(step, "y", 0.0), operation=_operation(step), **_placement(builder, step)))


def _cylinder(builder: PlanBuilder, step: dict) -> None:
    builder.add(solids.Cylinder(diameter=_number(step, "diameter", positive=True),
                                height=_number(step, "height", positive=True), center_x=_number(step, "x", 0.0),
                                center_y=_number(step, "y", 0.0), operation=_operation(step),
                                **_placement(builder, step)))


def _sphere(builder: PlanBuilder, step: dict) -> None:
    builder.add(solids.Sphere(diameter=_number(step, "diameter", positive=True), center_x=_number(step, "x", 0.0),
                              center_y=_number(step, "y", 0.0), center_z=_number(step, "z", 0.0),
                              operation=_operation(step)))


def _extrude(builder: PlanBuilder, step: dict) -> None:
    distance = _number(step, "distance", positive=True)
    operation = _operation(step)
    place = _placement(builder, step)
    # Auf einer Körperseite zeigt die Normale nach außen: Ausschneiden muss also in den Körper hinein gehen
    if step.get("on") and operation in ("Ausschneiden", "Schnittmenge"):
        distance = -distance
    sketch = builder.add(sk.Sketch(entities=_profile_entities(step), **place))
    builder.add(ft.Extrude(sketch=sketch.name, distance=distance, operation=operation))


def _revolve(builder: PlanBuilder, step: dict) -> None:
    points = _points(step, "points")
    if any(radius < 0 for radius, _z in points):
        raise PlanError("Beim Drehen muss der Radius (erste Zahl jedes Punkts) mindestens 0 sein.")
    angle = _number(step, "angle", 360.0)
    if not 0 < abs(angle) <= 360:
        raise PlanError('"angle" muss zwischen 0 und 360 liegen.')
    # Auf der XZ-Ebene ist Skizzen-x = Welt-X (Radius) und Skizzen-y = Welt-Z, gedreht wird um die Skizzen-y-Achse
    sketch = builder.add(sk.Sketch(plane="XZ", entities=_outline(points)))
    builder.add(solids.Revolve(sketch=sketch.name, axis=solids.REVOLVE_AXES[1], angle=angle,
                               operation=_operation(step)))


def _hole(builder: PlanBuilder, step: dict) -> None:
    side_step = {"on": ">Z", **step}
    depth = _number(step, "depth", 0.0)
    if depth < 0:
        raise PlanError('"depth" darf nicht negativ sein (0 = durchgehend).')
    builder.add(solids.Hole(frame=builder.side_frame(side_step), position_x=_number(step, "x", 0.0),
                            position_y=_number(step, "y", 0.0), diameter=_number(step, "diameter", positive=True),
                            depth=depth))


def _rounded_edges(builder: PlanBuilder, step: dict, make: Callable) -> None:
    """Gemeinsamer Teil von Rundung und Fase: Körper und Kanten bestimmen, dann den Schritt anlegen."""
    which = _choice(step, "edges", _EDGE_FILTERS, "all")
    name = builder.body(step)
    builder.add(make(body=name, edge_points=builder.edge_points(name, which), require_pick=True))


def _fillet(builder: PlanBuilder, step: dict) -> None:
    radius = _number(step, "radius", positive=True)
    _rounded_edges(builder, step, lambda **values: ft.Fillet(radius=radius, **values))


def _chamfer(builder: PlanBuilder, step: dict) -> None:
    distance = _number(step, "distance", positive=True)
    _rounded_edges(builder, step, lambda **values: ft.Chamfer(distance=distance, **values))


def _shell(builder: PlanBuilder, step: dict) -> None:
    builder.add(solids.Shell(body=builder.body(step), thickness=_number(step, "thickness", positive=True),
                             opening=_OPENINGS[_choice(step, "open", _OPENINGS, ">Z")]))


def _mirror(builder: PlanBuilder, step: dict) -> None:
    builder.add(solids.MirrorBody(body=builder.body(step), plane=_choice(step, "plane", ("XY", "XZ", "YZ"), "YZ"),
                                  operation=_operation(step)))


def _pattern_rect(builder: PlanBuilder, step: dict) -> None:
    builder.add(solids.RectangularPattern(
        body=builder.body(step), axis=_choice(step, "axis", "XYZ", "X"), count=_count(step, "count"),
        spacing=_number(step, "spacing"), second_axis=_choice(step, "axis2", "XYZ", "Y"),
        second_count=_count(step, "count2", 1), second_spacing=_number(step, "spacing2", 0.0),
        operation=_operation(step)))


def _pattern_circular(builder: PlanBuilder, step: dict) -> None:
    builder.add(solids.CircularPattern(body=builder.body(step), axis=_choice(step, "axis", "XYZ", "Z"),
                                       count=_count(step, "count"), angle=_number(step, "angle", 360.0),
                                       operation=_operation(step)))


def _move(builder: PlanBuilder, step: dict) -> None:
    builder.add(solids.MoveBody(body=builder.body(step), move_x=_number(step, "x", 0.0), move_y=_number(step, "y", 0.0),
                                move_z=_number(step, "z", 0.0), angle_x=_number(step, "rotate_x", 0.0),
                                angle_y=_number(step, "rotate_y", 0.0), angle_z=_number(step, "rotate_z", 0.0),
                                copy=step.get("copy") is True))


def _combine(builder: PlanBuilder, step: dict) -> None:
    tools = step.get("tools")
    if not isinstance(tools, list) or not tools:
        raise PlanError('"tools" braucht mindestens einen Körper.')
    target = builder.body(step, "target")
    names = [builder.body({"body": tool}) for tool in tools]
    # Beim Vereinigen kann das Werkzeug schon im Ziel aufgegangen sein (ein Schritt mit "join" berührte es bereits):
    # dann ist nichts mehr zu tun. Das Modell meint es richtig, ein Fehler würde es nur verwirren.
    names = [name for name in dict.fromkeys(names) if name != target]
    builder.last_body = target
    if names:
        builder.add(solids.CombineBodies(target=target, tools=names, operation=_operation(step)))


STEP_BUILDERS = {"box": _box, "cylinder": _cylinder, "sphere": _sphere, "extrude": _extrude, "revolve": _revolve,
                 "hole": _hole, "fillet": _fillet, "chamfer": _chamfer, "shell": _shell, "mirror": _mirror,
                 "pattern_rect": _pattern_rect, "pattern_circular": _pattern_circular, "move": _move,
                 "combine": _combine}


def describe_model(state) -> str:
    """Kurzbeschreibung des vorhandenen Modells für das Sprachmodell: Körpernamen und Ausdehnung."""
    lines = []
    for name, shape in state.bodies.items():
        if name in getattr(state, "helpers", ()):
            continue
        low, high = bounds_of(shape)
        lines.append(f'- body "{name}": X {low[0]:.1f}..{high[0]:.1f}, Y {low[1]:.1f}..{high[1]:.1f}, '
                     f"Z {low[2]:.1f}..{high[2]:.1f}")
    return "\n".join(lines)
