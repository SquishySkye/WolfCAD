<p align="center"><img src="assets/wolfcad.svg" width="120" alt="WolfCAD-Logo"></p>

# WolfCAD

**Parametrisches 3D-CAD mit Timeline, 3D-Druck und Physik-Tests – freie Software unter GPL-3.0.**

*English summary: WolfCAD is a free (GPL-3.0-or-later) parametric 3D CAD program with a feature timeline, sketches
with constraints, solid/surface/sheet-metal/mesh tools, a built-in 3D-printing workspace (slicing with the bundled
Creality Print) and physics tests (static stress via FEM, air/water flow, buoyancy). The user interface is German.*

## Download

Fertige Pakete stehen unter [**Releases**](../../releases):

| System | Datei | Hinweise |
|---|---|---|
| Linux (x86_64) | `WolfCAD-<version>-x86_64.AppImage` | ausführbar machen und starten – keine Installation nötig |
| Windows 10/11 (64 Bit) | `WolfCAD-<version>-Windows-Setup.exe` | Installer; legt einen Startmenü-Eintrag an |

Beide Pakete bringen alles mit: eigene Python-Laufzeit, Geometriekern (OpenCASCADE) und den Slicer Creality Print.

```sh
chmod +x WolfCAD-*-x86_64.AppImage
./WolfCAD-*-x86_64.AppImage
```

Voraussetzungen: 64-Bit-System, Grafik mit OpenGL 3.3, unter Linux glibc ≥ 2.28 (praktisch jede aktuelle Distribution).

## Funktionen

- **Parametrische Timeline:** jeder Schritt bleibt änderbar, Werte auch als Ausdrücke und Parameter.
  Werkzeuge starten bei 0 und werden direkt im Modell am Pfeil aufgezogen.
- **Skizzen** mit Abhängigkeiten und Bemaßungen; DXF/SVG einfügen.
- **Volumenkörper:** Extrusion, Drehen, Sweep, Erhebung, Rippe, Steg, Bohrung, Gewinde, Abrunden, Fase, Schale,
  Schräge, Drücken/Ziehen, Teilen, Kombinieren, Muster, Spiegeln, Skalieren, Verschieben, Torus, Spule, Rohr und mehr.
- **Zahnräder:** Evolventenverzahnung aus Modul, Zähnezahl und Eingriffswinkel – Stirnrad, schräg- und
  pfeilverzahnt, Hohlrad und Zahnstange, mit Bohrung und Flankenspiel.
- **Formen (Sculpting):** Netze mit Pinseln wie in Blender formen (Zeichnen, Greifen, Glätten, Maske, Symmetrie,
  Neu vernetzen, dynamische Topologie). Schleifenschnitt wie in Blender (Strg+R, Mausrad für mehrere Schnitte,
  danach schieben; Knopf ganz oben im Formen-Feld und im Reiter NETZ) und eine zuschaltbare Netzansicht.
- **Schaltplan:** eigener Reiter mit Bibliothek (DIN-Schaltzeichen: passive Bauteile, Dioden, Transistoren,
  MOSFETs, Operationsverstärker, Regler, ICs, Schalter, Relais, Steckverbinder, Netzsymbole). Leitungen werden
  rechtwinklig gezogen und dehnen sich beim Verschieben mit. Netzlabels, elektrische Prüfung (ERC), Ausgabe als
  Netzliste, Stückliste (CSV), SPICE, PDF, SVG und Bild. Der Schaltplan wird mit dem Entwurf gespeichert.
- **Flächen, Blech und Netze:** Flächenwerkzeuge, Blech mit Abwicklung und Zuschnitt (DXF), Netze reparieren,
  glätten, schneiden und in Volumenkörper umwandeln.
