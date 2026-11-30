"""Ciclo de transferencia y protocolo de banderas para ESP en la red local."""
import copy
import hmac
import math
import colorsys
import random
import re
import secrets
import threading
import time
from collections import deque
from statistics import median

from flask import Response, g, jsonify, request

from vision import misma_camara

NAME = re.compile(r"[a-zA-Z0-9_-]{1,40}\Z")
OUT = ("inicio", "movil_listo", "depositado", "banda_inicio", "fin", "error")


def name(s):
    if not isinstance(s, str) or not NAME.fullmatch(s):
        raise ValueError("Usa nombres de 1 a 40 caracteres: letras, números, _ o -.")
    return s


def cube_key(label, existing=()):
    """Nombre canónico del cubo: 'rojo-5cm', 'Rojo 5' y 'ROJO_5' son el mismo. Reusa el que ya exista."""
    canon = re.sub(r"[\s_-]+", "_", str(label).strip()).upper()
    canon = re.sub(r"(\d)(?:_)?CM$", r"\1", canon)
    for key in existing:
        if re.sub(r"[\s_-]+", "_", key.upper()) == canon:
            return key
    return name(canon)


def number(v, low, high):
    if type(v) not in (float, int) or not low <= v <= high:
        raise ValueError(f"Valor fuera del intervalo {low} a {high}.")
    return v


def vector(v, n, low, high):
    if not isinstance(v, list) or len(v) != n:
        raise ValueError(f"Se necesitan {n} valores.")
    return [number(x, low, high) for x in v]


def weights(p, points):
    (ax, ay), (bx, by), (cx, cy) = points
    det = (bx - ax)*(cy - ay) - (by - ay)*(cx - ax)
    if abs(det) < 0.0001:
        raise ValueError("Los tres puntos de cámara deben formar un triángulo amplio.")
    u = ((p[0] - ax)*(cy - ay) - (p[1] - ay)*(cx - ax))/det
    v = ((bx - ax)*(p[1] - ay) - (by - ay)*(p[0] - ax))/det
    return [1 - u - v, u, v]


def interpolate(values, w):
    return [sum(k*x for k, x in zip(w, column)) for column in zip(*values)]


