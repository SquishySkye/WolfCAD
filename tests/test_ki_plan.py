# SPDX-License-Identifier: GPL-3.0-or-later
"""KI-Bauplan: jeder Schritt erzeugt echte Geometrie, kaputte Antworten werden verständlich abgelehnt."""

import pytest
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps

from wolfcad.ai import plan as pl
from wolfcad.core.timeline import Timeline


def volume(shape) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return props.Mass()


def build(*steps):
    timeline = Timeline()
    builder = pl.PlanBuilder(timeline)
    builder.run(list(steps))
    assert not timeline.errors, timeline.errors
    return timeline, builder


def only(timeline):
    assert len(timeline.state.bodies) == 1, list(timeline.state.bodies)
    return next(iter(timeline.state.bodies.values()))


def test_box_and_cylinder_join():
    timeline, _ = build({"op": "box", "length": 20, "width": 10, "height": 5},
                        {"op": "cylinder", "diameter": 4, "height": 10, "z": 5})
    assert volume(only(timeline)) == pytest.approx(1000 + 3.14159265 * 4 * 10, rel=1e-4)


def test_extrude_with_hole_inside_profile():
    timeline, _ = build({"op": "extrude", "distance": 10, "profile": [
        {"type": "rect", "x": 0, "y": 0, "width": 40, "height": 40}, {"type": "circle", "x": 0, "y": 0, "radius": 10}]})
    assert volume(only(timeline)) == pytest.approx((1600 - 3.14159265 * 100) * 10, rel=1e-4)


def test_cut_on_top_goes_into_the_body():
    timeline, _ = build({"op": "box", "length": 40, "width": 40, "height": 10},
                        {"op": "extrude", "on": ">Z", "distance": 3, "operation": "cut",
                         "profile": [{"type": "rect", "x": 0, "y": 0, "width": 20, "height": 20}]})
    assert volume(only(timeline)) == pytest.approx(16000 - 1200, rel=1e-6)


def test_join_on_side_goes_outwards():
    timeline, _ = build({"op": "box", "length": 40, "width": 40, "height": 10},
                        {"op": "extrude", "on": ">X", "distance": 5, "operation": "join",
                         "profile": [{"type": "rect", "x": 0, "y": 5, "width": 6, "height": 6}]})
    low, high = pl.bounds_of(only(timeline))
    assert high[0] == pytest.approx(25.0, abs=1e-3)
    assert volume(only(timeline)) == pytest.approx(16000 + 180, rel=1e-6)


@pytest.mark.parametrize("side", [">Z", "<Z"])
def test_through_hole_from_both_sides(side):
    timeline, _ = build({"op": "box", "length": 40, "width": 40, "height": 10},
                        {"op": "hole", "x": 5, "y": 5, "diameter": 6, "on": side})
    assert volume(only(timeline)) == pytest.approx(16000 - 3.14159265 * 9 * 10, rel=1e-4)


def test_blind_hole_has_its_depth():
    timeline, _ = build({"op": "box", "length": 40, "width": 40, "height": 10},
                        {"op": "hole", "x": 5, "y": 5, "diameter": 6, "depth": 4})
    assert volume(only(timeline)) == pytest.approx(16000 - 3.14159265 * 9 * 4, rel=1e-4)


def test_revolve_makes_a_cylinder_around_z():
    timeline, _ = build({"op": "revolve", "points": [[0, 0], [10, 0], [10, 20], [0, 20]]})
    low, high = pl.bounds_of(only(timeline))
    assert volume(only(timeline)) == pytest.approx(3.14159265 * 100 * 20, rel=1e-4)
    assert (low[2], high[2]) == pytest.approx((0, 20), abs=1e-3)


@pytest.mark.parametrize("edges,expected", [("top", 4), ("vertical", 4), ("all", 12)])
def test_fillet_edge_filters(edges, expected):
    timeline, builder = build({"op": "box", "length": 40, "width": 40, "height": 10})
    assert len(builder.edge_points(builder.last_body, edges)) == expected
    builder.run([{"op": "fillet", "radius": 1, "edges": edges}])
    assert not timeline.errors and volume(only(timeline)) < 16000


def test_shell_then_chamfer():
    timeline, _ = build({"op": "box", "length": 40, "width": 40, "height": 20},
                        {"op": "shell", "thickness": 2, "open": ">Z"},
                        {"op": "chamfer", "distance": 1, "edges": "vertical"})
    assert volume(only(timeline)) < 32000 * 0.5


def test_shell_after_chamfer_is_an_error_not_a_crash():
    """Der Kern lieferte hier eine leere Form, und `_as_solid` stürzte daran ab (Runde 110)."""
    with pytest.raises(pl.PlanError, match="Schale"):
        build({"op": "box", "length": 40, "width": 40, "height": 20},
              {"op": "chamfer", "distance": 1, "edges": "vertical"},
              {"op": "shell", "thickness": 2, "open": ">Z"})