- **Baugruppen:** Komponenten, Gelenke, starre Gruppen, Kollisionsprüfung.
- **Import/Export:** STEP und STL; Netze auch aus OBJ und 3MF, mehrere Dateien auf einmal.
- **3D-Druck:** eigener Arbeitsbereich mit Druckbett, „Auf Fläche legen“, Profilen für Drucker, Filament und
  Prozess. Objekte am Pfeil verschieben und an Ringen drehen; mehrere Modelle (STL, OBJ, 3MF, STEP) auf einmal
  laden oder hereinziehen. Vorschau der Druckbahnen als Körper mit Ablauf-Regler. Geslict wird mit dem mitgelieferten Creality Print. Das Hochladen an Drucker mit Moonraker zeigt den
  Fortschritt an.
- **Physik-Tests:**
  - Festigkeit: statische FEM mit TET10-Elementen über gmsh und scipy.
  - Strömung: Luft und Wasser mit Lattice-Boltzmann (D3Q19).
  - Auftrieb.
  - Eigene Physik-Timeline, die auf Änderungen am Modell live neu rechnet.

> **Hinweis zur Physik:** Die Ergebnisse sind Näherungen am Modell und ersetzen keine Prüfung oder Freigabe des
> echten Bauteils.

## Aus dem Quelltext starten

Benötigt Python 3.14 (64 Bit).

```sh
python3.14 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m wolfcad            # Windows: .venv\Scripts\python -m wolfcad
```

Optional, aber deutlich schneller bei der Strömungssimulation: die Rechenkerne in Rust bauen (braucht `cargo`, nutzt
nur die Rust-Standardbibliothek). Ohne sie rechnet WolfCAD dasselbe mit numpy, nur langsamer.

```sh
native/build.sh                        # legt wolfcad/native/libwolfcad_native.so an
```

Den Slicer findet WolfCAD über die Umgebungsvariable `WOLFCAD_CREALITY`, die auf den Ordner einer Creality-Print-
Installation zeigt (bzw. über *Einstellungen → Druck*).

Tests:

```sh
.venv/bin/python -m pytest -q tests/
```

## Pakete bauen

- **Linux-AppImage:** `packaging/build_appimage.sh [ausgabeordner]` (Einzelheiten im Kopf des Skripts; baut auch
  die Rust-Rechenkerne und braucht dafür `cargo`).
- **Windows-Installer:** wird von GitHub Actions gebaut (`.github/workflows/release.yml`, Skript
  `packaging/windows/build_windows.ps1`, Installer mit Inno Setup).

## Bekannte Einschränkungen

- Die Oberfläche ist deutsch.
- Unter Windows fehlt der Absturzschutz des Geometriekerns: Riskante Schritte werden unter Linux zuerst zur Probe in
  einem eigenen Prozess gerechnet, dafür braucht es `fork`. Ein Absturz des Kerns beendet unter Windows deshalb das
  Programm; der Entwurf lässt sich beim nächsten Start wiederherstellen.
- Das Kamerabild des Druckers braucht GStreamer aus dem System und ist bisher nur unter Linux nutzbar.

## Unterstützen

