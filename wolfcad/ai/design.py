# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Freies Konstruieren nach Beschreibung: Das Modell beschreibt das Teil, WolfCAD rechnet die Lage aus und prüft sie.

Warum nicht einfach der Bauplan aus `plan.py`? Dort muss das Modell jede Koordinate selbst ausrechnen, und genau das
gelingt lokalen Modellen schlecht: Teile schweben, Bohrungen gehen daneben. Hier sagt es stattdessen „Zylinder auf der
Vorderseite der Wand, links bündig“; die Rechnerei übernimmt der Code. Jedes Element wird außerdem geprüft: Trägt es
wirklich Material bei? Berührt es das Teil? Liegt die Bohrung auf der Fläche? Jede Beanstandung nennt die echten Zahlen
und geht ans Modell zurück. So wird aus einem stillen Fehlbau ein zweiter, besserer Versuch.

Die Antwort des Modells sind nur Daten (JSON). Sie wird nie ausgeführt, und am Ende stehen gewöhnliche Timeline-Schritte.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer

from ..core import features as ft
from ..core import sketch as sk
from ..core import solids
from ..core.timeline import Timeline
from . import catalog
from .plan import _OPENINGS, MAX_COUNT, MAX_SIZE, PlanBuilder, PlanError, bounds_of, extract_json_object

MAX_ELEMENTS = 60
_EPS = 1e-6

# Seite -> (Weltachse, Richtung). Vorne ist −Y, wie überall in WolfCAD
_FACES = {"top": (2, 1), "bottom": (2, -1), "right": (0, 1), "left": (0, -1), "back": (1, 1), "front": (1, -1)}
_AXIS_NAMES = {"x": 0, "y": 1, "z": 2}
# Bausteine aus dem Katalog: Teile, deren Form sich nicht aus einfachen Körpern ergibt (Zahnflanken, Trichter, Gewinde)
_COMPONENTS = ("gear", "pulley", "fan_adapter", "bolt", "nut", "knob")


def _element_lines() -> str:
    """Die Katalog-Bausteine mit ihren Maßen für die Anweisung ans Modell."""
    lines = []
    for key in _COMPONENTS:
        part = catalog.PARTS[key]
        lines.append(f'  "{key}" ({part.title}): ' + ", ".join(f"{item.name} = {item.text}" for item in part.parameters))
    return "\n".join(lines)


def system_prompt() -> str:
    """Anweisung ans Modell. Beispiele zeigen den Aufbau; sie sind bewusst aus verschiedenen Bereichen."""
    return """You are a mechanical designer. Design the physical part the user describes (usually German) so it can be 3D printed.
Think about what the thing must do, then describe it as a list of elements. A program does all placement maths and checks your work.
Answer with one JSON object only: {"concept":"what it must do and which pieces it needs, 1-3 sentences","elements":[...]}

All sizes mm, angles degrees. World: X right, Y back, Z up. Use EVERY size the user states, exactly. Invent sensible sizes only for what is not stated.
Build everything the user asks for and nothing else. If the thing holds an object, the opening must be that object's size plus clearance.

Adding and removing material: {"add":SHAPE,...} or {"cut":SHAPE,...}. Give an element "id" to refer to it later.
SHAPES:
 box       "size":[X,Y,Z] always in world axes; optional "corner_radius":r, "rotate":deg
 cylinder  "d":diameter,"h":height along the axis
 tube      "d":outer,"inner_d":inner,"h":height; optional "gap":deg,"gap_dir":"front" makes an open clip (C shape)
 cone      "d":base diameter,"d2":end diameter,"h":height
 sphere    "d":diameter
 hole      (cut only) "d":diameter,"depth":number, or "through" (default, through this element) or "all" (through the whole part);
           optional "counterbore":[head diameter,head depth]
 slot      "length":overall,"width":w,"along":"x","depth" like hole, or "h" when added
 wedge     "size":[X,Y,Z],"low":"front": triangular rib filling that box, sloping down to zero towards the "low" side
 polygon   "points":[[a,b],...],"h":height: any outline; a,b are the two world axes of the face in X,Y,Z order, relative to the placement point
 lathe     "points":[[radius,height],...]: outline turned around the axis (funnels, knobs, bottles)
 catalog   "part":KEY,"params":{...}: ready-made component:
""" + _element_lines() + """

PLACEMENT, the key to a good design: do not calculate coordinates, say what sits where.
 "on":"id.face" with face top, bottom, left(-X), right(+X), front(-Y), back(+Y). The first element needs no "on" and starts at the origin.
   An added shape grows outwards from that face and its axis points away from it. A cut goes inwards.
   Faces refer to the bounding box of that element. "on":"top" without id means the whole part.
 "align":["left","front"] pushes the shape flush against those edges of the face; "inset":n moves it n mm back inwards.
 "at":[a,b] extra shift along the face's two world axes in X,Y,Z order: top/bottom [X,Y], front/back [X,Z], left/right [Y,Z].
 "embed":n sinks the shape n mm into the face for a solid connection.
 "lean":"back","lean_angle":15 tilts the shape towards that side, around the middle of its base (slanted holders, stands, slots).
 Without "on": "at":[x,y,z] is the centre of the base, "axis":"z" the growth direction.
 "separate":true makes its own body, for loose pieces such as a lid. All else must touch.

Repeating, in one element: "pattern":{"corners":inset} one per corner, inset from both edges; {"grid":[nX,nY],"pitch":[a,b]} centred, world axes of the face;
 {"circle":bolt circle diameter,"count":n,"start":deg}; {"mirror":"x"} adds a mirrored twin.

Finishing, after the shape is complete: {"hollow":wall,"of":"id","open":"top"} (do this BEFORE rounding); {"round":r,"of":"id","edges":"vertical"}; {"chamfer":d,"of":"id","edges":"top"}. edges: all, top, bottom, vertical.

Clearances: printed fit adds 0.3-0.5 per side. Screw holes: M3 3.4, M4 4.5, M5 5.5, M6 6.6 mm. Walls at least 2 mm.

Design rules, because a block with the right outer size is NOT the part:
- Anything that holds, receives or carries a thing is HOLLOW where the thing goes: cut the space out. A pipe clamp is a ring AROUND the pipe, so inner_d = pipe size and the outer diameter is larger.
- Compartments, channels, trays and cups are made with cuts or hollow, never by adding solid boxes.
- Every feature the user names must exist as its own element: each hook, tab, slot, post, wall. Count them.
- Added shapes sit on the OUTSIDE of what they attach to. A hole pattern with a stated spacing uses exactly that "pitch".
- "wall 2" means the part is hollow with that wall thickness. Never drop a requested feature because something failed; fix it.

Example: "Winkelhalter, Grundplatte 80x40x4, Wand 60 hoch, Stützrippe, 4 Löcher M4 in der Grundplatte, 2 M5 in der Wand"
{"concept":"L bracket: base plate screwed down, wall carries the load, a centre rib stiffens the corner.","elements":[
{"id":"base","add":"box","size":[80,40,4],"corner_radius":3},
{"cut":"hole","d":4.5,"on":"base.top","pattern":{"corners":8}},
{"id":"wall","add":"box","size":[80,4,60],"on":"base.top","align":["back"]},
{"cut":"hole","d":5.5,"on":"wall.front","pattern":{"grid":[2,1],"pitch":[50,0]},"at":[0,10]},
{"add":"wedge","size":[4,36,40],"low":"front","on":"base.top","align":["back"],"inset":4}]}

Example: "Getränkehalter für Dosen, 66 mm, zum Anschrauben an die Wand, mit Griffschlitz"
{"concept":"Open cup holds the can with clearance; a floor stops it, a back plate carries two screws, a slot lets the handle through.","elements":[
{"id":"cup","add":"cylinder","d":73,"h":80},
{"cut":"hole","d":67,"depth":77,"on":"cup.top"},
{"cut":"box","size":[20,10,50],"on":"cup.top","align":["front"]},
{"id":"plate","add":"box","size":[110,4,80],"on":"cup.back"},
{"cut":"hole","d":4.5,"on":"plate.back","pattern":{"grid":[2,1],"pitch":[92,0]}}]}

Example: "Kabelclip für 8 mm Kabel mit Schraubloch"
{"concept":"A springy C-ring grips the cable, a foot carries one screw.","elements":[
{"id":"foot","add":"box","size":[28,12,3],"corner_radius":2},
{"cut":"hole","d":3.4,"on":"foot.top","align":["left"],"inset":5},
{"id":"clip","add":"tube","d":12,"inner_d":8,"h":12,"gap":70,"gap_dir":"top","axis":"y","at":[6,-6,8.8]}]}

Example: "Sortierkasten 150x60x40, Wand 2, mit 3 Fächern"
{"concept":"An open tray: three pockets cut from a solid block, side by side, leaving 2 mm walls and floor.","elements":[
{"id":"tray","add":"box","size":[150,60,40],"corner_radius":3},
{"cut":"box","size":[47.33,56,38],"on":"tray.top","pattern":{"grid":[3,1],"pitch":[49.33,0]}}]}

Example: "Schlauchhalter für 25 mm Schlauch, stehend an der Wand, mit 2 Laschen und je einem Loch M4"
{"concept":"A ring around the hose with its axis vertical; two tabs reach sideways, each with a screw hole.","elements":[
{"id":"ring","add":"tube","d":33,"inner_d":25.5,"h":14},
{"id":"tab","add":"box","size":[62,4,14],"on":"ring.back","embed":3.5},
{"cut":"hole","d":4.5,"on":"tab.back","pattern":{"grid":[2,1],"pitch":[50,0]}},
{"cut":"hole","d":25.5,"on":"ring.top","depth":"through"}]}

Example: "Elektrikbox 120x80x50, Wand 2.5, Deckel, 2 Kabeldurchführungen 16 mm hinten"
{"concept":"Hollow box with screw posts, cable holes in the back wall, and a loose lid.","elements":[
{"id":"box","add":"box","size":[120,80,50],"corner_radius":4},
{"hollow":2.5,"of":"box","open":"top"},
{"cut":"hole","d":16,"on":"box.back","pattern":{"grid":[2,1],"pitch":[60,0]},"at":[0,-5]},
{"id":"lid","add":"box","size":[120,80,3],"corner_radius":4,"on":"box.top","at":[140,0],"separate":true}]}
"""


