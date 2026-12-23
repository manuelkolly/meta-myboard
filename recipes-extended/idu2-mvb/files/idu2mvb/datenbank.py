"""MariaDB (Datenbank icn), je Aufgabe ein eigener Thread mit eigener
Verbindung ueber den Unix-Socket, als der Linux-Benutzer des Dienstes
(root). Fehlt MariaDB oder ist sie langsam, laeuft das Lebenszeichen
ungestoert weiter; geschrieben wird nach, sobald die Datenbank da ist.

    PdDb      Prozessdaten -> icn_datafields.Value: nur geaenderte Werte,
              gesammelt alle 20 ms in einer Anweisung. Beim Verbinden
              abgeglichen (alle Signale der Rolle, Endianness je Zeile).
    PdVonDb   Werte der Applikation: liest die Zeilen der eigenen
              Source-Ports alle --db-takt ms; weicht Value von dem ab, was
              der Dienst zuletzt geschrieben hat, hat die Applikation es
              geaendert. Eigene Aenderungen schreibt der Dienst nur, wenn
              die Zeile noch seinen letzten Stand hat (SQL_ICN_SOURCE).
    DdsDb     DDS-Meldungen -> icn.dds_meldungen, Stand in icn.dds_stand.
              Neuer Cache_index: Inhalt ersetzt; Blaettern: Seiten dazu.
"""

import os
import pwd
import queue
import struct
import threading
import time

from .journal import log
from .signale import endian_setzen, value_text


def db_verbinden(pymysql, sock, autocommit=False):
    # unix_socket: Datenbank-Benutzer = Linux-Benutzer (root)
    return pymysql.connect(
        unix_socket=sock, database="icn", charset="utf8mb4",
        user=pwd.getpwuid(os.geteuid()).pw_name, autocommit=autocommit,
        connect_timeout=5, read_timeout=10, write_timeout=10)


# Wert einer Source-Zeile: nur, wenn Value noch so ist, wie der Dienst es
# zuletzt kennt - sonst hat die Applikation geschrieben
SQL_ICN_SOURCE = ("UPDATE icn_datafields SET Value = %s "
                  "WHERE Name = %s AND Value <=> %s")


def sql_values(werte):
    """Eine Anweisung fuer alle Werte {Name: Value-Text oder None}."""
    reihe = sorted(werte.items())
    sql = ("UPDATE icn_datafields SET Value = CASE Name %s END "
           "WHERE Name IN (%s)" % (" ".join(["WHEN %s THEN %s"] * len(reihe)),
                                   ", ".join(["%s"] * len(reihe))))
    return sql, [x for n, v in reihe for x in (n, v)] + [n for n, _ in reihe]


