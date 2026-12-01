# SPDX-License-Identifier: GPL-3.0-or-later
"""Freies Konstruieren nach Beschreibung: Lage aus Bezügen, Prüfung jedes Elements, Abgleich mit der Beschreibung."""

import json
import math

import pytest
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.gp import gp_Pnt
from OCP.TopAbs import TopAbs_IN

from wolfcad.ai import design
from wolfcad.ai.plan import PlanBuilder, PlanError, bounds_of
from wolfcad.core import solids
from wolfcad.core.timeline import Timeline


def built(*elements, timeline=None):
    timeline = timeline or Timeline()
    designer = design.build(PlanBuilder(timeline), list(elements))
    assert not timeline.errors, timeline.errors
    return timeline, designer


def only(timeline):
    assert len(timeline.state.bodies) == 1, list(timeline.state.bodies)
    return next(iter(timeline.state.bodies.values()))


def inside(shape, point) -> bool:
    classifier = BRepClass3d_SolidClassifier(shape, gp_Pnt(*point), 1e-6)
    return classifier.State() == TopAbs_IN


def size_of(shape):
    low, high = bounds_of(shape)
    return [round(b - a, 3) for a, b in zip(low, high)]


def volume(shape) -> float:
    return design._volume(shape)


BASE = {"id": "base", "add": "box", "size": [80, 40, 4]}


def test_box_sits_on_face_and_aligns_to_edge():
    timeline, _ = built(BASE, {"id": "wall", "add": "box", "size": [80, 4, 60], "on": "base.top", "align": ["back"]})
    shape = only(timeline)
    assert size_of(shape) == [80, 40, 64]
    assert inside(shape, (0, 18, 30))           # die Wand steht hinten bündig
    assert not inside(shape, (0, -18, 30))


def test_corner_holes_use_inset_from_both_edges():
    timeline, _ = built(BASE, {"cut": "hole", "d": 5, "on": "base.top", "pattern": {"corners": 8}})
    shape = only(timeline)
    for x in (-32, 32):
        for y in (-12, 12):
            assert not inside(shape, (x, y, 2))
    assert inside(shape, (0, 0, 2))
    assert volume(shape) == pytest.approx(80 * 40 * 4 - 4 * math.pi * 6.25 * 4, rel=1e-3)


def test_hole_on_front_wall_goes_only_through_that_wall():
    timeline, _ = built(BASE, {"id": "wall", "add": "box", "size": [80, 4, 60], "on": "base.top", "align": ["front"]},
                        {"id": "back", "add": "box", "size": [80, 4, 60], "on": "base.top", "align": ["back"]},
                        {"cut": "hole", "d": 10, "on": "wall.front", "at": [0, 10]})
    shape = only(timeline)
    # Mitte der Wand liegt auf Z = 34; „at“ nennt X, Z
    assert not inside(shape, (0, -18, 44))
    assert inside(shape, (0, 18, 44))           # die andere Wand bleibt ganz


@pytest.mark.parametrize("face, axis, sign", [("top", 2, 1), ("bottom", 2, -1), ("right", 0, 1), ("left", 0, -1),
                                              ("back", 1, 1), ("front", 1, -1)])
def test_cylinder_grows_out_of_every_face(face, axis, sign):
    timeline, _ = built({"id": "cube", "add": "box", "size": [20, 20, 20]},
                        {"add": "cylinder", "d": 6, "h": 7, "on": f"cube.{face}"})
    shape = only(timeline)
    low, high = bounds_of(shape)
    centre = [(a + b) / 2 for a, b in zip((-10, -10, 0), (10, 10, 20))]
    tip = list(centre)
    tip[axis] += sign * 13                      # 10 bis zur Fläche plus 3 in den Zapfen
    assert inside(shape, tip)
    assert (high[axis] - low[axis]) == pytest.approx(27, abs=1e-3)


def test_tube_with_gap_is_an_open_clip_towards_the_named_side():
    timeline, _ = built({"id": "clip", "add": "tube", "d": 20, "inner_d": 14, "h": 10, "gap": 60, "gap_dir": "front"})
    shape = only(timeline)
    assert not inside(shape, (0, -8.5, 5))      # Lücke vorn
    assert inside(shape, (0, 8.5, 5))
    assert inside(shape, (8.5, 0, 5))
    assert not inside(shape, (0, 0, 5))


