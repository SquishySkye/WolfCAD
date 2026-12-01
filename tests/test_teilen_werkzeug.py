"""Nutzerwunsch 2026-11-12: Teilen wie Fusion – keine verschiebbare Vorschau-Ebene, sondern Körperflächen oder
Skizzenprofile anklicken und als Trennwerkzeug verwenden."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from wolfcad.core import features as ft, solids  # noqa: E402
from wolfcad.core.timeline import Timeline  # noqa: E402


def _box_with_circle() -> Timeline:
    timeline = Timeline()
    timeline.crash_guard = False
    timeline.add(solids.Box(center_x=0, length=40, width=40, height=20, operation="Neuer Körper"))
    timeline.add(ft.CircleSketch(name="Kreis1", plane="XY", offset=30.0, radius=8.0))
    return timeline


def test_neues_teilen_wartet_auf_das_trennwerkzeug():
    timeline = _box_with_circle()
    timeline.add(solids.SplitBody(plane=""))
    assert "anklicken" in timeline.errors[2]
    assert list(timeline.state.bodies) == ["Körper1"]          # nichts geschnitten


def test_skizzenprofil_als_trennwerkzeug():
    timeline = _box_with_circle()
    # das Profil liegt 10 mm über dem Kasten: seine Wand läuft senkrecht zur Skizze durch den Körper
    timeline.add(solids.SplitBody(plane="", tool_sketch="Kreis1", tool_regions=[[0.0, 0.0, 30.0]]))
    assert not timeline.errors
    volumes = sorted(round(solids._volume(shape), 1) for shape in timeline.state.bodies.values())
    assert volumes == [round(3.14159265358979 * 64 * 20, 1), round(40 * 40 * 20 - 3.14159265358979 * 64 * 20, 1)]


def test_alte_schritte_teilen_weiter_an_der_ebene():
    timeline = _box_with_circle()
    timeline.add(solids.SplitBody(plane="XY", offset=10.0))      # Vorgabe älterer Entwürfe
    assert not timeline.errors and len(timeline.state.bodies) == 2


def _window():
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from wolfcad.gui import main_window as mw
    window = mw.MainWindow()
    window.safeguards = False
    window.resize(1500, 950)
    window.show()
    QTest.qWaitForWindowExposed(window)
    window._create(solids.Box(center_x=0, length=40, width=40, height=20, operation="Neuer Körper"))
    window._finish_live(True)
    return app, window


def _click(app, window, point):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    spot = window.viewport.project(point).toPoint()
    QTest.mouseClick(window.viewport, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, spot)
    app.processEvents()


def test_fenster_teilen_wie_vorher_an_der_gewaehlten_flaeche():
    """Nutzer 2026-11-12: Teilen wieder wie vorher – gewählte ebene Fläche → Schnittebene in dieser Fläche, Pfeil
    entlang ihrer Normale; ohne Auswahl die Ebenenwahl, in der die angeklickte Körperfläche vor den Hauptebenen gilt
    (vorher gewann die XY-/XZ-Ebene davor und der Schnitt lag waagrecht)."""
    app, window = _window()
    try:
        _click(app, window, (0.0, -20.0, 10.0))                 # Vorderseite wählen
        window._create_split()
        app.processEvents()
        step = window.timeline.features[window._live["index"]]
        assert [round(c, 6) + 0.0 for c in step.frame[3:6]] == [0.0, -1.0, 0.0] and step.offset == -5.0
        arrow = window.viewport._handles[0]
        assert [round(c, 6) + 0.0 for c in arrow.direction] == [0.0, -1.0, 0.0]
        window._finish_live(False)
        window._selection = []
        window._create_split()                                  # ohne Auswahl: Ebenenwahl
        app.processEvents()
        _click(app, window, (20.0, 0.0, 10.0))                  # rechte Seitenfläche anklicken
        step = window.timeline.features[-1]
        assert step.KIND == "Teilen" and [round(c, 6) + 0.0 for c in step.frame[3:6]] == [1.0, 0.0, 0.0]
    finally:
        window._finish_live(False)
        window.close()
        window.deleteLater()


def test_fenster_flaeche_teilen_wirkt_auch_in_der_mitte():
    """Nutzer 2026-11-12: „Fläche teilen macht gar nichts“ – die Ebene durch die Flächenmitte lag bei Versatz 0 und
    galt als unveränderter Startwert; bei vorher gewählter Fläche blieb sie auf XY. Beides teilt jetzt."""
    from wolfcad.core import extras as ex
    app, window = _window()
    try:
        window._starting_tool = True
        window._create(ex.SplitFace())
        window._starting_tool = False
        app.processEvents()
        _click(app, window, (0.0, 0.0, 20.0))                   # Oberseite, Mitte bei x = y = 0
        assert len(ft.faces_of(window.timeline.state.bodies["Körper1"])) == 7
        window._finish_live(False)
        _click(app, window, (0.0, -20.0, 10.0))                 # erst die Vorderseite wählen …
        window._starting_tool = True
        window._create(ex.SplitFace())                          # … dann das Werkzeug
        window._starting_tool = False
        app.processEvents()
        assert len(ft.faces_of(window.timeline.state.bodies["Körper1"])) == 7
    finally:
        window._finish_live(False)
        window.close()
        window.deleteLater()


def test_flaeche_teilen_ebene_auch_bei_gewoelbter_flaeche():
    """Nutzer 2026-11-12: Bohrungswand angeklickt – „Fläche teilen“ tat nichts (Ebene blieb auf XY bei 0)."""
    from wolfcad.core import extras as ex
    from wolfcad.gui import main_window as mw
    timeline = Timeline()
    timeline.crash_guard = False
    timeline.add(solids.Box(center_x=0, length=40, width=40, height=20, operation="Neuer Körper"))
    timeline.add(solids.Cylinder(center_x=0, center_y=0, diameter=10, height=20, operation="Ausschneiden"))
    body = timeline.state.bodies["Körper1"]
    before = len(ft.faces_of(body))
    marker = [5.0, 0.0, 12.0]                                   # auf der Bohrungswand
    face = ft.nearest_face(body, marker)
    plane, offset = mw._split_face_plane(face, marker)
    timeline.add(ex.SplitFace(body="Körper1", face_points=[marker], plane=plane, offset=offset))
    assert not timeline.errors
    assert len(ft.faces_of(timeline.state.bodies["Körper1"])) > before


def test_flaeche_teilen_mit_skizze_oder_fremder_flaeche():
    """Nutzerwunsch 2026-11-12 wie Fusion: Trennwerkzeug für „Fläche teilen“ ist eine Skizze oder eine Fläche eines
    anderen Körpers (verlängert) – statt nur einer Hauptebene."""
    from wolfcad.core import extras as ex
    timeline = _box_with_circle()                                   # Kreis r = 8 bei z = 30, über dem Kasten
    timeline.add(solids.Box(center_x=25, length=20, width=20, height=40, operation="Neuer Körper"))
    count = lambda: len(ft.faces_of(timeline.state.bodies["Körper1"]))
    timeline.add(ex.SplitFace(body="Körper1", face_points=[[0.0, 0.0, 20.0]], tool_sketch="Kreis1"))
    assert not timeline.errors and count() == 7                     # Oberseite: Scheibe + Ring
    timeline.update(3, tool_sketch="", tool_body="Körper2", tool_points=[[15.0, 0.0, 20.0]])
    assert not timeline.errors and count() == 7                     # an der Seitenwand des zweiten Kastens


def test_fenster_flaeche_teilen_skizze_anklicken():
    from wolfcad.core import extras as ex
    app, window = _window()
    try:
        window.timeline.add(ft.CircleSketch(name="Kreis1", plane="XY", offset=20.0, radius=8.0))
        window._refresh()
        window._starting_tool = True
        window._create(ex.SplitFace())
        window._starting_tool = False
        app.processEvents()
        index = window._live["index"]
        _click(app, window, (12.0, 12.0, 20.0))                 # Oberseite außerhalb des Kreises: zu teilende Fläche
        # auf der Kreislinie (nicht bei y = 0: dort liegt schon die vorläufige Teilungslinie quer durch die Fläche)
        _click(app, window, (0.0, 8.0, 20.0))
        step = window.timeline.features[index]
        assert step.face_points and step.tool_sketch == "Kreis1", (step.face_points, step.tool_sketch)
        assert len(ft.faces_of(window.timeline.state.bodies["Körper1"])) == 7
    finally:
        window._finish_live(False)
        window.close()
        window.deleteLater()
