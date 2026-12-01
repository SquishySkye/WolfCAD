# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Blockierende Netzaufrufe (KI-Dienst, Drucker) im Hintergrund, Ergebnis per Qt-Signal im Hauptthread."""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Signal

from ..ai import ollama
from ..ai.plan import PlanError
from ..printing.moonraker import PrinterError


class Background(QObject):
    """Führt eine blockierende Aufgabe in einem Daemon-Thread aus und meldet sich per Qt-Signal im Hauptthread.

    Daemon-Thread statt QThread: Ein hängender Netzaufruf darf das Beenden des Programms nicht aufhalten."""

    progress = Signal(object)
    finished = Signal(object)
    failed = Signal(str)
    # „abgebrochen“ wird nicht gemeldet: Wer abbricht, hat seinen Zustand schon selbst zurückgesetzt

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def start(self, work) -> None:
        """`work()` läuft im Hintergrund; sein Ergebnis kommt über `finished`, Fehler über `failed`."""
        def run() -> None:
            try:
                result = work()
            except ollama.Cancelled:
                return
            except (ollama.OllamaError, PrinterError, PlanError) as error:
                self._send(self.failed, str(error))
                return
            except Exception as error:      # Was auch immer schiefgeht: Sonst stünde das Fenster still und wartete ewig
                self._send(self.failed, f"Unerwarteter Fehler ({type(error).__name__}): {error}")
                return
            if not self.cancelled():
                self._send(self.finished, result)

        threading.Thread(target=run, daemon=True, name="wolfcad-ki").start()

    def _send(self, signal, value) -> None:
        try:
            signal.emit(value)
        except RuntimeError:
            pass            # Fenster schon geschlossen: niemand wartet mehr auf die Antwort
