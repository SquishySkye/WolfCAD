# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Runde 120 (Nutzer 2026-12-01): SVG einfügen hing bzw. dauerte Minuten („Performance miserabel“).

Ursachen: `free_entities` leitete die ganze Skizze als ein Gleichungssystem ab (8000 Werte), Splines wurden mit
Python-Schleifen und immer wieder neu gerechnet, die Bereiche bei jedem Neuzeichnen neu gebildet.
"""

import math
import time

import numpy as np

from wolfcad.core import constraints as cs
from wolfcad.core import features as ft
from wolfcad.core import sketch as sk


def _leaves(count: int) -> list:
    """`count` geschlossene Blätter aus zwei Splines, nebeneinander (ähnlich einer eingefügten SVG)."""
    entities = []
    for number in range(count):
        x = 12.0 * (number % 20)
        y = 12.0 * (number // 20)
        entities.append(sk.spline((x, y), (x + 3, y + 4), (x + 6, y + 5), (x + 10, y)))
        entities.append(sk.spline((x + 10, y), (x + 6, y - 5), (x + 3, y - 4), (x, y)))
    return entities


def test_freie_elemente_einer_grossen_skizze_ohne_abhaengigkeiten_sofort():
    entities = _leaves(260)                 # 520 Elemente, rund 8000 Werte
    started = time.perf_counter()
    free = cs.free_entities(entities, [])
    assert time.perf_counter() - started < 1.0
    assert free == set(range(len(entities)))


def test_freie_elemente_je_teil_wie_vorher():
    """Mit Abhängigkeiten: ein festgelegtes Rechteck ist bestimmt, ein loses daneben bleibt beweglich."""
    fixed = [sk.line(0, 0, 10, 0), sk.line(10, 0, 10, 5), sk.line(10, 5, 0, 5), sk.line(0, 5, 0, 0)]
    loose = [sk.line(20, 0, 30, 0), sk.line(30, 0, 30, 5), sk.line(30, 5, 20, 5), sk.line(20, 5, 20, 0)]
    rules = [[cs.HORIZONTAL, 0, -1, 0.0], [cs.VERTICAL, 1, -1, 0.0], [cs.HORIZONTAL, 2, -1, 0.0],
             [cs.VERTICAL, 3, -1, 0.0], [cs.LENGTH, 0, -1, 10.0], [cs.LENGTH, 1, -1, 5.0]]
    free = cs.free_entities(fixed + loose + [sk.point(0, 0)], rules)
    assert free == {4, 5, 6, 7}             # Rechteck am Ursprung bestimmt, Punkt im Ursprung fest


def test_spline_punkte_gemerkt_und_unveraendert():
    entity = sk.spline((0, 0), (3, 4), (6, 5), (10, 0), (12, -3))
    first = sk.spline_points(entity)
    first.append((99.0, 99.0))              # der Aufrufer darf seine Liste ändern …
    assert sk.spline_points(entity)[-1] == (12.0, -3.0)     # … das Gemerkte bleibt
    # die numpy-Rechnung trifft die Kurve durch die Punkte genau
    points = np.array(sk.spline_points(entity))
    for fit in ((0, 0), (3, 4), (6, 5), (10, 0), (12, -3)):
        assert np.min(np.hypot(*(points - fit).T)) < 1e-9


def test_skizze_mit_vielen_bereichen_zuegig_und_mit_profil():
    entities = _leaves(120)
    started = time.perf_counter()
    state = ft.BuildState()
    sk.Sketch(name="S", entities=entities, plane="XY").apply(state)
    assert time.perf_counter() - started < 10.0
    assert "S" in state.profiles
    # gleiche Skizze nochmals (Öffnen, Prüfen, Fertigstellen): die Bereiche kommen aus dem Gemerkten
    started = time.perf_counter()
    again = ft.BuildState()
    sk.Sketch(name="T", entities=entities, plane="XY").apply(again)
    assert time.perf_counter() - started < 2.0
    assert math.isclose(_area(again.solid_profiles["T"]), _area(state.solid_profiles["S"]), rel_tol=1e-9)
    assert sk.probe_profile(entities)[0]


def _area(shape) -> float:
    from wolfcad.core import solids
    return solids._area(shape)
