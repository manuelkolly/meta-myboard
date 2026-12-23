# idu2-mvb — das Display am MVB

Der Dienst hält das Display dauernd am Bus, als **IDU2** („IDU Wagen“,
Gerät 240 = F0H, Vorgabe) oder **IDU1** („IDU Traktion“, Gerät 238 = EEH):

- **Lebenszeichen** ab dem Start, im Sekundentakt hochgezählt,
- **Prozessdaten**: die Sink-Ports der Rolle lesen und in MariaDB
  (`icn.icn_datafields.Value`) schreiben, die Source-Ports senden — auch
  mit Werten, die die Applikation in die Tabelle schreibt,
- **Softkeys** als Puls, mit der Bildnummer, die FLG2N erwartet,
- **DDS-Abfrage** an DIA1 auf Anfrage der Oberfläche.

`/dev/mvblli0` ist exklusiv, deshalb läuft alles über diesen einen Dienst —
auch die DDS-Abfrage der Bedienoberfläche. Die kommt so ohne
Initialisierungszeit aus: Der Controller läuft schon, das Lebenszeichen auch.
Für `ddsabfrage.py` oder `mvbdiff.py` den Dienst anhalten:

```sh
systemctl stop idu2-mvb     ...     systemctl start idu2-mvb
```

Meldungen: `journalctl -u idu2-mvb`.

## Rolle

Die Rolle wählt die Applikation: `Display_ID` in `icn.display_id_selected`
(Zeile `ID = 1`; Werte laut `icn_display_id`: 238 = Lokführer = IDU1,
240 = Zugbegleiter = IDU2, 0 = keine). Der Dienst liest sie jede Sekunde;
weicht sie von seiner Rolle ab, nimmt er das Gerät vom Bus und startet sich
mit der neuen Rolle neu (exec, derselbe Prozess). Bei 0, ohne Zeile oder
ohne Tabelle gilt `--rolle` (Vorgabe IDU2). Die zuletzt übernommene Rolle
steht in `/var/lib/idu2-mvb/rolle` und gilt beim nächsten Start, bis MariaDB
antwortet. `--ohne-db-rolle`: nur `--rolle`.

Als IDU1 nur, wenn kein echtes IDU1 am Bus hängt — sonst senden zwei Geräte
auf denselben Ports.

## Lebenszeichen und Source-Ports

Lebenszeichen laut Busbeschreibung: `IDU2-XMVBLifeSig` auf Port 491
(4 Byte, Zyklus 256 ms) bzw. `IDU1-XMVBLifeSig` auf Port 481 (8 Byte,
256 ms), CARD16 big-endian ab Byte 0, gelesen von FLG1N, FLG2N und dem
anderen IDU. Ohne laufendes Lebenszeichen gilt das IDU für FLG und DIA1 als
nicht da.

Gesendet werden alle drei Source-Ports der Rolle (IDU2: 491, 492, 498;
IDU1: 481, 488, 489; mit `--nur-lebenszeichen` nur der erste), im Takt ihrer
Zykluszeit und sofort nach jeder Änderung. Jedes Signal darin hat einen
Wert — Vorgabe 0, für Befehle und Softkeys „nicht gedrückt“ —, fest gesetzt
in `/etc/idu2-mvb/quellen.conf` bzw. mit `--wert NAME=WERT` (z. B.
Software-Version, Fahrzeugname), zur Laufzeit über den Socket oder von der
Applikation in der Tabelle.

Einrichtung des Controllers wie im erfolgreichen Lauf stufe8/ef1
(2026-10-12): Geräteadresse der Rolle, Einleitungsbetrieb auf Leitung A,
MD-Bit im DSW, Anmeldung von Messages über EF1 (`MD_CONF` mit negativer
Priorität).

## Prozessdaten