# --- Antwort lesen und Eingaben vereinheitlichen ------------------------------------------------------------------------

def parse(reply: str) -> list[dict]:
    """Die Elementliste aus der Antwort. Modelle schreiben Listen auch mal unter „steps“ oder „parts“."""
    data = extract_json_object(reply)
    if not data:
        raise PlanError('The answer is not valid JSON. Answer with one object {"concept":...,"elements":[...]}.')
    elements = next((data[key] for key in ("elements", "steps", "parts") if isinstance(data.get(key), list)), None)
    if not elements:
        raise PlanError('The JSON needs a non-empty list "elements".')
    if len(elements) > MAX_ELEMENTS:
        raise PlanError(f"The design has {len(elements)} elements; at most {MAX_ELEMENTS} are allowed.")
    if not all(isinstance(element, dict) for element in elements):
        raise PlanError('Every entry of "elements" must be an object.')
    return elements


def _name(raw: dict, index: int) -> str:
    """Bezeichnung eines Elements in Meldungen, damit das Modell die Stelle wiederfindet."""
    what = raw.get("add") or raw.get("cut") or next((key for key in ("hollow", "round", "chamfer") if key in raw), "?")
    return f'element {index} ({raw["id"]}, {what})' if raw.get("id") else f"element {index} ({what})"


def _num(raw: dict, *keys, default: float | None = None, positive: bool = False) -> float:
    """Zahl unter einem der Namen. Modelle schreiben Zahlen gern als Text („5“), das ist kein Grund zum Scheitern."""
    value = next((raw[key] for key in keys if key in raw), default)
    if isinstance(value, str):
        try:
            value = float(value.replace(",", ".").removesuffix("mm").strip())
        except ValueError:
            pass
    if value is None:
        raise PlanError(f'"{keys[0]}" is missing.')
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise PlanError(f'"{keys[0]}" must be a number, not {value!r}.')
    if abs(value) > MAX_SIZE:
        raise PlanError(f'"{keys[0]}" = {value} is too large.')
    if positive and value <= 0:
        raise PlanError(f'"{keys[0]}" must be greater than 0, not {value}.')
    return float(value)


def _diameter(raw: dict) -> float:
    if "r" in raw or "radius" in raw:
        return 2 * _num(raw, "r", "radius", positive=True)
    return _num(raw, "d", "diameter", positive=True)


def _height(raw: dict) -> float:
    return _num(raw, "h", "height", "length", "thickness", positive=True)


def _size(raw: dict) -> list[float]:
    """Quadermaß in Weltachsen."""
    size = raw.get("size")
    if isinstance(size, (list, tuple)) and len(size) == 3:
        return [_num({"size": value}, "size", positive=True) for value in size]
    if size is None and "length" in raw and "width" in raw and "height" in raw:
        return [_num(raw, key, positive=True) for key in ("length", "width", "height")]
    raise PlanError('"size" must be [X,Y,Z].')


def _axis_order(axis: int) -> tuple[int, int]:
    """Die beiden Achsen einer Fläche in X-Y-Z-Reihenfolge: So versteht das Modell „at“ und Muster."""
    return tuple(other for other in range(3) if other != axis)


def _sketch_axes(axis: int) -> tuple[int, int]:
    """Skizzenachsen zur positiven Normale: rechtshändig, also ohne Spiegelung. So sind Skizzenkoordinaten einfach die
    Weltkoordinaten dieser beiden Achsen, Bögen behalten ihren Drehsinn, und die Gegenrichtung ist nur eine negative Höhe."""
    return (axis + 1) % 3, (axis + 2) % 3


def _frame(axis: int, coordinate: float) -> list[float]:
    origin = [0.0, 0.0, 0.0]
    origin[axis] = coordinate
    normal = [0.0, 0.0, 0.0]
    normal[axis] = 1.0
    across = [0.0, 0.0, 0.0]
    across[_sketch_axes(axis)[0]] = 1.0
    return [*origin, *normal, *across]


def _volume(shape) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return props.Mass()


def _solid_count(shape) -> int:
    explorer, count = TopExp_Explorer(shape, TopAbs_SOLID), 0
    while explorer.More():
        count += 1
        explorer.Next()
    return count


def _fmt(values) -> str:
    return "[" + ", ".join(f"{value:.1f}" for value in values) + "]"


# --- Umrisse ------------------------------------------------------------------------------------------------------------
# Jeder Umriss entsteht zuerst um (0, 0) und wird dann gedreht und an seinen Platz geschoben. Eine Stelle mit dem
# Drehwinkel genügt so für alle Formen, auch für Rippenkränze im Kreismuster.

@dataclass
class _Place:
    """Einbaulage einer Form in Skizzenkoordinaten."""
    x: float
    y: float
    angle: float = 0.0
    flip: bool = False          # gespiegelter Zwilling: x-Richtung des Umrisses umgekehrt

    def point(self, a: float, b: float) -> tuple[float, float]:
        if self.flip:
            a = -a
        turn = math.radians(self.angle)
        return (self.x + a * math.cos(turn) - b * math.sin(turn), self.y + a * math.sin(turn) + b * math.cos(turn))

    def line(self, start: tuple, end: tuple) -> list:
        return ["Linie", *self.point(*start), *self.point(*end)]

    def arc(self, centre: tuple, radius: float, start: float, end: float) -> list:
        """Bogen gegen den Uhrzeigersinn. Gespiegelt laufen die Winkel andersherum, also werden sie getauscht."""
        if self.flip:
            start, end = 180.0 - end, 180.0 - start
        return ["Bogen", *self.point(*centre), radius, (start + self.angle) % 360, (end + self.angle) % 360]


def _rounded_rect(place: _Place, half_a: float, half_b: float, radius: float) -> list:
    """Rechteck, wahlweise mit runden Ecken. Echte Bögen im Profil sind haltbarer als eine spätere Verrundung."""
    if radius <= 0:
        corners = [(-half_a, -half_b), (half_a, -half_b), (half_a, half_b), (-half_a, half_b)]
        return [place.line(start, end) for start, end in zip(corners, corners[1:] + corners[:1])]
    if radius >= min(half_a, half_b):
        raise PlanError(f'"corner_radius" {radius:g} is too large for a shape of {2 * half_a:g} x {2 * half_b:g}.')
    inner_a, inner_b = half_a - radius, half_b - radius
    return [place.line((-inner_a, -half_b), (inner_a, -half_b)), place.arc((inner_a, -inner_b), radius, 270, 360),
            place.line((half_a, -inner_b), (half_a, inner_b)), place.arc((inner_a, inner_b), radius, 0, 90),
            place.line((inner_a, half_b), (-inner_a, half_b)), place.arc((-inner_a, inner_b), radius, 90, 180),
            place.line((-half_a, inner_b), (-half_a, -inner_b)), place.arc((-inner_a, -inner_b), radius, 180, 270)]


def _slot(place: _Place, length: float, width: float) -> list:
    if length <= width:
        raise PlanError(f'A slot needs "length" ({length:g}) greater than "width" ({width:g}).')
    reach, radius = (length - width) / 2, width / 2
    return [place.line((-reach, -radius), (reach, -radius)), place.arc((reach, 0), radius, 270, 90),
            place.line((reach, radius), (-reach, radius)), place.arc((-reach, 0), radius, 90, 270)]


def _open_ring(place: _Place, outer: float, inner: float, gap: float, gap_angle: float) -> list:
    """Ring mit Lücke (C-Form): zwei Bögen und zwei Stirnkanten."""
    start, end = gap_angle + gap / 2, gap_angle + 360 - gap / 2

    def rim(radius: float, angle: float) -> tuple[float, float]:
        return radius * math.cos(math.radians(angle)), radius * math.sin(math.radians(angle))

    return [place.arc((0, 0), outer, start, end), place.line(rim(outer, end), rim(inner, end)),
            place.arc((0, 0), inner, start, end), place.line(rim(inner, start), rim(outer, start))]


