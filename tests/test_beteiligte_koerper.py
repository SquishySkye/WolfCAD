"""Nutzerwunsch 2026-11-12: Änderungen wirken nicht auf ausgeblendete Körper, und man kann wie in Fusion wählen,
welche Körper beteiligt sind („Beteiligte Körper“)."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from wolfcad.core import solids  # noqa: E402
from wolfcad.core.timeline import Timeline  # noqa: E402


def _two_boxes_and_cut() -> Timeline:
    timeline = Timeline()
    timeline.crash_guard = False
    timeline.add(solids.Box(center_x=0, length=40, width=40, height=20, operation="Neuer Körper"))
    timeline.add(solids.Box(center_x=10, length=40, width=40, height=20, operation="Neuer Körper"))
    timeline.add(solids.Cylinder(center_x=5, diameter=10, height=20, operation="Ausschneiden"))
    return timeline


def _volumes(timeline) -> dict:
    return {name: round(solids._volume(shape)) for name, shape in timeline.state.bodies.items()}


def test_ausgenommener_koerper_bleibt_heil_auch_nach_dem_laden():
    timeline = _two_boxes_and_cut()
    assert _volumes(timeline) == {"Körper1": 30429, "Körper2": 30429}
    timeline.set_excluded(2, ["Körper2"])
    assert _volumes(timeline) == {"Körper1": 30429, "Körper2": 32000}
    document = timeline.to_document()
    assert document["features"][2]["ausgenommen"] == ["Körper2"]
    assert _volumes(Timeline.from_document(document)) == {"Körper1": 30429, "Körper2": 32000}
    timeline.set_excluded(2, [])
    assert "ausgenommen" not in timeline.to_document()["features"][2]


def test_alle_ohne_ausgenommene():
    timeline = _two_boxes_and_cut()
    timeline.add(solids.MoveBody(body="Alle", move_z=50.0))
    timeline.set_excluded(3, ["Körper1"])
    from wolfcad.core.solids import _bounds
    assert abs(_bounds(timeline.state.bodies["Körper1"])[2]) < 1e-6          # bleibt unten
    assert abs(_bounds(timeline.state.bodies["Körper2"])[2] - 50.0) < 1e-6    # wandert


def test_fenster_ausgeblendet_nicht_beteiligt_und_wieder_anhaken():
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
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
        window._create(solids.Box(center_x=10, length=40, width=40, height=20, operation="Neuer Körper"))
        window._finish_live(True)
        window._hidden_bodies.add("Körper2")
        window._refresh()
        window._create(solids.Cylinder(center_x=5, diameter=10, height=20, operation="Ausschneiden"))
        app.processEvents()
        index = window._live["index"]
        assert getattr(window.timeline.features[index], "_excluded", None) == ["Körper2"]
        assert _volumes(window.timeline)["Körper2"] == 32000                  # ausgeblendet: nicht geschnitten
        listing = window._live["form"]._participants
        rows = {listing.item(row).text(): listing.item(row) for row in range(listing.count())}
        assert rows["Körper1"].checkState() == Qt.CheckState.Checked
        assert rows["Körper2"].checkState() == Qt.CheckState.Unchecked
        rows["Körper2"].setCheckState(Qt.CheckState.Checked)                   # doch beteiligen
        app.processEvents()
        assert _volumes(window.timeline)["Körper2"] == 30429
        rows["Körper1"].setCheckState(Qt.CheckState.Unchecked)                 # Körper1 heraus
        app.processEvents()
        assert _volumes(window.timeline)["Körper1"] == 32000
    finally:
        window._finish_live(False)
        window.close()
        window.deleteLater()
