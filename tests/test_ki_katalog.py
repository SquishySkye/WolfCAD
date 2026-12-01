# SPDX-License-Identifier: GPL-3.0-or-later
"""Bauteil-Katalog: Jedes Teil entsteht mit echter Geometrie, auch aus knappen oder falschen Modellantworten."""

import json
import math

import pytest
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps

from wolfcad.ai import catalog as ca
from wolfcad.ai import plan as pl
from wolfcad.core import features as ft
from wolfcad.core import solids
from wolfcad.core.timeline import Timeline


def volume(shape) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return props.Mass()


# Eine Hülle braucht die Maße ihres Geräts; alle anderen Teile haben brauchbare Vorgaben
_REQUIRED = {"device_case": {"laenge": 134, "breite": 74, "hoehe": 21}}


def build(request: str, **params):
    """Wie im Seitenfeld: Modellantwort lesen, Generator ausführen. Liefert (Timeline, Auswahl)."""
    key = params.pop("part", None)
    choice = ca.read_choice(json.dumps({"part": key, "params": params}), request)
    timeline = Timeline()
    choice.part.build(pl.PlanBuilder(timeline), choice.values)
    assert not timeline.errors, timeline.errors
    return timeline, choice


def bounds(timeline, index=0):
    return pl.bounds_of(list(timeline.state.bodies.values())[index])


def all_variants():
    for key, part in ca.PARTS.items():
        names = list(part.choices)
        options = [{names[0]: value} for value in part.choices[names[0]]] if names else [{}]
        for option in options:
            yield key, option


@pytest.mark.parametrize("key,option", list(all_variants()))
def test_every_part_builds_valid_bodies_from_its_defaults(key, option):
    words = ca.PARTS[key].words[0]      # das Teil muss in der Beschreibung genannt sein, sonst gilt es als nicht verstanden
    timeline, _ = build(words, part=key, **option, **_REQUIRED.get(key, {}))
    assert timeline.state.bodies
    assert all(ft.is_valid(shape) and volume(shape) > 0 for shape in timeline.state.bodies.values())


@pytest.mark.parametrize("text,key", [
    ("ich will einen ventilator", "fan"), ("Tischventilator", "fan"), ("Lüfterrad", "fan"), ("Stifthalter sechseckig", "container"),
    ("U-Profil 100 lang", "profile"), ("Abstandshülse", "sleeve"), ("L-förmiges Blech als Winkel", "bracket"),
    ("Zahnrad mit 30 Zähnen", "gear"), ("Grundplatte", "plate"), ("M6 Schraube", "bolt"), ("ein Gehäuse für ein Netzteil", "enclosure"),
])
def test_part_is_recognised_from_the_words_even_if_the_model_refuses(text, key):
    """Das Modell lieferte in Tests oft nichts Brauchbares; die Wörter des Nutzers reichen dann."""
    assert ca.read_choice('{"part": null}', text).part.key == key
    assert ca.read_choice("Unsinn", text).part.key == key


def test_users_word_beats_a_wrong_model_guess_and_its_sizes():
    choice = ca.read_choice('{"part": "flange", "params": {"durchmesser": 5}}', "ein Zahnrad")
    assert choice.part.key == "gear" and not choice.stated


def test_unknown_object_is_not_faked():
    assert ca.read_choice('{"part": null}', "ein Drache") is None
    assert ca.read_choice('{"part": "dragon"}', "ein Drache") is None


@pytest.mark.parametrize("text,model", [
    ("ein Drache", "plate"), ("Seifenschale", "container"), ("Handyhalter", "bracket"), ("Kabelhalter", "bracket"),
    ("Halterung für einen Monitor", "bracket"), ("Halter für meine Kopfhörer", "bracket"), ("eine Vogeltränke", "flange")])
def test_the_nearest_part_is_not_built_when_something_else_was_named(text, model):
    """Nutzerfall: Sprachmodelle greifen zum Nächstbesten. Lieber ablehnen als einen Winkel statt eines Handyhalters bauen."""
    assert ca.read_choice(json.dumps({"part": model, "params": {"laenge": 90}}), text) is None


