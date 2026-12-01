# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Kamerabild des Druckers im Druck-Reiter (wie die Geräteseite von Creality Print).

Der K2 Plus sendet sein Bild nur per WebRTC als H.264. Eingebettete Qt-Browser spielen kein H.264 ab, und aiortc
kam mit der WebRTC-Gegenstelle des Druckers nicht zurecht (Verbindungsprüfung klappte, Verschlüsselung nicht –
2026-10-27 untersucht). Deshalb empfängt ein kleines Hilfsprogramm mit GStreamer (printing/camera_helper.py, System-
Python) das Bild und gibt JPEG-Einzelbilder aus; hier werden sie angezeigt. Es läuft als eigener Prozess: Bricht es
ab, startet es nach kurzer Pause neu, und WolfCAD selbst bleibt unberührt.

Das Bild läuft nur, solange es jemand sieht: Ist der Druck-Reiter verdeckt, pausiert es (kein Netz, keine Rechenzeit).
Das große Fenster (Doppelklick oder Knopf) bleibt dagegen auch beim Modellieren offen und hält das Bild am Laufen.
"""
from __future__ import annotations

import shutil
import struct
import subprocess
import os
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QProcess, QProcessEnvironment, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QImageReader, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

# Wartezeit vor einem neuen Versuch: anfangs 5 s, nach jedem Fehlschlag ohne Bild doppelt so lang, höchstens 60 s –
# sonst startet bei einem Drucker ohne erreichbare Kamera alle 5 s ein neues Hilfsprogramm (Python + GStreamer)
RETRY_FIRST, RETRY_LONGEST = 5000, 60000
HELPER = Path(__file__).resolve().parent.parent / "printing" / "camera_helper.py"
SYSTEM_PYTHON = shutil.which("python3", path="/usr/bin:/bin") or "python3"
# GStreamer-Elemente, die das Hilfsprogramm braucht, und das Arch-Paket, das sie mitbringt
NEEDED = {"webrtcbin": "gst-plugins-bad", "rtpbin": "gst-plugins-good", "rtph264depay": "gst-plugins-good",
          "avdec_h264": "gst-libav", "jpegenc": "gst-plugins-good", "nicesrc": "libnice"}
# Variablen der eigenen Laufzeit (z. B. im AppImage), die das System-Python und GStreamer fehlleiten würden
FOREIGN_VARIABLES = ("PYTHONHOME", "PYTHONPATH", "LD_LIBRARY_PATH", "GST_PLUGIN_PATH", "GST_PLUGIN_SYSTEM_PATH")
CERTIFICATE_CHANGED = "Zertifikat des Druckers hat sich geändert"    # Wortlaut aus camera_signal.post


def helper_environment() -> dict[str, str]:
    """Umgebung für das Hilfsprogramm: wie unsere, aber ohne die Pfade unserer eigenen Python-Laufzeit."""
    return {name: value for name, value in os.environ.items() if name not in FOREIGN_VARIABLES}


def decode_frame(data: bytes, target: QSize) -> QImage:
    """JPEG gleich in Zielgröße dekodieren: Der Dekoder überspringt dabei Bildinformation und braucht bei einem kleinen
    Ziel nur einen Bruchteil der Zeit – das läuft im Hauptthread, die 3D-Ansicht soll flüssig bleiben."""
    payload = QByteArray(data)
    buffer = QBuffer(payload)
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer, b"jpeg")
    size = reader.size()
    if size.isValid() and target.width() > 0 and target.height() > 0:
        reader.setScaledSize(size.scaled(target, Qt.AspectRatioMode.KeepAspectRatio))
    return reader.read()


class _BigPicture(QLabel):
    """Eigenes, frei skalierbares Kamerafenster. Doppelklick oder Esc schließt es."""

    closed = Signal()
    resized = Signal()

    def __init__(self, parent: QWidget):
        super().__init__(parent, Qt.WindowType.Window)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setMinimumSize(320, 180)
        self.setStyleSheet("background: #111; color: #9aa3b5;")
        self.resize(960, 540)

    def mouseDoubleClickEvent(self, _event) -> None:
        self.close()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.resized.emit()

    def closeEvent(self, event) -> None:
        super().closeEvent(event)
        self.closed.emit()


def missing_packages() -> list[str]:
    """Pakete, die für das Kamerabild noch fehlen (leer, wenn alles da ist)."""
    if not shutil.which("gst-inspect-1.0"):
        return ["gstreamer"]
    missing = set()
    for element, package in NEEDED.items():
        try:
            found = subprocess.run(["gst-inspect-1.0", "--exists", element], capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            return ["gstreamer"]
        if found.returncode != 0:
            missing.add(package)
    return sorted(missing)


class PrinterCamera(QWidget):
    """Zeigt das Kamerabild; gestartet wird erst, wenn ein Drucker gesetzt ist und das Feld sichtbar ist."""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.picture = QLabel("Kein Drucker gewählt.")
        self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.picture.setMinimumHeight(200)
        self.picture.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.picture.setStyleSheet("background: #111; color: #9aa3b5;")
        layout.addWidget(self.picture)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.enlarge = QPushButton("Groß anzeigen")
        self.enlarge.setToolTip("Eigenes Kamerafenster öffnen; es bleibt auch beim Modellieren offen.\n"
                                "Doppelklick auf das Bild geht genauso.")
        self.enlarge.clicked.connect(self.open_big)
        buttons.addWidget(self.enlarge)
        layout.addLayout(buttons)
        self.big: _BigPicture | None = None
        self._last_frame = b""      # neuestes JPEG: damit ein geändertes Fenster sofort neu zeichnen kann
        self._host = ""
        self._process: QProcess | None = None
        self._buffer = bytearray()
        self._frames = 0
        self._restart = QTimer(self)
        self._restart.setSingleShot(True)
        self._restart.setInterval(RETRY_FIRST)
        self._failures = 0          # Versuche ohne ein einziges Bild in Folge (für die wachsende Wartezeit)
        self._restart.timeout.connect(self._start)
        self._missing: list[str] | None = None

    def show_printer(self, host: str) -> None:
        if host == self._host:
            self._start()       # gleicher Drucker: nichts abbrechen, ein offenes großes Fenster bleibt offen
            return
        self.stop()
        self._failures = 0
        self._host = host
        if host:
            self._start()

    def _big_open(self) -> bool:
        return self.big is not None and self.big.isVisible()

    def _start(self) -> None:
        # nur wenn das Bild jemand sieht (ist es verdeckt, startet showEvent später von selbst)
        if not self._host or self._process is not None or not (self.isVisible() or self._big_open()):
            return
        if self._missing is None:
            self._missing = missing_packages()
        if self._missing:
            if sys.platform == "win32":
                self.picture.setText("Das Kamerabild gibt es bisher nur unter Linux.")
            else:
                self.picture.setText("Für das Kamerabild fehlen noch Pakete:\n"
                                     f"sudo pacman -S --needed {' '.join(self._missing)}")
            return
        pin = self._pinned_fingerprint()
        if pin is None:
            self.picture.setText("Kamera: Zertifikat des Druckers nicht bestätigt.")
            return
        self.picture.setText("Verbinde mit der Kamera …")
        self._buffer.clear()
        self._process = QProcess(self)
        self._process.readyReadStandardOutput.connect(self._read)
        self._process.finished.connect(self._ended)
        environment = QProcessEnvironment()
        for name, value in helper_environment().items():
            environment.insert(name, value)
        self._process.setProcessEnvironment(environment)
        self._process.start(SYSTEM_PYTHON, [str(HELPER), self._host, "10", "https", pin])

    def _pinned_fingerprint(self) -> str | None:
        """Bestätigter Fingerabdruck des Drucker-Zertifikats (HTTPS mit Crealitys eigener Zertifizierungsstelle).
        Beim ersten Mal wird er angezeigt und muss bestätigt werden; danach gilt nur genau dieses Zertifikat."""
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QMessageBox
        settings = QSettings("WolfCAD", "WolfCAD")
        key = f"druck/kamera_zertifikat/{self._host}"
        stored = settings.value(key, "") or ""
        if stored:
            return stored
        try:
            found = subprocess.run([SYSTEM_PYTHON, str(HELPER), self._host, "fingerabdruck"], capture_output=True,
                                   text=True, timeout=20, env=helper_environment()).stdout.strip().splitlines()[-1]
        except (OSError, subprocess.SubprocessError, IndexError):
            return None
        pretty = ":".join(found[i:i + 2].upper() for i in range(0, len(found), 2))
        answer = QMessageBox.question(self, "Kamera – Zertifikat",
                                      f"Der Drucker {self._host} nutzt ein eigenes Zertifikat von Creality.\n\n"
                                      f"SHA-256: {pretty}\n\nDiesem Zertifikat für die Kamera vertrauen? "
                                      "Ändert es sich später, wird erneut gefragt.")
        if answer != QMessageBox.StandardButton.Yes:
            return None
        settings.setValue(key, found)
        return found

    def _read(self) -> None:
        self._buffer += bytes(self._process.readAllStandardOutput())
        newest = None
        while len(self._buffer) >= 4:
            (length,) = struct.unpack(">I", self._buffer[:4])
            if len(self._buffer) < 4 + length:
                break
            newest = bytes(self._buffer[4:4 + length])
            del self._buffer[:4 + length]
        if newest is not None:
            self._last_frame = newest
            if self._draw():
                self._frames += 1
                self._failures = 0                      # Bild kam: beim nächsten Abbruch wieder rasch versuchen

    def _draw(self) -> bool:
        """Zeichnet das neueste Bild dort, wo es zu sehen ist (nur an einer Stelle, das spart das Dekodieren)."""
        if not self._last_frame:
            return False
        target = self.big if self._big_open() else self.picture
        image = decode_frame(self._last_frame, target.size())
        if image.isNull():
            return False
        target.setPixmap(QPixmap.fromImage(image))
        if target is self.big:
            self.picture.setText("Kamerabild im großen Fenster")
        return True

    def open_big(self) -> None:
        """Öffnet das große Fenster oder holt es nach vorn."""
        if self.big is None:
            self.big = _BigPicture(self)
            self.big.closed.connect(self._big_closed)
            self.big.resized.connect(self._draw)
        self.big.setWindowTitle(f"Druckerkamera – {self._host}" if self._host else "Druckerkamera")
        self.big.setText(self.picture.text() or "Verbinde mit der Kamera …")
        self.big.show()
        self.big.raise_()
        self.big.activateWindow()
        self._start()
        self._draw()

    def _big_closed(self) -> None:
        if not self.isVisible():
            self._pause()                               # Reiter verdeckt und großes Fenster zu: niemand schaut mehr
        elif not self._draw():
            self.picture.setText("Verbinde mit der Kamera …" if self._host else "Kein Drucker gewählt.")

    def mouseDoubleClickEvent(self, _event) -> None:
        self.open_big()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if not self._big_open():
            self._draw()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._start()                                   # Reiter wieder sichtbar: Bild läuft weiter

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        if not self._big_open():
            self._pause()

    def _ended(self, *_args) -> None:
        error = bytes(self._process.readAllStandardError()).decode("utf-8", "replace") if self._process else ""
        self._process = None
        self._last_frame = b""      # sonst übermalt das alte Bild beim nächsten Größenwechsel die Fehlermeldung
        lines = [line for line in error.splitlines() if line.startswith("Fehler")]
        if CERTIFICATE_CHANGED in error:
            # bestätigtes Zertifikat gilt nicht mehr: alte Freigabe löschen, damit beim nächsten Versuch neu gefragt wird
            from PySide6.QtCore import QSettings
            QSettings("WolfCAD", "WolfCAD").remove(f"druck/kamera_zertifikat/{self._host}")
        if self._host:
            self._failures += 1
            wait = min(RETRY_LONGEST, RETRY_FIRST * 2 ** (self._failures - 1))
            self._restart.setInterval(wait)
            self.picture.setText((lines[-1] if lines else "Kamera getrennt")
                                 + f" – neuer Versuch in {wait // 1000} s …")
            if self._big_open():
                self.big.setText(self.picture.text())
            self._restart.start()

    @property
    def frames(self) -> int:
        return self._frames

    def stop(self) -> None:
        """Beendet das Bild ganz (Kamera abgewählt, anderer Drucker oder Reiter geschlossen)."""
        self._host = ""
        self._last_frame = b""
        if self.big is not None:
            self.big.closed.disconnect(self._big_closed)
            self.big.close()
            self.big.deleteLater()
            self.big = None
        self._pause()

    def _pause(self) -> None:
        """Hält das Hilfsprogramm an; der Drucker bleibt gesetzt, beim nächsten Sichtbarwerden geht es weiter."""
        self._restart.stop()
        if self._process is not None:
            process, self._process = self._process, None
            # erst alle Signale lösen: Während des Wartens kämen sonst noch Daten beim schon abgemeldeten Prozess an
            process.finished.disconnect()
            process.readyReadStandardOutput.disconnect()
            process.kill()
            process.waitForFinished(2000)
            process.deleteLater()
