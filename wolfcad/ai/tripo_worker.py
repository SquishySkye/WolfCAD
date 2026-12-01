# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden
"""Hilfsprogramm: erzeugt mit TripoSR aus einem freigestellten Bild ein Netz. Läuft als eigener Prozess in der Python-Umgebung des Generators.

Getrennt von WolfCAD, weil PyTorch und das Modell viele GB groß sind und ein Absturz im Treiber das Programm nicht mitreißen soll.
Deshalb importiert dieses Skript nichts aus WolfCAD. Fortschritt steht zeilenweise auf der Standardausgabe.

Aufruf: python tripo_worker.py <Bild.png> <Ausgabe.stl> [Auflösung]
"""

import sys
import time
import types

# Python setzt den Ordner dieses Skripts an den Anfang des Suchpfads. Dort liegen plan.py und models.py von WolfCAD, die Pakete des Generators
# mit gleich benannten Modulen sonst fälschlich fänden.
sys.path.pop(0)


def _stand_ins() -> None:
    """Ersetzt zwei Pakete, die TripoSR immer importiert, die hier aber fehlen dürfen: Freigestellt hat schon WolfCAD (rembg), und die
    Oberfläche lässt sich auch mit scikit-image bestimmen (torchmcubes müsste für jede Grafikkarte kompiliert werden)."""
    try:
        import rembg  # noqa: F401
    except ImportError:
        sys.modules["rembg"] = types.SimpleNamespace(new_session=lambda *a, **k: None, remove=lambda *a, **k: None)
    try:
        import torchmcubes  # noqa: F401
    except ImportError:
        import numpy as np
        import torch
        from skimage import measure

        def marching_cubes(volume, threshold):
            verts, faces, _normals, _values = measure.marching_cubes(volume.detach().cpu().numpy(), threshold)
            # Reihenfolge der Achsen wie bei torchmcubes, darauf baut TripoSR auf
            return torch.from_numpy(verts[:, ::-1].copy().astype(np.float32)), torch.from_numpy(faces.astype(np.int64))

        sys.modules["torchmcubes"] = types.SimpleNamespace(marching_cubes=marching_cubes)


def main() -> None:
    picture, target = sys.argv[1], sys.argv[2]
    resolution = int(sys.argv[3]) if len(sys.argv) > 3 else 256
    print("STAND Lade PyTorch und das Modell …", flush=True)
    import numpy as np
    import torch
    from PIL import Image

    _stand_ins()
    from tsr.system import TSR
    from tsr.utils import resize_foreground

    device = "cuda" if torch.cuda.is_available() else "cpu"
    if device == "cpu":
        print("STAND Keine Grafikkarte gefunden, rechne auf dem Prozessor (dauert Minuten) …", flush=True)
    started = time.time()
    model = TSR.from_pretrained("stabilityai/TripoSR", config_name="config.yaml", weight_name="model.ckpt").to(device)
    model.renderer.set_chunk_size(8192)     # kleinere Stücke, damit der Grafikspeicher reicht
    print(f"STAND Modell geladen ({time.time() - started:.0f} s). Lese das Bild …", flush=True)
    image = resize_foreground(Image.open(picture).convert("RGBA"), 0.85)
    data = np.array(image).astype(np.float32) / 255.0
    # Auf neutrales Grau setzen: Auf diesem Hintergrund wurde das Modell trainiert
    data = data[:, :, :3] * data[:, :, 3:4] + 0.5 * (1 - data[:, :, 3:4])
    image = Image.fromarray((data * 255).astype(np.uint8))
    with torch.no_grad():
        codes = model([image], device=device)
        print("STAND Baue das Netz …", flush=True)
        mesh = model.extract_mesh(codes, False, resolution=resolution)[0]
    mesh.export(target)
    print(f"FERTIG {len(mesh.faces)} Dreiecke", flush=True)


if __name__ == "__main__":
    main()