Wenn dir WolfCAD gefällt und du die Entwicklung unterstützen möchtest, freue ich mich über einen Kaffee auf
[**Ko-fi**](https://ko-fi.com/squishyskye) ☕ – danke! Fehlerberichte und Ideen sind genauso willkommen: einfach ein
[Issue](../../issues) anlegen.

## Lizenz

Copyright (C) 2026 Skye und die WolfCAD-Mitwirkenden.

WolfCAD ist freie Software unter der **GNU General Public License, Version 3 oder später** (GPL-3.0-or-later), siehe
[LICENSE](LICENSE). Es wird ohne jede Gewährleistung bereitgestellt.

Die Pakete enthalten Software Dritter unter deren eigenen Lizenzen (u. a. Creality Print unter AGPL-3.0, Qt/PySide6
unter LGPL-3.0, OpenCASCADE unter LGPL-2.1, gmsh unter GPL-2.0-or-later). Die Liste mit Quellen steht in
[packaging/LIZENZEN.txt](packaging/LIZENZEN.txt). Der Quelltext der mitgelieferten Programme unter GPL/AGPL liegt
jedem Release in genau der verwendeten Fassung bei.

## Marken

Autodesk und Fusion sind Marken der Autodesk, Inc. Creality und Creality Print sind Marken von Shenzhen Creality 3D
Technology Co., Ltd. WolfCAD ist ein unabhängiges Projekt, steht mit keinem dieser Unternehmen in Verbindung und wird
von ihnen weder unterstützt noch geprüft. Die Namen werden nur genannt, um anzugeben, mit welchen Dateiformaten und
Programmen WolfCAD zusammenarbeitet. WolfCAD enthält keine Software, Grafiken oder Daten von Autodesk. Alle Symbole und
Grafiken sind eigene Arbeiten.

## KI-Entwurf (optional, lokal)

Im Reiter VOLUMENKÖRPER unter ERSTELLEN: Teil beschreiben, ein lokales Sprachmodell baut es als normale, bearbeitbare
Timeline-Schritte. Das Modell erkennt nur Teil und Maße, die Form kommt aus einem Katalog: Ventilator, Gehäuse, Behälter,
Winkel, Profil, Platte, Flansch, Hülse, Zahnrad, Schraube, Mutter, Riemenscheibe, Drehknopf, Lüfteradapter,
Zahnradmechanismus, Regalhalter, Getränkehalter, Elektrikbox mit frei platzierbaren Ausgängen, Hülle für ein Gerät und
stilisierte Figuren. Was nicht im Katalog steht, wird abgelehnt statt falsch gebaut. Dafür wird
[Ollama](https://ollama.com) gebraucht (ohne Ollama entsteht das Teil mit Vorgabemaßen); das Modell wird unter
Einstellungen → KI-Entwurf gewählt oder heruntergeladen. Die Beschreibung verlässt den Rechner nicht, solange die Adresse auf
ihn zeigt, und Antworten des Modells werden nie als Code ausgeführt.

„Bauplan nachbauen“ im selben Feld liest eine Zeichnung (Foto, Scan oder eigene Zeichenfläche) direkt aus den Bildpunkten: geschlossene
Linien werden Umrisse, Formen in Formen Löcher. Ergebnis ist ein flaches Teil als Skizze mit Extrusion. Ein Bildmodell kann eingetragene
Maße vorschlagen; mehrere Ansichten zu einem räumlichen Teil zusammenzusetzen, geht nicht.

„Figur aus Bild“ erzeugt aus einem Bild mit dem Modell TripoSR (MIT-Lizenz) ein Dreiecksnetz, z. B. für Figuren. Das braucht einen eigenen Ordner mit
Python-Umgebung, PyTorch und Modell, einzutragen unter Einstellungen → KI-Entwurf; er ist nicht Teil der Pakete. Die Rückseite wird geraten, feine Details gehen
verloren.

## Druckkosten

Im Druck-Reiter zeigt das Feld „Kosten“ nach dem Slicen Material (Preis aus dem Filamentprofil) und Strom (Druckzeit ×
Leistung × Strompreis). Leistung und Strompreis lassen sich dort einstellen; die Vorgaben sind Schätzwerte.

Die **Druckstatistik** (Reiter DIENSTPROGRAMME oder Knopf im Feld „Kosten“) zeigt für einen wählbaren Zeitraum, was das Drucken
gekostet hat, je Druck, Teil und Monat, und speichert die Aufstellung als CSV. Grundlage ist der Verlauf des Druckers (Moonraker),
also auch Drucke aus anderen Programmen. Der Verlauf nennt das Material nicht, deshalb gilt ein Preis für alle Drucke. Fertige
Drucke, die nichts taugen, lassen sich als unbrauchbar ankreuzen und zählen dann als verlorene Kosten.

