# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Einstellungen des Programms: Mausbelegung der Ansicht und Tastenkürzel der Werkzeuge.

Gespeichert wird über QSettings; ohne eigene Wahl gelten die Vorgaben, die sich an Fusion 360 anlehnen.
"""

from __future__ import annotations

import copy
import json

from PySide6.QtCore import QSettings
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QHeaderView,
    QKeySequenceEdit, QLabel, QLineEdit, QProgressBar, QPushButton, QScrollArea, QSpinBox, QTableWidget, QTableWidgetItem,
    QTabWidget, QVBoxLayout, QWidget,
)

from ..ai import models, ollama
from .background import Background

# Womit die Ansicht gedreht wird (zusätzlich zum Ziehen mit der linken Taste im Modell): Kennung -> Beschriftung
ORBIT_BINDINGS = {
    "shift_middle": "Umschalt + mittlere Maustaste (wie Fusion 360)",
    "ctrl_middle": "Strg + mittlere Maustaste",
    "right": "Rechte Maustaste ziehen (dann ohne Wischgeste im Menü)",
}
DEFAULT_ORBIT = "shift_middle"
# Was Ziehen mit der linken Taste im Modell tut: Kennung -> Beschriftung
LEFT_DRAG = {
    "select": "Rahmenauswahl (wie Fusion 360)",
    "orbit": "Ansicht drehen (frühere WolfCAD-Art)",
}
DEFAULT_LEFT_DRAG = "select"
# Vorgaben der Tastenkürzel: Werkzeug -> Taste, getrennt nach Modell und Skizze (dieselbe Taste darf in beiden vorkommen)
DEFAULT_MODEL_KEYS = {"Drücken/Ziehen": "Q", "Extrusion": "E", "Bohrung": "H", "Abrunden": "F", "Verschieben": "M",
                      "Gelenk": "J", "Messen": "I", "Skizze": ""}    # S frei (Nutzerwunsch 2026-11-12)
DEFAULT_SKETCH_KEYS = {"Linie": "L", "Rechteck": "R", "Kreis": "C", "Bogen": "A", "Bemaßung": "D", "Stutzen": "T",
                       "Versatz": "O", "Konstruktion": "X", "Projizieren": "P", "Spline": "", "Abrunden": "F"}


# Makros: eine Taste führt mehrere Befehle nacheinander aus (Werkzeuge der Leiste, Ansichten, Umschalter). Die
# Vorgaben lassen sich in den Einstellungen ändern, löschen und ergänzen.
MACRO_SEPARATOR = "; "
# Befehle außer den Werkzeugen der Leiste, die ein Makro ausführen kann (das Hauptfenster setzt sie um)
VIEW_COMMANDS = ("Ansicht: Vorne", "Ansicht: Oben", "Ansicht: Rechts", "Ansicht: Isometrisch", "Darstellung umschalten",
                 "Raster umschalten", "Auswahl aufheben", "Werkzeug bestätigen")
DEFAULT_MACROS = [
    {"name": "Skizze von oben", "key": "Ctrl+Shift+1", "steps": ["Ansicht: Oben", "Skizze"]},
    {"name": "Neu berechnen und einpassen", "key": "Ctrl+Shift+2", "steps": ["Alle berechnen", "Einpassen"]},
    {"name": "Drahtgitter umschalten", "key": "Ctrl+Shift+3", "steps": ["Darstellung umschalten"]},
    {"name": "Isometrisch einpassen", "key": "Ctrl+Shift+4", "steps": ["Ansicht: Isometrisch", "Einpassen"]},
    {"name": "Für 3D-Druck exportieren", "key": "Ctrl+Shift+5", "steps": ["Alle berechnen", "Export"]},
]


def macros() -> list[dict]:
    """Die eingestellten Makros (je Eintrag Name, Taste, Befehle); ohne eigene Wahl die Vorgaben."""
    saved = _store().value("makros/liste")
    if saved:
        try:
            found = json.loads(saved)
            if isinstance(found, list):
                return [{"name": str(m.get("name", "")), "key": str(m.get("key", "")),
                         "steps": [str(step) for step in m.get("steps", [])]} for m in found if isinstance(m, dict)]
        except (ValueError, TypeError):
            pass
    return copy.deepcopy(DEFAULT_MACROS)


def set_macros(entries: list[dict]) -> None:
    _store().setValue("makros/liste", json.dumps(entries, ensure_ascii=False))


def _store() -> QSettings:
    return QSettings("WolfCAD", "WolfCAD")


def orbit_binding() -> str:
    """Kennung der gewählten Mausbelegung zum Drehen der Ansicht."""
    value = _store().value("maus/drehen", DEFAULT_ORBIT)
    return value if value in ORBIT_BINDINGS else DEFAULT_ORBIT


def set_orbit_binding(value: str) -> None:
    _store().setValue("maus/drehen", value if value in ORBIT_BINDINGS else DEFAULT_ORBIT)


def left_drag() -> str:
    """Kennung der gewählten Wirkung beim Ziehen mit der linken Taste."""
    value = _store().value("maus/links", DEFAULT_LEFT_DRAG)
    return value if value in LEFT_DRAG else DEFAULT_LEFT_DRAG


def set_left_drag(value: str) -> None:
    _store().setValue("maus/links", value if value in LEFT_DRAG else DEFAULT_LEFT_DRAG)


def tool_hints() -> bool:
    """Erklärkarten beim Überfahren der Werkzeuge zeigen (Vorgabe: ja)."""
    return str(_store().value("oberflaeche/werkzeughilfe", "true")).lower() in ("true", "1")


def set_tool_hints(value: bool) -> None:
    _store().setValue("oberflaeche/werkzeughilfe", "true" if value else "false")


# --- KI-Entwurf (siehe wolfcad/ai) -------------------------------------------------------------------------------------

def figure_folder_default() -> str:
    """Ordner des 3D-Generators; der Import steht hier, weil figure_gen sonst schon beim Programmstart numpy und scipy lädt."""
    from ..ai.figure_gen import DEFAULT_FOLDER
    return DEFAULT_FOLDER


_AI_DEFAULTS = {"url": ollama.DEFAULT_URL, "modell": "", "format": models.FORMAT_AUTO, "temperatur": 0.2,
                "kontext": 8192, "versuche": 3, "behalten": "5m", "denken": False, "immer_frei": False, "generator": figure_folder_default()}
# Wie lange das Modell nach einer Antwort im Grafikspeicher bleibt (Wert für Ollama -> Text)
AI_KEEP_ALIVE = {"0": "Sofort freigeben", "5m": "5 Minuten", "30m": "30 Minuten"}


def _ai_value(key: str, kind: type):
    return _store().value(f"ki/{key}", _AI_DEFAULTS[key], type=kind)


def ai_url() -> str:
    return _ai_value("url", str)


def ai_model() -> str:
    return _ai_value("modell", str)


def ai_format() -> str:
    return _ai_value("format", str)


def ai_temperature() -> float:
    return _ai_value("temperatur", float)


def ai_context() -> int:
    return _ai_value("kontext", int)


def ai_attempts() -> int:
    return _ai_value("versuche", int)


def ai_keep_alive() -> str:
    return _ai_value("behalten", str)


def ai_think() -> bool:
    return _ai_value("denken", bool)


def ai_generator_folder() -> str:
    return _ai_value("generator", str)


def ai_always_free() -> bool:
    """Jede Beschreibung frei konstruieren, auch wenn ein Katalogteil passen würde."""
    return _ai_value("immer_frei", bool)


def set_ai(**values) -> None:
    """Speichert KI-Einstellungen unter ihren Schlüsseln aus `_AI_DEFAULTS`."""
    for key, value in values.items():
        _store().setValue(f"ki/{key}", value)


def _keys(group: str, defaults: dict[str, str], tools: list[str] | None = None) -> dict[str, str]:
    """Werkzeug -> Taste: die Vorgaben, überschrieben von den gespeicherten Einträgen (leer = kein Kürzel)."""
    store, result = _store(), dict(defaults)
    for tool in tools or defaults:
        saved = store.value(f"kuerzel/{group}/{tool}")
        if saved is not None:
            result[tool] = str(saved)
    return {tool: key for tool, key in result.items() if key}


def model_keys(tools: list[str] | None = None) -> dict[str, str]:
    return _keys("modell", DEFAULT_MODEL_KEYS, tools)


def sketch_keys(tools: list[str] | None = None) -> dict[str, str]:
    return _keys("skizze", DEFAULT_SKETCH_KEYS, tools)


def set_keys(group: str, keys: dict[str, str]) -> None:
    """Speichert die Kürzel einer Gruppe ("modell" oder "skizze"): Werkzeug -> Taste, leer löscht das Kürzel."""
    store = _store()
    for tool, key in keys.items():
        store.setValue(f"kuerzel/{group}/{tool}", key)


def reset() -> None:
    """Stellt Mausbelegung und alle Tastenkürzel auf die Vorgaben zurück."""
    store = _store()
    store.remove("maus")
    store.remove("kuerzel")
    store.remove("makros")
    store.remove("ki")


def _store_ai_values() -> dict:
    """Die gespeicherten KI-Einstellungen unter ihren Schlüsseln."""
    return {"url": ai_url(), "modell": ai_model(), "format": ai_format(), "temperatur": ai_temperature(),
            "kontext": ai_context(), "versuche": ai_attempts(), "behalten": ai_keep_alive(), "denken": ai_think(),
            "generator": ai_generator_folder()}


class SettingsDialog(QDialog):
    """Einstellungen: Mausbelegung und Tastenkürzel für die Werkzeuge im Modell und in der Skizze."""

    def __init__(self, model_tools: list[str], sketch_tools: list[str], parent=None, commands: list[str] | None = None):
        super().__init__(parent)
        # was ein Makro ausführen kann (ohne Angabe: Zusatzbefehle und die Werkzeuge der Leiste)
        self._commands = list(commands) if commands else [*VIEW_COMMANDS, *model_tools]
        self.setWindowTitle("Einstellungen")
        self.resize(560, 640)
        self._model_tools, self._sketch_tools = model_tools, sketch_tools
        tabs = QTabWidget()
        # --- Maus ---
        mouse = QWidget()
        mouse_form = QFormLayout(mouse)
        self._orbit = QComboBox()
        for key, label in ORBIT_BINDINGS.items():
            self._orbit.addItem(label, key)
        mouse_form.addRow("Ansicht drehen", self._orbit)
        self._left = QComboBox()
        for key, label in LEFT_DRAG.items():
            self._left.addItem(label, key)
        mouse_form.addRow("Linke Maustaste ziehen", self._left)
        # Erklärkarten der Werkzeugleiste (Runde 77)
        self._hints = QCheckBox("Beim Überfahren erklären, was ein Werkzeug tut und wie es geht")
        self._hints.setChecked(tool_hints())
        mouse_form.addRow("Werkzeughilfe", self._hints)
        hint = QLabel("Rahmenauswahl: von links nach rechts wird nur ganz Umschlossenes gewählt, von rechts nach links "
                      "alles Berührte. Die mittlere Taste verschiebt, das Rad zoomt.\n"
                      "Rechte Maustaste: kurzer Klick öffnet das runde Menü; gedrückt halten und in eine Richtung "
                      "wischen wählt das Feld sofort.")
        hint.setWordWrap(True)
        hint.setObjectName("hint")
        mouse_form.addRow(hint)
        tabs.addTab(mouse, "Maus")
        # --- Tastenkürzel ---
        self._editors: dict[tuple[str, str], QKeySequenceEdit] = {}
        for group, title, tools in (("modell", "Tasten im Modell", model_tools), ("skizze", "Tasten in der Skizze", sketch_tools)):
            page = QWidget()
            form = QFormLayout(page)
            for tool in tools:
                editor = QKeySequenceEdit()
                editor.setMaximumSequenceLength(1)
                editor.setClearButtonEnabled(True)
                self._editors[(group, tool)] = editor
                form.addRow(tool, editor)
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setWidget(page)
            tabs.addTab(area, title)
        tabs.addTab(self._macro_page(), "Makros")
        tabs.addTab(self._ai_page(), "KI-Entwurf")
        self._warning = QLabel()
        self._warning.setObjectName("hint")
        defaults = QPushButton("Vorgaben wiederherstellen")
        defaults.clicked.connect(self._load_defaults)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton(defaults, QDialogButtonBox.ButtonRole.ResetRole)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(tabs, 1)
        layout.addWidget(self._warning)
        layout.addWidget(buttons)
        self._fill(orbit_binding(), model_keys(model_tools), sketch_keys(sketch_tools))
        self._fill_macros(macros())

    # --- KI-Entwurf ------------------------------------------------------------

    def _ai_page(self) -> QWidget:
        """Reiter „KI-Entwurf“: Adresse, Modell (wählen, eintragen, herunterladen) und die Stellschrauben."""
        page = QWidget()
        form = QFormLayout(page)
        self._ai_download: Background | None = None
        self._ai_url = QLineEdit(ai_url())
        self._ai_url.setToolTip("Adresse des Ollama-Dienstes. Vorgabe ist dieser Rechner: Die Beschreibung verlässt ihn "
                                "dann nicht.")
        form.addRow("Ollama-Adresse", self._ai_url)
        self._ai_model = QComboBox()
        self._ai_model.setEditable(True)        # auch Modelle von außerhalb der Liste, z. B. hf.co/…
        self._ai_model.setMinimumContentsLength(28)
        self._ai_model.currentTextChanged.connect(self._ai_model_changed)
        refresh = QPushButton("Neu laden")
        refresh.setToolTip("Installierte Modelle neu von Ollama abfragen")
        refresh.clicked.connect(self._ai_load_models)
        row = QHBoxLayout()
        row.addWidget(self._ai_model, 1)
        row.addWidget(refresh)
        form.addRow("Modell", row)
        self._ai_note = QLabel()
        self._ai_note.setObjectName("hint")
        self._ai_note.setWordWrap(True)
        form.addRow(self._ai_note)
        self._ai_pull = QPushButton("Modell herunterladen")
        self._ai_pull.clicked.connect(self._ai_toggle_download)
        self._ai_progress = QProgressBar()
        self._ai_progress.setVisible(False)
        form.addRow(self._ai_pull, self._ai_progress)
        self._ai_format = QComboBox()
        for key, label in models.FORMATS.items():
            self._ai_format.addItem(label, key)
        self._ai_format.setToolTip("Automatisch: CadQuery-Code bei Modellen, die darauf trainiert sind, sonst der Bauplan")
        form.addRow("Antwortform", self._ai_format)
        self._ai_temperature = QDoubleSpinBox()
        self._ai_temperature.setRange(0.0, 2.0)
        self._ai_temperature.setSingleStep(0.1)
        self._ai_temperature.setToolTip("Klein: verlässlich und wiederholbar. Groß: einfallsreicher, aber fehleranfälliger.")
        form.addRow("Temperatur", self._ai_temperature)
        self._ai_context = QSpinBox()
        self._ai_context.setRange(2048, 131072)
        self._ai_context.setSingleStep(2048)
        self._ai_context.setToolTip("Größe des Arbeitsgedächtnisses in Tokens. Mehr braucht mehr Grafikspeicher.")
        form.addRow("Kontext", self._ai_context)
        self._ai_attempts = QSpinBox()
        self._ai_attempts.setRange(1, 10)
        self._ai_attempts.setToolTip("Wie oft das Modell einen gescheiterten Plan verbessern darf")
        form.addRow("Versuche", self._ai_attempts)
        self._ai_keep = QComboBox()
        for key, label in AI_KEEP_ALIVE.items():
            self._ai_keep.addItem(label, key)
        self._ai_keep.setToolTip("Im Speicher antwortet das Modell schneller, belegt aber Grafikspeicher (z. B. beim Spielen).")
        form.addRow("Im Speicher halten", self._ai_keep)
        self._ai_think = QCheckBox("Modell vor der Antwort gründlich nachdenken lassen")
        self._ai_think.setToolTip("Nur für Modelle mit Denkphase wie Qwen 3. Dauert Minuten statt Sekunden; "
                                  "bessere Ergebnisse sind nicht garantiert.")
        form.addRow("Denkphase", self._ai_think)
        self._ai_generator = QLineEdit()
        self._ai_generator.setToolTip("Ordner des 3D-Generators für „Figur aus Bild“ mit venv, TripoSR und hf")
        form.addRow("Figuren-Generator", self._ai_generator)
        self._fill_ai(_store_ai_values())
        self._ai_load_models()
        return page

    def _fill_ai(self, values: dict) -> None:
        self._ai_url.setText(values["url"])
        self._ai_model.setCurrentText(values["modell"])
        self._ai_format.setCurrentIndex(max(0, self._ai_format.findData(values["format"])))
        self._ai_temperature.setValue(values["temperatur"])
        self._ai_context.setValue(values["kontext"])
        self._ai_attempts.setValue(values["versuche"])
        self._ai_keep.setCurrentIndex(max(0, self._ai_keep.findData(values["behalten"])))
        self._ai_think.setChecked(values["denken"])
        self._ai_generator.setText(values["generator"])

    def _ai_load_models(self) -> None:
        """Füllt die Modellliste: installierte zuerst, dahinter die noch nicht installierten Empfehlungen."""
        wanted = self._ai_model.currentText()
        try:
            installed = ollama.list_models(self._ai_url.text().strip())
            self._ai_problem = ""
        except ollama.OllamaError as error:
            installed = []
            self._ai_problem = str(error)
        self._ai_installed = {model.name for model in installed}
        self._ai_model.blockSignals(True)
        self._ai_model.clear()
        self._ai_model.addItems(sorted(self._ai_installed))
        self._ai_model.addItems([entry.name for entry in models.RECOMMENDED if entry.name not in self._ai_installed])
        chosen = wanted or next((entry.name for entry in models.RECOMMENDED if entry.name in self._ai_installed),
                                models.RECOMMENDED[0].name)
        self._ai_model.setCurrentText(chosen)
        self._ai_model.blockSignals(False)
        self._ai_model_changed(chosen)

    def _ai_model_changed(self, name: str) -> None:
        """Hinweis zum gewählten Modell; der Knopf zum Herunterladen ist nur für fehlende Modelle da."""
        name = name.strip()
        entry = next((item for item in models.RECOMMENDED if item.name == name), None)
        parts = []
        if getattr(self, "_ai_problem", ""):
            parts.append(self._ai_problem)
        if entry is not None:
            parts.append(f"{entry.note} Lizenz: {entry.license}. Größe: {entry.size_gb:.1f} GB.")
        installed = name in getattr(self, "_ai_installed", ())
        parts.append("Installiert." if installed else "Nicht installiert: Es wird heruntergeladen, wenn du den Knopf drückst.")
        self._ai_note.setText(" ".join(parts))
        if self._ai_download is None:
            self._ai_pull.setEnabled(bool(name) and not installed)

    def _ai_toggle_download(self) -> None:
        """Startet den Download des gewählten Modells oder bricht einen laufenden ab."""
        if self._ai_download is not None:
            self._ai_stop_download()
            self._ai_note.setText("Download abgebrochen. Ollama setzt ihn beim nächsten Start an derselben Stelle fort.")
            return
        name, url = self._ai_model.currentText().strip(), self._ai_url.text().strip()
        job = Background(self)
        self._ai_download = job
        self._ai_pull.setText("Download abbrechen")
        self._ai_progress.setRange(0, 1000)
        self._ai_progress.setValue(0)
        self._ai_progress.setVisible(True)
        job.progress.connect(self._ai_download_progress)
        job.finished.connect(lambda _result: self._ai_download_done(""))
        job.failed.connect(self._ai_download_done)
        job.start(lambda: ollama.pull(url, name, lambda text, part: job.progress.emit((text, part)), job.cancelled))

    def _ai_download_progress(self, update: tuple) -> None:
        text, part = update
        if part >= 0:
            self._ai_progress.setValue(int(part * 1000))
        self._ai_note.setText(f"Herunterladen: {text}")

    def _ai_stop_download(self) -> None:
        job, self._ai_download = self._ai_download, None
        if job is not None:
            job.cancel()
        self._ai_pull.setText("Modell herunterladen")
        self._ai_progress.setVisible(False)

    def _ai_download_done(self, problem: str) -> None:
        self._ai_stop_download()
        self._ai_load_models()
        if problem:
            self._ai_note.setText(f"Download fehlgeschlagen: {problem}")

    def done(self, result: int) -> None:
        """Beim Schließen läuft kein Download unbeobachtet weiter."""
        self._ai_stop_download()
        super().done(result)

    def _save_ai(self) -> None:
        set_ai(url=self._ai_url.text().strip() or ollama.DEFAULT_URL, modell=self._ai_model.currentText().strip(),
               format=self._ai_format.currentData(), temperatur=self._ai_temperature.value(),
               kontext=self._ai_context.value(), versuche=self._ai_attempts.value(),
               behalten=self._ai_keep.currentData(), denken=self._ai_think.isChecked(), generator=self._ai_generator.text().strip())

    # --- Makros ---------------------------------------------------------------

    def _macro_page(self) -> QWidget:
        """Reiter „Makros“: Tabelle aus Name, Taste und Befehlen; darunter Befehl anhängen, Makro neu/löschen."""
        page = QWidget()
        layout = QVBoxLayout(page)
        hint = QLabel("Ein Makro führt seine Befehle nacheinander aus (getrennt durch „;“). Befehle sind die Werkzeuge "
                      "der Leiste sowie Ansichten und Umschalter aus der Liste unten.")
        hint.setWordWrap(True)
        hint.setObjectName("hint")
        layout.addWidget(hint)
        self._macro_table = QTableWidget(0, 3)
        self._macro_table.setHorizontalHeaderLabels(["Name", "Taste", "Befehle"])
        self._macro_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self._macro_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        layout.addWidget(self._macro_table, 1)
        row = QHBoxLayout()
        self._macro_command = QComboBox()
        self._macro_command.addItems(self._commands)
        append = QPushButton("Befehl anhängen")
        append.clicked.connect(self._append_command)
        row.addWidget(self._macro_command, 1)
        row.addWidget(append)
        layout.addLayout(row)
        row = QHBoxLayout()
        add = QPushButton("Neues Makro")
        add.clicked.connect(lambda: self._add_macro_row({"name": "Neues Makro", "key": "", "steps": []}))
        remove = QPushButton("Makro löschen")
        remove.clicked.connect(self._remove_macro_row)
        row.addWidget(add)
        row.addWidget(remove)
        row.addStretch(1)
        layout.addLayout(row)
        return page

    def _add_macro_row(self, macro: dict) -> None:
        number = self._macro_table.rowCount()
        self._macro_table.insertRow(number)
        self._macro_table.setItem(number, 0, QTableWidgetItem(macro["name"]))
        key = QKeySequenceEdit(QKeySequence(macro["key"]))
        key.setMaximumSequenceLength(1)
        key.setClearButtonEnabled(True)
        self._macro_table.setCellWidget(number, 1, key)
        steps = QLineEdit(MACRO_SEPARATOR.join(macro["steps"]))
        self._macro_table.setCellWidget(number, 2, steps)

    def _fill_macros(self, entries: list[dict]) -> None:
        self._macro_table.setRowCount(0)
        for macro in entries:
            self._add_macro_row(macro)

    def _append_command(self) -> None:
        """Hängt den gewählten Befehl an das markierte Makro an (ohne Markierung an das letzte)."""
        number = self._macro_table.currentRow()
        if number < 0:
            number = self._macro_table.rowCount() - 1
        if number < 0:
            return
        editor = self._macro_table.cellWidget(number, 2)
        text = editor.text().strip()
        editor.setText(f"{text}{MACRO_SEPARATOR if text else ''}{self._macro_command.currentText()}")

    def _remove_macro_row(self) -> None:
        number = self._macro_table.currentRow()
        if number >= 0:
            self._macro_table.removeRow(number)

    def macro_values(self) -> list[dict]:
        """Die Makros aus der Tabelle (leere Namen fallen weg)."""
        found = []
        for number in range(self._macro_table.rowCount()):
            name = (self._macro_table.item(number, 0).text() if self._macro_table.item(number, 0) else "").strip()
            key = self._macro_table.cellWidget(number, 1).keySequence().toString()
            steps = [step.strip() for step in self._macro_table.cellWidget(number, 2).text().split(";") if step.strip()]
            if name:
                found.append({"name": name, "key": key, "steps": steps})
        return found

    def _fill(self, orbit: str, model: dict[str, str], sketch: dict[str, str], left: str | None = None) -> None:
        self._orbit.setCurrentIndex(max(0, self._orbit.findData(orbit)))
        self._left.setCurrentIndex(max(0, self._left.findData(left or left_drag())))
        for (group, tool), editor in self._editors.items():
            editor.setKeySequence(QKeySequence((model if group == "modell" else sketch).get(tool, "")))

    def _load_defaults(self) -> None:
        self._fill(DEFAULT_ORBIT, DEFAULT_MODEL_KEYS, DEFAULT_SKETCH_KEYS, DEFAULT_LEFT_DRAG)
        self._fill_macros(copy.deepcopy(DEFAULT_MACROS))
        self._fill_ai({**_AI_DEFAULTS, "modell": self._ai_model.currentText()})     # das Modell bleibt, es ist Wahl

    def values(self) -> tuple[str, dict[str, str], dict[str, str]]:
        """Die eingestellte Mausbelegung und die Kürzel für Modell und Skizze (Werkzeug -> Taste, leer = keins)."""
        groups: dict[str, dict[str, str]] = {"modell": {}, "skizze": {}}
        for (group, tool), editor in self._editors.items():
            groups[group][tool] = editor.keySequence().toString()
        return self._orbit.currentData(), groups["modell"], groups["skizze"]

    def _accept(self) -> None:
        orbit, model, sketch = self.values()
        for title, keys in (("im Modell", model), ("in der Skizze", sketch)):
            used = [key for key in keys.values() if key]
            double = sorted({key for key in used if used.count(key) > 1})
            if double:
                self._warning.setText(f"Die Taste {', '.join(double)} ist {title} doppelt vergeben – bitte ändern.")
                return
        entries = self.macro_values()
        keys = [entry["key"] for entry in entries if entry["key"]]
        double = sorted({key for key in keys if keys.count(key) > 1})
        clash = sorted({key for key in keys if key in model.values() or key in sketch.values()})
        unknown = sorted({step for entry in entries for step in entry["steps"] if step not in self._commands})
        if double or clash or unknown:
            problems = []
            if double:
                problems.append(f"Taste {', '.join(double)} ist mehreren Makros zugeordnet")
            if clash:
                problems.append(f"Taste {', '.join(clash)} ist schon ein Werkzeugkürzel")
            if unknown:
                problems.append(f"unbekannte Befehle: {', '.join(unknown)}")
            self._warning.setText("Makros: " + "; ".join(problems) + " – bitte ändern.")
            return
        set_orbit_binding(orbit)
        set_left_drag(self._left.currentData())
        set_tool_hints(self._hints.isChecked())
        set_macros(entries)
        self._save_ai()
        set_keys("modell", model)
        set_keys("skizze", sketch)
        self.accept()
