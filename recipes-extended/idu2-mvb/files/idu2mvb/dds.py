"""DDS-Abfrage an DIA1 (Geraet 46 = 2EH) ueber Message-Daten.

Dieselben Frames wie ddsabfrage.py (Mitschnitt des Original-Displays): Das
IDU schickt die Anfrage an DIA1, beantwortet CC/AK und die Reply-Message
von DIA1, nimmt die Daten (Teil 2) entgegen und quittiert sie mit der Reply
des Displays. Geantwortet wird nur auf Frames von DIA1. Ruft DIA1 von sich
aus an, beantwortet der Dienst das ebenfalls und haelt das Ergebnis bereit.

Aufbau der Anfrage laut "MVB Dokumentation IC2000 Payload Structure"
(Abschnitt 4.2.2.1): Datenbytes 0-4 Header, 5 Source, 6 Dest, 8 Command,
10-11 Cache_index, 13 Anzahl, 14-17 Startzeit, 18-21 Endzeit. Commands: 01
REQ_FC erste Seite, 03 INV_CACHE, 05 REQ_NEXT_PAGE_FC naechste Seite; DIA1
antwortet mit FB ANS_FC. Je Anfrage liefert DIA1 hoechstens 25 Meldungen.

Blaettern: Seite 1 = REQ_FC wie im Mitschnitt, jede weitere Seite =
REQ_NEXT_PAGE_FC mit dem Cache_index der Seite davor und den ersten 9 Byte
des Satzes ihrer letzten Meldung; DIA1 macht dahinter weiter. Fuer die
vorige Seite gibt es kein Command: schon geholte Seiten kommen aus dem
Zwischenspeicher (Dia1), bis Seite 1 neu abgefragt wird.

Inhalt: Frame-Aufbau und -Dekodierung, Zerlegen der Antwort in Meldungen
(dds_meldungen), Ablauf der Abfrage (Dia1).
"""

import struct
import time

from .journal import log

DIA1_ADDR = 0x2E
ABFRAGE_TIMEOUT = 15.0
# Takt, in dem die Hauptschleife empfangene Message-Frames aus dem Ring des
# Treibers abholt (der Treiber nimmt sie per Interrupt an): waehrend einer
# DDS-Abfrage bzw. offenen Verbindung zu DIA1 und sonst
MD_TAKT_DDS = 0.05
MD_TAKT = 0.064
# Aufbau wie in ddsabfrage.py: 0..3 Linkkopf (setzt der Treiber), 4 SZ,
# 5..8 Netzkopf, 9 MTC (Bit 7 Caller-Seite, Bits 6..4 Typ 0 CR / 4 CC /
# 1 DT / 6 AK, bei DT Bit 3 letztes Paket und Bits 2..0 Folgenummer);
# CR: 10..11 Ref, 12..15 Laenge, 16 Credit, 18.. Daten; CC: 10..11 Ref,
# 12 Credit; DT: 10.. Daten.

KINDS = {0: "CR", 4: "CC", 1: "DT", 6: "AK"}
# Aus dem Mitschnitt des Displays, ab Offset 4 (SZ). Ref wird ersetzt.
CALL_CR = bytes.fromhex(
    "1b 00e00000 80 0043 0000001c 70 00 0100000001 0501010101 00010415"
    .replace(" ", ""))
CALL_DT = bytes.fromhex(
    "13 00e00000 98 6000475200000100420101200000 0101010100010415"
    .replace(" ", ""))
REPLY_DATA = bytes.fromhex("0100000000010501fb01")
REPLY_PAD = bytes.fromhex("00010415")
CC_CREDIT = 0x10
# Commands der DDS-Abfrage (Datenbyte 8), laut IC2000-Payload-Doku
REQ_FC, INV_CACHE, REQ_NEXT_PAGE_FC = 0x01, 0x03, 0x05