@pytest.mark.parametrize("model", ["bracket", "flange", None])
def test_drink_holder_is_never_a_bracket_or_flange(model):
    """Der gemeldete Fehler: „Getränkehalter“ wurde zum Winkel (Wortende „halter“) oder Flansch (Wahl des Modells)."""
    assert ca.read_choice(json.dumps({"part": model}), "getränkehalter").part.key == "drink_holder"


def test_drink_holder_holds_a_drink():
    timeline, _ = build("Getränkehalter", part="drink_holder", durchmesser=72, hoehe=70, wand=3)
    shape = only_valid(timeline)
    assert not inside(shape, (0, 0, 40)) and inside(shape, (0, 0, 1.5)) and inside(shape, (37.5, 0, 30))    # hohl, Boden, Wand
    assert not inside(shape, (0, 35.9, 40))     # die Wandplatte ragt nicht in den Platz für das Getränk
    assert not inside(shape, (39 + 6.75, 39, 36.5))         # Schraubenloch rechts, außerhalb des Bechers
    assert inside(shape, (39 + 3, 39, 36.5))
    timeline, choice = build("Getränkehalter für den Tisch", part="drink_holder", griff=20)
    assert choice.values["befestigung"] == "stand"
    shape = only_valid(timeline)
    assert not inside(shape, (0, -37.5, 60)) and inside(shape, (0, 37.5, 60))   # Henkelschlitz nur vorn


def test_bad_sizes_fall_back_to_defaults_and_are_reported():
    choice = ca.read_choice('{"part": "plate", "params": {"laenge": -5, "breite": "groß", "dicke": 3}}', "Platte")
    assert choice.values["dicke"] == 3 and len(choice.problems) == 2 and "laenge" not in choice.stated


def test_defaults_grow_with_the_stated_size():
    """„Flansch Ø300“ muss gehen, ohne dass Nabe und Lochkreis genannt werden."""
    timeline, choice = build("Flansch", part="flange", durchmesser=300)
    assert bounds(timeline)[1][0] == pytest.approx(150, abs=1e-3)
    assert choice.values["lochkreis"] == pytest.approx(240)
    assert choice.values["loecher"] == 6        # Anzahlen wachsen nicht mit


def test_fan_is_a_complete_fan_at_the_stated_size():
    timeline, choice = build("Ventilator", part="fan", durchmesser=300, fluegel=6)
    assert choice.values["art"] == "standventilator"
    assert len(timeline.state.bodies) == 4      # Rotor, Motor, Gitter, Fuß
    tops = [pl.bounds_of(shape)[1][2] for shape in timeline.state.bodies.values()]
    assert min(pl.bounds_of(shape)[0][2] for shape in timeline.state.bodies.values()) == pytest.approx(0, abs=1e-3)
    assert max(tops) > 450                      # Achse auf Höhe (mitgewachsen) plus halbes Gitter


def test_fan_blades_are_twisted_and_counted():
    timeline, _ = build("Lüfterrad", part="fan", fluegel=4, durchmesser=200)
    rotor = next(iter(timeline.state.bodies.values()))
    low, high = pl.bounds_of(rotor)
    assert high[0] == pytest.approx(100, abs=2) and high[2] - low[2] > 10    # Flügel stehen schräg, nicht flach
    pattern = next(step for step in timeline.features if isinstance(step, solids.CircularPattern))
    assert pattern.count == 4


def test_fan_does_not_move_an_existing_model():
    timeline = Timeline()
    timeline.add(solids.Box(length=10, width=10, height=10, center_x=900, operation="Neuer Körper"))
    choice = ca.read_choice('{"part": "fan"}', "Ventilator")
    choice.part.build(pl.PlanBuilder(timeline), choice.values)
    assert pl.bounds_of(timeline.state.bodies["Körper1"])[1] == pytest.approx((905, 5, 10), abs=1e-3)


