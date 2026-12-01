# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Bauplan nachbauen: aus einer Zeichnung (Foto, Scan oder Zeichenfläche) wird ein Profil mit Löchern, daraus eine Extrusion.

Die Form kommt absichtlich nicht von einem Sprachmodell, das Linien nur grob beschreiben könnte, sondern direkt aus den Bildpunkten:
Dunkle Linien schließen helle Bereiche ein, und jeder eingeschlossene Bereich ergibt einen Umriss. Liegt ein Umriss in einem anderen, ist
er ein Loch. Das Bildmodell schlägt höchstens Maße vor. Ergebnis sind normale Timeline-Schritte (Skizze und Extrusion).

Grenze: Es entsteht ein flaches Teil (Draufsicht plus Dicke). Mehrere Ansichten zu einem räumlichen Körper zusammenzusetzen, kann das nicht.
"""

from __future__ import annotations

import base64
import io
import math
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageOps
from scipy import ndimage

from .plan import PlanError

_MAX_SIDE = 1400            # größere Bilder bringen keine Genauigkeit, nur Wartezeit beim Umrisssuchen in Python
_MIN_AREA_SHARE = 0.0002    # kleiner als dieser Anteil des größten Umrisses: Schmutz, nicht Form
_TEXT_AREA_SHARE = 0.002    # einzelne Umrisse außerhalb so klein: Beschriftung (die Löcher in „0“ und „8“), keine Teile
_STRAIGHT_SLOPE = 0.012     # Neigung unter rund 0,7°: gilt als exakt waagerecht bzw. senkrecht
_MAX_POINTS = 240           # je Umriss; mehr Linien bremsen den Kern und zeigen nur das Zittern der Hand


@dataclass
class Outline:
    """Ein Umriss in Bildpunkten (y nach unten). `circle` = (x, y, Radius), wenn er ein Kreis ist; `depth`: 0 Außenform, 1 Loch usw."""
    points: list[tuple[float, float]]
    area: float
    depth: int = 0
    circle: tuple[float, float, float] | None = None


@dataclass
class Reading:
    """Was im Bild erkannt wurde, noch ohne Maßstab."""
    outlines: list[Outline] = field(default_factory=list)
    filled: bool = False        # ausgefüllte Fläche statt gezeichneter Linien
    size: tuple[int, int] = (0, 0)      # Bildgröße nach dem Verkleinern
    gaps_closed: int = 0

    def width_px(self) -> float:
        """Breite der Außenformen; auf sie bezieht sich die Angabe „so breit ist das Teil“."""
        xs = [x for outline in self.outlines if outline.depth % 2 == 0 for x, _y in outline.points]
        return max(xs) - min(xs) if xs else 0.0

    def height_px(self) -> float:
        ys = [y for outline in self.outlines if outline.depth % 2 == 0 for _x, y in outline.points]
        return max(ys) - min(ys) if ys else 0.0


def load_gray(path) -> np.ndarray:
    """Bild als Graustufen 0–255, Handyfotos richtig herum gedreht und transparente Stellen weiß."""
    try:
        image = ImageOps.exif_transpose(Image.open(path))
    except OSError as error:
        raise PlanError(f"Das Bild lässt sich nicht öffnen: {error}") from error
    if image.mode in ("RGBA", "LA", "P"):
        image = image.convert("RGBA")
        backdrop = Image.new("RGBA", image.size, "white")
        image = Image.alpha_composite(backdrop, image)
    return np.asarray(image.convert("L"), dtype=np.uint8)


def _shrunk(gray: np.ndarray) -> np.ndarray:
    side = max(gray.shape)
    if side <= _MAX_SIDE:
        return gray
    scale = _MAX_SIDE / side
    size = (max(1, round(gray.shape[1] * scale)), max(1, round(gray.shape[0] * scale)))
    return np.asarray(Image.fromarray(gray).resize(size, Image.Resampling.LANCZOS), dtype=np.uint8)


def _ink(gray: np.ndarray) -> np.ndarray:
    """Tinte: deutlich dunkler als die eigene Umgebung. So stört der Helligkeitsverlauf eines Handyfotos nicht."""
    window = max(15, max(gray.shape) // 12) | 1
    surroundings = ndimage.uniform_filter(gray.astype(np.float32), window)
    global_dark = float(gray.mean()) - float(gray.std()) * 0.5
    dark = gray < surroundings - max(12.0, float(gray.std()) * 0.25)
    # Große schwarze Flächen sind innen so dunkel wie ihre Umgebung; sie erkennt erst der Vergleich mit dem ganzen Bild
    return dark | (gray < min(global_dark, 110.0))


def _trace(mask: np.ndarray) -> list[tuple[float, float]]:
    """Randverfolgung (Moore) um eine zusammenhängende Fläche; liefert die Randpunkte der Reihe nach."""
    rows = np.argmax(mask.any(axis=1))
    start = (int(rows), int(np.argmax(mask[rows])))
    # Die acht Nachbarn im Uhrzeigersinn, beginnend links
    steps = ((0, -1), (-1, -1), (-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1))
    height, width = mask.shape
    points = [start]
    current, direction = start, 0
    for _guard in range(4 * mask.size):
        for turn in range(8):
            index = (direction + turn) % 8
            row, column = current[0] + steps[index][0], current[1] + steps[index][1]
            if 0 <= row < height and 0 <= column < width and mask[row, column]:
                current = (row, column)
                direction = (index + 5) % 8     # weiter suchen ab dem Feld hinter dem letzten leeren
                break
        else:
            break               # einzelner Punkt
        if current == start:
            break
        points.append(current)
    return [(float(column), float(row)) for row, column in points]


def _simplify(points: list[tuple[float, float]], tolerance: float) -> list[tuple[float, float]]:
    """Ramer-Douglas-Peucker für einen geschlossenen Zug: glättet die Pixeltreppe und behält die Ecken."""
    if len(points) < 4:
        return points
    array = np.array(points)
    # Geschlossener Zug: an den beiden am weitesten entfernten Punkten teilen, die bleiben sicher Ecken
    far = int(np.argmax(np.linalg.norm(array - array[0], axis=1)))
    keep = np.zeros(len(array) + 1, dtype=bool)
    ring = np.vstack([array, array[0]])
    keep[[0, far, len(array)]] = True
    stack = [(0, far), (far, len(array))]
    while stack:
        first, last = stack.pop()
        if last - first < 2:
            continue
        chord = ring[last] - ring[first]
        length = np.linalg.norm(chord)
        inner = ring[first + 1:last] - ring[first]
        distance = np.abs(chord[0] * inner[:, 1] - chord[1] * inner[:, 0]) / length if length > 1e-9 else np.linalg.norm(inner, axis=1)
        worst = int(np.argmax(distance))
        if distance[worst] > tolerance:
            middle = first + 1 + worst
            keep[middle] = True
            stack += [(first, middle), (middle, last)]
    return _exact_corners(array, np.nonzero(keep)[0][:-1], tolerance)


def _edge_line(points: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """Ausgleichsgerade (Punkt, Richtung) durch die Randpunkte einer Kante; die Enden zählen nicht, dort rundet die Linie um die Ecke.
    Fast waagerechte und senkrechte Kanten werden exakt ausgerichtet: Das Pixelraster soll keine schiefen Bauteile erzeugen."""
    if len(points) < 6:
        return None
    trim = max(1, len(points) // 8)
    inner = points[trim:-trim]
    centre = inner.mean(axis=0)
    _values, vectors = np.linalg.eigh(np.cov((inner - centre).T))
    direction = vectors[:, 1]
    if abs(direction[1]) < _STRAIGHT_SLOPE:
        direction = np.array([1.0, 0.0])
    elif abs(direction[0]) < _STRAIGHT_SLOPE:
        direction = np.array([0.0, 1.0])
    return centre, direction


def _exact_corners(raw: np.ndarray, corners: np.ndarray, tolerance: float) -> list[tuple[float, float]]:
    """Verbessert die gefundenen Ecken: Vereinfachen behält nur Randpunkte in der Nähe der wahren Ecke, wodurch Kanten schief und
    Maße um die erlaubte Abweichung falsch würden. Die Ecke ist der Schnittpunkt der beiden Kanten, soweit das nahe bei der alten liegt
    (bei Rundungen schneiden sich die Geraden weit draußen, dort bleibt der Randpunkt)."""
    count, total = len(corners), len(raw)
    if count < 3:
        return [tuple(raw[index]) for index in corners]
    lines = []
    for number in range(count):
        first, last = int(corners[number]), int(corners[(number + 1) % count])
        span = raw[first:last + 1] if last > first else np.vstack([raw[first:], raw[:last + 1]])
        lines.append(_edge_line(span))
    result = []
    for number in range(count):
        old = raw[int(corners[number])]
        before, after = lines[number - 1], lines[number]
        point = old
        if before is not None and after is not None:
            matrix = np.column_stack([before[1], -after[1]])
            if abs(np.linalg.det(matrix)) > 0.05:      # nicht fast parallel
                along = np.linalg.solve(matrix, after[0] - before[0])
                crossing = before[0] + along[0] * before[1]
                if np.linalg.norm(crossing - old) <= tolerance * 3:
                    point = crossing
        result.append((float(point[0]), float(point[1])))
    return result


def _as_circle(raw: list[tuple[float, float]], area: float) -> tuple[float, float, float] | None:
    """Kreis erkennen: Alle Randpunkte gleich weit von der Mitte, und die Fläche passt dazu. Ein Quadrat scheitert schon am Abstand."""
    if len(raw) < 16:
        return None
    array = np.array(raw)
    centre = array.mean(axis=0)
    radii = np.linalg.norm(array - centre, axis=1)
    mean = float(radii.mean())
    if mean < 3 or float(radii.std()) / mean > 0.03 or abs(math.pi * mean ** 2 / max(area, 1.0) - 1.0) > 0.12:
        return None
    return float(centre[0]), float(centre[1]), mean + 0.5     # Radius bis zur Außenkante des Randpixels


def _line_width(ink: np.ndarray) -> float:
    """Typische Linienbreite aus Fläche und Rand: Eine Linie der Breite b und Länge L hat die Fläche b·L und rund 2·L Randpunkte."""
    edge = ink & ~ndimage.binary_erosion(ink)
    return max(1.0, 2.0 * float(ink.sum()) / max(int(edge.sum()), 1))


def read(gray: np.ndarray, detail: float = 0.5) -> Reading:
    """Sucht im Bild alle Umrisse. `detail`: erlaubte Abweichung in Prozent der Bildbreite; klein = genauer, groß = glatter."""
    gray = _shrunk(gray)
    ink = _ink(gray)
    if not ink.any():
        raise PlanError("Auf dem Bild ist keine Zeichnung zu erkennen.")
    side = max(gray.shape)
    tolerance = max(1.0, side * detail / 100.0)
    width = _line_width(ink)
    # Dicke Tinte ist ausgefüllte Fläche (Silhouette, Logo). Dünne Linien umranden dagegen Bereiche
    filled = width > side * 0.04
    reading = Reading(filled=filled, size=(gray.shape[1], gray.shape[0]))
    if filled:
        masks = _filled_regions(ink)
    else:
        masks = _enclosed_regions(ink, side, width, reading)
    if not masks:
        raise PlanError("Keine geschlossene Form gefunden. Bitte die Linien schließen oder kräftiger zeichnen.")
    reading.outlines = _outlines(masks, tolerance)
    return reading


def _enclosed_regions(ink: np.ndarray, side: int, width: float, reading: Reading) -> list[np.ndarray]:
    """Helle Bereiche, die Linien vollständig umschließen, je als ausgefüllte Maske. Kleine Lücken in der Linie werden zuerst
    geschlossen. Die Maske wächst um die halbe Linienbreite: Maßgeblich ist die Mitte der Linie, nicht ihre Innenkante."""
    bridge = max(1, round(side * 0.004))
    closed = ndimage.binary_closing(np.pad(ink, bridge), iterations=bridge)[bridge:-bridge, bridge:-bridge] | ink
    labels, count = ndimage.label(~closed)
    border = set(np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))) - {0}
    reading.gaps_closed = int((closed & ~ink).sum())
    grow = max(0, round(width / 2))
    areas = ndimage.sum_labels(np.ones_like(labels), labels, index=range(1, count + 1)) if count else []
    wanted = [index + 1 for index, area in enumerate(areas) if index + 1 not in border and area >= 4]
    masks = []
    for label in wanted:
        mask = ndimage.binary_fill_holes(labels == label)
        # Quadratisches Wachstum: Das übliche Kreuz schnitte rechten Winkeln die Ecken ab
        masks.append(ndimage.binary_dilation(mask, structure=np.ones((3, 3), dtype=bool), iterations=grow) if grow else mask)
    return masks


def _filled_regions(ink: np.ndarray) -> list[np.ndarray]:
    """Ausgefüllte Flächen: jede Tintenfläche ist eine Außenform, helle Inseln darin sind Löcher."""
    labels, count = ndimage.label(ink)
    masks = []
    for label in range(1, count + 1):
        part = labels == label
        solid = ndimage.binary_fill_holes(part)
        masks.append(solid)
        holes, holes_count = ndimage.label(solid & ~part)
        masks += [holes == index for index in range(1, holes_count + 1)]
    return masks


def _outlines(masks: list[np.ndarray], tolerance: float) -> list[Outline]:
    """Masken -> Umrisse mit Verschachtelungstiefe; Schmutz und Beschriftung fallen weg."""
    sized = sorted(((float(mask.sum()), mask) for mask in masks), key=lambda pair: -pair[0])
    biggest = sized[0][0]
    outlines, kept = [], []
    for area, mask in sized:
        if area < biggest * _MIN_AREA_SHARE:
            continue
        row, column = ndimage.center_of_mass(mask)
        spot = (int(row), int(column))
        if not mask[spot]:      # bei Ringen und Bögen liegt die Mitte daneben: irgendein Punkt der Fläche genügt
            spots = np.argwhere(mask)
            spot = tuple(spots[len(spots) // 2])
        depth = sum(1 for other in kept if other[spot])
        # Winzige Umrisse außerhalb aller Formen sind Beschriftung, etwa die Innenräume von „0“, „6“ oder „8“
        if depth == 0 and area < biggest * _TEXT_AREA_SHARE:
            continue
        kept.append(mask)
        raw = _trace(mask)
        circle = _as_circle(raw, area)
        points = _simplify(raw, tolerance)
        while len(points) > _MAX_POINTS:
            tolerance *= 1.5
            points = _simplify(raw, tolerance)
        if len(points) >= 3 or circle:
            outlines.append(Outline(points, area, depth, circle))
    return outlines


def to_step(reading: Reading, mm_per_px: float, thickness: float) -> dict:
    """Planschritt aus den erkannten Umrissen: mittig um den Ursprung, y nach oben wie in der Skizze."""
    if mm_per_px <= 0 or thickness <= 0:
        raise PlanError("Größe und Dicke müssen größer als 0 sein.")
    outer = [outline for outline in reading.outlines if outline.depth % 2 == 0]
    if not outer:
        raise PlanError("Keine Außenform gefunden.")
    xs = [x for outline in outer for x, _y in outline.points]
    ys = [y for outline in outer for _x, y in outline.points]
    middle_x, middle_y = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2

    def place(x: float, y: float) -> list[float]:
        return [round((x - middle_x) * mm_per_px, 3), round((middle_y - y) * mm_per_px, 3)]

    profile = []
    for outline in reading.outlines:
        if outline.circle is not None:
            x, y = place(*outline.circle[:2])
            profile.append({"type": "circle", "x": x, "y": y, "radius": round(outline.circle[2] * mm_per_px, 3)})
        else:
            profile.append({"type": "polygon", "points": [place(x, y) for x, y in outline.points]})
    return {"op": "extrude", "profile": profile, "distance": thickness, "operation": "new"}


# --- Bildmodell: nur Maße lesen ---------------------------------------------------------------------------------------

VISION_PROMPT = """This is a technical drawing or sketch of a flat part. Read only numbers that are really written in the image.
Answer with one JSON object: {"breite": overall width in mm or null, "hoehe": overall height in the drawing in mm or null, "dicke": thickness in mm or null}.
Never guess. Convert cm to mm. If no number is written, use null for all."""


def image_message(gray: np.ndarray) -> dict:
    """Nachricht ans Bildmodell mit dem Bild als PNG. Kleiner als für die Umrisse: Mehr Bildpunkte verwertet das Modell nicht."""
    picture = Image.fromarray(gray)
    picture.thumbnail((1024, 1024))
    buffer = io.BytesIO()
    picture.save(buffer, "PNG")
    return {"role": "user", "content": VISION_PROMPT, "images": [base64.b64encode(buffer.getvalue()).decode("ascii")]}


def read_sizes(data: dict) -> dict[str, float]:
    """Plausible Maße aus der Modellantwort (positiv, unter 10 m); alles andere fällt weg."""
    found = {}
    for key in ("breite", "hoehe", "dicke"):
        value = data.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value < 10_000:
            found[key] = float(value)
    return found
