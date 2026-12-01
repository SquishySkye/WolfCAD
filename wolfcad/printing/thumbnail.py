# SPDX-License-Identifier: GPL-3.0-or-later
"""Vorschaubilder für den G-Code (Runde 108): das Bild, das der Drucker zur Datei anzeigt.

Der Kern von Creality Print schreibt ohne Oberfläche keine Bilder in den G-Code; der Drucker zeigt dann nichts. Das
Format ist einer Datei abgeschaut, die Creality Print selbst an einen K2 Plus geschickt hat: zwei PNG (96×96 und 300×300,
RGBA mit durchsichtigem Grund), Base64 in Zeilen zu 78 Zeichen, je in einem THUMBNAIL_BLOCK:

    ; THUMBNAIL_BLOCK_START
    <leer>
    ;
    ; thumbnail begin 96x96 2860
    ; iVBORw0KGgo…
    ; thumbnail end
    ; THUMBNAIL_BLOCK_END
    <leer>

Gezeichnet wird mit QPainter statt OpenGL, damit es unabhängig von der Ansicht und ohne Grafikkontext läuft.
"""
from __future__ import annotations

import base64
from pathlib import Path

import numpy as np
from PySide6.QtCore import QBuffer, QIODevice, QPointF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF

SIZES = (96, 300)               # Bildgrößen wie im Original
_LINE = 78                      # Base64-Zeichen je Zeile
_OVERSAMPLE = 3                 # größer zeichnen und verkleinern: glatte Ränder ohne Fugen zwischen den Dreiecken
_MAX_POLYGONS = 200_000         # darüber sind die Dreiecke kleiner als ein Bildpunkt: als Punkte zeichnen
_MARGIN = 0.92                  # Anteil des Bilds, den das Modell ausfüllt
_HEADER_SCAN = 256 * 1024       # so weit wird im Dateikopf gesucht
# Blickrichtung und Licht wie im Original: schräg von vorn oben (Einheitsvektoren zum Betrachter)
_VIEW = np.array([0.42, -0.60, 0.68])
_LIGHT = np.array([0.25, -0.35, 0.90])
_BODY = np.array([205.0, 208.0, 214.0])


