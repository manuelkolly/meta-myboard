"""steuerung: Socket-Rechte, Absenderpruefung, Grenzen, Befehle."""

import json
import os
import shutil
import socket
import stat
import tempfile
import types

import pytest

grp = pytest.importorskip("grp")        # Linux: grp, pwd, AF_UNIX
pytest.importorskip("pwd")
if not hasattr(socket, "AF_UNIX"):
    pytest.skip("kein AF_UNIX", allow_module_level=True)

from hilfen import FakeMvb, quellen_idu2  # noqa: E402
from idu2mvb import steuerung as steuerung_modul  # noqa: E402
from idu2mvb.dds import Dia1  # noqa: E402
from idu2mvb.steuerung import (CLIENTS_HOECHSTENS,  # noqa: E402
                               ZEILE_HOECHSTENS, Steuerung,
                               benutzer_gruppen, prozess_gruppen)

LINUX = hasattr(socket, "SO_PEERCRED")
EIGENE_GRUPPE = grp.getgrgid(os.getegid()).gr_name


class FakeClient:
    """Verbindung, die Antworten sammelt."""

    def __init__(self):
        self.gesendet = b""
        self.zu = False

    def sendall(self, daten):
        self.gesendet += daten

    def close(self):
        self.zu = True

    def antworten(self):
        return [json.loads(z) for z in self.gesendet.splitlines()]


def dienst_nachbau():
    mvb = FakeMvb()
    return types.SimpleNamespace(
        o={"anzahl": 16, "md_takt_dds": 0.05, "softkey_dauer": 1.0},
        dia=Dia1(mvb), quellen=quellen_idu2(mvb), rolle="IDU2",
        adresse=0xF0, lebenszeichen=7, md_abholungen=3, md_naechste=0.0,
        pd=None, pd_db=None, von_db=None, mvb=mvb)


@pytest.fixture
def ordner():
    # kurzer Pfad: sun_path hat nur 108 Byte
    pfad = tempfile.mkdtemp(prefix="idu2-")
    yield pfad
    shutil.rmtree(pfad, ignore_errors=True)


@pytest.fixture
def st(ordner):
    s = Steuerung(os.path.join(ordner, "s.sock"), dienst_nachbau(),
                  EIGENE_GRUPPE)
    yield s
    s.schliessen()


def frage(st, anfrage):
    """Eine Anfrage (dict oder roher Text) -> letzte Antwort."""
    cl = FakeClient()
    st.clients[cl] = b""
    st.anfrage(cl, anfrage if isinstance(anfrage, str)
               else json.dumps(anfrage))
    return cl.antworten()[-1] if cl.gesendet else None


def verbinden(st):
    c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    c.settimeout(2)
    c.connect(st.pfad)
    return c


# ------------------------------------------------------ Rechte (ISSUE-002)

def test_socket_0660_mit_gruppe(st):
    info = os.stat(st.pfad)
    assert stat.S_ISSOCK(info.st_mode)
    assert stat.S_IMODE(info.st_mode) == 0o660
    assert info.st_gid == os.getegid() == st.gid


@pytest.mark.parametrize("gruppe", ["idu2-test-gibt-es-nicht", None])
def test_ohne_gruppe_nur_eigentuemer(ordner, gruppe, capsys):
    s = Steuerung(os.path.join(ordner, "s.sock"), dienst_nachbau(), gruppe)
    try:
        assert stat.S_IMODE(os.stat(s.pfad).st_mode) == 0o600
        assert s.gid is None
    finally:
        s.schliessen()
    if gruppe:
        assert "Gruppe %s fehlt" % gruppe in capsys.readouterr().out


def test_gruppe_nicht_setzbar_nur_eigentuemer(ordner, monkeypatch, capsys):
    def verboten(*args, **kwargs):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(steuerung_modul.os, "chown", verboten)
    s = Steuerung(os.path.join(ordner, "s.sock"), dienst_nachbau(),
                  EIGENE_GRUPPE)
    try:
        assert stat.S_IMODE(os.stat(s.pfad).st_mode) == 0o600
    finally:
        s.schliessen()
    assert "nicht gesetzt" in capsys.readouterr().out


