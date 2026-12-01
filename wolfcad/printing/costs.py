# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Was ein Druck kostet: Material aus dem G-Code des Slicers, Strom aus Druckzeit, Leistung und Strompreis.

Die Materialkosten rechnet der Slicer selbst (Menge × Preis aus dem Filamentprofil, inklusive Abfall beim Farbwechsel),
deshalb werden sie nur gelesen. Der Strom ist eine Schätzung: Die mittlere Leistung schwankt je nach Bett- und
Kammertemperatur und lässt sich am genauesten mit einem Steckdosen-Messgerät bestimmen.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

DEFAULT_POWER_W = 250.0
DEFAULT_PRICE_KWH = 0.35
_TIME_PART = re.compile(r"(\d+(?:\.\d+)?)\s*([dhms])")
_SECONDS = {"d": 86400.0, "h": 3600.0, "m": 60.0, "s": 1.0}


def duration_hours(text: str) -> float | None:
    """Druckzeit aus dem G-Code („1d 2h 3m 4s“) in Stunden; None, wenn nichts lesbar ist."""
    parts = _TIME_PART.findall(text or "")
    if not parts:
        return None
    return sum(float(number) * _SECONDS[unit] for number, unit in parts) / 3600.0


def total_of(text: str) -> float | None:
    """Summe einer G-Code-Angabe; mehrere Filamente stehen dort als „1.20, 0.35“. None, wenn nichts lesbar ist."""
    numbers = re.findall(r"\d+(?:\.\d+)?", text or "")
    return sum(float(number) for number in numbers) if numbers else None


@dataclass(frozen=True)
class PrintCost:
    material: float | None      # € laut Slicer; None, wenn der G-Code keine Angabe enthält
    electricity: float | None   # €; None ohne lesbare Druckzeit
    hours: float | None
    kwh: float | None

    @property
    def total(self) -> float | None:
        known = [value for value in (self.material, self.electricity) if value is not None]
        return sum(known) if known else None


def estimate(info: dict, power_w: float, price_kwh: float) -> PrintCost:
    """Kosten aus den Angaben von `gcode.Toolpath.info` und den Stromwerten des Nutzers."""
    hours = duration_hours(info.get("Druckzeit", ""))
    kwh = hours * power_w / 1000.0 if hours is not None else None
    return PrintCost(total_of(info.get("Kosten", "")), kwh * price_kwh if kwh is not None else None, hours, kwh)


def _euro(value: float) -> str:
    return f"{value:.2f} €".replace(".", ",")


def describe(cost: PrintCost) -> str:
    """Eine Zeile für die Anzeige. Ein Material-Preis von 0 heißt: im Filamentprofil ist kein Preis eingetragen."""
    parts = []
    if cost.material is None:
        parts.append("Material: keine Angabe im G-Code")
    elif cost.material == 0:
        parts.append("Material: kein Preis im Filamentprofil")
    else:
        parts.append(f"Material {_euro(cost.material)}")
    if cost.electricity is not None:
        parts.append(f"Strom {_euro(cost.electricity)} ({f'{cost.kwh:.2f}'.replace('.', ',')} kWh)")
    text = "  +  ".join(parts)
    if cost.total is not None and cost.material and cost.electricity is not None:
        text += f"  =  {_euro(cost.total)}"
    return text
