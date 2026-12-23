"""prozessdaten, softkeys, rolle: Sink-Ports lesen, Rueckmeldungen,
Wahl der Rolle."""

import errno

import pytest

pytest.importorskip("pwd")              # rolle -> datenbank (Linux)

from hilfen import FakeMvb, quellen_idu2, signal  # noqa: E402
from idu2mvb.prozessdaten import PdAbfrage, senken_der_rolle  # noqa: E402
from idu2mvb.rolle import (Rollenwechsel, rolle_lesen,  # noqa: E402
                           rolle_merken, startrolle)
from idu2mvb.softkeys import softkey_liste  # noqa: E402


def sink(name, port, byte=0, datentyp="bool", port_bytes=4, zyklus=64):
    return dict(signal(name, port, byte, datentyp, richtung="lesen"),
                port_bytes=port_bytes, zyklus=zyklus)


class FakePdDb:
    def __init__(self):
        self.lesungen = []

    def melden(self, port, daten, frisch, t):
        self.lesungen.append((port, daten, frisch))


def test_senken_der_rolle():
    signale = [sink("A", 290), sink("B", 290, port_bytes=4, zyklus=128),
               sink("Eigen", 491), sink("Krumm", 300, port_bytes=3),
               signal("Quelle", 492, 0, "uint16")]
    assert senken_der_rolle(signale, {491, 492}) == {290: (4, 128)}


def test_pd_abfrage_im_takt_und_bei_fehlern(capsys):
    mvb = FakeMvb()
    db = FakePdDb()
    signale = [sink("TT-MTrLightOn", 290), sink("X", 300)]
    pd = PdAbfrage(mvb, {290: (4, 64), 300: (4, 64)}, db, signale)
    t = pd.naechste()
    mvb.sink = {290: b"\x01\0\0\0", 300: OSError(errno.ENETDOWN, "")}
    pd.abfragen(t)
    assert db.lesungen == [(290, b"\x01\0\0\0", True)]
    assert pd.lesewert("TT-MTrLightOn") == (1, True)
    assert pd.naechste() == pytest.approx(t + 0.064)
    # veraltet: letzter Wert bleibt, aber nicht frisch
    mvb.sink[290] = OSError(errno.ETIMEDOUT, "")
    mvb.sink[300] = OSError(errno.EIO, "")
    pd.abfragen(t + 1)
    assert db.lesungen[-1] == (290, None, False)
    assert pd.lesewert("TT-MTrLightOn") == (1, False)
    assert list(pd.faellig) == [290]        # 300 wird nicht mehr gelesen
    assert "Port 300 nicht lesbar" in capsys.readouterr().out
    assert pd.lesewert("Gibtsnicht") is None


def test_softkey_rueckmeldungen_aus_der_letzten_lesung():
    mvb = FakeMvb()
    mvb.sink = {290: b"\x01\0\0\0"}
    pd = PdAbfrage(mvb, {290: (4, 64)}, FakePdDb(),
                   [sink("TT-MTrLightOn", 290)])
    pd.abfragen(pd.naechste())
    gruppen, rueck = softkey_liste(quellen_idu2(mvb), pd, "IDU2")
    assert rueck == [{"signal": "TT-MTrLightOn", "text": "Licht ein",
                      "wert": 1, "frisch": True}]
    # IDU1 hat in diesen Quellen keine Softkeys
    assert softkey_liste(quellen_idu2(mvb), None, "IDU1") == ([], [])


def test_rolle_merken_und_lesen(tmp_path):
    pfad = str(tmp_path / "sub" / "rolle")
    assert rolle_lesen(pfad) is None
    rolle_merken(pfad, "IDU1")
    assert rolle_lesen(pfad) == "IDU1"
    rolle_merken(pfad, None)
    assert rolle_lesen(pfad) is None
    rolle_merken(pfad, None)                # fehlt schon: still
    (tmp_path / "sub" / "rolle").write_text("IDU7\n")
    assert rolle_lesen(pfad) is None


def optionen(tmp_path, **mehr):
    o = {"rolle_start": None, "db": True, "db_rolle": True,
         "rolle_datei": str(tmp_path / "rolle"), "rolle": "IDU2"}
    o.update(mehr)
    return o


def test_startrolle_reihenfolge(tmp_path):
    assert startrolle(optionen(tmp_path))[0] == "IDU2"
    rolle_merken(str(tmp_path / "rolle"), "IDU1")
    assert startrolle(optionen(tmp_path))[0] == "IDU1"
    assert startrolle(optionen(tmp_path, db_rolle=False))[0] == "IDU2"
    assert startrolle(optionen(tmp_path, rolle_start="IDU2"))[0] == "IDU2"


class Wunsch:
    wunsch = None


def test_rollenwechsel(tmp_path):
    datei = str(tmp_path / "rolle")
    db = Wunsch()
    w = Rollenwechsel(db, "IDU2", datei)
    assert w.pruefen() is None              # MariaDB noch still
    db.wunsch = ("IDU2", True)
    assert w.pruefen() is None
    assert rolle_lesen(datei) == "IDU2"
    db.wunsch = ("IDU1", True)
    assert w.pruefen() == "IDU1"
    assert w.pruefen() is None              # nur einmal gemeldet
    db.wunsch = ("IDU2", False)             # keine Vorgabe: --rolle
    assert w.pruefen() is None
    assert rolle_lesen(datei) is None
    assert Rollenwechsel(None, "IDU2", datei).pruefen() is None
