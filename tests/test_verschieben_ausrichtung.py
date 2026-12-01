"""Nutzerwunsch 2026-11-12: Verschieben wie Fusion – das Kreuz direkt im Modell auf Ecke, Kante, Fläche oder
Kreismitte setzen (Griffpunkt in der Kreuzmitte ziehen, ohne Knopf) und das Kreuz richtet sich dort aus."""

import os
from dataclasses import replace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox  # noqa: E402
from OCP.gp import gp_Dir, gp_Pnt  # noqa: E402

from wolfcad.core import features as ft, solids  # noqa: E402
from wolfcad.core.features import BuildState  # noqa: E402


def _state():
    state = BuildState()
    state.bodies["K"] = BRepPrimAPI_MakeBox(10, 20, 30).Shape()
    return state


def _rounded(values):
    return [round(value, 6) + 0.0 for value in values]


def test_ausrichtung_an_flaeche_kante_und_ecke():
    box = _state().bodies["K"]
    top = next(face for face in ft.faces_of(box) if abs(ft.face_point(face)[2] - 30) < 1e-6)
    assert _rounded(solids.pivot_frame_at(box, (5, 5, 30), top)) == [1, 0, 0, 0, 0, 1]     # Z = Normale
    front = next(face for face in ft.faces_of(box) if abs(ft.face_point(face)[1]) < 1e-6)
    assert _rounded(solids.pivot_frame_at(box, (5, 0, 10), front)) == [1, 0, 0, 0, -1, 0]  # nach außen
    # Kante oben vorn entlang X: X entlang der Kante, Z nach der Fläche unter der Maus
    assert _rounded(solids.pivot_frame_at(box, (5, 0, 30), front)) == [1, 0, 0, 0, -1, 0]
    side_edge = solids.pivot_frame_at(box, (0, 0, 15), None)        # senkrechte Kante, ohne Fläche
    assert _rounded(side_edge[:3]) in ([0, 0, 1], [0, 0, -1])


def test_umsetzen_mit_ausrichtung_laesst_den_koerper_stehen():
    state = _state()
    step = solids.MoveBody(body="K", pivot=solids.MOVE_PIVOTS[0], move_x=3, move_y=-2, move_z=5, angle=25,
                           angle_x=10, angle_y=-40, scale=1.2)
    before = step.transform(state, ["K"])
    frame = solids._frame_from(None, gp_Dir(0.3, -0.5, 0.8))
    changes = step.moved_to_pivot(state, ["K"], (4, 5, 6), solids.MOVE_PIVOTS[2], frame)
    after = replace(step, **changes).transform(state, ["K"])
    for point in (gp_Pnt(0, 0, 0), gp_Pnt(10, 0, 0), gp_Pnt(3, 17, 29), gp_Pnt(-5, 2, 8)):
        assert point.Transformed(before).Distance(point.Transformed(after)) < 1e-9
    # zurück zu den Weltachsen (✕): wieder ohne Sprung
    back = replace(step, **changes)
    reset = back.moved_to_pivot(state, ["K"], (0, 0, 0), solids.MOVE_PIVOTS[0], [])
    assert reset["pivot_frame"] == []
    final = replace(back, **reset).transform(state, ["K"])
    assert gp_Pnt(3, 17, 29).Transformed(before).Distance(gp_Pnt(3, 17, 29).Transformed(final)) < 1e-9


def test_verschieben_entlang_der_gesetzten_achsen():
    state = _state()
    step = solids.MoveBody(body="K", pivot=solids.MOVE_PIVOTS[2], pivot_point=[5, 0, 10],
                           pivot_frame=[1, 0, 0, 0, -1, 0], move_z=4.0)        # Z zeigt aus der Vorderseite
    step.apply(state)
    assert abs(solids._bounds(state.bodies["K"])[1] + 4.0) < 1e-6       # 4 mm nach vorn (−Y)


def test_alte_schritte_ohne_ausrichtung_unveraendert():
    step = solids.MoveBody(body="K", move_x=1, move_y=2, move_z=3)
    vector = step.shift_vector()
    assert _rounded((vector.X(), vector.Y(), vector.Z())) == [1, 2, 3]
    assert "pivot_frame" not in [item.name for item in step.parameters()]


@pytest.mark.parametrize("target, frame", [((5.0, 5.0, 20.0), [1, 0, 0, 0, 0, 1]),
                                           ((0.0, -20.0, 10.0), [1, 0, 0, 0, -1, 0]),
                                           ((20.0, 0.0, 10.0), [0, 1, 0, 1, 0, 0])])
