# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Fenster „Figur aus Bild“: Bild wählen, Freistellung prüfen, Figur erzeugen und ins Modell einfügen."""

from __future__ import annotations

import tempfile
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QPushButton, QSpinBox,
                               QVBoxLayout)

from ..ai import figure_gen as fg
from ..ai import plan
from ..core import meshes as ms
from . import settings
from .background import Background


class FigureDialog(QDialog):
    """`insert(path)` fügt die fertige STL-Datei ins Modell ein und liefert die Anzahl der eingefügten Körper (Hauptfenster)."""

    built = Signal(str)

    def __init__(self, insert, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Figur aus Bild")
        self.resize(900, 760)
        self._insert = insert
        self._cutout = None
        self._job: Background | None = None
        self._work = tempfile.TemporaryDirectory(prefix="wolfcad-figur-")

        self.preview = QLabel("Bild mit einfarbigem Hintergrund oder freigestelltes PNG wählen.\nGanze Figur, am besten von schräg vorn.")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(480, 600)
        open_button = QPushButton("Bild öffnen …")
        open_button.clicked.connect(self._choose)
        self.height_mm = QDoubleSpinBox()
        self.height_mm.setRange(5.0, 2000.0)
        self.height_mm.setDecimals(1)
        self.height_mm.setValue(150.0)
        self.height_mm.setSuffix(" mm")
        self.smoothing = QSpinBox()
        self.smoothing.setRange(0, 30)
        self.smoothing.setValue(8)
        self.smoothing.setToolTip("Mildert das Treppenmuster des Modells. Viel Glätten nimmt auch Details")
        self.resolution = QComboBox()
        for label, value in (("Normal (256)", 256), ("Fein (320)", 320), ("Sehr fein (400)", 400)):
            self.resolution.addItem(label, value)
        self.resolution.setCurrentIndex(1)
        self.resolution.setToolTip("Mehr Dreiecke. Details, die das Modell nicht erkannt hat, entstehen dadurch nicht")
        self.make_button = QPushButton("Figur erzeugen")
        self.make_button.setDefault(True)
        self.make_button.setEnabled(False)
        self.make_button.clicked.connect(self.make)
        self.cancel_button = QPushButton("Abbrechen")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel)
        self.status = QLabel("Das Ergebnis ist ein Dreiecksnetz ohne genaue Maße. Die Rückseite rät das Modell, feine Details wie Gesichter gehen verloren; "
                             "mit dem Werkzeug „Formen“ lässt es sich nacharbeiten.")
        self.status.setWordWrap(True)
        form = QFormLayout()
        form.addRow("Höhe", self.height_mm)
        form.addRow("Glätten", self.smoothing)
        form.addRow("Feinheit", self.resolution)
        side = QVBoxLayout()
        side.addWidget(open_button)
        side.addLayout(form)
        side.addWidget(self.make_button)
        side.addWidget(self.cancel_button)
        side.addWidget(self.status)
        side.addStretch(1)
        layout = QHBoxLayout(self)
        layout.addWidget(self.preview, 1)
        layout.addLayout(side)

    def _choose(self) -> None:
        path, _chosen = QFileDialog.getOpenFileName(self, "Bild für die Figur", "", "Bilder (*.png *.jpg *.jpeg *.webp *.bmp)")
        if path:
            self.load(path)

    def load(self, path: str) -> None:
        """Stellt das Bild frei und zeigt das Ergebnis auf kräftiger Farbe: So fallen weggeschnittene Stellen sofort auf."""
        self._cutout = None
        self.make_button.setEnabled(False)
        try:
            self._cutout = fg.cut_out(path)
        except plan.PlanError as error:
            self.preview.setPixmap(QPixmap())
            self.preview.setText(str(error))
            return
        data = self._cutout.tobytes("raw", "RGBA")
        image = QImage(data, self._cutout.width, self._cutout.height, QImage.Format.Format_RGBA8888)
        pixmap = QPixmap(self._cutout.size[0], self._cutout.size[1])
        pixmap.fill(QColor(255, 0, 255))
        painter = QPainter(pixmap)
        painter.drawImage(0, 0, image)
        painter.end()
        self.preview.setPixmap(pixmap.scaled(self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        self.make_button.setEnabled(True)
        self.status.setText("So wird das Bild verwendet: Pink ist weggeschnitten. Fehlt etwas von der Figur, bitte ein anderes Bild nehmen.")

    def make(self) -> None:
        if self._cutout is None or self._job is not None:
            return
        folder = settings.ai_generator_folder()
        problem = fg.generator_problem(folder)
        if problem:
            self.status.setText(f"{problem}\nDer Ordner lässt sich unter Einstellungen → KI-Entwurf ändern.")
            return
        work = Path(self._work.name)
        picture, raw, finished = work / "bild.png", work / "roh.stl", work / "figur.stl"
        raw.unlink(missing_ok=True)
        self._cutout.save(picture)
        height, smoothing, resolution = self.height_mm.value(), self.smoothing.value(), self.resolution.currentData()
        job = Background(self)
        self._job = job
        self.make_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.status.setText("Starte den Generator …")
        job.progress.connect(self._on_status)
        job.finished.connect(self._on_finished)
        job.failed.connect(self._on_failed)

        def work_steps() -> str:
            fg.run_generator(folder, str(picture), str(raw), resolution, job.progress.emit, job.cancelled)
            job.progress.emit("Bereite das Netz auf …")
            ms.write_stl(fg.prepare_mesh(ms.read_stl(str(raw)), height, smoothing), str(finished))
            return str(finished)

        job.start(work_steps)

    def _on_status(self, text: str) -> None:
        if self.sender() is self._job:
            self.status.setText(text)

    def _on_finished(self, path: str) -> None:
        if self.sender() is not self._job:
            return
        self._job = None
        self.make_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        count = self._insert(path)
        text = "Figur eingefügt: ein Netzkörper. Nacharbeiten geht mit „Formen“; Strg+Z nimmt sie zurück." if count else "Die Figur ließ sich nicht einfügen."
        self.status.setText(text)
        self.built.emit(text)

    def _on_failed(self, message: str) -> None:
        if self.sender() is not self._job:
            return
        self._job = None
        self.make_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.status.setText(message)

    def cancel(self) -> None:
        if self._job is not None:
            self._job.cancel()
            self._job = None
        self.make_button.setEnabled(self._cutout is not None)
        self.cancel_button.setEnabled(False)
        self.status.setText("Abgebrochen.")

    def done(self, result: int) -> None:
        self.cancel()
        super().done(result)
