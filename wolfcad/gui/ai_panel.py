# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Seitenfeld „KI-Entwurf“: Beschreibung eintippen, ein lokales Modell entwirft, das Teil wächst in der Timeline.

Das Modell läuft im Hintergrund (es kann Minuten dauern), die Schritte entstehen im Hauptthread, weil der Geometriekern
und die Ansicht dorthin gehören. Scheitert ein Plan, bekommt das Modell die Fehlermeldung und darf nachbessern.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from ..ai import cadquery_subset, catalog, design, models, ollama, plan
from . import settings
from .background import Background


class AiPanel(QWidget):
    """Eingabe, Knöpfe und Verlauf des KI-Entwurfs. `build_plan(build)` führt `build(PlanBuilder)` im Hauptfenster aus:
    Es liefert die Zahl der Schritte oder wirft `plan.PlanError`, nachdem es den alten Stand wiederhergestellt hat."""

    open_settings = Signal()

    def __init__(self, build_plan, describe_model, insert_mesh=lambda _path: 0, parent=None):
        super().__init__(parent)
        self._build_plan = build_plan
        self._describe_model = describe_model
        self._job: Background | None = None
        self._messages: list[dict] = []
        self._attempt = 0
        self._blueprint = None
        self._figure = None
        self._insert_mesh = insert_mesh
        self._request = ""
        self._free_plan = False
        self._received = 0      # Zeichen der laufenden Antwort (Lebenszeichen, solange das Modell schreibt)

        self.request = QPlainTextEdit()
        self.request.setPlaceholderText("Was soll entstehen? Maße sind freiwillig, z. B.:\n"
                                        "Halter für einen Akkuschrauber, 45 mm Griff, zwei Löcher zum Anschrauben\n"
                                        "Was nicht im Katalog steht, konstruiert das Modell frei nach deiner Beschreibung.")
        self.request.setMaximumHeight(120)
        self.design_button = QPushButton("Entwerfen")
        self.design_button.setDefault(True)
        self.design_button.clicked.connect(self.start)
        self.cancel_button = QPushButton("Abbrechen")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel)
        self.settings_button = QPushButton("Modell …")
        self.settings_button.setToolTip("KI-Einstellungen: Modell wechseln oder herunterladen, Adresse, Temperatur")
        self.settings_button.clicked.connect(self.open_settings)
        self.free_box = QCheckBox("Immer frei nach Beschreibung konstruieren (Katalog überspringen)")
        self.free_box.setToolTip("Sonst kommt ein fertiges Katalogteil zum Zug, wenn es die Beschreibung ganz abdeckt: "
                                 "Das ist schneller und bei Zahnrädern oder Lüftern meist genauer.")
        self.free_box.setChecked(settings.ai_always_free())
        self.free_box.toggled.connect(lambda checked: settings.set_ai(immer_frei=checked))
        buttons = QHBoxLayout()
        buttons.addWidget(self.design_button, 1)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.settings_button)
        self.blueprint_button = QPushButton("Bauplan nachbauen … (Foto oder selbst zeichnen)")
        self.blueprint_button.setToolTip("Eine Zeichnung als Foto laden oder hier zeichnen; sie wird als Skizze mit Extrusion nachgebaut")
        self.blueprint_button.clicked.connect(self.open_blueprint)
        self.figure_button = QPushButton("Figur aus Bild … (als Netz)")
        self.figure_button.setToolTip("Aus einem Bild entsteht mit einem 3D-Generatormodell eine Figur, z. B. zum Drucken oder Weiterformen")
        self.figure_button.clicked.connect(self.open_figure)

        self.model_label = QLabel()
        self.model_label.setObjectName("hint")
        self.model_label.setWordWrap(True)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("Hier erscheint, was das Modell vorschlägt.")
        self.log.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        layout = QVBoxLayout(self)
        layout.addWidget(self.request)
        layout.addLayout(buttons)
        layout.addWidget(self.free_box)
        layout.addWidget(self.blueprint_button)
        layout.addWidget(self.figure_button)
        layout.addWidget(self.model_label)
        layout.addWidget(self.status)
        layout.addWidget(self.log, 1)
        self.refresh_model()

    def open_blueprint(self) -> None:
        """Fenster „Bauplan“; bleibt offen, damit man nach dem Nachbauen korrigieren und erneut bauen kann."""
        from .blueprint_ui import BlueprintDialog
        if self._blueprint is None:
            self._blueprint = BlueprintDialog(lambda steps: self._build_plan(lambda builder: builder.run(steps)), self)
            self._blueprint.built.connect(self.status.setText)
        self._blueprint.show()
        self._blueprint.raise_()

    def open_figure(self) -> None:
        """Fenster „Figur aus Bild“; läuft nebenher, die Figur erscheint nach ihrer Berechnung im Modell."""
        from .figure_ui import FigureDialog
        if self._figure is None:
            self._figure = FigureDialog(self._insert_mesh, self)
            self._figure.built.connect(self.status.setText)
        self._figure.show()
        self._figure.raise_()

    def refresh_model(self) -> None:
        """Zeigt das eingestellte Modell an (auch nach einer Änderung in den Einstellungen)."""
        name = settings.ai_model()
        self.model_label.setText(f"Modell: {name}" if name else "Noch kein Modell gewählt – bitte unter „Modell …“ wählen.")

    # --- Ablauf -------------------------------------------------------------------------------------------------------

    def start(self) -> None:
        """Beginnt einen Entwurf. Erst wird eingeordnet: Deckt ein Katalogteil die Beschreibung ganz ab, baut es. Sonst
        konstruiert das Modell frei (siehe ai/design.py)."""
        text = self.request.toPlainText().strip()
        if not text:
            self.status.setText("Bitte zuerst beschreiben, was entstehen soll.")
            return
        self._request = text
        self._free_plan = False
        if not settings.ai_model():
            # Ohne Modell geht es trotzdem, wenn das Teil im Text steht – dann eben mit den Vorgabemaßen
            if not self._build_from_catalog("", "Kein Modell gewählt, deshalb Vorgabemaße."):
                self.status.setText("Noch kein Modell gewählt – bitte unter „Modell …“ eines wählen oder herunterladen.")
            return
        self._set_busy(True)
        if self.free_box.isChecked():
            self._start_free_plan()
            return
        self._messages = [{"role": "system", "content": catalog.system_prompt()}, {"role": "user", "content": text}]
        self._attempt = 1
        self.log.clear()
        self._ask()

    def _start_free_plan(self) -> None:
        """Der Katalog deckt die Beschreibung nicht ab (oder er soll übersprungen werden): Das Modell konstruiert selbst."""
        self._free_plan = True
        cadquery = models.answers_in_cadquery(settings.ai_model(), settings.ai_format())
        prompt = cadquery_subset.CADQUERY_PROMPT if cadquery else design.system_prompt()
        self._messages = [{"role": "system", "content": prompt}, {"role": "user", "content": self._request}]
        self._attempt = 1
        self.log.clear()
        self._ask()

    def _build_from_catalog(self, reply: str, note: str = "") -> bool:
        """Baut das erkannte Katalogteil; False, wenn kein Teil erkannt wurde. Die Zusammenfassung zeigt, welche Maße aus
        der Beschreibung stammen und welche ergänzt wurden, damit ein Lesefehler des Modells sofort auffällt."""
        choice = catalog.read_choice(reply, self._request)
        if choice is None:
            return False
        self.log.setPlainText(catalog.summary(choice))
        problems = "".join(f"\n⚠ {problem}: Vorgabe genommen." for problem in choice.problems)
        try:
            count = self._build_plan(lambda builder: choice.part.build(builder, choice.values))
        except plan.PlanError as error:
            self.status.setText(f"{choice.part.title}: Diese Maße passen nicht zusammen. {error}\nDas Modell ist unverändert.")
            return True
        self.status.setText(f"{choice.part.title} gebaut: {count} Schritte in der Timeline. Maße lassen sich dort ändern; "
                            f"Strg+Z nimmt alles zurück. {note}{problems}")
        return True

    def _ask(self) -> None:
        """Eine Anfrage an das Modell im Hintergrund stellen."""
        model = settings.ai_model()
        self._received = 0
        self.status.setText(f"{model} denkt nach (Versuch {self._attempt}) – das erste Laden kann eine Minute dauern …")
        job = Background(self)
        self._job = job
        job.progress.connect(self._on_token)
        job.finished.connect(self._on_reply)
        job.failed.connect(self._on_failed)
        # Im Katalog-Fall bleibt es bei JSON, auch wenn das Modell sonst CadQuery schreiben würde
        cadquery = self._free_plan and models.answers_in_cadquery(model, settings.ai_format())
        url = settings.ai_url()
        messages = list(self._messages)
        think = settings.ai_think()
        # Der freie Entwurf braucht Platz für lange Anweisung, Antwort und die Korrekturrunden
        roomy = think or self._free_plan
        context = max(settings.ai_context(), models.THINKING_CONTEXT) if roomy else settings.ai_context()
        options = {"temperature": settings.ai_temperature(), "num_ctx": context,
                   "num_predict": models.MAX_REPLY_TOKENS}
        keep_alive = settings.ai_keep_alive()
        # Ein leeres Stück steht für „denkt noch“ (siehe _on_token)
        job.start(lambda: ollama.chat(url, model, messages, options, None if cadquery else "json",
                                      on_token=job.progress.emit, cancelled=job.cancelled, keep_alive=keep_alive,
                                      think=think, on_thinking=lambda: job.progress.emit("")))

    def _on_token(self, piece: str) -> None:
        if self.sender() is not self._job:
            return              # Nachzügler einer abgebrochenen Anfrage
        if not piece:
            self.status.setText(f"{settings.ai_model()} denkt gründlich nach – das kann einige Minuten dauern …")
            return
        self._received += len(piece)
        self.log.moveCursor(self.log.textCursor().MoveOperation.End)
        self.log.insertPlainText(piece)
        self.status.setText(f"{settings.ai_model()} schreibt … ({self._received} Zeichen)")

    def _on_reply(self, reply: str) -> None:
        if self.sender() is not self._job:
            return
        if not self._free_plan:
            choice = catalog.read_choice(reply, self._request)
            if choice is not None and not catalog.uncovered_wishes(reply, choice, self._request):
                self._build_from_catalog(reply)
                self._set_busy(False)
            else:
                self._start_free_plan()
            return
        if cadquery_subset.looks_like_cadquery(reply):
            self._build_cadquery(reply)
            return
        try:
            elements = design.parse(reply)
        except plan.PlanError as error:
            self._retry(reply, str(error), design.problems_as_feedback(str(error), []))
            return
        self._rehearse(reply, elements)

    def _rehearse(self, reply: str, elements: list[dict]) -> None:
        """Probebau im Hintergrund, auf einer eigenen Timeline: Das Fenster bleibt bedienbar, das Modell des Nutzers unberührt."""
        self.status.setText(f"Prüfe den Entwurf ({len(elements)} Elemente) …")
        request = self._request

        def work() -> tuple:
            try:
                return design.rehearse(elements, request), None
            except plan.PlanError as error:
                return None, str(error)

        job = Background(self)
        self._job = job
        job.finished.connect(lambda result: self._on_rehearsed(job, reply, elements, *result))
        job.failed.connect(self._on_failed)
        job.start(work)

    def _on_rehearsed(self, job, reply: str, elements: list[dict], outcome, problem: str | None) -> None:
        if job is not self._job:
            return              # Nachzügler eines abgebrochenen Laufs
        if problem is not None:
            self._retry(reply, problem, design.problems_as_feedback(problem, []))
            return
        # Fehlende Maße sind kein Baufehler: Sind die Versuche aufgebraucht, wird gebaut und die Abweichung offen genannt
        if outcome.missing and self._attempt < settings.ai_attempts():
            self._retry(reply, " ".join(outcome.missing), design.problems_as_feedback("", outcome.missing))
            return
        try:
            count = self._build_plan(lambda builder: design.build(builder, elements, outcome.skip))
        except plan.PlanError as error:
            self.status.setText(f"Der Entwurf ließ sich im Modell nicht bauen: {error}\nDas Modell ist unverändert.")
            self._set_busy(False)
            return
        concept = plan.extract_json_object(reply).get("concept")
        self.log.setPlainText("\n\n".join(str(text) for text in (concept, outcome.report) if text))
        warnings = [f"Nicht umgesetzt: {note}" for note in outcome.notes] + [f"Abweichung: {note}" for note in outcome.missing]
        self.status.setText(f"Frei konstruiert: {count} Schritte in der Timeline. Bitte prüfen, ob es so gemeint war; "
                            "Strg+Z nimmt alles zurück." + "".join(f"\n⚠ {line}" for line in warnings))
        self._set_busy(False)

    def _build_cadquery(self, reply: str) -> None:
        """Modelle, die CadQuery schreiben: Die Antwort wird übersetzt (nie ausgeführt) und als Bauplan angelegt."""
        try:
            steps = cadquery_subset.translate(reply)
            self.status.setText(f"Baue {len(steps)} Schritte …")
            count = self._build_plan(lambda builder: builder.run(steps))
        except plan.PlanError as error:
            self._retry(reply, str(error))
            return
        self.status.setText(f"Freier Entwurf fertig: {count} Schritte. Lage und Form bitte prüfen; Strg+Z nimmt alles zurück.")
        self._set_busy(False)

    def _retry(self, reply: str, problem: str, feedback: str | None = None) -> None:
        """Plan gescheitert: dem Modell den Grund nennen und neu fragen, solange Versuche übrig sind.
        `feedback` ist der fertige Text ans Modell; ohne ihn genügt der Grund mit einer kurzen Aufforderung."""
        self.log.appendPlainText(f"\n\n⚠ {problem}\n")
        if self._attempt >= settings.ai_attempts():
            self.status.setText(f"Das Modell hat nach {self._attempt} Versuchen keinen baubaren Plan geliefert: {problem}\n"
                                "Das Modell ist unverändert. Tipp: Beschreibung vereinfachen oder ein stärkeres Modell "
                                "wählen.")
            self._set_busy(False)
            return
        self._attempt += 1
        self._messages += [{"role": "assistant", "content": reply},
                           {"role": "user", "content": feedback or f"That failed: {problem}\n"
                                                                   "Reply with the corrected, complete answer."}]
        self.log.appendPlainText(f"--- Versuch {self._attempt} ---\n")
        self._ask()

    def _on_failed(self, message: str) -> None:
        if self.sender() is not self._job:
            return
        # Dienst aus oder Modell fehlt: Steht das Teil im Text, entsteht es trotzdem, nur mit Vorgabemaßen
        if self._free_plan or not self._build_from_catalog("", f"Ohne Modell, deshalb Vorgabemaße ({message})"):
            self.status.setText(message)
        self._set_busy(False)

    def cancel(self) -> None:
        if self._job is not None:
            self._job.cancel()
        self._job = None
        self.status.setText("Abgebrochen. Das Modell ist unverändert.")
        self._set_busy(False)

    def shut_down(self) -> None:
        """Beim Schließen des Fensters: laufende Anfrage beenden (der Dienst rechnet sonst ins Leere weiter)."""
        if self._job is not None:
            self._job.cancel()
            self._job = None
        for dialog in (self._figure, self._blueprint):
            if dialog is not None:
                dialog.close()

    def _set_busy(self, busy: bool) -> None:
        self.design_button.setEnabled(not busy)
        self.cancel_button.setEnabled(busy)
