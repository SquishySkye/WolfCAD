"""Rechenkerne in Rust (Runde 100), geladen über ctypes.

Der Quelltext liegt im Projekt unter `native/` (Rust, nur Standardbibliothek). `native/build.sh` bzw. die Paketskripte
bauen ihn und legen die Bibliothek hier neben diese Datei:
`libwolfcad_native.so` (Linux), `wolfcad_native.dll` (Windows), `libwolfcad_native.dylib` (macOS).

Fehlt die Bibliothek oder passt ihre Fassung nicht, ist `available()` False und jedes Werkzeug rechnet mit seinem
numpy-Rückfall – nur langsamer. Mit der Umgebungsvariable WOLFCAD_NATIVE=0 lässt sich der Rückfall erzwingen
(Tests vergleichen so beide Wege).
"""
from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

import numpy as np

_VERSION = 1            # muss zu wc_version() in native/src/lib.rs passen
_NAMES = {"win32": "wolfcad_native.dll", "darwin": "libwolfcad_native.dylib"}

_library = None
_tried = False


def _load():
    """Die Bibliothek einmal laden und ihre Funktionen beschreiben; None, wenn sie fehlt oder nicht passt."""
    global _library, _tried
    if _tried:
        return _library
    _tried = True
    if os.environ.get("WOLFCAD_NATIVE", "1") == "0":
        return None
    path = Path(__file__).with_name(_NAMES.get(sys.platform, "libwolfcad_native.so"))
    if not path.exists():
        return None
    try:
        library = ctypes.CDLL(str(path))
        library.wc_version.restype = ctypes.c_int32
        if library.wc_version() != _VERSION:
            return None
        pointer = ctypes.c_void_p
        library.wc_lbm_steps.restype = ctypes.c_int32
        library.wc_lbm_steps.argtypes = [ctypes.c_int64] * 3 + [pointer] * 7 + [ctypes.c_float] * 3 + \
            [ctypes.c_int64, pointer, ctypes.c_int64]
    except (OSError, AttributeError):
        return None
    _library = library
    return library


def available() -> bool:
    """True, wenn die Rust-Kerne geladen sind."""
    return _load() is not None


def threads() -> int:
    """Threads für die Kerne: alle Kerne bis auf einen (die Oberfläche bleibt bedienbar), höchstens 16."""
    return max(1, min(16, (os.cpu_count() or 2) - 1))


def _address(array: np.ndarray, dtype) -> int:
    """Speicheradresse eines Felds; es muss schon den richtigen Typ haben und zusammenhängend sein (keine Kopie –
    die Kerne schreiben hinein)."""
    if array.dtype != dtype or not array.flags.c_contiguous:
        raise ValueError(f"Feld muss zusammenhängend und {np.dtype(dtype).name} sein")
    return array.ctypes.data


def lbm_steps(f: np.ndarray, spare: np.ndarray, solid: np.ndarray, inlet: np.ndarray, directions: np.ndarray,
              weights: np.ndarray, opposite: np.ndarray, tau: float, turbulence: float, u0: float,
              steps: int) -> np.ndarray:
    """`steps` Strömungsschritte (siehe wc_lbm_steps in native/src/lib.rs). `f` (19 × nx × ny × nz, float32) wird
    weitergerechnet, `spare` ist gleich großer Arbeitsspeicher. Rückgabe: Kraft auf den Körper je Schritt (steps × 3)."""
    library = _load()
    if library is None:
        raise RuntimeError("Rust-Kerne nicht geladen")
    nx, ny, nz = f.shape[1:]
    solid_bytes = np.ascontiguousarray(solid, dtype=np.uint8)
    inlet32 = np.ascontiguousarray(inlet, dtype=np.float32)
    e32 = np.ascontiguousarray(directions, dtype=np.int32)
    w32 = np.ascontiguousarray(weights, dtype=np.float32).reshape(-1)
    opp32 = np.ascontiguousarray(opposite, dtype=np.int32)
    forces = np.zeros((steps, 3), dtype=np.float64)
    result = library.wc_lbm_steps(nx, ny, nz, _address(f, np.float32), _address(spare, np.float32),
                                  _address(solid_bytes, np.uint8), _address(inlet32, np.float32),
                                  _address(e32, np.int32), _address(w32, np.float32), _address(opp32, np.int32),
                                  float(tau), float(turbulence), float(u0), int(steps), _address(forces, np.float64),
                                  threads())
    if result != 0:
        raise RuntimeError(f"Rust-Kern wc_lbm_steps meldet Fehler {result}")
    return forces