class PdDb:
    """Schreibt die Prozessdaten nach icn.icn_datafields.Value, der Tabelle
    des Applikationsingenieurs (Schluessel Name): den Rohwert nach seiner
    Spalte Type (value_text), nur fuer Zeilen, deren Wert sich geaendert
    hat. Fehlende Signale stehen in seinem Export (icn_setup.sql); Zeilen,
    die es dort nicht gibt, schreibt der Dienst nicht.

    Gesammelt wird BUENDEL Sekunden, dann gehen alle geaenderten Werte in
    einer Anweisung hinaus (eine Transaktion; icn_datafields ist InnoDB, also
    auf der CFast). Kommt MariaDB nicht nach, ersetzt eine neuere Lesung
    eines Ports die noch nicht geschriebene aeltere (zusammengefasst).

    Gesendete Signale: Werte nur, wo sie sich geaendert haben, und nur, wenn
    die Zeile noch den Stand hat, den der Dienst kennt (in_db) - einen Wert,
    den die Applikation hineingeschrieben und PdVonDb noch nicht gemeldet
    hat, ueberschreibt er nicht. Uebernimmt die Hauptschleife einen Wert der
    Applikation, steht ueber app_wert auch das in in_db.

    Beim Verbinden (Start, nach jedem Datenbankfehler) gleicht abgleichen
    alle Signale der Rolle ab: bekannter Wert oder NULL - Testwerte aus dem
    Export verschwinden so.

    Byte-Reihenfolge (Endianness): der Thread arbeitet auf eigenen Kopien
    der Signale und aendert die der Hauptschleife nie. Was abgleichen neu
    lernt, geht ueber endian_neu an die Hauptschleife
    (Dienst.endian_uebernehmen); die kodiert gesendete Werte neu und gibt
    die Umstellung ueber die Warteschlange zurueck (endian_setzen) - vor
    den neu kodierten Portdaten, so liest der Thread alte Daten in der
    alten und neue in der neuen Reihenfolge.

    in_db liest auch PdVonDb (in_db_kopie); geaendert wird es nur unter
    lock.

    Eigener Thread wie DdsDb: die Hauptschleife reicht die Portdaten nur
    weiter (melden). Ist MariaDB nicht erreichbar, fuehrt der Thread nur den
    Stand im Speicher nach."""

    WARTEN = 5
    BUENDEL = 0.02
    # Eintraege der Warteschlange, die keine Lesung eines Ports sind
    STEUERUNG = ("app", "halten", "endian")

    def __init__(self, sock, signale):
        self.sock = sock
        # eigene Kopien: "endian" stellt der Thread nur hier um
        self.signale = [dict(s) for s in signale]
        self.je_port = {}
        self.je_name = {}
        for s in self.signale:
            self.je_port.setdefault(s["port"], []).append(s)
            self.je_name.setdefault(s["name"], []).append(s)
        # zuletzt aus Endianness gelernt und an die Hauptschleife gemeldet:
        # Name -> "little" oder None
        self.gelernt = {s["name"]: s.get("endian") for s in self.signale}
        self.endian_neu = queue.SimpleQueue()   # (Name, "little"/None)
        self.eingang = queue.Queue(maxsize=50000)
        self.werte = {}         # Name -> Value-Text, Stand am Bus
        self.in_db = {}         # gesendete Signale: Name -> Value in der Tabelle
        self.lock = threading.Lock()    # fuer in_db (liest PdVonDb)
        self.gehalten = set()   # gesendete Signale, die auf ihr Bild warten
        self.geschrieben = 0
        self.zusammengefasst = 0
        self.verworfen = 0
        self.db = None
        try:
            import pymysql
        except ImportError:
            self.pymysql = None
            log("PyMySQL fehlt - Prozessdaten werden nicht gespeichert")
            return
        self.pymysql = pymysql
        threading.Thread(target=self.laufen, name="pd-db", daemon=True).start()

    def melden(self, port, daten, frisch, t):
        """Eine Lesung aus der Hauptschleife (daten None, wenn nicht
        frisch - dann bleibt der letzte Wert stehen)."""
        self.rein((port, daten))

    def app_wert(self, name, value):
        """Die Hauptschleife uebernimmt einen Wert der Applikation: so steht
        Value jetzt in der Tabelle. Kommt vor dem Senden in die
        Warteschlange, also auch vor dessen Werten."""
        self.rein(("app", name, value))

    def halten(self, name, an):
        """Zeile eines Softkeys, dessen Wert auf seine Bildnummer wartet:
        so lange nicht mit dem alten Stand ueberschreiben."""
        self.rein(("halten", name, an))

    def endian_abholen(self):
        """Hauptschleife: neu gelernte Byte-Reihenfolgen
        {Name: "little" oder None}."""
        neu = {}
        while True:
            try:
                name, endian = self.endian_neu.get_nowait()
            except queue.Empty:
                return neu
            neu[name] = endian

    def endian_setzen(self, name, endian):
        """Hauptschleife: die Signale dort sind umgestellt - ab hier in der
        Warteschlange gilt endian auch fuer die Kopien des Threads. False,
        wenn die Warteschlange voll ist (dann nichts umstellen und spaeter
        noch einmal)."""
        try:
            self.eingang.put_nowait(("endian", name, endian))
        except queue.Full:
            return False
        return True

    def in_db_kopie(self):
        """Stand von in_db fuer einen anderen Thread (PdVonDb)."""
        with self.lock:
            return dict(self.in_db)

    def rein(self, eintrag):
        try:
            self.eingang.put_nowait(eintrag)
        except queue.Full:
            self.verworfen += 1
            if self.verworfen % 1000 == 1:
                log("MariaDB (Prozessdaten) kommt nicht nach - %d Lesungen "
                    "nicht geschrieben" % self.verworfen)

    def buendel(self):
        """Erster Eintrag, dann alles, was BUENDEL Sekunden lang dazukommt,
        und was danach schon wartet (Rueckstand)."""
        out = [self.eingang.get()]
        ende = time.monotonic() + self.BUENDEL
        while True:
            rest = ende - time.monotonic()
            try:
                out.append(self.eingang.get(timeout=rest) if rest > 0
                           else self.eingang.get_nowait())
            except queue.Empty:
                return out

    def laufen(self):
        gestoert = False
        naechster_versuch = 0.0
        while True:
            buendel = self.buendel()
            letzte = {e[0]: i for i, e in enumerate(buendel)
                      if e[0] not in self.STEUERUNG}
            geaendert, gelesen, fehler = {}, 0, None
            # Stand im Speicher: immer, auch ohne MariaDB
            for i, e in enumerate(buendel):
                if e[0] == "app":
                    with self.lock:
                        self.in_db[e[1]] = e[2]
                elif e[0] == "endian":
                    for s in self.je_name.get(e[1], ()):
                        endian_setzen(s, e[2])
                elif e[0] == "halten":
                    if e[2]:
                        self.gehalten.add(e[1])
                    else:
                        self.gehalten.discard(e[1])
                elif letzte[e[0]] != i:         # neuere Lesung folgt
                    self.zusammengefasst += 1
                else:
                    try:
                        z, source = self.verarbeiten(*e)
                    except Exception as x:      # der Thread darf nicht sterben
                        log("Prozessdaten: Auswertung fehlgeschlagen: %r" % x)
                        continue
                    geaendert.update(z)
                    gelesen += 1
                    # gesendete Signale gleich, in der Reihenfolge der
                    # Meldungen der Applikation (in_db)
                    if source and self.db is not None and fehler is None:
                        try:
                            self.source_schreiben(source)
                        except Exception as x:
                            fehler = x
            if fehler is None and (self.db is not None
                                   or time.time() >= naechster_versuch):
                try:
                    if self.db is None:
                        self.db = db_verbinden(self.pymysql, self.sock,
                                               autocommit=True)
                        self.abgleichen()   # enthaelt schon dieses Buendel
                    elif geaendert:
                        with self.db.cursor() as c:
                            c.execute(*sql_values(geaendert))
                    self.geschrieben += gelesen
                except Exception as x:
                    fehler = x
            if fehler is not None:
                self.trennen()
                naechster_versuch = time.time() + self.WARTEN
                if not gestoert:
                    log("MariaDB (Prozessdaten): %s - neuer Versuch alle %d s"
                        % (fehler, self.WARTEN))
                    gestoert = True
            elif gestoert and self.db is not None:
                log("MariaDB (Prozessdaten) wieder erreichbar")
                gestoert = False

    def verarbeiten(self, port, daten):
        """Stand im Speicher nachfuehren. Liefert die geaenderten Werte der
        gelesenen Signale {Name: Value} und die der gesendeten fuer
        SQL_ICN_SOURCE."""
        geaendert, source = {}, []
        if daten is None:
            return geaendert, source
        for s in self.je_port.get(port, ()):
            name = s["name"]
            text = value_text(s, daten)
            if text is None:
                continue
            if s["richtung"] == "lesen":
                if self.werte.get(name) != text:
                    geaendert[name] = text
                self.werte[name] = text
                continue
            self.werte[name] = text
            alt = self.in_db.get(name)
            if text != alt and name not in self.gehalten:
                source.append((name, text, alt))
        return geaendert, source

    def source_schreiben(self, geaendert):
        with self.db.cursor() as c:
            for name, text, alt in geaendert:
                # 0 Zeilen: die Applikation hat inzwischen geschrieben -
                # PdVonDb meldet ihren Wert, die Hauptschleife sendet ihn
                if c.execute(SQL_ICN_SOURCE, (text, name, alt)):
                    with self.lock:
                        self.in_db[name] = text

    def trennen(self):
        if self.db is not None:
            try:
                self.db.close()
            except Exception:
                pass
            self.db = None

    def abgleichen(self):
        """Value aller Signale der Rolle, die in icn_datafields stehen:
        bekannter Wert oder NULL. Dabei die Byte-Reihenfolge aus Endianness
        lernen (LITTLE -> "little", sonst big-endian wie am MVB): jede
        Aenderung geht an die Hauptschleife (endian_neu), umgestellt wird
        erst mit ihrer Antwort in der Warteschlange (siehe oben). Die
        Werte hier sind noch in der alten Reihenfolge gelesen - so, wie die
        Portdaten bis dahin kodiert sind; ein gelesenes Signal wird mit der
        ersten Lesung nach der Umstellung richtig."""
        with self.db.cursor() as c:
            c.execute("SELECT Name, Endianness FROM icn_datafields")
            reihe = {r[0]: str(r[1] or "").strip().upper() for r in c.fetchall()}
            da = set(reihe)
            for name, alt in self.gelernt.items():
                neu = ("little" if reihe.get(name, "").startswith("LITTLE")
                       else None)
                if neu == alt:
                    continue
                log("%s: Endianness %s laut icn_datafields"
                    % (name, "LITTLE" if neu else "nicht mehr LITTLE"))
                self.gelernt[name] = neu
                self.endian_neu.put((name, neu))
            werte = {s["name"]: self.werte.get(s["name"]) for s in self.signale
                     if s["name"] in da}
            if werte:
                c.execute(*sql_values(werte))
        fehlen = sorted(s["name"] for s in self.signale if s["name"] not in da
                        and s["datentyp"] != "string")
        in_db = {s["name"]: werte[s["name"]] for s in self.signale
                 if s["richtung"] == "schreiben" and s["name"] in werte}
        with self.lock:
            self.in_db = in_db
        log("MariaDB: icn_datafields.Value abgeglichen, %d Signale der Rolle%s"
            % (len(werte), "; fehlen in icn_datafields (nicht geschrieben): "
               + ", ".join(fehlen) if fehlen else ""))


