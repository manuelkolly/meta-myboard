"""idu2-mvb: das Display als IDU1 oder IDU2 am MVB.

Beschreibung fuer Menschen: README.md (am Geraet /usr/share/idu2-mvb/).
Gestartet wird ueber /usr/bin/idu2-mvb.py -> dienst.main(). Tests (pytest,
nicht im Image): tests/ neben diesem Paket, README.md Abschnitt Tests.

    dienst        Start, Hauptschleife, Beenden, Neustart bei Rollenwechsel
    steuerung     Unix-Socket /run/idu2-mvb.sock: Befehle der Oberflaechen
    optionen      Kommandozeile und Vorgaben
    rolle         IDU1/IDU2, Wahl ueber icn.display_id_selected
    treiber       /dev/mvblli0: Einrichtung, Prozess- und Message-Daten
    signale       Signalliste und Kodierung der Werte
    prozessdaten  Sink-Ports im Takt ihrer Zykluszeit lesen
    quellen       Source-Ports: Lebenszeichen, Werte, Pulse, Bildnummer
    softkeys      Softkeys der Oberflaeche, Rueckmeldungen, Bildnummern
    datenbank     MariaDB: icn_datafields, Werte der Applikation, DDS
    dds           DDS-Abfrage an DIA1 (Message-Daten)
    journal       Meldungen ins Journal
"""
