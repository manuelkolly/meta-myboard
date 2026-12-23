"""signale: Kodierung der Werte in den Portdaten und in icn_datafields."""

import pytest

from hilfen import signal
from idu2mvb.signale import (endian_setzen, pd_kodieren, pd_wert,
                             signale_laden, value_text, wert_aus_text,
                             wert_aus_value)


def kodiert(s, wert, laenge=8):
    daten = bytearray(laenge)
    pd_kodieren(s, wert, daten)
    return bytes(daten)


def little(s):
    endian_setzen(s, "little")
    return s


@pytest.mark.parametrize("datentyp, wert, big", [
    ("uint8", 0xAB, "ab"),
    ("uint16", 0x1234, "12 34"),
    ("int16", -2, "ff fe"),
    ("uint32", 0x12345678, "12 34 56 78"),
    ("uint64", 0x0102030405060708, "01 02 03 04 05 06 07 08"),
])
def test_ganzzahl_big_und_little_hin_und_zurueck(datentyp, wert, big):
    s = signal("X", 1, 0, datentyp)
    daten = kodiert(s, wert)
    assert daten[:s["bytes"]].hex(" ") == big
    assert pd_wert(s, daten)[0] == wert

    s = little(signal("X", 1, 0, datentyp))
    daten = kodiert(s, wert)
    assert daten[:s["bytes"]] == bytes.fromhex(big)[::-1]
    assert pd_wert(s, daten)[0] == wert


def test_endian_setzen_none_heisst_wieder_big():
    s = little(signal("X", 1, 0, "uint16"))
    endian_setzen(s, None)
    assert "endian" not in s
    assert kodiert(s, 1)[:2] == b"\x00\x01"


def test_bool_setzt_und_loescht_nur_sein_bit():
    s = signal("B", 1, 0, "bool", bit=10)       # Byte 1, Bit 2
    daten = bytearray(b"\xff\xf0")
    pd_kodieren(s, 1, daten)
    assert daten == bytearray(b"\xff\xf4")
    assert pd_wert(s, bytes(daten))[0] == 1
    pd_kodieren(s, False, daten)
    assert daten == bytearray(b"\xff\xf0")
    assert pd_wert(s, bytes(daten))[:1] == (0,)


def test_bool_weist_andere_werte_ab():
    with pytest.raises(ValueError):
        kodiert(signal("B", 1, 0, "bool"), 2)


def test_float_ist_int16_mal_faktor_in_beiden_reihenfolgen():
    s = signal("F", 1, 0, "float", faktor=0.1)
    daten = kodiert(s, 25.6)
    assert daten[:2] == b"\x01\x00"
    assert pd_wert(s, daten)[0] == pytest.approx(25.6)

    s = little(signal("F", 1, 0, "float", faktor=0.1))
    daten = kodiert(s, -0.1)
    assert daten[:2] == b"\xff\xff"
    assert pd_wert(s, daten)[0] == pytest.approx(-0.1)


def test_datetime_je_feld_in_der_reihenfolge_des_signals():
    t = 1700000000.5                    # 2023-11-14 22:13:20.5 UTC
    s = signal("T", 1, 0, "datetime")
    daten = kodiert(s, t)
    assert daten[:6].hex() == "6553f1008000"           # >IH
    wert, zeit, _, _ = pd_wert(s, daten)
    assert wert == t
    assert zeit == "2023-11-14 22:13:20.500000"

    s = little(signal("T", 1, 0, "datetime"))
    daten = kodiert(s, t)
    assert daten[:6].hex() == "00f153650080"           # <IH
    assert pd_wert(s, daten)[0] == t


def test_string_wird_abgeschnitten_und_mit_nullen_gefuellt():
    s = signal("S", 1, 2, "string", laenge=4)
    assert kodiert(s, "AB", 6) == b"\0\0AB\0\0"
    assert kodiert(s, "ABCDEFG", 6) == b"\0\0ABCD"
    assert pd_wert(s, b"\0\0AB\0\0")[2] == "AB"


def test_unbekannter_datentyp_als_hex():
    s = signal("R", 1, 0, "roh", laenge=2)
    daten = kodiert(s, "beef")
    assert daten[:2] == b"\xbe\xef"
    assert pd_wert(s, daten)[2] == "be ef"


def test_port_zu_kurz_ergibt_none():
    assert pd_wert(signal("X", 1, 3, "uint16"), b"\0\0\0") is None
    assert pd_wert(signal("B", 1, 0, "bool", bit=9), b"\0") is None
    assert value_text(signal("X", 1, 3, "uint16"), b"\0\0\0") is None


