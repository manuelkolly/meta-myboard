"""Der Dienst: Start, Hauptschleife, Beenden, Neustart bei Rollenwechsel.

Ablauf beim Start (Dienst.starten): Geraet oeffnen, Rolle bestimmen,
Signalliste laden, Datenbank-Threads starten, Source-Ports mit ihren
festen Werten fuellen, Controller einrichten, Steuersocket oeffnen.

Die Hauptschleife (Dienst.durchlauf) wartet mit select() auf den Socket
und die Werte der Applikation, hoechstens bis zum naechsten Termin, und
erledigt dann der Reihe nach:

    1. Anfragen ueber den Socket (steuerung)
    2. Werte der Applikation aus icn_datafields (PdVonDb -> Quellen)
    3. Rolle aus icn.display_id_selected (bei Wechsel: Schleife endet)
    4. Message-Frames von DIA1 abholen (fester Takt, siehe unten)
    5. Prozessdaten der faelligen Sink-Ports lesen
    6. Lebenszeichen im Sekundentakt (--takt) hochzaehlen
    7. Source-Ports senden, die faellig oder geaendert sind

Message-Frames nimmt der Treiber per Interrupt in einen Ring an; abgeholt
werden sie alle --md-takt-dds ms (50), solange eine DDS-Abfrage laeuft oder
eine Verbindung zu DIA1 offen ist, sonst alle --md-takt ms (64) - auch ohne
Abfrage, sonst laeuft der Ring ueber.
"""

import os
import select
import signal
import sys
import time

from . import treiber
from .datenbank import DdsDb, PdDb, PdVonDb
from .dds import DIA1_ADDR, Dia1
from .journal import log
from .optionen import parse_args
from .prozessdaten import PdAbfrage, senken_der_rolle
from .quellen import Quellen, feste_werte_lesen, feste_werte_setzen
from .rolle import ROLLEN, Rollenwechsel, rolle_aus_db, startrolle
from .signale import signale_laden
from .steuerung import Steuerung

# Alle LEBENSMELDUNG s eine Zeile im Journal, dass das Lebenszeichen laeuft
LEBENSMELDUNG = 600
# laengste Wartezeit in select(), auch ohne faelligen Termin
WARTEN_HOECHSTENS = 0.1