# --- Bauen --------------------------------------------------------------------------------------------------------------

@dataclass
class _Element:
    """Was vom Element für spätere Bezüge bleibt: Ausdehnung, Körper und ob es rund oder ausgehöhlt ist."""
    low: list
    high: list
    body: str
    radius: float = 0.0         # runde Form: Stirnflächen an ihren Seiten berühren sie nur in einer Linie
    round_axis: int = 2
    wall: float = 0.0           # nach dem Aushöhlen: „durchgehend“ meint nur noch diese Wand
    shape: tuple | None = None  # einfache Form zum Aushöhlen per Schnitt: ("box", Maße, Radius, Profilachse) oder ("cylinder", d, h)


class _SkipFinish(Exception):
    """Eine Rundung oder Fase ließ sich nicht bauen: Das Teil bleibt brauchbar, nur diese Veredelung entfällt."""

    def __init__(self, index: int, message: str):
        super().__init__(message)
        self.index = index


@dataclass
class _Target:
    """Wo eine Form sitzt: Achse, Richtung, Höhe der Bezugsfläche und deren Ausdehnung."""
    axis: int
    sign: int
    level: float
    low: list | None = None
    high: list | None = None
    anchor: _Element | None = None
    face: str = ""


class Designer:
    """Setzt die Elemente nacheinander in Timeline-Schritte um und prüft nach jedem das Ergebnis."""

    def __init__(self, builder: PlanBuilder, skip: set | None = None):
        self.builder = builder
        self.skip = skip or set()
        self.elements: dict[str, _Element] = {}
        self.main: str | None = None        # der Hauptkörper des Entwurfs: Vorgaben beziehen sich auf ihn
        self.bodies: list[str] = []         # alle Körper dieses Entwurfs; Körper des Nutzers bleiben unberührt
        self.adds: dict[str, int] = {}      # Körper -> Zahl der Formen darin (für das Aushöhlen)

    @property
    def state(self):
        return self.builder.state

    def run(self, elements: list[dict]) -> None:
        for index, raw in enumerate(elements, 1):
            if index in self.skip:
                continue
            try:
                self._run_element(raw, index)
            except _SkipFinish:
                raise
            except (PlanError, ft.FeatureError, TypeError, ValueError, KeyError) as error:
                raise PlanError(f"{_name(raw, index)}: {error}") from error
            if self.builder.on_step is not None:
                self.builder.on_step()

    def _run_element(self, raw: dict, index: int) -> None:
        if "add" in raw or "cut" in raw:
            self._shape(raw)
        elif "hollow" in raw or "shell" in raw:
            self._hollow(raw)
        elif any(key in raw for key in ("round", "fillet", "chamfer")):
            self._finish(raw, index)
        else:
            raise PlanError('needs "add", "cut", "hollow", "round" or "chamfer".')

    # --- Lage ---------------------------------------------------------------------------------------------------------

    def _whole_part(self) -> _Element:
        """Der ganze Entwurf als Bezug („on“: „top“ ohne Element)."""
        if self.main is None:
            raise PlanError('there is nothing to refer to yet, the first element needs no "on".')
        low, high = bounds_of(self.state.bodies[self.main])
        return _Element(list(low), list(high), self.main)

    def _target(self, raw: dict, cutting: bool) -> _Target:
        on = raw.get("on")
        if on in (None, ""):
            if cutting and self.main is None:
                raise PlanError("there is no material to cut yet; start with an added shape.")
            if cutting:
                # Schnitt ohne Bezug: von oben in das ganze Teil. Das Häufigste, was hier gemeint sein kann
                return self._target({**raw, "on": "top"}, cutting)
            axis = _AXIS_NAMES.get(str(raw.get("axis", "z")).lower())
            if axis is None:
                raise PlanError('"axis" must be "x", "y" or "z".')
            return _Target(axis, 1, 0.0)
        if isinstance(on, dict):
            element_id, face = on.get("id") or on.get("element"), on.get("face")
        else:
            element_id, _dot, face = str(on).strip().rpartition(".")
        face = str(face).strip().lower()
        if face not in _FACES:
            raise PlanError(f'"on" must name a face ({", ".join(_FACES)}), for example "base.top", not {on!r}.')
        if element_id in (None, "", "body", "part", "last"):
            anchor = self._whole_part()
        elif element_id not in self.elements:
            raise PlanError(f'there is no element "{element_id}". Known ids: {sorted(self.elements) or "none yet"}.')
        else:
            anchor = self.elements[element_id]
        axis, sign = _FACES[face]
        level = anchor.high[axis] if sign > 0 else anchor.low[axis]
        return _Target(axis, sign, level, anchor.low, anchor.high, anchor, f"{element_id or 'part'}.{face}")

    def _centres(self, raw: dict, target: _Target, half: dict[int, float]) -> list[_Place]:
        """Alle Plätze dieses Elements in Skizzenkoordinaten (siehe `_sketch_axes`)."""
        first, second = _axis_order(target.axis)
        centre = {first: 0.0, second: 0.0}
        if target.low is not None:
            centre = {axis: (target.low[axis] + target.high[axis]) / 2 for axis in (first, second)}
        inset = _num(raw, "inset", default=0.0)
        align = raw.get("align") or []
        for word in [align] if isinstance(align, str) else align:
            axis, sign = _FACES.get(str(word).lower(), (None, 0))
            if axis is None or axis == target.axis:
                raise PlanError(f'"align" {word!r} is no edge of this face; use one of '
                                f'{[name for name, (other, _) in _FACES.items() if other != target.axis]}.')
            if target.low is None:
                raise PlanError('"align" needs "on".')
            edge = target.high[axis] if sign > 0 else target.low[axis]
            centre[axis] = edge - sign * (half[axis] + inset)
        shift = raw.get("at") or []
        if not isinstance(shift, (list, tuple)):
            raise PlanError('"at" must be a list of numbers.')
        if target.low is None:
            # Ohne Bezug: Punkt im Raum, die Höhe längs der Achse zählt zur Grundfläche
            values = [_num({"at": value}, "at") for value in shift] + [0.0, 0.0, 0.0]
            target.level = values[target.axis]
            centre = {first: values[first], second: values[second]}
        elif len(shift) >= 2:
            centre[first] += _num({"at": shift[0]}, "at")
            centre[second] += _num({"at": shift[1]}, "at")
        turn = _num(raw, "rotate", default=0.0)
        return self._apply_pattern(raw, target, centre, turn)

    def _apply_pattern(self, raw: dict, target: _Target, centre: dict, turn: float) -> list[_Place]:
        first, second = _axis_order(target.axis)
        pattern = raw.get("pattern")
        spots: list[tuple[float, float, float, bool]] = [(centre[first], centre[second], turn, False)]
        if pattern:
            if not isinstance(pattern, dict):
                raise PlanError('"pattern" must be an object such as {"corners":8}.')
            if "corners" in pattern:
                if target.low is None:
                    raise PlanError('"corners" needs "on".')
                inset = _num(pattern, "corners")
                spots = [(u, v, turn, False)
                         for u in (target.low[first] + inset, target.high[first] - inset)
                         for v in (target.low[second] + inset, target.high[second] - inset)]
            elif "grid" in pattern:
                spots = self._grid(pattern, centre[first], centre[second], turn)
            elif "circle" in pattern:
                diameter, count = _num(pattern, "circle", positive=True), _whole(pattern, "count")
                start = _num(pattern, "start", default=0.0)
                # Beim Kreismuster drehen sich die Formen mit: Rippen stehen strahlenförmig, nicht alle parallel
                # (auf der Y-Achse läuft die Skizze Z, X: dort ist derselbe Strahl um 90° gespiegelt)
                spots = [(centre[first] + diameter / 2 * math.cos(math.radians(start + 360 * n / count)),
                          centre[second] + diameter / 2 * math.sin(math.radians(start + 360 * n / count)),
                          turn + (90 - start - 360 * n / count if target.axis == 1 else start + 360 * n / count), False)
                         for n in range(count)]
            if "mirror" in pattern:
                axis = _AXIS_NAMES.get(str(pattern["mirror"]).lower())
                if axis is None or axis == target.axis:
                    raise PlanError('"mirror" must be an axis of this face.')
                # Spiegelachse ist die Mitte der Bezugsfläche, ohne Bezug der Ursprung
                middle = (target.low[axis] + target.high[axis]) / 2 if target.low is not None else 0.0
                # Spiegeln um die Skizzen-x-Richtung entspricht Umklappen plus halber Drehung
                along_sketch_x = axis == _sketch_axes(target.axis)[0]
                twins = []
                for u, v, angle, _flip in spots:
                    mirrored = (2 * middle - u, v) if axis == first else (u, 2 * middle - v)
                    twins.append((*mirrored, -angle if along_sketch_x else 180.0 - angle, True))
                spots += twins
            if not {"corners", "grid", "circle", "mirror"} & set(pattern):
                raise PlanError('"pattern" knows corners, grid, circle and mirror.')
        return [_to_sketch(target.axis, u, v, angle, flip) for u, v, angle, flip in spots]

    @staticmethod
    def _grid(pattern: dict, centre_u: float, centre_v: float, turn: float) -> list:
        counts, pitch = pattern.get("grid"), pattern.get("pitch", [0, 0])
        if not isinstance(counts, (list, tuple)) or len(counts) != 2:
            raise PlanError('"grid" must be [n1, n2].')
        if not isinstance(pitch, (list, tuple)):
            pitch = [pitch, pitch]
        if len(pitch) != 2:
            raise PlanError('"pitch" must be [a, b].')
        nu, nv = (_whole({"grid": count}, "grid") for count in counts)
        pu, pv = _num({"pitch": pitch[0]}, "pitch"), _num({"pitch": pitch[1]}, "pitch")
        if (nu > 1 and pu <= 0) or (nv > 1 and pv <= 0):
            raise PlanError(f'"pitch" {list(pitch)} must be greater than 0 for grid {list(counts)}.')
        if nu * nv > MAX_COUNT:
            raise PlanError(f"a grid of {nu * nv} is too large.")
        return [(centre_u + pu * (i - (nu - 1) / 2), centre_v + pv * (j - (nv - 1) / 2), turn, False)
                for i in range(nu) for j in range(nv)]

    # --- Formen -------------------------------------------------------------------------------------------------------

    def _shape(self, raw: dict) -> None:
        cutting = "cut" in raw
        kind = str(raw["cut"] if cutting else raw["add"]).lower()
        if kind == "circle":
            kind = "cylinder"
        if kind == "catalog":
            self._component(raw, cutting)
            return
        if kind == "hole" and not cutting:
            raise PlanError('a hole removes material: write {"cut":"hole",...}.')
        target = self._target(raw, cutting)
        maker = {"box": self._box, "cylinder": self._round, "hole": self._round, "tube": self._tube, "slot": self._slot_shape,
                 "polygon": self._polygon, "cone": self._turned, "lathe": self._turned, "sphere": self._turned,
                 "wedge": self._wedge}.get(kind)
        if maker is None:
            raise PlanError('unknown shape; allowed are box, cylinder, tube, cone, sphere, hole, slot, wedge, polygon, lathe, catalog.')
        maker(raw, target, kind, cutting)

    def _height_for(self, raw: dict, target: _Target, cutting: bool, explicit: float | None = None) -> float:
        """Höhe längs der Achse. Beim Schneiden gilt „depth“: Zahl, „through“ (dieses Element) oder „all“ (ganzes Teil)."""
        if not cutting:
            return explicit if explicit is not None else _height(raw)
        depth = raw.get("depth", raw.get("h", raw.get("height", explicit if explicit is not None else "through")))
        if depth in (0, "0", "through", "durch", None):
            depth = "through"
        if depth == "all":
            low, high = bounds_of(self.state.bodies[target.anchor.body])
            return abs((high[target.axis] if target.sign > 0 else low[target.axis]) - (low[target.axis] if target.sign > 0 else high[target.axis])) + 1.0
        if depth == "through":
            anchor = target.anchor
            if anchor.wall > 0:
                return anchor.wall + 0.01
            return anchor.high[target.axis] - anchor.low[target.axis] + 0.01
        return _num({"depth": depth}, "depth", positive=True)

    def _box(self, raw: dict, target: _Target, _kind: str, cutting: bool) -> None:
        size = _size(raw)
        a, b = _sketch_axes(target.axis)
        half = {a: size[a] / 2, b: size[b] / 2}
        radius = _num(raw, "corner_radius", "radius", default=0.0)
        places = self._centres(raw, target, half)
        height = self._height_for(raw, target, cutting, size[target.axis])
        thin = min(range(3), key=size.__getitem__)
        if radius > 0 and thin != target.axis and len({round((place.x, place.y)[(a, b).index(thin)], 6) for place in places}) == 1:
            self._flat_rounded_box(raw, target, size, height, cutting, places, half, radius, thin)
            self._mark_shape(raw, cutting, places, ("box", size, radius, thin))
            return
        self._extrude([entity for place in places for entity in _rounded_rect(place, half[a], half[b], radius)],
                      raw, target, height, cutting, places, half)
        self._mark_shape(raw, cutting, places, ("box", size, radius, target.axis))

    def _mark_shape(self, raw: dict, cutting: bool, places: list, shape: tuple) -> None:
        """Merkt sich einfache Einzelformen ungeneigt: Sie lassen sich später zuverlässig aushöhlen."""
        if not cutting and len(places) == 1 and raw.get("id") and not raw.get("lean") and raw.get("id") in self.elements:
            self.elements[raw["id"]].shape = shape

    def _flat_rounded_box(self, raw, target, size, height, cutting, places, half, radius, thin) -> None:
        """Stehende Platte mit runden Ecken: Gemeint sind die Ecken der großen Fläche, nicht die der schmalen Standfläche.
        Deshalb entsteht der Umriss hier quer zur dünnsten Richtung, die Lage bleibt die berechnete."""
        self._check_on_face(raw, target, places, half, cutting)
        a, b = _sketch_axes(target.axis)
        embed = 0.0 if cutting else self._embed(raw, target, half)
        start = target.level - target.sign * embed
        end = start + (-target.sign if cutting else target.sign) * (height + embed)
        extent = {a: size[a], b: size[b], target.axis: abs(end - start)}
        first, second = _sketch_axes(thin)
        entities = []
        for place in places:
            world = {a: place.x, b: place.y, target.axis: (start + end) / 2}
            local = _Place(world[first], world[second])
            entities += _rounded_rect(local, extent[first] / 2, extent[second] / 2, radius)
        level = {a: places[0].x, b: places[0].y}[thin] - size[thin] / 2
        sketch = self.builder.add(sk.Sketch(entities=entities, plane="XY", offset=0.0, frame=_frame(thin, level)))
        low, high = self._span(target, places, half, start, end)
        self._apply(raw, target, cutting, low, high, 0.0, lambda operation, body: ft.Extrude(
            sketch=sketch.name, distance=size[thin], operation=operation, participants=body or ""))

    def _round(self, raw: dict, target: _Target, kind: str, cutting: bool) -> None:
        diameter = _diameter(raw)
        a, b = _sketch_axes(target.axis)
        half = {a: diameter / 2, b: diameter / 2}
        places = self._centres(raw, target, half)
        height = self._height_for(raw, target, cutting)
        entities = [["Kreis", place.x, place.y, diameter / 2] for place in places]
        self._extrude(entities, raw, target, height, cutting, places, half, radius=diameter / 2)
        if kind == "cylinder":
            self._mark_shape(raw, cutting, places, ("cylinder", diameter, height))
        counterbore = raw.get("counterbore")
        if kind == "hole" and counterbore:
            if not isinstance(counterbore, (list, tuple)) or len(counterbore) != 2:
                raise PlanError('"counterbore" must be [diameter, depth].')
            head, depth = (_num({"counterbore": value}, "counterbore", positive=True) for value in counterbore)
            self._extrude([["Kreis", place.x, place.y, head / 2] for place in places], raw, target, depth, True, places,
                          {a: head / 2, b: head / 2}, radius=head / 2)

    def _tube(self, raw: dict, target: _Target, _kind: str, cutting: bool) -> None:
        outer = _diameter(raw)
        inner = _num(raw, "inner_d", "inner_diameter", "bore", positive=True)
        if inner >= outer:
            raise PlanError(f'"inner_d" ({inner:g}) must be smaller than "d" ({outer:g}).')
        a, b = _sketch_axes(target.axis)
        half = {a: outer / 2, b: outer / 2}
        places = self._centres(raw, target, half)
        gap = _num(raw, "gap", default=0.0)
        entities = []
        for place in places:
            if gap > 0:
                if gap >= 300:
                    raise PlanError(f'"gap" {gap:g} leaves no ring.')
                entities += _open_ring(place, outer / 2, inner / 2, gap, self._gap_angle(raw, target.axis))
            else:
                entities += [["Kreis", place.x, place.y, outer / 2], ["Kreis", place.x, place.y, inner / 2]]
        height = self._height_for(raw, target, cutting)
        self._extrude(entities, raw, target, height, cutting, places, half, radius=outer / 2)

    @staticmethod
    def _gap_angle(raw: dict, axis: int) -> float:
        """Richtung der Lücke als Winkel in der Skizze; in Worten, weil das Modell keine Skizzenwinkel kennen kann."""
        word = str(raw.get("gap_dir", "front")).lower()
        other, sign = _FACES.get(word, (None, 0))
        if other is None or other == axis:
            raise PlanError(f'"gap_dir" {word!r} does not lie in the plane of this tube; '
                            f'use one of {[name for name, (side, _) in _FACES.items() if side != axis]}.')
        return (0.0 if other == _sketch_axes(axis)[0] else 90.0) + (180.0 if sign < 0 else 0.0)

    def _slot_shape(self, raw: dict, target: _Target, _kind: str, cutting: bool) -> None:
        length, width = _num(raw, "length", positive=True), _num(raw, "width", "w", positive=True)
        a, b = _sketch_axes(target.axis)
        along = _AXIS_NAMES.get(str(raw.get("along", "xyz"[_axis_order(target.axis)[0]])).lower())
        if along is None or along == target.axis:
            raise PlanError('"along" must be an axis of this face.')
        half = {a: length / 2, b: width / 2} if along == a else {a: width / 2, b: length / 2}
        places = self._centres(raw, target, half)
        if along != a:
            places = [_Place(place.x, place.y, place.angle + 90.0, place.flip) for place in places]
        height = self._height_for(raw, target, cutting, None if cutting else _num(raw, "h", "height", positive=True))
        self._extrude([entity for place in places for entity in _slot(place, length, width)], raw, target, height,
                      cutting, places, half)

    def _polygon(self, raw: dict, target: _Target, _kind: str, cutting: bool) -> None:
        points = _point_list(raw)
        first, second = _axis_order(target.axis)
        a, b = _sketch_axes(target.axis)
        # Die Punkte stehen in X-Y-Z-Reihenfolge; auf der Y-Achse läuft die Skizze andersherum (Z, X)
        local = [(p, q) if (first, second) == (a, b) else (q, p) for p, q in points]
        half = {a: max(abs(p) for p, _q in local), b: max(abs(q) for _p, q in local)}
        places = self._centres(raw, target, half)
        height = self._height_for(raw, target, cutting)
        entities = [place.line(start, end) for place in places for start, end in zip(local, local[1:] + local[:1])]
        self._extrude(entities, raw, target, height, cutting, places, half)

    def _extrude(self, entities: list, raw: dict, target: _Target, height: float, cutting: bool, places: list,
                 half: dict, radius: float = 0.0) -> None:
        """Skizze auf der Bezugsfläche plus Extrusion: nach außen, wenn Material dazukommt, nach innen beim Schneiden."""
        self._check_on_face(raw, target, places, half, cutting)
        embed = 0.0 if cutting else self._embed(raw, target, half)
        start = target.level - target.sign * embed
        direction = -target.sign if cutting else target.sign
        built = height + embed
        sketch = self.builder.add(sk.Sketch(entities=entities, plane="XY", offset=0.0, frame=_frame(target.axis, start)))
        low, high = self._span(target, places, half, start, start + direction * built)
        self._apply(raw, target, cutting, low, high, radius, lambda operation, body: ft.Extrude(
            sketch=sketch.name, distance=direction * built, operation=operation, participants=body or ""))

    def _embed(self, raw: dict, target: _Target, half: dict) -> float:
        """Wie tief eine Form einsinken muss. Auf runden Seiten berührt eine ebene Grundfläche sonst nur eine Linie, und
        das Modell kann diese Tiefe kaum wissen. Deshalb kommt der nötige Rest hier automatisch dazu."""
        embed = _num(raw, "embed", default=0.0)
        anchor = target.anchor
        if anchor is None or anchor.radius <= 0 or target.axis == anchor.round_axis:
            return embed
        across = next(axis for axis in range(3) if axis not in (target.axis, anchor.round_axis))
        reach = min(half.get(across, anchor.radius), anchor.radius * 0.95)
        return max(embed, anchor.radius - math.sqrt(anchor.radius ** 2 - reach ** 2) + 0.05)

    @staticmethod
    def _span(target: _Target, places: list, half: dict, start: float, end: float) -> tuple[list, list]:
        """Ausdehnung des Elements für spätere Bezüge; gedrehte Formen zählen mit ihrem umschließenden Rechteck."""
        a, b = _sketch_axes(target.axis)
        low, high = [math.inf] * 3, [-math.inf] * 3
        for place in places:
            turn = math.radians(place.angle)
            reach_a = abs(math.cos(turn)) * half[a] + abs(math.sin(turn)) * half[b]
            reach_b = abs(math.sin(turn)) * half[a] + abs(math.cos(turn)) * half[b]
            low[a], high[a] = min(low[a], place.x - reach_a), max(high[a], place.x + reach_a)
            low[b], high[b] = min(low[b], place.y - reach_b), max(high[b], place.y + reach_b)
        low[target.axis], high[target.axis] = min(start, end), max(start, end)
        return low, high

    @staticmethod
    def _check_on_face(raw: dict, target: _Target, places: list, half: dict, cutting: bool) -> None:
        """Bohrung oder Aufsatz, deren Mitte neben der Fläche liegt: fast immer ein Rechenfehler des Modells."""
        # Lose Teile wie ein Deckel liegen bewusst neben dem Bezug
        if target.low is None or raw.get("separate") is True:
            return
        a, b = _sketch_axes(target.axis)
        slack = 1e-3
        for place in places:
            if not (target.low[a] - slack <= place.x <= target.high[a] + slack
                    and target.low[b] - slack <= place.y <= target.high[b] + slack):
                what = "cut" if cutting else "shape"
                world = {a: place.x, b: place.y}
                first, second = _axis_order(target.axis)
                raise PlanError(f'this {what} is centred at {"XYZ"[first]}={world[first]:.1f} {"XYZ"[second]}={world[second]:.1f}, outside the '
                                f'face {target.face}, which spans {"XYZ"[first]} {target.low[first]:.1f}..{target.high[first]:.1f} and '
                                f'{"XYZ"[second]} {target.low[second]:.1f}..{target.high[second]:.1f}.')

    def _apply(self, raw: dict, target: _Target, cutting: bool, low: list, high: list, radius: float, make) -> None:
        """Legt den Schritt an, prüft die Wirkung und merkt sich das Element."""
        separate = raw.get("separate") is True
        if raw.get("lean"):
            self._apply_leaning(raw, target, cutting, low, high, radius, make)
            return
        if cutting:
            body = target.anchor.body
            before, names = _volume(self.state.bodies[body]), set(self.state.bodies)
            try:
                self.builder.add(make("Ausschneiden", body))
            except PlanError as error:
                raise PlanError(f"this cut (X {low[0]:.1f}..{high[0]:.1f}, Y {low[1]:.1f}..{high[1]:.1f}, Z {low[2]:.1f}..{high[2]:.1f}) "
                                f"misses the material: {error}") from error
            self._check_cut(raw, body, before, names)
            return
        if self.main is None or separate:
            names = set(self.state.bodies)
            self.builder.add(make("Neuer Körper", ""))
            body = next(name for name in self.state.bodies if name not in names)
            self.bodies.append(body)
            self.main = self.main or body
        else:
            body = target.anchor.body if target.anchor else self.main
            names, before = set(self.state.bodies), _volume(self.state.bodies[body])
            self.builder.add(make("Vereinigen", body))
            self._check_join(body, names, before, low, high)
        self.builder.last_body = body
        self._count_add(body)
        self._remember(raw, low, high, body, radius, target.axis)

    def _apply_leaning(self, raw: dict, target: _Target, cutting: bool, low: list, high: list, radius: float, make) -> None:
        """Geneigte Form: als eigener Körper bauen, um die Mitte ihrer Grundfläche kippen, dann verrechnen. Das Modell sagt
        nur, wohin sie sich neigt; Drehachse und Vorzeichen wären sonst eine verlässliche Fehlerquelle."""
        if isinstance(raw.get("pattern"), dict) and raw["pattern"]:
            raise PlanError('"lean" cannot be combined with "pattern"; add each leaning shape on its own.')
        word = str(raw["lean"]).lower()
        side, sign = _FACES.get(word, (None, 0))
        if side is None or side == target.axis:
            raise PlanError(f'"lean" must be a direction next to the face, one of {[n for n, (o, _) in _FACES.items() if o != target.axis]}.')
        angle = _num(raw, "lean_angle", "angle", positive=True)
        if angle >= 80:
            raise PlanError(f'"lean_angle" {angle:g} is too steep; at most 80 degrees.')
        names = set(self.state.bodies)
        self.builder.add(make("Neuer Körper", ""))
        fresh = next(name for name in self.state.bodies if name not in names)
        # Die Form wächst längs `grow`; sie kippt in Richtung `side`. Die Drehachse ist das Kreuzprodukt der beiden
        grow = [0.0, 0.0, 0.0]
        grow[target.axis] = float(-target.sign if cutting else target.sign)
        towards = [0.0, 0.0, 0.0]
        towards[side] = float(sign)
        axis = [grow[1] * towards[2] - grow[2] * towards[1], grow[2] * towards[0] - grow[0] * towards[2],
                grow[0] * towards[1] - grow[1] * towards[0]]
        pivot = [(low[n] + high[n]) / 2 for n in range(3)]
        pivot[target.axis] = target.level
        self.builder.add(solids.MoveBody(body=fresh, move_x=-pivot[0], move_y=-pivot[1], move_z=-pivot[2]))
        self.builder.add(solids.MoveBody(body=fresh, pivot=solids.MOVE_PIVOTS[1], angle_x=axis[0] * angle, angle_y=axis[1] * angle,
                                         angle_z=axis[2] * angle))
        self.builder.add(solids.MoveBody(body=fresh, move_x=pivot[0], move_y=pivot[1], move_z=pivot[2]))
        if not cutting and target.anchor is not None:
            self._trim_behind(fresh, target)
        tilted_low, tilted_high = (list(corner) for corner in bounds_of(self.state.bodies[fresh]))
        if self.main is None or raw.get("separate") is True:
            self.bodies.append(fresh)
            self.main = self.main or fresh
            body = fresh
        else:
            body = target.anchor.body if target.anchor else self.main
            before, known = _volume(self.state.bodies[body]), set(self.state.bodies) - {fresh}
            self.builder.add(solids.CombineBodies(target=body, tools=[fresh], operation="Ausschneiden" if cutting else "Vereinigen"))
            if cutting:
                self._check_cut(raw, body, before, known)
                return
            if _solid_count(self.state.bodies[body]) > 1:
                raise PlanError(f"this leaning shape (X {tilted_low[0]:.1f}..{tilted_high[0]:.1f}, Y {tilted_low[1]:.1f}..{tilted_high[1]:.1f}, "
                                f"Z {tilted_low[2]:.1f}..{tilted_high[2]:.1f}) does not touch the part.")
            if _volume(self.state.bodies[body]) - before < _EPS * max(before, 1.0):
                raise PlanError("this shape adds nothing: it lies completely inside existing material.")
        self.builder.last_body = body
        self._count_add(body)
        self._remember(raw, tilted_low, tilted_high, body, 0.0, target.axis)

    def _trim_behind(self, fresh: str, target: _Target) -> None:
        """Beim Kippen taucht eine Kante der Form in die Bezugsfläche ein und käme bei dünnen Platten unten wieder heraus.
        Was jenseits der Rückseite des Bezugs liegt, wird abgeschnitten, damit die Standfläche eben bleibt."""
        anchor = target.anchor
        far = anchor.low[target.axis] if target.sign > 0 else anchor.high[target.axis]
        low, high = bounds_of(self.state.bodies[fresh])
        reach = low[target.axis] < far - 1e-6 if target.sign > 0 else high[target.axis] > far + 1e-6
        if not reach:
            return
        a, b = _sketch_axes(target.axis)
        margin = 1.0
        corners = [(low[a] - margin, low[b] - margin), (high[a] + margin, low[b] - margin), (high[a] + margin, high[b] + margin), (low[a] - margin, high[b] + margin)]
        depth = (far - low[target.axis] if target.sign > 0 else high[target.axis] - far) + margin
        sketch = self.builder.add(sk.Sketch(entities=[["Linie", *p, *q] for p, q in zip(corners, corners[1:] + corners[:1])],
                                            plane="XY", offset=0.0, frame=_frame(target.axis, far)))
        self.builder.add(ft.Extrude(sketch=sketch.name, distance=-target.sign * depth, operation="Ausschneiden", participants=fresh))

    def _check_cut(self, raw: dict, body: str, before: float, names: set) -> None:
        """`names`: die Körper vor dem Schnitt. Zerfällt ein Körper, macht der Kern daraus mehrere Körper."""
        fresh = [name for name in self.state.bodies if name not in names]
        after = _volume(self.state.bodies[body]) + sum(_volume(self.state.bodies[name]) for name in fresh)
        if before - after < _EPS * max(before, 1.0):
            raise PlanError("this cut removes nothing: it lies where there is no material. Check the face and the depth.")
        if (fresh or _solid_count(self.state.bodies[body]) > 1) and raw.get("split") is not True:
            raise PlanError('this cut splits the part into loose pieces. Make it smaller, or add "split":true if that is intended.')

    def _check_join(self, body: str, names: set, before: float, low: list, high: list) -> None:
        fresh = [name for name in self.state.bodies if name not in names]
        if fresh:
            part_low, part_high = bounds_of(self.state.bodies[body])
            raise PlanError(f"this shape (X {low[0]:.1f}..{high[0]:.1f}, Y {low[1]:.1f}..{high[1]:.1f}, Z {low[2]:.1f}..{high[2]:.1f}) does not touch the part "
                            f"(X {part_low[0]:.1f}..{part_high[0]:.1f}, Y {part_low[1]:.1f}..{part_high[1]:.1f}, Z {part_low[2]:.1f}..{part_high[2]:.1f}). "
                            f'Use "on", or "separate":true for a loose piece.')
        if _volume(self.state.bodies[body]) - before < _EPS * max(before, 1.0):
            raise PlanError("this shape adds nothing: it lies completely inside existing material.")

    def _count_add(self, body: str) -> None:
        self.adds[body] = self.adds.get(body, 0) + 1

    def _remember(self, raw: dict, low: list, high: list, body: str, radius: float, axis: int) -> None:
        if raw.get("id"):
            self.elements[str(raw["id"])] = _Element(list(low), list(high), body, radius, axis)

    # --- gedrehte Körper, Keile, Katalogteile ---------------------------------------------------------------------------

    def _turned(self, raw: dict, target: _Target, kind: str, cutting: bool) -> None:
        """Kegel, Kugel und Drehteil: eine Kontur, um die Elementachse gedreht. Das ergibt exakte Flächen."""
        if kind == "sphere":
            diameter = _diameter(raw)
            radius, count = diameter / 2, 48
            points = [(radius * math.sin(math.pi * n / count), radius - radius * math.cos(math.pi * n / count)) for n in range(count + 1)]
            height = diameter
        elif kind == "cone":
            bottom, top = _diameter(raw) / 2, _num(raw, "d2", "top_d", default=0.0) / 2
            height = _height(raw)
            points = [(0.0, 0.0), (bottom, 0.0), (top, height), (0.0, height)]
        else:
            points = _point_list(raw)
            if any(radius < 0 for radius, _z in points):
                raise PlanError("in a lathe outline the first number of each point is a radius and cannot be negative.")
            height = max(z for _r, z in points)
            if height <= 0:
                raise PlanError("the second number of each lathe point is a height above the face and must become positive.")
            points = [(max(r, 0.0), z) for r, z in points]
        reach = max(r for r, _z in points)
        a, b = _sketch_axes(target.axis)
        half = {a: reach, b: reach}
        places = self._centres(raw, target, half)
        self._check_on_face(raw, target, places, half, cutting)
        # Beim Schneiden zeigt die Kontur in den Körper hinein, beim Aufsetzen aus ihm heraus
        growth = -target.sign if cutting else target.sign
        embed = 0.0 if cutting else self._embed(raw, target, half)
        start = target.level - target.sign * embed
        for place in places:
            self._turn_one(raw, target, cutting, points, kind, place, growth, start, reach, height + embed if kind == "cone" else height)

    def _turn_one(self, raw, target, cutting, points, kind, place, growth, start, reach, height) -> None:
        a, b = _sketch_axes(target.axis)
        axis = target.axis
        # Skizze durch die Drehachse: Skizzen-x ist der Radius, Skizzen-y die Elementachse. Die Normale folgt rechtshändig
        along = [0.0, 0.0, 0.0]
        along[axis] = float(growth)
        across = [0.0, 0.0, 0.0]
        across[a] = 1.0
        normal = [across[1] * along[2] - across[2] * along[1], across[2] * along[0] - across[0] * along[2],
                  across[0] * along[1] - across[1] * along[0]]
        origin = [0.0, 0.0, 0.0]
        origin[a], origin[b], origin[axis] = place.x, place.y, start
        if kind == "sphere":
            # Echte Kugel: Eine gedrehte Kontur wäre nur ein Vieleck
            centre = list(origin)
            centre[axis] = start + growth * reach
            self._separate_then_combine(raw, target, cutting, *self._turned_span(a, b, axis, place, reach, start, growth, height),
                                        reach, solids.Sphere(diameter=2 * reach, center_x=centre[0], center_y=centre[1],
                                                             center_z=centre[2], operation="Neuer Körper"))
            return
        outline = [point for number, point in enumerate(points) if number == 0 or math.dist(point, points[number - 1]) > 1e-9]
        if math.dist(outline[0], outline[-1]) < 1e-9:
            outline.pop()
        sketch = self.builder.add(sk.Sketch(entities=[["Linie", *p, *q] for p, q in zip(outline, outline[1:] + outline[:1])],
                                            plane="XY", offset=0.0, frame=[*origin, *normal, *across]))
        self._separate_then_combine(raw, target, cutting, *self._turned_span(a, b, axis, place, reach, start, growth, height),
                                    reach, solids.Revolve(sketch=sketch.name, axis=solids.REVOLVE_AXES[1], angle=360.0,
                                                          operation="Neuer Körper"))

    @staticmethod
    def _turned_span(a, b, axis, place, reach, start, growth, height) -> tuple[list, list]:
        low, high = [0.0] * 3, [0.0] * 3
        low[a], high[a], low[b], high[b] = place.x - reach, place.x + reach, place.y - reach, place.y + reach
        low[axis], high[axis] = min(start, start + growth * height), max(start, start + growth * height)
        return low, high

    def _separate_then_combine(self, raw, target, cutting, low, high, radius, feature) -> None:
        """Für Schritte ohne „Beteiligte Körper“: erst eigener Körper, dann gezielt verrechnen. So bleiben Körper des
        Nutzers, die zufällig am selben Ort liegen, unangetastet."""
        names = set(self.state.bodies)
        self.builder.add(feature)
        fresh = next(name for name in self.state.bodies if name not in names)
        if cutting or (self.main is not None and raw.get("separate") is not True):
            body = target.anchor.body if target.anchor else self.main
            before = _volume(self.state.bodies[body])
            pieces, known = len(self.state.bodies), set(self.state.bodies) - {fresh}
            self.builder.add(solids.CombineBodies(target=body, tools=[fresh], operation="Ausschneiden" if cutting else "Vereinigen"))
            if len(self.state.bodies) >= pieces and fresh in self.state.bodies:
                raise PlanError("this shape could not be combined with the part.")
            if cutting:
                self._check_cut(raw, body, before, known)
            else:
                if _solid_count(self.state.bodies[body]) > 1:
                    raise PlanError(f"this shape (X {low[0]:.1f}..{high[0]:.1f}, Y {low[1]:.1f}..{high[1]:.1f}, Z {low[2]:.1f}..{high[2]:.1f}) does not touch the part. "
                                    'Use "on", or "separate":true for a loose piece.')
                if _volume(self.state.bodies[body]) - before < _EPS * max(before, 1.0):
                    raise PlanError("this shape adds nothing: it lies completely inside existing material.")
        else:
            body = fresh
            self.bodies.append(body)
            self.main = self.main or body
        self.builder.last_body = body
        if not cutting:
            self._count_add(body)
            self._remember(raw, low, high, body, radius, target.axis)

    def _wedge(self, raw: dict, target: _Target, _kind: str, cutting: bool) -> None:
        """Dreieckige Rippe: füllt den Quader, fällt zur Seite „low“ auf null. Extrudiert wird quer zur Schräge."""
        size = _size(raw)
        axis = target.axis
        slope_axis, slope_sign = _FACES.get(str(raw.get("low", "")).lower(), (None, 0))
        if slope_axis is None or slope_axis == axis:
            raise PlanError(f'"low" must be a side next to the face, one of {[n for n, (o, _) in _FACES.items() if o != axis]}.')
        a, b = _sketch_axes(axis)
        half = {a: size[a] / 2, b: size[b] / 2}
        places = self._centres(raw, target, half)
        self._check_on_face(raw, target, places, half, cutting)
        across = 3 - axis - slope_axis
        height = size[axis]
        grow = -target.sign if cutting else target.sign
        entities, step_low, step_high = [], None, None
        sketch_a, sketch_b = _sketch_axes(across)
        for place in places:
            world = {a: place.x, b: place.y}
            high_side = world[slope_axis] - slope_sign * size[slope_axis] / 2
            low_side = world[slope_axis] + slope_sign * size[slope_axis] / 2
            corners = []
            for slope_value, up in ((high_side, target.level), (low_side, target.level), (high_side, target.level + grow * height)):
                coordinate = {slope_axis: slope_value, axis: up}
                corners.append((coordinate[sketch_a], coordinate[sketch_b]))
            entities += [["Linie", *p, *q] for p, q in zip(corners, corners[1:] + corners[:1])]
            step_low, step_high = world[across] - size[across] / 2, world[across] + size[across] / 2
        if len({round((place.x, place.y)[(a, b).index(across)], 6) for place in places}) > 1:
            raise PlanError('a wedge pattern must stay in one line across the slope; use separate elements.')
        sketch = self.builder.add(sk.Sketch(entities=entities, plane="XY", offset=0.0, frame=_frame(across, step_low)))
        low, high = self._span(target, places, half, target.level, target.level + grow * height)
        self._apply(raw, target, cutting, low, high, 0.0, lambda operation, body: ft.Extrude(
            sketch=sketch.name, distance=step_high - step_low, operation=operation, participants=body or ""))

    def _component(self, raw: dict, cutting: bool) -> None:
        """Fertiges Katalogteil als Baustein: Es wird am Ursprung gebaut, an seinen Platz geschoben und angefügt."""
        if cutting:
            raise PlanError("a catalog part can only be added.")
        key = raw.get("part")
        if key not in _COMPONENTS:
            raise PlanError(f'"part" must be one of {list(_COMPONENTS)}, not {key!r}.')
        part = catalog.PARTS[key]
        params = raw.get("params") if isinstance(raw.get("params"), dict) else {}
        values, _stated, problems = catalog.values_for(part, params, "")
        if problems:
            raise PlanError("; ".join(problems))
        names = set(self.state.bodies)
        part.build(self.builder, values)
        fresh = [name for name in self.state.bodies if name not in names]
        if not fresh:
            raise PlanError("this catalog part produced no body.")
        body = fresh[0]
        if len(fresh) > 1:
            self.builder.add(solids.CombineBodies(target=body, tools=fresh[1:], operation="Vereinigen"))
        low, high = bounds_of(self.state.bodies[body])
        target = self._target(raw, False)
        half = {axis: (high[axis] - low[axis]) / 2 for axis in range(3)}
        places = self._centres(raw, target, half)
        if len(places) != 1:
            raise PlanError('a catalog part cannot use "pattern"; add it several times.')
        a, b = _sketch_axes(target.axis)
        goal = {a: places[0].x, b: places[0].y}
        move = [goal[a] - (low[a] + high[a]) / 2 if axis == a else
                goal[b] - (low[b] + high[b]) / 2 if axis == b else
                target.level - low[axis] if target.sign > 0 else target.level - high[axis] for axis in range(3)]
        if self.main is not None or any(abs(value) > 1e-9 for value in move):
            self.builder.add(solids.MoveBody(body=body, move_x=move[0], move_y=move[1], move_z=move[2]))
        low, high = bounds_of(self.state.bodies[body])
        if self.main is None or raw.get("separate") is True:
            self.bodies.append(body)
            self.main = self.main or body
            merged = body
        else:
            merged = target.anchor.body if target.anchor else self.main
            before = _volume(self.state.bodies[merged])
            self.builder.add(solids.CombineBodies(target=merged, tools=[body], operation="Vereinigen"))
            if _solid_count(self.state.bodies[merged]) > 1:
                raise PlanError(f'this catalog part (X {low[0]:.1f}..{high[0]:.1f}, Y {low[1]:.1f}..{high[1]:.1f}, Z {low[2]:.1f}..{high[2]:.1f}) does not touch the part. Use "on".')
            if _volume(self.state.bodies[merged]) - before < _EPS * max(before, 1.0):
                raise PlanError("this catalog part adds nothing: it lies completely inside existing material.")
        self.builder.last_body = merged
        self._count_add(merged)
        self._remember(raw, list(low), list(high), merged, 0.0, target.axis)

    # --- Veredeln -----------------------------------------------------------------------------------------------------

    def _named_body(self, raw: dict) -> tuple[str, _Element | None]:
        name = raw.get("of")
        if name in (None, "", "body", "part", "last"):
            if self.main is None:
                raise PlanError("there is no body yet.")
            return self.builder.last_body if self.builder.last_body in self.bodies else self.main, None
        if name not in self.elements:
            raise PlanError(f'there is no element "{name}". Known ids: {sorted(self.elements) or "none yet"}.')
        return self.elements[name].body, self.elements[name]

    def _hollow(self, raw: dict) -> None:
        thickness = _num(raw, "hollow", "shell", positive=True)
        body, element = self._named_body(raw)
        word = str(raw.get("open", "top")).lower()
        if word not in _FACES:
            raise PlanError(f'"open" must be one of {list(_FACES)}.')
        side = {"top": ">Z", "bottom": "<Z", "right": ">X", "left": "<X", "back": ">Y", "front": "<Y"}[word]
        before = _volume(self.state.bodies[body])
        inner = self._inner_cut(raw, element, body, word, thickness)
        if inner is not None:
            self._shape(inner)
        else:
            try:
                self.builder.add(solids.Shell(body=body, thickness=thickness, opening=_OPENINGS[side]))
            except PlanError as error:
                raise PlanError(f"hollowing this combined shape failed ({error}). Hollow the first shape before adding others, "
                                "or remove the inside with a cut.") from error
        if _volume(self.state.bodies[body]) >= before:
            raise PlanError("hollowing removed nothing.")
        for element in self.elements.values():
            if element.body == body:
                element.wall = thickness

    def _inner_cut(self, raw: dict, element: _Element | None, body: str, word: str, thickness: float) -> dict | None:
        """Hohlraum einer einfachen Form als gewöhnlicher Schnitt. Die Schale des Geometriekerns scheitert schon, wenn eine
        Eckrundung nicht größer als die Wand ist, und das Modell gäbe das Hohle dann auf. None: nur die Schale kann das."""
        if element is None or element.shape is None or self.adds.get(body) != 1:
            return None
        axis = _FACES[word][0]
        if element.shape[0] == "box":
            _kind, size, radius, profile_axis = element.shape
            inner = [value - 2 * thickness for value in size]
            inner[axis] = size[axis] - thickness
            if min(inner) <= 0:
                raise PlanError(f"a wall of {thickness:g} leaves no room inside a box of {size}.")
            cut = {"cut": "box", "size": inner, "on": f"{raw['of']}.{word}"}
            # Der Hohlraum folgt der Rundung nur dort, wo sie in seinem Umriss liegt
            if axis == profile_axis and radius > thickness:
                cut["corner_radius"] = radius - thickness
            return cut
        _kind, diameter, height = element.shape
        if axis != element.round_axis:
            return None
        if diameter - 2 * thickness <= 0 or height - thickness <= 0:
            raise PlanError(f"a wall of {thickness:g} leaves no room inside a cylinder of {diameter:g} x {height:g}.")
        return {"cut": "hole", "d": diameter - 2 * thickness, "depth": height - thickness, "on": f"{raw['of']}.{word}"}

    def _finish(self, raw: dict, index: int) -> None:
        """Rundung oder Fase. Scheitert der Geometriekern daran, verzichten wir darauf statt auf das ganze Teil."""
        body, element = self._named_body(raw)
        which = str(raw.get("edges", "all")).lower()
        try:
            points = self.builder.edge_points(body, which if which in ("top", "bottom", "vertical") else "all")
            if element is not None:
                # Nur Kanten dieses Elements: die übrigen Stellen des Teils bleiben scharf
                points = [point for point in points if all(element.low[axis] - 0.01 <= point[axis] <= element.high[axis] + 0.01 for axis in range(3))]
            if not points:
                raise PlanError(f'found no edges "{which}" there.')
            if "chamfer" in raw:
                self.builder.add(ft.Chamfer(distance=_num(raw, "chamfer", positive=True), body=body, edge_points=points, require_pick=True))
            else:
                self.builder.add(ft.Fillet(radius=_num(raw, "round", "fillet", positive=True), body=body, edge_points=points, require_pick=True))
        except (PlanError, ft.FeatureError) as error:
            raise _SkipFinish(index, str(error)) from error