def test_rounded_box_slot_and_polygon_build():
    timeline, _ = built({"id": "plate", "add": "box", "size": [60, 30, 5], "corner_radius": 5},
                        {"cut": "slot", "length": 20, "width": 6, "on": "plate.top", "along": "x"},
                        {"add": "polygon", "points": [[-5, -5], [5, -5], [0, 5]], "h": 5, "on": "plate.top", "align": ["left"], "inset": 3})
    shape = only(timeline)
    assert not inside(shape, (29.5, 14.5, 2))   # runde Ecke
    assert not inside(shape, (9, 0, 2))         # im Langloch
    assert inside(shape, (12.5, 0, 2))          # das Langloch endet bei X = 10
    assert inside(shape, (0, 10, 2))


def test_standing_plate_rounds_its_large_face():
    """Stehende Platte: Die runden Ecken gehören in die große Fläche, nicht an die schmale Standfläche."""
    timeline, _ = built({"id": "base", "add": "box", "size": [100, 100, 10]},
                        {"add": "box", "size": [60, 4, 80], "corner_radius": 8, "on": "base.top"})
    shape = only(timeline)
    assert not inside(shape, (29.5, 0, 89.5))   # obere Ecke der Platte ist rund
    assert inside(shape, (29.5, 0, 80))
    assert inside(shape, (21, 1.9, 85))         # die schmale Kante bleibt eckig
    assert size_of(shape) == [100, 100, 90]


def test_slot_end_is_round():
    timeline, _ = built({"id": "plate", "add": "box", "size": [60, 30, 5]},
                        {"cut": "slot", "length": 20, "width": 6, "on": "plate.top", "along": "y"})
    shape = only(timeline)
    assert not inside(shape, (0, 9, 2))
    assert inside(shape, (2.8, 9.5, 2))         # die Ecke des Langlochs ist rund, dort bleibt Material
    assert inside(shape, (8, 0, 2))


def test_wedge_falls_to_named_side():
    timeline, _ = built(BASE, {"id": "wall", "add": "box", "size": [80, 4, 40], "on": "base.top", "align": ["back"]},
                        {"add": "wedge", "size": [4, 36, 30], "low": "front", "on": "base.top", "align": ["back"], "inset": 4})
    shape = only(timeline)
    assert inside(shape, (0, 15, 25))           # hoch an der Wand
    assert not inside(shape, (0, -15, 25))      # vorn ist die Schräge unten


def test_cone_sphere_and_lathe_sit_on_face():
    timeline, _ = built(BASE, {"add": "cone", "d": 20, "d2": 10, "h": 30, "on": "base.top", "align": ["left"], "inset": 2},
                        {"add": "sphere", "d": 12, "on": "base.top", "embed": 1},
                        {"add": "lathe", "points": [[0, 0], [8, 0], [8, 5], [3, 15], [0, 15]], "on": "base.top", "align": ["right"], "inset": 2})
    shape = only(timeline)
    assert inside(shape, (-28, 0, 10)) and not inside(shape, (-22, 0, 30))
    assert inside(shape, (0, 0, 7))
    assert inside(shape, (30, 0, 8))


def test_box_against_cylinder_side_connects_by_itself():
    timeline, _ = built({"id": "cup", "add": "cylinder", "d": 70, "h": 80},
                        {"id": "plate", "add": "box", "size": [100, 4, 80], "on": "cup.back"})
    assert len(timeline.state.bodies) == 1      # die Platte sinkt von selbst so weit ein, dass sie den Becher trifft
    shape = only(timeline)
    assert inside(shape, (45, 35.2, 40))


def test_cut_on_other_body_stays_with_named_element():
    timeline, _ = built({"id": "box", "add": "box", "size": [40, 40, 20]},
                        {"id": "lid", "add": "box", "size": [40, 40, 3], "on": "box.top", "at": [60, 0], "separate": True},
                        {"cut": "hole", "d": 5, "on": "lid.top"})
    assert len(timeline.state.bodies) == 2
    box, lid = timeline.state.bodies.values()
    assert volume(box) == pytest.approx(40 * 40 * 20)   # nur der Deckel hat das Loch
    assert volume(lid) < 40 * 40 * 3


def test_existing_user_body_stays_untouched():
    timeline = Timeline()
    timeline.add(solids.Box(length=40, width=40, height=40))
    before = volume(next(iter(timeline.state.bodies.values())))
    built({"id": "part", "add": "box", "size": [20, 20, 20], "at": [0, 0, 10]},
          {"cut": "hole", "d": 5, "on": "part.top", "depth": "all", "at": [6, 6]},
          {"add": "cylinder", "d": 4, "h": 40, "on": "part.top"}, timeline=timeline)
    assert len(timeline.state.bodies) == 2
    assert volume(next(iter(timeline.state.bodies.values()))) == pytest.approx(before)


