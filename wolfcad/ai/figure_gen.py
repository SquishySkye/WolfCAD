# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Figur aus einem Bild: freistellen, das Generatormodell (TripoSR) als eigenen Prozess starten, das Netz fürs Drucken aufbereiten.

Der Generator liegt in einem eigenen Ordner außerhalb von WolfCAD, weil er viele GB groß ist:
    <Ordner>/venv        Python-Umgebung mit PyTorch
    <Ordner>/TripoSR     Quelltext des Modells
    <Ordner>/hf          heruntergeladene Modellgewichte
Ergebnis ist ein Dreiecksnetz: Es hat keine Timeline-Schritte und keine genauen Maße, ist aber frei formbar.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps
from scipy import ndimage, sparse
from scipy.sparse.csgraph import connected_components

from ..core import meshes as ms
from .ollama import Cancelled
from .plan import PlanError

DEFAULT_FOLDER = str(Path.home() / "Coding/Dateien/wolfcad/generator")
_WORKER = Path(__file__).with_name("tripo_worker.py")
_PAPER_TOLERANCE = 10       # so weit weicht JPEG-Rauschen von der Hintergrundfarbe ab
_PAPER_SPREAD = 18          # streut der Bildrand mehr, ist der Hintergrund nicht einfarbig
_ENCLOSED_TOLERANCE = 4     # eingeschlossene Flächen zählen nur bei fast genau der Hintergrundfarbe als Hintergrund
_POCKET_SHARE = 0.0005      # und erst ab diesem Bildanteil: Kleine Glanzlichter gehören zur Figur
_MIN_SHARE = 0.01           # so viel vom Bild muss die Figur mindestens bedecken


def generator_problem(folder: str) -> str:
    """Warum sich der Generator nicht starten lässt; leer, wenn alles da ist."""
    root = Path(folder)
    if not (root / "venv/bin/python").exists():
        return f"Im Ordner {root} fehlt die Python-Umgebung des Generators (venv)."
    if not (root / "TripoSR/tsr").is_dir():
        return f"Im Ordner {root} fehlt der TripoSR-Quelltext."
    return ""


def cut_out(path: str) -> Image.Image:
    """Bild als RGBA ohne Hintergrund. Vorhandene Transparenz bleibt. Sonst wird vom Rand aus entfernt, was die Randfarbe hat; helle Stellen in der
    Figur bleiben, weil sie nicht mit dem Rand verbunden sind. Unruhige Hintergründe werden abgelehnt: Das Modell baute sie sonst mit."""
    try:
        image = ImageOps.exif_transpose(Image.open(path))
    except OSError as error:
        raise PlanError(f"Das Bild lässt sich nicht öffnen: {error}") from error
    if image.mode in ("RGBA", "LA") and np.asarray(image.convert("RGBA"))[:, :, 3].min() < 128:
        return image.convert("RGBA")
    picture = np.asarray(image.convert("RGB"), dtype=np.float32)
    edge = np.concatenate([picture[0], picture[-1], picture[:, 0], picture[:, -1]])
    paper = np.median(edge, axis=0)
    if float(np.percentile(np.abs(edge - paper).max(axis=1), 90)) > _PAPER_SPREAD:
        raise PlanError("Der Hintergrund ist nicht einfarbig. Bitte ein Bild auf einfarbigem Grund oder ein freigestelltes PNG nehmen.")
    near = np.abs(picture - paper).max(axis=2) < _PAPER_TOLERANCE
    labels, _count = ndimage.label(near)
    border = np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))
    figure = ~np.isin(labels, border[border > 0])
    # Hintergrund, der durch die Figur eingeschlossen ist (zwischen Stab und Umhang): genau Papierfarbe und nicht winzig. Fast weiße Stellen wie
    # ein Bart bleiben, denn Fotos haben dort kaum reine Hintergrundfarbe
    exact = np.abs(picture - paper).max(axis=2) < _ENCLOSED_TOLERANCE
    pockets, pocket_count = ndimage.label(exact & figure)
    if pocket_count:
        sizes = ndimage.sum_labels(exact & figure, pockets, index=range(1, pocket_count + 1))
        big = np.nonzero(sizes >= figure.size * _POCKET_SHARE)[0] + 1
        figure &= ~np.isin(pockets, big)
    parts, count = ndimage.label(figure)
    if not count:
        raise PlanError("Auf dem Bild ist nichts außer dem Hintergrund zu erkennen.")
    # Nur die größte Fläche behalten: Einzelne Störpunkte im Hintergrund gehören nicht zur Figur
    sizes = ndimage.sum_labels(figure, parts, index=range(1, count + 1))
    figure = parts == int(np.argmax(sizes)) + 1
    if figure.mean() < _MIN_SHARE:
        raise PlanError("Die Figur ist im Bild zu klein. Bitte näher heran oder zuschneiden.")
    alpha = ndimage.gaussian_filter(figure.astype(np.float32), 0.7) * 255     # weiche Kante statt Pixeltreppe
    return Image.fromarray(np.dstack([picture, alpha]).astype(np.uint8), "RGBA")


