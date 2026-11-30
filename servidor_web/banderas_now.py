"""Local API and serial bridge for acknowledgements and flags over ESP-NOW."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import deque
from pathlib import Path

FLAG = re.compile(r"[A-Za-z0-9_-]{1,24}\Z")
MAC = re.compile(r"[0-9A-F]{12}\Z")
EVENTS = ("inicio", "listo", "depositado", "fin", "error")


class StationFlags:
    def __init__(self, path, link_id, send_line):
        self.path = Path(path)
        self.link_id, self.send_line = link_id, send_line
        self.lock = threading.RLock()
        self.cfg = {"channel": 6, "peers": [], "before": [], "after": []}
        if self.path.exists():
            self.cfg = self.validate(json.loads(self.path.read_text(encoding="utf-8")))
        self.events = deque(maxlen=32)
        self.received = {}
        self.outbox = deque()
        self.pending = {}
        self.local = ""
        self.ready = set()
        self.connection = None
        self.attempt = 0.
        self.error = ""
        self.version = 0
        self.closed = threading.Event()
        threading.Thread(target=self.run, daemon=True).start()

    @staticmethod
    def validate(data):
        channel = data["channel"]
        if type(channel) is not int or not 1 <= channel <= 13:
            raise ValueError("El canal debe ser un entero entre 1 y 13.")
        if not isinstance(data["peers"], list) or len(data["peers"]) > 12:
            raise ValueError("Se admiten hasta 12 ESP32.")
        peers, macs = [], set()
        for p in data["peers"]:
            mac = p["mac"].replace(":", "").replace("-", "").upper()
            if not MAC.fullmatch(mac) or mac == "000000000000" or int(mac[:2], 16) & 1 or mac in macs:
                raise ValueError("Cada ESP requiere una MAC unicast distinta.")
            out = list(dict.fromkeys(p.get("out", [])))
            if any(f not in EVENTS for f in out):
                raise ValueError("Salida automática desconocida.")
            peers.append({"mac": mac, "out": out})
            macs.add(mac)
        result = {"channel": channel, "peers": peers}
        for stage in ("before", "after"):
            gates = []
            for g in data.get(stage, []):
                mac = g["mac"].replace(":", "").replace("-", "").upper()
                flag = g["flag"]
                if mac not in macs or not FLAG.fullmatch(flag) or flag == "error":
                    raise ValueError("Cada validación requiere una MAC registrada y una bandera válida.")
                if [mac, flag] not in gates:
                    gates.append([mac, flag])
            result[stage] = [{"mac": m, "flag": f} for m,f in gates]
        both = [(g["mac"],g["flag"]) for stage in ("before","after") for g in result[stage]]
        if len(set(both)) != len(both):
            raise ValueError("Usa una bandera distinta para cada fase de una misma estación.")
        return result

    def configure(self, d):
        cfg = self.validate(d)
        with self.lock:
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(cfg, indent=2),encoding="utf-8")
            os.replace(temp,self.path)
            self.cfg = cfg
            self.version += 1
            self.connection = None
            self.attempt = 0
            self.local = ""
            self.ready.clear()
            self.outbox.clear()
            self.pending.clear()
            self.received.clear()

    def state(self):
        with self.lock:
            return dict(config=self.cfg, local=self.local, peers=sorted(self.ready),
                        events=list(self.events), error=self.error, flags=EVENTS)

    def gate_snapshot(self):
        with self.lock:
            return self.version, time.monotonic()

    def enabled(self, stage):
        with self.lock:
            return bool(self.cfg[stage])

    def gate(self, snapshot, stage):
        with self.lock:
            version, since = snapshot
            if version != self.version:
                return False
            gates = self.cfg[stage]
            return all(g["mac"] in self.ready and self.received.get((g["mac"], g["flag"]), 0) >= since
                       for g in gates)

    def remote_error(self, snapshot):
        with self.lock:
            version, since = snapshot
            return version != self.version or any(
                flag == "error" and t >= since for (_,flag),t in self.received.items())

    def enqueue(self, mac, flag):
        with self.lock:
            if mac not in {p["mac"] for p in self.cfg["peers"]} or not FLAG.fullmatch(flag):
                raise ValueError("Selecciona un ESP registrado y una bandera de hasta 24 caracteres.")
            if len(self.outbox) >= 48:
                raise ValueError("Cola ESP-NOW llena.")
            self.outbox.append((mac,flag,time.monotonic()))

    def emit(self, flag):
        with self.lock:
            for p in self.cfg["peers"]:
                if flag in p["out"]:
                    try:
                        self.enqueue(p["mac"], flag)
                    except ValueError as exc:
                        self.error = str(exc)

    def consume(self, line):
        parts = line.split()
        if not parts or parts[0] != "NOW":
            return False
        with self.lock:
            if len(parts)==4:
                _, event, mac, flag = parts
                if event == "READY":
                    if MAC.fullmatch(mac) and flag == str(self.cfg["channel"]):
                        self.local = mac
                        self.error = ""
                elif mac in {p["mac"] for p in self.cfg["peers"]} and FLAG.fullmatch(flag):
                    if event == "PEER":
                        self.ready.add(mac)
                    elif event in ("ACK","FAIL","BUSY"):
                        if self.pending.get(mac, (None,))[0] == flag:
                            self.pending.pop(mac,None)
                        self.events.append(dict(event=event,mac=mac,flag=flag))
                    elif event == "RX":
                        now = time.monotonic()
                        self.received = {p:t for p,t in self.received.items() if now-t < 600}
                        if len(self.received) >= 256:
                            self.received.pop(next(iter(self.received)))
                        self.received[(mac,flag)] = now
                        self.events.append(dict(event=event,mac=mac,flag=flag))
            elif len(parts)>=3 and parts[1]=="ERR":
                self.error = "Firmware ESP-NOW: " + " ".join(parts[2:])
        return True

    def run(self):
        while not self.closed.is_set():
            try:
                current = self.link_id()
                now = time.monotonic()
                commands = []
                with self.lock:
                    if current != self.connection:
                        self.connection = current
                        self.local = ""
                        self.ready.clear()
                        self.pending.clear()
                        self.attempt = 0
                    if current is not None:
                        if not self.local and now-self.attempt > 2:
                            self.attempt = now
                            self.error = "Esperando firmware ESP-NOW."
                            commands = [f"NOW START {self.cfg['channel']}"]
                        elif self.local:
                            for mac,(flag,t) in list(self.pending.items()):
                                if now-t > 2:
                                    self.pending.pop(mac)
                                    self.events.append(dict(event="TIMEOUT",mac=mac,flag=flag))
                            if now-self.attempt > 2:
                                self.attempt = now
                                commands = ["NOW ADD "+p["mac"] for p in self.cfg["peers"] if p["mac"] not in self.ready]
                            for _ in range(len(self.outbox)):
                                mac,flag,t = self.outbox.popleft()
                                if now-t > 4:
                                    self.events.append(dict(event="TIMEOUT",mac=mac,flag=flag))
                                elif mac in self.ready and mac not in self.pending:
                                    commands.append(f"NOW SEND {mac} {flag}")
                                    self.pending[mac] = flag,now
                                else:
                                    self.outbox.append((mac,flag,t))
                for command in commands:
                    self.send_line(command)
            except Exception as exc:
                with self.lock:
                    self.error = str(exc)
            self.closed.wait(.12)
