# SPDX-License-Identifier: GPL-3.0-or-later
"""Figur aus Bild: Freistellen, Aufbereiten und der Prozessablauf gegen einen nachgestellten Generator (das echte Modell läuft hier nicht)."""

import os
import stat
import sys
import textwrap

import numpy as np
import pytest
from PIL import Image, ImageDraw

from wolfcad.ai import figure_gen as fg
from wolfcad.ai.ollama import Cancelled
from wolfcad.ai.plan import PlanError
from wolfcad.core import meshes as ms


def figure_image(tmp_path, paper=(255, 255, 255), name="bild.jpg"):
    image = Image.new("RGB", (400, 600), paper)
    draw = ImageDraw.Draw(image)
    draw.rectangle((150, 100, 250, 500), fill=(200, 190, 170))
    draw.rectangle((180, 200, 220, 300), fill=tuple(max(c - 20, 0) for c in paper))     # fast weiß mitten in der Figur (wie ein Bart)
    draw.rectangle((160, 350, 190, 450), fill=paper)        # echter Hintergrund, von der Figur eingeschlossen (zwischen Stab und Umhang)
    path = tmp_path / name
    image.save(path, quality=90)
    return path


def test_cut_out_removes_only_what_touches_the_border(tmp_path):
    alpha = np.asarray(fg.cut_out(figure_image(tmp_path)))[:, :, 3]
    assert alpha[10, 10] == 0 and alpha[300, 170] == 255
    assert alpha[250, 200] == 255, "fast weiße Stellen innerhalb der Figur müssen bleiben"
    assert alpha[400, 175] == 0, "eingeschlossener Hintergrund muss weg"


def test_cut_out_works_on_coloured_paper_and_keeps_existing_transparency(tmp_path):
    assert np.asarray(fg.cut_out(figure_image(tmp_path, (40, 120, 200))))[10, 10, 3] == 0
    picture = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
    ImageDraw.Draw(picture).rectangle((30, 30, 70, 70), fill=(9, 9, 9, 255))
    path = tmp_path / "frei.png"
    picture.save(path)
    assert np.asarray(fg.cut_out(path))[50, 50, 3] == 255


def test_cut_out_refuses_busy_backgrounds_and_broken_files(tmp_path):
    noise = np.random.default_rng(1).integers(0, 255, (300, 300, 3), dtype=np.uint8)
    Image.fromarray(noise).save(tmp_path / "foto.png")
    with pytest.raises(PlanError, match="einfarbig"):
        fg.cut_out(tmp_path / "foto.png")
    (tmp_path / "x.png").write_bytes(b"kein Bild")
    with pytest.raises(PlanError, match="öffnen"):
        fg.cut_out(tmp_path / "x.png")
    Image.new("RGB", (100, 100), "white").save(tmp_path / "leer.png")
    with pytest.raises(PlanError, match="nichts"):
        fg.cut_out(tmp_path / "leer.png")


def _tetra(shift=0.0, size=1.0):
    p = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]], dtype=np.float32) * size + shift
    return p[[[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]]]


def test_prepare_keeps_the_biggest_piece_scales_and_stands_on_the_floor():
    big = _tetra(size=2.0)
    fine = np.concatenate([big, _tetra(shift=9.0, size=0.2)[:1], _tetra(shift=5.0, size=0.2)[:1]])
    result = fg.prepare_mesh(fine, 150.0, 0)
    assert len(result) == 4
    points = result.reshape(-1, 3)
    assert points[:, 2].min() == pytest.approx(0) and points[:, 2].max() == pytest.approx(150)
    assert (points[:, 0].min() + points[:, 0].max()) == pytest.approx(0, abs=1e-4)


def test_prepare_refuses_empty_and_flat():
    with pytest.raises(PlanError, match="leer"):
        fg.prepare_mesh(np.zeros((0, 3, 3)), 100.0, 0)
    flat = np.array([[[0, 0, 0], [1, 0, 0], [0, 1, 0]]], dtype=np.float32)
    with pytest.raises(PlanError, match="flach"):
        fg.prepare_mesh(flat, 100.0, 0)


# Der Figur-Generator läuft nur unter Linux (venv/bin/python, ROCm); der nachgestellte Generator ist ein Shell-Skript
_LINUX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="Figur-Generator gibt es nur unter Linux")


def fake_generator(tmp_path, body):
    """Ordner wie der echte Generator, nur dass `tsr` und `torch` nachgestellt sind. `venv/bin/python` ist das laufende Python."""
    root = tmp_path / "gen"
    (root / "venv/bin").mkdir(parents=True)
    runner = root / "venv/bin/python"
    runner.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    runner.chmod(runner.stat().st_mode | stat.S_IEXEC)
    tsr = root / "TripoSR/tsr"
    tsr.mkdir(parents=True)
    (tsr / "__init__.py").write_text("")
    (root / "TripoSR/torch.py").write_text(textwrap.dedent("""
        class cuda:
            is_available = staticmethod(lambda: True)
        class no_grad:
            def __enter__(self): return self
            def __exit__(self, *_): return False
    """))
    (root / "TripoSR/rembg.py").write_text("")
    (root / "TripoSR/torchmcubes.py").write_text("")
    (tsr / "utils.py").write_text("resize_foreground = lambda image, _share: image\n")
    (tsr / "system.py").write_text(textwrap.dedent(body))
    return root


