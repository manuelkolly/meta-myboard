"""Zugriff auf den MVB-Controller ueber /dev/mvblli0 (Treiber pixy-mvblli).

Alles, was das Geraet beruehrt, steht hier: oeffnen, einrichten (Adresse,
Ports, Leitungen, Messages), Prozessdaten und Message-Frames lesen und
schreiben, abmelden. Die anderen Module sehen nur die Klasse Mvb.

Der Treiber erwartet je Zugriff eine Struktur von 38 Byte: Typ (PD oder
MD_LOW) und Port bzw. Zieladresse als zwei uint16 little-endian, dann die
Daten. Als Laenge des read()/write() sieht er die Portgroesse (Prozessdaten)
bzw. 32 (ein Message-Frame).

/dev/mvblli0 ist exklusiv: laeuft idu2-mvb, koennen andere Werkzeuge
(ddsabfrage.py, mvbdiff.py) das Geraet nicht oeffnen.
"""

import errno
import fcntl
import os
import struct
import time

from .journal import log

DEV = "/dev/mvblli0"
IOC = {
    "WRITE_DEV_ADDR": 0x40024C02,
    "WRITE_DSW":      0x40044C04,
    "START":          0x00004C05,
    "STOP":           0x00004C06,
    "PD_CONF":        0x40024C0C,
    "MD_CONF":        0x40024C0E,
    "WRITE_CONTROL":  0x40064C14,
    "HWINIT":         0x40104C15,
}
PD, MD_LOW = 1, 3
PD_SINK, PD_SRC = 1, 2
DSW_MD = 0x1000
CTRL_CLEAR, CTRL_LINE_A = 0x03, 0x08
# Kurz nach dem Booten kann /dev/mvblli0 noch fehlen: so lange warten
OEFFNEN_FRIST = 60


def frame(tail):
    """Message-Frame fuer den Treiber: 4 Byte Linkkopf (setzt der Treiber),
    dann tail, auf 32 Byte aufgefuellt."""
    f = bytes(4) + tail
    return f + bytes(32 - len(f))


def oeffnen(pfad=DEV, frist=OEFFNEN_FRIST):
    """Mvb fuer pfad, oder None (mit Meldung), wenn es nach frist Sekunden
    noch fehlt oder eine andere Anwendung es haelt."""
    t0 = time.time()
    while True:
        try:
            return Mvb(os.open(pfad, os.O_RDWR))
        except OSError as e:
            if time.time() - t0 > frist or e.errno == errno.EBUSY:
                log("%s nicht zu oeffnen: %s%s" % (
                    pfad, os.strerror(e.errno),
                    " - eine andere Anwendung haelt es"
                    if e.errno == errno.EBUSY else ""))
                return None
            time.sleep(1)


class Mvb:
    """/dev/mvblli0: Einrichtung, Prozess- und Message-Daten."""

    def __init__(self, fd):
        self.fd = fd

    def io(self, name, arg=0):
        req = IOC[name]
        req = req - (1 << 32) if req >= (1 << 31) else req
        if isinstance(arg, bytearray):
            return fcntl.ioctl(self.fd, req, arg, True)
        return fcntl.ioctl(self.fd, req, arg)

    def einrichten(self, adresse, quellen, senken, ef1=True, leitung_a=True,
                   dsw_md=True):
        """Geraet an den Bus bringen, wie im erfolgreichen Lauf stufe8/ef1
        (2026-10-12).

        quellen: {Port: erste Daten (bytes)} - gesendete Ports; sie werden
        erst mit dem ersten write() aktiv. senken: {Port: Groesse in Byte}.
        ef1: Messages ueber EF1 anmelden (MD_CONF mit negativer Prioritaet),
        sonst EF0. leitung_a: Einleitungsbetrieb auf Leitung A, sonst beide
        Leitungen. dsw_md: MD-Bit im DSW setzen. Wirft OSError."""
        cfg = struct.pack("<H", len(quellen) + len(senken))
        for p, daten in quellen.items():
            cfg += struct.pack("<HHH", p, len(daten), PD_SRC)
        for p, groesse in sorted(senken.items()):
            cfg += struct.pack("<HHH", p, groesse, PD_SINK)
        self.io("WRITE_DEV_ADDR", adresse)
        self.io("HWINIT", bytearray(struct.pack("<QBBHHB x",
                                                0, 1, 1, 0xFFF, 0xFFF, 0)))
        self.io("MD_CONF", bytearray(struct.pack("<H", 0xFFFF if ef1 else 0)))
        self.io("PD_CONF", bytearray(cfg))
        for p, daten in quellen.items():
            self.pd_write(p, daten)
        cmd = CTRL_CLEAR | (CTRL_LINE_A if leitung_a else 0)
        self.io("WRITE_CONTROL", bytearray(struct.pack("<HHBx", adresse, 43,
                                                       cmd)))
        if dsw_md:
            self.io("WRITE_DSW", (DSW_MD << 16) | DSW_MD)
        self.io("START")

    def abmelden(self, dsw_md=True):
        """STOP und close() nehmen das Geraet vom Bus und setzen den
        Controller zurueck. Fehler dabei zaehlen nicht mehr."""
        try:
            self.io("STOP")
        except OSError:
            pass
        if dsw_md:
            try:
                self.io("WRITE_DSW", DSW_MD << 16)
            except OSError:
                pass
        self.schliessen()

    def schliessen(self):
        os.close(self.fd)

    def pd_write(self, port, data):
        # Der Treiber liest die vollen 38 Byte, als Laenge sieht er die
        # Portgroesse
        buf = bytearray(38)
        struct.pack_into("<HH", buf, 0, PD, port)
        buf[4:4 + len(data)] = data
        os.writev(self.fd, [memoryview(buf)[:len(data)]])

    def pd_read(self, port, size):
        """Daten eines Sink-Ports; OSError ETIMEDOUT, wenn sie aelter als
        die Sink-Time-Schwelle sind. Wie bei pd_write ist die Laenge die
        Portgroesse, der Treiber nimmt die ganze Struktur."""
        buf = bytearray(38)
        struct.pack_into("<HH", buf, 0, PD, port)
        os.readv(self.fd, [memoryview(buf)[:size]])
        return bytes(buf[4:4 + size])

    def md_write(self, dest, tail):
        buf = bytearray(38)
        struct.pack_into("<HH", buf, 0, MD_LOW, dest)
        buf[4:36] = frame(tail)
        os.writev(self.fd, [memoryview(buf)[:32]])

    def md_read(self, adresse):
        """Naechstes empfangenes Frame (Gegenstelle adresse) oder None."""
        buf = bytearray(38)
        struct.pack_into("<HH", buf, 0, MD_LOW, adresse)
        try:
            os.readv(self.fd, [memoryview(buf)[:32]])
        except OSError as e:
            if e.errno in (errno.ENOBUFS, errno.EAGAIN, errno.ENETDOWN):
                return None
            raise
        return bytes(buf[4:36])