def test_value_text_rohwert_nach_reihenfolge():
    assert value_text(signal("X", 1, 0, "uint16"), b"\x01\x02") == "258"
    s = little(signal("X", 1, 0, "uint16"))
    assert value_text(s, b"\x01\x02") == "513"
    # Analogwert roh als UNSIGNED16
    assert value_text(signal("F", 1, 0, "float"), b"\xff\xff") == "65535"
    assert value_text(signal("B", 1, 0, "bool", bit=3), b"\x08") == "1"


def test_value_text_ohne_zeile_fuer_texte_und_krumme_laengen():
    text = signal("S", 1, 0, "string", laenge=4)
    assert value_text(text, b"AB\0\0") is None
    assert value_text(signal("R", 1, 0, "roh", laenge=3), b"abc") is None


@pytest.mark.parametrize("datentyp, text, wert", [
    ("uint16", "3", 3),
    ("uint16", " 3.0 ", 3),
    ("uint64", "18446744073709551615", 2 ** 64 - 1),
    ("int16", "65534", -2),
    ("bool", "1", 1),
])
def test_wert_aus_value(datentyp, text, wert):
    assert wert_aus_value(signal("X", 1, 0, datentyp), text) == wert


def test_wert_aus_value_analog_mit_faktor():
    s = signal("F", 1, 0, "float", faktor=0.5)
    assert wert_aus_value(s, "65535") == -0.5
    assert wert_aus_value(s, "4") == 2.0


@pytest.mark.parametrize("datentyp, text", [
    ("uint16", None),
    ("uint16", "3.5"),
    ("uint16", "abc"),
    ("float", "70000"),
    ("int16", "-1"),
])
def test_wert_aus_value_weist_ab(datentyp, text):
    with pytest.raises(ValueError):
        wert_aus_value(signal("X", 1, 0, datentyp), text)


def test_value_text_und_wert_aus_value_sind_gegenstuecke():
    s = little(signal("X", 1, 0, "uint32"))
    daten = kodiert(s, 123456)
    assert wert_aus_value(s, value_text(s, daten)) == 123456


@pytest.mark.parametrize("datentyp, text, wert", [
    ("bool", " Ja ", 1),
    ("bool", "aus", 0),
    ("uint16", "0x10", 16),
    ("float", "1.5", 1.5),
    ("string", "Pixy 1000", "Pixy 1000"),
])
def test_wert_aus_text(datentyp, text, wert):
    assert wert_aus_text(signal("X", 1, 0, datentyp), text) == wert


def test_wert_aus_text_bool_unbekannt():
    with pytest.raises(ValueError):
        wert_aus_text(signal("X", 1, 0, "bool"), "vielleicht")


def tsv_zeile(port, quelle, name, datentyp, byte, nbytes, senken):
    return "\t".join(str(x) for x in (
        port, "TGM", quelle, 256, 16, name, "T", datentyp, byte, 0, nbytes,
        1.0, "", senken, "Text")) + "\n"


def test_signale_laden_richtung_und_einzelbytes(tmp_path):
    pfad = tmp_path / "signale.tsv"
    pfad.write_text(
        "# Kopf\n"
        + tsv_zeile(498, "IDU2", "IDU2-XName", "string", 2, 3, "FLG2N")
        + tsv_zeile(100, "DIA1", "NC-XTimeDate", "uint64", 0, 8,
                    "IDU1,IDU2")
        + tsv_zeile(200, "FLG1N", "Fremd", "uint8", 0, 1, "IDU1")
        + "zu\tkurz\n", encoding="utf-8")
    signale = {s["name"]: s for s in signale_laden(str(pfad), "IDU2")}
    assert sorted(signale) == [
        "IDU2-XName", "IDU2-XName_ArrByte0", "IDU2-XName_ArrByte1",
        "IDU2-XName_ArrByte2", "NC-XTimeDate", "NC-XTimeDate_ArrByte0"]
    assert signale["IDU2-XName"]["richtung"] == "schreiben"
    assert signale["IDU2-XName_ArrByte2"]["byte"] == 4
    assert signale["IDU2-XName_ArrByte2"]["datentyp"] == "uint8"
    assert signale["NC-XTimeDate"]["richtung"] == "lesen"
    assert signale["NC-XTimeDate_ArrByte0"]["datentyp"] == "uint64"
