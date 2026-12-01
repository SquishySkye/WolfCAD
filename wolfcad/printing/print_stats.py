# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Druckstatistik: Was haben die Drucke in einem Zeitraum gekostet?

Grundlage ist der Druckverlauf des Druckers (Moonraker `/server/history/list`). Er enthält auch Drucke, die nicht aus
WolfCAD stammen, und nennt, was wirklich verbraucht wurde: Bei einem abgebrochenen Druck zählt nur das Gedruckte.
Die Jobs werden lokal gemerkt, damit die Statistik auch ohne Drucker geht und alte Einträge nicht verloren gehen, wenn der
Drucker seinen Verlauf kürzt.

Grenze: Der Verlauf nennt nur die Filamentlänge, nicht das Material. Gerechnet wird daher mit einem Preis und einer Dichte
für alle Drucke; wer verschiedene Filamente mischt, bekommt einen Durchschnittswert.
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from . import costs

_PAGE = 100
UNFINISHED = "in_progress"      # läuft noch: Menge und Dauer stehen nicht fest, zählt deshalb nicht mit
STATUS_TEXT = {"completed": "fertig", "cancelled": "abgebrochen", "error": "Fehler", "klippy_shutdown": "Drucker aus",
               "klippy_disconnect": "Verbindung weg", "server_exit": "Dienst beendet", "interrupted": "unterbrochen",
               UNFINISHED: "läuft"}
FINE_STATUS = "completed"
# Zusatz von Creality Print: _Material_Dauer, z. B. _PLA_12h15m19s oder _PETG-CF_45m3s
_SLICER_SUFFIX = re.compile(r"_[A-Za-z][A-Za-z0-9+-]*_(?:\d+d)?(?:\d+h)?(?:\d+m)?(?:\d+s)?$")
PERIODS = ("Dieser Monat", "Letzter Monat", "Letzte 30 Tage", "Dieses Jahr", "Letztes Jahr", "Alles", "Eigener Zeitraum")


@dataclass(frozen=True)
class Job:
    job_id: str
    name: str
    status: str
    start: float        # Unix-Zeit
    seconds: float      # Gesamtdauer inklusive Aufheizen: Auch dann läuft der Strom
    filament_mm: float

    @property
    def day(self) -> date:
        return datetime.fromtimestamp(self.start).date()


@dataclass(frozen=True)
class Rates:
    price_kg: float = 20.0
    density: float = 1.24       # g/cm³ (PLA)
    diameter: float = 1.75      # mm
    power_w: float = costs.DEFAULT_POWER_W
    price_kwh: float = costs.DEFAULT_PRICE_KWH


@dataclass(frozen=True)
class Cost:
    grams: float
    hours: float
    kwh: float
    material: float
    electricity: float

    @property
    def total(self) -> float:
        return self.material + self.electricity


def job_from_record(record: dict) -> Job | None:
    """Job aus einem Eintrag des Druckers; unbrauchbare Einträge (ohne Kennung oder Zeit) fallen weg."""
    try:
        return Job(str(record["job_id"]), _part_name(str(record.get("filename", ""))), str(record.get("status", "")),
                   float(record["start_time"]), float(record.get("total_duration") or 0.0),
                   float(record.get("filament_used") or 0.0))
    except (KeyError, TypeError, ValueError):
        return None


def _part_name(filename: str) -> str:
    """Name des Teils für die Aufstellung. Creality Print hängt Material und Druckzeit an („verteiler_PLA_3h1m17s.gcode“);
    ohne diesen Zusatz fallen mehrere Drucke desselben Teils in der Aufstellung „Je Teil“ zusammen."""
    stem = filename.rsplit("/", 1)[-1]
    stem = re.sub(r"\.gcode$", "", stem, flags=re.I)
    stem = _SLICER_SUFFIX.sub("", stem)
    stem = re.sub(r"\.(stl|3mf|obj|step|stp)$", "", stem, flags=re.I)
    return stem or filename


