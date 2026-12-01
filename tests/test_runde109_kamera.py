"""Runde 109 – Druckerkamera: Das Angebot muss so aufbereitet sein, dass der Drucker es auswertet; Bilder werden in
Zielgröße dekodiert; das Hilfsprogramm läuft ohne die Pfade unserer eigenen Python-Laufzeit."""
import os

import pytest

from wolfcad.printing.camera_signal import clean_offer

OFFER = "\r\n".join([
    "v=0", "m=video 9 UDP/TLS/RTP/SAVPF 101", "a=mid:video0",
    "a=candidate:4 1 UDP 2015363583 192.168.1.50 52121 typ host",
    "a=candidate:5 1 TCP 1015021823 192.168.1.50 9 typ host tcptype active",
    "a=candidate:6 1 UDP 2015363583 fe80::1 52122 typ host",
    "a=end-of-candidates", ""])


def test_offer_candidate_gets_browser_suffix():
    """Ohne Zusatz hinter „typ host“ beantwortet der K2 Plus die Verschlüsselung nie (siehe clean_offer)."""
    lines = clean_offer(OFFER).split("\r\n")
    candidates = [line for line in lines if line.startswith("a=candidate")]
    assert candidates == ["a=candidate:4 1 UDP 2015363583 192.168.1.50 52121 typ host generation 0 network-id 1"]


def test_offer_keeps_everything_else_and_line_ends():
    cleaned = clean_offer(OFFER)
    assert cleaned.endswith("\r\n")
    for line in ("v=0", "a=mid:video0", "a=end-of-candidates"):
        assert line in cleaned.split("\r\n")


def test_helper_environment_drops_own_runtime(monkeypatch):
    from wolfcad.gui import printer_camera
    monkeypatch.setenv("PYTHONHOME", "/tmp/.mount_wolfcad/usr/python")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/.mount_wolfcad/usr/lib")
    monkeypatch.setenv("WOLFCAD_TESTWERT", "bleibt")
    found = printer_camera.helper_environment()
    assert "PYTHONHOME" not in found and "LD_LIBRARY_PATH" not in found
    assert found["WOLFCAD_TESTWERT"] == "bleibt"


def test_frame_is_decoded_in_target_size_with_aspect():
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize
    from PySide6.QtGui import QImage
    from wolfcad.gui.printer_camera import decode_frame
    source = QImage(1920, 1080, QImage.Format.Format_RGB32)
    source.fill(0x336699)
    payload = QByteArray()
    buffer = QBuffer(payload)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert source.save(buffer, "JPEG")
    picture = decode_frame(bytes(payload), QSize(400, 400))
    assert (picture.width(), picture.height()) == (400, 225)
    assert decode_frame(b"kein bild", QSize(400, 400)).isNull()
