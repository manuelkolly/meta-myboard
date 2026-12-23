"""Steuerung ueber den Unix-Socket /run/idu2-mvb.sock (Oberflaechen,
Werkzeuge): je Anfrage und Antwort eine JSON-Zeile.

    {"befehl": "dds", "seite": N}  Seite N der DDS-Meldungen, schon
                                   geholte aus dem Zwischenspeicher
    {"befehl": "dds", "seite": 1, "neu": true}
                           Seite 1 neu von DIA1 (auch ohne "seite");
                           "anzahl" ueberschreibt --anzahl
    {"befehl": "letzte"}   letztes Ergebnis, ohne neue Abfrage
    {"befehl": "status"}   Rolle, Lebenszeichen, Frames, laufende Abfrage,
                           Prozessdaten-Zaehler
    {"befehl": "setzen", "signal": "IDU2-XScreenNum", "wert": 3}
                           Source-Signal setzen; mit "dauer": S als Puls,
                           danach wieder der vorige Wert
    {"befehl": "quellen"}  aktuelle Werte aller Source-Signale
    {"befehl": "softkeys"} Softkeys der Rolle in Gruppen, mit Zustand, und
                           ihre Rueckmeldungen (Port 290)
    {"befehl": "softkey", "signal": "IDU2-BTestSound"}
                           Softkey druecken: Puls von --softkey-dauer s;
                           nur Signale aus der Softkey-Liste. Vorher die
                           Bildnummer, die FLG2N zu dem Softkey erwartet -
                           war es eine andere, folgt der Puls nach
                           "verzoegerung" s (Antwort)

Jede Antwort hat "ok"; bei false steht der Grund in "fehler". Die Antwort
auf "dds" kann spaeter kommen (wenn DIA1 geantwortet hat) - der Dienst
haelt sich die Verbindung dafuer. Eine Anfrage darf hoechstens 64 KiB lang
sein (sonst Fehler und Trennen), hoechstens 8 Verbindungen gleichzeitig.

Wer sich verbinden darf: root (bzw. der Benutzer des Dienstes) und die
Mitglieder der Gruppe --socket-gruppe (Vorgabe idu2-mvb) - ueber den
Socket gehen Signale auf den Zugbus. Der Socket hat 0660 mit dieser
Gruppe; fehlt sie, 0600. Zusaetzlich prueft annehmen den Absender
(SO_PEERCRED), falls die Rechte der Datei umgangen werden (etwa mit
CAP_DAC_OVERRIDE).
"""

import grp
import json
import os
import pwd
import socket
import struct
import time

from .journal import log
from .softkeys import softkey_liste

# laengste Anfragezeile je Verbindung (ohne Zeilenende); was laenger
# wird, bekommt einen Fehler und die Verbindung wird getrennt
ZEILE_HOECHSTENS = 64 * 1024
# gleichzeitige Verbindungen; jede weitere wird gleich wieder geschlossen
CLIENTS_HOECHSTENS = 8
# struct ucred von SO_PEERCRED: pid_t, uid_t, gid_t
UCRED = "iII"


def ganzzahl(v, lo, hi):
    return isinstance(v, int) and lo <= v <= hi


def benutzer_gruppen(uid, gid):
    """Gruppen des Benutzers uid laut Gruppendatenbank (/etc/group), mit
    seiner Gruppe gid; leer, wenn es ihn dort nicht gibt."""
    try:
        return set(os.getgrouplist(pwd.getpwuid(uid).pw_name, gid))
    except (KeyError, OverflowError, OSError):
        return set()


def prozess_gruppen(pid):
    """Zusatzgruppen des laufenden Prozesses pid (/proc/PID/status, Zeile
    Groups) - auch die aus SupplementaryGroups= seines Units, die in
    /etc/group nicht stehen. Leer, wenn nicht lesbar."""
    try:
        with open("/proc/%d/status" % pid, encoding="ascii",
                  errors="replace") as f:
            for zeile in f:
                if zeile.startswith("Groups:"):
                    return {int(g) for g in zeile.split()[1:]}
    except (OSError, ValueError):
        pass
    return set()