def fetch_jobs(client, known: dict[str, Job], progress: Callable[[int, int], None] | None = None,
               cancelled: Callable[[], bool] = lambda: False) -> dict[str, Job]:
    """Holt den Verlauf seitenweise, neueste zuerst, und ergänzt `known`. Ist eine Seite schon ganz bekannt und abgeschlossen,
    steht auch alles Ältere fest: Dann endet die Abfrage früh, was bei hunderten Drucken viele Anfragen spart."""
    jobs = dict(known)
    start = 0
    while not cancelled():
        result = client.get("/server/history/list", limit=_PAGE, start=start, order="desc")
        page = [job for job in map(job_from_record, result.get("jobs", [])) if job is not None]
        settled = bool(page) and all(jobs.get(job.job_id) == job and job.status != UNFINISHED for job in page)
        jobs.update({job.job_id: job for job in page})
        start += _PAGE
        count = int(result.get("count", 0))
        if progress is not None:
            progress(min(start, count), count)
        if settled or not page or start >= count:
            break
    return jobs


def cost_of(job: Job, rates: Rates) -> Cost:
    """Filamentlänge -> Volumen -> Gewicht -> Preis; Dauer × Leistung × Strompreis."""
    volume_cm3 = math.pi * (rates.diameter / 2) ** 2 * job.filament_mm / 1000.0
    grams = volume_cm3 * rates.density
    hours = job.seconds / 3600.0
    kwh = hours * rates.power_w / 1000.0
    return Cost(grams, hours, kwh, grams / 1000.0 * rates.price_kg, kwh * rates.price_kwh)


def period_range(name: str, today: date) -> tuple[date, date] | None:
    """Erster und letzter Tag eines Zeitraums (beide eingeschlossen); None bedeutet ohne Grenze."""
    if name == "Dieser Monat":
        return today.replace(day=1), today
    if name == "Letzter Monat":
        last = today.replace(day=1) - timedelta(days=1)
        return last.replace(day=1), last
    if name == "Letzte 30 Tage":
        return today - timedelta(days=29), today
    if name == "Dieses Jahr":
        return today.replace(month=1, day=1), today
    if name == "Letztes Jahr":
        return date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
    return None


def select(jobs, first: date | None, last: date | None) -> list[Job]:
    """Abgeschlossene Drucke im Zeitraum, neueste zuerst. Abgebrochene zählen mit (nach ihrem echten Verbrauch), Einträge ohne
    Verbrauch und Dauer nicht: Das sind Fehlstarts, die weder Material noch nennenswert Strom kosten."""
    chosen = [job for job in jobs if job.status != UNFINISHED and (job.filament_mm > 0 or job.seconds > 60)
              and (first is None or job.day >= first) and (last is None or job.day <= last)]
    return sorted(chosen, key=lambda job: job.start, reverse=True)


@dataclass
class Group:
    """Summe mehrerer Drucke (ganzer Zeitraum, ein Teil oder ein Monat)."""
    label: str
    prints: int = 0
    failed: int = 0
    grams: float = 0.0
    hours: float = 0.0
    kwh: float = 0.0
    material: float = 0.0
    electricity: float = 0.0
    unusable: int = 0       # fertig geworden, vom Nutzer aber als unbrauchbar markiert
    wasted: float = 0.0     # Kosten aller Drucke, die nichts Brauchbares ergaben

    @property
    def total(self) -> float:
        return self.material + self.electricity

    def add(self, job: Job, rates: Rates, marked: bool = False) -> None:
        """`marked`: vom Nutzer als unbrauchbar markiert. Das Geld ist trotzdem ausgegeben, zählt also weiter zur Summe."""
        cost = cost_of(job, rates)
        self.prints += 1
        self.grams += cost.grams
        self.hours += cost.hours
        self.kwh += cost.kwh
        self.material += cost.material
        self.electricity += cost.electricity
        if job.status != FINE_STATUS:
            self.failed += 1
        elif marked:
            self.unusable += 1
        if job.status != FINE_STATUS or marked:
            self.wasted += cost.total