class Cell:
    def __init__(self, app, link, player, vision, path, load, save):
        self.link, self.player, self.vision = link, player, vision
        self.lock = threading.RLock()
        self.config = load(path, {})
        self.path, self.save = path, save
        self.boot = secrets.token_hex(8)
        self.serial = 0
        self.events = deque(maxlen=256)
        self.inbox = set()
        self.seen = {}
        self.cycle = ""
        self.phase = "reposo"
        self.detail = ""
        self.measured = None
        self.sim_angles = None
        self.sim_layout = None
        self.vision_hint = ""
        self.test_until = 0.
        self.sim_progress = 0.
        self.sim_piece = "origen"
        self.active = False
        self.simulate = True
        self.cancelled = threading.Event()
        self.lease = 0
        self.now = None
        initial = self.config.get("zones", self.config)
        if initial.get("roi") or initial.get("end_zone"):
            self.vision.cell_zones(initial.get("roi"), initial.get("dock"), initial.get("end_zone"), self.config.get("profiles", {}))
        self.speed = 25
        self.speed_arm = 25

        app.add_url_rule("/api/celda", view_func=self.panel, methods=["GET", "POST"])
        app.add_url_rule("/api/celda/banderas/<peer>", view_func=self.flags, methods=["POST"])
        app.add_url_rule("/api/celda/aruco/<int:marker>", view_func=self.marker)
        app.before_request(self.manual_guard)
        app.teardown_request(self.release_manual)

    def marker(self, marker):
        png = self.vision.cell_marker(marker)
        if png is None:
            return jsonify(ok=False, error="Marcador no disponible. Usa un ID de 0 a 49 y OpenCV con ArUco."), 404
        return Response(png, mimetype="image/png", headers={
            "Content-Disposition": f'inline; filename="aruco-4x4-{marker}.png"'})

    def manual_guard(self):
        paths = ("/api/mover", "/api/home", "/api/velocidad", "/api/calibracion",
                 "/api/limite", "/api/fabrica", "/api/banda", "/api/vision",
                 "/api/secuencias", "/api/poses", "/api/stop")
        if request.method not in ("POST", "PUT", "DELETE"):
            return
        if any(request.path == p or request.path.startswith(p + "/") for p in paths):
            self.lock.acquire()
            g.cell_manual_lock = True
            if request.path == "/api/stop":
                self.abort()
            elif self.active:
                return jsonify(ok=False, error="Detén el ciclo automático antes de usar este control."), 409

    def release_manual(self, _error):
        if g.pop("cell_manual_lock", False):
            self.lock.release()

    def abort(self):
        with self.lock:
            if self.active:
                self.cancelled.set()
                if not self.simulate:
                    self.link.stop()

    def validated_peers(self, rows):
        peers = {}
        for peer in rows:
            pid = name(peer["id"])
            if pid in peers or len(peers) >= 32:
                raise ValueError("Se permiten hasta 32 ESP con nombres únicos.")
            incoming = list(dict.fromkeys(name(x) for x in peer["in"]))
            outgoing = list(dict.fromkeys(name(x) for x in peer["out"]))
            if len(incoming) > 32 or any(x not in OUT for x in outgoing):
                raise ValueError("Revisa las banderas de entrada y salida.")
            previous = self.config.get("peers", {}).get(pid, {})
            peers[pid] = {"in": incoming, "out": outgoing,
                          "token": previous.get("token") or secrets.token_urlsafe(24)}

        return peers

    def normalized(self, d):
        peers = self.validated_peers(d["peers"])

        def gate(g):
            pid, flag = name(g["peer"]), name(g["flag"])
            if flag not in peers.get(pid, {}).get("in", []) or flag == "error":
                raise ValueError("Cada validación necesita una entrada autorizada en su ESP.")
            return {"peer": pid, "flag": flag}

        points = []
        for point in d["points"]:
            points.append({"uv": vector(point["uv"], 2, 0, 1),
                           "xy": vector(point["xy"], 2, -200, 200),
                           "up": vector(point["up"], 6, 0, 180),
                           "down": vector(point["down"], 6, 0, 180)})
        if len(points) != 3:
            raise ValueError("Enseña los tres puntos de toma.")
        weights(points[0]["uv"], [p["uv"] for p in points])
        weights(points[0]["xy"], [p["xy"] for p in points])
        before, after = [gate(g) for g in d["before"]], [gate(g) for g in d["after"]]
        end = None if d.get("end") is None else gate(d["end"])
        keys = [(g["peer"], g["flag"]) for g in before + after + ([end] if end else [])]
        if len(set(keys)) != len(keys):
            raise ValueError("Cada validación debe usar una pareja ESP/bandera distinta.")
        dock, roi = vector(d["dock"], 4, 0, 1), vector(d["roi"], 4, 0, 1)
        if dock[0] >= dock[2] or dock[1] >= dock[3] or roi[0] >= roi[2] or roi[1] >= roi[3]:
            raise ValueError("Marca dos esquinas distintas para cada zona.")
        for p in points:
            if not (roi[0] <= p["uv"][0] <= roi[2] and roi[1] <= p["uv"][1] <= roi[3]):
                raise ValueError("Los tres puntos deben quedar dentro de la zona del cubo.")
        camera = d["camera"]
        if (not isinstance(camera, list) or len(camera) != 3
                or (camera[0] not in ("sintetica", "telefono") and type(camera[0]) is not int)
                or not isinstance(camera[1], str) or not isinstance(camera[2], list)
                or len(camera[2]) != 2 or any(type(x) is not int or x <= 0 for x in camera[2])):
            raise ValueError("Enciende la cámara y vuelve a enseñar los puntos.")
        if d.get("zoneCamera") is not None and not misma_camara(d["zoneCamera"], camera):
            raise ValueError("Las zonas y los puntos usan cámaras distintas. Reinicia y enseña los puntos.")
        return dict(peers=peers, points=points, before=before, after=after, end=end, dock=dock, roi=roi,
                    camera=camera, marker=int(number(d["marker"], 0, 49)),
                    arm=int(number(d["arm"], 10, 100)), belt=int(number(d["belt"], 1, 100)),
                    timeout=number(d["timeout"], 2, 120), belt_timeout=number(d["belt_timeout"], 1, 60),
                    grip=number(d["grip"], 0, 180), release=number(d["release"], 0, 180),
                    transfer=[vector(d[k], 6, 0, 180) for k in ("entry", "drop", "exit")])

    def status(self):
        return dict(ok=True, active=self.active, phase=self.phase, detail=self.detail,
                    cycle=self.cycle, simulation=self.simulate, measured=self.measured,
                    sim_angles=self.sim_angles, sim_progress=self.sim_progress, sim_piece=self.sim_piece,
                    sim_layout=self.sim_layout, sim_cube=self.sim_cube, loop=self.loop, limit=self.limit, count=self.count, vision_hint=self.vision_hint,
                    seen={k: round(time.monotonic() - v, 1) for k, v in self.seen.items()},
                    events=list(self.events)[-12:])

    def panel(self):
        with self.lock:
            if request.method == "GET":
                camera = self.vision.cell_camera()
                belt_state=self.link.estado()
                zones = self.config.get("zones", self.config)
                observation = self.vision.cell_sample()
                marker = (observation and misma_camara(zones.get("camera"), camera)
                          and zones.get("marker") in observation["markers"])
                return jsonify(**self.status(), live=self.live(), config=self.config, camera=camera,
                               dock_status={"calibrated":bool(zones.get("dock")), "marker": bool(marker),
                                            "cube":bool(observation and observation["cube"]),
                                            "end":bool(observation and observation.get("end_colors")),
                                            "fresh":bool(observation)},
                               belt_diag={"pwm":belt_state["banda"]["pct"],"requested":belt_state["banda"]["objetivo"],
                                          "available":belt_state["banda"]["disponible"],"real":belt_state["esp32"],
                                          "testing":time.monotonic()<self.test_until},
                               crop_ready=bool(zones.get("end_zone")),
                               profile_diag=observation.get("profiles",{}) if observation else {},
                               sensor=self.link.fin_banda,
                               angles=self.link.estado()["act"], outgoing=OUT)
            d = request.get_json(silent=True)
            if not isinstance(d, dict):
                return jsonify(ok=False, error="Se esperaba un objeto JSON."), 400
            try:
                action = d.get("action")
                if action == "stop":
                    self.abort()
                elif action in ("live", "speeds"):
                    if not self.active or self.cancelled.is_set() or d.get("cycle") != self.cycle:
                        raise ValueError("El ciclo ya no está activo.")
                    self.lease = time.monotonic() + 3
                    if action == "speeds":
                        self.speed, self.speed_arm = int(number(d["belt"], 1, 100)), int(number(d["arm"], 10, 100))
                        if not self.simulate:
                            self.link.velocidad(self.speed_arm)
                elif action == "virtual_cube":
                    if self.active:
                        raise ValueError("Espera a que termine el ciclo.")
                    if d.get("on", True) and d.get("name") == "__ALEATORIO__":
                        self.virtual_random = True
                        self.virtual = self._random_cube()
                    elif d.get("on", True):
                        self.virtual_random = False
                        self.virtual = self._virtual_from(d.get("name") or "ROJO_5")
                        self.virtual["rgb"] = self._rgb_of(self.virtual["name"])
                    else:
                        self.virtual_random = False
                        self.virtual = None
                elif action == "test_flag":
                    if not self.active or not self.simulate:
                        raise ValueError("La inyección de banderas requiere una simulación activa.")
                    self.receive(name(d["peer"]), name(d["flag"]))
                elif action == "test_end":
                    if not self.active or not self.simulate or self.phase != "banda" or self.config["end"]:
                        raise ValueError("La prueba requiere una simulación de banda con sensor local.")
                    self.inbox.add(("local", "final"))
                elif self.active:
                    raise ValueError("Hay un ciclo activo.")
                elif action == "test_belt":
                    with self.link.lock:
                        st=self.link.estado()
                        if not st["esp32"] or not st["banda"]["disponible"] or st["mov"] or not self.link.llego():
                            raise ValueError("Conecta el ESP32 con firmware de banda y deja el brazo quieto.")
                        direction=number(d.get("direction",self.config.get("belt_direction",-1)),-1,1)
                        if direction not in (-1,1):
                            raise ValueError("Elige un sentido de avance.")
                        power=int(number(d.get("power",self.config.get("belt_start",90)),20,100))
                        error,_=self.link.controlar_banda("iniciar",power,int(direction),revision=st["banda"]["revision"])
                        if error:
                            raise ValueError(error)
                        # El hilo serie corta el PWM aunque se cierre la página.
                        self.test_until=self.link._banda_vence=time.monotonic()+2.
                elif action == "capture":
                    state = self.link.estado()
                    if not self.link.llego() or time.monotonic() - self.link.last_feedback > 1:
                        raise ValueError("Espera a que el brazo confirme la posición.")
                    return jsonify(ok=True, angles=state["act"])
                elif action == "peers":
                    peers = self.validated_peers(d["peers"])
                    if self.config.get("points"):
                        gates = self.gate_list(self.config)
                        if any(x["flag"] not in peers.get(x["peer"], {}).get("in", []) for x in gates):
                            raise ValueError("Actualiza las validaciones y guarda el ciclo para quitar ese ESP o bandera.")
                    config = {**self.config, "peers": peers}
                    self.save(self.path, config)
                    self.config = config
                elif action == "save":
                    config = self.normalized(d["config"])
                    self.save(self.path, config)
                    self.config = config
                    self.vision.cell_zones(config["roi"], config["dock"])
                elif action in ("teach_cube", "remove_cube"):
                    profiles = dict(self.config.get("profiles",{}))
                    label = cube_key(d["label"], profiles)
                    if action == "remove_cube":
                        profiles.pop(label,None)
                    else:
                        if label not in profiles and len(profiles)>=8:
                            raise ValueError("Guarda hasta ocho modelos de cubo.")
                        key = d["zone"]
                        if key not in ("take","end"):
                            raise ValueError("Selecciona toma o final.")
                        zone=vector(d["area"],4,0,1)
                        center=vector(d["center"],2,0,1) if "center" in d else None
                        rect=vector(d["rect"],4,0,1) if center is None else None
                        profiles[label]={**profiles.get(label,{}),key:self.vision.teach_cube(
                            d["camera"],zone,rect=rect,center=center)}
                    config={**self.config,"profiles":profiles}
                    self.save(self.path,config)
                    self.config=config
                    self.vision.cell_profiles(profiles)
                    if action == "teach_cube" and not self.active:
                        self.virtual = self._virtual_from(label)
                    elif action == "remove_cube" and self.virtual and self.virtual["name"] == label:
                        self.virtual = None
                elif action in ("simple_save", "simple_preview"):
                    camera = self.vision.cell_camera()
                    if not camera or not misma_camara(d.get("camera"), camera):
                        raise ValueError("Enciende la cámara y marca las zonas con esa cámara.")
                    roi, end_zone = [vector(d[k], 4, 0, 1) if d.get(k) else None
                                     for k in ("roi", "end_zone")]
                    for zone in (roi, end_zone):
                        if zone and (zone[2]-zone[0]<.01 or zone[3]-zone[1]<.01):
                            raise ValueError("Marca dos esquinas separadas.")
                    if action == "simple_save":
                        if not end_zone:
                            raise ValueError("Marca primero la zona de toma al final de banda.")
                        if roi and roi[0]<end_zone[2] and end_zone[0]<roi[2] and roi[1]<end_zone[3] and end_zone[1]<roi[3]:
                            raise ValueError("La toma y el final deben estar separados en la imagen.")
                        selected = []
                        for key in ("above","pick","drop","clear"):
                            pose = self.player.almacen.pose(d[key])
                            if not pose:
                                raise ValueError("Selecciona las cuatro posiciones guardadas.")
                            selected.append(vector(pose["angulos"],6,0,180))
                        above,pick,drop,clear=selected
                        extra={}
                        for key in ("lift","retreat"):
                            if d.get(key):
                                found=self.player.almacen.pose(d[key])
                                if not found:
                                    raise ValueError("Una posición opcional ya no existe. Quítala o elígela otra vez.")
                                extra[key]=vector(found["angulos"],6,0,180)
                        if above[:5] == pick[:5] or drop[:5] == clear[:5]:
                            raise ValueError("Las posiciones de aproximación y retirada deben dejar espacio.")
                        if above[5] == pick[5]:
                            raise ValueError("Guarda Aproximación con pinza abierta y Agarre con pinza cerrada.")
                        if pick[:5]==drop[:5]:
                            raise ValueError("El depósito debe quedar fuera de la postura de agarre.")
                        config=dict(simple=True, feed_first=True, camera=camera, roi=roi, end_zone=end_zone, end=None,
                            points=[], before=[], after=[], peers=self.config.get("peers",{}), profiles=self.config.get("profiles",{}),
                            fixed=[above,pick], transfer=[clear,drop,extra.get("retreat",clear)], lift=extra.get("lift"),
                            grip=pick[5], release=above[5],
                            ids={k:d[k] for k in ("above","pick","drop","clear","lift","retreat") if d.get(k)},
                            arm=int(number(d["arm"],10,100)), belt=int(number(d["belt"],1,100)),
                            belt_start=int(number(d.get("belt_start",90),20,100)),
                            belt_direction=-1 if number(d.get("direction",-1),-1,1)<0 else 1,
                            timeout=number(d["timeout"],2,120),belt_timeout=number(d["belt_timeout"],1,60),
                            belt_k=self.config.get("belt_k"))
                        self.save(self.path,config)
                        self.config=config
                    self.vision.cell_zones(roi,None,end_zone,self.config.get("profiles",{}))
                elif action == "save_zones":
                    camera = self.vision.cell_camera()
                    if not camera or not misma_camara(d.get("camera"), camera):
                        raise ValueError("Activa la cámara y marca nuevamente ambas zonas.")
                    zone = {"camera": camera, "marker": int(number(d["marker"],0,49))}
                    for key in ("roi", "dock"):
                        a,b,c,e = vector(d[key],4,0,1)
                        if c-a < .01 or e-b < .01:
                            raise ValueError("Marca dos esquinas separadas en cada zona.")
                        zone[key] = [a,b,c,e]
                    config = {**self.config, "zones": zone}
                    self.save(self.path, config)
                    self.config = config
                    self.vision.cell_zones(zone["roi"], zone["dock"])
                elif action == "preview":
                    self.vision.cell_zones(vector(d["roi"], 4, 0, 1), vector(d["dock"], 4, 0, 1))
                elif action == "preview_move":
                    self.start_preview(d)
                elif action == "demo":
                    self.start(True, demo=True)
                elif action == "start":
                    self.start(d.get("simulation", True) is not False, loop=bool(d.get("loop")),
                               limit=int(number(d.get("limit", 0), 0, 500)))
                else:
                    raise ValueError("Acción desconocida.")
            except KeyError as exc:
                return jsonify(ok=False, error="Falta el dato «%s». Marca primero las zonas (paso 1) y vuelve a intentarlo." % exc.args[0]), 400
            except (ValueError, TypeError) as exc:
                return jsonify(ok=False, error=str(exc)), 400
            return jsonify(**self.status())

    # ------------------------------------------------------------------
    #  Estado "vivo" para el gemelo 3D (se manda junto a /api/estado, ~20 Hz)
    # ------------------------------------------------------------------
    _live_cache = {}
    _axis = None          # dirección en la imagen hacia la que avanza el cubo (se aprende en marcha)
    _axis_pt = None
    _axis_t = 0.
    _demo_pose = None
    loop = False          # ciclo continuo: repite con cada cubo nuevo
    limit = 0             # 0 = hasta pulsar Detener
    count = 0             # cubos ya pasados en este arranque
    virtual = None        # cubo virtual para probar la simulación sin cámara
    sim_cube = None       # cubo con el que arrancó la simulación (cámara o virtual)

    virtual_random = False   # cubos virtuales al azar entre los registrados

    def _rgb_of(self, label):
        """Color real del cubo enseñado (tono HSV de OpenCV → #rrggbb) para pintarlo igual en el gemelo."""
        p = self.config.get("profiles", {}).get(label) or {}
        tone = (p.get("end") or p.get("take") or {}).get("tone")
        if not tone:
            return None
        r, g, b = colorsys.hsv_to_rgb(tone[0]*2/360, min(1, tone[1]/255), min(1, tone[2]/255))
        return "#%02x%02x%02x" % (round(r*255), round(g*255), round(b*255))

    def _random_cube(self):
        """Uno de tus cubos registrados al azar (si aún no has enseñado ninguno, los 8 de ejemplo)."""
        names = list(self.config.get("profiles", {})) or [c+"_"+t for c in ("ROJO","VERDE","AZUL","AMARILLO") for t in (5, 7)]
        cube = self._virtual_from(random.choice(names))
        cube["rgb"], cube["random"] = self._rgb_of(cube["name"]), True
        return cube

    @staticmethod
    def _virtual_from(label):
        """Cubo de prueba: el color y el tamaño (5 o 7 cm) salen del nombre, p. ej. NARANJA_7."""
        label = re.sub(r"[^A-Za-z0-9_ .-]", "", str(label))[:24] or "ROJO_5"
        found = re.search(r"(\d+(?:[.,]\d+)?)", label)
        cm = float(found.group(1).replace(",", ".")) if found else 5.
        return dict(name=label, size=(cm if 2 <= cm <= 15 else 5.)/100,
                    u=None, v=None, x=-.32, z=0., p=0, vx=0, axis_known=True, virtual=True)

    def _live_layout(self, feed):
        c = self.config
        fixed, trans = c.get("fixed"), c.get("transfer")
        if fixed and len(fixed) > 1 and trans and len(trans) > 1:
            return dict(pick=fixed[1], drop=trans[1], feed_first=feed, saved=True)
        if self._demo_pose is None:            # sin posturas guardadas: banda de ejemplo
            limits = self.link.estado()["lim"]
            lim = lambda vals: [max(lo, min(hi, v)) for v, (lo, hi) in zip(vals, limits)]
            self._demo_pose = (lim([75, 72, 88, 73, 90, 80]), lim([125, 75, 95, 70, 90, 25]))
        return dict(pick=self._demo_pose[0], drop=self._demo_pose[1], feed_first=feed, saved=False)

    BELT_RUN = .32        # m que recorre el cubo en el gemelo entre la entrada y el punto de toma
    _track = None         # último cubo visto: nombre, tamaño y avance p (0 = entrada, 1 = punto de toma)
    _cycle_cube = None    # cubo del ciclo en curso (para pintar la pieza en la pinza y en el móvil)

    def belt_rate(self, c, pct):
        """Avance por segundo (fracción del tramo entrada→toma) a un % de banda. Se aprende en cada ciclo físico."""
        return (c.get("belt_k") or 1/210) * max(0, pct)

    def _zone_axis(self, c, label=None):
        """Recta en la imagen que va del centro enseñado en la entrada al punto de toma enseñado al final."""
        roi, end = c.get("roi"), c.get("end_zone")
        if not (roi and end):
            return None
        profiles = c.get("profiles", {})
        mine = profiles.get(label, {}) if label else {}
        inside = lambda pt, zone: zone[0] <= pt[0] <= zone[2] and zone[1] <= pt[1] <= zone[3]
        def center(key, zone):
            # El punto enseñado solo vale si sigue dentro de la zona actual; si moviste la zona, se usa su centro.
            p = mine.get(key, {})
            if p.get("center") and inside(p["center"], zone):
                return p["center"]
            pts = [q[key]["center"] for q in profiles.values()
                   if q.get(key, {}).get("center") and inside(q[key]["center"], zone)]
            if pts:
                return [sum(x[0] for x in pts)/len(pts), sum(x[1] for x in pts)/len(pts)]
            return [(zone[0]+zone[2])/2, (zone[1]+zone[3])/2]
        return center("take", roi), center("end", end)

    def _live_cube(self, c, feed, belt_pct):
        if not feed or not (c.get("roi") and c.get("end_zone")):
            return self._live_cube_free(c, feed, belt_pct)
        sample = self.vision.cell_sample()
        now = time.monotonic()
        src = sample and (sample.get("end_cube") or sample.get("cube"))
        rate = self.belt_rate(c, belt_pct)
        if src:
            w, h = sample["camera"][2]
            (ax, ay), (bx, by) = [(u*w, v*h) for u, v in self._zone_axis(c, src["color"])]
            dx, dy = bx - ax, by - ay
            length = math.hypot(dx, dy) or 1
            cx, cy = src["center"][0]*w, src["center"][1]*h
            p = ((cx-ax)*dx + (cy-ay)*dy) / length**2
            corners = [(x*w, y*h) for x, y in src["corners"]]
            side = sum(math.dist(corners[i], corners[i-1]) for i in range(4)) / 4 or 1
            found = re.search(r"(\d+(?:[.,]\d+)?)", str(src["color"]))
            cm = float(found.group(1).replace(",", ".")) if found else 5.
            size = (cm if 2 <= cm <= 15 else 5.) / 100
            z = ((cx-ax)*(-dy) + (cy-ay)*dx) / length * size / side
            self._track = dict(name=str(src["color"]), size=size, rgb=self._rgb_of(str(src["color"])), p=p, z=max(-.045, min(.045, z)),
                               t=now, seen=now, where="final" if src is sample.get("end_cube") else "entrada")
        elif self._track and rate and now - self._track["seen"] < 60:
            # Entre las dos zonas la cámara no busca cubos: se predice con la velocidad real de la banda.
            t = self._track
            t["p"] = min(.97, t["p"] + rate * (now - t["t"]))
            t["t"], t["where"] = now, "en camino"
        elif self._track and (self.active or now - self._track["seen"] < 1.5):
            self._track["t"] = now           # banda parada: el cubo sigue donde quedó
        else:
            self._track = None
        t = self._track
        if not t:
            return None
        moving = bool(rate) and t["p"] < 1
        return dict(name=t["name"], size=t["size"], rgb=t.get("rgb"), x=round((min(t["p"], 1.05) - 1) * self.BELT_RUN, 4),
                    z=round(t["z"], 4), p=round(t["p"], 3), where=t["where"],
                    vx=round(rate * self.BELT_RUN, 4) if moving else 0, axis_known=True)

    def _live_cube_free(self, c, feed, belt_pct):
        sample = self.vision.cell_sample()
        src = sample and (sample.get("end_cube") if feed else sample.get("cube"))
        if not src:
            self._axis_pt = None
            return None
        w, h = sample["camera"][2]
        corners = [(x*w, y*h) for x, y in src["corners"]]
        side = sum(math.dist(corners[i], corners[i-1]) for i in range(4)) / 4
        if side < 3:
            return None
        cx, cy = src["center"][0]*w, src["center"][1]*h
        zone = c.get("end_zone") if feed else c.get("roi")
        zx, zy = ((zone[0]+zone[2])/2*w, (zone[1]+zone[3])/2*h) if zone else (w/2, h/2)
        # Tamaño real: el nombre del cubo suele traerlo (rojo-5cm, ROJO_7...). Si no, 5 cm.
        found = re.search(r"(\d+(?:[.,]\d+)?)", str(src["color"]))
        cm = float(found.group(1).replace(",", ".")) if found else 5.
        size = (cm if 2 <= cm <= 15 else 5.) / 100
        scale = size / side                       # metros por píxel en el plano del cubo
        # La dirección de avance se aprende viendo cómo se mueve el cubo con la banda encendida.
        now = time.monotonic()
        if belt_pct:
            if self._axis_pt and now - self._axis_t < 3:
                dx, dy = cx - self._axis_pt[0], cy - self._axis_pt[1]
                n = math.hypot(dx, dy)
                if n >= 4:
                    u = (dx/n, dy/n)
                    a = self._axis
                    if a:
                        mx, my = .7*a[0] + .3*u[0], .7*a[1] + .3*u[1]
                        m = math.hypot(mx, my) or 1
                        u = (mx/m, my/m)
                    self._axis, self._axis_pt, self._axis_t = u, (cx, cy), now
            else:
                self._axis_pt, self._axis_t = (cx, cy), now
        else:
            self._axis_pt = None
        axis = self._axis
        if not axis:
            dx, dy = zx - cx, zy - cy
            n = math.hypot(dx, dy)
            axis = (dx/n, dy/n) if n > 2 else (1., 0.)
        rx, ry = cx - zx, cy - zy
        return dict(name=str(src["color"]), size=size, u=round(cx/w, 4), v=round(cy/h, 4),
                    x=round((rx*axis[0] + ry*axis[1])*scale, 4),
                    z=round((-rx*axis[1] + ry*axis[0])*scale, 4),
                    axis_known=bool(self._axis))

    def live(self):
        if not self.lock.acquire(timeout=.03):
            return self._live_cache
        try:
            c = self.config
            feed = False if c.get("points") else bool(c.get("feed_first", True))
            link = self.link.estado()
            belt = link["banda"]
            cube = self._live_cube(c, feed, belt["pct"])
            if self.active and not self.simulate:
                if cube and self.sim_piece == "banda":
                    self._cycle_cube = cube
                elif self.sim_piece in ("pinza", "destino") and self._cycle_cube:
                    cube = dict(self._cycle_cube, vx=0)
            if not cube and self.virtual:
                cube = dict(self.virtual)
            piece = self.sim_piece if self.active else ("banda" if cube else None)
            self._live_cache = dict(
                active=self.active, simulation=bool(self.active and self.simulate), cycle=self.cycle,
                phase=self.phase, detail=self.detail, piece=piece, cube=cube,
                layout=self._live_layout(feed), belt=dict(pct=belt["pct"], target=belt["objetivo"]),
                real=bool(link["esp32"]), camera=bool(self.vision.cell_sample()))
            return self._live_cache
        finally:
            self.lock.release()

    def flags(self, peer):
        with self.lock:
            p = self.config.get("peers", {}).get(peer)
            auth = request.headers.get("Authorization", "")
            if not p or not hmac.compare_digest(auth.encode(), ("Bearer " + p["token"]).encode()):
                return jsonify(ok=False, error="Credencial inválida."), 401
            if request.content_length is not None and request.content_length > 2048:
                return jsonify(ok=False, error="Mensaje demasiado grande."), 413
            d = request.get_json(silent=True)
            if not isinstance(d, dict):
                return jsonify(ok=False, error="Se esperaba un objeto JSON."), 400
            self.seen[peer] = time.monotonic()
            after = d.get("after", 0) if d.get("epoch") == self.boot else 0
            if type(after) is not int or not 0 <= after <= self.serial:
                return jsonify(ok=False, error="Cursor no válido."), 400
            flag = d.get("flag")
            if flag is not None:
                if not self.active or self.cancelled.is_set() or self.simulate or d.get("cycle") != self.cycle:
                    return jsonify(ok=False, error="La bandera no corresponde a un ciclo físico activo."), 409
                try:
                    self.receive(peer, name(flag))
                except ValueError as exc:
                    return jsonify(ok=False, error=str(exc)), 409
            result = [e for e in self.events if e["seq"] > after and
                      not e["simulation"] and e["source"] is None and e["flag"] in p["out"]]
            return jsonify(ok=True, epoch=self.boot, cursor=self.serial, cycle=self.cycle if self.active
                           and not self.simulate else "", phase=self.phase, events=result,
                           gap=bool(self.events and after < self.events[0]["seq"] - 1))

    def receive(self, peer, flag):
        if flag not in self.config["peers"].get(peer, {}).get("in", []):
            raise ValueError("Esta entrada no está autorizada para el ESP.")
        pair = (peer, flag)
        if flag == "error":
            self.detail = f"Fallo reportado por {peer}."
            self.abort()
        elif pair in self.inbox:
            return
        else:
            gates = {"validación previa": self.config["before"], "banda": [self.config["end"]] if self.config["end"] else [],
                     "validación posterior": self.config["after"]}.get(self.phase, [])
            if not any((g["peer"], g["flag"]) == pair for g in gates):
                raise ValueError("La etapa todavía no admite esta bandera.")
            if self.phase == "banda" and not self.simulate and not self.link.estado()["banda"]["pct"]:
                raise ValueError("La banda todavía no confirmó marcha.")
            self.inbox.add(pair)
            self.emit(flag, source=peer)
            if self.phase == "banda" and not self.simulate:
                self.link.controlar_banda("detener")

    def emit(self, flag, source=None):
        with self.lock:
            if self.now and not self.simulate and source is None:
                self.now.emit("listo" if flag == "movil_listo" else flag)
            self.serial += 1
            self.events.append(dict(seq=self.serial, flag=flag, cycle=self.cycle,
                                    simulation=self.simulate, detail=self.detail, source=source,
                                    measured=copy.deepcopy(self.measured)))

    @staticmethod
    def gate_list(config):
        return config["before"] + config["after"] + ([config["end"]] if config["end"] else [])

    def start(self, simulate, demo=False, loop=False, limit=0):
        c = self.config
        if demo:
            limits=self.link.estado()["lim"]
            def limit(vals):
                return [max(lo,min(hi,v)) for v,(lo,hi) in zip(vals,limits)]
            above=limit([75,95,72,75,90,25]); pick=limit([75,72,88,73,90,80])
            clear=limit([125,100,73,80,90,25]); drop=limit([125,75,95,70,90,25])
            c=dict(simple=True,feed_first=True,demo=True,end=None,before=[],after=[],points=[],fixed=[above,pick],
                   transfer=[clear,drop,clear],release=above[5],grip=pick[5],arm=25,belt=45,
                   belt_timeout=16,timeout=20,roi=None,end_zone=None)
        if not c.get("points") and not c.get("simple"):
            raise ValueError("Guarda primero la configuración de la celda.")
        zones = c.get("zones")
        if not simulate and not c.get("simple") and zones and any(zones[k] != c.get(k) for k in ("camera","roi","dock","marker")):
            raise ValueError("Las zonas cambiaron. Pulsa Guardar ciclo completo para asociarlas a las poses.")
        if not simulate and c.get("simple"):
            if not c.get("feed_first"):
                raise ValueError("Vuelve a guardar las posturas: ahora el agarre se hace al final de la banda.")
            if not any(p.get("end",{}).get("camera") and misma_camara(p["end"]["camera"], c["camera"])
                       for p in c.get("profiles",{}).values()):
                raise ValueError("Enseña un cubo en el final de banda con la cámara y la zona actuales.")
        if loop and not simulate and not any(q.get("take", {}).get("camera") and misma_camara(q["take"]["camera"], c.get("camera"))
                                             for q in c.get("profiles", {}).values()) or not c.get("roi"):
            raise ValueError("El ciclo continuo necesita la zona de entrada marcada y al menos un cubo enseñado en la entrada.")
        if c["grip"] == c["release"]:
            raise ValueError("Enseña dos posiciones distintas para la pinza.")
        with self.link.lock:
            state = self.link.estado()
            if not simulate:
                if (not state["esp32"] or state["firmware"] == "v1" or not state["banda"]["disponible"]
                        or state["calib"] or state["mov"] or state["banda"]["pct"]
                        or state["banda"]["objetivo"] or not self.link.llego() or self.player.estado()["activo"]):
                    raise ValueError("Conecta el ESP32 y espera a que el brazo y la banda se detengan.")
                if not self.vision.cell_ready(c["camera"], marker=not c.get("simple")):
                    raise ValueError("Activa la cámara física que usaste para guardar las zonas.")
                if not c.get("simple") and not c["end"] and self.link.fin_banda is not False:
                    raise ValueError("El firmware debe reconocer el sensor local y el final de banda debe estar libre.")
                needed = {g["peer"] for g in self.gate_list(c)}
                if any(time.monotonic() - self.seen.get(p, -1e9) > 5 for p in needed):
                    raise ValueError("Conecta los ESP de validación y final de banda antes de iniciar.")
            poses = c["transfer"] + ([c["lift"]] if c.get("lift") else []) + (c["fixed"] if c.get("simple") else [p[k] for p in c["points"] for k in ("up", "down")])
            poses += [[*p[:5], g] for p in poses for g in (c["grip"], c["release"])]
            if any(not lo <= x <= hi for pose in poses for x, (lo, hi) in zip(pose, state["lim"])):
                raise ValueError("Una pose enseñada o apertura de pinza excede los límites actuales.")
        self.sim_angles = state["act"] if simulate else None
        seen = self.live().get("cube") if simulate else None
        self.sim_cube = (dict(name=seen["name"], size=seen["size"], x=seen["x"], z=seen["z"], virtual=bool(seen.get("virtual")), rgb=seen.get("rgb"))
                         if seen else (dict(name="ROJO_5", size=.05, x=None, z=0., virtual=True) if simulate else None))
        self.sim_layout = ({"pick":c.get("fixed",[None,None])[1],"drop":c["transfer"][1],"feed_first":bool(c.get("feed_first"))} if simulate else None)
        self.vision_hint=""
        self.sim_progress, self.sim_piece = 0., "banda" if c.get("feed_first") else "origen"
        self.cycle = secrets.token_hex(8)
        self._cycle_cube = None
        self.simulate, self.active = simulate, True
        self.phase, self.detail, self.measured = "validación previa", "", None
        self.cancelled.clear()
        self.inbox.clear()
        self.lease = time.monotonic() + 3
        self.speed, self.speed_arm = c["belt"], c["arm"]
        if not simulate:
            self.vision.cell_zones(c["roi"], c.get("dock"), c.get("end_zone"), c.get("profiles",{}))
        self.now_since = self.now.gate_snapshot() if self.now else None
        self.emit("inicio")
        self.loop, self.limit, self.count = bool(loop), int(limit or 0), 0
        threading.Thread(target=self.run_loop, args=(c,), daemon=True).start()

    def check(self):
        if self.cancelled.is_set():
            raise RuntimeError(self.detail or "Ciclo detenido.")
        if time.monotonic() >= self.lease:
            raise RuntimeError("Se perdió la conexión con el panel.")
        if not self.simulate:
            if self.now and self.now.remote_error(self.now_since):
                raise RuntimeError("Estación ESP-NOW reportó fallo.")
            e = self.link.estado()
            if (not e["esp32"] or e["calib"] or
                    time.monotonic() - self.link.last_feedback > 1 or
                    (e["aviso"] and e["aviso"]["id"] > self.initial_notice and e["aviso"]["tipo"] == "error")):
                raise RuntimeError("Se perdió la telemetría o el ESP USB informó un fallo.")
            if any(time.monotonic() - self.seen.get(p, -1e9) > 5 for p in self.required_peers):
                raise RuntimeError("Se perdió el contacto con un ESP de validación.")

    def wait(self, seconds, test, failure):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            with self.lock:
                self.check()
                result = test()
                if result is not None and result is not False:
                    return result
            self.cancelled.wait(0.04)
        raise RuntimeError(failure)

    def gates(self, gates, seconds):
        self.wait(seconds, lambda: all((g["peer"], g["flag"]) in self.inbox for g in gates),
                  "No llegaron todas las banderas de validación.")

    def measure(self, c, timeout=None):
        uv = [p["uv"] for p in c["points"]]
        xy = [p["xy"] for p in c["points"]]
        if self.simulate:
            center = interpolate(uv, [1/3]*3)
            return {"color": "rojo", "lado_cm": 5, "pos_cm": interpolate(xy, [1/3]*3),
                    "center": center, "marker": c["marker"]}, [1/3]*3
        previous, still_since, count, frame = None, 0, 0, None

        def sample():
            nonlocal previous, still_since, count, frame
            snap = self.vision.cell_sample()
            if not snap:
                previous, count = None, 0
                return None
            if snap["time"] == frame:
                return None
            if frame is not None and snap["time"] - frame > .45:
                previous, count = None, 0
            frame = snap["time"]
            marker = snap["markers"].get(c["marker"])
            d = snap["cube"]
            if not misma_camara(snap["camera"], c["camera"]) or not marker or not d:
                previous, count = None, 0
                return None
            w = weights(d["center"], uv)
            if min(w) < 0.015:
                previous, count = None, 0
                return None
            corners = [interpolate(xy, weights(p, uv)) for p in d["corners"]]
            lengths = [math.dist(corners[i], corners[i-1]) for i in range(4)]
            if min(lengths) < 0.5 or min(lengths)/max(lengths) < 0.72:
                previous, count = None, 0
                return None
            point = d["center"], marker, d["color"]
            close = (previous and math.dist(point[0], previous[0]) < .008
                     and all(math.dist(a,b)<.006 for a,b in zip(point[1], previous[1]))
                     and point[2] == previous[2])
            count = count + 1 if close else 1
            if not close:
                previous, still_since = point, frame
            if count < 5 or frame - still_since < .8:
                return None
            return dict(color=d["color"], lado_cm=round(sum(lengths)/4, 2),
                        pos_cm=interpolate(xy, w), center=d["center"], marker=c["marker"]), w

        return self.wait(timeout or c["timeout"], sample, "Falta un móvil estable y un único cubo dentro de la zona enseñada.")

    @staticmethod
    def pick_aligned(c,cube,scale):
        zone=c["end_zone"] if c.get("feed_first") else c["roi"]
        profile=c.get("profiles",{}).get(cube["color"],{}).get("end",{})
        target=profile.get("center") if c.get("feed_first") else None
        if not target:
            target=[(zone[i]+zone[i+2])/2 for i in (0,1)]
        if c.get("feed_first") and profile.get("sides"):
            w,h=c["camera"][2]
            side=min(profile["sides"])
            margin=[min((zone[i+2]-zone[i])*.27,side*m*scale) for i,m in enumerate((1,w/h))]
        else:
            margin=[(zone[i+2]-zone[i])*scale for i in (0,1)]
        return all(abs(x-y)<=m for x,y,m in zip(cube["center"],target,margin))

    def measure_fixed(self, c, timeout=None):
        if self.simulate:
            return dict(color="rojo", center=[.5,.5])
        feed = c.get("feed_first")
        zone = c["end_zone"] if feed else c["roi"]
        view=[]
        frame=None

        def observe():
            nonlocal frame
            sample=self.vision.cell_sample()
            if not sample or not misma_camara(sample["camera"], c["camera"]):
                view.clear()
                self.vision_hint="No hay imagen reciente de la cámara calibrada."
                return None
            if sample["time"] == frame:
                return None
            if frame is not None and sample["time"]-frame>.45:
                view.clear()
            frame=sample["time"]
            cube=sample["end_cube" if feed else "cube"]
            if not cube:
                view.clear()
                self.vision_hint="Busca un único cubo enseñado y bien visible en toma."
                return None
            profile=c.get("profiles",{}).get(cube["color"],{})
            end=profile.get("end",{})
            if not end.get("camera") or not misma_camara(end["camera"], c["camera"]):
                view.clear()
                self.vision_hint="Cubo visible en toma. Enseña ese mismo modelo en el final de banda."
                return None
            if not self.pick_aligned(c,cube,scale=.22 if feed else .12):
                view.clear()
                self.vision_hint="El cubo quedó fuera del punto enseñado. Baja la velocidad de marcha y revisa la posición final."
                return None
            if any(not (zone[0]<x<zone[2] and zone[1]<y<zone[3]) for x,y in cube["corners"]):
                view.clear()
                self.vision_hint="La cara del cubo debe caber dentro del rectángulo."
                return None
            if view and cube["color"]!=view[-1][1]["color"]:
                view.clear()
            view.append((frame,cube))
            view[:]=[(t,d) for t,d in view if frame-t<=1.05]
            if len(view)<4 or view[-1][0]-view[0][0]<.64:
                self.vision_hint="Confirmando que el cubo esté quieto."
                return None
            half=max(2,len(view)//3)
            centers=[d["center"] for _,d in view]
            first,last=([sum(values)/half for values in zip(*part)] for part in (centers[:half],centers[-half:]))
            center=[median(v) for v in zip(*centers)]
            jitter=sorted(math.dist(p,center) for p in centers)
            if math.dist(first,last)>.0045 or jitter[int((len(jitter)-1)*.85)]>.007:
                self.vision_hint="La lectura sigue cambiando: revisa vibración o movimiento del móvil."
                return None
            self.vision_hint=""
            return {**cube,"center":center}

        return self.wait(timeout or c["timeout"],observe,"No se pudo confirmar el cubo en toma.")

    def move(self, pose):
        with self.lock:
            self.check()
            if not self.simulate:
                with self.link.lock:
                    if self.link.vel_pct != self.speed_arm:
                        self.link.velocidad(self.speed_arm)
                    self.link.mover_todo(pose)
                    sent = time.monotonic()
        if self.simulate:
            sent = time.monotonic()
            with self.lock:
                self.sim_angles=list(pose)
            self.wait(2, lambda: time.monotonic() - sent > .55, "Simulación detenida.")
        else:
            self.wait(30, lambda: self.link.last_feedback > sent + .15 and self.link.llego()
                      and all(abs(x-y) < .65 for x,y in zip(self.link.estado()["act"], pose)),
                      "El brazo no confirmó la pose a tiempo.")

    def wait_entry(self, c):
        """Banda primero: no arranca hasta que la cámara ve un cubo enseñado quieto en la zona de entrada."""
        if self.simulate:
            name = (self.sim_cube or {}).get("name", "cubo")
            with self.lock:
                self.phase, self.detail = "cubo en la entrada", name
            t0 = time.monotonic()
            self.wait(3, lambda: time.monotonic() - t0 > .9, "Simulación detenida.")
            return
        if not c.get("roi") or not any(p.get("take", {}).get("camera") and misma_camara(p["take"]["camera"], c["camera"])
                                       for p in c.get("profiles", {}).values()):
            return                      # sin cubos enseñados en la entrada: arranca como antes
        with self.lock:
            self.phase, self.detail = "esperando cubo en la entrada", "Coloca el cubo en la zona de entrada."
        seen, frame = [], [None]
        def ready():
            s = self.vision.cell_sample()
            if not s or not misma_camara(s["camera"], c["camera"]) or s["time"] == frame[0]:
                return False
            frame[0] = s["time"]
            cube = s.get("cube")
            if not cube:
                seen.clear()
                return False
            if seen and (seen[-1]["color"] != cube["color"] or math.dist(seen[-1]["center"], cube["center"]) > .012):
                seen.clear()
            seen.append(cube)
            return len(seen) >= 4
        self.wait(900, ready, "No llegó ningún cubo a la entrada.")
        with self.lock:
            self.detail = "Detectado " + seen[-1]["color"]
            self.emit("cubo_entrada")

    def convey(self, c):
        camera_end = bool(c.get("simple")) and not self.simulate
        if camera_end:
            def camera_frame():
                s=self.vision.cell_sample()
                return s if s and misma_camara(s["camera"], c["camera"]) else None
            if self.wait(2,camera_frame,"No hay imagen reciente del final de banda.").get("end_colors"):
                raise RuntimeError("Despeja el final de banda y coloca el cubo en la entrada.")
        with self.lock:
            self.check()
            self.phase = "banda"
            session = None
            local = c["end"] is None and not c.get("simple")
            with self.link.lock:
                end_seq = self.link.fin_banda_seq
                if not self.simulate:
                    if local and self.link.fin_banda is not False:
                        raise RuntimeError("El sensor de final está ocupado o no responde.")
                    revision = self.link.estado()["banda"]["revision"]
                    kick=max(self.speed,c.get("belt_start",90)) if c.get("simple") else self.speed
                    error, session = self.link.controlar_banda("iniciar", kick, c.get("belt_direction",-1 if c.get("simple") else 1), revision=revision, local=local)
                else:
                    error = None
            if not self.simulate:
                if error:
                    raise RuntimeError(error)
            self.emit("banda_inicio")
        g = c["end"]
        pair = (g["peer"], g["flag"]) if g else ("local", "final")
        started = time.monotonic()
        p_start = self._track["p"] if (self._track and self._track["where"] == "entrada") else 0.
        applied = kick if session else self.speed

        last_frame = None
        matching = 0
        feed=c.get("feed_first")
        def end():
            nonlocal applied, last_frame, matching
            if self.simulate:
                travel = max(1.8, 1/max(1e-4, self.belt_rate(c, self.speed)))
                self.sim_progress=min(1., (time.monotonic()-started)/travel)
                if self.sim_progress>=1:
                    return True
            if camera_end:
                sample = self.vision.cell_sample()
                if not sample or not misma_camara(sample["camera"], c["camera"]):
                    raise RuntimeError("Se perdió la cámara mientras avanzaba el conveyor.")
                if sample["time"] != last_frame:
                    last_frame=sample["time"]
                    if feed:
                        cube=sample.get("end_cube")
                        detected=bool(cube and self.pick_aligned(c,cube,scale=.32))
                        self.vision_hint=("Cubo visible. Esperando que se acerque al punto de toma."
                                          if cube else "Conveyor en marcha. Buscando el cubo enseñado al final.")
                    else:
                        detected=self.measured["color"] in sample.get("end_colors",[])
                    matching=matching+1 if detected else 0
                if matching>=(1 if feed else 2):
                    self.link.controlar_banda("detener")
                    return True
            if pair in self.inbox or (local and session and self.link.fin_banda_seq != end_seq):
                return True
            if session:
                state = self.link.estado()["banda"]
                if time.monotonic() - started > 1 and state["pct"] == 0:
                    raise RuntimeError("La banda no confirmó marcha.")
                if applied != self.speed and time.monotonic()-started>=.65:
                    error, _ = self.link.controlar_banda("ajustar", self.speed, sesion=session)
                    applied = self.speed
                else:
                    error, _ = self.link.controlar_banda("latido", sesion=session)
                if error:
                    raise RuntimeError(error)
            return False

        self.wait(c["belt_timeout"], end, "La banda se detuvo por tiempo máximo sin señal de final.")
        took = time.monotonic() - started
        if camera_end and feed and took > .8 and self.speed:
            # Aprende cuánto tarda el cubo de la entrada al punto de toma para que el gemelo vaya igual.
            k = max(.02, 1 - p_start) / took / self.speed
            old = c.get("belt_k")
            k = max(1/3000, min(1/15, .5*old + .5*k if old else k))
            with self.lock:
                c["belt_k"] = self.config["belt_k"] = round(k, 7)
                try:
                    self.save(self.path, self.config)
                except Exception:
                    pass
        if session:
            self.wait(2, lambda: self.link.estado()["banda"]["pct"] == 0,
                      "El ESP USB no confirmó la parada de banda.")

    STEP_OF = {"above": [0], "pick": [1, 2], "lift": [3], "clear": [4], "drop": [5, 6], "retreat": [7]}
    SLOT_NAME = {"above": "Sobre el cubo", "pick": "Agarre", "lift": "Subida con el cubo", "clear": "Sobre el destino",
                 "drop": "Soltar", "retreat": "Salida"}

    def steps(self, c, up, down):
        """Los 8 movimientos reales del ciclo: (nombre, pose, pinza). Lo que ejecuta el brazo no es solo
        la pose guardada: también cambia la pinza (cerrar al agarrar, abrir al soltar)."""
        entry, drop, exit_pose = c["transfer"]
        lift = c.get("lift") or up
        return [("Ir sobre el cubo con la pinza abierta", up, c["release"]),
                ("Bajar al cubo", down, c["release"]),
                ("Cerrar la pinza y agarrar", down, c["grip"]),
                ("Subir con el cubo", lift, c["grip"]),
                ("Llevar sobre el destino", entry, c["grip"]),
                ("Bajar al punto de soltar", drop, c["grip"]),
                ("Abrir la pinza y soltar", drop, c["release"]),
                ("Retirarse", exit_pose, c["release"])]

    def start_preview(self, d):
        """Reproduce en el gemelo el movimiento que hace el brazo para UNA posición guardada."""
        slot = d.get("slot")
        if slot not in self.STEP_OF:
            raise ValueError("Posición desconocida.")
        poses = {}
        for key in self.SLOT_NAME:
            if d.get(key):
                found = self.player.almacen.pose(d[key])
                if not found:
                    raise ValueError("La posición «" + self.SLOT_NAME[key] + "» ya no existe. Elígela otra vez.")
                poses[key] = vector(found["angulos"], 6, 0, 180)
        need = ["above", "pick"] + {"clear": ["clear"], "drop": ["clear", "drop"], "retreat": ["clear", "drop"],
                                    "lift": []}.get(slot, [])
        if slot == "lift":
            need.append("lift")
        missing = [self.SLOT_NAME[k] for k in need if k not in poses]
        if missing:
            raise ValueError("Antes elige: " + ", ".join(missing) + ".")
        above, pick = poses["above"], poses["pick"]
        if above[5] == pick[5]:
            raise ValueError("Guarda «Sobre el cubo» con pinza abierta y «Agarre» con pinza cerrada.")
        clear = poses.get("clear") or above
        drop = poses.get("drop") or pick
        c = dict(simple=True, feed_first=True, fixed=[above, pick], transfer=[clear, drop, poses.get("retreat") or clear],
                 lift=poses.get("lift"), release=above[5], grip=pick[5])
        state = self.link.estado()
        steps = self.steps(c, above, pick)
        idx = self.STEP_OF[slot]
        for _, pose, grip in steps:
            if any(not lo <= x <= hi for x, (lo, hi) in zip([*pose[:5], grip], state["lim"])):
                raise ValueError("Una posición excede los límites actuales del brazo.")
        if idx[0] == 0:
            before = list(state["act"])
        else:
            _, pose, grip = steps[idx[0] - 1]
            before = [*pose[:5], grip]
        seen = self.live().get("cube")
        self.sim_cube = (dict(name=seen["name"], size=seen["size"], x=None, z=0., virtual=bool(seen.get("virtual")), rgb=seen.get("rgb"))
                         if seen else dict(name="ROJO_5", size=.05, x=None, z=0., virtual=True))
        self.sim_angles = list(before)
        self.sim_layout = dict(pick=pick, drop=drop, feed_first=True)
        self.vision_hint = ""
        self.sim_progress = 1.
        self.sim_piece = "banda" if idx[0] <= 2 else ("pinza" if idx[0] <= 6 else "destino")
        self.cycle = secrets.token_hex(8)
        self.simulate, self.active = True, True
        self.phase, self.detail, self.measured = "vista previa: " + self.SLOT_NAME[slot], "", None
        self.cancelled.clear()
        self.inbox.clear()
        self.lease = time.monotonic() + 3
        self.speed, self.speed_arm = 50, 25
        self.emit("inicio")
        threading.Thread(target=self.run_preview, args=(steps, idx), daemon=True).start()

    def run_preview(self, steps, idx):
        try:
            t0 = time.monotonic()
            self.wait(3, lambda: time.monotonic() - t0 > .7, "Vista previa detenida.")
            for i in idx:
                name, pose, grip = steps[i]
                with self.lock:
                    self.detail = name
                self.move([*pose[:5], grip])
                with self.lock:
                    if i == 2:
                        self.sim_piece = "pinza"
                    elif i == 6:
                        self.sim_piece = "destino"
            t0 = time.monotonic()
            self.wait(3, lambda: time.monotonic() - t0 > .5, "Vista previa detenida.")
            with self.lock:
                self.phase, self.detail = "terminado", ""
                self.emit("fin")
        except Exception as exc:
            with self.lock:
                self.phase, self.detail = "error", str(exc)
                self.emit("error")
        finally:
            with self.lock:
                self.active = False

    def run(self, c):
        try:
            e = self.link.estado()
            self.initial_notice = e["aviso"]["id"] if e["aviso"] else 0
            self.required_peers = {g["peer"] for g in self.gate_list(c)}
            self.gates(c["before"], c["timeout"])
            if self.now and not self.simulate:
                self.wait(c["timeout"], lambda: self.now.gate(self.now_since, "before"),
                          "Falta validación previa de ESP-NOW.")
            if c.get("feed_first"):
                self.wait_entry(c)
                self.convey(c)
                with self.lock:
                    self.phase="estabilizando cubo al final"
                    self.vision_hint=""
            else:
                with self.lock:
                    self.phase = "esperando móvil"
            simple = c.get("simple")
            measurement, w = (self.measure_fixed(c), None) if simple else self.measure(c)
            with self.lock:
                self.measured, self.phase = measurement, "transferencia"
                self.emit("movil_listo")
            up, down = c["fixed"] if simple else [interpolate([p[k] for p in c["points"]], w) for k in ("up", "down")]
            for index, (_, pose, grip) in enumerate(self.steps(c, up, down)):
                if index == 1:
                    fresh = self.measure_fixed(c, timeout=2) if simple else self.measure(c, timeout=min(2,c["timeout"]))[0]
                    if (fresh["color"] != measurement["color"]
                            or math.dist(fresh["center"], measurement["center"]) >= .008
                            or any(math.dist(a,b)>=.006 for a,b in zip(fresh.get("marker_corners", []),
                                                                        measurement.get("marker_corners", [])))):
                        raise RuntimeError("El móvil o el cubo cambió de posición durante la aproximación.")
                self.move([*pose[:5], grip])
                if index in (2, 6):          # el gemelo 3D sigue al cubo también en ciclos físicos
                    with self.lock:
                        self.sim_piece="pinza" if index==2 else ("destino" if c.get("feed_first") else "banda")
            now_after = self.now.gate_snapshot() if self.now else None
            self.emit("depositado")
            if not c.get("feed_first"):
                self.convey(c)
            with self.lock:
                self.phase = "validación posterior"
            self.gates(c["after"], c["timeout"])
            if self.now and not self.simulate:
                self.wait(c["timeout"], lambda: self.now.gate(now_after, "after"),
                          "Falta validación posterior de ESP-NOW.")
            with self.lock:
                self.check()
                self.phase = "terminado"
                if self.simulate:
                    self.sim_progress=1.
                self.emit("fin")
        except Exception as exc:
            with self.lock:
                if not self.simulate:
                    self.link.stop()
                self.phase, self.detail = "error", str(exc) + (" " + self.vision_hint if self.vision_hint else "")
                self.emit("error")
        finally:
            with self.lock:
                if not self._again():
                    self.active = False

    def _again(self):
        """¿Sigue el ciclo continuo con otro cubo? Solo si el cubo anterior terminó bien."""
        return (self.loop and self.phase == "terminado" and not self.cancelled.is_set()
                and not (self.limit and self.count + 1 >= self.limit))

    def run_loop(self, c):
        """Un cubo por vuelta; en modo continuo repite hasta Detener, hasta el límite o hasta que no lleguen más cubos."""
        while True:
            self.run(c)
            with self.lock:
                done = self.phase == "terminado"
                if done:
                    self.count += 1
                if not (self.loop and done and self.active and not self.cancelled.is_set()):
                    if self.loop and self.phase == "error" and self.count and \
                            str(self.detail).startswith("No llegó ningún cubo"):
                        self.phase, self.detail = "terminado", "%d cubos pasados · no llegaron más cubos" % self.count
                    elif self.loop and done and self.limit and self.count >= self.limit:
                        self.detail = "%d cubos pasados" % self.count
                    self.active = False
                    if self.virtual_random and self.virtual:
                        self.virtual = self._random_cube()
                    return
                # Preparar la vuelta siguiente con el mismo ciclo (el panel sigue conectado)
                self.measured, self.vision_hint = None, ""
                self.sim_progress = 0.
                self.sim_piece = "banda"
                self._track = self._cycle_cube = None
                self.inbox.clear()
                if self.simulate:
                    if self.virtual_random:
                        self.virtual = self._random_cube()
                    seen = self.live().get("cube")
                    self.sim_cube = (dict(name=seen["name"], size=seen["size"], x=seen["x"], z=seen["z"],
                                          virtual=bool(seen.get("virtual")), rgb=seen.get("rgb"))
                                     if seen else dict(name="ROJO_5", size=.05, x=None, z=0., virtual=True))
                self.phase, self.detail = "cubo siguiente", "%d cubos pasados" % self.count
                self.emit("ciclo_nuevo")
            # Pausa corta para que el panel y el gemelo muestren el cubo ya colocado
            self.cancelled.wait(1.2)


