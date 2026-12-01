# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Schlanke Verbindung zum lokalen Ollama-Dienst über seine HTTP-Schnittstelle (nur Standardbibliothek).

Die Aufrufe blockieren und gehören deshalb in einen Hintergrund-Thread. Abbrechen geht über `cancelled`: Es wird
zwischen zwei gelieferten Zeilen abgefragt, und das Schließen der Verbindung beendet die Rechnung im Dienst.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

DEFAULT_URL = "http://127.0.0.1:11434"
# Eine Antwort darf lange auf das erste Wort warten: Das Modell muss evtl. erst in den Speicher geladen werden
_READ_TIMEOUT = 300.0
_QUICK_TIMEOUT = 4.0


class OllamaError(Exception):
    """Der Dienst ist nicht erreichbar oder meldet einen Fehler; der Text ist für den Nutzer gedacht."""


class Cancelled(Exception):
    """Der Nutzer hat abgebrochen."""


@dataclass(frozen=True)
class ModelInfo:
    name: str
    size: int           # Größe auf dem Datenträger in Byte
    family: str = ""
    vision: bool = False    # kann Bilder lesen


def _endpoint(url: str, path: str) -> str:
    """Vollständige Adresse; nur http(s) ist erlaubt, weil urllib sonst auch file:// und Ähnliches öffnen würde."""
    base = (url or DEFAULT_URL).rstrip("/")
    if urllib.parse.urlparse(base).scheme not in ("http", "https"):
        raise OllamaError(f"Die Adresse „{base}“ muss mit http:// oder https:// beginnen.")
    return base + path


def _unreachable(url: str, error: Exception) -> OllamaError:
    return OllamaError(f"Ollama ist unter {url or DEFAULT_URL} nicht erreichbar ({error}). "
                       "Läuft der Dienst? Unter Linux z. B.: systemctl start ollama")


def _server_error(error: urllib.error.HTTPError) -> OllamaError:
    """Fehlertext aus der JSON-Antwort des Dienstes (fällt auf den HTTP-Status zurück)."""
    try:
        return OllamaError(json.loads(error.read().decode("utf-8", "replace")).get("error") or str(error))
    except ValueError:
        return OllamaError(str(error))


def list_models(url: str = DEFAULT_URL) -> list[ModelInfo]:
    """Die installierten Modelle ohne reine Einbettungsmodelle (die können keinen Text schreiben)."""
    try:
        with urllib.request.urlopen(_endpoint(url, "/api/tags"), timeout=_QUICK_TIMEOUT) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        raise _server_error(error) from error
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise _unreachable(url, error) from error
    found = []
    for entry in data.get("models", []):
        capabilities = entry.get("capabilities")
        if capabilities is not None and "completion" not in capabilities:
            continue
        details = entry.get("details") or {}
        family = details.get("family", "")
        # Ältere Ollama-Fassungen nennen keine Fähigkeiten: Einbettungsmodelle dann an Familie und Namen erkennen
        if capabilities is None and (family in ("bert", "nomic-bert") or "embed" in entry.get("name", "")):
            continue
        found.append(ModelInfo(entry.get("name", ""), int(entry.get("size", 0)), family, _can_see(url, entry)))
    return sorted(found, key=lambda model: model.name)


def _can_see(url: str, entry: dict) -> bool:
    """Bildfähig? Die Modellliste nennt das nicht bei jeder Ollama-Fassung; dann gibt /api/show Auskunft."""
    capabilities = entry.get("capabilities")
    if capabilities is None:
        request = urllib.request.Request(_endpoint(url, "/api/show"), json.dumps({"model": entry.get("name", "")}).encode("utf-8"),
                                         {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=_QUICK_TIMEOUT) as response:
                capabilities = json.load(response).get("capabilities") or []
        except (urllib.error.URLError, OSError, ValueError):
            return False
    return "vision" in capabilities


def _stream(url: str, path: str, payload: dict, on_line: Callable[[dict], None],
            cancelled: Callable[[], bool]) -> None:
    """Schickt `payload` und ruft `on_line` für jede JSON-Zeile der Antwort auf."""
    request = urllib.request.Request(_endpoint(url, path), json.dumps(payload).encode("utf-8"),
                                     {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=_READ_TIMEOUT) as response:
            for raw in response:
                if cancelled():
                    raise Cancelled
                if not raw.strip():
                    continue
                line = json.loads(raw)
                if line.get("error"):
                    raise OllamaError(line["error"])
                on_line(line)
    except urllib.error.HTTPError as error:
        raise _server_error(error) from error
    except (urllib.error.URLError, OSError) as error:
        raise _unreachable(url, error) from error
    except ValueError as error:
        raise OllamaError(f"Ollama hat eine unlesbare Antwort geliefert: {error}") from error


def chat(url: str, model: str, messages: list[dict], options: dict | None = None, response_format=None,
         on_token: Callable[[str], None] | None = None, cancelled: Callable[[], bool] = lambda: False,
         keep_alive: str | None = None, think: bool = False,
         on_thinking: Callable[[], None] | None = None) -> str:
    """Gespräch mit dem Modell; liefert den ganzen Antworttext, Teilstücke laufen über `on_token`.

    `response_format`: "json" oder ein JSON-Schema zwingt das Modell in diese Form. `keep_alive`: wie lange das Modell
    danach im Grafikspeicher bleibt (z. B. "5m", "0" entlädt sofort). `think`: Modelle mit Denkphase (z. B. Qwen 3) dürfen
    vorher nachdenken; das dauert viel länger, `on_thinking` meldet dann Lebenszeichen. Die Angabe wird immer geschickt,
    denn solche Modelle denken sonst von selbst; Modelle ohne Denkphase stört `false` nicht."""
    payload = {"model": model, "messages": messages, "stream": True, "options": options or {}, "think": think}
    if response_format is not None:
        payload["format"] = response_format
    if keep_alive is not None:
        payload["keep_alive"] = keep_alive
    parts: list[str] = []

    def take(line: dict) -> None:
        message = line.get("message") or {}
        if message.get("thinking") and on_thinking is not None:
            on_thinking()
        piece = message.get("content", "")
        if piece:
            parts.append(piece)
            if on_token is not None:
                on_token(piece)

    _stream(url, "/api/chat", payload, take, cancelled)
    return "".join(parts)


def pull(url: str, model: str, on_progress: Callable[[str, float], None] | None = None,
         cancelled: Callable[[], bool] = lambda: False) -> None:
    """Lädt ein Modell herunter; `on_progress(Text, Anteil 0–1 oder -1 wenn unbekannt)`."""
    def take(line: dict) -> None:
        total, done = line.get("total"), line.get("completed")
        if on_progress is not None:
            on_progress(line.get("status", ""), done / total if total and done is not None else -1.0)

    _stream(url, "/api/pull", {"model": model, "stream": True}, take, cancelled)