def test_sizes_arrive_in_the_geometry():
    timeline, _ = build("U-Profil", part="profile", laenge=100, breite=40, hoehe=25, dicke=3)
    assert volume(next(iter(timeline.state.bodies.values()))) == pytest.approx((40 * 3 + 2 * 22 * 3) * 100, rel=1e-6)
    timeline, _ = build("Hülse", part="sleeve", aussen=12, innen=6, laenge=20)
    assert volume(next(iter(timeline.state.bodies.values()))) == pytest.approx(math.pi * (36 - 9) * 20, rel=1e-4)
    timeline, _ = build("Stifthalter", part="container", durchmesser=80, hoehe=100, wand=3, ecken=6)
    assert sum(1 for f in ft.faces_of(next(iter(timeline.state.bodies.values())))) == 6 + 6 + 3     # außen, innen, Boden außen und innen, Rand
    timeline, _ = build("Platte", part="plate", laenge=100, breite=60, dicke=6, bohrung=6, randabstand=10, spalten=2, reihen=2)
    assert volume(next(iter(timeline.state.bodies.values()))) == pytest.approx(36000 - 4 * math.pi * 9 * 6, rel=1e-4)
    timeline, _ = build("Winkel", part="bracket", schenkel1=60, schenkel2=40, breite=30, dicke=4, bohrungen=0)
    assert volume(next(iter(timeline.state.bodies.values()))) == pytest.approx((60 * 4 + 4 * 36) * 30, rel=1e-6)


@pytest.mark.parametrize("key,params,needle", [
    ("flange", {"durchmesser": 100, "nabe": 120}, "Nabe"),
    ("sleeve", {"aussen": 10, "innen": 20}, "Innendurchmesser"),
    ("container", {"durchmesser": 10, "wand": 9, "hoehe": 20}, "Wand"),
])
def test_impossible_sizes_are_explained(key, params, needle):
    choice = ca.read_choice(json.dumps({"part": key, "params": params}), ca.PARTS[key].words[0])
    with pytest.raises(pl.PlanError, match=needle):
        choice.part.build(pl.PlanBuilder(Timeline()), choice.values)


def test_form_and_kind_come_from_the_words():
    assert ca.read_choice("", "T-Profil 50 lang").values["form"] == "t"
    assert ca.read_choice("", "Propeller").values["art"] == "lüfterrad"
    assert "Vorgabe" in ca.summary(ca.read_choice('{"part":"plate","params":{"laenge":90}}', "Platte"))


def test_prompt_names_every_part():
    text = ca.system_prompt()
    assert all(f'"{key}"' in text for key in ca.PARTS)


# --- Lüfteradapter, Zahnradmechanismus, Regalhalter, Elektrikbox ---------------------------------------------------------

def inside(shape, point) -> bool:
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.TopAbs import TopAbs_IN
    from OCP.gp import gp_Pnt
    classifier = BRepClass3d_SolidClassifier(shape, gp_Pnt(*point), 1e-6)
    return classifier.State() == TopAbs_IN


def body(timeline, index=0):
    return list(timeline.state.bodies.values())[index]


def test_fan_adapter_120_to_80():
    timeline, _ = build("Lüfteradapter", part="fan_adapter", luefter1=120, luefter2=80, laenge=40, wand=2, flansch=3)
    shape = only_valid(timeline)
    low, high = pl.bounds_of(shape)
    assert high[0] == pytest.approx(60, abs=1e-3) and high[2] == pytest.approx(3 + 40 + 3, abs=1e-3)
    assert not inside(shape, (0, 0, 1.5)) and not inside(shape, (0, 0, 23)) and not inside(shape, (0, 0, 44.5))     # Luft geht durch
    assert inside(shape, (58, 0, 1.5))                  # Platte steht
    assert not inside(shape, (52.5, 52.5, 1.5)) and inside(shape, (45, 45, 1.5))        # Norm-Lochabstand 105 unten
    assert not inside(shape, (35.75, 35.75, 44.5))      # Norm-Lochabstand 71,5 oben


def only_valid(timeline):
    assert not timeline.errors and len(timeline.state.bodies) == 1, list(timeline.state.bodies)
    shape = body(timeline)
    assert ft.is_valid(shape)
    return shape


