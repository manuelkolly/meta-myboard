"""Source-Ports der Rolle: Inhalt, Pulse, Bildnummer, Senden.

Alle Source-Ports der Rolle (IDU2: 491, 492, 498; IDU1: 481, 488, 489; mit
--nur-lebenszeichen nur der erste) werden im Takt ihrer Zykluszeit und
sofort nach jeder Aenderung gesendet. Jedes Signal darin hat einen Wert -
Vorgabe 0, fuer Befehle und Softkeys "nicht gedrueckt" -, fest gesetzt in
quellen.conf bzw. mit --wert, zur Laufzeit ueber den Socket (setzen,
softkey) oder von der Applikation in icn_datafields.Value (PdVonDb).

Das Lebenszeichen (XMVBLifeSig ab Byte 0 des ersten Ports, CARD16) zaehlt
der Dienst im Sekundentakt hoch; Werte der Applikation dafuer uebergeht er
still. Ohne laufendes Lebenszeichen gilt das IDU fuer FLG und DIA1 als nicht
da.

Softkeys mit Bildnummer (softkeys.SOFTKEY_BILD): erst XScreenNum setzen;
war es eine andere Nummer, folgt der Puls --bild-wartezeit s spaeter, sein
Loslassen ebenso (die Pulslaenge bleibt).
"""

import os
import struct
import time

from .journal import log
from .signale import (MIT_ORDNUNG, endian_setzen, pd_kodieren, pd_wert,
                      wert_aus_text, wert_aus_value)
from .softkeys import BILD_WARTEN, SOFTKEY_BILD


