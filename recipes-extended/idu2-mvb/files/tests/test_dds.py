"""dds: Antworten von DIA1 zerlegen, Ablauf der Abfrage, Verbindungen."""

import struct

import pytest

from hilfen import FakeMvb, Uhr
from idu2mvb import dds
from idu2mvb.dds import (ABFRAGE_TIMEOUT, DIA1_ADDR, NO_TIME, Dia1,
                         dds_meldungen, dds_saetze)

NETZ = bytes((0x01, 0x02, 0x03, 0x04))
KOMMT = 1700000000                      # 14.11.2023 22:13:20 UTC


def satz(ereignisnr, geht=0xFFFFFFFF, prio=0x10):
    """32 Byte ab 00 80 00 wie in einer ANS_FC."""
    r = bytearray(32)
    r[0:3] = b"\x00\x80\x00"
    struct.pack_into(">H", r, 3, ereignisnr)
    struct.pack_into(">H", r, 7, 4711)                 # MeldNr
    struct.pack_into("<II", r, 9, KOMMT, geht)
    struct.pack_into("<H", r, 19, 0x1234)              # UIC
    struct.pack_into("<HH", r, 25, 5, 0x8123)          # Zaehler, Stoer
    r[29:32] = bytes((0x2E, 0x01, prio))
    return bytes(r)


def antwort(saetze, texte, vor=b""):
    """ANS_FC (vor leer) oder ANS_NEXT_PAGE_FC (vor 2 Byte)."""
    kopf = bytes(10) + struct.pack(">HB", 7, len(saetze))
    return (kopf + b"".join(vor + bytes((i,)) + r
                            for i, r in enumerate(saetze))
            + b"".join(t + b"\0" for t in texte))


def frame(mtc, rest, src=DIA1_ADDR):
    tail = NETZ + bytes((mtc,)) + rest
    return bytes((0, 0, src >> 8, src & 0xFF, len(tail))) + tail


def cr(ref, laenge, daten, src=DIA1_ADDR):
    """Verbindungsaufbau von DIA1 (Caller) mit den ersten Daten."""
    return frame(0x80, struct.pack(">HI", ref, laenge) + b"\x10\x00"
                 + daten, src)


def dt(seq, daten):
    return frame(0x90 | seq, daten)


def test_dds_saetze_keine_antwort():
    assert dds_saetze(b"\0" * 12) is None
    # Saetze angekuendigt, aber keine Marke 00 80 00
    assert dds_saetze(bytes(12) + b"\x01" + bytes(40)) is None


def test_dds_saetze_leere_seite():
    assert dds_saetze(bytes(12) + b"\x00") == ([], [], 0)


def test_dds_saetze_erste_und_folgeseite_gleich():
    for vor in (b"", b"\x02\x00"):
        saetze, texte, n = dds_saetze(antwort([satz(10), satz(11)],
                                              [b"A", b"B"], vor))
        assert n == 2
        assert [i for i, _ in saetze] == [0, 1]
        assert saetze[1][1] == satz(11)
        assert texte[:2] == [b"A", b"B"]


def test_dds_saetze_abgeschnittene_antwort_nur_ganze_saetze():
    msg = antwort([satz(10), satz(11)], [])[:13 + 33 + 20]
    saetze, _, n = dds_saetze(msg)
    assert n == 2 and len(saetze) == 1


def test_dds_meldungen_felder():
    meld = dds_meldungen(antwort(
        [satz(10), satz(11, geht=KOMMT + 60, prio=0x99)],
        [b"T\x81r offen"]))
    erste, zweite = meld
    assert erste["nr"] == 1
    assert erste["ereignisnr"] == 10
    assert erste["meldnr"] == 4711
    assert erste["kommt"] == "14.11.2023 22:13:20"
    assert erste["geht"] == NO_TIME
    assert erste["status"] == "aktiv"
    assert erste["stoer"] == 0x0123
    assert erste["zaehler"] == 5
    assert (erste["uic"], erste["knoten"], erste["knoten2"]) == (
        "1234", "2E", "01")
    assert erste["prio"] == "A"
    assert erste["text"] == "Tür offen"        # CP850
    assert zweite["status"] == "gegangen"
    assert zweite["geht"] == "14.11.2023 22:14:20"
    assert zweite["prio"] == "99"
    assert zweite["text"] == ""
    assert dds_meldungen(b"kurz") is None