def next_page_data(cache, anzahl, satz):
    """Daten von REQ_NEXT_PAGE_FC (REQ_NEXT_PAGE_FC.txt): Header wie REQ_FC
    mit Command 05, dann Cache_index (16 bit BE), Nb_fault_codes (8 bit),
    00 80 00, Address (16 bit BE), Unk (4 Byte) - die letzten drei sind
    die ersten 9 Byte des Satzes der letzten gezeigten Meldung. DIA1 macht
    hinter dieser Meldung weiter."""
    return (CALL_CR[14:22] + bytes((REQ_NEXT_PAGE_FC,)) + CALL_CR[23:24]
            + struct.pack(">HB", cache, anzahl) + satz)


def request_frames(ref, daten):
    """CR mit den ersten 14 Datenbytes und ein DT (letztes Paket) mit dem
    Rest; reicht fuer Anfragen bis 36 Byte."""
    assert 14 < len(daten) <= 36
    cr = (CALL_CR[:6] + struct.pack(">HI", ref, len(daten)) + CALL_CR[12:14]
          + daten[:14])
    rest = daten[14:]
    return cr, bytes((5 + len(rest),)) + CALL_DT[1:6] + rest


def be16(b, o):
    return (b[o] << 8) | b[o + 1]


def swap_net(net):
    return bytes((net[2], net[3], net[0], net[1]))


def decode(f):
    d = {"src": ((f[2] & 0x0F) << 8) | f[3], "sz": f[4],
         "net": bytes(f[5:9]), "mtc": f[9]}
    d["caller"] = bool(d["mtc"] & 0x80)
    d["kind"] = KINDS.get((d["mtc"] >> 4) & 7, "?")
    end = 5 + d["sz"]
    if d["kind"] == "CR":
        d["ref"] = be16(f, 10)
        d["len"] = struct.unpack(">I", bytes(f[12:16]))[0]
        d["data"] = bytes(f[18:end])
    elif d["kind"] == "CC":
        d["ref"] = be16(f, 10)
    elif d["kind"] == "DT":
        d["seq"] = d["mtc"] & 7
        d["data"] = bytes(f[10:end])
    return d


# Wie ddsabfrage.py: Kopf 13 Byte, dann die Saetze (Index und 32 Byte ab
# 00 80 00, auf Folgeseiten noch 2 Byte davor), danach je Satz ein Klartext
# (CP850, nullterminiert).

DDS_MARK = b"\x00\x80\x00"
DDS_KOPF = 13
# Auf Sekunden genau: der Satz enthaelt nur UNIX-Sekunden, Millisekunden
# gaebe es ohnehin nur als ".000"
NO_TIME = "--.--.---- --:--:--"
PRIO = {0x10: "A", 0x20: "B", 0x30: "C"}


def dds_time(sec):
    if sec == 0xFFFFFFFF:
        return NO_TIME
    return time.strftime("%d.%m.%Y %H:%M:%S", time.gmtime(sec))


def dds_saetze(msg):
    """Saetze einer ANS_FC (Seite 1) oder ANS_NEXT_PAGE_FC (Folgeseiten):
    ([(Index, 32 Byte ab 00 80 00), ...], [Texte als Bytes], FC_in_payload)
    oder None, wenn msg keine solche Antwort ist.

    Kopf 13 Byte: 10 Byte Header, Cache_index (Int16ub), FC_in_payload
    (Int8ub). Dann FC_in_payload Saetze, dann ebenso viele Texte (CP850,
    nullterminiert). Ein Satz ist bei ANS_FC Index (1 Byte) + 32 Byte ab
    00 80 00 (FC_TYPE_1, 33 Byte), bei ANS_NEXT_PAGE_FC steht davor noch
    Req_nb_fc als Int16ul (FC_TYPE_2, 35 Byte; ANS_NEXT_PAGE_FC.txt). Mit
    FC_in_payload = 0 endet die Antwort nach dem Kopf."""
    if len(msg) < DDS_KOPF:
        return None
    n = msg[DDS_KOPF - 1]
    if n == 0:
        return [], [], 0
    for vor in (0, 2):                  # FC_TYPE_1, FC_TYPE_2
        a = DDS_KOPF + vor + 1
        if msg[a:a + 3] == DDS_MARK:
            break
    else:
        return None
    groesse = vor + 33
    saetze = []
    for k in range(n):
        a = DDS_KOPF + groesse * k + vor
        if a + 33 > len(msg) or msg[a + 1:a + 4] != DDS_MARK:
            break
        saetze.append((msg[a], bytes(msg[a + 1:a + 33])))
    texte = msg[DDS_KOPF + groesse * len(saetze):].split(b"\x00")
    return saetze, texte, n


