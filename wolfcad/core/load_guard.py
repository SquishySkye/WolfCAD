# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Schutz des übrigen Rechners vor WolfCAD und Spurensuche bei Dauerlast.

Hintergrund (2026-11-16): WolfCAD erbte vom Compositor die erhöhte Priorität nice −12. Lief der Hauptthread
dann dauerhaft auf 100 % und rechnete der Geometriekern zusätzlich auf allen Kernen, wurde der ganze PC zäh
(Leiste, Fenster, Maus). Dieses Modul

* setzt die Priorität beim Start auf normal zurück (`calm_priority`),
* lässt dem Geometriekern zwei Kerne frei (`limit_kernel_threads`),
* schreibt bei Dauerlast im Hauptthread selbst auf, wo er festhängt (`start_busy_watch`), und
* gibt auf `kill -USR1 <pid>` sofort die Python-Stapel aller Threads ins Fehlerprotokoll.

Alles ist Linux-spezifisch über /proc gelöst und tut auf anderen Systemen still nichts.
"""

from __future__ import annotations

import collections
import datetime
import faulthandler
import os
import signal
import sys
import threading
import time
import traceback

# Dauerlast: so viel Anteil eines Kerns über so viele Sekunden am Stück gilt als „hängt in einer Schleife“
BUSY_SHARE = 0.9
BUSY_SECONDS = 10
# Nach einem Bericht so lange schweigen, damit das Protokoll nicht vollläuft
REPORT_PAUSE_SECONDS = 300
# Stapelproben je Bericht und Abstand dazwischen (zusammen etwa 2 s)
SAMPLES = 20
SAMPLE_GAP = 0.1


def calm_priority() -> None:
    """Setzt eine geerbte erhöhte Priorität (negativer nice-Wert) auf 0 zurück.

    Unter Linux gilt nice je Thread; neue Threads erben ihn vom erzeugenden Thread. Deshalb werden alle schon
    vorhandenen Threads des Prozesses umgestellt – möglichst früh aufrufen, dann erben alle späteren den Wert.
    Die Priorität zu senken braucht keine Rechte, sie zu heben schon; darum wird hier nur gesenkt."""
    if not hasattr(os, "setpriority"):
        return
    try:
        thread_ids = [int(name) for name in os.listdir("/proc/self/task")]
    except OSError:
        thread_ids = [0]                    # 0 = der aufrufende Thread
    for thread_id in thread_ids:
        try:
            if os.getpriority(os.PRIO_PROCESS, thread_id) < 0:
                os.setpriority(os.PRIO_PROCESS, thread_id, 0)
        except OSError:
            pass                            # Thread schon beendet o. Ä. – unwichtig


def limit_kernel_threads() -> None:
    """Begrenzt den Threadpool des Geometriekerns (OCCT) auf alle Kerne außer zwei.

    Parallele Booleans und Vernetzung (SetRunParallel) belegten sonst jeden Kern; die zwei freien halten
    Compositor, Leiste und Eingabe flüssig. Muss vor der ersten Kernrechnung laufen – OCCT übernimmt die Zahl
    nur beim ersten Anlegen des Pools."""
    try:
        from OCP.OSD import OSD_ThreadPool
    except ImportError:
        return
    cores = os.cpu_count() or 2
    OSD_ThreadPool.DefaultPool_s(max(1, cores - 2))


def _main_thread_ticks(main_tid: int) -> int | None:
    """Verbrauchte CPU-Zeit (Ticks, Nutzer + System) des Hauptthreads aus /proc."""
    try:
        with open(f"/proc/self/task/{main_tid}/stat", encoding="ascii") as stat:
            text = stat.read()
    except OSError:
        return None
    # Der Threadname steht in Klammern und darf Leerzeichen enthalten – erst danach zerlegen
    fields = text[text.rindex(")") + 2:].split()
    return int(fields[11]) + int(fields[12])        # utime, stime (Felder 14 und 15 der stat-Zeile)


def _sample_main_stack(main_ident: int) -> str:
    """Nimmt mehrere Stapelproben des Hauptthreads und fasst sie zusammen (häufigste Stelle zuerst).

    Hängt der Hauptthread in C++ (z. B. in Qt) ohne Python-Rahmen dazwischen, zeigt die Probe die letzte
    Python-Zeile davor, oft `app.exec()` – dann dreht sich die Qt-Ereignisschleife selbst."""
    counts: collections.Counter[str] = collections.Counter()
    for _ in range(SAMPLES):
        frame = sys._current_frames().get(main_ident)
        if frame is not None:
            counts["".join(traceback.format_stack(frame, limit=25))] += 1
        time.sleep(SAMPLE_GAP)
    parts = [f"[{count} von {SAMPLES} Proben]\n{stack}" for stack, count in counts.most_common(4)]
    return "\n".join(parts) or "(keine Probe – Hauptthread nicht gefunden)\n"


def _watch(log, main_tid: int, main_ident: int) -> None:
    """Hintergrundschleife: misst jede Sekunde die Last des Hauptthreads und berichtet bei Dauerlast."""
    ticks_per_second = os.sysconf("SC_CLK_TCK")
    last = _main_thread_ticks(main_tid)
    busy_for = 0
    quiet_until = 0.0
    while last is not None:
        time.sleep(1.0)
        now_ticks = _main_thread_ticks(main_tid)
        if now_ticks is None:               # Hauptthread weg: Programm endet
            return
        share = (now_ticks - last) / ticks_per_second
        last = now_ticks
        busy_for = busy_for + 1 if share >= BUSY_SHARE else 0
        if busy_for < BUSY_SECONDS or time.monotonic() < quiet_until:
            continue
        busy_for = 0
        quiet_until = time.monotonic() + REPORT_PAUSE_SECONDS
        report = _sample_main_stack(main_ident)
        try:
            log.write(f"\n--- {datetime.datetime.now():%Y-%m-%d %H:%M:%S} --- Dauerlast: Hauptthread seit "
                      f"{BUSY_SECONDS} s über {int(BUSY_SHARE * 100)} %\n{report}")
            log.flush()
        except (OSError, ValueError):
            return                          # Protokoll geschlossen


def start_busy_watch(log) -> None:
    """Startet den Wächter (aus dem Hauptthread aufrufen) und den Notfallabzug über SIGUSR1.

    `log` ist das offene Fehlerprotokoll. SIGUSR1 läuft über faulthandler auf C-Ebene und antwortet daher
    auch dann, wenn der Hauptthread in C++ feststeckt."""
    if hasattr(signal, "SIGUSR1"):
        try:
            faulthandler.register(signal.SIGUSR1, file=log, all_threads=True, chain=False)
        except (ValueError, RuntimeError, OSError):
            pass
    if not os.path.isdir("/proc/self/task"):
        return
    watcher = threading.Thread(target=_watch, name="Lastwaechter", daemon=True,
                               args=(log, threading.get_native_id(), threading.get_ident()))
    watcher.start()