@pytest.fixture
def uhr(monkeypatch):
    u = Uhr()
    monkeypatch.setattr(dds, "time", u)
    return u


def test_frames_anderer_geraete_nur_gezaehlt(uhr):
    mvb = FakeMvb()
    dia = Dia1(mvb)
    assert dia.handle(cr(1, 10, b"x", src=0x10)) == (None, None)
    assert (dia.rx, dia.fremd, mvb.md, dia.conns) == (1, 1, [], {})


def test_dia1_schickt_von_sich_aus(uhr):
    mvb = FakeMvb()
    dia = Dia1(mvb)
    msg = antwort([satz(10)], [b"A"])
    cl, erg = dia.handle(cr(0x20, len(msg), msg))
    assert cl is None
    assert erg["ok"] and erg["anzahl"] == 1 and erg["cache_index"] == 7
    assert dia.letzte is erg
    assert dia.conns == {}
    assert len(mvb.md) == 2                     # CC und Quittung


def test_abfrage_seite_1_bis_ergebnis(uhr):
    mvb = FakeMvb()
    dia = Dia1(mvb)
    assert dia.seite_abrufen("client", 1, 16, True) == (None, None)
    assert dia.pending and len(mvb.md) == 1         # CR an DIA1
    ref = dia.pending["ref"]
    # DIA1 nimmt an (CC) -> der Rest der Anfrage (DT) geht hinaus
    dia.handle(frame(0x40, struct.pack(">H", ref) + b"\x10"))
    assert len(mvb.md) == 2
    msg = antwort([satz(10), satz(11)], [b"A", b"B"])
    cl, erg = dia.handle(cr(0x30, len(msg), msg))
    assert cl == "client"
    assert (erg["seite"], erg["anzahl"], erg["letzte"]) == (1, 2, True)
    assert [m["pos"] for m in erg["meldungen"]] == [1, 2]
    assert dia.pending is None
    # weniger als angefragt: Seite 2 ist leer, ohne Anfrage an DIA1
    grund, erg2 = dia.seite_abrufen("client", 2, 16, False)
    assert grund is None and erg2["letzte"] and erg2["anzahl"] == 0
    assert dia.seite_abrufen("client", 4, 16, False)[0] == (
        "Seite 4: zuerst Seite 1 abrufen")
    # schon geholt: aus dem Zwischenspeicher
    assert dia.seite_abrufen("client", 1, 16, False)[1][
        "zwischengespeichert"]


def test_abfrage_ohne_antwort_verfaellt(uhr):
    dia = Dia1(FakeMvb())
    dia.seite_abrufen("client", 1, 16, True)
    uhr.t += ABFRAGE_TIMEOUT - 1
    assert dia.check_timeout() == (None, None)
    uhr.t += 2
    cl, erg = dia.check_timeout()
    assert cl == "client" and not erg["ok"]
    assert "kein CC" in erg["fehler"]
    assert dia.pending is None


def test_abgebrochene_verbindung_verfaellt_einmal_gemeldet(uhr, capsys):
    dia = Dia1(FakeMvb())
    dia.handle(cr(0x10, 100, b"abc"))
    uhr.t += 10
    dia.handle(dt(0, b"def"))           # neues Frame: Frist neu
    uhr.t += ABFRAGE_TIMEOUT - 1
    dia.check_timeout()
    assert len(dia.conns) == 1
    uhr.t += 2
    dia.check_timeout()
    assert dia.conns == {}              # Puffer frei, wieder langsamer Takt
    dia.check_timeout()
    meldungen = [z for z in capsys.readouterr().out.splitlines()
                 if "abgebrochen" in z]
    assert len(meldungen) == 1
    assert "6 von 100 Byte" in meldungen[0]
