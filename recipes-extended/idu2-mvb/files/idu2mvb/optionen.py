"""Kommandozeile und Vorgaben. Die Optionen stehen im README
(/usr/share/idu2-mvb/README.md) und in /etc/default/idu2-mvb.

Falsche Optionen (unbekannt, Wert fehlt, keine Zahl, ausserhalb des
Bereichs): eine Zeile auf stderr, Exit-Code 2 - wie argparse.
"""

import sys

from .dds import MD_TAKT, MD_TAKT_DDS
from .rolle import ROLLE_DATEI, ROLLEN
from .softkeys import BILD_WARTEN

SOCK = "/run/idu2-mvb.sock"
# Mitglieder dieser Gruppe duerfen den Steuersocket benutzen (neben root);
# angelegt vom Rezept (useradd)
SOCK_GRUPPE = "idu2-mvb"
DB_SOCK = "/var/lib/mysql/mysql.sock"
SIGNALE = "/usr/share/idu2-mvb/mvb-signale.tsv"
WERTE = "/etc/idu2-mvb/quellen.conf"

# Zahlen-Optionen: Schluessel, kleinster und groesster Wert, Einheit auf
# der Kommandozeile, Teiler zum Wert in o (ms -> s)
ZAHLEN = {
    "--takt": ("takt", 0.1, 10, "s", 1),
    "--softkey-dauer": ("softkey_dauer", 0.1, 10, "s", 1),
    "--bild-wartezeit": ("bild_warten", 0, 5, "s", 1),
    "--md-takt": ("md_takt", 1, 1000, "ms", 1000),
    "--md-takt-dds": ("md_takt_dds", 1, 1000, "ms", 1000),
    "--db-takt": ("db_takt", 1, 1000, "ms", 1000),
}
# Optionen mit einem Text als Wert
TEXTE = {
    "--werte-datei": "werte_datei",
    "--socket": "socket",
    "--socket-gruppe": "socket_gruppe",
    "--db-socket": "db_socket",
    "--rolle-datei": "rolle_datei",
    "--signale": "signale",
}
# Schalter ohne Wert
SCHALTER = {
    "--zwei-leitungen": ("single", False),
    "--ohne-dsw-md": ("dsw_md", False),
    "--ef0": ("ef1", False),
    "--alle-quellen": ("alle", True),       # inzwischen Vorgabe
    "--nur-lebenszeichen": ("alle", False),
    "--ohne-db": ("db", False),
    "--ohne-db-rolle": ("db_rolle", False),
    "--ohne-pd": ("pd", False),
}


def abbrechen(text):
    """Falsche Kommandozeile: Meldung auf stderr, Exit-Code 2."""
    print("idu2-mvb: %s" % text, file=sys.stderr, flush=True)
    sys.exit(2)


def zahl(option, text, lo, hi, einheit):
    """text als Zahl in lo..hi (auch NaN faellt durch), sonst Abbruch."""
    try:
        z = float(text)
    except ValueError:
        abbrechen("%s: keine Zahl: %s" % (option, text))
    if not lo <= z <= hi:
        abbrechen("%s muss zwischen %g und %g %s liegen"
                  % (option, lo, hi, einheit))
    return z


def parse_args(argv):
    o = {"single": True, "dsw_md": True, "ef1": True, "takt": 1.0,
         "alle": True, "socket": SOCK, "socket_gruppe": SOCK_GRUPPE,
         "anzahl": 16, "db": True,
         "db_socket": DB_SOCK, "rolle": "IDU2", "pd": True,
         "signale": SIGNALE, "werte": [], "werte_datei": WERTE,
         "softkey_dauer": 1.0, "db_takt": 0.02, "bild_warten": BILD_WARTEN,
         "md_takt": MD_TAKT, "md_takt_dds": MD_TAKT_DDS,
         "db_rolle": True, "rolle_datei": ROLLE_DATEI, "rolle_start": None}
    args = iter(argv[1:])

    def wert(option):
        try:
            return next(args)
        except StopIteration:
            abbrechen("%s erwartet einen Wert" % option)

    for a in args:
        if a in SCHALTER:
            schluessel, w = SCHALTER[a]
            o[schluessel] = w
        elif a in TEXTE:
            o[TEXTE[a]] = wert(a)
        elif a in ZAHLEN:
            schluessel, lo, hi, einheit, teiler = ZAHLEN[a]
            o[schluessel] = zahl(a, wert(a), lo, hi, einheit) / teiler
        elif a == "--wert":
            name, gleich, w = wert(a).partition("=")
            if not gleich:
                abbrechen("--wert erwartet NAME=WERT")
            o["werte"].append((name.strip(), w))
        elif a == "--anzahl":
            text = wert(a)
            try:
                o["anzahl"] = int(text, 0)
            except ValueError:
                abbrechen("--anzahl: keine ganze Zahl: %s" % text)
            if not 1 <= o["anzahl"] <= 255:
                abbrechen("--anzahl muss zwischen 1 und 255 liegen")
        elif a in ("--rolle", "--rolle-start"):
            # --rolle-start intern: Neustart nach Rollenwechsel
            schluessel = a[2:].replace("-", "_")
            o[schluessel] = wert(a).upper()
            if o[schluessel] not in ROLLEN:
                abbrechen("%s muss IDU1 oder IDU2 sein" % a)
        else:
            abbrechen("Unbekannte Option: %s" % a)
    return o