class PdVonDb:
    """Werte der Applikation fuer die gesendeten Signale: liest Value der
    Zeilen von icn_datafields auf den eigenen Source-Ports (Frame) alle
    takt Sekunden und meldet der Hauptschleife jede, deren Value nicht dem
    Stand entspricht, den PdDb von ihr kennt (in_db: zuletzt selbst
    geschrieben oder von der Applikation uebernommen) - den hat dann die
    Applikation geschrieben. Eigener Thread mit eigener Verbindung; geweckt
    wird die Hauptschleife ueber eine Pipe (fd in ihrem select).

    Je Takt kommt nur eine Pruefsumme ueber Name und Value; alle Zeilen
    holt der Thread, wenn sie sich aendert, und sonst alle WIEDER Sekunden
    - das spart dem Atom des Pixy den groessten Teil der Arbeit.

    in_db fuehrt der Thread von PdDb. Aendert er es waehrend der Abfrage
    (Stand davor und danach verschieden), bleibt die Zeile bis zur
    naechsten Abfrage liegen. Eine Zeile wird einmal gemeldet und noch
    einmal, wenn sie nach WIEDER Sekunden immer noch abweicht (falls die
    Meldung an PdDb verloren ging)."""

    WARTEN = 1
    WIEDER = 1.0

    def __init__(self, sock, signale, pd_db, takt):
        self.sock = sock
        self.signale = {s["name"]: s for s in signale}
        self.pd_db = pd_db
        self.takt = takt
        # Ports als Parameter; ohne Port gaebe es "Frame IN ()" - ein
        # Syntaxfehler, und der Thread verbaende sich ewig neu
        self.ports = tuple(sorted({s["port"] for s in signale}))
        if not self.ports:
            raise ValueError("PdVonDb ohne gesendete Signale")
        frames = ", ".join(["%s"] * len(self.ports))
        self.sql_summe = (
            "SELECT BIT_XOR(CRC32(CONCAT_WS('|', Name, IFNULL(Value, 'N')))) "
            "FROM icn_datafields WHERE Frame IN (%s)" % frames)
        self.sql_zeilen = ("SELECT Name, Value FROM icn_datafields "
                           "WHERE Frame IN (%s)" % frames)
        self.werte = queue.SimpleQueue()    # (Signal, Value)
        self.fd, self.wecker = os.pipe()
        os.set_blocking(self.fd, False)
        os.set_blocking(self.wecker, False)
        self.abfragen = 0
        self.gemeldet = 0
        threading.Thread(target=self.laufen, name="pd-von-db",
                         daemon=True).start()

    def abholen(self):
        try:
            while os.read(self.fd, 4096):
                pass
        except BlockingIOError:
            pass
        out = []
        while True:
            try:
                out.append(self.werte.get_nowait())
            except queue.Empty:
                return out

    def laufen(self):
        db, gestoert, gemeldet = None, False, {}
        summe, voll_um, nochmal = None, 0.0, True
        wiederholt = False
        naechste = time.monotonic()
        while True:
            # fester Takt; wer mehr als einen Takt hinterher ist, holt
            # nicht nach
            naechste += self.takt
            pause = naechste - time.monotonic()
            if pause > 0:
                time.sleep(pause)
            elif pause < -self.takt:
                naechste = time.monotonic()
            try:
                if db is None:
                    db = db_verbinden(self.pd_db.pymysql, self.sock,
                                      autocommit=True)
                with db.cursor() as c:
                    c.execute(self.sql_summe, self.ports)
                    neu = c.fetchone()[0]
                    voll = (nochmal or neu != summe
                            or time.monotonic() - voll_um >= self.WIEDER)
                    if voll:
                        # Kopien unter PdDb.lock: abgleichen ersetzt in_db
                        # im Thread von PdDb
                        vorher = self.pd_db.in_db_kopie()
                        c.execute(self.sql_zeilen, self.ports)
                        zeilen = c.fetchall()
                        nachher = self.pd_db.in_db_kopie()
                self.abfragen += 1
                if gestoert:
                    log("MariaDB (Werte der Applikation) wieder erreichbar")
                    gestoert = False
            except Exception as e:
                if db is not None:
                    try:
                        db.close()
                    except Exception:
                        pass
                    db = None
                if not gestoert:
                    log("MariaDB (Werte der Applikation): %s - neuer Versuch "
                        "alle %d s" % (e, self.WARTEN))
                    gestoert = True
                time.sleep(self.WARTEN)
                naechste = time.monotonic()
                continue
            if not voll:
                continue
            summe, voll_um, nochmal = neu, time.monotonic(), False
            jetzt = time.monotonic()
            wecken = sofort = False
            for name, value in zeilen:
                if name not in self.signale:
                    continue
                if name not in vorher or nachher.get(name) != vorher[name]:
                    nochmal = True              # beim naechsten Takt
                    # in_db aenderte sich waehrend der Abfrage (PdDb schrieb
                    # gerade zurueck): gleich noch einmal, nicht erst einen
                    # Takt spaeter
                    sofort = sofort or name in vorher
                    continue
                if value == vorher[name]:
                    gemeldet.pop(name, None)
                    continue
                alt = gemeldet.get(name)
                if alt and alt[0] == value and jetzt - alt[1] < self.WIEDER:
                    continue
                gemeldet[name] = (value, jetzt)
                self.werte.put((name, value))
                self.gemeldet += 1
                wecken = True
            if wecken:
                try:
                    os.write(self.wecker, b"!")
                except BlockingIOError:
                    pass                # weckt schon
            if sofort and not wiederholt:
                naechste = time.monotonic() - self.takt
            wiederholt = sofort and not wiederholt