class Steuerung:
    """Der Socket und seine Verbindungen; die Befehle greifen auf die Teile
    des Dienstes zu (dienst.Dienst). gruppe: deren Mitglieder duerfen sich
    verbinden (neben root); None oder fehlend: nur der Eigentuemer."""

    def __init__(self, pfad, dienst, gruppe=None):
        self.pfad = pfad
        self.dienst = dienst
        self.gruppe = gruppe
        self.gid = None             # Gruppe am Socket, None: nur Eigentuemer
        self.clients = {}           # socket -> Eingangspuffer
        try:
            os.unlink(pfad)
        except FileNotFoundError:
            pass
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        gebunden = False
        try:
            # zwischen bind und rechte_setzen gilt die umask (systemd:
            # 0022, also srwxr-xr-x) - verbinden kann sich nur der
            # Eigentuemer
            self.srv.bind(pfad)
            gebunden = True
            self.rechte_setzen()
            self.srv.listen(4)
            self.srv.setblocking(False)
        except BaseException:
            # nichts halb offen lassen (Dienst.starten raeumt den Rest auf)
            self.srv.close()
            if gebunden:
                try:
                    os.unlink(pfad)
                except OSError:
                    pass
            raise
        self.befehle = {
            "dds": self.befehl_dds,
            "letzte": self.befehl_letzte,
            "setzen": self.befehl_setzen,
            "quellen": self.befehl_quellen,
            "softkeys": self.befehl_softkeys,
            "softkey": self.befehl_softkey,
            "status": self.befehl_status,
        }

    # ---------------------------------------------------- Verbindungen

    def rechte_setzen(self):
        """Socket 0660 mit der Gruppe, sonst 0600 (nur der Eigentuemer,
        root) - nie fuer alle offen. Die Gruppe setzen darf der Dienst
        ohne CAP_CHOWN nur, wenn er selbst Mitglied ist (im Unit
        SupplementaryGroups=idu2-mvb)."""
        if self.gruppe:
            try:
                gid = grp.getgrnam(self.gruppe).gr_gid
            except KeyError:
                log("Steuersocket: Gruppe %s fehlt - verbinden darf sich "
                    "nur root" % self.gruppe)
            else:
                try:
                    os.chown(self.pfad, -1, gid)
                except OSError as e:
                    log("Steuersocket: Gruppe %s nicht gesetzt (%s) - "
                        "verbinden darf sich nur root"
                        % (self.gruppe, os.strerror(e.errno)))
                else:
                    os.chmod(self.pfad, 0o660)
                    self.gid = gid
                    return
        os.chmod(self.pfad, 0o600)

    def zugelassen(self, cl):
        """Darf der Prozess am anderen Ende von cl Befehle schicken? Ohne
        SO_PEERCRED (kein Linux) gelten allein die Rechte der Datei; ist
        der Absender nicht festzustellen, nein."""
        if not hasattr(socket, "SO_PEERCRED"):
            return True
        try:
            pid, uid, gid = struct.unpack(UCRED, cl.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED,
                struct.calcsize(UCRED)))
        except (OSError, struct.error) as e:
            log("Steuerung: Absender nicht festzustellen (%r) - "
                "abgewiesen" % e)
            return False
        if self.berechtigt(pid, uid, gid):
            return True
        log("Steuerung: Verbindung von PID %d (UID %d, GID %d) abgewiesen "
            "- weder root noch in Gruppe %s" % (pid, uid, gid, self.gruppe))
        return False

    def berechtigt(self, pid, uid, gid):
        """root, der Benutzer des Dienstes, Mitglieder der Socket-Gruppe:
        als Gruppe des Prozesses, laut /etc/group oder als Zusatzgruppe
        des laufenden Prozesses (SupplementaryGroups= seines Units)."""
        if uid in (0, os.geteuid()):
            return True
        if self.gid is None:
            return False
        return (gid == self.gid or self.gid in benutzer_gruppen(uid, gid)
                or self.gid in prozess_gruppen(pid))

    def sockets(self):
        """Alles, worauf die Hauptschleife mit select() wartet."""
        return [self.srv] + list(self.clients)

    def bearbeiten(self, bereit):
        """Lesbare Sockets aus select(): neue Verbindungen annehmen,
        vollstaendige Zeilen als Anfragen ausfuehren. Andere Eintraege in
        bereit (nicht von hier) bleiben unbeachtet."""
        for s in bereit:
            if s is self.srv:
                self.annehmen()
            elif s in self.clients:
                self.lesen(s)

    def annehmen(self):
        try:
            cl, _ = self.srv.accept()
        except OSError:
            return
        if len(self.clients) >= CLIENTS_HOECHSTENS:
            # schon genug Verbindungen: diese gleich wieder schliessen
            cl.close()
            return
        if not self.zugelassen(cl):
            try:
                cl.sendall(b'{"ok": false, "fehler": "nicht berechtigt"}\n')
            except OSError:
                pass
            cl.close()
            return
        try:
            cl.setblocking(False)
        except OSError:
            cl.close()
            return
        self.clients[cl] = b""

    def lesen(self, cl):
        try:
            data = cl.recv(4096)
        except OSError:
            data = b""
        if not data:
            self.trennen(cl)
            return
        self.clients[cl] += data
        while cl in self.clients and b"\n" in self.clients[cl]:
            zeile, self.clients[cl] = self.clients[cl].split(b"\n", 1)
            if len(zeile) > ZEILE_HOECHSTENS:
                self.zu_lang(cl)
                return
            if zeile.strip():
                self.anfrage(cl, zeile.decode("utf-8", errors="replace"))
        # Rest ohne Zeilenende: nicht unbegrenzt sammeln
        if cl in self.clients and len(self.clients[cl]) > ZEILE_HOECHSTENS:
            self.zu_lang(cl)

    def zu_lang(self, cl):
        """Anfrage laenger als ZEILE_HOECHSTENS: Fehler, dann trennen."""
        self.fehler(cl, "Anfrage zu lang (hoechstens %d Byte)"
                    % ZEILE_HOECHSTENS)
        if cl in self.clients:
            self.trennen(cl)

    def trennen(self, cl):
        self.clients.pop(cl, None)
        cl.close()

    def senden(self, cl, obj):
        """Antwort an cl, wenn die Verbindung noch besteht (cl None: an
        niemanden, z. B. Ergebnis eines Anrufs von DIA1)."""
        if cl is None or cl not in self.clients:
            return
        try:
            cl.sendall(json.dumps(obj, ensure_ascii=False).encode("utf-8")
                       + b"\n")
        except OSError:
            self.trennen(cl)

    def fehler(self, cl, grund):
        self.senden(cl, {"ok": False, "fehler": grund})

    def schliessen(self):
        for cl in list(self.clients):
            cl.close()
        self.srv.close()
        try:
            os.unlink(self.pfad)
        except OSError:
            pass

    # ---------------------------------------------------------- Befehle

    def anfrage(self, cl, zeile):
        try:
            req = json.loads(zeile)
        except (ValueError, RecursionError):
            # RecursionError: zu tief verschachteltes JSON
            self.fehler(cl, "keine gueltige JSON-Anfrage")
            return
        if not isinstance(req, dict):           # etwa [1] oder 5
            self.fehler(cl, "keine gueltige JSON-Anfrage")
            return
        befehl = req.get("befehl")
        # nur Texte: eine Liste oder ein Objekt als Schluessel wuerde
        # befehle.get mit TypeError abbrechen
        ausfuehren = (self.befehle.get(befehl) if isinstance(befehl, str)
                      else None)
        if ausfuehren is None:
            self.fehler(cl, "unbekannter Befehl")
            return
        try:
            ausfuehren(cl, req)
        except Exception as e:      # eine Anfrage haelt den Dienst nie an
            log("Steuerung: Befehl %r fehlgeschlagen: %r" % (befehl, e))
            self.fehler(cl, "interner Fehler")

    def befehl_dds(self, cl, req):
        d = self.dienst
        if d.dia.pending:
            self.fehler(cl, "Abfrage laeuft bereits")
            return
        anzahl = req.get("anzahl", d.o["anzahl"])
        seite = req.get("seite", 1)
        # ohne Seitenangabe wie frueher: Seite 1 neu von DIA1
        neu = bool(req.get("neu", "seite" not in req))
        if not (ganzzahl(anzahl, 1, 255) and ganzzahl(seite, 1, 999)):
            self.fehler(cl, "anzahl 1..255, seite 1..999")
            return
        try:
            grund, erg = d.dia.seite_abrufen(cl, seite, anzahl, neu)
            # Antworten von DIA1 im Takt der Abfrage abholen, nicht erst
            # zum naechsten 64-ms-Termin
            d.md_naechste = min(d.md_naechste,
                                time.time() + d.o["md_takt_dds"])
            if grund:
                self.fehler(cl, grund)
            elif erg:
                self.senden(cl, erg)
        except OSError as e:
            d.dia.pending = None
            self.fehler(cl, "Senden fehlgeschlagen: %s" % os.strerror(e.errno))

    def befehl_letzte(self, cl, req):
        self.senden(cl, self.dienst.dia.letzte
                    or {"ok": False, "fehler": "noch keine DDS-Daten"})

    def befehl_setzen(self, cl, req):
        dauer = req.get("dauer")
        if dauer is not None and not (isinstance(dauer, (int, float))
                                      and 0 < dauer <= 3600):
            self.fehler(cl, "dauer 0..3600 s")
            return
        grund = self.dienst.quellen.setzen(str(req.get("signal")),
                                           req.get("wert"), dauer)
        if grund:
            self.fehler(cl, grund)
        else:
            self.senden(cl, {"ok": True})

    def befehl_quellen(self, cl, req):
        d = self.dienst
        self.senden(cl, {"ok": True, "rolle": d.rolle,
                         "signale": d.quellen.werte()})

    def befehl_softkeys(self, cl, req):
        d = self.dienst
        gruppen, rueck = softkey_liste(d.quellen, d.pd, d.rolle)
        self.senden(cl, {"ok": True, "rolle": d.rolle,
                         "dauer": d.o["softkey_dauer"], "gruppen": gruppen,
                         "rueckmeldungen": rueck})

    def befehl_softkey(self, cl, req):
        d = self.dienst
        dauer = d.o["softkey_dauer"]
        # nur Softkeys der Liste - die Oberflaeche setzt keine beliebigen
        # Signale
        name = str(req.get("signal"))
        gruppen, _ = softkey_liste(d.quellen, d.pd, d.rolle)
        if not any(t["signal"] == name for g in gruppen for t in g["tasten"]):
            self.fehler(cl, "kein Softkey der Rolle %s: %s" % (d.rolle, name))
            return
        bild_vorher = d.quellen.bild() if d.quellen.bild_signal else None
        grund, warten = d.quellen.mit_bild(name, 1, dauer)
        if grund:
            self.fehler(cl, grund)
            return
        bild = d.quellen.bild_fuer(name)
        log("Softkey %s (%g s)%s" % (
            name, dauer,
            "" if bild is None else
            ", Bildnummer %d%s" % (bild, "" if bild == bild_vorher else
                                   " gesetzt")
            + (", Puls in %.0f ms" % (warten * 1000) if warten else "")))
        self.senden(cl, {"ok": True, "dauer": dauer, "bild": bild,
                         "verzoegerung": round(warten, 3)})

    def befehl_status(self, cl, req):
        d = self.dienst
        pd, pd_db, von_db = d.pd, d.pd_db, d.von_db
        self.senden(cl, {
            "ok": True, "rolle": d.rolle, "adresse": d.adresse,
            "lebenszeichen": d.lebenszeichen,
            "abfrage_laeuft": bool(d.dia.pending),
            "frames_empfangen": d.dia.rx,
            "frames_andere_geraete": d.dia.fremd,
            "md_abholungen": d.md_abholungen,
            "pd_ports": len(pd.faellig) if pd else 0,
            "pd_lesungen": pd.lesungen if pd else 0,
            "pd_geschrieben": pd_db.geschrieben if pd_db else 0,
            "pd_zusammengefasst": pd_db.zusammengefasst if pd_db else 0,
            "pd_nicht_geschrieben": pd_db.verworfen if pd_db else 0,
            "app_abfragen": von_db.abfragen if von_db else 0,
            "app_werte": von_db.gemeldet if von_db else 0})
