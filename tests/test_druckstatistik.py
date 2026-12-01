# SPDX-License-Identifier: GPL-3.0-or-later
"""Druckstatistik: Rechnung, Zeiträume, Abholen vom Drucker und lokale Ablage."""

import math
from datetime import date, datetime

import pytest

from wolfcad.printing import print_stats as ps


def job(job_id="1", name="Teil", status="completed", day=(2026, 10, 15), seconds=3600.0, filament_mm=1000.0):
    return ps.Job(job_id, name, status, datetime(*day, 12).timestamp(), seconds, filament_mm)


RATES = ps.Rates(price_kg=20.0, density=1.24, diameter=1.75, power_w=250.0, price_kwh=0.40)


def test_cost_of_one_print():
    """1 m Filament 1,75 mm: 2,405 cm³, bei 1,24 g/cm³ also 2,98 g; 1 h bei 250 W sind 0,25 kWh."""
    cost = ps.cost_of(job(), RATES)
    volume = math.pi * 0.875 ** 2       # mm² × 1000 mm / 1000 = cm³
    assert cost.grams == pytest.approx(volume * 1.24)
    assert cost.material == pytest.approx(volume * 1.24 / 1000 * 20)
    assert cost.kwh == pytest.approx(0.25) and cost.electricity == pytest.approx(0.10)
    assert cost.total == pytest.approx(cost.material + 0.10)


def test_cost_matches_a_real_print():
    """Gegenprobe mit dem Slicer: 40228 mm ergaben dort 122,89 g bei Dichte 1,27 und 1,72 € bei 14 €/kg."""
    cost = ps.cost_of(job(filament_mm=40228.48), ps.Rates(price_kg=14.0, density=1.27))
    assert cost.grams == pytest.approx(122.89, abs=0.1) and cost.material == pytest.approx(1.72, abs=0.01)


@pytest.mark.parametrize("name,first,last", [
    ("Dieser Monat", date(2026, 3, 1), date(2026, 3, 15)), ("Letzter Monat", date(2026, 2, 1), date(2026, 2, 28)),
    ("Letzte 30 Tage", date(2026, 2, 14), date(2026, 3, 15)), ("Dieses Jahr", date(2026, 1, 1), date(2026, 3, 15)),
    ("Letztes Jahr", date(2025, 1, 1), date(2025, 12, 31))])
def test_period_limits(name, first, last):
    assert ps.period_range(name, date(2026, 3, 15)) == (first, last)


def test_last_month_over_new_year():
    assert ps.period_range("Letzter Monat", date(2026, 1, 10)) == (date(2025, 12, 1), date(2025, 12, 31))


def test_select_keeps_both_edge_days_and_drops_what_does_not_count():
    jobs = [job("a", day=(2026, 10, 1)), job("b", day=(2026, 10, 31)), job("c", day=(2026, 11, 1)), job("d", day=(2026, 9, 30)),
            job("running", status="in_progress"), job("nothing", status="cancelled", seconds=5.0, filament_mm=0.0),
            job("broken", status="cancelled", filament_mm=500.0)]
    assert {item.job_id for item in ps.select(jobs, date(2026, 10, 1), date(2026, 10, 31))} == {"a", "b", "broken"}
    assert len(ps.select(jobs, None, None)) == 5


def test_totals_and_cancelled_prints():
    jobs = [job("a"), job("b", status="cancelled", filament_mm=500.0)]
    whole = ps.total(jobs, RATES)
    assert whole.prints == 2 and whole.failed == 1
    assert whole.total == pytest.approx(ps.cost_of(jobs[0], RATES).total + ps.cost_of(jobs[1], RATES).total)
    assert whole.wasted == pytest.approx(ps.cost_of(jobs[1], RATES).total)


def test_grouping_by_part_and_month():
    jobs = [job("a", name="Halter"), job("b", name="Halter", day=(2026, 11, 2)), job("c", name="Klein", filament_mm=10.0)]
    parts = ps.by_part(jobs, RATES)
    assert [group.label for group in parts] == ["Halter", "Klein"] and parts[0].prints == 2     # teuerstes zuerst
    assert [group.label for group in ps.by_month(jobs, RATES)] == ["2026-11", "2026-10"]        # neuestes zuerst
    assert sum(group.total for group in parts) == pytest.approx(ps.total(jobs, RATES).total)


def test_records_from_the_printer():
    record = {"job_id": "000123", "filename": "Mappe/Körper2.gcode", "status": "completed", "start_time": 1793837238.0,
              "total_duration": 4622.1, "print_duration": 4552.7, "filament_used": 16205.8}
    item = ps.job_from_record(record)
    assert (item.job_id, item.name, item.seconds, item.filament_mm) == ("000123", "Körper2", 4622.1, 16205.8)
    assert ps.job_from_record({"filename": "x"}) is None
    assert ps.job_from_record({"job_id": 1, "start_time": None}) is None
    assert ps.job_from_record({"job_id": 1, "start_time": 5.0, "filament_used": None}).filament_mm == 0.0