DDS_SPALTEN = ("ereignisnr", "pos", "seite", "uic", "prio", "zaehler",
               "kommt", "geht", "status", "knoten", "knoten2", "meldung",
               "meldnr", "stoer", "ref7", "ref8", "nr", "roh",
               "cache_index", "abgerufen")
# Schluessel ist die EreignisNr (wie in Dia1.auswerten). pos und seite
# fehlen, wenn DIA1 von sich aus schickt - dann bleiben die alten stehen.
SQL_MELDUNG = (
    "INSERT INTO dds_meldungen (%s) VALUES (%s) ON DUPLICATE KEY UPDATE %s"
    % (", ".join(DDS_SPALTEN), ", ".join(["%s"] * len(DDS_SPALTEN)),
       ", ".join("%s = COALESCE(VALUES(%s), %s)" % (s, s, s)
                 if s in ("pos", "seite") else "%s = VALUES(%s)" % (s, s)
                 for s in DDS_SPALTEN[1:])))


def db_zeit(sec):
    """Zeit eines DDS-Satzes fuer DATETIME, wie dds_time; None = keine."""
    if sec == 0xFFFFFFFF:
        return None
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(sec))


def dds_zeile(m, seite, cache, jetzt):
    """Eine Meldung aus dds_meldungen() als Werte fuer SQL_MELDUNG."""
    kommt, geht = struct.unpack_from("<II", bytes.fromhex(m["roh"]), 9)
    return (m["ereignisnr"], m.get("pos"), seite, m["uic"], m["prio"],
            m["zaehler"], db_zeit(kommt), db_zeit(geht), m["status"],
            m["knoten"], m["knoten2"], m["text"], m["meldnr"], m["stoer"],
            m["ref7"], m["ref8"], m["nr"], m["roh"], cache, jetzt)