def run_generator(folder: str, picture: str, target: str, resolution: int, on_status: Callable[[str], None] = lambda _text: None,
                  cancelled: Callable[[], bool] = lambda: False) -> None:
    """Startet den Generator und wartet auf ihn. Meldet Fortschritt und bricht bei `cancelled` ab, indem er den Prozess beendet."""
    root = Path(folder)
    problem = generator_problem(folder)
    if problem:
        raise PlanError(problem)
    env = {**os.environ, "PYTHONPATH": str(root / "TripoSR"), "HF_HOME": str(root / "hf")}
    process = subprocess.Popen([str(root / "venv/bin/python"), str(_WORKER), picture, target, str(resolution)], cwd=root, env=env, text=True,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, errors="replace")
    tail: list[str] = []
    try:
        for line in process.stdout:
            line = line.strip()
            if cancelled():
                raise Cancelled
            if line.startswith("STAND "):
                on_status(line[6:])
            elif line and "xnack" not in line:
                tail = [*tail[-11:], line]
        code = process.wait()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    if code != 0 or not Path(target).exists():
        raise PlanError("Der Generator ist gescheitert:\n" + "\n".join(tail[-6:]))


def prepare_mesh(triangles: np.ndarray, height: float, smoothing: int) -> np.ndarray:
    """Fürs Drucken aufbereiten: nur das größte Stück (kleine schwebende Reste fielen beim Druck herunter), glätten (das Modell hinterlässt ein
    Treppenmuster), auf die gewünschte Höhe bringen und auf die Druckfläche stellen."""
    if len(triangles) == 0:
        raise PlanError("Der Generator hat ein leeres Netz geliefert.")
    if height <= 0:
        raise PlanError("Die Höhe muss größer als 0 sein.")
    _unique, index = np.unique(np.round(triangles.reshape(-1, 3), 5), axis=0, return_inverse=True)
    faces = index.reshape(-1, 3)
    count = int(index.max()) + 1
    links = sparse.coo_matrix((np.ones(len(faces) * 2), (np.r_[faces[:, 0], faces[:, 1]], np.r_[faces[:, 1], faces[:, 2]])), shape=(count, count))
    _pieces, labels = connected_components(links, directed=False)
    owners = labels[faces[:, 0]]
    triangles = triangles[owners == np.argmax(np.bincount(owners))]
    if smoothing > 0:
        triangles = ms.smooth(triangles, int(smoothing), 0.5)
    points = triangles.reshape(-1, 3)
    low, high = points.min(axis=0), points.max(axis=0)
    if high[2] - low[2] <= 0:
        raise PlanError("Das Netz ist flach.")
    centre = np.array([(low[0] + high[0]) / 2, (low[1] + high[1]) / 2, low[2]])
    return (triangles - centre) * (height / (high[2] - low[2]))
