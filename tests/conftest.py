"""Gemeinsame Testeinstellungen: Fenstertests dürfen nie die echten Einstellungen oder den Programmzustand des
Nutzers verändern (QSettings unter ~/.config/WolfCAD, Wiederherstellung unter ~/.local/state/wolfcad).

Die Umgebung wird hier gesetzt, bevor ein Testmodul Qt oder das Hauptfenster lädt: jeder Testlauf bekommt eigene,
leere Ordner (wie erkundung/unsichtbar.sh), die danach wieder gelöscht werden."""

import atexit
import os
import shutil
import tempfile

_SANDBOX = tempfile.mkdtemp(prefix="wolfcad-pytest-")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SANDBOX, "config")
os.environ["XDG_STATE_HOME"] = os.path.join(_SANDBOX, "state")
atexit.register(shutil.rmtree, _SANDBOX, True)
