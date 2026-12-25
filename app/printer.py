"""LAN connection to the Anycubic Kobra S1 (LAN mode, no cloud).

OWN IMPLEMENTATION based on the protocol facts read from the Home Assistant integrations
https://github.com/chrisfore/anycubic_ha_local and https://github.com/Nino6689/hass-anycubic.
No code was copied from them.

Tested on a Kobra S1 with ACE 2 Pro: login, MQTT status, ACE slots, camera, upload
and print start (in use since December 2026). Kobra S1 Max is accepted but untested.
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
import urllib.error
import urllib.parse
import urllib.request
import uuid

log = logging.getLogger("kobra-s1-print.printer")

PREFIX = "anycubic/anycubicCloud/v1"
INFO_PORT = 18910
CAMERA_PORT = 18088
ALLOWED_MODELS = {"20025", "20029"}  # Kobra S1, Kobra S1 Max
IDLE_STATES = ("free", "idle", "ready", "finished", "")  # same as app.js


def _disconnect(c):
    """Shut an MQTT client down cleanly: disconnect first, then loop_stop (order per paho docs)."""
    if not c:
        return
    try:
        c.disconnect()
        c.loop_stop()
    except Exception:  # disconnecting must never disturb the caller
        pass


class PrinterError(Exception):
    """Error with a stable code for the UI; message is the English fallback text."""

    def __init__(self, code: str, message: str, **params):
        super().__init__(message.format(**params) if params else message)
        self.code = code
        self.params = params

    def as_dict(self) -> dict:
        return {"code": self.code, "params": self.params, "message": str(self)}


def _http_json(method, url, data=None, timeout=15):
    req = urllib.request.Request(url, method=method, data=data, headers={"Content-Type": "application/json"} if data else {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _to_ip(url, ip):
    """Replace the host of a URL reported by the printer with the known IP (as in the reference integrations)."""
    parts = urllib.parse.urlsplit(url)
    netloc = ip + (f":{parts.port}" if parts.port else "")
    return urllib.parse.urlunsplit((parts.scheme or "http", netloc, parts.path, parts.query, ""))


def _aes_cbc_decrypt(text_b64: str, key: bytes, iv: bytes) -> bytes:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    d = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    raw = d.update(base64.b64decode(text_b64)) + d.finalize()
    u = padding.PKCS7(128).unpadder()
    return u.update(raw) + u.finalize()


SLOTS_PER_UNIT = 4
MAX_UNITS = 4


def flatten_ace(ace: dict) -> dict:
    """All ACE units flat (1.12.0): slot number = unit * 4 + slot, both from 0.

    The printer reports one element per unit in multi_color_box (id from 0, slots with index 0..3,
    loaded_slot). How the print start (ams_box_mapping.ams_index) counts the slots of a second unit
    has not been measured on the Kobra S1. ASSUMPTION after Rinkhals (apps/40-moonraker/mmu_ace.py:
    global_gate = unit_id * 4 + local_gate, sent as ams_index). Nothing changes for unit 0.
    """
    slots, units, loaded = [], [], None
    for b in (ace or {}).get("multi_color_box") or []:
        if not isinstance(b, dict):
            continue
        try:
            bid = max(0, int(b.get("id") or 0))
        except (TypeError, ValueError):
            bid = 0
        if bid >= MAX_UNITS or any(e["id"] == bid for e in units):
            continue
        units.append({"id": bid, "temp": b.get("temp"), "humidity": b.get("humidity"),
                      "drying_status": b.get("drying_status") or {}})
        for i, s in enumerate(b.get("slots") or []):
            if not isinstance(s, dict):
                continue
            try:
                local = int(s.get("index", i))
            except (TypeError, ValueError):
                local = i
            if not 0 <= local < SLOTS_PER_UNIT:
                continue
            s2 = dict(s)
            s2["index"], s2["unit"] = bid * SLOTS_PER_UNIT + local, bid
            slots.append(s2)
        ls = b.get("loaded_slot")
        if loaded is None and isinstance(ls, int) and not isinstance(ls, bool) and 0 <= ls < SLOTS_PER_UNIT:
            loaded = bid * SLOTS_PER_UNIT + ls
    units.sort(key=lambda e: e["id"])
    slots.sort(key=lambda s: s["index"])
    return {"slots": slots, "units": units, "loaded": loaded}


class Printer:
    def __init__(self, ip: str, name: str = ""):
        self.ip = ip.strip()
        self.name = name
        self._stopped = False
        self.info = {}
        self.access = {}
        self.reports = {}           # last report per type
        self.report_time = 0.0
        self.bed_clear = False      # reset after every start
        self._mqtt = None
        self._waiting = {}          # (type, action) -> event
        self._lock = threading.Lock()
        self.error = None           # {code, params, message} for the UI, or None
        self.on_report = None       # callback after info/multiColorBox reports (spool tracking)
        # Polling interval in seconds (1.11.0, settings page). The printer only sends on request
        # (measured 2026-12-23), so the interval decides how fresh the values are.
        self.poll_printing = 10
        self.poll_idle = 10
        self._started = False
        self._wake = threading.Event()   # IP or interval change ends the wait at once

    # --- Connection ---
    def device_info(self, timeout=15, ip=None):
        return _http_json("GET", f"http://{ip or self.ip}:{INFO_PORT}/info", timeout=timeout)

    def login(self, ip=None):
        """Return (info, access) without changing the state; connect() does that under the lock."""
        ip = ip or self.ip
        info = self.device_info(ip=ip)
        if str(info.get("ctrlType", "")).lower() == "cloud":
            raise PrinterError("cloud_mode", "Printer is in cloud mode; switch on LAN mode.")
        if str(info.get("modelId", "")) not in ALLOWED_MODELS:
            raise PrinterError("unknown_model", "Unknown model {model}.", model=str(info.get("modelId")))
        token = info["token"]
        ts = str(int(time.time() * 1000))
        nonce = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(6))
        did = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(32))
        sign = hashlib.md5((hashlib.md5(token[:16].encode()).hexdigest() + ts + nonce).encode()).hexdigest()
        url = _to_ip(info["ctrlInfoUrl"], ip)
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode({"ts": ts, "nonce": nonce, "sign": sign, "did": did})
        answer = _http_json("POST", url, b"{}")
        if answer.get("code") != 200:
            raise PrinterError("login_rejected", "Login rejected (code {code}).", code=str(answer.get("code")))
        data = answer["data"]
        key = token[16:32].encode()
        iv = data["token"][:16].encode().ljust(16, b"\0")
        plain = json.loads(_aes_cbc_decrypt(data["info"], key, iv).decode("utf-8"))
        return info, plain

    def connect(self, ip, info, access):
        """MQTT connection to exactly this IP; if the IP was changed meanwhile, it is dropped again."""
        import paho.mqtt.client as mqtt
        c = mqtt.Client(client_id="ks1p-" + secrets.token_hex(4))
        c.username_pw_set(access["username"], access["password"])
        c.tls_set(cert_reqs=ssl.CERT_NONE)
        c.tls_insecure_set(True)
        c.on_message = self._on_message
        c.on_connect = lambda cl, *_: cl.subscribe(f"{PREFIX}/printer/public/{info['modelId']}/{access['deviceId']}/#")
        c.connect(ip, urllib.parse.urlsplit(access["broker"]).port or 9883, keepalive=60)
        c.loop_start()
        with self._lock:
            if self.ip == ip and self._mqtt is None:
                self._mqtt, self.info, self.access = c, info, access
                return
        _disconnect(c)
        raise PrinterError("ip_changed", "The IP was changed during login.")

    def start(self):
        """Log in, connect and poll the state in a background thread."""
        if self._started:
            return
        self._started = True

        def loop():
            # While printing, the short interval only covers info, tempature and the ACE (loaded_slot for
            # spool tracking); fans and light at most every 10 s.
            last_full = 0.0
            while not self._stopped:
                printing = False
                try:
                    ip = self.ip
                    if ip:
                        if not self._mqtt:
                            info, access = self.login(ip)
                            self.connect(ip, info, access)
                            self.error = None
                        printing = self.is_printing()
                        full = not printing or time.time() - last_full >= 10
                        for typ in (("info", "tempature", "fan", "light") if full else ("info", "tempature")):
                            self.send(typ, "query")
                        self.send("multiColorBox", "getInfo")
                        if full:
                            last_full = time.time()
                except Exception as e:  # state for the UI, no secrets in the text
                    self.error = e.as_dict() if isinstance(e, PrinterError) else {
                        "code": "exception", "params": {"type": type(e).__name__}, "message": type(e).__name__}
                    with self._lock:
                        old, self._mqtt = self._mqtt, None
                    _disconnect(old)
                finally:
                    interval = self.poll_printing if printing else self.poll_idle
                    self._wake.wait(max(2, min(60, interval if isinstance(interval, (int, float)) else 10)) if self.ip else 2)
                    self._wake.clear()
        threading.Thread(target=loop, daemon=True).start()

    def shutdown(self):
        """Printer removed from the settings: disconnect, the polling thread runs out."""
        self._stopped = True
        self.set_ip("")

    def set_poll(self, printing_s, idle_s):
        self.poll_printing, self.poll_idle = int(printing_s), int(idle_s)
        self._wake.set()

    def set_ip(self, ip: str):
        """Different printer IP (settings page): drop the old connection, the loop reconnects."""
        with self._lock:
            old, self._mqtt = self._mqtt, None
            self.ip = (ip or "").strip()
            self.info, self.access, self.reports, self.report_time = {}, {}, {}, 0.0
            self.error = None
            self.bed_clear = False      # the confirmation was for the old printer
            self._waiting.clear()
        _disconnect(old)
        self._wake.set()

    def is_printing(self):
        """Same rule as the UI (app.js IDLE_STATES): everything except idle states counts as active."""
        with self._lock:
            i = (self.reports.get("info") or {}).get("data") or {}
        state = str((i.get("project") or {}).get("state") or i.get("state") or "").lower()
        return state not in IDLE_STATES

    # --- MQTT ---
    def _on_message(self, client, userdata, msg):
        if client is not self._mqtt:   # late message of a dropped connection (IP change)
            return
        try:
            d = json.loads(msg.payload.decode("utf-8"))
        except Exception:
            return
        typ = d.get("type") or msg.topic.rsplit("/", 2)[-2]
        # Acknowledgement of a write command to the ACE (setDry): not a state report, must not replace the last one
        ack = typ == "multiColorBox" and d.get("action") == "setDry"
        with self._lock:
            if not ack:
                self.reports[typ] = d
            self.report_time = time.time()
            ev = self._waiting.get((typ, d.get("action")))
        if ev:
            ev["data"] = d
            ev["event"].set()
        if typ in ("info", "multiColorBox") and not ack and self.on_report:
            try:
                self.on_report()
            except Exception as e:  # tracking must never disturb receiving
                log.warning("spool tracking: %s", type(e).__name__)

    def send(self, typ, action, data=None):
        if not self._mqtt:
            raise PrinterError("not_connected", "Not connected.")
        message = {"type": typ, "action": action, "timestamp": int(time.time() * 1000), "msgid": uuid.uuid4().hex, "data": data}
        topic = f"{PREFIX}/web/printer/{self.info['modelId']}/{self.access['deviceId']}/{typ}"
        self._mqtt.publish(topic, json.dumps(message))
        return message["msgid"]

    def _send_and_wait(self, typ, action, data, timeout=10):
        ev = {"event": threading.Event(), "data": None}
        with self._lock:
            self._waiting[(typ, action)] = ev
        try:
            self.send(typ, action, data)
            if not ev["event"].wait(timeout):
                raise PrinterError("no_reply", "No reply to {what} within {seconds} s.", what=f"{typ}/{action}", seconds=timeout)
            return ev["data"]
        finally:
            with self._lock:
                self._waiting.pop((typ, action), None)

    # --- State ---
    def state(self):
        with self._lock:
            b = dict(self.reports)
            age = time.time() - self.report_time if self.report_time else None
        p = (b.get("print") or {}).get("data") or {}
        i = (b.get("info") or {}).get("data") or {}
        t = (b.get("tempature") or {}).get("data") or {}
        ace = (b.get("multiColorBox") or {}).get("data") or {}
        # light (2.3.0): the answer to a query carries {lights:[{type:2,status,brightness}]}, the answer to a
        # control the bare object (anycubic_ha_local, research/PROTOCOL-VALIDATED.md, "Chamber light")
        ld = (b.get("light") or {}).get("data") or {}
        lo = (ld.get("lights") or [None])[0] if isinstance(ld.get("lights"), list) else (ld if "status" in ld else None)
        light = {"on": lo.get("status") == 1, "brightness": lo.get("brightness")} if isinstance(lo, dict) else None
        return {"light": light, "connected": bool(self._mqtt) and age is not None and age < 60, "error": self.error,
                "age_s": round(age, 1) if age is not None else None, "bed_clear": self.bed_clear,
                "print": p, "info": i, "temperature": t, "ace": ace, "ace_flat": flatten_ace(ace)}

    def is_idle(self):
        z = self.state()
        status = str((z["info"] or {}).get("state") or (z["print"] or {}).get("state") or "").lower()
        return z["connected"] and status in ("free", "idle", "ready", "")

    # --- Upload and print ---
    def upload(self, path: str, name: str):
        info = self.device_info()
        url = _to_ip(info["fileUploadurl"], self.ip)
        boundary = "----ks1p" + secrets.token_hex(12)
        size = os.path.getsize(path)
        head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"filename\"\r\n\r\n{name}\r\n"
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"gcode\"; filename=\"{name}\"\r\n"
                f"Content-Type: application/octet-stream\r\n\r\n").encode()
        foot = f"\r\n--{boundary}--\r\n".encode()
        with open(path, "rb") as f:
            body = head + f.read() + foot
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}", "X-File-Length": str(size)})
        try:
            with urllib.request.urlopen(req, timeout=900) as r:
                answer = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raise PrinterError("upload_rejected_http", "Upload rejected (HTTP {status}).", status=e.code)
        try:
            code = json.loads(answer).get("code")
        except Exception:
            code = None
        if code not in (None, 0, 200):
            raise PrinterError("upload_rejected", "Upload rejected (code {code}).", code=str(code))

    def print_file(self, gcode_path: str, name: str, ace_mapping: list[dict],
                   leveling: bool = False, vibration: bool = False, flow: bool = False, timelapse: bool = False):
        """Upload the file and start it. ace_mapping: [{paint_index, ams_index, paint_color, ams_color, material_type}]."""
        if not self.bed_clear:
            raise PrinterError("bed_not_confirmed", "Please confirm first that the print bed is clear.")
        if not self.is_idle():
            raise PrinterError("printer_not_ready", "Printer is not ready (not connected, report too old or busy).")
        with open(gcode_path, "rb") as f:
            md5 = hashlib.md5(f.read()).hexdigest()
        size = os.path.getsize(gcode_path)
        self.upload(gcode_path, name)
        ams = {"use_ams": bool(ace_mapping), "ams_box_mapping": ace_mapping or []}
        data = {"taskid": str(100_000_000 + secrets.randbelow(900_000_000)), "filename": name, "filepath": "/",
                "filetype": 1, "filesize": size, "md5": md5, "ams_settings": ams,
                "task_settings": {"auto_leveling": int(leveling), "vibration_compensation": int(vibration),
                                  "flow_calibration": int(flow),
                                  # timelapse status 1 (2.3.0): ASSUMPTION, only status 0 is captured on the device
                                  "timelapse": {"status": int(timelapse)}, "ai_settings": {"status": 0}}}
        if ace_mapping:
            data["project_type"] = 1
        self.bed_clear = False
        answer = self._send_and_wait("print", "start", data, timeout=10)
        code = (answer or {}).get("code") or ((answer or {}).get("data") or {}).get("code")
        if code not in (200, None):
            raise PrinterError("start_rejected", "The printer rejected the start (code {code}).", code=str(code))
        return answer

    def dry(self, temps: dict, minutes: int, restart: bool = False) -> str:
        """Switch on ACE drying (multiColorBox/setDry). A drying run in progress is left alone.
        Message format: captured on the device in chrisfore/anycubic_ha_local,
        research/PROTOCOL-VALIDATED.md (example target_temp 45, duration 240 = minutes).
        Drying during a print is explicitly possible there (issue #24).
        temps: ACE unit (id) -> target temperature in C; each unit its own value (2.2.0). One message
        per unit, because only the single-unit form is confirmed on the device.
        restart: also switch a unit that is already drying (manual start with new values).
        Returns "started" or "already_running"."""
        all_units = (self.state()["ace_flat"] or {}).get("units") or []
        if not all_units:
            raise PrinterError("no_ace", "No ACE reported.")
        target = [e for e in all_units if e["id"] in temps]
        if not target:
            raise PrinterError("ace_unit_missing", "The selected ACE unit does not report.")
        switched_on = False
        for box in target:
            if (box.get("drying_status") or {}).get("status") == 1 and not restart:
                continue
            temp = temps[box["id"]]
            data = {"multi_color_box": [{"id": int(box["id"]),
                                         "drying_status": {"status": 1, "target_temp": int(temp), "duration": int(minutes)}}]}
            answer = self._send_and_wait("multiColorBox", "setDry", data, timeout=10)
            code = (answer or {}).get("code")
            if code not in (200, None):
                raise PrinterError("drying_rejected", "ACE {unit} rejected drying (code {code}).", unit=box["id"] + 1, code=str(code))
            switched_on = True
        self.send("multiColorBox", "getInfo")  # fetch the state with drying_status fresh
        return "started" if switched_on else "already_running"

    def dry_stop(self, unit: int):
        """Switch off drying of one ACE unit: setDry with status 0. Format from chrisfore/anycubic_ha_local,
        research/PROTOCOL-VALIDATED.md, table "Control commands - VALIDATED" (ACE drying stop)."""
        units = (self.state()["ace_flat"] or {}).get("units") or []
        if not any(e["id"] == unit for e in units):
            raise PrinterError("ace_unit_missing", "The selected ACE unit does not report.")
        data = {"multi_color_box": [{"id": int(unit), "drying_status": {"status": 0}}]}
        answer = self._send_and_wait("multiColorBox", "setDry", data, timeout=10)
        code = (answer or {}).get("code")
        if code not in (200, None):
            raise PrinterError("drying_rejected", "ACE {unit} rejected drying (code {code}).", unit=unit + 1, code=str(code))
        self.send("multiColorBox", "getInfo")

    def command(self, action: str):
        if action not in ("pause", "resume", "stop"):
            raise PrinterError("unknown_command", "Unknown command.")
        self.send("print", action, {"taskid": "-1"})

    def light(self, on: bool):
        """Chamber light on/off: light/control {type:2, status, brightness} (anycubic_ha_local, validated)."""
        answer = self._send_and_wait("light", "control", {"type": 2, "status": int(on), "brightness": 100 if on else 0}, timeout=10)
        code = (answer or {}).get("code")
        if code not in (200, None):
            raise PrinterError("command_rejected", "The printer rejected the command (code {code}).", code=str(code))
        with self._lock:
            self.reports["light"] = answer

    def speed(self, mode: int):
        """Print speed during a print: print/update settings.print_speed_mode 1 silent, 2 standard, 3 sport
        (anycubic_ha_local, research/PROTOCOL-VALIDATED.md, "Set temps/fans/speed")."""
        if mode not in (1, 2, 3):
            raise PrinterError("unknown_command", "Unknown command.")
        self.send("print", "update", {"taskid": "-1", "settings": {"print_speed_mode": int(mode)}})
        self.send("info", "query")

    def camera_start(self):
        self.send("video", "startCapture")

    def camera_url(self):
        return f"http://{self.ip}:{CAMERA_PORT}/flv"
