"""dienst: Byte-Reihenfolge uebernehmen, Takt des Lebenszeichens."""

import pytest

pytest.importorskip("fcntl")            # dienst -> treiber (Linux)
pytest.importorskip("pwd")

from hilfen import FakeMvb, Uhr, quellen_idu2  # noqa: E402
from idu2mvb import dienst as dienst_modul  # noqa: E402
from idu2mvb.dds import Dia1  # noqa: E402
from idu2mvb.dienst import Dienst  # noqa: E402


class FakePdDb:
    """Nur, was endian_uebernehmen von PdDb braucht."""

    def __init__(self):
        self.neu = {}
        self.voll = False
        self.umgestellt = []

    def endian_abholen(self):
        neu, self.neu = self.neu, {}
        return neu

    def endian_setzen(self, name, endian):
        if self.voll:
            return False
        self.umgestellt.append((name, endian))
        return True


@pytest.fixture
def uhr(monkeypatch):
    u = Uhr()
    monkeypatch.setattr(dienst_modul, "time", u)
    return u


@pytest.fixture
def d(uhr):
    mvb = FakeMvb()
    dienst = Dienst({"takt": 1.0})
    dienst.mvb = mvb
    dienst.quellen = quellen_idu2(mvb)
    dienst.je_name = {n: [s] for n, s in dienst.quellen.signale.items()}
    dienst.dia = Dia1(mvb)
    dienst.pd = None
    dienst.lz_naechster = uhr.t + 1.0
    dienst.letzte_meldung = uhr.t
    return dienst


def portdaten(d, port, n=2):
    return bytes(d.quellen.daten[port][:n])


def test_endian_uebernehmen_kodiert_gesendete_werte_neu(d):
    d.pd_db = FakePdDb()
    d.quellen.setzen("IDU2-XWert", 3)
    d.pd_db.neu = {"IDU2-XWert": "little", "Unbekannt": "little"}
    d.pd_db.voll = True                 # Warteschlange von PdDb voll
    d.endian_uebernehmen()
    assert portdaten(d, 492) == b"\x00\x03"         # noch nichts umgestellt
    assert d.endian_offen
    d.pd_db.voll = False
    d.endian_uebernehmen()
    assert d.pd_db.umgestellt == [("IDU2-XWert", "little"),
                                  ("Unbekannt", "little")]
    assert portdaten(d, 492) == b"\x03\x00"         # Wert bleibt 3
    assert d.quellen.faellig[492] == 0.0            # gleich senden
    assert d.endian_offen == {}


def test_endian_uebernehmen_ohne_pd_db(d):
    d.endian_uebernehmen()
    assert d.endian_offen == {}


def test_lebenszeichen_im_takt(d, uhr):
    uhr.t += 0.5
    d.lebenszeichen_zaehlen()
    assert d.lebenszeichen == 0
    uhr.t += 0.5
    d.lebenszeichen_zaehlen()
    assert d.lebenszeichen == 1
    assert portdaten(d, 491) == b"\x00\x01"
    assert d.lz_naechster == uhr.t + 1.0


def test_lebenszeichen_holt_nicht_nach(d, uhr):
    # Schleife hing oder Uhr vorgestellt: einmal zaehlen, kein Schwall
    uhr.t += 6.5
    for _ in range(5):
        d.lebenszeichen_zaehlen()
    assert d.lebenszeichen == 1
    assert d.lz_naechster == uhr.t + 1.0


def test_lebenszeichen_nach_zurueckgestellter_uhr(d, uhr):
    uhr.t -= 3600
    d.lebenszeichen_zaehlen()
    assert d.lz_naechster == uhr.t + 1.0    # nicht eine Stunde schweigen
    uhr.t += 1.0
    d.lebenszeichen_zaehlen()
    assert d.lebenszeichen == 1


def test_lebenszeichen_laeuft_ueber(d, uhr):
    d.lebenszeichen = 0xFFFF
    uhr.t += 1.0
    d.lebenszeichen_zaehlen()
    assert d.lebenszeichen == 0