def test_fan_adapter_to_hose_with_offset():
    timeline, choice = build("Lüfter auf Schlauch", part="fan_adapter", ausgang="schlauch", luefter1=120, schlauch=50, stutzen=30,
                             laenge=60, wand=2, flansch=3, versatz_x=15)
    shape = only_valid(timeline)
    assert pl.bounds_of(shape)[1][2] == pytest.approx(3 + 60 + 30, abs=1e-3)
    assert not inside(shape, (15, 0, 80)) and inside(shape, (15 + 24, 0, 80))           # Stutzen hohl, Wand 2 mm
    assert choice.values["luefter1"] == 120


def test_fan_adapter_keeps_the_screws_size_with_a_big_fan():
    assert ca.read_choice('{"part":"fan_adapter","params":{"luefter1":200}}', "Adapter").values["schraube"] == 4.3


def test_gears_mesh_without_touching():
    """Der eigentliche Prüfstein: Zähne stehen in Lücken. Drehte man ein Rad falsch, überlappten sich die Zähne deutlich."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    for teeth1, teeth2, teeth3 in ((15, 30, 0), (12, 25, 0), (17, 23, 11), (20, 20, 20)):
        timeline, _ = build("Getriebe", part="gear_train", zaehne1=teeth1, zaehne2=teeth2, zaehne3=teeth3, modul=2, breite=10,
                            bohrung=5, grundplatte=0)
        bodies = list(timeline.state.bodies.values())
        assert len(bodies) == (3 if teeth3 else 2)
        for first, second in zip(bodies, bodies[1:]):
            shared = BRepAlgoAPI_Common(first, second).Shape()
            assert volume(shared) < 1.0, (teeth1, teeth2, teeth3, volume(shared))
            low_a, high_a = pl.bounds_of(first)
            low_b, high_b = pl.bounds_of(second)
            assert high_a[0] > low_b[0], "Die Köpfe müssen in die Lücken des Nachbarn reichen"


def test_gear_centre_distance_and_plate():
    timeline, _ = build("Getriebe", part="gear_train", zaehne1=15, zaehne2=45, modul=2, breite=10, bohrung=5, grundplatte=1, plattendicke=5)
    gears = [step for step in timeline.features if step.KIND == "Zahnrad"]
    assert gears[1].center_x - gears[0].center_x == pytest.approx(2 * (15 + 45) / 2)
    assert len(timeline.state.bodies) == 3
    base = list(timeline.state.bodies.values())[-1]
    assert inside(base, (0, 0, 8)) and inside(base, (60, 0, 8))     # Achsen stehen in den Rädern


def test_shelf_bracket_is_recognised_and_built():
    assert ca.read_choice("", "einfach ne halterung für ein regal").part.key == "shelf_bracket"
    timeline, _ = build("Regalhalter", part="shelf_bracket", tiefe=200, hoehe=150, breite=40, dicke=5, loecher_wand=2, loecher_regal=3, bohrung=5)
    shape = only_valid(timeline)
    low, high = pl.bounds_of(shape)
    assert (high[0], high[2]) == pytest.approx((200, 150), abs=1e-3) and low[1] == pytest.approx(-20, abs=1e-3)
    assert not inside(shape, (2.5, 0, 7.5))              # unterstes Wandloch
    assert inside(shape, (2.5, 10, 7.5))                 # daneben volles Material
    assert inside(shape, (20, 17.5, 130))                # Rippe an der Seite
    assert not inside(shape, (20, 0, 130))               # Mitte frei für Schrauben


BOX = dict(part="electric_box", laenge=150, breite=100, hoehe=60, wand=2.5, schraube=3)


@pytest.mark.parametrize("side,point,opposite", [
    ("vorne", (0, -48.75, 30), (0, 48.75, 30)), ("hinten", (0, 48.75, 30), (0, -48.75, 30)),
    ("links", (-73.75, 0, 30), (73.75, 0, 30)), ("rechts", (73.75, 0, 30), (-73.75, 0, 30))])
def test_box_openings_land_in_exactly_the_named_wall(side, point, opposite):
    timeline, _ = build("Elektrikbox", **BOX, ausgaenge=[{"seite": side, "durchmesser": 20, "z": 30}])
    tub = body(timeline)
    assert ft.is_valid(tub)
    assert not inside(tub, point), "Die Öffnung fehlt in der genannten Wand"
    assert inside(tub, opposite), "Die gegenüberliegende Wand muss heil bleiben"


@pytest.mark.parametrize("side,x_or_y,wrong", [("vorne", (40, -48.75), (-40, -48.75)), ("hinten", (40, 48.75), (-40, 48.75)),
                                               ("links", (-73.75, 20), (-73.75, -20)), ("rechts", (73.75, 20), (73.75, -20))])
def test_box_opening_position_and_height_have_the_stated_sign(side, x_or_y, wrong):
    """Nicht spiegeln: Position +40 liegt wirklich auf der positiven Seite, z = 15 wirklich unten."""
    along = 40 if side in ("vorne", "hinten") else 20
    timeline, _ = build("Elektrikbox", **BOX, ausgaenge=[{"seite": side, "durchmesser": 16, "position": along, "z": 15}])
    tub = body(timeline)
    assert not inside(tub, (*x_or_y, 15))
    assert inside(tub, (*wrong, 15)) and inside(tub, (*x_or_y, 45))


def test_box_rectangular_opening_count_lid_and_ears():
    timeline, _ = build("Elektrikbox", **BOX, laschen=1, ausgaenge=[
        {"seite": "rechts", "form": "eckig", "breite": 30, "hoehe": 15, "z": 30},
        {"seite": "vorne", "durchmesser": 20, "anzahl": 3, "z": 30},
        {"seite": "deckel", "form": "eckig", "breite": 45, "hoehe": 45}])
    tub, lid = list(timeline.state.bodies.values())
    assert ft.is_valid(tub) and ft.is_valid(lid)
    assert not inside(tub, (73.75, 14, 36)) and inside(tub, (73.75, 16, 30)) and inside(tub, (73.75, 0, 38))
    for x in (-37.5, 0, 37.5):
        assert not inside(tub, (x, -48.75, 30))
    assert not inside(lid, (0, 110, 1.25)) and inside(lid, (30, 110, 1.25))    # Deckelöffnung liegt im Deckel
    assert pl.bounds_of(tub)[1][0] > 75 + 5                                     # Laschen stehen über


@pytest.mark.parametrize("opening,needle", [
    ({"seite": "vorne", "durchmesser": 500}, "passt"), ({"seite": "oben", "durchmesser": 10}, "Unbekannte Seite"),
    ({"seite": "vorne", "durchmesser": 10, "position": 70}, "Schraubdom|passt nicht"), ({"seite": "vorne"}, "durchmesser"),
    ({"seite": "vorne", "form": "eckig", "breite": 10}, "hoehe"), ({"seite": "vorne", "durchmesser": 10, "z": 1}, "Höhe"),
    ("Loch", "Objekt")])
def test_box_refuses_what_does_not_fit(opening, needle):
    choice = ca.read_choice(json.dumps({**{"part": "electric_box"}, "params": {"laenge": 150, "breite": 100, "hoehe": 60, "ausgaenge": [opening]}}), "Elektrikbox")
    with pytest.raises(pl.PlanError, match=needle):
        choice.part.build(pl.PlanBuilder(Timeline()), choice.values)


@pytest.mark.parametrize("text,key", [
    ("spezieller Lüfteradapter 120 auf 80", "fan_adapter"), ("Lüfter Adapter", "fan_adapter"), ("Zahnrad Mechanismus", "gear_train"),
    ("zwei Zahnräder", "gear_train"), ("Getriebe 1:3", "gear_train"), ("Regalhalter", "shelf_bracket"), ("Elektrikbox", "electric_box"),
    ("Verteilerdose mit Kabelausgängen", "electric_box"), ("Elektro Box", "electric_box")])
def test_your_parts_are_recognised_by_their_words(text, key):
    assert ca.guess_part(text).key == key


def test_summary_lists_the_openings():
    choice = ca.read_choice('{"part":"electric_box","params":{"ausgaenge":[{"seite":"links","durchmesser":16,"anzahl":2}]}}', "Box mit Ausgängen")
    assert "Ausgang links: 2 × rund" in ca.summary(choice)


def test_model_stays_right_when_the_text_also_names_another_part():
    """Fund aus dem echten Test: „Getriebe auf einer Grundplatte“ wurde wegen des längeren Worts zur Platte."""
    reply = '{"part":"gear_train","params":{"zaehne1":16,"zaehne2":48,"modul":1.5}}'
    choice = ca.read_choice(reply, "Zahnrad Mechanismus mit Übersetzung 1:3, auf einer Grundplatte")
    assert choice.part.key == "gear_train" and choice.values["zaehne2"] == 48


def test_hose_is_not_dropped_when_the_model_omits_the_kind():
    """Fund aus dem echten Test: Das Modell nannte Schlauchmaße, aber nicht die Art."""
    assert ca.read_choice('{"part":"fan_adapter","params":{"luefter1":140,"schlauch":60}}', "Adapter").values["ausgang"] == "schlauch"
    assert ca.read_choice('{"part":"fan_adapter","params":{"luefter1":140}}', "Adapter auf Schlauch").values["ausgang"] == "schlauch"
    assert ca.read_choice('{"part":"fan_adapter","params":{"luefter1":120,"luefter2":80}}', "Adapter").values["ausgang"] == "lüfter"


# --- Hülle für ein Gerät, Figuren -------------------------------------------------------------------------------------

@pytest.mark.parametrize("text,device", [
    ("mach mir ein case für einen nintendo 3ds", "Nintendo 3DS"), ("Hülle für 3DS XL", "Nintendo 3DS XL"),
    ("Etui für den New 3DS", "New Nintendo 3DS"), ("Schutzhülle Switch OLED", "Nintendo Switch OLED"),
    ("new nintendo 3ds xl case", "New Nintendo 3DS XL")])
def test_device_is_not_ignored(text, device):
    """Der Nutzerfall: Selbst wenn das Modell „Gehäuse“ antwortet, bleibt das Gerät maßgeblich."""
    choice = ca.read_choice('{"part":"enclosure","params":{"laenge":100}}', text)
    assert choice.part.key == "device_case" and choice.values["geraet"].title == device
    assert device in ca.summary(choice)


def _closed_device_fits(timeline, device_l, device_w, device_h, play):
    """Stellt ein Gerät als Block in beide Taschen: Es darf mit keinem Teil überlappen, und viel Luft darf auch nicht bleiben."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    tub, lid = list(timeline.state.bodies.values())
    floor = 2.4
    block = BRepPrimAPI_MakeBox(gp_Pnt(-device_l / 2, -device_w / 2, floor), device_l, device_w, device_h).Shape()
    assert volume(BRepAlgoAPI_Common(tub, block).Shape()) < 1e-6, "Gerät stößt im Unterteil an"
    low, high = pl.bounds_of(tub)
    assert high[0] - low[0] == pytest.approx(device_l + 2 * play + 2 * 2.4, abs=1e-3)
    assert high[1] - low[1] == pytest.approx(device_w + 2 * play + 2 * 2.4, abs=1e-3)
    low_lid, high_lid = pl.bounds_of(lid)
    depth_tub = (device_h + play) * 0.6
    depth_lid = (device_h + play) * 0.4
    assert high_lid[2] - low_lid[2] == pytest.approx(2.4 + depth_lid, abs=1e-3)
    assert depth_tub + depth_lid == pytest.approx(device_h + play)      # geschlossen genau Gerät plus Spiel
    return tub, lid