def _whole(raw: dict, key: str) -> int:
    value = _num(raw, key)
    if not 1 <= value <= MAX_COUNT:
        raise PlanError(f'"{key}" must be between 1 and {MAX_COUNT}.')
    return int(round(value))


def _point_list(raw: dict) -> list[tuple[float, float]]:
    points = raw.get("points")
    if not isinstance(points, list) or len(points) < 3:
        raise PlanError('"points" needs at least three [a, b] points.')
    result = []
    for entry in points:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            raise PlanError(f'every point must be [a, b], not {entry!r}.')
        result.append((_num({"point": entry[0]}, "point"), _num({"point": entry[1]}, "point")))
    return result


def _to_sketch(axis: int, u: float, v: float, angle: float, flip: bool) -> _Place:
    """Vom X-Y-Z-geordneten Paar auf die rechtshändigen Skizzenachsen. Nur die Y-Achse läuft andersherum (Z, X)."""
    return _Place(v, u, angle, flip) if axis == 1 else _Place(u, v, angle, flip)


# --- Probelauf und Abgleich mit der Beschreibung ---------------------------------------------------------------------------

@dataclass
class Outcome:
    """Ergebnis eines Probelaufs: was entfällt, was auffiel und wie das Teil geworden ist."""
    skip: set = field(default_factory=set)
    notes: list = field(default_factory=list)       # entfallene Veredelungen, für die Anzeige
    missing: list = field(default_factory=list)     # Abweichungen von der Beschreibung, gehen zurück ans Modell
    report: str = ""                                # Zusammenfassung für Anzeige und Modell