Die Sink-Ports der Rolle (wo das IDU in der Busbeschreibung als
`$SINKMEMB` steht; IDU2 69 Ports, IDU1 70) liest der Dienst im Takt ihrer
Zykluszeit (64…1024 ms). Für Prozessdaten gibt es keinen Interrupt — der
Controller schreibt sie selbst in den Traffic Store, `read()` liefert den
Stand oder `ETIMEDOUT`, wenn er älter als die Sink-Time-Schwelle ist. Ist ein
Port veraltet, bleibt der letzte Wert stehen.

Die Werte stehen in der Tabelle des Applikationsingenieurs,
`icn.icn_datafields`, Spalte `Value`, als Rohwert nach seiner Spalte `Type`:
BOOLEAN 0/1, UNSIGNED8/16/32/64 als ganze Zahl, Analogwerte roh
(25/1024 % je Schritt); Texte nur als Einzelbytes `<Name>_ArrByteN`.
Byte-Reihenfolge big-endian wie am MVB, außer die Zeile hat `Endianness`
`LITTLE` (beim Verbinden gelesen) — so `NC-XTimeDate` von DIA1 (UNSIGNED64);
den ganzen Wert bekommt zusätzlich `NC-XTimeDate_ArrByte0`, so liest ihn
die Applikation.

Geschrieben werden nur geänderte Werte, gesammelt alle 20 ms in einer
Anweisung (`icn_datafields` ist InnoDB, jede Änderung geht auf die CFast).
Signale, die in `icn_datafields` fehlen, schreibt der Dienst nicht (Meldung
beim Verbinden). Die Signalliste `/usr/share/idu2-mvb/mvb-signale.tsv`
erzeugt `mvbtrak2tsv.py` beim Bauen aus der Busbeschreibung
(`MVB_BUSBESCHREIBUNG` in `local.conf`); fehlt sie, läuft der Dienst ohne
Prozessdaten.

### Senden aus der Datenbank

Die Applikation schreibt den Rohwert eines gesendeten Signals in dessen Zeile:

```sql
UPDATE icn.icn_datafields SET Value = '3' WHERE Name = 'IDU2-XScreenNum';
```

Ein Thread liest die Zeilen der eigenen Source-Ports alle `--db-takt` ms
(Vorgabe 20). Weicht `Value` von dem ab, was der Dienst zuletzt geschrieben
hat, hat es die Applikation geändert: Der Dienst setzt den Wert und sendet
den Port sofort; danach steht der gesendete Wert in der Zeile. Werte, die
nicht gehen (Wertebereich, keine ganze Zahl, NULL), ersetzt er gleich wieder
durch den gesendeten und meldet sie einmal im Journal. Werte für das eigene
Lebenszeichen übergeht er still. Eigene Änderungen (Lebenszeichen, Puls,
Socket) schreibt er nur, wenn die Zeile noch seinen letzten Stand hat — einen
neueren Wert der Applikation überschreibt er nicht, er sendet ihn.

## Softkeys und Bildnummer

FLG2N nimmt einen Softkey nur an, wenn `XScreenNum` (Port 498) das Bild
nennt, zu dem er gehört (100 Visiteur, 120 Türen-Test, 200 Zugbegleiter,
2710 Klima-Prüflauf; die Lüfter haben keine). Der Dienst setzt sie bei jedem
Softkey selbst, vom Socket wie aus der Datenbank. War eine andere Nummer
gesetzt, folgt der Puls `--bild-wartezeit` s später (Vorgabe 0,3), das
Loslassen ebenso — die Pulslänge bleibt. Sicher wären rund 1,5 s: Port 498
holt der Busmaster nur alle 1024 ms ab.

## DDS-Abfrage