def test_3ds_case_really_fits_a_3ds():
    timeline, choice = build("case für einen nintendo 3ds", part="device_case")
    assert (choice.values["laenge"], choice.values["breite"], choice.values["hoehe"]) == (134.0, 74.0, 21.0)
    assert len(timeline.state.bodies) == 2
    tub, lid = _closed_device_fits(timeline, 134, 74, 21, 0.5)
    assert ft.is_valid(tub) and ft.is_valid(lid)
    assert inside(tub, (68.5, 0, 5)) and not inside(tub, (0, 0, 5))         # Wand steht, Tasche ist leer
    offset = 74 + 1 + 4.8 + 10
    assert not inside(lid, (0, offset, 4)) and inside(lid, (0, offset, 1))  # Deckel: hohl über dem Boden


def test_lid_recess_fits_the_rim():
    """Der Deckel geht nur auf den Rand, wenn seine Stufe breiter ist als der Rand."""
    timeline, _ = build("case für einen nintendo 3ds", part="device_case")
    tub, lid = list(timeline.state.bodies.values())
    offset = 74 + 1 + 4.8 + 10
    rim_outer = (134 + 1) / 2 + 1.2
    top_tub = 2.4 + 21.5 * 0.6
    assert inside(tub, (rim_outer - 0.2, 0, top_tub + 1)) and not inside(tub, (rim_outer + 0.2, 0, top_tub + 1))
    top_lid = 2.4 + 21.5 * 0.4
    assert not inside(lid, (rim_outer + 0.1, offset, top_lid - 0.5)) and inside(lid, (rim_outer + 0.4, offset, top_lid - 0.5))