def _axes() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Rechte und obere Bildrichtung und die Richtung zum Betrachter (rechtshändig, z zeigt im Bild nach oben)."""
    towards = _VIEW / np.linalg.norm(_VIEW)
    right = np.cross((0.0, 0.0, 1.0), towards)
    right /= np.linalg.norm(right)
    return right, np.cross(towards, right), towards


def render(triangles: np.ndarray, size: int = 900) -> QImage:
    """Das Modell (n × 3 × 3) als Bild mit durchsichtigem Grund, ohne Perspektive und eingepasst."""
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    triangles = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
    if not len(triangles):
        return image
    right, up, towards = _axes()
    screen = np.stack([triangles @ right, -(triangles @ up)], axis=-1)     # y zeigt im Bild nach unten
    low, high = screen.reshape(-1, 2).min(0), screen.reshape(-1, 2).max(0)
    scale = size * _MARGIN / max(float((high - low).max()), 1e-9)
    screen = (screen - (low + high) / 2) * scale + size / 2
    normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    lengths = np.linalg.norm(normals, axis=1)
    visible = (lengths > 1e-12) & (normals @ towards > 0)       # nur dem Betrachter zugewandte Dreiecke
    screen, normals = screen[visible], normals[visible] / lengths[visible, None]
    # hinten zuerst zeichnen: Nähere übermalen, was sie verdecken
    order = np.argsort((triangles[visible] @ towards).mean(axis=1))
    screen, normals = screen[order], normals[order]
    light = _LIGHT / np.linalg.norm(_LIGHT)
    shade = 0.42 + 0.58 * np.clip(normals @ light, 0.0, 1.0)
    colours = np.clip(_BODY[None, :] * shade[:, None], 0, 255).astype(np.uint8)
    if len(screen) > _MAX_POLYGONS:
        _splat(image, screen.mean(axis=1), colours)
        return image
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    for corners, colour in zip(screen.tolist(), colours.tolist()):
        tint = QColor(*colour)
        painter.setBrush(tint)
        painter.setPen(QPen(tint, 1.0))     # dünner Rand: schließt Fugen, auch winzige Dreiecke werden sichtbar
        painter.drawPolygon(QPolygonF([QPointF(x, y) for x, y in corners]))
    painter.end()
    return image


def _splat(image: QImage, centres: np.ndarray, colours: np.ndarray) -> None:
    """Sehr feine Netze: je Dreieck ein Fleck von 3 × 3 Punkten; Spätere (Nähere) überschreiben in einem Rutsch."""
    size = image.width()
    pixels = np.zeros((size, size, 4), dtype=np.uint8)
    spots = np.round(centres).astype(np.int64)
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            x, y = np.clip(spots[:, 0] + dx, 0, size - 1), np.clip(spots[:, 1] + dy, 0, size - 1)
            pixels[y, x, 0], pixels[y, x, 1], pixels[y, x, 2] = colours[:, 2], colours[:, 1], colours[:, 0]   # BGRA
            pixels[y, x, 3] = 255
    painter = QPainter(image)
    painter.drawImage(0, 0, QImage(pixels.data, size, size, size * 4, QImage.Format.Format_ARGB32_Premultiplied))
    painter.end()


def _png(image: QImage) -> bytes:
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.convertToFormat(QImage.Format.Format_ARGB32).save(buffer, "PNG")
    return bytes(buffer.data())


def block(png: bytes, size: int) -> str:
    """Ein THUMBNAIL_BLOCK im Format des Originals."""
    text = base64.b64encode(png).decode("ascii")
    lines = [f"; {text[start:start + _LINE]}" for start in range(0, len(text), _LINE)]
    return "\n".join(["; THUMBNAIL_BLOCK_START", "", ";", f"; thumbnail begin {size}x{size} {len(text)}", *lines,
                      "; thumbnail end", "; THUMBNAIL_BLOCK_END", "", ""])


def blocks(triangles: np.ndarray) -> str:
    """Beide Bilder als Text für den Dateikopf."""
    large = render(triangles, max(SIZES) * _OVERSAMPLE)
    smooth = Qt.TransformationMode.SmoothTransformation
    return "".join(block(_png(large.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, smooth)), size)
                   for size in SIZES)


def embed(path: str | Path, triangles: np.ndarray) -> bool:
    """Schreibt die Bilder in den Kopf des G-Codes an die Stelle wie im Original: hinter die Zeile `multicolor_method`
    (ohne sie hinter HEADER_BLOCK_END und seine Leerzeile). False, wenn die Datei schon Bilder hat, keinen solchen
    Kopf besitzt oder das Modell leer ist (dann bleibt sie unverändert)."""
    path = Path(path)
    data = path.read_bytes()
    head = data[:_HEADER_SCAN]
    at = head.find(b"; HEADER_BLOCK_END")
    if at < 0 or b"; thumbnail begin" in head or not len(triangles):
        return False
    after_colour = head.find(b"; multicolor_method", at)
    line_end = head.find(b"\n", after_colour if after_colour >= 0 else at)
    if line_end < 0:
        return False
    insert = line_end + 1
    # Zeilenende der Datei übernehmen: G-Code aus Windows hat \r\n (2026-12-01, Windows-Bau: die Leerzeile nach dem
    # Kopf wurde sonst nicht erkannt und die Bilder landeten davor)
    newline = b"\r\n" if line_end > 0 and head[line_end - 1:line_end] == b"\r" else b"\n"
    if after_colour < 0 and data[insert:insert + len(newline)] == newline:
        insert += len(newline)      # hinter die Leerzeile nach dem Kopf
    picture = blocks(triangles).encode("ascii").replace(b"\n", newline)
    path.write_bytes(data[:insert] + picture + data[insert:])
    return True
