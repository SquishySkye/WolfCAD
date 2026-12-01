# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Modellauswahl des KI-Entwurfs: empfohlene Modelle und die Antwortform je Modell."""

from __future__ import annotations

import re
from dataclasses import dataclass

# Antwortformen (Einstellung): automatisch nach Modellname, oder von Hand erzwungen
FORMAT_AUTO, FORMAT_JSON, FORMAT_CADQUERY = "auto", "json", "cadquery"
FORMATS = {FORMAT_AUTO: "Automatisch", FORMAT_JSON: "Bauplan (JSON)", FORMAT_CADQUERY: "CadQuery-Code"}
# Modelle, die auf CadQuery trainiert sind, antworten nur in dieser Form sinnvoll
_CADQUERY_NAMES = re.compile(r"c3d|cad[-_ ]?coder|cadquery|text-?to-?cad", re.I)
# Obergrenze einer Antwort in Tokens: Ein Modell, das sich in Wiederholungen verfängt, soll nicht ewig schreiben.
# Gedanken zählen mit: Im Test reichten 2500 nicht, das Modell dachte sich leer und lieferte gar keinen Plan.
MAX_REPLY_TOKENS = 12000
# Mit Denkphase passt die Rechnung nicht in den üblichen Kontext (im Test rund 4000 Tokens allein an Gedanken)
THINKING_CONTEXT = 16384


@dataclass(frozen=True)
class Recommended:
    name: str           # Name für `ollama pull`
    size_gb: float
    license: str
    note: str


# Die Modelle bestimmen im Normalfall nur Teil und Maße (siehe catalog.py). Frei konstruieren können sie nicht verlässlich:
# Tests in Runde 110/111, Protokolle unter Dateien/wolfcad/logs.
RECOMMENDED = (
    Recommended("qwen3:14b", 9.3, "Apache 2.0", "Empfohlen: erkennt Teil und Maße für den Katalog, freie Lizenz."),
    Recommended("gemma3:12b", 8.1, "Gemma Terms", "Schnell; erkennt Teil und Maße für den Katalog."),
    Recommended("hf.co/numinousmuses/C3D-v0-gguf:latest", 7.3, "Modellseite: Apache 2.0, Grundlage Gemma",
                "Auf CadQuery trainiert, im Test aber unbrauchbar. Nur zum Ausprobieren."),
)


def answers_in_cadquery(model: str, chosen_format: str) -> bool:
    """Soll dieses Modell CadQuery-Code statt des JSON-Bauplans schreiben?"""
    if chosen_format == FORMAT_AUTO:
        return bool(_CADQUERY_NAMES.search(model))
    return chosen_format == FORMAT_CADQUERY