def test_catalog_gear_is_a_building_block():
    timeline, _ = built(BASE, {"add": "catalog", "part": "gear", "params": {"zaehne": 20}, "on": "base.top"})
    shape = only(timeline)
    assert size_of(shape)[2] > 4


def test_hollow_then_through_hole_meets_only_one_wall():
    timeline, _ = built({"id": "box", "add": "box", "size": [60, 40, 30]},
                        {"hollow": 2, "of": "box", "open": "top"},
                        {"cut": "hole", "d": 8, "on": "box.front"})
    shape = only(timeline)
    assert not inside(shape, (0, -19, 15))      # Vorderwand offen
    assert inside(shape, (0, 19, 15))           # Rückwand ganz


def test_hollow_works_when_corner_radius_is_not_above_the_wall():
    """Hier scheitert die Schale des Kerns; das Modell gab das Hohle daraufhin auf und lieferte eine massive Platte."""
    timeline, _ = built({"id": "channel", "add": "box", "size": [200, 30, 20], "corner_radius": 2},
                        {"hollow": 2, "of": "channel", "open": "top"})
    shape = only(timeline)
    assert not inside(shape, (0, 0, 10)) and inside(shape, (0, 0, 1)) and inside(shape, (0, 14, 10))
    assert size_of(shape) == [200, 30, 20]


def test_hollow_cylinder_with_open_top():
    timeline, _ = built({"id": "cup", "add": "cylinder", "d": 40, "h": 50}, {"hollow": 2, "of": "cup"})
    shape = only(timeline)
    assert not inside(shape, (0, 0, 20)) and inside(shape, (0, 0, 1)) and inside(shape, (19, 0, 20))


def test_lean_tilts_towards_the_named_side_and_keeps_the_base_flat():
    timeline, _ = built({"id": "base", "add": "box", "size": [120, 80, 5]},
                        {"add": "cylinder", "d": 26, "h": 100, "on": "base.top", "lean": "back", "lean_angle": 30})
    shape = only(timeline)
    low, high = bounds_of(shape)
    assert high[1] > 50                         # oben weit nach hinten
    assert low[2] == pytest.approx(0, abs=1e-3)  # die Unterseite der Platte bleibt eben
    assert inside(shape, (0, 25, 5 + 100 * math.cos(math.radians(30)) * 0.5))
    assert not inside(shape, (0, -25, 50))


def test_leaning_cut_makes_a_slanted_pocket():
    timeline, _ = built({"id": "block", "add": "box", "size": [60, 60, 40]},
                        {"cut": "box", "size": [40, 10, 30], "on": "block.top", "lean": "back", "lean_angle": 20})
    shape = only(timeline)
    assert not inside(shape, (0, 0, 39))        # oben offen
    assert volume(shape) < 60 * 60 * 40


@pytest.mark.parametrize("element, word", [({"add": "box", "size": [5, 5, 5], "on": "base.top", "lean": "top", "lean_angle": 5}, "direction next to"),
                                           ({"add": "box", "size": [5, 5, 5], "on": "base.top", "lean": "back", "lean_angle": 85}, "too steep"),
                                           ({"add": "box", "size": [5, 5, 5], "on": "base.top", "lean": "back"}, "lean_angle")])
def test_bad_lean_explains_itself(element, word):
    with pytest.raises(PlanError, match=word):
        design.rehearse([BASE, element])


# --- Beanstandungen, die das Modell zurückbekommt ------------------------------------------------------------------

def failure(*elements) -> str:
    with pytest.raises(PlanError) as caught:
        design.rehearse(list(elements))
    return str(caught.value)


def test_floating_shape_is_reported_with_real_positions():
    message = failure(BASE, {"add": "cylinder", "d": 5, "h": 5, "at": [0, 0, 50]})
    assert "does not touch" in message and "Z 50.0" in message and "element 2" in message


def test_hole_beside_the_face_is_reported():
    message = failure(BASE, {"cut": "hole", "d": 5, "on": "base.top", "at": [200, 0]})
    assert "outside the face" in message and "X -40.0..40.0" in message


