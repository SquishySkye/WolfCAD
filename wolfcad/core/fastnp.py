"""Schnelle Bausteine für numpy-Felder (Runde 100, „alle Werkzeuge beschleunigen“).

`np.unique(..., axis=0)` sortiert Zeilen als Bytefolgen und ist dadurch rund vier- bis fünfmal langsamer als
`np.unique` auf einem eindimensionalen Feld. Beim Formen, beim Prüfen und Reparieren von Netzen und beim Umwandeln
in Körper werden ständig ganzzahlige Zeilen (Kanten als Eckenpaare, gerundete Koordinaten) entdoppelt – dort lohnt
sich der Umweg über einen einzigen Zahlenschlüssel je Zeile.
"""
from __future__ import annotations

import numpy as np

_INT64_LIMIT = 2 ** 62          # Sicherheitsabstand zur int64-Grenze beim Zusammensetzen der Schlüssel


def _row_keys(rows: np.ndarray) -> np.ndarray | None:
    """Ein int64-Schlüssel je Zeile, der die lexikografische Reihenfolge der Zeilen erhält; None, wenn das nicht
    ohne Überlauf geht. Erste Spalte am höchsten gewichtet (wie die Zeilenordnung von np.unique(axis=0)).

    Liegen die Werte einer Spalte weit auseinander (gerundete Koordinaten), ersetzt erst ihr Rang (Nummer unter den
    verschiedenen Werten der Spalte) den Wert – so passen auch drei Spalten mit Millionen Zeilen in int64."""
    columns = []
    for column in rows.T:
        low, high = int(column.min()), int(column.max())
        columns.append((column - low, high - low + 1))
    total = 1
    for _values, span in columns:
        total *= span
    if total >= _INT64_LIMIT:
        # Werte jeder Spalte durch ihren Rang ersetzen (gleiche Reihenfolge, höchstens so viele wie Zeilen)
        columns = []
        for column in rows.T:
            distinct, rank = np.unique(column, return_inverse=True)
            columns.append((rank.reshape(-1).astype(np.int64), len(distinct)))
        total = 1
        for _values, span in columns:
            total *= span
        if total >= _INT64_LIMIT:
            return None
    key = np.zeros(len(rows), dtype=np.int64)
    for values, span in columns:
        key *= span
        key += values
    return key


def unique_rows(rows: np.ndarray, return_index: bool = False, return_inverse: bool = False,
                return_counts: bool = False):
    """Wie `np.unique(rows, axis=0, ...)` für ganzzahlige Felder (n × k), aber deutlich schneller.

    Liefert dieselben Ergebnisse in derselben Reihenfolge (verschiedene Zeilen lexikografisch sortiert, `index` = erstes
    Vorkommen, `inverse` eindimensional). Andere Datentypen oder zu große Wertebereiche rechnet np.unique selbst."""
    rows = np.asarray(rows)
    wanted = (return_index, return_inverse, return_counts)
    if rows.ndim != 2 or not np.issubdtype(rows.dtype, np.integer) or len(rows) == 0:
        found = np.unique(rows, axis=0, return_index=True, return_inverse=True, return_counts=True)
        return _pick(found[0], found[1], found[2].reshape(-1), found[3], wanted)
    key = _row_keys(rows)
    if key is None:
        found = np.unique(rows, axis=0, return_index=True, return_inverse=True, return_counts=True)
        return _pick(found[0], found[1], found[2].reshape(-1), found[3], wanted)
    # np.unique auf dem Schlüssel: verschiedene Schlüssel sortiert, Index = erstes Vorkommen (wie bei axis=0)
    _keys, first, inverse, counts = np.unique(key, return_index=True, return_inverse=True, return_counts=True)
    return _pick(rows[first], first, inverse.reshape(-1), counts, wanted)


def _pick(unique, first, inverse, counts, wanted):
    """Ergebnis in der Form von np.unique: nur das Feld oder ein Tupel mit den verlangten Zusätzen."""
    extra = [value for value, on in zip((first, inverse, counts), wanted) if on]
    return (unique, *extra) if extra else unique