def ereignis_bereich(meld):
    if not meld:
        return "-"
    return "%d..%d" % (meld[0]["ereignisnr"], meld[-1]["ereignisnr"])


def dds_meldungen(msg):
    """Liste der Meldungen als dicts, oder None ohne DDS-Antwort."""
    p = dds_saetze(msg)
    if p is None:
        return None
    saetze, texte, _ = p
    out = []
    for k, (index, r) in enumerate(saetze):
        u16 = lambda o: struct.unpack_from("<H", r, o)[0]
        u32 = lambda o: struct.unpack_from("<I", r, o)[0]
        geht = u32(13)
        out.append({
            "nr": index + 1,
            "kommt": dds_time(u32(9)),
            "geht": dds_time(geht),
            "status": "aktiv" if geht == 0xFFFFFFFF else "gegangen",
            "stoer": u16(27) & 0x7FFF,
            "knoten": "%02X" % r[29],
            "knoten2": "%02X" % r[30],
            "prio": PRIO.get(r[31], "%02X" % r[31]),
            "zaehler": u16(25),
            "uic": "%04X" % u16(19),
            "ref7": u16(21),
            "ref8": u16(23),
            "ereignisnr": struct.unpack_from(">H", r, 3)[0],
            "meldnr": struct.unpack_from(">H", r, 7)[0],
            "text": (texte[k].decode("cp850", errors="replace")
                     if k < len(texte) else ""),
            "roh": r.hex(" "),
        })
    return out