def test_mirror_pattern_move():
    timeline, _ = build({"op": "box", "length": 10, "width": 10, "height": 10, "x": 20, "operation": "new", "id": "a"},
                        {"op": "mirror", "plane": "YZ", "body": "a", "operation": "new"})
    assert len(timeline.state.bodies) == 2
    timeline, _ = build({"op": "cylinder", "diameter": 4, "height": 5, "x": 20, "operation": "new"},
                        {"op": "pattern_circular", "count": 6, "operation": "new"})
    assert len(timeline.state.bodies) == 6
    timeline, _ = build({"op": "box", "length": 4, "width": 4, "height": 4, "operation": "new"},
                        {"op": "pattern_rect", "axis": "X", "count": 3, "spacing": 10, "operation": "new"})
    assert len(timeline.state.bodies) == 3
    timeline, _ = build({"op": "box", "length": 4, "width": 4, "height": 4}, {"op": "move", "z": 7})
    assert pl.bounds_of(only(timeline))[1][2] == pytest.approx(11, abs=1e-3)


def test_combine_with_ids():
    timeline, builder = build({"op": "box", "length": 20, "width": 20, "height": 10, "operation": "new", "id": "base"},
                              {"op": "cylinder", "diameter": 6, "height": 10, "operation": "new", "id": "bolt"},
                              {"op": "combine", "target": "base", "tools": ["bolt"], "operation": "cut"})
    assert volume(only(timeline)) == pytest.approx(4000 - 3.14159265 * 9 * 10, rel=1e-4)
    assert builder.last_body in timeline.state.bodies


def test_result_is_editable_like_any_step():
    """Das ist der Sinn des Bauplans: Das Ergebnis sind normale Schritte, die sich nachträglich ändern lassen."""
    timeline, _ = build({"op": "box", "length": 20, "width": 10, "height": 5})
    timeline.features[0].height = 8.0
    timeline.recompute(0)
    assert volume(only(timeline)) == pytest.approx(1600, rel=1e-6)
    copy = Timeline.from_document(timeline.to_document())
    assert volume(next(iter(copy.state.bodies.values()))) == pytest.approx(1600, rel=1e-6)


@pytest.mark.parametrize("reply,needle", [
    ("Gern, hier kommt dein Teil!", "kein JSON"),
    ('{"steps": []}', "steps"),
    ('{"steps": [', "gültiges JSON"),
    ('{"steps": [' + ",".join(['{"op":"box"}'] * (pl.MAX_STEPS + 1)) + "]}", "erlaubt"),
    ('{"steps": ["box"]}', "Objekt"),
])
def test_broken_replies_are_rejected(reply, needle):
    with pytest.raises(pl.PlanError, match=needle):
        pl.extract_steps(reply)


def test_reply_in_code_fence_and_with_prose():
    steps = pl.extract_steps('Hier:\n```json\n{"steps":[{"op":"box"}]}\n```\nViel Spaß')
    assert steps == [{"op": "box"}]
    assert pl.extract_steps('Plan: {"steps":[{"op":"box"}]} fertig') == [{"op": "box"}]
    assert pl.extract_steps('[{"op":"box"}]') == [{"op": "box"}]


@pytest.mark.parametrize("step,needle", [
    ({"op": "exec", "code": "import os"}, "Unbekannter Schritt"),
    ({"op": "box", "length": "groß", "width": 1, "height": 1}, "Zahl"),
    ({"op": "box", "length": True, "width": 1, "height": 1}, "Zahl"),
    ({"op": "box", "length": 1e9, "width": 1, "height": 1}, "zu groß"),
    ({"op": "box", "length": -5, "width": 1, "height": 1}, "größer als 0"),
    ({"op": "box", "width": 1, "height": 1}, "fehlt"),
    ({"op": "box", "length": 1, "width": 1, "height": 1, "operation": "melt"}, "operation"),
    ({"op": "fillet", "radius": 1}, "noch keinen Körper"),
    ({"op": "extrude", "distance": 1, "profile": [{"type": "star"}]}, "Unbekannte Form"),
    ({"op": "extrude", "distance": 1, "profile": [{"type": "polygon", "points": [[0, 0], [1, 1]]}]}, "drei Punkte"),
    ({"op": "revolve", "points": [[-1, 0], [1, 0], [1, 1]]}, "Radius"),
])
def test_bad_steps_name_the_problem(step, needle):
    timeline = Timeline()
    with pytest.raises(pl.PlanError, match=needle):
        pl.PlanBuilder(timeline).run([step])