@pytest.mark.parametrize("text", ["Hülle für meinen Taschenrechner", "case für meine Kamera", "Etui für die Brille", "Schutzhülle fürs Lineal"])
def test_sleeve_words_win_even_if_the_device_is_unknown(text):
    """Das Muster prüft ein unbekanntes Gerät: Ein Case darf auch dann nicht zum leeren Gehäuse werden."""
    assert ca.read_choice('{"part":"enclosure","params":{"laenge":100}}', text).part.key == "device_case"


def test_stated_sizes_beat_the_list_and_unknown_devices_ask():
    choice = ca.read_choice('{"part":"device_case","params":{"laenge":140}}', "Hülle für 3DS")
    assert choice.values["laenge"] == 140 and choice.values["breite"] == 74
    unknown = ca.read_choice('{"part":"device_case"}', "Hülle für meinen Taschenrechner")
    with pytest.raises(pl.PlanError, match="Maße nicht"):
        unknown.part.build(pl.PlanBuilder(Timeline()), unknown.values)
    timeline, _ = build("Hülle für meinen Taschenrechner", part="device_case", laenge=160, breite=80, hoehe=18)
    assert len(timeline.state.bodies) == 2


def test_enclosure_stays_when_no_device_is_meant():
    assert ca.read_choice('{"part":"enclosure"}', "ein Gehäuse 100x60x40").part.key == "enclosure"
    assert ca.read_choice('{"part":"electric_box"}', "Elektrikbox mit Ausgängen").part.key == "electric_box"