def build(builder: PlanBuilder, elements: list[dict], skip: set | None = None) -> Designer:
    designer = Designer(builder, skip)
    designer.run(elements)
    if designer.main is None:
        raise PlanError("the design contains no added shape.")
    return designer


def rehearse(elements: list[dict], request: str = "") -> Outcome:
    """Baut den Entwurf auf einer leeren Probe-Timeline, ohne das Modell des Nutzers anzufassen. Nicht baubare Rundungen
    fallen weg und werden gemerkt, der echte Bau überspringt sie dann. `PlanError`: Der Entwurf ist so nicht baubar."""
    outcome = Outcome()
    while True:
        try:
            designer = build(PlanBuilder(Timeline()), elements, outcome.skip)
            break
        except _SkipFinish as finish:
            outcome.skip.add(finish.index)
            outcome.notes.append(f"{_name(elements[finish.index - 1], finish.index)}: {finish}")
    outcome.report = _report(designer)
    outcome.missing = compare_with_request(elements, designer, request)
    return outcome


def _report(designer: Designer) -> str:
    lines = []
    for number, name in enumerate(designer.bodies, 1):
        low, high = bounds_of(designer.state.bodies[name])
        lines.append(f"Body {number}: {high[0] - low[0]:.1f} x {high[1] - low[1]:.1f} x {high[2] - low[2]:.1f} mm, "
                     f"volume {_volume(designer.state.bodies[name]) / 1000:.1f} cm³, "
                     f"fill {100 * _volume(designer.state.bodies[name]) / max((high[0] - low[0]) * (high[1] - low[1]) * (high[2] - low[2]), 1e-9):.0f} % of its bounding box")
    return "\n".join(lines)


