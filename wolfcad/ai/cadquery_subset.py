# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Übersetzt CadQuery-Code, wie ihn spezialisierte CAD-Modelle schreiben, in den Bauplan aus `plan.py`.

Der Code wird nur mit `ast` gelesen und niemals ausgeführt: Erlaubt sind Zahlen, Rechenausdrücke, Variablen,
for-Schleifen über Zahlenfolgen und die bekannten Werkplatten-Aufrufe. Alles andere ergibt einen `PlanError`, den das
Modell zur Verbesserung zurückbekommt. So bleibt auch eine böswillige Antwort wirkungslos, und das Ergebnis sind wie
beim JSON-Plan normale, bearbeitbare Timeline-Schritte.
"""

from __future__ import annotations

import ast
import math
import operator
import re

from .plan import PlanError

_BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
           ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow}
_MATH = {"sin": math.sin, "cos": math.cos, "tan": math.tan, "sqrt": math.sqrt, "radians": math.radians,
         "degrees": math.degrees, "atan2": math.atan2, "pi": math.pi}
# Obergrenze für Schleifen: Modellantworten dürfen die Übersetzung nicht lahmlegen
_MAX_LOOP = 500
_MAX_EXPONENT = 64


def looks_like_cadquery(reply: str) -> bool:
    """Enthält die Antwort CadQuery-Code (und nicht den JSON-Plan)?"""
    return bool(re.search(r"\b(cq\.Workplane|cadquery\.Workplane|Workplane\s*\()", reply))


def _source_of(reply: str) -> str:
    """Der Code aus der Antwort: bevorzugt aus einem Python-Codeblock, und bis zum letzten lesbaren Befehl."""
    blocks = re.findall(r"```(?:python|py)?\s*\n(.*?)```", reply, re.S)
    if blocks:
        return max(blocks, key=lambda block: "Workplane" in block and len(block))
    # Ohne Block: ab der ersten Code-Zeile, damit einleitender Text nicht als Syntaxfehler zählt
    match = re.search(r"^(?:import cadquery|from cadquery|\w+\s*=|cq\.|result)", reply, re.M)
    return reply[match.start():] if match else reply


class _Workplane:
    """Zustand einer Werkplatten-Kette: Ebene, Mittelpunkt, offene Formen und der Körper, auf dem sie aufbaut."""

    def __init__(self, plane: str = "XY"):
        self.plane = plane
        self.origin = (0.0, 0.0)
        self.z = 0.0
        self.on: str | None = None      # Seite eines Körpers (faces(">Z").workplane())
        self.face: str | None = None    # gewählte Seite, noch ohne workplane()
        self.edges = "all"
        self.points: list[tuple[float, float]] | None = None    # pushPoints/rarray
        self.path: list[tuple[float, float]] = []               # moveTo/lineTo …
        self.cursor = (0.0, 0.0)
        self.shapes: list[dict] = []
        self.body: str | None = None    # id des Körpers, der zu dieser Kette gehört

    def fork(self) -> _Workplane:
        """Kopie für den nächsten Kettenschritt, damit eine Variable ihren Stand behält."""
        copy = _Workplane(self.plane)
        copy.__dict__.update({key: (list(value) if isinstance(value, list) else value)
                              for key, value in self.__dict__.items()})
        return copy

    def places(self) -> list[tuple[float, float]]:
        return self.points if self.points else [self.origin]


class Translator:
    """Liest den Code Anweisung für Anweisung und sammelt die Planschritte."""

    def __init__(self) -> None:
        self.values: dict = dict(_MATH)
        self.steps: list[dict] = []
        self._next_id = 0

    # --- Ausdrücke ---------------------------------------------------------------------------------------------------

    def value(self, node: ast.AST):
        """Wert eines Ausdrucks: Zahl, Text, Liste oder Werkplatte. Unbekanntes führt zu einem `PlanError`."""
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float, str, bool)) or node.value is None:
                return node.value
        elif isinstance(node, ast.Name):
            if node.id in self.values:
                return self.values[node.id]
            raise PlanError(f"Unbekannter Name „{node.id}“ in Zeile {node.lineno}.")
        elif isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            left, right = self.value(node.left), self.value(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > _MAX_EXPONENT:
                raise PlanError(f"Zu großer Exponent in Zeile {node.lineno}.")
            try:
                return _BINARY[type(node.op)](left, right)
            except (TypeError, ZeroDivisionError, OverflowError) as error:
                raise PlanError(f"Rechnung in Zeile {node.lineno} geht nicht: {error}") from error
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -self.value(node.operand)
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.UAdd):
            return self.value(node.operand)
        elif isinstance(node, (ast.Tuple, ast.List)):
            return [self.value(item) for item in node.elts]
        elif isinstance(node, ast.Attribute):
            # math.pi, np.pi; Enum-artige Angaben kommen hier nicht vor
            if isinstance(node.value, ast.Name) and node.value.id in ("math", "np", "numpy") and node.attr in _MATH:
                return _MATH[node.attr]
        elif isinstance(node, ast.Call):
            return self._call(node)
        raise PlanError(f"Dieser Ausdruck wird nicht unterstützt: {ast.unparse(node)[:80]}")

    def _call(self, node: ast.Call):
        func = node.func
        if isinstance(func, ast.Attribute):
            if isinstance(func.value, ast.Name) and func.value.id in ("cq", "cadquery") and func.attr == "Workplane":
                return self._start(node)
            if isinstance(func.value, ast.Name) and func.value.id in ("math", "np", "numpy") and func.attr in _MATH:
                return _MATH[func.attr](*[self.value(arg) for arg in node.args])
            receiver = self.value(func.value)
            if isinstance(receiver, _Workplane):
                return self._chain(receiver, func.attr, node)
            raise PlanError(f"„{func.attr}“ in Zeile {node.lineno} gehört zu keiner Werkplatte.")
        if isinstance(func, ast.Name):
            if func.id == "Workplane":
                return self._start(node)
            arguments = [self.value(arg) for arg in node.args]
            if func.id in _MATH:
                return _MATH[func.id](*arguments)
            if func.id in ("abs", "min", "max", "round", "float", "int"):
                return {"abs": abs, "min": min, "max": max, "round": round, "float": float, "int": int}[func.id](*arguments)
            if func.id == "range":
                return list(range(*[int(number) for number in arguments]))[:_MAX_LOOP]
            if func.id == "len":
                return len(arguments[0])
        raise PlanError(f"Der Aufruf „{ast.unparse(node.func)[:40]}“ in Zeile {node.lineno} wird nicht unterstützt.")

    def _start(self, node: ast.Call) -> _Workplane:
        plane = self.value(node.args[0]) if node.args else "XY"
        if not isinstance(plane, str) or plane.upper() not in ("XY", "XZ", "YZ", "FRONT", "TOP", "RIGHT"):
            raise PlanError(f"Unbekannte Werkebene {plane!r}.")
        plane = {"FRONT": "XY", "TOP": "XZ", "RIGHT": "YZ"}.get(plane.upper(), plane.upper())
        if plane != "XY":
            raise PlanError("Bitte nur auf Workplane(\"XY\") aufbauen und seitliche Formen über "
                            "faces(\">X\").workplane() anlegen.")
        return _Workplane(plane)

    # --- Kettenaufrufe -----------------------------------------------------------------------------------------------

    def _chain(self, plane: _Workplane, name: str, node: ast.Call) -> _Workplane:
        method = getattr(self, f"_do_{name}", None)
        if method is None:
            raise PlanError(f"Die CadQuery-Funktion „{name}“ (Zeile {node.lineno}) wird nicht unterstützt. "
                            "Bitte ohne sie lösen.")
        arguments = [self.value(arg) for arg in node.args]
        named = {item.arg: self.value(item.value) for item in node.keywords if item.arg}
        try:
            return method(plane.fork(), *arguments, **named) or plane
        except TypeError as error:
            raise PlanError(f"Falsche Angaben bei „{name}“ in Zeile {node.lineno}: {error}") from error

    def _id(self, plane: _Workplane) -> str:
        """Eindeutiger Name für einen neu entstehenden Körper."""
        self._next_id += 1
        plane.body = f"cq{self._next_id}"
        return plane.body

    def _placed(self, plane: _Workplane) -> dict:
        """Lage für Grundkörper und Skizzen: auf einer Körperseite oder auf der Höhe der Werkplatte."""
        return {"on": plane.on, "body": plane.body} if plane.on else {"z": plane.z}

    def _solid(self, plane: _Workplane, step: dict, combine: bool = True) -> _Workplane:
        """Legt einen Schritt an, der Material hinzufügt: an den vorhandenen Körper der Kette oder als neuen."""
        if plane.body and combine:
            step = {**step, "id": plane.body, "operation": "join"}
        else:
            step = {**step, "id": self._id(plane), "operation": "new"}
        self.steps.append(step)
        plane.shapes, plane.points, plane.path = [], None, []
        return plane

    def _do_workplane(self, plane, offset=0.0, **_ignored):
        if plane.face:
            plane.on, plane.face = plane.face, None
            if offset:
                raise PlanError("workplane(offset=…) auf einer Körperseite wird nicht unterstützt.")
        else:
            plane.z += float(offset)
        return plane

    def _do_center(self, plane, x, y):
        plane.origin = (plane.origin[0] + x, plane.origin[1] + y)
        plane.cursor = plane.origin
        return plane

    def _do_faces(self, plane, selector=None):
        if selector not in (">Z", "<Z", ">X", "<X", ">Y", "<Y"):
            raise PlanError(f'faces({selector!r}) wird nicht unterstützt; erlaubt sind ">Z", "<Z", ">X", "<X", ">Y", "<Y".')
        plane.face = selector
        return plane

    def _do_edges(self, plane, selector=None):
        filters = {None: "all", "|Z": "vertical", ">Z": "top", "<Z": "bottom"}
        if selector not in filters:
            raise PlanError(f'edges({selector!r}) wird nicht unterstützt; erlaubt sind "|Z", ">Z", "<Z" oder nichts.')
        plane.edges = filters[selector]
        return plane

    def _do_pushPoints(self, plane, points):
        plane.points = [(plane.origin[0] + x, plane.origin[1] + y) for x, y in points]
        return plane

    def _do_rarray(self, plane, x_space, y_space, x_count, y_count, center=True):
        x_start = -x_space * (x_count - 1) / 2 if center else 0.0
        y_start = -y_space * (y_count - 1) / 2 if center else 0.0
        plane.points = [(plane.origin[0] + x_start + i * x_space, plane.origin[1] + y_start + j * y_space)
                        for i in range(int(x_count)) for j in range(int(y_count))]
        return plane

    def _do_polarArray(self, plane, radius, start_angle, angle, count, **_ignored):
        step = angle / count if abs(angle) >= 360 else angle / max(count - 1, 1)
        plane.points = [(plane.origin[0] + radius * math.cos(math.radians(start_angle + i * step)),
                         plane.origin[1] + radius * math.sin(math.radians(start_angle + i * step)))
                        for i in range(int(count))]
        return plane

    # --- Linienzug ---------------------------------------------------------------------------------------------------

    def _at(self, plane, x, y) -> tuple[float, float]:
        return (plane.origin[0] + x, plane.origin[1] + y)

    def _do_moveTo(self, plane, x=0.0, y=0.0):
        plane.cursor = self._at(plane, x, y)
        plane.path = [plane.cursor]
        return plane

    def _go(self, plane, point):
        if not plane.path:
            plane.path = [plane.cursor]
        plane.path.append(point)
        plane.cursor = point
        return plane

    def _do_lineTo(self, plane, x, y, **_ignored):
        return self._go(plane, self._at(plane, x, y))

    def _do_line(self, plane, dx, dy, **_ignored):
        return self._go(plane, (plane.cursor[0] + dx, plane.cursor[1] + dy))

    def _do_hLine(self, plane, distance, **_ignored):
        return self._go(plane, (plane.cursor[0] + distance, plane.cursor[1]))

    def _do_vLine(self, plane, distance, **_ignored):
        return self._go(plane, (plane.cursor[0], plane.cursor[1] + distance))

    def _do_hLineTo(self, plane, x, **_ignored):
        return self._go(plane, (plane.origin[0] + x, plane.cursor[1]))

    def _do_vLineTo(self, plane, y, **_ignored):
        return self._go(plane, (plane.cursor[0], plane.origin[1] + y))

    def _do_polyline(self, plane, points, **_ignored):
        for x, y in points:
            self._go(plane, self._at(plane, x, y))
        if plane.path and len(plane.path) > 1 and plane.path[0] == plane.path[1]:
            plane.path.pop(0)       # polyline beginnt am ersten Punkt statt am Zeiger
        return plane

    def _do_close(self, plane):
        if len(plane.path) >= 3:
            plane.shapes.append({"type": "polygon", "points": [list(point) for point in plane.path]})
        plane.path = []
        return plane

    # --- Formen ------------------------------------------------------------------------------------------------------

    def _do_rect(self, plane, width, height, centered=True, **_ignored):
        for x, y in plane.places():
            shift = (0.0, 0.0) if centered else (width / 2, height / 2)
            plane.shapes.append({"type": "rect", "x": x + shift[0], "y": y + shift[1], "width": width, "height": height})
        return plane

    def _do_circle(self, plane, radius, **_ignored):
        for x, y in plane.places():
            plane.shapes.append({"type": "circle", "x": x, "y": y, "radius": radius})
        return plane

    def _do_polygon(self, plane, sides, diameter, **_ignored):
        for x, y in plane.places():
            plane.shapes.append({"type": "polygon", "points": [
                [x + diameter / 2 * math.cos(2 * math.pi * i / sides), y + diameter / 2 * math.sin(2 * math.pi * i / sides)]
                for i in range(int(sides))]})
        return plane

    # --- Körper ------------------------------------------------------------------------------------------------------

    def _do_box(self, plane, length, width, height, centered=True, combine=True, **_ignored):
        # CadQuery zentriert auch in der Höhe, die Quader hier stehen auf ihrer Grundfläche
        center_z = centered if isinstance(centered, bool) else bool(centered[2])
        center_xy = centered if isinstance(centered, bool) else bool(centered[0])
        for x, y in plane.places():
            shift = 0.0 if center_xy else 0.5
            step = {"op": "box", "length": length, "width": width, "height": height,
                    "x": x + shift * length, "y": y + shift * width, **self._placed(plane)}
            if center_z and not plane.on:
                step["z"] = plane.z - height / 2
            self._solid(plane, step, combine)
        return plane

    def _do_cylinder(self, plane, height, radius, centered=True, combine=True, **_ignored):
        center_z = centered if isinstance(centered, bool) else bool(centered[2])
        for x, y in plane.places():
            step = {"op": "cylinder", "diameter": radius * 2, "height": height, "x": x, "y": y, **self._placed(plane)}
            if center_z and not plane.on:
                step["z"] = plane.z - height / 2
            self._solid(plane, step, combine)
        return plane

    def _do_sphere(self, plane, radius, combine=True, **_ignored):
        for x, y in plane.places():
            self._solid(plane, {"op": "sphere", "diameter": radius * 2, "x": x, "y": y, "z": plane.z}, combine)
        return plane

    def _do_extrude(self, plane, distance, combine=True, both=False, **_ignored):
        if not plane.shapes:
            raise PlanError("extrude() ohne geschlossene Form: Linienzüge mit close() schließen.")
        step = {"op": "extrude", "profile": plane.shapes, "distance": float(distance) * (2 if both else 1),
                **self._placed(plane)}
        if both and not plane.on:
            step["z"] = plane.z - float(distance)
        return self._solid(plane, step, bool(combine))

    def _cut_shapes(self, plane, depth):
        if not plane.shapes:
            raise PlanError("Schnitt ohne geschlossene Form.")
        if not plane.on:
            raise PlanError('Schnitte brauchen eine Körperseite, z. B. faces(">Z").workplane().')
        self.steps.append({"op": "extrude", "on": plane.on, "body": plane.body, "profile": plane.shapes,
                           "distance": depth, "operation": "cut"})
        plane.shapes, plane.points = [], None
        return plane

    def _do_cutBlind(self, plane, depth, **_ignored):
        return self._cut_shapes(plane, abs(depth))

    def _do_cutThruAll(self, plane, **_ignored):
        return self._cut_shapes(plane, 10_000.0)

    def _do_hole(self, plane, diameter, depth=0.0, **_ignored):
        if plane.body is None:
            raise PlanError("hole() braucht einen vorhandenen Körper.")
        for x, y in plane.places():
            self.steps.append({"op": "hole", "x": x, "y": y, "diameter": diameter, "depth": depth or 0.0,
                               "on": plane.on or ">Z", "body": plane.body})
        plane.points = None
        return plane

    def _do_cboreHole(self, plane, diameter, *_rest, **_ignored):
        return self._do_hole(plane, diameter)

    def _do_cskHole(self, plane, diameter, *_rest, **_ignored):
        return self._do_hole(plane, diameter)

    def _do_fillet(self, plane, radius):
        self.steps.append({"op": "fillet", "radius": radius, "edges": plane.edges, "body": plane.body or "last"})
        plane.edges = "all"
        return plane

    def _do_chamfer(self, plane, distance, *_rest):
        self.steps.append({"op": "chamfer", "distance": distance, "edges": plane.edges, "body": plane.body or "last"})
        plane.edges = "all"
        return plane

    def _do_shell(self, plane, thickness, **_ignored):
        self.steps.append({"op": "shell", "thickness": abs(thickness), "open": plane.face or ">Z",
                           "body": plane.body or "last"})
        plane.face = None
        return plane

    def _do_translate(self, plane, vector):
        self.steps.append({"op": "move", "x": vector[0], "y": vector[1], "z": vector[2], "body": plane.body or "last"})
        return plane

    def _do_mirror(self, plane, mirror_plane="XY", *_rest, union=False, **_ignored):
        self.steps.append({"op": "mirror", "plane": str(mirror_plane), "body": plane.body or "last",
                           "operation": "join" if union else "new"})
        return plane

    def _boolean(self, plane, other, operation):
        if not isinstance(other, _Workplane) or other.body is None or plane.body is None:
            raise PlanError(f"{operation} braucht zwei fertige Körper.")
        self.steps.append({"op": "combine", "target": plane.body, "tools": [other.body], "operation": operation})
        return plane

    def _do_union(self, plane, other, **_ignored):
        return self._boolean(plane, other, "join")

    def _do_cut(self, plane, other, **_ignored):
        return self._boolean(plane, other, "cut")

    def _do_intersect(self, plane, other, **_ignored):
        return self._boolean(plane, other, "intersect")

    # --- Anweisungen -------------------------------------------------------------------------------------------------

    def run(self, body: list[ast.stmt]) -> None:
        for statement in body:
            self._statement(statement)

    def _statement(self, node: ast.stmt) -> None:
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.Pass)):
            return      # „import cadquery as cq“ usw.: wird nicht ausgeführt, die Namen kennt die Übersetzung selbst
        if isinstance(node, ast.Expr):
            # Texte (Docstrings) und show_object(result) tun nichts; show_object ist in CadQuery nur die Anzeige
            if isinstance(node.value, ast.Call) and getattr(node.value.func, "id", "") in ("show_object", "print"):
                return
            if isinstance(node.value, ast.Constant):
                return
            self.value(node.value)
        elif isinstance(node, ast.Assign):
            value = self.value(node.value)
            for target in node.targets:
                self._assign(target, value)
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and type(node.op) in _BINARY:
            self.values[node.target.id] = self.value(ast.BinOp(node.target, node.op, node.value))
        elif isinstance(node, ast.For):
            items = self.value(node.iter)
            if not isinstance(items, list):
                raise PlanError(f"Schleifen in Zeile {node.lineno} müssen über Zahlenfolgen laufen.")
            for item in items[:_MAX_LOOP]:
                self._assign(node.target, item)
                self.run(node.body)
        else:
            raise PlanError(f"Diese Anweisung (Zeile {node.lineno}) wird nicht unterstützt: "
                            f"{type(node).__name__}. Bitte nur einfache Zuweisungen und Workplane-Ketten verwenden.")

    def _assign(self, target: ast.AST, value) -> None:
        if isinstance(target, ast.Name):
            if target.id in _MATH:
                raise PlanError(f"Der Name „{target.id}“ ist reserviert.")
            self.values[target.id] = value
        elif isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, list) and len(value) == len(target.elts):
            for part, item in zip(target.elts, value):
                self._assign(part, item)
        else:
            raise PlanError("Diese Zuweisung wird nicht unterstützt.")


def translate(reply: str) -> list[dict]:
    """CadQuery-Antwort -> Planschritte; `PlanError`, wenn etwas nicht übersetzbar ist."""
    try:
        tree = ast.parse(_source_of(reply))
    except (SyntaxError, ValueError) as error:
        raise PlanError(f"Der Python-Code lässt sich nicht lesen: {error}") from error
    translator = Translator()
    translator.run(tree.body)
    if not translator.steps:
        raise PlanError("Der Code erzeugt keinen Körper.")
    return translator.steps


CADQUERY_PROMPT = """You write CadQuery Python code for a CAD program. Answer with one ```python code block only.
Use only: cq.Workplane("XY"), workplane(offset=), center, moveTo, lineTo, line, hLine, vLine, polyline, close, rect, circle,
polygon, pushPoints, rarray, polarArray, box, cylinder, sphere, extrude, faces(">Z" "<Z" ">X" "<X" ">Y" "<Y"),
edges("|Z" ">Z" "<Z"), hole, cutBlind, cutThruAll, fillet, chamfer, shell, translate, mirror, union, cut, intersect.
Sizes are millimetres. Plain numbers, variables and simple for loops only: no functions, classes, or other imports.
"""
