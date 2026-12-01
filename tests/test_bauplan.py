# SPDX-License-Identifier: GPL-3.0-or-later
"""Bauplan: Aus gezeichneten Bildern werden maßhaltige Körper. Die Bilder entstehen hier im Test, die Sollwerte sind also bekannt."""

import math

import numpy as np
import pytest
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from PIL import Image, ImageDraw, ImageFilter

from wolfcad.ai import blueprint as bp
from wolfcad.ai import plan as pl
from wolfcad.core.timeline import Timeline


def canvas(size=(800, 600), paper=255):
    image = Image.new("L", size, paper)
    return image, ImageDraw.Draw(image)


def build(gray, width_mm=None, mm_per_px=None, thickness=5.0, **options):
    reading = bp.read(np.asarray(gray, dtype=np.uint8), **options)
    scale = mm_per_px or width_mm / reading.width_px()
    timeline = Timeline()
    pl.PlanBuilder(timeline).run([bp.to_step(reading, scale, thickness)])
    assert not timeline.errors, timeline.errors
    return timeline, reading


def volume(timeline) -> float:
    props = GProp_GProps()
    total = 0.0
    for shape in timeline.state.bodies.values():
        BRepGProp.VolumeProperties_s(shape, props)
        total += props.Mass()
    return total


def test_rectangle_with_round_hole_keeps_its_measures():
    """500 px breit = 100 mm: Das Loch mit 200 px Durchmesser muss 40 mm groß werden."""
    image, draw = canvas()
    draw.rectangle((100, 100, 600, 400), outline=0, width=4)
    draw.ellipse((250, 150, 450, 350), outline=0, width=4)
    timeline, reading = build(image, width_mm=100)
    assert sorted(outline.depth for outline in reading.outlines) == [0, 1]
    assert sum(outline.circle is not None for outline in reading.outlines) == 1
    assert volume(timeline) == pytest.approx((100 * 60 - math.pi * 20 ** 2) * 5, rel=0.015)
    low, high = pl.bounds_of(next(iter(timeline.state.bodies.values())))
    assert high[0] - low[0] == pytest.approx(100, rel=0.005) and high[1] - low[1] == pytest.approx(60, rel=0.01)
    assert (low[0] + high[0]) == pytest.approx(0, abs=0.2)  # mittig um den Ursprung


def test_corners_stay_corners():
    image, draw = canvas()
    draw.line([(100, 100), (500, 100), (500, 300), (300, 300), (300, 500), (100, 500), (100, 100)], fill=0, width=4)
    timeline, reading = build(image, width_mm=80)
    assert len(reading.outlines[0].points) == 6
    xs = sorted({round(x, 3) for x, _y in reading.outlines[0].points})
    assert len(xs) == 3     # senkrechte Kanten sind exakt senkrecht: nur drei verschiedene x-Werte
    assert volume(timeline) == pytest.approx((400 * 200 + 200 * 200) * 0.2 ** 2 * 5, rel=0.015)   # L-Form, 0,2 mm je Pixel


def test_slanted_edges_stay_slanted():
    image, draw = canvas()
    draw.polygon([(100, 100), (600, 160), (600, 500), (100, 500)], outline=0, width=4)
    points = bp.read(np.asarray(image)).outlines[0].points
    assert len(points) == 4
    right = [point for point in points if point[0] > 300]
    assert abs(max(y for _x, y in right) - min(y for _x, y in right)) == pytest.approx(340, abs=4)
    assert abs(min(y for x, y in points if x > 300) - min(y for _x, y in points)) == pytest.approx(60, abs=4)


def test_up_stays_up():
    """Das Bild steht auf dem Kopf (y nach unten): Die Spitze oben muss auch im Modell oben (+Y) liegen."""
    image, draw = canvas()
    draw.polygon([(100, 500), (500, 500), (300, 100)], outline=0, width=4)
    timeline, reading = build(image, width_mm=100)
    top = max(reading.outlines[0].points, key=lambda point: -point[1])
    step = bp.to_step(reading, 0.25, 5.0)["profile"][0]["points"]
    assert max(step, key=lambda point: point[1])[0] == pytest.approx((top[0] - 300) * 0.25, abs=2.0)
    assert max(point[1] for point in step) == pytest.approx(50, abs=1.5)


def test_gap_in_a_hand_drawn_line_is_closed():
    image, draw = canvas()
    draw.line([(100, 100), (500, 100), (500, 400), (100, 400), (100, 106)], fill=0, width=4)
    reading = bp.read(np.asarray(image))
    assert len(reading.outlines) == 1