class Quellen:
    """Inhalt der Source-Ports der Rolle und ihr Senden.

    Jeder Port hat einen Puffer in Portlaenge, jedes Signal darin einen
    Wert: Vorgabe 0 bzw. leer - fuer Befehle und Softkeys "nicht
    gedrueckt". Setzen lassen sie sich mit --wert NAME=WERT und ueber den
    Socket ({"befehl": "setzen", "signal": ..., "wert": ..., "dauer": s}),
    mit "dauer" als Puls: danach gilt wieder der vorige Wert. Das
    Lebenszeichen fuehrt der Dienst selbst.

    Gesendet wird jeder Port im Takt seiner Zykluszeit - der Busmaster holt
    ihn in diesem Takt - und sofort nach jeder Aenderung; jedes Senden geht
    mit allen Signalen an PdDb.

    Softkeys mit Bildnummer (SOFTKEY_BILD), von der Oberflaeche oder der
    Applikation: Steht in XScreenNum eine andere Nummer, setzt mit_bild
    sie sofort und plant den Softkey bild_warten Sekunden spaeter (siehe
    BILD_WARTEN; den Port mit der Nummer holt der Busmaster nur alle
    1024 ms). Was danach fuer
    denselben Softkey kommt - das Loslassen der Applikation - wird um
    dieselbe Zeit verschoben, so bleibt die Pulslaenge. Wechselt die
    Bildnummer, bevor ein geplanter Softkey hinaus ist, verfaellt sein
    Druecken (Meldung im Journal), ein Loslassen geht sofort hinaus - es
    bleibt nichts gedrueckt haengen."""

    def __init__(self, mvb, ports, signale, ls_port, db):
        self.mvb = mvb
        self.db = db
        self.daten = {p: bytearray(n) for p, n, _ in ports}
        self.zyklus = {p: z for p, _, z in ports}
        self.signale = {s["name"]: s for s in signale
                        if s["port"] in self.daten}
        self.ls_port = ls_port
        self.faellig = {p: 0.0 for p in self.daten}      # gleich senden
        self.pulse = {}         # Signal -> (Ende, Wert danach)
        self.fehler = {}        # Port -> Zahl der Fehlversuche
        self.bild_signal = next((n for n in self.signale
                                 if n.endswith("-XScreenNum")), None)
        self.bild_warten = BILD_WARTEN
        self.bild_bereit = 0.0  # ab dann gilt die Bildnummer als bei FLG2N
        self.geplant = []       # [Zeit, Signal, Wert, Dauer, Bild]
        self.versatz = {}       # Signal -> Verschiebung, bis losgelassen

    def lebenszeichen(self, wert):
        struct.pack_into(">H", self.daten[self.ls_port], 0, wert)
        self.faellig[self.ls_port] = 0.0

    def setzen(self, name, wert, dauer=None):
        """Signal setzen; liefert einen Fehlertext oder None."""
        s = self.signale.get(name)
        if s is None:
            return "kein Source-Signal dieser Rolle: %s" % name
        if s["port"] == self.ls_port and s["byte"] < 2:
            return "das Lebenszeichen fuehrt der Dienst selbst"
        puffer = bytearray(self.daten[s["port"]])
        vorher = pd_wert(s, bytes(puffer))
        try:
            pd_kodieren(s, wert, puffer)
        except (ValueError, TypeError, OverflowError, struct.error,
                UnicodeError) as e:
            return "%s (%s): %s" % (name, s["datentyp"], e)
        self.daten[s["port"]][:] = puffer
        self.faellig[s["port"]] = 0.0
        if name == self.bild_signal and pd_wert(s, bytes(puffer)) != vorher:
            self.bild_bereit = time.time() + self.bild_warten
        if dauer:
            alt = self.pulse.get(name)
            danach = alt[1] if alt else (vorher[2] if s["datentyp"] == "string"
                                         else vorher[0])
            self.pulse[name] = (time.time() + float(dauer), danach)
        else:
            self.pulse.pop(name, None)
        return None

    def pruefen(self, name, wert):
        """Fehlertext, wenn setzen den Wert abweisen wuerde, sonst None."""
        s = self.signale.get(name)
        if s is None:
            return "kein Source-Signal dieser Rolle: %s" % name
        if s["port"] == self.ls_port and s["byte"] < 2:
            return "das Lebenszeichen fuehrt der Dienst selbst"
        try:
            pd_kodieren(s, wert, bytearray(self.daten[s["port"]]))
        except (ValueError, TypeError, OverflowError, struct.error,
                UnicodeError) as e:
            return "%s (%s): %s" % (name, s["datentyp"], e)
        return None

    def bild_fuer(self, name):
        """Bildnummer, die der Softkey verlangt, oder None."""
        if self.bild_signal is None or name not in self.signale:
            return None
        return SOFTKEY_BILD.get(name.split("-", 1)[-1])

    def bild(self):
        s = self.signale[self.bild_signal]
        return pd_wert(s, bytes(self.daten[s["port"]]))[0]

    def mit_bild(self, name, wert, dauer=None):
        """Wie setzen, fuer einen Softkey aber erst seine Bildnummer (siehe
        oben). Liefert (Fehlertext oder None, Verzoegerung in s)."""
        bild = self.bild_fuer(name)
        if bild is None:
            return self.setzen(name, wert, dauer), 0.0
        grund = self.pruefen(name, wert)
        if grund:
            return grund, 0.0
        jetzt = time.time()
        if wert and self.bild() != bild:
            self.bild_wechsel(bild)
        if name in self.versatz:            # verschoben, bis losgelassen
            zeit = jetzt + self.versatz[name]
        elif wert and jetzt < self.bild_bereit:
            zeit = self.bild_bereit
            if dauer is None:               # Loslassen kommt noch
                self.versatz[name] = zeit - jetzt
        else:
            return self.setzen(name, wert, dauer), 0.0
        self.geplant.append([zeit, name, wert, dauer, bild])
        if self.db:
            self.db.halten(name, True)
        return None, zeit - jetzt

    def bild_wechsel(self, bild):
        """Bildnummer setzen; geplante Softkeys anderer Bilder: Druecken
        verfaellt, Loslassen geht sofort hinaus."""
        for g in [g for g in self.geplant if g[4] != bild]:
            self.ausplanen(g)
            if g[2]:
                log("Softkey %s verworfen: Bildnummer wechselt auf %d, bevor "
                    "er hinaus war" % (g[1], bild))
                self.versatz.pop(g[1], None)
            else:
                self.setzen(g[1], g[2], g[3])
        self.setzen(self.bild_signal, bild)

    def ausplanen(self, g):
        self.geplant.remove(g)
        if not any(x[1] == g[1] for x in self.geplant):
            if not g[2]:
                self.versatz.pop(g[1], None)
            if self.db:
                self.db.halten(g[1], False)

    def geplant_fuer(self, name):
        return any(g[1] == name for g in self.geplant)

    def aus_db(self, name, value):
        """Wert, den die Applikation in icn_datafields.Value des Signals
        geschrieben hat (PdVonDb, Rohwert nach Type); liefert einen
        Fehlertext oder None. Der Port geht in jedem Fall gleich hinaus -
        PdDb schreibt dabei die Zeile nach, einen abgewiesenen Wert mit dem
        gueltigen zurueck.

        Ausnahme: das eigene Lebenszeichen (XMVBLifeSig der Rolle). Das
        fuehrt der Dienst selbst; manche Applikationen schreiben es aus
        ihrer eigenen Logik trotzdem mit. Solche Werte werden still
        uebergangen - keine Meldung, kein zusaetzliches Senden. PdDb kennt
        den Wert der Applikation (app_wert) und ueberschreibt ihn beim
        naechsten regulaeren Senden des Ports (hoechstens ein Zyklus,
        256 ms) mit dem gesendeten."""
        s = self.signale[name]
        if self.db:
            self.db.app_wert(name, value)
        if s["port"] == self.ls_port and s["byte"] < 2:
            return None
        try:
            w = wert_aus_value(s, value)
        except (ValueError, TypeError) as e:
            grund = "Value %r: %s" % (value, e)
        else:
            jetzt = pd_wert(s, bytes(self.daten[s["port"]]))
            # schon gesendet (etwa ein laufender Puls) und nichts geplant:
            # nicht setzen
            if (jetzt[0] != w or name in self.versatz
                    or self.geplant_fuer(name)):
                grund = self.mit_bild(name, w)[0]
            else:
                grund = None
        self.faellig[s["port"]] = 0.0
        return grund

    def endian_umstellen(self, s, endian):
        """Byte-Reihenfolge eines Signals umstellen ("little" oder None;
        Dienst.endian_uebernehmen). Ist es ein gesendetes, dessen Bytes von
        ihr abhaengen: Wert in der alten Reihenfolge lesen, in der neuen
        kodieren und den Port gleich senden - der Wert bleibt derselbe.
        Liefert einen Fehlertext oder None."""
        if s.get("endian") == endian:
            return None
        # gesendet und nicht das Lebenszeichen (das kodiert der Dienst)
        gesendet = (self.signale.get(s["name"]) is s
                    and not (s["port"] == self.ls_port and s["byte"] < 2))
        if not gesendet or s["datentyp"] not in MIT_ORDNUNG:
            endian_setzen(s, endian)
            return None
        puffer = self.daten[s["port"]]
        vorher = pd_wert(s, bytes(puffer))
        endian_setzen(s, endian)
        if vorher is None:                  # Port zu kurz
            return None
        neu = bytearray(puffer)
        try:
            pd_kodieren(s, vorher[0], neu)
        except (ValueError, TypeError, OverflowError, struct.error) as e:
            return "%s (%s): %s" % (s["name"], s["datentyp"], e)
        puffer[:] = neu
        self.faellig[s["port"]] = 0.0
        return None

    def werte(self):
        out = []
        for s in self.signale.values():
            w = pd_wert(s, bytes(self.daten[s["port"]]))
            out.append({"signal": s["name"], "port": s["port"],
                        "datentyp": s["datentyp"],
                        "wert": w[2] if s["datentyp"] == "string" else w[0]})
        return out

    def naechste(self):
        return min(list(self.faellig.values())
                   + [e for e, _ in self.pulse.values()]
                   + [g[0] for g in self.geplant])

    def senden(self, jetzt):
        for g in sorted(self.geplant, key=lambda g: g[0]):
            zeit, name, wert, dauer, bild = g
            if zeit > jetzt:
                continue
            if wert and self.bild() != bild:     # inzwischen anderes Bild
                self.ausplanen(g)
                self.versatz.pop(name, None)
                log("Softkey %s verworfen: Bildnummer ist %s statt %d"
                    % (name, self.bild(), bild))
                continue
            if wert and jetzt < self.bild_bereit:
                g[0] = self.bild_bereit         # Nummer kam erneut
                continue
            self.ausplanen(g)
            grund = self.setzen(name, wert, dauer)
            if grund:
                log("Softkey %s: %s" % (name, grund))
        for name, (ende, danach) in list(self.pulse.items()):
            if ende <= jetzt:
                del self.pulse[name]
                self.setzen(name, danach)
        for port, f in self.faellig.items():
            if f > jetzt:
                continue
            daten = bytes(self.daten[port])
            self.faellig[port] = jetzt + self.zyklus[port] / 1000
            try:
                self.mvb.pd_write(port, daten)
            except OSError as e:
                n = self.fehler.get(port, 0) + 1
                self.fehler[port] = n
                if n == 1:
                    log("Port %d nicht geschrieben: %s"
                        % (port, os.strerror(e.errno)))
                continue
            if self.fehler.pop(port, 0):
                log("Port %d wieder geschrieben" % port)
            if self.db:
                self.db.melden(port, daten, True, jetzt)


def feste_werte_lesen(pfad):
    """Zeilen NAME=WERT aus quellen.conf als [(Name, Text)]; Leerzeichen
    im Wert bleiben, Zeilen mit # am Anfang zaehlen nicht. Fehlt die Datei,
    eine leere Liste."""
    werte = []
    try:
        with open(pfad, encoding="utf-8") as f:
            for zeile in f:
                name, gleich, text = zeile.rstrip("\r\n").partition("=")
                if gleich and not name.lstrip().startswith("#"):
                    werte.append((name.strip(), text))
    except FileNotFoundError:
        pass
    except OSError as e:
        log("%s: %s" % (pfad, e.strerror))
    return werte


def feste_werte_setzen(quellen, werte, rolle):
    """Feste Werte [(Name, Text)] setzen (erst quellen.conf, dann --wert);
    jeder mit einer Zeile im Journal."""
    for name, text in werte:
        s = quellen.signale.get(name)
        try:
            grund = (quellen.setzen(name, wert_aus_text(s, text)) if s
                     else "kein gesendetes Source-Signal der Rolle %s" % rolle)
        except ValueError as e:
            grund = "%s: %s" % (s["datentyp"], e)
        log("--wert %s=%s: %s" % (name, text, grund or "gesetzt"))