stated_numbers = catalog.stated_numbers
_DIMENSIONS = catalog.DIMENSIONS


def _collect_numbers(value, into: list) -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        into.append(float(value))
    elif isinstance(value, list):
        for entry in value:
            _collect_numbers(entry, into)
    elif isinstance(value, dict):
        for entry in value.values():
            _collect_numbers(entry, into)


def compare_with_request(elements: list[dict], designer: Designer, request: str) -> list[str]:
    """Maße aus der Beschreibung, die im Entwurf nirgends vorkommen. Ein Maß darf auch mit Spiel oder als Summe von Wänden
    auftauchen, deshalb zählt alles auf 1,5 mm genau (kleine Maße auf 0,5 mm), auch das Doppelte, die Hälfte und die
    Gesamtmaße des fertigen Teils."""
    used: list[float] = []
    _collect_numbers(elements, used)
    for name in designer.bodies:
        low, high = bounds_of(designer.state.bodies[name])
        used += [high[axis] - low[axis] for axis in range(3)]
    derived = list(used) + [value * 2 for value in used] + [value / 2 for value in used]
    missing = []
    for number in stated_numbers(request):
        tolerance = 1.5 if number >= 5 else 0.5
        if not any(abs(value - number) <= tolerance for value in derived):
            missing.append(f"The request states {number:g}, but no size in your design matches it.")
    # „100x50x5“ muss das Teil auch umfassen können: Ist es kleiner, fehlt etwas Grundsätzliches
    sizes = sorted((high - low for name in designer.bodies for low, high in zip(*bounds_of(designer.state.bodies[name]))), reverse=True)
    for match in _DIMENSIONS.finditer(request):
        stated = sorted((float(text.replace(",", ".")) for text in match.groups() if text), reverse=True)
        if sizes and stated[0] > sizes[0] + 1.5:
            missing.append(f'The request states {match.group(0)}, but the largest size of the part is only {sizes[0]:.1f} mm.')
    return missing


