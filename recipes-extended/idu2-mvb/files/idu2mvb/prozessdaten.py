"""Prozessdaten der Sink-Ports lesen.

Fuer Prozessdaten gibt es keinen Interrupt: der Controller schreibt sie
selbst in den Traffic Store, read() liefert den Stand oder ETIMEDOUT, wenn
er aelter als die Sink-Time-Schwelle ist. PdAbfrage liest deshalb jeden
Sink-Port der Rolle im Takt seiner Zykluszeit (64..1024 ms) und gibt die
Daten an PdDb weiter. Ist ein Port veraltet, bleibt der letzte Wert stehen.
"""

import errno
import os
import time

from .journal import log
from .signale import pd_wert


# Portgroessen, die der Controller fuer Prozessdaten kennt
PORTGROESSEN = (2, 4, 8, 16, 32)


def senken_der_rolle(signale, eigene_ports):
    """Sink-Ports der Rolle: {Port: (Groesse, Zykluszeit in ms)} - jeder
    Port mit einem gelesenen Signal, ausser den eigenen Source-Ports."""
    senken = {}
    for s in signale:
        if (s["richtung"] == "lesen" and s["port"] not in eigene_ports
                and s["port_bytes"] in PORTGROESSEN):
            senken[s["port"]] = (s["port_bytes"], s["zyklus"])
    return senken


class PdAbfrage:
    """Liest die Sink-Ports im Takt ihrer Zykluszeit (Polling: fuer
    Prozessdaten gibt es keinen Interrupt) und gibt jede Lesung an PdDb
    weiter. Laeuft in der Hauptschleife, wie das Lebenszeichen."""

    def __init__(self, mvb, ports, db, signale):
        self.mvb = mvb
        self.ports = dict(ports)        # Port -> (Laenge, Zyklus in ms)
        self.db = db
        self.signal = {s["name"]: s for s in signale
                       if s["port"] in self.ports}
        self.letzte = {}                # Port -> letzte frische Daten
        self.frisch = {}                # Port -> frisch bei der letzten Lesung
        jetzt = time.time()
        self.faellig = {p: jetzt for p in self.ports}
        self.lesungen = 0

    def naechste(self):
        return min(self.faellig.values(), default=None)

    def abfragen(self, jetzt):
        for port, f in list(self.faellig.items()):
            if f > jetzt:
                continue
            laenge, zyklus = self.ports[port]
            f += zyklus / 1000
            self.faellig[port] = f if f > jetzt else jetzt + zyklus / 1000
            try:
                daten, frisch = self.mvb.pd_read(port, laenge), True
            except OSError as e:
                if e.errno == errno.ETIMEDOUT:
                    daten, frisch = None, False
                elif e.errno == errno.ENETDOWN:
                    continue
                else:
                    log("Port %d nicht lesbar (%s) - wird nicht mehr "
                        "abgefragt" % (port, os.strerror(e.errno)))
                    del self.faellig[port]
                    continue
            self.lesungen += 1
            self.frisch[port] = frisch
            if daten is not None:
                self.letzte[port] = daten
            self.db.melden(port, daten, frisch, jetzt)

    def lesewert(self, name):
        """(Wert, frisch) eines gelesenen Signals aus der letzten Lesung -
        fuer die Rueckmeldungen der Softkeys-Seite, unabhaengig davon, wie
        weit MariaDB ist - oder None."""
        s = self.signal.get(name)
        if s is None:
            return None
        daten = self.letzte.get(s["port"])
        w = pd_wert(s, daten) if daten is not None else None
        return (w[0] if w else None), self.frisch.get(s["port"])
