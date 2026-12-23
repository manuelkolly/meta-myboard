"""Nachbauten fuer die Tests: Treiber, Uhr, Signale, Source-Ports."""

import time

from idu2mvb.quellen import Quellen

# Laenge je Datentyp, wenn der Test keine nennt
LAENGE = {"bool": 1, "uint8": 1, "uint16": 2, "int16": 2, "float": 2,
          "uint32": 4, "uint64": 8, "datetime": 6}

# Source-Ports wie IDU2: (Port, Laenge, Zykluszeit in ms)
PORTS_IDU2 = [(491, 4, 256), (492, 8, 256), (498, 16, 1024)]


class FakeMvb:
    """Statt treiber.Mvb: merkt sich, was gesendet wurde."""

    def __init__(self):
        self.pd = []            # (Port, Daten)
        self.md = []            # (Ziel, Frame ab SZ)
        self.empfang = []       # Frames fuer md_read
        self.pd_fehler = None   # OSError fuer pd_write
        self.sink = {}          # Port -> Daten oder OSError fuer pd_read

    def pd_read(self, port, laenge):
        w = self.sink[port]
        if isinstance(w, OSError):
            raise w
        return w[:laenge]

    def pd_write(self, port, daten):
        if self.pd_fehler:
            raise self.pd_fehler
        self.pd.append((port, bytes(daten)))

    def md_write(self, ziel, tail):
        self.md.append((ziel, bytes(tail)))

    def md_read(self, adresse):
        return self.empfang.pop(0) if self.empfang else None


class Uhr:
    """Ersatz fuer das Modul time in einem Modul (monkeypatch.setattr):
    time() steht, bis der Test t stellt; alles andere ist das echte."""

    def __init__(self, t=1000.0):
        self.t = t

    def time(self):
        return self.t

    def __getattr__(self, name):
        return getattr(time, name)


def signal(name, port, byte, datentyp, laenge=None, bit=0, faktor=1.0,
           richtung="schreiben"):
    """Signal-dict wie aus signale_laden, nur mit den noetigen Feldern."""
    return {"name": name, "port": port, "byte": byte, "bit": bit,
            "bytes": LAENGE.get(datentyp, 1) if laenge is None else laenge,
            "datentyp": datentyp, "faktor": faktor, "richtung": richtung}


def signale_idu2():
    """Ein paar Source-Signale von IDU2 und ein Sink-Signal."""
    return [
        signal("IDU2-XMVBLifeSig", 491, 0, "uint16"),
        signal("IDU2-BTestSound", 491, 2, "bool", bit=0),      # Bild 100
        signal("IDU2-BTrLightOn", 491, 2, "bool", bit=1),      # Bild 200
        signal("IDU2-BSrVent1Up", 491, 2, "bool", bit=2),      # ohne Bild
        signal("IDU2-XWert", 492, 0, "uint16"),
        signal("IDU2-XScreenNum", 498, 0, "uint16"),
        signal("IDU2-XName", 498, 2, "string", laenge=8),
        signal("TT-MTrLightOn", 290, 0, "bool", richtung="lesen"),
    ]


def quellen_idu2(mvb, db=None):
    return Quellen(mvb, PORTS_IDU2,
                   [s for s in signale_idu2()
                    if s["richtung"] == "schreiben"], 491, db)