Dieselben Frames wie `ddsabfrage.py` (Mitschnitt des Original-Displays): Das
IDU schickt die Anfrage an DIA1 (Gerät 46), beantwortet CC/AK und die
Reply-Message von DIA1, nimmt die Daten entgegen und quittiert sie. Seite 1
ist `REQ_FC`, jede weitere `REQ_NEXT_PAGE_FC` hinter der letzten Meldung der
Seite davor; schon geholte Seiten kommen aus dem Zwischenspeicher, bis Seite 1
neu abgefragt wird. DIA1 liefert höchstens 25 Meldungen je Anfrage, der
Dienst fragt 16 an (`--anzahl`; das Original-Display 21). Jede Antwort landet
zusätzlich in `icn.dds_meldungen` (Stand in `icn.dds_stand`): neuer
Cache_index → Inhalt ersetzt, Blättern → Seiten kommen dazu.

Empfangene Message-Frames holt der Dienst alle 50 ms aus dem Ring des
Treibers, solange eine Abfrage läuft oder eine Verbindung zu DIA1 offen ist,
sonst alle 64 ms (`--md-takt-dds`, `--md-takt`). Eine Verbindung, auf der
DIA1 15 s lang nichts mehr schickt (abgebrochene Übertragung), verwirft der
Dienst samt ihren Daten (Meldung im Journal).

## Steuerung über den Socket

`/run/idu2-mvb.sock`, je Anfrage und Antwort eine JSON-Zeile:

| Anfrage | Wirkung |
|---|---|
| `{"befehl": "dds", "seite": N}` | Seite N der DDS-Meldungen; `"neu": true` holt Seite 1 neu von DIA1 (auch ohne `"seite"`); `"anzahl"` überschreibt `--anzahl` |
| `{"befehl": "letzte"}` | letztes DDS-Ergebnis, ohne neue Abfrage |
| `{"befehl": "status"}` | Rolle, Lebenszeichen, Frames, laufende Abfrage, Zähler |
| `{"befehl": "setzen", "signal": "IDU2-XScreenNum", "wert": 3}` | Source-Signal setzen; mit `"dauer": S` als Puls |
| `{"befehl": "quellen"}` | aktuelle Werte aller Source-Signale |
| `{"befehl": "softkeys"}` | Softkeys der Rolle mit Zustand und Rückmeldungen (Port 290) |
| `{"befehl": "softkey", "signal": "IDU2-BTestSound"}` | Softkey drücken: Bildnummer, dann Puls von `--softkey-dauer` s |

Jede Antwort hat `"ok"`, bei `false` den Grund in `"fehler"`. Eine Anfrage
darf höchstens 64 KiB lang sein (sonst Fehler und Trennen); mehr als 8
Verbindungen gleichzeitig schließt der Dienst gleich wieder.

Über den Socket gehen Signale auf den Zugbus (Türen-Test, Licht, HLK) —
deshalb dürfen ihn nur **root** und die Mitglieder der Gruppe **`idu2-mvb`**
benutzen (`--socket-gruppe`; die Gruppe legt das Rezept an). Der Socket hat
`0660 root:idu2-mvb`; fehlt die Gruppe, `0600` (nur root, Meldung im
Journal) — nie für alle offen. Zusätzlich prüft der Dienst bei jeder
Verbindung den Absender (`SO_PEERCRED`): root, Gruppe des Prozesses, die
Gruppen des Benutzers laut `/etc/group` oder die Zusatzgruppen des
laufenden Prozesses; sonst `{"ok": false, "fehler": "nicht berechtigt"}`
und Trennen. `myboard-webgui-api` läuft als root und braucht nichts. PHP
(php-fpm, Pool `[www]`) läuft als `nobody` mit der Gruppe `idu2-mvb`
(`recipes-php/php/php_%.bbappend`) — die Applikation kann den Socket also
direkt benutzen.

Einen Client, der nicht als root läuft, nimmt man in die Gruppe auf —
entweder in seinem Unit (Drop-in, `systemctl edit <dienst>`):

```ini
[Service]
SupplementaryGroups=idu2-mvb
```

oder dauerhaft im Rezept seines Benutzers: `--groups idu2-mvb` in
`USERADD_PARAM`, dazu `USERADD_DEPENDS += "idu2-mvb"` (die Gruppe kommt
aus diesem Rezept).