def test_open_drawing_says_so():
    image, draw = canvas()
    draw.line([(100, 100), (500, 100), (500, 400)], fill=0, width=4)
    with pytest.raises(pl.PlanError, match="geschlossene"):
        bp.read(np.asarray(image))


def test_empty_paper_says_so():
    with pytest.raises(pl.PlanError, match="keine Zeichnung"):
        bp.read(np.full((300, 400), 255, dtype=np.uint8))


def test_filled_silhouette_with_hole():
    image, draw = canvas()
    draw.rectangle((100, 100, 600, 500), fill=0)
    draw.ellipse((300, 250, 400, 350), fill=255)
    timeline, reading = build(image, width_mm=100)
    assert reading.filled
    assert volume(timeline) == pytest.approx((100 * 80 - math.pi * 10 ** 2) * 5, rel=0.02)


def test_photo_with_shadow_and_noise():
    """Handyfoto: Papier grau, links dunkler, etwas Rauschen, weiche Linien."""
    image, draw = canvas(paper=255)
    draw.rectangle((150, 120, 650, 480), outline=0, width=5)
    draw.ellipse((300, 200, 500, 400), outline=0, width=5)
    picture = np.asarray(image.filter(ImageFilter.GaussianBlur(1.2)), dtype=np.float32)
    shade = np.linspace(0.55, 0.95, picture.shape[1])[None, :]
    noise = np.random.default_rng(1).normal(0, 4, picture.shape)
    gray = np.clip(picture * shade + noise, 0, 255).astype(np.uint8)
    timeline, reading = build(gray, width_mm=100)
    assert sorted(outline.depth for outline in reading.outlines) == [0, 1]
    assert volume(timeline) == pytest.approx((100 * 72 - math.pi * 20 ** 2) * 5, rel=0.04)


def test_written_numbers_and_dimension_lines_do_not_become_parts():
    image, draw = canvas((1000, 800))
    draw.rectangle((200, 150, 800, 550), outline=0, width=4)
    draw.line([(200, 620), (800, 620)], fill=0, width=2)           # Maßlinie
    draw.line([(200, 600), (200, 640)], fill=0, width=2)
    draw.line([(800, 600), (800, 640)], fill=0, width=2)
    draw.text((480, 650), "120 mm 80 86", fill=0, font_size=26)
    reading = bp.read(np.asarray(image))
    assert len(reading.outlines) == 1 and reading.outlines[0].depth == 0


def test_island_inside_a_hole():
    image, draw = canvas()
    draw.ellipse((100, 50, 600, 550), outline=0, width=4)
    draw.ellipse((200, 150, 500, 450), outline=0, width=4)
    draw.ellipse((300, 250, 400, 350), outline=0, width=4)
    timeline, reading = build(image, width_mm=100)
    assert sorted(outline.depth for outline in reading.outlines) == [0, 1, 2]
    expected = math.pi * (50 ** 2 - 30 ** 2 + 10 ** 2) * 5
    assert volume(timeline) == pytest.approx(expected, rel=0.03)


def test_big_photos_are_reduced_and_exif_rotation_counts(tmp_path):
    image, draw = canvas((4000, 3000))
    draw.rectangle((500, 500, 3500, 2500), outline=0, width=12)
    path = tmp_path / "foto.jpg"
    exif = Image.Exif()
    exif[0x0112] = 6        # Handy hielt das Foto gedreht
    image.save(path, exif=exif)
    gray = bp.load_gray(path)
    assert gray.shape == (4000, 3000)
    reading = bp.read(gray)
    assert max(reading.size) == bp._MAX_SIDE
    assert reading.height_px() > reading.width_px()


def test_broken_image_says_so(tmp_path):
    path = tmp_path / "kaputt.png"
    path.write_bytes(b"kein Bild")
    with pytest.raises(pl.PlanError, match="öffnen"):
        bp.load_gray(path)


def test_size_guess_from_the_model_is_checked():
    assert bp.read_sizes({"breite": 120, "hoehe": None, "dicke": "fünf"}) == {"breite": 120.0}
    assert bp.read_sizes({"breite": -5, "dicke": 1e7, "hoehe": True}) == {}


def test_image_goes_to_the_model_as_png():
    import base64
    message = bp.image_message(np.full((2000, 3000), 200, dtype=np.uint8))
    assert base64.b64decode(message["images"][0]).startswith(b"\x89PNG")