def test_cut_removing_nothing_is_reported():
    message = failure(BASE, {"id": "post", "add": "box", "size": [10, 10, 10], "on": "base.top"},
                      {"cut": "box", "size": [5, 5, 5], "on": "post.top", "at": [30, 0], "align": []})
    assert "outside the face" in message or "removes nothing" in message or "misses" in message


def test_shape_inside_material_adds_nothing():
    message = failure({"id": "cube", "add": "box", "size": [40, 40, 40]},
                      {"add": "box", "size": [5, 5, 5], "at": [0, 0, 10]})
    assert "adds nothing" in message


def test_cut_cutting_the_part_in_two_is_reported():
    message = failure(BASE, {"cut": "box", "size": [4, 40, 4], "on": "base.top"})
    assert "loose pieces" in message


@pytest.mark.parametrize("element, word", [({"add": "spring"}, "unknown shape"), ({"add": "hole", "d": 3}, "removes material"),
                                           ({"cut": "hole", "d": 3, "on": "nope.top"}, "Known ids"),
                                           ({"cut": "hole", "d": 3, "on": "base.middle"}, "must name a face"),
                                           ({"add": "cylinder", "d": "groß", "h": 2, "on": "base.top"}, "must be a number"),
                                           ({"add": "box", "size": [1, 2], "on": "base.top"}, "[X,Y,Z]"),
                                           ({"foo": 3}, 'needs "add"')])
def test_bad_elements_explain_themselves(element, word):
    assert word in failure(BASE, element)


def test_numbers_as_text_are_accepted():
    timeline, _ = built({"add": "box", "size": ["10", "20", "5 mm"]})
    assert size_of(only(timeline)) == [10, 20, 5]


def test_failing_round_is_dropped_not_the_part():
    outcome = design.rehearse([BASE, {"round": 50, "of": "base", "edges": "vertical"}])
    assert outcome.skip == {2} and outcome.notes
    timeline = Timeline()
    design.build(PlanBuilder(timeline), [BASE, {"round": 50, "of": "base", "edges": "vertical"}], outcome.skip)
    assert not timeline.errors


# --- Abgleich mit der Beschreibung ---------------------------------------------------------------------------------

def test_stated_numbers_skip_names_and_counts():
    assert design.stated_numbers("Platte 100x50x5 mit 4 Löchern M3 für 3DS") == [100.0, 50.0, 5.0]
    assert design.stated_numbers("Wand 2,5 mm, Tiefe 3 cm") == [2.5, 30.0]


def test_missing_size_goes_back_to_the_model():
    outcome = design.rehearse([{"add": "box", "size": [100, 50, 5]}], "Platte 100x50x5 mit Steg 37 mm hoch")
    assert any("37" in line for line in outcome.missing)
    good = design.rehearse([{"id": "p", "add": "box", "size": [100, 50, 5]},
                            {"add": "box", "size": [100, 3, 37], "on": "p.top"}], "Platte 100x50x5 mit Steg 37 mm hoch")
    assert good.missing == []


def test_clearance_counts_as_the_stated_size():
    outcome = design.rehearse([{"id": "c", "add": "cylinder", "d": 75, "h": 80},
                               {"cut": "hole", "d": 70.6, "depth": 77, "on": "c.top"}], "Becher für 70 mm Dose")
    assert outcome.missing == []


def test_part_smaller_than_stated_dimensions_is_reported():
    outcome = design.rehearse([{"add": "box", "size": [10, 10, 10]}], "Platte 100x50")
    assert any("largest size" in line for line in outcome.missing)


def test_parse_is_forgiving_about_wrapping():
    assert design.parse('Hier:\n```json\n{"concept":"x","elements":[{"add":"box"}]}\n```') == [{"add": "box"}]
    assert design.parse(json.dumps({"steps": [{"add": "box"}]})) == [{"add": "box"}]
    with pytest.raises(PlanError):
        design.parse("nur Text")
    with pytest.raises(PlanError):
        design.parse('{"concept":"x","elements":[]}')


def test_prompt_examples_all_build():
    """Die Beispiele der Anweisung müssen selbst baubar sein: Ein Modell ahmt sie genau nach."""
    prompt = design.system_prompt()
    examples = [line[line.index("{"):] for line in prompt.split("Example:")[1:]]
    assert len(examples) == 6
    for text in examples:
        text = text[text.index('{"concept"'):].strip()
        outcome = design.rehearse(design.parse(text))
        assert not outcome.skip, outcome.notes
