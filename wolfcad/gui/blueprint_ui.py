# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Fenster „Bauplan“: Foto laden oder selbst zeichnen, das Erkannte prüfen, als Skizze mit Extrusion nachbauen."""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import QPoint, QPointF, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
                               QPushButton, QRadioButton, QSizePolicy, QSlider, QTabWidget, QVBoxLayout, QWidget)

from ..ai import blueprint as bp
from ..ai import ollama, plan
from . import settings
from .background import Background

_PEN_WIDTH = 3
TOOLS = ("Stift", "Linie", "Rechteck", "Kreis", "Radierer")


class DrawPad(QWidget):
    """Zeichenfläche mit Raster. Das Raster wird nur angezeigt und gehört nicht zum Bild, sonst hielte die Erkennung es für Linien."""

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(600, 450)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.tool = TOOLS[0]
        self.snap = True
        self.width_mm = 200.0
        self.image = self._blank(QPoint(900, 675))
        self._undo: list[QImage] = []
        self._start: QPoint | None = None
        self._now: QPoint | None = None

    @staticmethod
    def _blank(size: QPoint) -> QImage:
        image = QImage(size.x(), size.y(), QImage.Format.Format_Grayscale8)
        image.fill(QColor("white"))
        return image

    def mm_per_px(self) -> float:
        return self.width_mm / self.image.width()

    def is_empty(self) -> bool:
        return not self._undo

    def _view_rect(self) -> QRect:
        """Wo das Bild im Fenster liegt: unverzerrt und mittig. Würde es das Fenster ganz füllen, wären Rasterkästchen keine Quadrate,
        und aus 80 mm gezeichneter Höhe würden im Modell 70 mm."""
        scale = min(self.width() / self.image.width(), self.height() / self.image.height())
        width, height = round(self.image.width() * scale), round(self.image.height() * scale)
        return QRect((self.width() - width) // 2, (self.height() - height) // 2, width, height)

    def _grid_px(self) -> float:
        """Rasterweite: 10 mm, bei großer Zeichenfläche entsprechend gröber, damit man es noch sieht."""
        step = 10.0 if self.width_mm <= 400 else 50.0
        return step / self.mm_per_px()

    def _to_image(self, position: QPointF) -> QPoint:
        """Fensterpunkt -> Bildpunkt; Linienwerkzeuge fangen am Raster, der Stift zeichnet frei."""
        view = self._view_rect()
        x = (position.x() - view.left()) * self.image.width() / max(view.width(), 1)
        y = (position.y() - view.top()) * self.image.height() / max(view.height(), 1)
        if self.snap and self.tool in ("Linie", "Rechteck", "Kreis"):
            grid = self._grid_px()
            x, y = round(x / grid) * grid, round(y / grid) * grid
        return QPoint(round(x), round(y))

    def _painter(self, target) -> QPainter:
        painter = QPainter(target)
        color = QColor("white") if self.tool == "Radierer" else QColor("black")
        painter.setPen(QPen(color, _PEN_WIDTH * (5 if self.tool == "Radierer" else 1), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                            Qt.PenJoinStyle.RoundJoin))
        return painter

    def _draw_shape(self, painter: QPainter) -> None:
        box = QRect(self._start, self._now).normalized()
        if self.tool == "Linie":
            painter.drawLine(self._start, self._now)
        elif self.tool == "Rechteck":
            painter.drawRect(box)
        elif self.tool == "Kreis":
            # Kreis um den ersten Klick: Mittelpunkt und Rand sind bei Bauteilen die übliche Angabe
            delta = self._now - self._start
            radius = round((delta.x() ** 2 + delta.y() ** 2) ** 0.5)
            painter.drawEllipse(self._start, radius, radius)

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._undo.append(self.image.copy())
        del self._undo[:-30]
        self._start = self._now = self._to_image(event.position())

    def mouseMoveEvent(self, event) -> None:
        if self._start is None:
            return
        point = self._to_image(event.position())
        if self.tool in ("Stift", "Radierer"):
            painter = self._painter(self.image)
            painter.drawLine(self._now, point)
            painter.end()
        self._now = point
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if self._start is None or event.button() != Qt.MouseButton.LeftButton:
            return
        if self.tool not in ("Stift", "Radierer"):
            painter = self._painter(self.image)
            self._draw_shape(painter)
            painter.end()
        self._start = None
        self.update()
        self.changed.emit()

    def undo(self) -> None:
        if self._undo:
            self.image = self._undo.pop()
            self.update()
            self.changed.emit()

    def clear(self) -> None:
        self._undo.append(self.image.copy())
        self.image = self._blank(QPoint(self.image.width(), self.image.height()))
        self.update()
        self.changed.emit()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        view = self._view_rect()
        painter.drawImage(view, self.image)
        scale = view.width() / self.image.width()
        grid = self._grid_px() * scale
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Multiply)
        painter.setPen(QPen(QColor(205, 220, 240), 1))
        for index in range(1, int(view.width() / grid) + 1):
            x = view.left() + round(index * grid)
            painter.drawLine(x, view.top(), x, view.bottom())
        for index in range(1, int(view.height() / grid) + 1):
            y = view.top() + round(index * grid)
            painter.drawLine(view.left(), y, view.right(), y)
        if self._start is not None and self.tool not in ("Stift", "Radierer"):
            # Vorschau der Form, die beim Loslassen entsteht
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            painter.translate(view.topLeft())
            painter.scale(scale, scale)
            painter.setPen(QPen(QColor(40, 120, 220), _PEN_WIDTH))
            self._draw_shape(painter)

    def gray(self) -> np.ndarray:
        """Das Gezeichnete als Graustufenfeld für die Erkennung."""
        pointer = self.image.constBits()
        data = np.frombuffer(pointer, dtype=np.uint8).reshape(self.image.height(), self.image.bytesPerLine())
        return data[:, :self.image.width()].copy()


