"""LAN-Anbindung an den Anycubic Kobra S1 (LAN-Modus, ohne Cloud).

EIGENE UMSETZUNG nach den Protokollfakten, die aus den Home-Assistant-Integrationen
https://github.com/chrisfore/anycubic_ha_local und https://github.com/Nino6689/hass-anycubic
abgelesen wurden. Kein Code daraus uebernommen.

Geprueft am Kobra S1 mit ACE 2 Pro: Anmeldung, MQTT-Status, ACE-Faecher, Kamera, Hochladen
und Druckstart (im Betrieb seit Dezember 2026). Kobra S1 Max ist zugelassen, aber nicht getestet.
"""
import base64
import hashlib
import json
import logging
import os
import secrets
import ssl
import string
import threading
import time
import urllib.parse
import urllib.request
import uuid

log = logging.getLogger("drucker")

PRAEFIX = "anycubic/anycubicCloud/v1"
INFO_PORT = 18910
KAMERA_PORT = 18088
ERLAUBTE_MODELLE = {"20025", "20029"}  # Kobra S1, Kobra S1 Max
RUHE = ("free", "idle", "ready", "finished", "")  # wie app.js


def _trennen(c):
    """MQTT-Client sauber beenden: erst disconnect, dann loop_stop (Reihenfolge laut paho-Doku)."""
    if not c:
        return
    try:
        c.disconnect()
        c.loop_stop()
    except Exception:  # Trennen darf nie den Aufrufer stoeren
        pass


class DruckerFehler(Exception):
    pass