class Dia1:
    """Message-Transport mit DIA1: beantwortet dessen Frames, fuehrt die
    DDS-Abfrage und liefert das Ergebnis an den wartenden Client."""

    def __init__(self, mvb, db=None):
        self.mvb = mvb
        self.db = db            # DdsDb oder None (--ohne-db)
        self.next_ref = 0x0043
        self.conns = {}
        self.pending = None     # laufende Abfrage
        self.letzte = None      # letztes Ergebnis (dict fuer JSON)
        self.rx = 0
        self.fremd = 0
        self.seiten = {}        # Seite -> Ergebnis, seit dem letzten REQ_FC

    def alloc_ref(self):
        ref = self.next_ref
        self.next_ref = (self.next_ref + 1) & 0xFFFF or 1
        return ref

    def tx(self, tail):
        self.mvb.md_write(DIA1_ADDR, tail)

    def seite_abrufen(self, reply_to, seite, anzahl, neu):
        """Seite 1 holt DIA1 mit REQ_FC neu, jede weitere mit
        REQ_NEXT_PAGE_FC. Einen Befehl fuer die vorige Seite gibt es
        nicht; schon geholte Seiten kommen deshalb aus dem Zwischenspeicher,
        und DIA1 bleibt mit seiner Seite im Gleichschritt. neu: Seite 1
        auf jeden Fall neu holen. Liefert (Fehlertext, None), (None,
        Ergebnis) ohne Anfrage an DIA1 oder (None, None), wenn die Anfrage
        laeuft."""
        if seite in self.seiten and not (neu and seite == 1):
            return None, dict(self.seiten[seite], zwischengespeichert=True)
        if seite == 1:
            self.seiten = {}
            self.start(reply_to, seite, anzahl)
            return None, None
        hoechste = max(self.seiten, default=0)
        if not hoechste or seite != hoechste + 1:
            return "Seite %d: zuerst Seite 1 abrufen" % seite, None
        if self.seiten[hoechste]["letzte"]:
            return None, {"ok": True, "seite": seite, "anzahl": 0,
                          "meldungen": [], "letzte": True}
        # weiter hinter der letzten gezeigten Meldung (der letzten der Seite
        # davor); Cache_index unveraendert so, wie DIA1 ihn in der Antwort
        # darauf genannt hat - er ist die Version des DDS-Caches, kein
        # Seitenzaehler
        vorige = self.seiten[hoechste]
        self.start(reply_to, seite, anzahl, vorige["meldungen"][-1],
                   vorige.get("cache_index", 1))
        return None, None

    def start(self, reply_to, seite, anzahl, nach=None, cache=1):
        """REQ_FC (Seite 1) oder, mit nach = letzte gezeigte Meldung,
        REQ_NEXT_PAGE_FC."""
        ref = self.alloc_ref()
        if nach is None:
            # Genau der Mitschnitt; Datenbyte 13 = Anzahl
            cr = (CALL_CR[:6] + struct.pack(">H", ref) + CALL_CR[8:27]
                  + bytes((anzahl,)))
            dt = CALL_DT
            was = "REQ_FC"
        else:
            satz = bytes.fromhex(nach["roh"])[:9]   # 00 80 00 Address Unk
            daten = next_page_data(cache, anzahl, satz)
            cr, dt = request_frames(ref, daten)
            was = ("REQ_NEXT_PAGE_FC nach Address %d (EreignisNr), "
                   "Cache_index %d, Daten %s"
                   % (nach["ereignisnr"], cache, daten.hex(" ")))
        now = time.time()
        self.pending = {"ref": ref, "t0": now, "t_last": now, "cc": False,
                        "antwort": None, "reply_to": reply_to,
                        "seite": seite, "anzahl": anzahl, "dt": dt}
        self.tx(cr)
        log("DDS-Abfrage an DIA1 gesendet, Ref %04X, Seite %d, bis %d "
            "Meldungen: %s" % (ref, seite, anzahl, was))

    def check_timeout(self):
        # Abgebrochen wird erst, wenn DIA1 eine Weile schweigt - viele
        # Meldungen brauchen viele DT-Frames und damit Zeit
        self.verbindungen_pruefen()
        p = self.pending
        if p and time.time() - p["t_last"] > ABFRAGE_TIMEOUT:
            self.pending = None
            grund = ("DIA1 hat die Anfrage nicht angenommen (kein CC)"
                     if not p["cc"] else "keine DDS-Daten von DIA1")
            log("DDS-Abfrage Ref %04X: %s" % (p["ref"], grund))
            return p["reply_to"], {"ok": False, "fehler": grund}
        return None, None

    def verbindungen_pruefen(self):
        """Verbindungen von DIA1, die seit ABFRAGE_TIMEOUT kein Frame mehr
        bekamen (abgebrochene Uebertragung), verwerfen - samt Puffer; ohne
        offene Verbindung holt die Hauptschleife wieder im langsamen Takt
        ab. Je Verbindung eine Zeile im Journal."""
        jetzt = time.time()
        for key, c in list(self.conns.items()):
            if jetzt - c["t"] > ABFRAGE_TIMEOUT:
                del self.conns[key]
                log("Verbindung mit DIA1 (Ref %04X, Netz %s) nach %d von %d "
                    "Byte abgebrochen - verworfen"
                    % (c["ref"], key.hex(" "), len(c["data"]), c["len"]))

    def handle(self, f):
        """Ein empfangenes Frame. Liefert (Client, Antwort) oder
        (None, None)."""
        self.rx += 1
        d = decode(f)
        if d["src"] != DIA1_ADDR:
            self.fremd += 1
            return None, None
        if self.pending:
            self.pending["t_last"] = time.time()
        back = swap_net(d["net"])
        side = 0x00 if d["caller"] else 0x80     # wir: die Gegenseite
        key = d["net"]
        if d["kind"] == "CR":
            self.tx(bytes((0x08,)) + back + bytes((side | 0x41,))
                    + struct.pack(">H", d["ref"]) + bytes((CC_CREDIT,)))
            # t: letztes Frame dieser Verbindung (verbindungen_pruefen)
            self.conns[key] = {"ref": d["ref"], "len": d["len"],
                               "data": bytearray(d["data"]),
                               "call": d["caller"], "net": d["net"],
                               "t": time.time()}
            return self.check_done(key)
        if d["kind"] == "DT":
            self.tx(bytes((0x05,)) + back
                    + bytes((side | 0x60 | ((d["seq"] + 1) & 7),)))
            c = self.conns.get(key)
            if c is None:
                return None, None
            c["data"] += d["data"]
            c["t"] = time.time()
            return self.check_done(key)
        if d["kind"] == "CC":
            p = self.pending
            if p and d["ref"] == p["ref"] and not p["cc"]:
                p["cc"] = True
                self.tx(p["dt"])
        return None, None

    def check_done(self, key):
        c = self.conns[key]
        if len(c["data"]) < c["len"]:
            return None, None
        msg = bytes(c["data"][:c["len"]])
        del self.conns[key]
        p = self.pending
        if not c["call"]:
            # Reply von DIA1 auf unsere Anfrage
            if p:
                p["antwort"] = msg.hex()
            return None, None
        # Daten von DIA1 (Teil 2): Reply des Displays, dann auswerten
        # Quittung: derselbe Befehl ohne Payload, also die 10 Byte Header
        # der Antwort (bei ANS_FC gleich REPLY_DATA aus dem Mitschnitt)
        ref = self.alloc_ref()
        quittung = msg[:10] if len(msg) >= 10 else REPLY_DATA
        self.tx(bytes((0x17,)) + swap_net(c["net"]) + bytes((0x00,))
                + struct.pack(">HI", ref, len(quittung))
                + bytes((0x70, 0x00)) + quittung + REPLY_PAD)
        meld = dds_meldungen(msg) or []
        erg = {"ok": True, "anzahl": len(meld), "bytes": len(msg),
               "zeit": time.strftime("%d.%m.%Y %H:%M:%S"),
               "kopf": msg[:DDS_KOPF].hex(" "), "meldungen": meld}
        # Kopf der Antwort: 8 Command (ANS_FC = FB), 10-11 Cache_index
        # (Version des DDS-Caches bei DIA1), 12 Anzahl der Saetze
        if len(msg) >= 13:
            erg["cache_index"] = be16(msg, 10)
        log("DDS-Daten von DIA1: %d Byte, %d Meldungen, EreignisNr %s, "
            "Kopf %s" % (len(msg), len(meld), ereignis_bereich(meld),
                         erg["kopf"]))
        if not p:
            self.letzte = erg           # DIA1 hat von sich aus geschickt
            if self.db:
                self.db.speichern(erg, None)
            return None, erg
        erg["angefragt"] = p["anzahl"]
        if p["antwort"]:
            erg["antwort"] = p["antwort"]
        self.auswerten(p, meld, erg)
        if self.db:
            self.db.speichern(erg, erg["seite"])
        erg["dauer_s"] = round(time.time() - p["t0"], 2)
        self.pending = None
        self.letzte = erg
        return p["reply_to"], erg

    def auswerten(self, p, meld, erg):
        """Seite einordnen und zwischenspeichern."""
        seite = p["seite"]
        gezeigt = {m["ereignisnr"] for e in self.seiten.values()
                   for m in e["meldungen"]}
        neu = [m for m in meld if m["ereignisnr"] not in gezeigt]
        if meld and not neu:
            # Falls DIA1 nach der letzten Seite von vorn anfaengt
            erg["hinweis"] = ("DIA1 lieferte nur schon gezeigte Meldungen - "
                              "als Ende der Liste genommen")
            meld = []
        elif len(neu) < len(meld):
            erg.setdefault("hinweis", "%d Meldung(en) standen schon auf "
                           "frueheren Seiten - neue Ereignisse bei DIA1?"
                           % (len(meld) - len(neu)))
        if "hinweis" in erg:
            log("Seite %d: %s" % (seite, erg["hinweis"]))
        anfang = (seite - 1) * p["anzahl"] + 1
        for k, m in enumerate(meld):
            m["pos"] = anfang + k
        erg.update(seite=seite, anzahl=len(meld), meldungen=meld,
                   letzte=len(meld) < p["anzahl"])
        if meld or seite == 1:
            self.seiten[seite] = erg
