"""Signalliste und Kodierung der Prozessdaten.

Die Signalliste (/usr/share/idu2-mvb/mvb-signale.tsv) erzeugt
mvbtrak2tsv.py beim Bauen aus der Busbeschreibung "MVB (trak).txt". Jedes
Signal ist ein dict (signale_laden) mit Port, Byte, Bit, Datentyp und
Richtung: "lesen" (Sink, das IDU steht als Empfaenger da) oder "schreiben"
(Source, Telegramm des IDU).

Werte am Bus sind big-endian, ausser icn_datafields sagt Endianness LITTLE
(NC-XTimeDate). In icn_datafields.Value steht der Rohwert nach Type:
BOOLEAN 0/1, UNSIGNED8/16/32/64 als ganze Zahl, Analogwerte roh (25/1024 %
je Schritt); Texte nur als Einzelbytes <Name>_ArrByteN.

    pd_wert / value_text     Portdaten -> Wert (Oberflaeche / Datenbank)
    pd_kodieren              Wert -> Portdaten (Senden)
    wert_aus_value / _text   Text aus der Datenbank / --wert -> Wert
"""

import datetime
import struct


def signale_laden(pfad, rolle):
    """Signale der Rolle aus der Signalliste (mvbtrak2tsv.py), je ein dict
    mit richtung 'lesen' (Sink: das IDU steht als Empfaenger da) oder
    'schreiben' (Source: Telegramm des IDU).

    Texte (datentyp string, AR_CHAR8_n und ARn) zusaetzlich je Byte als
    eigenes Signal <Name>_ArrByte<i> (uint8, Byte byte+i) - so wie sie
    icn_datafields des Applikationsingenieurs fuehrt; nur diese Bytes
    stehen dort, der Text selbst nicht. Gelesene uint64 (NC-XTimeDate,
    frueher AR8) zusaetzlich als <Name>_ArrByte0 mit dem ganzen Wert - so
    liest ihn die Applikation."""
    out = []
    with open(pfad, encoding="utf-8") as f:
        for zeile in f:
            w = zeile.rstrip("\n").split("\t")
            if zeile.startswith("#") or len(w) != 15:
                continue
            (port, tgm, quelle, zyklus, port_bytes, name, typ, datentyp,
             byte, bit, nbytes, faktor, einheit, senken, text) = w
            if quelle == rolle:
                richtung = "schreiben"
            elif rolle in senken.split(","):
                richtung = "lesen"
            else:
                continue
            s = {"port": int(port), "telegramm": tgm, "quelle": quelle,
                 "zyklus": int(zyklus), "port_bytes": int(port_bytes),
                 "name": name, "typ": typ, "datentyp": datentyp,
                 "byte": int(byte), "bit": int(bit),
                 "bytes": int(nbytes), "faktor": float(faktor),
                 "einheit": einheit, "senken": senken, "text": text,
                 "richtung": richtung}
            out.append(s)
            if datentyp == "string":
                for i in range(s["bytes"]):
                    out.append(dict(s, name="%s_ArrByte%d" % (name, i),
                                    datentyp="uint8", byte=s["byte"] + i,
                                    bit=0, bytes=1, faktor=1.0, einheit=""))
            elif datentyp == "uint64" and richtung == "lesen":
                # frueher AR8 (Einzelbytes); die Applikation liest den
                # ganzen Wert unter <Name>_ArrByte0 (NC-XTimeDate)
                out.append(dict(s, name="%s_ArrByte0" % name))
    return out


GANZZAHL = {"uint8": "B", "uint16": "H", "uint32": "I", "uint64": "Q",
            "int16": "h"}


def ordnung(s):
    """Byte-Reihenfolge eines Signals fuer struct: ">" (big-endian, MVB)
    oder "<", wenn icn_datafields.Endianness LITTLE sagt (PdDb.abgleichen
    lernt es, Dienst.endian_uebernehmen traegt es ein, z. B. NC-XTimeDate
    von DIA1)."""
    return "<" if s.get("endian") == "little" else ">"


def endian_setzen(s, endian):
    """Byte-Reihenfolge eines Signals setzen: "little" oder None
    (big-endian wie am MVB)."""
    if endian == "little":
        s["endian"] = "little"
    else:
        s.pop("endian", None)


# Datentypen, deren Bytes von der Byte-Reihenfolge abhaengen
MIT_ORDNUNG = set(GANZZAHL) | {"float", "datetime"}