class DdsDb:
    """Schreibt die DDS-Antworten von DIA1 nach icn.dds_meldungen.

    Eigener Thread mit Warteschlange: die Hauptschleife bedient das MVB
    (Lebenszeichen, Ring des Treibers) und wartet nie auf die Datenbank.
    Ist MariaDB nicht da, bleiben die Seiten in der Warteschlange und
    werden geschrieben, sobald sie erreichbar ist."""

    WARTEN = 5              # s bis zum naechsten Versuch
    VERSUCHE = 12           # bei SQL-Fehlern (nicht Verbindung): 1 min,
                            # reicht fuer myboard-db-setup beim Erststart

    def __init__(self, sock):
        self.sock = sock
        self.q = queue.Queue(maxsize=200)
        self.verworfen = 0
        self.db = None
        try:
            import pymysql
        except ImportError:
            self.pymysql = None
            log("PyMySQL fehlt - DDS-Meldungen werden nicht in MariaDB "
                "gespeichert")
            return
        self.pymysql = pymysql
        threading.Thread(target=self.laufen, name="dds-db",
                         daemon=True).start()

    def speichern(self, erg, seite):
        """Antwort von DIA1 zum Schreiben vormerken (Hauptschleife)."""
        if self.pymysql is None or "cache_index" not in erg:
            return
        try:
            cache = erg["cache_index"]
            jetzt = time.strftime("%Y-%m-%d %H:%M:%S")
            zeilen = [dds_zeile(m, seite, cache, jetzt)
                      for m in erg["meldungen"]]
            self.q.put_nowait((cache, seite, bool(erg.get("letzte")), jetzt,
                               zeilen))
        except queue.Full:
            self.verworfen += 1
            if self.verworfen % 100 == 1:
                log("MariaDB: Warteschlange voll, %d DDS-Seite(n) verworfen"
                    % self.verworfen)
        except Exception as e:      # nie die MVB-Schleife anhalten
            log("MariaDB: DDS-Seite nicht vorgemerkt: %r" % e)

    def laufen(self):
        gestoert = False
        while True:
            job = self.q.get()
            versuche = 0
            while True:
                try:
                    self.schreiben(*job)
                    if gestoert:
                        log("MariaDB wieder erreichbar")
                        gestoert = False
                    break
                except Exception as e:
                    self.trennen()
                    versuche += 1
                    verbindung = isinstance(e, (
                        OSError, self.pymysql.err.OperationalError,
                        self.pymysql.err.InterfaceError))
                    if not gestoert:
                        log("MariaDB: %s - neuer Versuch alle %d s"
                            % (e, self.WARTEN))
                        gestoert = True
                    if not verbindung and versuche >= self.VERSUCHE:
                        log("MariaDB: DDS-Seite nach %d Versuchen verworfen: "
                            "%s" % (versuche, e))
                        break
                    time.sleep(self.WARTEN)

    def trennen(self):
        if self.db is not None:
            try:
                self.db.close()
            except Exception:
                pass
            self.db = None

    def schreiben(self, cache, seite, letzte, jetzt, zeilen):
        if self.db is None:
            self.db = db_verbinden(self.pymysql, self.sock)
        with self.db.cursor() as c:
            c.execute("SELECT cache_index FROM dds_stand WHERE id = 1 "
                      "FOR UPDATE")
            r = c.fetchone()
            # Anderer Cache_index: DIA1 hat neuere Meldungen oder Seite 1
            # wurde neu abgefragt - der alte Inhalt gilt nicht mehr
            neu = r is None or r[0] != cache
            if neu:
                c.execute("DELETE FROM dds_meldungen")
                c.execute("REPLACE INTO dds_stand (id, cache_index, "
                          "geaendert, aktualisiert, vollstaendig) "
                          "VALUES (1, %s, %s, %s, %s)",
                          (cache, jetzt, jetzt, letzte))
            else:
                c.execute("UPDATE dds_stand SET aktualisiert = %s, "
                          "vollstaendig = vollstaendig OR %s WHERE id = 1",
                          (jetzt, letzte))
            if zeilen:
                c.executemany(SQL_MELDUNG, zeilen)
        self.db.commit()
        log("MariaDB: %s, %d Meldungen, Cache_index %d%s"
            % ("Seite %d" % seite if seite else "von DIA1 aus", len(zeilen),
               cache, " - neu, alter Inhalt ersetzt" if neu else ""))