@pytest.mark.parametrize("text,kind", [("Gandalf", "zauberer"), ("eine Figur von Gandalf, 15 cm", "zauberer"), ("Zauberer", "zauberer"),
                                       ("Menschfigur", "mensch")])
def test_figure_is_one_printable_body(text, kind):
    timeline, choice = build(text, part="figure", hoehe=150)
    assert choice.values["art"] == kind
    shape = only_valid(timeline)
    low, high = pl.bounds_of(shape)
    assert low[2] == pytest.approx(0, abs=1e-3) and high[2] == pytest.approx(150, rel=0.06)
    assert volume(shape) > 0


# --- Wann der Katalog bauen darf -----------------------------------------------------------------------------------

def _wishes(reply: dict, request: str) -> list:
    text = json.dumps(reply)
    choice = ca.read_choice(text, request)
    assert choice is not None
    return ca.uncovered_wishes(text, choice, request)


def test_catalog_part_without_extras_may_build():
    assert _wishes({"part": "gear", "params": {"zaehne": 30}, "extras": []}, "Zahnrad mit 30 Zähnen") == []


def test_model_named_extras_keep_the_catalog_from_building():
    assert _wishes({"part": "gear", "params": {"zaehne": 30}, "extras": ["Griff"]}, "Zahnrad mit 30 Zähnen und Griff") == ["Griff"]


def test_stated_size_without_parameter_counts_as_a_wish():
    # Das Modell vergisst die Platte; die 100 aus dem Text verrät sie trotzdem
    assert "100 mm" in _wishes({"part": "gear", "params": {"zaehne": 30}, "extras": []}, "Zahnrad mit 30 Zähnen auf Platte 100x100x5")


def test_generic_word_does_not_overrule_the_model_saying_no():
    assert _wishes({"part": None}, "Halter") == ["Halter"]


def test_specific_word_still_wins_when_the_model_says_no():
    assert _wishes({"part": None}, "Zahnrad") == []