Ausprobieren am Gerät:

```sh
python3 -c 'import socket; s = socket.socket(socket.AF_UNIX); s.connect("/run/idu2-mvb.sock"); s.sendall(b"{\"befehl\": \"status\"}\n"); print(s.recv(65536).decode())'
```

## Optionen

In `OPTIONEN` in `/etc/default/idu2-mvb`, danach `systemctl restart idu2-mvb`.

| Option | Bedeutung |
|---|---|
| `--rolle IDU1\|IDU2` | Rolle, wenn `icn.display_id_selected` keine vorgibt (Vorgabe IDU2) |
| `--ohne-db-rolle` | Rolle nur aus `--rolle`, die Tabelle nicht lesen |
| `--rolle-datei PFAD` | zuletzt übernommene Rolle (Vorgabe `/var/lib/idu2-mvb/rolle`) |
| `--nur-lebenszeichen` | nur den Port des Lebenszeichens senden |
| `--wert NAME=WERT` | Wert eines Source-Signals (mehrfach), nach den Werten aus |
| `--werte-datei PFAD` | … dieser Datei (Vorgabe `/etc/idu2-mvb/quellen.conf`, eine Zeile `NAME=WERT` je Signal) |
| `--takt S` | Lebenszeichen alle S Sekunden erhöhen, 0.1…10 (Vorgabe 1) |
| `--zwei-leitungen` | Zweileitungsbetrieb statt Leitung A allein |
| `--ohne-dsw-md` | MD-Bit im DSW nicht setzen |
| `--ef0` | Messages über EF0 statt EF1 anmelden |
| `--socket PFAD` | Steuersocket (Vorgabe `/run/idu2-mvb.sock`) |
| `--socket-gruppe NAME` | Mitglieder dürfen den Steuersocket benutzen (Vorgabe `idu2-mvb`; der Dienst muss selbst Mitglied sein, siehe Dienst) |
| `--anzahl N` | DDS-Meldungen je Seite, 1…255 (Vorgabe 16) |
| `--softkey-dauer S` | Dauer eines Softkey-Pulses, 0.1…10 (Vorgabe 1) |
| `--bild-wartezeit S` | Wartezeit nach einem Wechsel der Bildnummer, 0…5 (Vorgabe 0.3) |
| `--ohne-pd` | keine Prozessdaten (Sink-Ports nicht einrichten) |
| `--signale PFAD` | Signalliste (Vorgabe `/usr/share/idu2-mvb/mvb-signale.tsv`) |
| `--ohne-db` | nichts in MariaDB (DDS und Prozessdaten) |
| `--db-socket PFAD` | Socket von MariaDB (Vorgabe `/var/lib/mysql/mysql.sock`) |
| `--db-takt MS` | Source-Zeilen alle MS ms auf Werte der Applikation prüfen, 1…1000 (Vorgabe 20) |
| `--md-takt MS` | Message-Frames alle MS ms abholen, 1…1000 (Vorgabe 64) |
| `--md-takt-dds MS` | ebenso während einer DDS-Abfrage, 1…1000 (Vorgabe 50) |

Eine unbekannte Option, ein fehlender Wert oder eine Zahl außerhalb des
Bereichs beendet den Dienst gleich mit einer Zeile auf stderr (im Journal)
und Exit-Code 2.

## Dienst (systemd)

`idu2-mvb.service` ist gehärtet: Das Dateisystem ist bis auf `/run`
(Steuersocket) und `/var/lib/idu2-mvb` (Rollendatei, `StateDirectory`) nur
lesbar, Geräte nur `/dev/mvblli0` (und `/dev/mvb0`, das `pixy-mvblli` beim
Öffnen selbst öffnet), Netz nur Unix-Sockets, als einzige Capability
`CAP_DAC_OVERRIDE` (Socket von MariaDB). Die Gruppe `idu2-mvb` bekommt der
Dienst über `SupplementaryGroups=` — nur so darf er sie dem Steuersocket
geben, ohne `CAP_CHOWN` (damit könnte er jede Datei verschenken). Fehlt
die Gruppe, startet das Unit nicht (Status `216/GROUP`); eine andere
`--socket-gruppe` braucht ebenso ein Drop-in mit `SupplementaryGroups=`,
sonst bleibt der Socket bei `0600`. Liegen `--socket` oder
`--rolle-datei` woanders, braucht es dafür ein Drop-in, z. B.
`systemctl edit idu2-mvb`:

```ini
[Service]
ReadWritePaths=/pfad/zum/verzeichnis
```

Ein anderer `--db-socket` braucht keins (verbinden geht auch, wo nur
gelesen werden darf). Bricht der Dienst mit einem Fehler ab,
nimmt er das Gerät vorher vom Bus, und systemd startet ihn nach 5 s neu
(`Restart=on-failure`).

## Aufbau des Codes

`idu2-mvb.py` (neben dieser Datei) ist nur der Startpunkt; der Code liegt
im Paket `idu2mvb/` (am Gerät `/usr/lib/idu2-mvb/idu2mvb/`, diese
Beschreibung unter `/usr/share/idu2-mvb/README.md`):

| Modul | Inhalt |
|---|---|
| `dienst.py` | Start, Hauptschleife (Reihenfolge eines Durchlaufs steht oben in der Datei), Beenden, Neustart bei Rollenwechsel |
| `steuerung.py` | Unix-Socket: Verbindungen, je Befehl eine Methode `befehl_…` |
| `optionen.py` | Kommandozeile und Vorgaben |
| `rolle.py` | Rollen IDU1/IDU2 (Adresse, Ports), Wahl über `icn.display_id_selected`, Rollendatei |
| `treiber.py` | `/dev/mvblli0`: öffnen, einrichten, Prozessdaten und Message-Frames, abmelden |
| `signale.py` | Signalliste laden, Werte kodieren und dekodieren (bool, uint8…64, Analog, Text) |
| `prozessdaten.py` | Sink-Ports im Takt ihrer Zykluszeit lesen |
| `quellen.py` | Source-Ports: Lebenszeichen, feste Werte, Pulse, Bildnummer, Senden |
| `softkeys.py` | Softkeys je Gruppe, Rückmeldungen, Bildnummer je Softkey |
| `datenbank.py` | MariaDB: Prozessdaten → `icn_datafields`, Werte der Applikation, DDS-Tabellen |
| `dds.py` | DDS-Abfrage an DIA1: Frames, Meldungen zerlegen, Ablauf (`Dia1`) |
| `journal.py` | Meldungen ins Journal |

Die Module hängen nur in eine Richtung voneinander ab: `dienst` und
`steuerung` oben, `journal` und `signale` unten. Alles, was das Gerät
berührt, steht in `treiber.py`; alles, was MariaDB berührt, in
`datenbank.py` und `rolle.py` (`RolleAusDb`).

Im Layer ohne Bauen starten (aus diesem Ordner, z. B. gegen eine
Test-Datenbank):

```sh
python3 idu2-mvb.py --rolle IDU2 --db-socket /pfad/mysql.sock --signale mvb-signale.tsv
```

## Tests

`tests/` (neben `idu2mvb/`) enthält pytest-Tests der reinen Logik —
Kodierung der Signale, DDS-Antworten, Kommandozeile, Source-Ports,
Steuerbefehle, Ablauf von DIA1-Verbindungen — mit einem nachgebauten
Treiber, ohne Gerät und ohne MariaDB. Sie kommen nicht ins Image. Unter
Linux (pytest nur zum Testen, keine Abhängigkeit des Dienstes):

```sh
cd recipes-extended/idu2-mvb/files
python3 -m pytest -p no:cacheprovider tests
```

Unter Windows laufen nur die Tests ohne Linux-Module (`pwd`, `fcntl`,
`AF_UNIX`); die übrigen werden übersprungen.