class FakePrinter:
    """Gibt den Verlauf seitenweise, neueste zuerst, wie Moonraker."""

    def __init__(self, count):
        self.records = [{"job_id": str(count - i), "filename": f"t{i}.gcode", "status": "completed", "start_time": 1.7e9 - i * 1000,
                         "total_duration": 100.0, "filament_used": 10.0} for i in range(count)]
        self.calls = 0

    def get(self, path, limit, start, order):
        assert path == "/server/history/list" and order == "desc"
        self.calls += 1
        return {"count": len(self.records), "jobs": self.records[start:start + limit]}


def test_fetch_reads_all_pages_then_only_what_is_new():
    printer = FakePrinter(250)
    jobs = ps.fetch_jobs(printer, {})
    assert len(jobs) == 250 and printer.calls == 3
    printer.calls = 0
    printer.records.insert(0, {"job_id": "251", "filename": "neu.gcode", "status": "completed", "start_time": 1.8e9,
                               "total_duration": 1.0, "filament_used": 1.0})
    again = ps.fetch_jobs(printer, jobs)
    assert len(again) == 251
    assert printer.calls == 2       # erste Seite neu, zweite ganz bekannt: Rest wird nicht mehr abgefragt


def test_running_print_is_updated_when_it_finishes():
    printer = FakePrinter(1)
    printer.records[0].update(status="in_progress", filament_used=0.0)
    jobs = ps.fetch_jobs(printer, {})
    assert ps.select(jobs.values(), None, None) == []
    printer.records[0].update(status="completed", filament_used=500.0)
    jobs = ps.fetch_jobs(printer, jobs)
    assert ps.select(jobs.values(), None, None)[0].filament_mm == 500.0


def test_old_entries_survive_when_the_printer_forgets_them():
    known = {"old": job("old")}
    assert "old" in ps.fetch_jobs(FakePrinter(1), known)


def test_cache_roundtrip_and_damage(tmp_path):
    path = tmp_path / "ordner" / "verlauf.json"
    assert ps.load_cache(path) == {}
    jobs = {"a": job("a", name="Körper")}
    ps.save_cache(path, jobs)
    assert ps.load_cache(path) == jobs
    path.write_text("kaputt{")
    assert ps.load_cache(path) == {}


def test_csv_for_german_spreadsheets():
    lines = ps.csv_text([job(name="Körper; mit Semikolon")], RATES).splitlines()
    assert lines[0].startswith("Datum;Teil;Status") and len(lines) == 2
    assert '"Körper; mit Semikolon"' in lines[1] and "1,00" in lines[1] and ";fertig;" in lines[1]


@pytest.mark.parametrize("filename,name", [
    ("verteiler_PLA_3h1m17s.gcode", "verteiler"), ("Wolf.stl_PLA_12h15m19s.gcode", "Wolf"), ("Körper1.gcode", "Körper1"),
    ("Mappe/Halter_PETG-CF_45m3s.gcode", "Halter"), ("Teil_mit_Unterstrich.gcode", "Teil_mit_Unterstrich"),
    ("Riesig_PLA_1d2h.gcode", "Riesig"), ("ohne_endung", "ohne_endung")])
def test_slicer_additions_are_removed_from_the_part_name(filename, name):
    assert ps._part_name(filename) == name


def test_finished_but_useless_prints_count_as_lost_and_stay_in_the_total():
    jobs = [job("gut"), job("schlecht"), job("abbruch", status="cancelled", filament_mm=500.0)]
    plain, marked = ps.total(jobs, RATES), ps.total(jobs, RATES, {"schlecht"})
    assert marked.total == pytest.approx(plain.total)       # das Geld ist so oder so ausgegeben
    assert (marked.failed, marked.unusable) == (1, 1)
    assert marked.wasted == pytest.approx(plain.wasted + ps.cost_of(jobs[1], RATES).total)
    assert ps.by_part(jobs, RATES, {"schlecht"})[0].unusable == 1 and ps.by_month(jobs, RATES, {"schlecht"})[0].unusable == 1


def test_a_cancelled_print_is_not_counted_twice_if_marked():
    marked = ps.total([job("abbruch", status="cancelled")], RATES, {"abbruch"})
    assert marked.wasted == pytest.approx(marked.total) and (marked.failed, marked.unusable) == (1, 0)


def test_marks_are_kept_and_exported(tmp_path):
    path = ps.marks_path(tmp_path / "ordner" / "verlauf.json")
    assert ps.load_marks(path) == set()
    ps.save_marks(path, {"7", "3"})
    assert ps.load_marks(path) == {"3", "7"}
    path.write_text("kaputt{")
    assert ps.load_marks(path) == set()
    text = ps.csv_text([job("a"), job("b")], RATES, {"b"})
    assert text.splitlines()[0].endswith(";Unbrauchbar") and text.splitlines()[1].endswith(";") and text.splitlines()[2].endswith(";ja")