def total(jobs: list[Job], rates: Rates, unusable=frozenset()) -> Group:
    group = Group("Gesamt")
    for job in jobs:
        group.add(job, rates, job.job_id in unusable)
    return group


def _grouped(jobs: list[Job], rates: Rates, key, unusable) -> dict[str, Group]:
    groups: dict[str, Group] = {}
    for job in jobs:
        label = key(job)
        groups.setdefault(label, Group(label)).add(job, rates, job.job_id in unusable)
    return groups


def by_part(jobs: list[Job], rates: Rates, unusable=frozenset()) -> list[Group]:
    """Je Dateiname, teuerste zuerst."""
    return sorted(_grouped(jobs, rates, lambda job: job.name, unusable).values(), key=lambda group: group.total, reverse=True)


def by_month(jobs: list[Job], rates: Rates, unusable=frozenset()) -> list[Group]:
    """Je Kalendermonat, neueste zuerst."""
    return sorted(_grouped(jobs, rates, lambda job: job.day.strftime("%Y-%m"), unusable).values(), key=lambda g: g.label, reverse=True)


def csv_text(jobs: list[Job], rates: Rates, unusable=frozenset()) -> str:
    """Aufstellung für die Tabellenkalkulation: Semikolon und Dezimalkomma, wie es deutsche Programme erwarten."""
    def number(value: float) -> str:
        return f"{value:.2f}".replace(".", ",")

    out = io.StringIO()
    writer = csv.writer(out, delimiter=";")
    writer.writerow(["Datum", "Teil", "Status", "Dauer (h)", "Filament (g)", "Strom (kWh)", "Material (€)", "Strom (€)", "Gesamt (€)", "Unbrauchbar"])
    for job in jobs:
        cost = cost_of(job, rates)
        writer.writerow([job.day.isoformat(), job.name, STATUS_TEXT.get(job.status, job.status), number(cost.hours),
                         number(cost.grams), number(cost.kwh), number(cost.material), number(cost.electricity), number(cost.total),
                         "ja" if job.job_id in unusable else ""])
    return out.getvalue()


# --- lokale Ablage ----------------------------------------------------------------------------------------------------

def cache_path() -> Path:
    """Im Zustandsordner (XDG_STATE_HOME), den die Fenstertests abschotten: Sie dürfen den echten Verlauf nicht anfassen."""
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
    return Path(base) / "wolfcad" / "druckverlauf.json"


def load_cache(path: Path) -> dict[str, Job]:
    """Gemerkte Jobs je Drucker-unabhängig; eine fehlende oder beschädigte Datei heißt nur: von vorn abfragen."""
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
        return {entry["job_id"]: Job(**entry) for entry in entries}
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def _write_json(path: Path, data) -> None:
    """Schreibt erst in eine Nebendatei und tauscht dann: Ein Absturz mittendrin lässt die alte Datei heil."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name)
    with os.fdopen(handle, "w", encoding="utf-8") as target:
        json.dump(data, target, ensure_ascii=False)
    os.replace(temporary, path)


def save_cache(path: Path, jobs: dict[str, Job]) -> None:
    _write_json(path, [asdict(job) for job in jobs.values()])


def marks_path(cache: Path) -> Path:
    """Die Markierungen liegen neben dem Verlauf, aber getrennt: Sie stammen vom Nutzer und lassen sich nicht neu abholen."""
    return cache.with_name("druckverlauf_unbrauchbar.json")


def load_marks(path: Path) -> set[str]:
    try:
        return {str(entry) for entry in json.loads(path.read_text(encoding="utf-8"))}
    except (OSError, ValueError, TypeError):
        return set()


def save_marks(path: Path, marks: set[str]) -> None:
    _write_json(path, sorted(marks))