def test_impossible_geometry_becomes_a_plan_error():
    timeline = Timeline()
    builder = pl.PlanBuilder(timeline)
    with pytest.raises(pl.PlanError, match="Schritt 2"):
        builder.run([{"op": "box", "length": 10, "width": 10, "height": 10},
                     {"op": "fillet", "radius": 50, "edges": "all"}])


def test_unknown_body_lists_what_exists():
    timeline, builder = build({"op": "box", "length": 4, "width": 4, "height": 4, "id": "a"})
    with pytest.raises(pl.PlanError, match="gibt es nicht"):
        builder.run([{"op": "move", "z": 1, "body": "nope"}])


# --- CadQuery-Antworten spezialisierter Modelle ------------------------------------------------------------------------

def _from_cq(code):
    from wolfcad.ai import cadquery_subset as cq
    timeline = Timeline()
    pl.PlanBuilder(timeline).run(cq.translate(code))
    assert not timeline.errors, timeline.errors
    return timeline


def test_cadquery_plate_with_holes_and_fillet():
    timeline = _from_cq('''Here is your part:
```python
import cadquery as cq
w = 40.0
result = (cq.Workplane("XY").box(w, 20, 10)
          .faces(">Z").workplane().rarray(20, 10, 2, 2).hole(4)
          .edges("|Z").fillet(2))
show_object(result)
```
''')
    shape = only(timeline)
    plain = 40 * 20 * 10 - 4 * 3.14159265 * 4 * 10
    assert volume(shape) < plain and volume(shape) > plain * 0.97
    low, high = pl.bounds_of(shape)
    assert (low[2], high[2]) == pytest.approx((-5, 5), abs=1e-3)    # CadQuery zentriert auch in der Höhe


def test_cadquery_polyline_extrude_and_boolean():
    timeline = _from_cq('''
import cadquery as cq
a = cq.Workplane("XY").polyline([(0, 0), (30, 0), (30, 10), (0, 10)]).close().extrude(5)
b = cq.Workplane("XY").center(15, 5).circle(2).extrude(5)
result = a.cut(b)
''')
    assert volume(only(timeline)) == pytest.approx(1500 - 3.14159265 * 4 * 5, rel=1e-4)


def test_cadquery_loop_and_math():
    timeline = _from_cq('''
import cadquery as cq, math
r = 20
result = cq.Workplane("XY").circle(30).extrude(5)
for i in range(3):
    a = math.radians(i * 120)
    result = result.faces(">Z").workplane().center(r * math.cos(a), r * math.sin(a)).hole(3)
''')
    assert volume(only(timeline)) < 3.14159265 * 900 * 5


@pytest.mark.parametrize("code,needle", [
    ('import cadquery as cq\nimport os\nos.system("rm -rf /")\n', "os"),
    ('import cadquery as cq\nopen("/etc/passwd").read()\n', "wird nicht unterstützt"),
    ('import cadquery as cq\n__import__("os").system("x")\n', "nicht unterstützt"),
    ('result = cq.Workplane("XY").box(1,1,1).__class__\n', "wird nicht unterstützt"),
    ('import cadquery as cq\ndef f():\n    return 1\n', "FunctionDef"),
    ('x = 9 ** 9 ** 9\n', "Exponent"),
    ('result = cq.Workplane("XY").sweep(1)\n', "sweep"),
    ('x = 1\n', "keinen Körper"),
    ('result = (cq.Workplane("XY"\n', "lesen"),
])
def test_cadquery_never_runs_anything_unknown(code, needle):
    """Sicherheit: Der Code wird nur gelesen. Gefährliches führt zu einer Meldung, nie zu einer Wirkung."""
    from wolfcad.ai import cadquery_subset as cq
    with pytest.raises(pl.PlanError, match=needle):
        cq.translate(code)


def test_combine_of_bodies_that_already_merged_is_fine():
    """Ein Modell legt oft zwei berührende Teile mit „join“ an und kombiniert sie danach noch einmal."""
    timeline, _ = build({"op": "box", "length": 10, "width": 10, "height": 2, "id": "a"},
                        {"op": "box", "length": 2, "width": 10, "height": 5, "x": -4, "z": 2, "id": "b"},
                        {"op": "combine", "target": "a", "tools": ["b"], "operation": "join"})
    assert volume(only(timeline)) == pytest.approx(200 + 100, rel=1e-6)


def test_model_catalogue():
    from wolfcad.ai import models
    assert models.answers_in_cadquery("hf.co/numinousmuses/C3D-v0-gguf:latest", models.FORMAT_AUTO)
    assert not models.answers_in_cadquery("qwen3:14b", models.FORMAT_AUTO)
    assert models.answers_in_cadquery("qwen3:14b", models.FORMAT_CADQUERY)
    assert not models.answers_in_cadquery("c3d", models.FORMAT_JSON)
