"""Runde 100 – alle Werkzeuge beschleunigen: die schnellen Wege müssen dieselben Ergebnisse liefern wie die alten.

- `fastnp.unique_rows` = np.unique(axis=0) (Zeilen, erstes Vorkommen, Rückverweis, Anzahl)
- Formen-Schritt: entpackte Dreiecke gemerkt, gleich der vollen Entpackung, schreibgeschützt
- Strömung: Rust-Kern (falls gebaut) = numpy-Rückfall
- Zahnrad: Bohrung im Profil = ausgeschnittene Bohrung
- Anzeige: grobe Zerlegung beim Ziehen hat weniger Dreiecke, die feine bleibt unverändert
"""
import os

import numpy as np
import pytest

from wolfcad import native
from wolfcad.core import fastnp, gears, physics, sculpt
from wolfcad.core import features as ft


@pytest.mark.parametrize("rows", [
    np.random.default_rng(1).integers(0, 50, (2000, 2)),
    np.random.default_rng(2).integers(-10 ** 9, 10 ** 9, (3000, 3)),        # großer Bereich: über die Ränge
    np.random.default_rng(3).integers(0, 4, (500, 3)).astype(np.int32),
    np.zeros((0, 2), dtype=np.int64),
])
def test_unique_rows_equals_numpy(rows):
    expected = np.unique(rows, axis=0, return_index=True, return_inverse=True, return_counts=True)
    found = fastnp.unique_rows(rows, return_index=True, return_inverse=True, return_counts=True)
    assert np.array_equal(found[0], expected[0])
    assert np.array_equal(found[1], expected[1])
    assert np.array_equal(found[2], np.asarray(expected[2]).reshape(-1))
    assert np.array_equal(found[3], expected[3])
    assert np.array_equal(fastnp.unique_rows(rows), expected[0])        # ohne Zusätze: nur die Zeilen


def test_unique_rows_float_falls_back():
    rows = np.array([[0.5, 1.0], [0.5, 1.0], [-1.0, 2.0]])
    assert np.array_equal(fastnp.unique_rows(rows), np.unique(rows, axis=0))


def test_sculpt_step_unpacks_once_and_matches_full_unpack():
    mesh = sculpt.SculptMesh.from_triangles(np.random.default_rng(4).normal(size=(60, 3, 3)).round(3))
    text = mesh.pack()
    first = sculpt.unpacked_triangles(text)
    assert np.array_equal(first, sculpt.SculptMesh.unpack(text).triangles())
    assert sculpt.unpacked_triangles(text) is first             # gemerkt: dasselbe Feld
    assert not first.flags.writeable                            # geteilt, darum schreibgeschützt


@pytest.mark.skipif(not native.available(), reason="Rust-Kerne nicht gebaut (native/build.sh)")
def test_flow_rust_kernel_matches_numpy(monkeypatch):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    block = BRepPrimAPI_MakeBox(10.0, 6.0, 6.0).Shape()
    fast = physics.flow(block, "+X", 2.0, "Luft", 6, steps=40)
    monkeypatch.setattr(native, "_library", None)
    monkeypatch.setattr(native, "_tried", True)                # numpy-Rückfall erzwingen
    slow = physics.flow(block, "+X", 2.0, "Luft", 6, steps=40)
    assert fast.drag_coefficient == pytest.approx(slow.drag_coefficient, rel=1e-4, abs=1e-6)
    assert np.allclose(fast.pressure_values, slow.pressure_values, atol=1e-3)
    assert len(fast.streamlines) == len(slow.streamlines)


def test_native_switch_off_by_environment(monkeypatch):
    monkeypatch.setenv("WOLFCAD_NATIVE", "0")
    monkeypatch.setattr(native, "_library", None)
    monkeypatch.setattr(native, "_tried", False)
    assert not native.available()
    monkeypatch.setattr(native, "_tried", False)               # beim nächsten Gebrauch wieder neu laden
    monkeypatch.delenv("WOLFCAD_NATIVE")


def _volume(shape) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return props.Mass()


def test_spur_gear_bore_in_profile_equals_cut():
    gear = gears.Gear(teeth=30, bore=8.0)
    fast = gear._spur(gears._frame("XY", 0, 0, 0))
    helical = gears.Gear(teeth=30, bore=8.0, gear_type="Schrägverzahnt")     # rechnet weiter mit Schnitt
    assert ft.is_valid(fast)
    plain = gears.Gear(teeth=30, bore=0.0)._spur(gears._frame("XY", 0, 0, 0))
    hole = np.pi * 4.0 ** 2 * gear.thickness
    assert _volume(fast) == pytest.approx(_volume(plain) - hole, rel=1e-6)
    assert ft.is_valid(helical._spur(gears._frame("XY", 0, 0, 0)))


def test_coarse_display_mesh_has_fewer_triangles():
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeTorus
    from wolfcad.gui import mesh
    torus = BRepPrimAPI_MakeTorus(30.0, 4.0).Shape()
    coarse = mesh.pick_mesh(torus, coarse=True)
    fine = mesh.pick_mesh(torus)
    assert 0 < len(coarse.triangles) < len(fine.triangles)
    # die feine Zerlegung entspricht der bisherigen (Sehnenabweichung wie vorher)
    again = mesh._pick_mesh(torus, mesh.display_deflection(torus), ft)
    assert len(again.triangles) == len(fine.triangles)