def _http_json(methode, url, daten=None, timeout=15):
    req = urllib.request.Request(url, method=methode, data=daten, headers={"Content-Type": "application/json"} if daten else {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _auf_ip(url, ip):
    """Host einer vom Drucker gemeldeten URL durch die bekannte IP ersetzen (wie in den Vorlagen)."""
    teile = urllib.parse.urlsplit(url)
    netloc = ip + (f":{teile.port}" if teile.port else "")
    return urllib.parse.urlunsplit((teile.scheme or "http", netloc, teile.path, teile.query, ""))


def _aes_cbc_entschluesseln(text_b64: str, key: bytes, iv: bytes) -> bytes:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    d = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    roh = d.update(base64.b64decode(text_b64)) + d.finalize()
    u = padding.PKCS7(128).unpadder()
    return u.update(roh) + u.finalize()


FAECHER_JE_EINHEIT = 4
MAX_EINHEITEN = 4


def ace_aufbereiten(ace: dict) -> dict:
    """Alle ACE-Einheiten flach (1.12.0): Fachnummer = Einheit * 4 + Fach, beide ab 0.

    Der Drucker meldet je Einheit ein Element in multi_color_box (id ab 0, slots mit index 0..3,
    loaded_slot). Wie der Druckstart (ams_box_mapping.ams_index) die Faecher einer zweiten Einheit
    zaehlt, ist am Kobra S1 nicht gemessen. ANNAHME nach Rinkhals (apps/40-moonraker/mmu_ace.py:
    global_gate = unit_id * 4 + local_gate, als ams_index gesendet). Fuer Einheit 0 aendert sich nichts.
    """
    faecher, einheiten, geladen = [], [], None
    for b in (ace or {}).get("multi_color_box") or []:
        if not isinstance(b, dict):
            continue
        try:
            bid = max(0, int(b.get("id") or 0))
        except (TypeError, ValueError):
            bid = 0
        if bid >= MAX_EINHEITEN or any(e["id"] == bid for e in einheiten):
            continue
        einheiten.append({"id": bid, "temp": b.get("temp"), "humidity": b.get("humidity"),
                          "drying_status": b.get("drying_status") or {}})
        for i, s in enumerate(b.get("slots") or []):
            if not isinstance(s, dict):
                continue
            try:
                lokal = int(s.get("index", i))
            except (TypeError, ValueError):
                lokal = i
            if not 0 <= lokal < FAECHER_JE_EINHEIT:
                continue
            s2 = dict(s)
            s2["index"], s2["einheit"] = bid * FAECHER_JE_EINHEIT + lokal, bid
            faecher.append(s2)
        ls = b.get("loaded_slot")
        if geladen is None and isinstance(ls, int) and not isinstance(ls, bool) and 0 <= ls < FAECHER_JE_EINHEIT:
            geladen = bid * FAECHER_JE_EINHEIT + ls
    einheiten.sort(key=lambda e: e["id"])
    faecher.sort(key=lambda s: s["index"])
    return {"faecher": faecher, "einheiten": einheiten, "geladen": geladen}


class Drucker:
    def __init__(self, ip: str, name: str = ""):
        self.ip = ip.strip()
        self.name = name
        self._ende = False
        self.info = {}
        self.zugang = {}
        self.berichte = {}          # letzter Bericht je Typ
        self.zeit_bericht = 0.0
        self.bett_frei = False      # wird nach jedem Start zurueckgesetzt
        self._mqtt = None
        self._antworten = {}        # msgid/aktion -> Ereignis
        self._lock = threading.Lock()
        self.fehler = ""
        self.bei_bericht = None     # Rueckruf nach info-/multiColorBox-Berichten (Spulenzaehlung)
        # Abfragetakt in Sekunden (1.11.0, Einstellungsseite). Der Drucker sendet nur auf Anfrage
        # (gemessen 2026-12-23), der Takt bestimmt also, wie aktuell die Werte sind.
        self.takt_druck = 10
        self.takt_leer = 10
        self._gestartet = False
        self._wecken = threading.Event()   # IP- oder Taktwechsel beendet das Warten sofort

    # --- Verbindung ---
    def geraete_info(self, timeout=15, ip=None):
        return _http_json("GET", f"http://{ip or self.ip}:{INFO_PORT}/info", timeout=timeout)

    def anmelden(self, ip=None):
        """Liefert (info, zugang), ohne den Zustand zu setzen; das tut erst verbinden() unter Lock."""
        ip = ip or self.ip
        info = self.geraete_info(ip=ip)
        if str(info.get("ctrlType", "")).lower() == "cloud":
            raise DruckerFehler("Drucker ist im Cloud-Modus, LAN-Modus einschalten.")
        if str(info.get("modelId", "")) not in ERLAUBTE_MODELLE:
            raise DruckerFehler(f"Unbekanntes Modell {info.get('modelId')!r}.")
        token = info["token"]
        ts = str(int(time.time() * 1000))
        nonce = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(6))
        did = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(32))
        sign = hashlib.md5((hashlib.md5(token[:16].encode()).hexdigest() + ts + nonce).encode()).hexdigest()
        url = _auf_ip(info["ctrlInfoUrl"], ip)
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode({"ts": ts, "nonce": nonce, "sign": sign, "did": did})
        antwort = _http_json("POST", url, b"{}")
        if antwort.get("code") != 200:
            raise DruckerFehler(f"Anmeldung abgelehnt (code {antwort.get('code')}).")
        daten = antwort["data"]
        key = token[16:32].encode()
        iv = daten["token"][:16].encode().ljust(16, b"\0")
        klar = json.loads(_aes_cbc_entschluesseln(daten["info"], key, iv).decode("utf-8"))
        return info, klar

    def verbinden(self, ip, info, zugang):
        """MQTT-Verbindung zu genau dieser IP; wurde die IP inzwischen umgestellt, wird sie gleich wieder getrennt."""
        import paho.mqtt.client as mqtt
        c = mqtt.Client(client_id="druck-" + secrets.token_hex(4))
        c.username_pw_set(zugang["username"], zugang["password"])
        c.tls_set(cert_reqs=ssl.CERT_NONE)
        c.tls_insecure_set(True)
        c.on_message = self._nachricht
        c.on_connect = lambda cl, *_: cl.subscribe(f"{PRAEFIX}/printer/public/{info['modelId']}/{zugang['deviceId']}/#")
        c.connect(ip, urllib.parse.urlsplit(zugang["broker"]).port or 9883, keepalive=60)
        c.loop_start()
        with self._lock:
            if self.ip == ip and self._mqtt is None:
                self._mqtt, self.info, self.zugang = c, info, zugang
                return
        _trennen(c)
        raise DruckerFehler("IP wurde während der Anmeldung umgestellt.")

    def start(self):
        """Anmelden, verbinden und in einem Hintergrund-Thread den Zustand abfragen."""
        if self._gestartet:
            return
        self._gestartet = True

        def schleife():
            # Waehrend eines Drucks im kurzen Takt nur info, tempature und das ACE (loaded_slot fuer die
            # Spulenzaehlung), Luefter und Licht hoechstens alle 10 s.
            letzte_voll = 0.0
            while not self._ende:
                druckt = False
                try:
                    ip = self.ip
                    if ip:
                        if not self._mqtt:
                            info, zugang = self.anmelden(ip)
                            self.verbinden(ip, info, zugang)
                            self.fehler = ""
                        druckt = self.druckt()
                        voll = not druckt or time.time() - letzte_voll >= 10
                        for typ in (("info", "tempature", "fan", "light") if voll else ("info", "tempature")):
                            self.senden(typ, "query")
                        self.senden("multiColorBox", "getInfo")
                        if voll:
                            letzte_voll = time.time()
                except Exception as e:  # Zustand fuer die Oberflaeche, keine Geheimnisse im Text
                    self.fehler = type(e).__name__ + (f": {e}" if isinstance(e, DruckerFehler) else "")
                    with self._lock:
                        alt, self._mqtt = self._mqtt, None
                    _trennen(alt)
                finally:
                    takt = self.takt_druck if druckt else self.takt_leer
                    self._wecken.wait(max(2, min(60, takt if isinstance(takt, (int, float)) else 10)) if self.ip else 2)
                    self._wecken.clear()
        threading.Thread(target=schleife, daemon=True).start()

    def beenden(self):
        """Drucker aus den Einstellungen entfernt: Verbindung trennen, Abfrage-Thread laeuft aus."""
        self._ende = True
        self.ip_setzen("")

    def takt_setzen(self, druck_s, leer_s):
        self.takt_druck, self.takt_leer = int(druck_s), int(leer_s)
        self._wecken.set()

    def ip_setzen(self, ip: str):
        """Andere Drucker-IP (Einstellungsseite): alte Verbindung trennen, die Schleife verbindet neu."""
        with self._lock:
            alt, self._mqtt = self._mqtt, None
            self.ip = (ip or "").strip()
            self.info, self.zugang, self.berichte, self.zeit_bericht = {}, {}, {}, 0.0
            self.fehler = ""
            self.bett_frei = False      # die Bestaetigung galt dem alten Drucker
            self._antworten.clear()
        _trennen(alt)
        self._wecken.set()

    def druckt(self):
        """Gleiche Regel wie die Oberflaeche (app.js RUHE): alles ausser Ruhezustaenden gilt als aktiv."""
        with self._lock:
            i = (self.berichte.get("info") or {}).get("data") or {}
        zustand = str((i.get("project") or {}).get("state") or i.get("state") or "").lower()
        return zustand not in RUHE

    # --- MQTT ---
    def _nachricht(self, client, userdata, msg):
        if client is not self._mqtt:   # spaete Nachricht einer getrennten Verbindung (IP-Wechsel)
            return
        try:
            d = json.loads(msg.payload.decode("utf-8"))
        except Exception:
            return
        typ = d.get("type") or msg.topic.rsplit("/", 2)[-2]
        # Quittung auf einen Schreibbefehl ans ACE (setDry): kein Zustandsbericht, darf den letzten nicht ersetzen
        quittung = typ == "multiColorBox" and d.get("action") == "setDry"
        with self._lock:
            if not quittung:
                self.berichte[typ] = d
            self.zeit_bericht = time.time()
            ev = self._antworten.get((typ, d.get("action")))
        if ev:
            ev["daten"] = d
            ev["ereignis"].set()
        if typ in ("info", "multiColorBox") and not quittung and self.bei_bericht:
            try:
                self.bei_bericht()
            except Exception as e:  # Zaehlung darf den Empfang nie stoeren
                log.warning("Spulenzaehlung: %s", type(e).__name__)

    def senden(self, typ, aktion, daten=None):
        if not self._mqtt:
            raise DruckerFehler("Nicht verbunden.")
        nachricht = {"type": typ, "action": aktion, "timestamp": int(time.time() * 1000), "msgid": uuid.uuid4().hex, "data": daten}
        thema = f"{PRAEFIX}/web/printer/{self.info['modelId']}/{self.zugang['deviceId']}/{typ}"
        self._mqtt.publish(thema, json.dumps(nachricht))
        return nachricht["msgid"]

    def _senden_und_warten(self, typ, aktion, daten, timeout=10):
        ev = {"ereignis": threading.Event(), "daten": None}
        with self._lock:
            self._antworten[(typ, aktion)] = ev
        try:
            self.senden(typ, aktion, daten)
            if not ev["ereignis"].wait(timeout):
                raise DruckerFehler(f"Keine Antwort auf {typ}/{aktion} in {timeout} s.")
            return ev["daten"]
        finally:
            with self._lock:
                self._antworten.pop((typ, aktion), None)

    # --- Zustand ---
    def zustand(self):
        with self._lock:
            b = dict(self.berichte)
            alter = time.time() - self.zeit_bericht if self.zeit_bericht else None
        p = (b.get("print") or {}).get("data") or {}
        i = (b.get("info") or {}).get("data") or {}
        t = (b.get("tempature") or {}).get("data") or {}
        ace = (b.get("multiColorBox") or {}).get("data") or {}
        return {"verbunden": bool(self._mqtt) and alter is not None and alter < 60, "fehler": self.fehler,
                "alter_s": round(alter, 1) if alter is not None else None, "bett_frei": self.bett_frei,
                "druck": p, "info": i, "temperatur": t, "ace": ace, "ace_flach": ace_aufbereiten(ace)}

    def ist_frei(self):
        z = self.zustand()
        status = str((z["info"] or {}).get("state") or (z["druck"] or {}).get("state") or "").lower()
        return z["verbunden"] and status in ("free", "idle", "ready", "")

    # --- Upload und Druck ---
    def hochladen(self, pfad: str, name: str):
        info = self.geraete_info()
        url = _auf_ip(info["fileUploadurl"], self.ip)
        grenze = "----druck" + secrets.token_hex(12)
        groesse = os.path.getsize(pfad)
        kopf = (f"--{grenze}\r\nContent-Disposition: form-data; name=\"filename\"\r\n\r\n{name}\r\n"
                f"--{grenze}\r\nContent-Disposition: form-data; name=\"gcode\"; filename=\"{name}\"\r\n"
                f"Content-Type: application/octet-stream\r\n\r\n").encode()
        fuss = f"\r\n--{grenze}--\r\n".encode()
        with open(pfad, "rb") as f:
            koerper = kopf + f.read() + fuss
        req = urllib.request.Request(url, data=koerper, method="POST", headers={
            "Content-Type": f"multipart/form-data; boundary={grenze}", "X-File-Length": str(groesse)})
        try:
            with urllib.request.urlopen(req, timeout=900) as r:
                antwort = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raise DruckerFehler(f"Upload abgelehnt (HTTP {e.code}).")
        try:
            code = json.loads(antwort).get("code")
        except Exception:
            code = None
        if code not in (None, 0, 200):
            raise DruckerFehler(f"Upload abgelehnt (code {code}).")

    def drucken(self, pfad_gcode: str, name: str, ace_zuordnung: list[dict],
                nivellieren: bool = False, vibration: bool = False, fluss: bool = False):
        """Datei hochladen und starten. ace_zuordnung: [{paint_index, ams_index, paint_color, ams_color, material_type}]."""
        if not self.bett_frei:
            raise DruckerFehler("Bitte zuerst bestaetigen, dass das Druckbett frei ist.")
        if not self.ist_frei():
            raise DruckerFehler("Drucker ist nicht bereit (nicht verbunden, Bericht zu alt oder beschaeftigt).")
        with open(pfad_gcode, "rb") as f:
            md5 = hashlib.md5(f.read()).hexdigest()
        groesse = os.path.getsize(pfad_gcode)
        self.hochladen(pfad_gcode, name)
        ams = {"use_ams": bool(ace_zuordnung), "ams_box_mapping": ace_zuordnung or []}
        daten = {"taskid": str(100_000_000 + secrets.randbelow(900_000_000)), "filename": name, "filepath": "/",
                 "filetype": 1, "filesize": groesse, "md5": md5, "ams_settings": ams,
                 "task_settings": {"auto_leveling": int(nivellieren), "vibration_compensation": int(vibration),
                                   "flow_calibration": int(fluss),
                                   "timelapse": {"status": 0}, "ai_settings": {"status": 0}}}
        if ace_zuordnung:
            daten["project_type"] = 1
        self.bett_frei = False
        antwort = self._senden_und_warten("print", "start", daten, timeout=10)
        code = (antwort or {}).get("code") or ((antwort or {}).get("data") or {}).get("code")
        if code not in (200, None):
            raise DruckerFehler(f"Drucker hat den Start abgelehnt (code {code}).")
        return antwort

    def trocknen(self, temp: int, minuten: int, einheiten=None) -> str:
        """ACE-Trocknung einschalten (multiColorBox/setDry). Laeuft schon eine, bleibt sie unberuehrt.
        Form der Nachricht: am Geraet mitgeschnitten in chrisfore/anycubic_ha_local,
        research/PROTOCOL-VALIDATED.md (Beispiel target_temp 45, duration 240 = Minuten).
        Trocknen waehrend eines Drucks ist dort ausdruecklich moeglich (Issue #24).
        einheiten: ACE-Einheiten (id), die der Druck nutzt; None = die erste (1.12.0). Je Einheit eine
        Nachricht, weil nur die Form mit einer Einheit am Geraet belegt ist."""
        alle = (self.zustand()["ace_flach"] or {}).get("einheiten") or []
        if not alle:
            raise DruckerFehler("Kein ACE gemeldet.")
        ziel = [e for e in alle if e["id"] in einheiten] if einheiten else alle[:1]
        if not ziel:
            raise DruckerFehler("Die gewählte ACE-Einheit meldet sich nicht.")
        eingeschaltet = False
        for box in ziel:
            if (box.get("drying_status") or {}).get("status") == 1:
                continue
            daten = {"multi_color_box": [{"id": int(box["id"]),
                                          "drying_status": {"status": 1, "target_temp": int(temp), "duration": int(minuten)}}]}
            antwort = self._senden_und_warten("multiColorBox", "setDry", daten, timeout=10)
            code = (antwort or {}).get("code")
            if code not in (200, None):
                raise DruckerFehler(f"ACE {box['id'] + 1} hat die Trocknung abgelehnt (code {code}).")
            eingeschaltet = True
        self.senden("multiColorBox", "getInfo")  # Zustand mit drying_status frisch holen
        return "eingeschaltet" if eingeschaltet else "laeuft bereits"

    def befehl(self, aktion: str):
        if aktion not in ("pause", "resume", "stop"):
            raise DruckerFehler("Unbekannter Befehl.")
        self.senden("print", aktion, {"taskid": "-1"})

    def kamera_start(self):
        self.senden("video", "startCapture")

    def kamera_url(self):
        return f"http://{self.ip}:{KAMERA_PORT}/flv"
