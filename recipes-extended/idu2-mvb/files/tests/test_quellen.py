"""quellen: Source-Ports - setzen, Pulse, Softkeys mit Bildnummer, Senden."""

import errno

import pytest

from hilfen import FakeMvb, Uhr, quellen_idu2, signal
from idu2mvb import quellen as quellen_modul
from idu2mvb.quellen import feste_werte_lesen, feste_werte_setzen
from idu2mvb.signale import pd_wert

TON = "IDU2-BTestSound"         # Softkey, Bild 100
LICHT = "IDU2-BTrLightOn"       # Softkey, Bild 200
LUEFTER = "IDU2-BSrVent1Up"     # Softkey ohne Bild


@pytest.fixture
def uhr(monkeypatch):
    u = Uhr()
    monkeypatch.setattr(quellen_modul, "time", u)
    return u


@pytest.fixture
def mvb():
    return FakeMvb()


@pytest.fixture
def q(uhr, mvb):
    return quellen_idu2(mvb)


def wert(q, name):
    s = q.signale[name]
    w = pd_wert(s, bytes(q.daten[s["port"]]))
    return w[2] if s["datentyp"] == "string" else w[0]


def test_lebenszeichen_fuehrt_der_dienst(q):
    q.lebenszeichen(0x1234)
    assert bytes(q.daten[491][:2]) == b"\x12\x34"
    assert "Lebenszeichen" in q.setzen("IDU2-XMVBLifeSig", 1)
    assert "Lebenszeichen" in q.pruefen("IDU2-XMVBLifeSig", 1)


def test_setzen_unbekannt_und_falscher_wert(q):
    assert "kein Source-Signal" in q.setzen("IDU2-Gibtsnicht", 1)
    assert "kein Source-Signal" in q.pruefen("IDU2-Gibtsnicht", 1)
    assert "uint16" in q.setzen("IDU2-XWert", 70000)
    assert "bool" in q.pruefen(TON, 5)
    assert wert(q, "IDU2-XWert") == 0           # unveraendert


def test_puls_kehrt_zum_vorigen_wert_zurueck(q, uhr):
    q.setzen("IDU2-XWert", 7)
    assert q.setzen("IDU2-XWert", 9, dauer=1.0) is None
    # Puls im Puls: danach gilt der Wert vor dem ersten
    q.setzen("IDU2-XWert", 11, dauer=2.0)
    q.senden(uhr.t + 1.5)
    assert wert(q, "IDU2-XWert") == 11
    q.senden(uhr.t + 2.0)
    assert wert(q, "IDU2-XWert") == 7
    assert q.pulse == {}


def test_setzen_ohne_dauer_beendet_puls(q, uhr):
    q.setzen("IDU2-XWert", 9, dauer=1.0)
    q.setzen("IDU2-XWert", 3)
    q.senden(uhr.t + 5)
    assert wert(q, "IDU2-XWert") == 3


def test_text_puls(q, uhr):
    q.setzen("IDU2-XName", "alt")
    q.setzen("IDU2-XName", "neu", dauer=1)
    q.senden(uhr.t + 1)
    assert wert(q, "IDU2-XName") == "alt"


def test_softkey_mit_anderer_bildnummer_wartet(q, uhr):
    t0 = uhr.t
    grund, warten = q.mit_bild(TON, 1, 1.0)
    assert grund is None and warten == pytest.approx(q.bild_warten)
    assert q.bild() == 100              # sofort gesetzt
    assert wert(q, TON) == 0            # Softkey noch nicht
    uhr.t = t0 + q.bild_warten - 0.01
    q.senden(uhr.t)
    assert wert(q, TON) == 0
    uhr.t = t0 + q.bild_warten
    q.senden(uhr.t)
    assert wert(q, TON) == 1
    uhr.t += 0.98                       # Pulslaenge 1 s ab dem Druecken
    q.senden(uhr.t)
    assert wert(q, TON) == 1
    uhr.t += 0.04
    q.senden(uhr.t)
    assert wert(q, TON) == 0
    assert q.geplant == []


def test_softkey_mit_richtiger_bildnummer_sofort(q, uhr):
    q.setzen("IDU2-XScreenNum", 100)
    uhr.t += 5                          # Nummer ist laengst bei FLG2N
    assert q.mit_bild(TON, 1, 1.0) == (None, 0.0)
    assert wert(q, TON) == 1


def test_softkey_ohne_bild_bleibt_bei_der_nummer(q):
    q.setzen("IDU2-XScreenNum", 7)
    assert q.mit_bild(LUEFTER, 1, 1.0) == (None, 0.0)
    assert wert(q, LUEFTER) == 1 and q.bild() == 7


