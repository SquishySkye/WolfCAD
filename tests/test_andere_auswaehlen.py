"""Nutzerwunsch 2026-11-12: wie Fusion Kanten durch den Körper hindurch wählen – lange drücken öffnet „Andere
auswählen“ mit allem unter der Maus, auch verdeckten Kanten und Flächen."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402

from wolfcad.core import solids  # noqa: E402
from wolfcad.gui import picking  # noqa: E402


def test_alle_treffer_auf_dem_strahl():
    triangles = np.array([[[0, 0, 0], [1, 0, 0], [0, 1, 0]], [[0, 0, 5], [1, 0, 5], [0, 1, 5]]], dtype=float)
    hits = picking.ray_triangles_all(np.array([0.2, 0.2, 10.0]), np.array([0, 0, -1.0]), triangles)
    assert [index for index, _ in hits] == [1, 0]                       # vorn nach hinten, auch die verdeckte
    segments = np.array([[[0, -1, 5], [0, 1, 5]], [[0, -1, 0], [0, 1, 0]]], dtype=float)
    hits = picking.ray_segments_all(np.array([0.0, 0.0, 10.0]), np.array([0, 0, -1.0]), segments, 0.01)
    assert [index for index, _ in hits] == [0, 1]


def test_fenster_lang_druecken_waehlt_verdeckte_kante():
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMenu
    app = QApplication.instance() or QApplication([])
    from wolfcad.gui import main_window as mw
    window = mw.MainWindow()
    window.safeguards = False
    window.resize(1500, 950)
    window.show()
    QTest.qWaitForWindowExposed(window)
    try:
        window._create(solids.Box(center_x=0, length=40, width=40, height=20, operation="Neuer Körper"))
        window._finish_live(True)
        app.processEvents()
        # die hintere linke senkrechte Kante (x = -20, y = 20) liegt hinter dem Körper; ihre Mitte auf dem Bildschirm
        spot = window.viewport.project((-20.0, 20.0, 10.0)).toPoint()
        entries = window._hits_under(spot.x(), spot.y())
        hidden = [entry for entry in entries if entry[1][0] == "edge" and "verdeckt" in entry[2]]
        assert hidden, entries
        wanted = hidden[0][1]
        seen = {}

        def choose():
            menu = QApplication.activePopupWidget()
            assert isinstance(menu, QMenu)
            seen["labels"] = [action.text() for action in menu.actions()]
            action = next(a for a in menu.actions() if a.data() and a.data()[0] == wanted)
            menu.setActiveAction(action)
            action.trigger()
            menu.close()

        QTimer.singleShot(900, choose)
        QTest.mousePress(window.viewport, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, spot)
        QTest.qWait(1500)
        QTest.mouseRelease(window.viewport, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, spot)
        app.processEvents()
        assert any("verdeckt" in label for label in seen["labels"])
        assert window._selection == [wanted]
    finally:
        window.close()
        window.deleteLater()
