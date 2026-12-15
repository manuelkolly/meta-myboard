"""Rolle am Bus: IDU1 ("IDU Traktion", Geraet 238 = EEH) oder IDU2 ("IDU
Wagen", Geraet 240 = F0H, Vorgabe).

Die Rolle waehlt die Applikation: Display_ID in icn.display_id_selected
(Zeile ID = 1; Werte laut icn_display_id: 238 = Lokfuehrer = IDU1, 240 =
Zugbegleiter = IDU2, 0 = keine). RolleAusDb liest sie jede Sekunde; weicht
sie ab, startet der Dienst sich in der neuen Rolle neu (dienst.neu_starten).
Bei 0, ohne Zeile oder ohne Tabelle gilt --rolle (Vorgabe IDU2). Die zuletzt
uebernommene Rolle steht in ROLLE_DATEI und gilt beim naechsten Start, bis
MariaDB antwortet. Als IDU1 nur, wenn kein echtes IDU1 am Bus haengt: sonst
senden zwei Geraete auf denselben Ports.
"""

import os
import threading
import time

from .datenbank import db_verbinden
from .journal import log

# Rolle aus der Datenbank: die Display-ID, die die Applikation waehlt -
# icn.display_id_selected, Spalte Display_ID, Zeile ID = 1. Werte laut
# Tabelle icn_display_id des Applikationsingenieurs: 0 = keine (dann gilt
# --rolle), 238 = Lokfuehrer, 240 = Zugbegleiter - zugleich die
# Geraeteadressen von IDU1 und IDU2.
DISPLAY_ROLLE = {238: "IDU1", 240: "IDU2"}
# zuletzt aus der Tabelle uebernommene Rolle, fuer den naechsten Start
# (bevor MariaDB antwortet); fehlt die Datei, gilt --rolle
ROLLE_DATEI = "/var/lib/idu2-mvb/rolle"
# Rolle laut Busbeschreibung: Geraeteadresse, Port des Lebenszeichens
# (XMVBLifeSig ab Byte 0), weitere Source-Ports - je (Port, Laenge in Byte,
# Zykluszeit in ms)
ROLLEN = {
    "IDU1": (0xEE, (481, 8, 256), ((488, 8, 1024), (489, 16, 1024))),
    "IDU2": (0xF0, (491, 4, 256), ((492, 8, 256), (498, 16, 1024))),
}


def rolle_lesen(pfad):
    """Zuletzt aus der Tabelle uebernommene Rolle oder None."""
    try:
        with open(pfad, encoding="ascii") as f:
            r = f.read().strip().upper()
    except (OSError, UnicodeError):
        return None
    return r if r in ROLLEN else None


def rolle_merken(pfad, rolle):
    """Rolle fuer den naechsten Start merken; None: Datei entfernen (dann
    gilt --rolle)."""
    try:
        if rolle is None:
            os.unlink(pfad)
        else:
            os.makedirs(os.path.dirname(pfad) or ".", exist_ok=True)
            with open(pfad + ".neu", "w", encoding="ascii") as f:
                f.write(rolle + "\n")
            os.replace(pfad + ".neu", pfad)
    except FileNotFoundError:
        pass
    except OSError as e:
        log("Rolle nicht gemerkt (%s): %s" % (pfad, e.strerror))


class RolleAusDb:
    """Rolle, die die Applikation waehlt: Display_ID in
    icn.display_id_selected (Zeile ID = 1), jede Sekunde gelesen - eigener
    Thread, eigene Verbindung. wunsch ist (Rolle, aus_tabelle): aus_tabelle
    False, wenn die Tabelle keine Rolle vorgibt (0, keine Zeile, keine
    Tabelle, unbekannter Wert) - dann gilt die Ersatzrolle (--rolle). None,
    solange MariaDB noch nicht geantwortet hat; faellt sie aus, bleibt der
    letzte Stand."""

    TAKT = 1.0
    SQL = "SELECT Display_ID FROM display_id_selected WHERE ID = 1"

    def __init__(self, pymysql, sock, ersatz):
        self.pymysql = pymysql
        self.sock = sock
        self.ersatz = ersatz
        self.wunsch = None
        threading.Thread(target=self.laufen, name="rolle-db",
                         daemon=True).start()

    def laufen(self):
        db, gemeldet = None, None
        while True:
            try:
                if db is None:
                    db = db_verbinden(self.pymysql, self.sock, autocommit=True)
                with db.cursor() as c:
                    try:
                        c.execute(self.SQL)
                        zeile = c.fetchone()
                        wert = zeile[0] if zeile else None
                    except self.pymysql.err.ProgrammingError:
                        wert = None             # Tabelle fehlt
                rolle = DISPLAY_ROLLE.get(wert)
                if rolle is None and wert not in (None, 0) and gemeldet != wert:
                    log("icn.display_id_selected: Display_ID %s unbekannt "
                        "(0, 238 oder 240) - es gilt die Rolle %s"
                        % (wert, self.ersatz))
                    gemeldet = wert
                self.wunsch = (rolle, True) if rolle else (self.ersatz, False)
            except Exception:
                if db is not None:
                    try:
                        db.close()
                    except Exception:
                        pass
                    db = None
            time.sleep(self.TAKT)


def startrolle(o):
    """Rolle fuer den Start und woher sie kommt: nach einem Wechsel die neue
    (--rolle-start), sonst die zuletzt aus icn.display_id_selected
    uebernommene, sonst --rolle (Vorgabe IDU2)."""
    if o["rolle_start"]:
        return o["rolle_start"], "icn.display_id_selected"
    if o["db"] and o["db_rolle"]:
        gemerkt = rolle_lesen(o["rolle_datei"])
        if gemerkt:
            return gemerkt, ("zuletzt aus icn.display_id_selected, %s"
                             % o["rolle_datei"])
    return o["rolle"], "--rolle bzw. Vorgabe"


def rolle_aus_db(o, pymysql=None):
    """RolleAusDb, wenn die Rolle der Tabelle folgen soll (nicht --ohne-db,
    nicht --ohne-db-rolle) und PyMySQL da ist, sonst None."""
    if not (o["db"] and o["db_rolle"]):
        return None
    if pymysql is None:
        try:
            import pymysql
        except ImportError:
            return None
    return RolleAusDb(pymysql, o["db_socket"], o["rolle"])


class Rollenwechsel:
    """Verfolgt den Wunsch aus RolleAusDb: merkt jede neue Vorgabe in der
    Rollendatei und meldet eine Rolle, die von der laufenden abweicht."""

    def __init__(self, rolle_db, rolle, datei):
        self.rolle_db = rolle_db
        self.rolle = rolle
        self.datei = datei
        self.stand = None       # zuletzt verarbeiteter Wunsch

    def pruefen(self):
        """Neue Rolle, in der der Dienst neu starten soll, sonst None."""
        wunsch = self.rolle_db.wunsch if self.rolle_db else None
        if wunsch is None or wunsch == self.stand:
            return None
        self.stand = wunsch
        neu, aus_tabelle = wunsch
        rolle_merken(self.datei, neu if aus_tabelle else None)
        if neu == self.rolle:
            return None
        log("Rolle %s laut icn.display_id_selected%s (bisher %s) - "
            "idu2-mvb startet in der neuen Rolle neu"
            % (neu, "" if aus_tabelle else " (keine Vorgabe: --rolle)",
               self.rolle))
        return neu
