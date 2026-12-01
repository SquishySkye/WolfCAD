# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""KI-Entwurf: Ein lokales Sprachmodell (Ollama) beschreibt ein Teil, WolfCAD baut daraus Timeline-Schritte.

- `ollama`: Verbindung zum lokalen Ollama-Dienst
- `plan`: Antwort des Modells prüfen und in Features übersetzen (der Bauplan im JSON-Format)
- `cadquery_subset`: CadQuery-Antworten spezialisierter CAD-Modelle sicher in denselben Bauplan übersetzen

Antworten eines Modells werden nie ausgeführt: Sie sind nur Daten, die gegen eine feste Liste von Schritten geprüft
werden. Deshalb braucht es weder eine Sandbox noch das Paket CadQuery.
"""