class Dienst:
    """Alle Teile des laufenden Dienstes; die Steuerung greift ueber dieses
    Objekt auf sie zu."""

    def __init__(self, o):
        self.o = o
        self.stop = False           # SIGTERM/SIGINT
        self.wechsel = None         # neue Rolle: aufraeumen und neu starten
        self.lebenszeichen = 0
        self.md_naechste = 0.0      # naechstes Abholen der Message-Frames
        self.md_abholungen = 0
        self.abgewiesen = {}        # Signal -> zuletzt gemeldeter Fehler

    def anhalten(self, signum=None, frame=None):
        self.stop = True

    # ------------------------------------------------------------ Start

    def starten(self):
        """Alles einrichten; False (mit Meldung), wenn es nicht geht."""
        o = self.o
        self.mvb = treiber.oeffnen()
        if self.mvb is None:
            return False
        self.rolle, herkunft = startrolle(o)
        # ls: (Port, Laenge, Zykluszeit) des Lebenszeichens, weitere ebenso
        self.adresse, ls, self.weitere = ROLLEN[self.rolle]
        self.signale = self.signale_laden()
        self.pd_db = self.pd_db_starten()
        senken = {}
        if self.pd_db:
            eigene = {ls[0]} | {p for p, _, _ in self.weitere}
            senken = senken_der_rolle(self.signale, eigene)

        self.quellen = Quellen(
            self.mvb, [ls]
            + (list(self.weitere) if o["alle"] else []),
            [s for s in self.signale if s["richtung"] == "schreiben"],
            ls[0], self.pd_db)
        self.quellen.bild_warten = o["bild_warten"]
        self.quellen.lebenszeichen(self.lebenszeichen)
        feste_werte_setzen(self.quellen, feste_werte_lesen(o["werte_datei"])
                           + o["werte"], self.rolle)

        try:
            self.mvb.einrichten(
                self.adresse,
                {p: bytes(b) for p, b in self.quellen.daten.items()},
                {p: groesse for p, (groesse, _) in senken.items()},
                ef1=o["ef1"], leitung_a=o["single"], dsw_md=o["dsw_md"])
        except OSError as e:
            log("Einrichtung fehlgeschlagen: %s" % os.strerror(e.errno))
            self.mvb.schliessen()
            return False
        self.pd = (PdAbfrage(self.mvb, senken, self.pd_db, self.signale)
                   if senken else None)
        # Werte der Applikation aus den Source-Zeilen der Tabelle
        self.von_db = (PdVonDb(o["db_socket"],
                               list(self.quellen.signale.values()),
                               self.pd_db, o["db_takt"])
                       if self.pd_db else None)
        self.steuerung = Steuerung(o["socket"], self)
        self.start_melden(ls[0])

        rolle_db = rolle_aus_db(o, self.pd_db.pymysql if self.pd_db else None)
        self.rollenwechsel = Rollenwechsel(rolle_db, self.rolle,
                                           o["rolle_datei"])
        log("Rolle %s (%s)%s" % (
            self.rolle, herkunft,
            "; folgt icn.display_id_selected (238 = IDU1, 240 = IDU2, "
            "0 = %s)" % o["rolle"] if rolle_db
            else "; Wechsel nur ueber --rolle"))
        self.prozessdaten_melden(senken)

        self.dia = Dia1(self.mvb, DdsDb(o["db_socket"]) if o["db"] else None)
        return True

    def signale_laden(self):
        """Signale der Rolle (Inhalt der Source-Ports, Sink-Ports); ohne
        Signalliste eine leere Liste."""
        try:
            return signale_laden(self.o["signale"], self.rolle)
        except OSError as e:
            log("Signalliste %s: %s - keine Prozessdaten, Source-Ports nur "
                "mit Lebenszeichen und Nullen" % (self.o["signale"],
                                                  e.strerror))
            return []

    def pd_db_starten(self):
        """PdDb, wenn es Signale gibt und Datenbank und Prozessdaten an
        sind (und PyMySQL da ist), sonst None."""
        o = self.o
        if not (self.signale and o["db"] and o["pd"]):
            return None
        pd_db = PdDb(o["db_socket"], self.signale)
        return pd_db if pd_db.pymysql is not None else None

    def start_melden(self, ls_port):
        o = self.o
        log("%s (Geraet %d = %02XH) am MVB: Lebenszeichen auf Port %d alle "
            "%g s, %s, %s, Messages ueber %s%s; Steuerung %s"
            % (self.rolle, self.adresse, self.adresse, ls_port, o["takt"],
               "Leitung A allein" if o["single"] else "zwei Leitungen",
               "MD-Bit im DSW" if o["dsw_md"] else "DSW ohne MD-Bit",
               "EF1" if o["ef1"] else "EF0",
               ", dazu " + "/".join(str(p) for p, _, _ in self.weitere)
               if o["alle"] else "", o["socket"]))

    def prozessdaten_melden(self, senken):
        o = self.o
        if self.pd_db:
            log("Prozessdaten: %d Sink-Ports mit %d Signalen, im Takt ihrer "
                "Zykluszeit gelesen, und %d gesendete Signale - geaenderte "
                "Werte alle 20 ms -> icn.icn_datafields.Value; Werte der "
                "Applikation fuer die %d gesendeten alle %g ms aus der "
                "Tabelle"
                % (len(senken),
                   sum(1 for s in self.signale if s["port"] in senken),
                   sum(1 for s in self.signale
                       if s["richtung"] == "schreiben"),
                   len(self.quellen.signale), o["db_takt"] * 1000))
        elif not (o["db"] and o["pd"]):
            log("Prozessdaten: aus (%s)" % ("--ohne-db" if not o["db"]
                                            else "--ohne-pd"))

    # --------------------------------------------------- Hauptschleife

    def laufen(self):
        """Hauptschleife bis SIGTERM/SIGINT oder Rollenwechsel."""
        self.lz_naechster = time.time() + self.o["takt"]
        self.letzte_meldung = time.time()
        self.md_naechste = time.time()
        while not self.stop and self.wechsel is None:
            self.durchlauf()

    def durchlauf(self):
        if not self.warten():
            return
        self.werte_der_applikation()
        neu = self.rollenwechsel.pruefen()
        if neu:
            self.wechsel = neu
        self.messages_abholen()
        cl, erg = self.dia.check_timeout()
        if erg is not None:
            self.steuerung.senden(cl, erg)
        if self.pd:
            self.pd.abfragen(time.time())
        self.lebenszeichen_zaehlen()
        # Source-Ports im Takt ihrer Zykluszeit und nach jeder Aenderung
        self.quellen.senden(time.time())

    def warten(self):
        """Bis zum naechsten Termin auf den Socket und die Werte der
        Applikation warten, Anfragen gleich bearbeiten. False, wenn ein
        Signal das Warten unterbrochen hat (dann gleich die Schleife neu)."""
        bald = min(self.quellen.naechste(), self.lz_naechster,
                   self.md_naechste)
        if self.pd and self.pd.faellig:
            bald = min(bald, self.pd.naechste())
        wait = min(WARTEN_HOECHSTENS, max(0.0, bald - time.time()))
        try:
            bereit, _, _ = select.select(
                self.steuerung.sockets()
                + ([self.von_db.fd] if self.von_db else []), [], [], wait)
        except InterruptedError:
            return False
        # von_db.fd: abgeholt wird in werte_der_applikation, bei jedem
        # Durchlauf
        self.steuerung.bearbeiten(bereit)
        return True

    def werte_der_applikation(self):
        """Werte, die die Applikation in die Source-Zeilen geschrieben hat,
        setzen (gesendet wird am Ende des Durchlaufs). Abgewiesene Werte
        einmal je Grund ins Journal."""
        if not self.von_db:
            return
        for name, value in self.von_db.abholen():
            grund = self.quellen.aus_db(name, value)
            if grund and self.abgewiesen.get(name) != grund:
                log("Wert der Applikation fuer %s abgewiesen (%s) - "
                    "zurueckgeschrieben" % (name, grund))
            if grund:
                self.abgewiesen[name] = grund
            else:
                self.abgewiesen.pop(name, None)

    def messages_abholen(self):
        """Empfangene Message-Frames leer lesen und an Dia1 geben - im
        festen Takt, auch wenn die Schleife oefter aufwacht."""
        jetzt = time.time()
        if jetzt < self.md_naechste:
            return
        takt = (self.o["md_takt_dds"] if self.dia.pending or self.dia.conns
                else self.o["md_takt"])
        self.md_naechste += takt
        if self.md_naechste <= jetzt:
            self.md_naechste = jetzt + takt
        self.md_abholungen += 1
        while True:
            try:
                f = self.mvb.md_read(DIA1_ADDR)
            except OSError as e:
                log("Message-Empfang: %s" % os.strerror(e.errno))
                break
            if f is None:
                break
            try:
                cl, erg = self.dia.handle(f)
            except OSError as e:
                log("Message-Senden: %s" % os.strerror(e.errno))
                continue
            if erg is not None:
                self.steuerung.senden(cl, erg)

    def lebenszeichen_zaehlen(self):
        if time.time() < self.lz_naechster:
            return
        self.lz_naechster += self.o["takt"]
        self.lebenszeichen = (self.lebenszeichen + 1) & 0xFFFF
        self.quellen.lebenszeichen(self.lebenszeichen)
        if time.time() - self.letzte_meldung >= LEBENSMELDUNG:
            log("Lebenszeichen laeuft, Wert %04X, Frames %d (andere "
                "Geraete %d), Prozessdaten-Lesungen %d"
                % (self.lebenszeichen, self.dia.rx, self.dia.fremd,
                   self.pd.lesungen if self.pd else 0))
            self.letzte_meldung = time.time()

    # ---------------------------------------------------------- Beenden

    def beenden(self):
        """Socket schliessen, Geraet vom Bus nehmen."""
        self.steuerung.schliessen()
        self.mvb.abmelden(self.o["dsw_md"])
        log("beendet, letztes Lebenszeichen %04X" % self.lebenszeichen)


def neu_starten(rolle):
    """Derselbe Prozess (systemd sieht keinen Abbruch) mit denselben
    Optionen, nur der neuen Rolle; Geraet, Sockets und Verbindungen sind
    geschlossen bzw. werden beim exec geschlossen (O_CLOEXEC)."""
    argv, i = [], 1
    while i < len(sys.argv):
        if sys.argv[i] == "--rolle-start":
            i += 2
            continue
        argv.append(sys.argv[i])
        i += 1
    os.execv(sys.executable,
             [sys.executable, sys.argv[0]] + argv + ["--rolle-start", rolle])


def main():
    o = parse_args(sys.argv)
    dienst = Dienst(o)
    signal.signal(signal.SIGTERM, dienst.anhalten)
    signal.signal(signal.SIGINT, dienst.anhalten)
    if not dienst.starten():
        return 1
    dienst.laufen()
    dienst.beenden()
    if dienst.wechsel:
        neu_starten(dienst.wechsel)
    return 0
