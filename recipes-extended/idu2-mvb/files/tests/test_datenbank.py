"""datenbank: SQL fuer die Werte, PdVonDb ohne gesendete Signale."""

import pytest

pytest.importorskip("pwd")              # datenbank braucht Linux

from idu2mvb.datenbank import PdVonDb, sql_values  # noqa: E402


def test_sql_values_eine_anweisung_sortiert():
    sql, params = sql_values({"b": "2", "a": None})
    assert sql == ("UPDATE icn_datafields SET Value = CASE Name "
                   "WHEN %s THEN %s WHEN %s THEN %s END "
                   "WHERE Name IN (%s, %s)")
    assert params == ["a", None, "b", "2", "a", "b"]


def test_pd_von_db_ohne_ports_startet_nicht():
    # "Frame IN ()" waere ein Syntaxfehler, der Thread verbaende sich
    # ewig neu (ISSUE-008)
    with pytest.raises(ValueError):
        PdVonDb("/nicht/da.sock", [], pd_db=None, takt=0.02)