def pd_wert(s, daten):
    """Wert eines Signals aus den Portdaten (big-endian wie am MVB, ausser
    Endianness LITTLE - ordnung) als (wert, wert_zeit, wert_text, roh) -
    fuer die Oberflaeche und das Setzen (Quellen); in icn_datafields steht
    der Rohwert (value_text) - oder None, wenn der Port dafuer zu kurz ist.

    bool: Bit bit % 8 in Byte byte + bit // 8, roh ist dieses Byte.
    uint8/16/32, int16: Ganzzahl. float: int16 * faktor (1000 Hex = 100 %).
    datetime: Sekunden seit 1970 + Ticks/65536 - als double exakt in wert,
    lesbar (UTC, auf Mikrosekunden) in wert_zeit. string: Zeichen bis zum
    ersten Nullbyte in wert_text."""
    b, dt = s["byte"], s["datentyp"]
    if dt == "bool":
        i = b + s["bit"] // 8
        if i >= len(daten):
            return None
        return (daten[i] >> (s["bit"] % 8)) & 1, None, None, "%02x" % daten[i]
    roh = daten[b:b + s["bytes"]]
    if len(roh) < s["bytes"]:
        return None
    if dt in GANZZAHL:
        return (struct.unpack(ordnung(s) + GANZZAHL[dt], roh)[0], None, None,
                roh.hex(" "))
    if dt == "float":
        # roh ist ein int16, Byte-Reihenfolge wie bei value_text
        return (struct.unpack(ordnung(s) + "h", roh)[0] * s["faktor"], None,
                None, roh.hex(" "))
    if dt == "datetime":
        # je Feld in der Byte-Reihenfolge des Signals: uint32 Sekunden,
        # dann uint16 Ticks (bei big-endian wie bisher ">IH")
        sek, ticks = struct.unpack(ordnung(s) + "IH", roh)
        zeit = datetime.datetime(1970, 1, 1) + datetime.timedelta(
            seconds=sek, microseconds=round(ticks * 1000000 / 65536))
        return (sek + ticks / 65536, zeit.strftime("%Y-%m-%d %H:%M:%S.%f"),
                None, roh.hex(" "))
    if dt == "string":
        text = roh.split(b"\0", 1)[0].decode("latin-1").rstrip()
        return None, None, text, roh.hex(" ")
    return None, None, roh.hex(" "), roh.hex(" ")


def value_text(s, daten):
    """Wert eines Signals fuer icn_datafields.Value: der Rohwert nach Type
    des Applikationsingenieurs - BOOLEAN 0/1, UNSIGNED8/16/32/64 als ganze
    Zahl, Analogwerte also roh (25/1024 % je Schritt). Byte-Reihenfolge
    big-endian wie am MVB, ausser Endianness LITTLE (ordnung). None, wenn der Port
    zu kurz ist oder es dort keine Zeile dafuer gibt (ganze Texte: die
    stehen nur als Einzelbytes _ArrByteN)."""
    if s["datentyp"] == "string":
        return None
    b = s["byte"]
    if s["datentyp"] == "bool":
        i = b + s["bit"] // 8
        return str((daten[i] >> (s["bit"] % 8)) & 1) if i < len(daten) else None
    n = s["bytes"]
    roh = daten[b:b + n]
    if n not in (1, 2, 4, 8) or len(roh) < n:
        return None
    return str(int.from_bytes(roh, "little" if ordnung(s) == "<" else "big"))


def wert_aus_value(s, text):
    """Gegenstueck zu value_text: Wert fuer Quellen.setzen aus dem Text in
    Value. Wirft ValueError, wenn er keine ganze Zahl ist."""
    if text is None:
        raise ValueError("Value ist NULL")
    try:
        z = int(str(text).strip())          # exakt, auch 64 Bit
    except ValueError:
        z = float(str(text).strip())
        if not z.is_integer():
            raise ValueError("keine ganze Zahl")
        z = int(z)
    if s["datentyp"] in ("float", "int16"):     # roh als UNSIGNED16
        if not 0 <= z <= 0xFFFF:
            raise ValueError("UNSIGNED16: 0..65535")
        z = z - 0x10000 if z >= 0x8000 else z
        return z * s["faktor"] if s["datentyp"] == "float" else z
    return z


def pd_kodieren(s, wert, daten):
    """Gegenstueck zu pd_wert: wert in die Portdaten (bytearray) schreiben.
    Wirft ValueError, TypeError oder struct.error, wenn er nicht passt."""
    b, dt = s["byte"], s["datentyp"]
    if dt == "bool":
        i, m = b + s["bit"] // 8, 1 << (s["bit"] % 8)
        if wert not in (0, 1):          # auch True/False
            raise ValueError("bool: 0 oder 1")
        daten[i] = (daten[i] | m) if wert else (daten[i] & ~m & 0xFF)
        return
    n = s["bytes"]
    if dt in GANZZAHL:
        roh = struct.pack(ordnung(s) + GANZZAHL[dt], int(wert))
    elif dt == "float":
        roh = struct.pack(ordnung(s) + "h", round(float(wert) / s["faktor"]))
    elif dt == "datetime":
        t = float(wert)
        sek = int(t)
        roh = struct.pack(ordnung(s) + "IH", sek,
                          min(0xFFFF, round((t - sek) * 65536)))
    elif dt == "string":
        roh = str(wert).encode("latin-1")[:n].ljust(n, b"\0")
    else:
        roh = bytes.fromhex(str(wert))[:n].ljust(n, b"\0")
    daten[b:b + n] = roh


def wert_aus_text(s, text):
    """Wert fuer pd_kodieren aus Text (--wert NAME=WERT)."""
    dt = s["datentyp"]
    if dt == "bool":
        t = text.strip().lower()
        if t in ("1", "true", "ein", "ja"):
            return 1
        if t in ("0", "false", "aus", "nein"):
            return 0
        raise ValueError("bool: 0 oder 1")
    if dt in GANZZAHL:
        return int(text, 0)
    if dt in ("float", "datetime"):
        return float(text)
    return text