GOOD = """
    import numpy as np, sys
    from wolfcad_free_stl import write
    class Mesh:
        faces = [0, 1, 2, 3]
        def export(self, path): write(path)
    class TSR:
        @classmethod
        def from_pretrained(cls, *_a, **_k): return cls()
        renderer = type("R", (), {"set_chunk_size": lambda self, _n: None})()
        def to(self, _device): return self
        def __call__(self, _images, device=None): return "codes"
        def extract_mesh(self, _codes, _vertex, resolution=256):
            assert resolution == 320
            return [Mesh()]
"""
STL = """
    import struct
    def write(path):
        tri = [((0,0,0),(1,0,0),(0,1,0)),((0,0,0),(1,0,0),(0,0,1)),((1,0,0),(0,1,0),(0,0,1)),((0,1,0),(0,0,0),(0,0,1))]
        with open(path, "wb") as out:
            out.write(b"\\0" * 80 + struct.pack("<I", len(tri)))
            for t in tri:
                out.write(struct.pack("<3f", 0, 0, 0))
                for p in t:
                    out.write(struct.pack("<3f", *p))
                out.write(b"\\0\\0")
"""


def _with_stl_helper(root):
    (root / "TripoSR/wolfcad_free_stl.py").write_text(textwrap.dedent(STL))


@_LINUX_ONLY
def test_generator_runs_and_reports_progress(tmp_path):
    root = fake_generator(tmp_path, GOOD)
    _with_stl_helper(root)
    picture, target = tmp_path / "b.png", tmp_path / "out.stl"
    Image.new("RGBA", (64, 64), (9, 9, 9, 255)).save(picture)
    seen = []
    fg.run_generator(str(root), str(picture), str(target), 320, seen.append)
    assert len(ms.read_stl(str(target))) == 4
    assert any("Baue das Netz" in text for text in seen)


@_LINUX_ONLY
def test_generator_crash_is_reported_with_its_message(tmp_path):
    root = fake_generator(tmp_path, 'raise RuntimeError("Grafikspeicher voll")\n')
    picture = tmp_path / "b.png"
    Image.new("RGBA", (64, 64), (9, 9, 9, 255)).save(picture)
    with pytest.raises(PlanError, match="Grafikspeicher voll"):
        fg.run_generator(str(root), str(picture), str(tmp_path / "o.stl"), 256)


@_LINUX_ONLY
def test_generator_can_be_cancelled(tmp_path):
    root = fake_generator(tmp_path, GOOD)
    _with_stl_helper(root)
    picture = tmp_path / "b.png"
    Image.new("RGBA", (64, 64), (9, 9, 9, 255)).save(picture)
    with pytest.raises(Cancelled):
        fg.run_generator(str(root), str(picture), str(tmp_path / "o.stl"), 320, cancelled=lambda: True)


def test_missing_generator_is_explained(tmp_path):
    assert "venv" in fg.generator_problem(str(tmp_path))
    (tmp_path / "venv/bin").mkdir(parents=True)
    (tmp_path / "venv/bin/python").write_text("")
    assert "TripoSR" in fg.generator_problem(str(tmp_path))
    with pytest.raises(PlanError, match="TripoSR"):
        fg.run_generator(str(tmp_path), "a", "b", 256)


def test_worker_does_not_import_wolfcad_and_keeps_its_folder_off_the_path():
    """Der Generator hat ein eigenes Python: Importe aus WolfCAD gäbe es dort nicht, und plan.py dürfte nichts verdecken."""
    text = fg._WORKER.read_text()
    assert "sys.path.pop(0)" in text and "from wolfcad" not in text and "import wolfcad" not in text


def test_smoothing_is_fast_and_keeps_the_form():
    """Geglättet wird ein Würfelgitter; die Form bleibt, die Rechnung darf bei großen Netzen nicht minutenlang dauern."""
    import time
    n = 90
    x, y = np.meshgrid(np.arange(n, dtype=float), np.arange(n, dtype=float))
    z = np.sin(x / 3) + 0.2 * (np.indices(x.shape).sum(axis=0) % 2)
    p = np.dstack([x, y, z])
    quads = np.stack([p[:-1, :-1], p[:-1, 1:], p[1:, 1:], p[1:, :-1]], axis=2).reshape(-1, 4, 3)
    tri = np.concatenate([quads[:, [0, 1, 2]], quads[:, [0, 2, 3]]])
    started = time.perf_counter()
    result = ms.smooth(tri, 8, 0.5)
    assert time.perf_counter() - started < 3.0
    assert result.shape == tri.shape
    inner = np.abs(tri.reshape(-1, 3)[:, 0] - 45) < 30
    jitter = lambda data: np.abs(np.diff(data.reshape(-1, 3)[inner, 2])).mean()
    assert jitter(result) <= jitter(tri)    # Treppe wird kleiner
    border = (tri.reshape(-1, 3)[:, 0] == 0)
    assert np.allclose(result.reshape(-1, 3)[border], tri.reshape(-1, 3)[border], atol=1e-3)    # offene Ränder bleiben stehen
