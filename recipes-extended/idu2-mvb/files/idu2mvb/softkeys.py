"""Softkeys der Bedienoberflaeche: Tasten je Gruppe, Rueckmeldungen von
FLG2N (Port 290) und die Bildnummer, die FLG2N zu einem Softkey erwartet.
"""

from .signale import pd_wert

# Softkeys der Bedienoberflaeche (Seite "Softkeys" der Web-Oberflaeche): Gruppe,
# dann je Taste das Source-Signal ohne Rollen-Praefix und die Beschriftung
# ("\n" bricht um). Die Oberflaeche zeigt nur, was die Rolle sendet - IDU2
# alle Gruppen, IDU1 nur die Luefter. Jeder Druck ist ein Puls
# (--softkey-dauer, Vorgabe 1 s wie "Puls 1s" in der Busbeschreibung).
SOFTKEYS = (
    ("Türen-Test", (
        ("BDrTstStart", "Testmodus\nStart"),
        ("BDrTstStop", "Testmodus\nEnde"),
        ("BDrTestCls1", "Testschliessung\nprimär"),
        ("BDrTestCls2", "Testschliessung\nredundant"),
        ("BDrTestOpen", "Testöffnung"))),
    ("Visiteur", (
        ("BTestSound", "Testton"),
        ("BTestPict", "Testbild"),
        ("BTestLamps", "Test\nLeselampen"),
        ("BTrainRes", "Zug-\nreservation"),
        ("LSumWinMode", "Sommer /\nWinter"),
        ("LBlkRelCool", "Kälte sperren /\nfreigeben"),
        ("BResNrToggl", "Reserv.-Nr.\n1–7 ↔ 11–17"))),
    ("Eigener Zug", (
        ("BTrLightOn", "Licht ein"),
        ("BTrLightOff", "Licht aus"),
        ("BTrLightHlf", "Licht halb"),
        ("BTrHLKOn", "HLK ein"),
        ("BTrHLKOff", "HLK aus"),
        ("BTrTempUp", "Temperatur +"),
        ("BTrTempDn", "Temperatur −"))),
    ("Ganzer Zug", (
        ("BDTrLightOn", "Licht ein"),
        ("BDTrLighOff", "Licht aus"),
        ("BDTrLighHlf", "Licht halb"),
        ("BDTrHLKOn", "HLK ein"),
        ("BDTrHLKOff", "HLK aus"),
        ("BDTrTempUp", "Temperatur +"),
        ("BDTrTempDn", "Temperatur −"))),
    ("Klima-Prüflauf", tuple(
        ("BTstCool%d#%d" % (g, w), "Wagen %d\nGerät %d" % (w, g))
        for w in (1, 2, 3, 4) for g in (1, 2))),
    ("Lüfter", (
        ("BSrVent1Up", "Stromrichter 1\nauf"),
        ("BSrVent1Dn", "Stromrichter 1\nab"),
        ("BSrVent2Up", "Stromrichter 2\nauf"),
        ("BSrVent2Dn", "Stromrichter 2\nab"),
        ("BTrVent1Up", "Trafo 1\nauf"),
        ("BTrVent1Dn", "Trafo 1\nab"),
        ("BTrVent2Up", "Trafo 2\nauf"),
        ("BTrVent2Dn", "Trafo 2\nab"))),
)
# Rueckmeldungen zu den Softkeys: Sink-Signale aus Port 290 (FLG2N)
RUECKMELDUNGEN = (
    ("TT-MTrLightOn", "Licht ein"),
    ("TT-MTrLightHlf", "Licht halb"),
    ("TT-MKomfHLKOn", "Komfort-HLK"),
    ("TT-MSummerMode", "Sommer"),
    ("TT-MWinterMode", "Winter"),
    ("TT-MTrReserved", "reserviert"),
    ("TT-MReadLTstOn", "Test Leselampen"),
    ("TT-MPISSoundTst", "Testton"),
    ("TT-MPISDispTst", "Testbild"),
    ("TT-MCoolBlocked", "Kälte gesperrt"),
    ("TT-MCoolReleased", "Kälte frei"),
    ("TT-MResNrHigh", "Res.-Nr. 11–17"),
)
# Bildnummer (XScreenNum), die FLG2N zu einem Softkey erwartet - mit einer
# anderen verwirft es ihn (Laborbus 2026-10-29: mit 0 und 1 kein Softkey
# angenommen). Liste aus der Original-Anwendung, Signal ohne
# Rollen-Praefix. Die Luefter-Softkeys (Port 491, FLG1N) stehen nicht
# darin; fuer sie bleibt die Bildnummer, wie sie ist.
SOFTKEY_BILD = {kurz: bild for bild, kurze in (
    (100, ("LSumWinMode", "LBlkRelCool", "BTestLamps", "BTestPict",
           "BTestSound")),
    (120, ("BDrTestCls1", "BDrTestCls2", "BDrTestOpen", "BDrTstStart",
           "BDrTstStop")),
    (200, ("BDTrHLKOff", "BDTrHLKOn", "BDTrLighHlf", "BDTrLighOff",
           "BDTrLightOn", "BDTrTempDn", "BDTrTempUp", "BTrHLKOff", "BTrHLKOn",
           "BTrLightHlf", "BTrLightOff", "BTrLightOn", "BTrTempDn",
           "BTrTempUp", "BTrainRes", "BResNrToggl")),
    (2710, tuple("BTstCool%d#%d" % (g, w) for g in (1, 2)
                 for w in (1, 2, 3, 4))),
) for kurz in kurze}
# Wartezeit nach einem Wechsel der Bildnummer, bevor der Softkey hinausgeht
# (--bild-wartezeit). Sicher waere ein Zyklus ihres Ports plus Nachlauf -
# den Port 498 holt der Busmaster nur alle 1024 ms ab, also rund 1,5 s.
# Gewaehlt ist ein Fuenftel davon: der Softkey kommt schneller, kann FLG2N
# aber noch mit der alten Nummer erreichen.
BILD_WARTEN = 0.3


def softkey_liste(quellen, pd, rolle):
    """Softkeys der Rolle fuer die Oberflaeche: (Gruppen, Rueckmeldungen).
    Gruppe {"name", "tasten": [{"signal", "text", "wert"}]} - wert 1,
    solange der Puls laeuft; Rueckmeldung {"signal", "text", "wert",
    "frisch"}. Nur Signale, die es in der Rolle gibt."""
    gruppen = []
    for name, tasten in SOFTKEYS:
        liste = []
        for kurz, text in tasten:
            s = quellen.signale.get("%s-%s" % (rolle, kurz))
            if s is None or s["datentyp"] != "bool":
                continue
            wert = pd_wert(s, bytes(quellen.daten[s["port"]]))
            # wartet auf seine Bildnummer: schon als gedrueckt zeigen
            if any(g[1] == s["name"] and g[2] for g in quellen.geplant):
                wert = (1,)
            liste.append({"signal": s["name"], "text": text,
                          "wert": wert[0] if wert else None,
                          "bild": quellen.bild_fuer(s["name"])})
        if liste:
            gruppen.append({"name": name, "tasten": liste})
    rueck = []
    for name, text in RUECKMELDUNGEN:
        w = pd.lesewert(name) if pd else None
        if w is not None:
            rueck.append({"signal": name, "text": text, "wert": w[0],
                          "frisch": w[1]})
    return gruppen, rueck
