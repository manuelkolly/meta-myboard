"""Kommandozeile und Vorgaben. Die Optionen stehen im README
(/usr/share/idu2-mvb/README.md) und in /etc/default/idu2-mvb.
"""

import sys

from .dds import MD_TAKT, MD_TAKT_DDS
from .journal import log
from .rolle import ROLLE_DATEI, ROLLEN
from .softkeys import BILD_WARTEN

SOCK = "/run/idu2-mvb.sock"
DB_SOCK = "/var/lib/mysql/mysql.sock"
SIGNALE = "/usr/share/idu2-mvb/mvb-signale.tsv"
WERTE = "/etc/idu2-mvb/quellen.conf"


def parse_args(argv):
    o = {"single": True, "dsw_md": True, "ef1": True, "takt": 1.0,
         "alle": True, "socket": SOCK, "anzahl": 16, "db": True,
         "db_socket": DB_SOCK, "rolle": "IDU2", "pd": True,
         "signale": SIGNALE, "werte": [], "werte_datei": WERTE,
         "softkey_dauer": 1.0, "db_takt": 0.02, "bild_warten": BILD_WARTEN,
         "md_takt": MD_TAKT, "md_takt_dds": MD_TAKT_DDS,
         "db_rolle": True, "rolle_datei": ROLLE_DATEI, "rolle_start": None}
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--zwei-leitungen":
            o["single"] = False
        elif a == "--ohne-dsw-md":
            o["dsw_md"] = False
        elif a == "--ef0":
            o["ef1"] = False
        elif a == "--alle-quellen":     # inzwischen Vorgabe
            o["alle"] = True
        elif a == "--nur-lebenszeichen":
            o["alle"] = False
        elif a == "--wert":
            i += 1
            name, gleich, wert = argv[i].partition("=")
            if not gleich:
                log("--wert erwartet NAME=WERT")
                sys.exit(2)
            o["werte"].append((name.strip(), wert))
        elif a == "--werte-datei":
            i += 1
            o["werte_datei"] = argv[i]
        elif a == "--softkey-dauer":
            i += 1
            o["softkey_dauer"] = float(argv[i])
            if not 0.1 <= o["softkey_dauer"] <= 10:
                log("--softkey-dauer muss zwischen 0.1 und 10 s liegen")
                sys.exit(2)
        elif a == "--takt":
            i += 1
            o["takt"] = float(argv[i])
        elif a == "--socket":
            i += 1
            o["socket"] = argv[i]
        elif a == "--anzahl":
            i += 1
            o["anzahl"] = int(argv[i], 0)
            if not 1 <= o["anzahl"] <= 255:
                log("--anzahl muss zwischen 1 und 255 liegen")
                sys.exit(2)
        elif a == "--ohne-db":
            o["db"] = False
        elif a == "--db-socket":
            i += 1
            o["db_socket"] = argv[i]
        elif a == "--bild-wartezeit":
            i += 1
            o["bild_warten"] = float(argv[i])
            if not 0 <= o["bild_warten"] <= 5:
                log("--bild-wartezeit muss zwischen 0 und 5 s liegen")
                sys.exit(2)
        elif a in ("--md-takt", "--md-takt-dds"):
            i += 1
            o[a[2:].replace("-", "_")] = float(argv[i]) / 1000
            if not 0.001 <= o[a[2:].replace("-", "_")] <= 1:
                log("%s muss zwischen 1 und 1000 ms liegen" % a)
                sys.exit(2)
        elif a == "--db-takt":
            i += 1
            o["db_takt"] = float(argv[i]) / 1000
            if not 0.001 <= o["db_takt"] <= 1:
                log("--db-takt muss zwischen 1 und 1000 ms liegen")
                sys.exit(2)
        elif a == "--rolle":
            i += 1
            o["rolle"] = argv[i].upper()
            if o["rolle"] not in ROLLEN:
                log("--rolle muss IDU1 oder IDU2 sein")
                sys.exit(2)
        elif a == "--rolle-start":      # intern: Neustart nach Rollenwechsel
            i += 1
            o["rolle_start"] = argv[i].upper()
            if o["rolle_start"] not in ROLLEN:
                log("--rolle-start muss IDU1 oder IDU2 sein")
                sys.exit(2)
        elif a == "--ohne-db-rolle":
            o["db_rolle"] = False
        elif a == "--rolle-datei":
            i += 1
            o["rolle_datei"] = argv[i]
        elif a == "--ohne-pd":
            o["pd"] = False
        elif a == "--signale":
            i += 1
            o["signale"] = argv[i]
        else:
            log("Unbekannte Option: %s" % a)
            sys.exit(2)
        i += 1
    return o
