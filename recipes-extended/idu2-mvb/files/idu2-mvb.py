#!/usr/bin/env python3
"""idu2-mvb: das Display als IDU1 oder IDU2 am MVB - Lebenszeichen,
Prozessdaten in MariaDB, Softkeys, DDS-Abfrage an DIA1.

Startpunkt des Dienstes; der Code liegt im Paket idu2mvb (am Geraet
/usr/lib/idu2-mvb/idu2mvb/, im Layer neben dieser Datei), die
Beschreibung in README.md (am Geraet /usr/share/idu2-mvb/README.md).
Optionen: /etc/default/idu2-mvb.
"""

import os
import sys

# Paket neben dieser Datei (Layer, Tests) oder installiert
for _pfad in (os.path.dirname(os.path.realpath(__file__)), "/usr/lib/idu2-mvb"):
    if os.path.isdir(os.path.join(_pfad, "idu2mvb")):
        sys.path.insert(0, _pfad)
        break

from idu2mvb.dienst import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