CRITIC_PROMPT = """You check a 3D-printable part design against what the user asked for. You do not design.
You receive the request, the design elements and measurements of the built result.
Imagine the real object in your hands and use it. List the user's requirements one by one. For each, decide whether THE ELEMENTS really make it true:
Is what must be hollow actually cut out? Does the held object fit inside and can it get in? Are all named features there, in the stated number and on the right side?
Is anything solid where it should be open? Is anything floating or pointing the wrong way? "fill" close to 100 % means a solid block, which is wrong for holders, trays, cups and channels.
Answer with one JSON object only: {"checks":[{"requirement":"...","met":true}],"problems":["exact description of what is wrong and how to fix it with the elements"]}.
"problems" is empty only if every requirement is met. Do not complain about style or about things the user did not ask for."""


def critic_request(request: str, reply: str, outcome: Outcome) -> str:
    return f"REQUEST:\n{request}\n\nDESIGN:\n{reply}\n\nMEASURED RESULT:\n{outcome.report}"


def read_critique(reply: str) -> list[str]:
    """Die Beanstandungen der Kritikrunde. Unlesbare Antworten zählen als keine: Die Kritik darf nichts verhindern, nur verbessern."""
    problems = extract_json_object(reply).get("problems")
    return [str(item) for item in problems if str(item).strip()] if isinstance(problems, list) else []


def problems_as_feedback(error: str, missing: list[str]) -> str:
    """Rückmeldung ans Modell. Ein Satz, der zum Korrigieren statt zum Neuerfinden auffordert."""
    points = ([error] if error else []) + missing
    return "The program built and measured your design and found:\n- " + "\n- ".join(points) + \
        '\nFix exactly this and answer with the complete corrected JSON {"concept":...,"elements":[...]}.'


def dumps(elements: list[dict]) -> str:
    return json.dumps({"elements": elements}, ensure_ascii=False)