def test_bind_fehler_hinterlaesst_nichts(ordner):
    pfad = os.path.join(ordner, "fehlt", "s.sock")
    with pytest.raises(OSError):
        Steuerung(pfad, dienst_nachbau(), EIGENE_GRUPPE)
    assert not os.path.exists(pfad)


def test_schliessen_entfernt_socket(ordner):
    s = Steuerung(os.path.join(ordner, "s.sock"), dienst_nachbau())
    s.schliessen()
    assert not os.path.exists(s.pfad)


# ------------------------------------------------ Absender (SO_PEERCRED)

FREMD = 54321                           # weder root noch dieser Benutzer


def ohne_gruppen(monkeypatch, benutzer=(), prozess=()):
    monkeypatch.setattr(steuerung_modul, "benutzer_gruppen",
                        lambda uid, gid: set(benutzer))
    monkeypatch.setattr(steuerung_modul, "prozess_gruppen",
                        lambda pid: set(prozess))


def test_berechtigt_root_und_eigener_benutzer(st, monkeypatch):
    ohne_gruppen(monkeypatch)
    assert st.berechtigt(1, 0, 0)
    assert st.berechtigt(1, os.geteuid(), FREMD)


def test_berechtigt_ueber_gruppe(st, monkeypatch):
    ohne_gruppen(monkeypatch)
    assert st.berechtigt(1, FREMD, st.gid)              # Gruppe des Prozesses
    assert not st.berechtigt(1, FREMD, FREMD)
    ohne_gruppen(monkeypatch, benutzer=[st.gid])        # /etc/group
    assert st.berechtigt(1, FREMD, FREMD)
    ohne_gruppen(monkeypatch, prozess=[st.gid])         # SupplementaryGroups
    assert st.berechtigt(1, FREMD, FREMD)


def test_berechtigt_ohne_socket_gruppe_nur_root(st, monkeypatch):
    ohne_gruppen(monkeypatch, benutzer=[st.gid])
    st.gid = None
    assert not st.berechtigt(1, FREMD, FREMD)
    assert st.berechtigt(1, 0, 0)


def test_gruppen_nachschlagen():
    assert os.getegid() in benutzer_gruppen(os.geteuid(), os.getegid())
    assert benutzer_gruppen(4000000000, 1) == set()
    assert prozess_gruppen(0) == set()                  # gibt es nicht


@pytest.mark.skipif(not LINUX, reason="SO_PEERCRED nur unter Linux")
def test_prozess_gruppen_wie_getgroups():
    assert prozess_gruppen(os.getpid()) == set(os.getgroups())


@pytest.mark.skipif(not LINUX, reason="SO_PEERCRED nur unter Linux")
def test_eigene_verbindung_zugelassen(st):
    c = verbinden(st)
    try:
        st.annehmen()
        assert len(st.clients) == 1
    finally:
        c.close()


@pytest.mark.skipif(not LINUX, reason="SO_PEERCRED nur unter Linux")
def test_fremder_absender_abgewiesen(st, monkeypatch, capsys):
    monkeypatch.setattr(st, "berechtigt", lambda pid, uid, gid: False)
    c = verbinden(st)
    try:
        st.annehmen()
        assert st.clients == {}
        antwort = json.loads(c.recv(4096))
        assert antwort == {"ok": False, "fehler": "nicht berechtigt"}
        assert c.recv(4096) == b""                      # getrennt
    finally:
        c.close()
    assert "abgewiesen" in capsys.readouterr().out


# --------------------------------------------- Grenzen (ISSUE-001/005)

def test_hoechstens_8_verbindungen(st):
    clients = []
    try:
        for _ in range(CLIENTS_HOECHSTENS + 1):
            clients.append(verbinden(st))
            st.annehmen()
        assert len(st.clients) == CLIENTS_HOECHSTENS
        assert clients[-1].recv(16) == b""             # gleich geschlossen
    finally:
        for c in clients:
            c.close()


def test_zu_lange_zeile_fehler_und_trennen(st):
    a, b = socket.socketpair()
    b.settimeout(2)
    st.clients[a] = b""
    try:
        b.sendall(b"x" * (ZEILE_HOECHSTENS + 10))      # ohne Zeilenende
        while a in st.clients:
            st.bearbeiten([a])
        antwort = json.loads(b.recv(4096))
        assert not antwort["ok"] and "zu lang" in antwort["fehler"]
        assert b.recv(16) == b""
    finally:
        a.close()
        b.close()