def test_neue_bildnummer_verwirft_geplanten_softkey(q, uhr, capsys):
    q.mit_bild(TON, 1, 1.0)
    q.mit_bild(LICHT, 1, 1.0)
    assert q.bild() == 200
    assert [g[1] for g in q.geplant] == [LICHT]
    assert "Softkey %s verworfen" % TON in capsys.readouterr().out
    q.senden(uhr.t + 5)
    assert wert(q, TON) == 0


def test_loslassen_wird_um_dieselbe_zeit_verschoben(q, uhr):
    # Applikation: druecken ohne Dauer, 0,1 s spaeter loslassen
    t0 = uhr.t
    _, warten = q.mit_bild(TON, 1)
    assert warten == pytest.approx(0.3) and TON in q.versatz
    uhr.t = t0 + 0.1
    _, warten2 = q.mit_bild(TON, 0)
    assert warten2 == pytest.approx(warten)
    q.senden(t0 + 0.35)
    assert wert(q, TON) == 1
    q.senden(t0 + 0.45)
    assert wert(q, TON) == 0
    assert q.versatz == {}


def test_mit_bild_falscher_wert(q):
    assert "bool" in q.mit_bild(TON, 3)[0]
    assert q.bild() == 0


def test_aus_db(q):
    assert q.aus_db("IDU2-XMVBLifeSig", "99") is None      # still
    assert wert(q, "IDU2-XMVBLifeSig") == 0
    assert q.aus_db("IDU2-XWert", "12") is None
    assert wert(q, "IDU2-XWert") == 12
    assert "Value" in q.aus_db("IDU2-XWert", "abc")
    assert wert(q, "IDU2-XWert") == 12


def test_endian_umstellen_behaelt_den_wert(q):
    q.setzen("IDU2-XWert", 3)
    s = q.signale["IDU2-XWert"]
    assert q.endian_umstellen(s, "little") is None
    assert bytes(q.daten[492][:2]) == b"\x03\x00"
    assert wert(q, "IDU2-XWert") == 3
    assert q.endian_umstellen(s, "little") is None      # schon so


def test_endian_umstellen_fremdes_signal_nur_markiert(q):
    s = signal("TT-Fremd", 290, 0, "uint16", richtung="lesen")
    q.endian_umstellen(s, "little")
    assert s["endian"] == "little"


def test_senden_im_zyklus_und_nach_aenderung(q, mvb, uhr):
    q.senden(uhr.t)
    assert sorted(p for p, _ in mvb.pd) == [491, 492, 498]
    mvb.pd.clear()
    q.senden(uhr.t + 0.1)
    assert mvb.pd == []
    q.setzen("IDU2-XWert", 1)
    q.senden(uhr.t + 0.1)
    assert [p for p, _ in mvb.pd] == [492]
    mvb.pd.clear()
    q.senden(uhr.t + 0.4)               # nach 256 ms Zyklus
    assert sorted(p for p, _ in mvb.pd) == [491, 492]


def test_senden_fehler_einmal_gemeldet(q, mvb, uhr, capsys):
    mvb.pd_fehler = OSError(errno.EIO, "EA")
    q.senden(uhr.t)
    q.senden(uhr.t + 2)
    assert capsys.readouterr().out.count("Port 491 nicht geschrieben") == 1
    mvb.pd_fehler = None
    q.senden(uhr.t + 4)
    assert "Port 491 wieder geschrieben" in capsys.readouterr().out


def test_naechste_beruecksichtigt_pulse_und_plan(q, uhr):
    q.senden(uhr.t)
    q.setzen("IDU2-XWert", 1, dauer=0.01)
    assert q.naechste() == 0.0          # Port 492 gleich faellig
    q.senden(uhr.t)
    assert q.naechste() == pytest.approx(uhr.t + 0.01)


def test_feste_werte(tmp_path, q, capsys):
    pfad = tmp_path / "quellen.conf"
    pfad.write_text("# Kommentar=1\nIDU2-XName=Pixy-ICN\n"
                    "IDU2-XWert=0x10\nIDU2-Gibtsnicht=1\nohne Gleich\n",
                    encoding="utf-8")
    werte = feste_werte_lesen(str(pfad))
    assert werte == [("IDU2-XName", "Pixy-ICN"), ("IDU2-XWert", "0x10"),
                     ("IDU2-Gibtsnicht", "1")]
    feste_werte_setzen(q, werte + [("IDU2-XWert", "x")], "IDU2")
    assert wert(q, "IDU2-XName") == "Pixy-ICN"
    assert wert(q, "IDU2-XWert") == 16
    aus = capsys.readouterr().out
    assert "kein gesendetes Source-Signal der Rolle IDU2" in aus
    assert "--wert IDU2-XWert=x: uint16" in aus
    assert feste_werte_lesen(str(tmp_path / "fehlt.conf")) == []
