"""optionen: Kommandozeile, Bereiche, saubere Fehler (Exit-Code 2)."""

import pytest

pytest.importorskip("pwd")      # optionen -> rolle -> datenbank (Linux)

from idu2mvb.optionen import parse_args  # noqa: E402


def test_vorgaben():
    o = parse_args(["idu2-mvb.py"])
    assert o["takt"] == 1.0
    assert o["socket"] == "/run/idu2-mvb.sock"
    assert o["socket_gruppe"] == "idu2-mvb"
    assert o["anzahl"] == 16
    assert (o["db"], o["pd"], o["alle"]) == (True, True, True)


def test_gueltige_optionen():
    o = parse_args([
        "x", "--takt", "0.5", "--md-takt", "50", "--md-takt-dds", "20",
        "--db-takt", "1000", "--anzahl", "0x10", "--socket-gruppe", "gui",
        "--wert", "IDU2-XName= Pixy 1", "--wert", "A=1", "--ohne-db",
        "--nur-lebenszeichen", "--rolle", "idu1", "--rolle-start", "IDU2",
        "--bild-wartezeit", "0", "--softkey-dauer", "10",
        "--socket", "/tmp/s.sock"])
    assert o["takt"] == 0.5
    assert o["md_takt"] == 0.05
    assert o["md_takt_dds"] == 0.02
    assert o["db_takt"] == 1.0
    assert o["anzahl"] == 16
    assert o["socket_gruppe"] == "gui"
    assert o["werte"] == [("IDU2-XName", " Pixy 1"), ("A", "1")]
    assert (o["db"], o["alle"]) == (False, False)
    assert (o["rolle"], o["rolle_start"]) == ("IDU1", "IDU2")
    assert (o["bild_warten"], o["softkey_dauer"]) == (0.0, 10.0)
    assert o["socket"] == "/tmp/s.sock"


@pytest.mark.parametrize("argv", [
    ["--takt", "0"],
    ["--takt", "-1"],
    ["--takt", "10.5"],
    ["--takt", "nan"],
    ["--takt", "abc"],
    ["--takt"],
    ["--socket"],
    ["--wert"],
    ["--wert", "OHNE_GLEICH"],
    ["--anzahl", "0"],
    ["--anzahl", "1.5"],
    ["--softkey-dauer", "0.05"],
    ["--bild-wartezeit", "6"],
    ["--md-takt", "0"],
    ["--db-takt", "2000"],
    ["--rolle", "IDU3"],
    ["--gibt-es-nicht"],
])
def test_falsche_optionen_enden_mit_meldung_und_exit_2(argv, capsys):
    with pytest.raises(SystemExit) as e:
        parse_args(["idu2-mvb.py"] + argv)
    assert e.value.code == 2
    aus = capsys.readouterr()
    assert aus.out == ""
    zeilen = aus.err.splitlines()
    assert len(zeilen) == 1 and zeilen[0].startswith("idu2-mvb: ")
    assert argv[0] in zeilen[0]