def test_kreuzmitte_im_fenster_auf_den_koerper_ziehen(target, frame):
    """Echter Fensterweg: Griffpunkt in der Kreuzmitte packen, auf die Fläche ziehen, loslassen."""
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
        window._create(solids.MoveBody(pivot=solids.MOVE_PIVOTS[0]))
        app.processEvents()
        index, _feature = window._live_move()
        view = window.viewport
        start, end = view.project(view._point_grip[0]), view.project(target)
        QTest.mousePress(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start.toPoint())
        for step in range(1, 11):
            QTest.mouseMove(view, (start + (end - start) * (step / 10)).toPoint())
            app.processEvents()
        QTest.mouseRelease(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end.toPoint())
        app.processEvents()
        moved = window.timeline.features[index]
        assert moved.pivot == solids.MOVE_PIVOTS[2]
        assert max(abs(a - b) for a, b in zip(moved.pivot_point, target)) < 0.5
        assert _rounded(moved.pivot_frame) == frame
        assert (moved.move_x, moved.move_y, moved.move_z) == (0.0, 0.0, 0.0)     # der Körper ist nicht gesprungen
    finally:
        window._finish_live(False)
        window.close()
        window.deleteLater()


def test_kreuz_richtet_sich_nach_dem_koerper():
    """Nutzerwunsch 2026-11-12 (zweiter): die Verschiebepfeile zeigen in Richtung des Körpers – bei einem schräg
    liegenden Quader entlang seiner Kanten. Achsparallele Körper behalten die Weltachsen."""
    import math
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Ax1, gp_Trsf
    box = BRepPrimAPI_MakeBox(40, 20, 5).Shape()
    assert solids.body_frame(box) == []
    turn = gp_Trsf()
    turn.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), math.radians(30))
    tilted = BRepBuilderAPI_Transform(box, turn, True).Shape()
    frame = solids.body_frame(tilted)
    assert _rounded(frame) == _rounded([math.cos(math.radians(30)), math.sin(math.radians(30)), 0, 0, 0, 1])


def test_fenster_vorgabe_gesetzter_punkt_und_ausrichtung():
    import math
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
        window._create(solids.Box(center_x=0, length=40, width=20, height=5, operation="Neuer Körper"))
        window._finish_live(True)
        window.timeline.add(solids.MoveBody(body="Körper1", pivot=solids.MOVE_PIVOTS[0], angle=30.0))
        window._refresh()
        window._create(solids.MoveBody(body="Körper1", pivot=solids.MOVE_PIVOTS[2]))   # wie die Werkzeugleiste
        app.processEvents()
        _index, step = window._live_move()
        assert step.pivot == solids.MOVE_PIVOTS[2] and window._pivot_picking       # Punkt sofort setzbar
        assert not window.viewport._handles         # Nutzer 2026-11-12: Kreuz erst nach dem Punktwählen
        step.pivot = solids.MOVE_PIVOTS[0]          # hier nur die Ausrichtung prüfen: Kreuz in der Körpermitte
        window._update_handle()
        arrow = next(h for h in window.viewport._handles if h.parameter == "move_x")
        assert abs(arrow.direction[0] - math.cos(math.radians(30))) < 1e-6         # entlang der Körperkante
        assert abs(arrow.direction[1] - math.sin(math.radians(30))) < 1e-6
        # das Werkzeug aus der Leiste legt „Gesetzter Punkt“ an
        source = open(mw.__file__, encoding="utf-8").read()
        assert 'self._create(solids.MoveBody(pivot=solids.MOVE_PIVOTS[2]))' in source
    finally:
        window._finish_live(False)
        window.close()
        window.deleteLater()


def test_fenster_klick_setzt_den_punkt_sofort():
    """Nutzer 2026-11-12: beim Verschieben soll man den Punkt gleich setzen können – ohne erst „Setzen“ zu drücken."""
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
        window._create(solids.MoveBody(pivot=solids.MOVE_PIVOTS[2]))
        app.processEvents()
        index, _step = window._live_move()
        spot = window.viewport.project((20.0, 0.0, 10.0)).toPoint()       # rechte Seitenfläche
        QTest.mouseClick(window.viewport, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, spot)
        app.processEvents()
        step = window.timeline.features[index]
        assert step.pivot_point and abs(step.pivot_point[0] - 20.0) < 0.5
        assert _rounded(step.pivot_frame) == [0, 1, 0, 1, 0, 0]          # Z aus der Fläche heraus
        assert not window._pivot_picking and window.viewport._handles     # erledigt, Kreuz erst jetzt da
        assert not any(h.parameter == "scale" for h in window.viewport._handles)   # kein schwebender Skalierpfeil
    finally:
        window._finish_live(False)
        window.close()
        window.deleteLater()