class BlueprintDialog(QDialog):
    """`build(steps)` legt die Schritte im Modell an und liefert ihre Anzahl (siehe AiPanel). Nicht modal, damit man das Ergebnis im Modell
    sieht und korrigieren kann."""

    built = Signal(str)

    def __init__(self, build, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Bauplan nachbauen")
        self.resize(1250, 800)
        self._build = build
        self._gray: np.ndarray | None = None
        self._reading: bp.Reading | None = None
        self._vision: Background | None = None

        self.tabs = QTabWidget()
        self.preview = QLabel("Noch kein Bild. „Bild öffnen …“ wählt ein Foto oder einen Scan.")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(600, 450)
        open_button = QPushButton("Bild öffnen …")
        open_button.clicked.connect(self._choose_file)
        image_page = QWidget()
        image_layout = QVBoxLayout(image_page)
        image_layout.addWidget(self.preview, 1)
        image_layout.addWidget(open_button)
        self.tabs.addTab(image_page, "Foto oder Scan")
        self.tabs.addTab(self._pad_page(), "Selbst zeichnen")
        self.tabs.currentChanged.connect(self._schedule)

        side = QVBoxLayout()
        form_box = QGroupBox("Maße")
        form = QFormLayout(form_box)
        self.real_width = self._spin(100.0, " mm")
        self.real_width.setToolTip("So breit ist das Teil in echt; daraus ergibt sich der Maßstab der ganzen Zeichnung")
        form.addRow("Breite des Teils", self.real_width)
        self.thickness = self._spin(5.0, " mm")
        form.addRow("Dicke", self.thickness)
        self.pad_width = self._spin(200.0, " mm")
        self.pad_width.valueChanged.connect(self._pad_size_changed)
        self.pad_width.setToolTip("So viele Millimeter entspricht die ganze Breite der Zeichenfläche. Ein Rasterkästchen sind 10 mm")
        form.addRow("Zeichenfläche", self.pad_width)
        self.detail = QSlider(Qt.Orientation.Horizontal)
        self.detail.setRange(1, 30)         # Zehntelprozent der Bildbreite
        self.detail.setValue(5)
        self.detail.setToolTip("Links: folgt der Linie genau, auch dem Zittern. Rechts: glatter, mit weniger Ecken")
        self.detail.valueChanged.connect(self._schedule)
        form.addRow("Glätten", self.detail)
        side.addWidget(form_box)
        self.read_sizes_button = QPushButton("Maße aus dem Bild lesen (KI)")
        self.read_sizes_button.setToolTip("Ein Bildmodell sucht eingetragene Zahlen. Nur ein Vorschlag, bitte prüfen")
        self.read_sizes_button.clicked.connect(self.read_sizes)
        side.addWidget(self.read_sizes_button)
        self.result = QLabel("Noch nichts erkannt.")
        self.result.setWordWrap(True)
        side.addWidget(self.result)
        side.addStretch(1)
        hint = QLabel("Erkannt wird die Draufsicht als flaches Teil: Linien müssen geschlossene Formen bilden, Formen in Formen werden Löcher. "
                      "Blau ist Außenform, Orange ist Loch.")
        hint.setWordWrap(True)
        hint.setObjectName("hint")
        side.addWidget(hint)
        self.build_button = QPushButton("Nachbauen")
        self.build_button.setDefault(True)
        self.build_button.setEnabled(False)
        self.build_button.clicked.connect(self.build_part)
        side.addWidget(self.build_button)
        side_widget = QWidget()
        side_widget.setLayout(side)
        side_widget.setFixedWidth(330)
        layout = QHBoxLayout(self)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(side_widget)

        self._reread = QTimer(self, singleShot=True, interval=120)
        self._reread.timeout.connect(self.analyse)
        self.real_width.valueChanged.connect(self._show_result)
        self.thickness.valueChanged.connect(self._show_result)

    def _spin(self, value: float, suffix: str) -> QDoubleSpinBox:
        field = QDoubleSpinBox()
        field.setRange(0.1, 5000.0)
        field.setDecimals(1)
        field.setValue(value)
        field.setSuffix(suffix)
        return field

    def _pad_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        row = QHBoxLayout()
        self.pad = DrawPad()
        self.pad.changed.connect(self._schedule)
        self.tool_group = QButtonGroup(self)
        for tool in TOOLS:
            button = QRadioButton(tool)
            button.setChecked(tool == TOOLS[0])
            button.toggled.connect(lambda on, name=tool: setattr(self.pad, "tool", name) if on else None)
            self.tool_group.addButton(button)
            row.addWidget(button)
        snap = QCheckBox("Am Raster fangen")
        snap.setChecked(True)
        snap.toggled.connect(lambda on: setattr(self.pad, "snap", on))
        row.addWidget(snap)
        row.addStretch(1)
        undo = QPushButton("Rückgängig")
        undo.clicked.connect(self.pad.undo)
        clear = QPushButton("Leeren")
        clear.clicked.connect(self.pad.clear)
        row.addWidget(undo)
        row.addWidget(clear)
        layout.addLayout(row)
        layout.addWidget(self.pad, 1)
        return page

    def _pad_size_changed(self, value: float) -> None:
        self.pad.width_mm = value
        self.pad.update()
        self._show_result()

    def _drawing(self) -> bool:
        return self.tabs.currentIndex() == 1

    def _schedule(self, *_args) -> None:
        self._reread.start()

    # --- Bild und Erkennung -------------------------------------------------------------------------------------------

    def _choose_file(self) -> None:
        path, _chosen = QFileDialog.getOpenFileName(self, "Bauplan öffnen", "", "Bilder (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff)")
        if path:
            self.load_file(path)

    def load_file(self, path: str) -> None:
        try:
            self._gray = bp.load_gray(path)
        except plan.PlanError as error:
            self.result.setText(str(error))
            return
        self.tabs.setCurrentIndex(0)
        self.analyse()

    def analyse(self) -> None:
        """Sucht die Umrisse neu; schnell genug, um nach jedem Strich zu laufen."""
        gray = self.pad.gray() if self._drawing() else self._gray
        self._reading = None
        message = ""
        if gray is not None and not (self._drawing() and self.pad.is_empty()):
            try:
                self._reading = bp.read(gray, self.detail.value() / 10.0)
            except plan.PlanError as error:
                message = str(error)
        if not self._drawing():
            self._show_preview(gray)
        self._show_result(message=message)

    def _show_preview(self, gray: np.ndarray | None) -> None:
        """Bild mit den erkannten Umrissen darüber: Hier sieht man, was gebaut wird, bevor es gebaut wird."""
        if gray is None:
            return
        shrunk = bp._shrunk(gray)
        image = QImage(shrunk.data, shrunk.shape[1], shrunk.shape[0], shrunk.shape[1], QImage.Format.Format_Grayscale8)
        pixmap = QPixmap.fromImage(image.convertToFormat(QImage.Format.Format_RGB32))
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        thickness = max(2, max(shrunk.shape) // 300)
        for outline in (self._reading.outlines if self._reading else []):
            color = QColor(30, 130, 240) if outline.depth % 2 == 0 else QColor(240, 140, 30)
            painter.setPen(QPen(color, thickness))
            if outline.circle is not None:
                x, y, radius = outline.circle
                painter.drawEllipse(QPointF(x, y), radius, radius)
            else:
                painter.drawPolygon(QPolygonF([QPointF(x, y) for x, y in outline.points]))
        painter.end()
        self.preview.setPixmap(pixmap.scaled(self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

    def _mm_per_px(self) -> float:
        """Maßstab: Auf der Zeichenfläche ist er durch das Raster bekannt, bei einem Foto folgt er aus der angegebenen Breite."""
        if self._drawing():
            # Beim Verkleinern ändert sich nichts: Die Zeichenfläche ist kleiner als die Obergrenze der Erkennung
            return self.pad.mm_per_px()
        return self.real_width.value() / max(self._reading.width_px(), 1.0)

    def _show_result(self, *_args, message: str = "") -> None:
        reading = self._reading
        self.build_button.setEnabled(reading is not None)
        self.real_width.setEnabled(not self._drawing())
        self.pad_width.setEnabled(self._drawing())
        if reading is None:
            self.result.setText(message or "Noch nichts erkannt.")
            return
        scale = self._mm_per_px()
        holes = sum(outline.depth % 2 == 1 for outline in reading.outlines)
        parts = sum(outline.depth % 2 == 0 for outline in reading.outlines)
        art = "ausgefüllte Fläche" if reading.filled else "gezeichnete Linien"
        self.result.setText(f"<b>{reading.width_px() * scale:.1f} × {reading.height_px() * scale:.1f} × {self.thickness.value():g} mm</b><br>"
                            f"{parts} Form(en), {holes} Loch/Löcher ({art})".replace(".", ","))

    # --- Bauen und Maße lesen -----------------------------------------------------------------------------------------

    def build_part(self) -> None:
        if self._reading is None:
            return
        try:
            step = bp.to_step(self._reading, self._mm_per_px(), self.thickness.value())
            count = self._build([step])
        except plan.PlanError as error:
            self.result.setText(f"Nachbauen ging nicht: {error}\nDas Modell ist unverändert.")
            return
        self.result.setText(f"Nachgebaut: {count} Schritte in der Timeline. Strg+Z nimmt alles zurück.")
        self.built.emit(f"Bauplan nachgebaut: {count} Schritte in der Timeline.")

    def read_sizes(self) -> None:
        """Lässt ein Bildmodell eingetragene Maße lesen. Nur ein Vorschlag für die Felder: Gebaut wird erst auf Knopfdruck."""
        gray = self._gray if not self._drawing() else self.pad.gray()
        if gray is None or self._vision is not None:
            return
        url = settings.ai_url()
        job = Background(self)
        self._vision = job
        self.read_sizes_button.setEnabled(False)
        self.result.setText("Das Bildmodell liest das Bild …")
        job.finished.connect(self._sizes_read)
        job.failed.connect(self._sizes_failed)

        def work() -> dict:
            models = [model.name for model in ollama.list_models(url) if model.vision]
            if not models:
                raise ollama.OllamaError("Kein installiertes Modell kann Bilder lesen. Bitte Maße von Hand eintragen oder z. B. gemma3:12b laden.")
            chosen = settings.ai_model() if settings.ai_model() in models else models[0]
            reply = ollama.chat(url, chosen, [bp.image_message(gray)], {"temperature": 0.0, "num_predict": 200}, "json", cancelled=job.cancelled)
            return plan.extract_json_object(reply)

        job.start(work)

    def _sizes_read(self, data: dict) -> None:
        self._vision = None
        self.read_sizes_button.setEnabled(True)
        sizes = bp.read_sizes(data)
        if not sizes:
            self._show_result(message="")
            self.result.setText(self.result.text() + "<br>Im Bild keine Maße gefunden, bitte von Hand eintragen.")
            return
        if "breite" in sizes:
            self.real_width.setValue(sizes["breite"])
        if "dicke" in sizes:
            self.thickness.setValue(sizes["dicke"])
        self._show_result()
        said = ", ".join(f"{key} {value:g}" for key, value in sizes.items())
        self.result.setText(self.result.text() + f"<br>Vom Modell gelesen: {said} mm. Bitte prüfen.")

    def _sizes_failed(self, message: str) -> None:
        self._vision = None
        self.read_sizes_button.setEnabled(True)
        self.result.setText(message)

    def done(self, result: int) -> None:
        if self._vision is not None:
            self._vision.cancel()
            self._vision = None
        super().done(result)