def test_mehrere_anfragen_in_einem_paket(st):
    a, b = socket.socketpair()
    b.settimeout(2)
    st.clients[a] = b""
    try:
        b.sendall(b'{"befehl": "status"}\n\n{"befehl": "letzte"}\n{"bef')
        st.lesen(a)
        zeilen = [json.loads(z) for z in b.recv(65536).splitlines()]
        assert [z["ok"] for z in zeilen] == [True, False]
        assert st.clients[a] == b'{"bef'               # Rest wartet
        b.close()
        st.lesen(a)                                     # Gegenseite zu
        assert a not in st.clients
    finally:
        a.close()


@pytest.mark.parametrize("anfrage", [
    "kein json", "[1]", "5", '"status"', "[" * 100000,
])
def test_keine_gueltige_anfrage(st, anfrage):
    assert frage(st, anfrage) == {"ok": False,
                                  "fehler": "keine gueltige JSON-Anfrage"}


@pytest.mark.parametrize("befehl", [["status"], {"a": 1}, None, 5, "nix"])
def test_unbekannter_befehl(st, befehl):
    assert frage(st, {"befehl": befehl}) == {
        "ok": False, "fehler": "unbekannter Befehl"}


def test_fehler_im_befehl_haelt_den_dienst_nicht_an(st, monkeypatch, capsys):
    def kaputt():
        raise RuntimeError("kaputt")
    monkeypatch.setattr(st.dienst.quellen, "werte", kaputt)
    assert frage(st, {"befehl": "quellen"}) == {"ok": False,
                                                "fehler": "interner Fehler"}
    assert "kaputt" in capsys.readouterr().out


# -------------------------------------------------------------- Befehle

def test_status(st):
    a = frage(st, {"befehl": "status"})
    assert a["ok"] and a["rolle"] == "IDU2" and a["lebenszeichen"] == 7
    assert a["abfrage_laeuft"] is False and a["pd_ports"] == 0


def test_quellen(st):
    a = frage(st, {"befehl": "quellen"})
    namen = {s["signal"]: s["wert"] for s in a["signale"]}
    assert namen["IDU2-XWert"] == 0 and namen["IDU2-XName"] == ""


def test_setzen(st):
    assert frage(st, {"befehl": "setzen", "signal": "IDU2-XWert",
                      "wert": 5}) == {"ok": True}
    assert bytes(st.dienst.quellen.daten[492][:2]) == b"\x00\x05"
    assert "kein Source-Signal" in frage(st, {
        "befehl": "setzen", "signal": "X", "wert": 1})["fehler"]
    for dauer in (0, -1, 3601, "1"):
        assert frage(st, {"befehl": "setzen", "signal": "IDU2-XWert",
                          "wert": 1, "dauer": dauer})["fehler"] == (
            "dauer 0..3600 s")


def test_softkeys_und_softkey(st):
    a = frage(st, {"befehl": "softkeys"})
    tasten = [t["signal"] for g in a["gruppen"] for t in g["tasten"]]
    assert "IDU2-BTestSound" in tasten and "IDU2-XWert" not in tasten
    a = frage(st, {"befehl": "softkey", "signal": "IDU2-BTestSound"})
    assert a["ok"] and a["bild"] == 100 and 0 < a["verzoegerung"] <= 0.3
    # nur Softkeys der Liste, keine beliebigen Signale
    assert "kein Softkey" in frage(st, {"befehl": "softkey",
                                        "signal": "IDU2-XWert"})["fehler"]


def test_dds(st):
    assert frage(st, {"befehl": "letzte"})["fehler"] == (
        "noch keine DDS-Daten")
    for falsch in ({"anzahl": 0}, {"seite": 0}, {"anzahl": "16"}):
        assert frage(st, dict(falsch, befehl="dds"))["fehler"] == (
            "anzahl 1..255, seite 1..999")
    # Antwort kommt spaeter, wenn DIA1 geantwortet hat
    assert frage(st, {"befehl": "dds"}) is None
    assert len(st.dienst.mvb.md) == 1                   # CR an DIA1
    assert frage(st, {"befehl": "dds"})["fehler"] == (
        "Abfrage laeuft bereits")
