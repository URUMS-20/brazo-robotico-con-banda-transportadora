/* =====================================================================
   BANDA 111 mm · modelo del CAD "Banda_111mm_eslabones_nivelados_REVISION"
   ---------------------------------------------------------------------
   Medidas tomadas de Fusion (mm → m). Origen local: x a lo largo de la
   banda (X del CAD), y = Z del CAD − 300 (la cara superior de los
   eslabones queda en y = 0), z a lo ancho (Y del CAD).
   - 68 eslabones BLANCOS en un lazo cerrado (paso 15,24 mm), instanciados.
   - Todo lo demás (paredes, rieles, patas, ejes, tensor, motor) en NEGRO.
   - Los eslabones se mueven siguiendo el recorrido del CAD:
     tramo superior, arco del rodillo, tramo inferior y arco del piñón.
   ===================================================================== */
import * as THREE from './vendor/three/three-urumagod.module.js';

const MM = 0.001;
const Z0 = 300;                       // altura de la cara superior de los eslabones (CAD)
const PITCH = 15.24 * MM;
const START = 0.07;                   // x donde entra el cubo
const END = 0.39;                     // x del punto de toma (final de banda)

// Posición (x, z_cad) y ángulo (rad) de los 68 eslabones en la postura del CAD.
const RUTA = (() => {
  const top = Array.from({ length: 29 }, (_, i) => [7.61 + i * 15.24, 296.83, 0]);
  const arcR = [[449.19, 294.47, -18], [460.92, 285.95, -54], [465.4, 272.17, -90], [460.92, 258.38, -126], [449.19, 249.86, -162]];
  const bottom = Array.from({ length: 29 }, (_, i) => [434.33 - i * 15.24, 247.51, 180]);
  const arcL = [[-7.26, 249.86, 162], [-18.99, 258.38, 126], [-23.46, 272.17, 90], [-18.99, 285.95, 54], [-7.26, 294.47, 18]];
  return [...top, ...arcR, ...bottom, ...arcL].map(([x, z, a]) => [x * MM, (z - Z0) * MM, a * Math.PI / 180]);
})();

// Esta copia de Three.js es un paquete recortado (solo trae Box, Mesh, Group…), así que
// la clase base de las geometrías se toma de BoxGeometry y se arma lo demás a mano.
const BufferGeometry = Object.getPrototypeOf(THREE.BoxGeometry);
const Atributo = new THREE.BoxGeometry().attributes.position.constructor;
const geometriaDe = (pos, nor) => {
  const g = new BufferGeometry();
  g.setAttribute('position', new Atributo(new Float32Array(pos), 3));
  g.setAttribute('normal', new Atributo(new Float32Array(nor), 3));
  return g;
};
/** Une varias geometrías en una sola (un solo dibujo en pantalla). */
function unir(lista) {
  const pos = [], nor = [];
  for (const g0 of lista) {
    const g = g0.index ? g0.toNonIndexed() : g0;
    for (const v of g.attributes.position.array) pos.push(v);
    for (const v of g.attributes.normal.array) nor.push(v);
  }
  return geometriaDe(pos, nor);
}
const caja = (x0, x1, y0, y1, z0, z1) => {
  const g = new THREE.BoxGeometry((x1 - x0) * MM, (y1 - y0) * MM, (z1 - z0) * MM);
  g.translate((x0 + x1) / 2 * MM, (y0 + y1) / 2 * MM, (z0 + z1) / 2 * MM);
  return g;
};
/** Prisma recto de base convexa: puntos [x,y] (m) en sentido antihorario, extruido de z0 a z1 (m). */
function prisma(pts, z0, z1) {
  const pos = [], nor = [];
  const tri = (a, b, c, n) => { pos.push(...a, ...b, ...c); nor.push(...n, ...n, ...n); };
  let cx = 0, cy = 0;
  for (const [x, y] of pts) { cx += x / pts.length; cy += y / pts.length; }
  for (let i = 0; i < pts.length; i++) {
    const [x0, y0] = pts[i], [x1, y1] = pts[(i + 1) % pts.length];
    const dx = x1 - x0, dy = y1 - y0, l = Math.hypot(dx, dy) || 1, n = [dy / l, -dx / l, 0];
    tri([x0, y0, z0], [x1, y1, z0], [x1, y1, z1], n);
    tri([x0, y0, z0], [x1, y1, z1], [x0, y0, z1], n);
    tri([cx, cy, z1], [x0, y0, z1], [x1, y1, z1], [0, 0, 1]);
    tri([cx, cy, z0], [x1, y1, z0], [x0, y0, z0], [0, 0, -1]);
  }
  return geometriaDe(pos, nor);
}

/** Eslabón: 5 nudillos escalonados (los de la pista del STL), con ranura superior. */
function geometriaEslabon() {
  // x: 0..21,59 (largo) · across: 0..111 (ancho) · grosor 6,35. Se centra en el origen del eslabón.
  const bloques = [[0, 15.2, 0, 18], [7.2, 21.59, 18, 44], [0, 15.2, 44, 68], [7.2, 21.59, 68, 94], [0, 15.2, 94, 111]];
  const T = 6.35, BASE = 3.35, ox = 10.8, oz = 55.5, oy = T / 2;
  const partes = [];
  for (const [x0, x1, a0, a1] of bloques) {
    const c = (xa, xb, ya, yb, za, zb) => caja(xa - ox, xb - ox, ya - oy, yb - oy, za - oz, zb - oz);
    partes.push(c(x0, x1, 0, BASE, a0, a1));                         // base
    partes.push(c(x0, 8, BASE, T, a0, a1), c(13.6, x1, BASE, T, a0, a1));   // bordes a lo largo
    partes.push(c(8, 13.6, BASE, T, a0, a0 + 3), c(8, 13.6, BASE, T, a1 - 3, a1)); // topes de la ranura
  }
  return unir(partes);
}

/** Pared del chasis: placa con extremos redondos (stadium) a lo ancho de y0 a y1 (CAD). */
function geometriaPared(x0, x1, z0, z1, y0, y1) {
  const r = (z1 - z0) / 2, zc = (z0 + z1) / 2 - Z0, pts = [];
  for (let i = 0; i <= 24; i++) { const a = -Math.PI / 2 + Math.PI * i / 24; pts.push([(x1 - r + r * Math.cos(a)) * MM, (zc + r * Math.sin(a)) * MM]); }
  for (let i = 0; i <= 24; i++) { const a = Math.PI / 2 + Math.PI * i / 24; pts.push([(x0 + r + r * Math.cos(a)) * MM, (zc + r * Math.sin(a)) * MM]); }
  return prisma(pts, y0 * MM, y1 * MM);
}
/** Cilindro cuyo eje va a lo ancho (z) */
function cilindro(xc, zc, r, y0, y1, seg = 28) {
  const pts = [];
  for (let i = 0; i < seg; i++) { const a = 2 * Math.PI * i / seg; pts.push([(xc + r * Math.cos(a)) * MM, (zc - Z0 + r * Math.sin(a)) * MM]); }
  return prisma(pts, y0 * MM, y1 * MM);
}
const cajaCad = (x0, x1, y0, y1, z0, z1) => caja(x0, x1, z0 - Z0, z1 - Z0, y0, y1);   // (X, Y, Z del CAD)

export function crearBandaEscena(scene) {
  const belt = new THREE.Group();
  const fixture = new THREE.Group();
  const negro = new THREE.MeshStandardMaterial({ color: 0x131315, roughness: .55, metalness: .1 });
  negro.side = 2;
  const negroSuave = new THREE.MeshStandardMaterial({ color: 0x232327, roughness: .5, metalness: .25 });
  negroSuave.side = 2;
  const blanco = new THREE.MeshStandardMaterial({ color: 0xf4f4f2, roughness: .45, metalness: 0 });
  const malla = (geo, mat) => { const m = new THREE.Mesh(geo, mat); belt.add(m); return m; };

  /* ---------- Chasis (todo negro) ---------- */
  const paredes = [-63.11, 46.18].map((y0) => geometriaPared(-26.12, 473.37, 220.66, 298.27, y0, y0 + 17.18));
  malla(unir(paredes), negro);
  const piezas = [
    // rieles bajo los eslabones
    cajaCad(24.33, 420.22, -50.01, 50.01, 283.97, 293.51), cajaCad(24.33, 420.22, -50.01, 50.01, 250.82, 260.37),
    // escuadras exteriores
    cajaCad(128.9, 175.82, -65.65, -63.09, 246.06, 298.27), cajaCad(128.9, 175.82, 63.34, 65.9, 246.06, 298.27),
    cajaCad(271.4, 318.32, -65.65, -63.09, 246.06, 298.27), cajaCad(271.4, 318.32, 63.34, 65.9, 246.06, 298.27),
    // tensor
    cajaCad(390.1, 457.83, -70.11, -59.91, 256.28, 288.05), cajaCad(390.1, 457.83, 60.16, 70.36, 256.28, 288.05),
    // montaje del motor
    cajaCad(-22.25, 22.22, -109.56, -63.09, 259.36, 284.97),
  ];
  for (const x of [63.48, 175.29, 246.54, 358.35]) {            // patas en U
    piezas.push(cajaCad(x, x + 25.4, -72.18, 72.43, 190.37, 198), cajaCad(x, x + 25.4, -72.18, -63.1, 190.37, 233.25),
      cajaCad(x, x + 25.4, 63.3, 72.43, 190.37, 233.25));
  }
  malla(unir(piezas), negro);
  const ejes = [
    cilindro(0, 272.17, 23.26, -54.91, 54.91, 32), cilindro(441.95, 272.17, 20.1, -54.91, 54.91, 32),       // piñón y rodillo
    cilindro(0, 272.17, 7.76, -55.7, 55.7), cilindro(441.95, 272.17, 6.27, -55.7, 55.7),                     // ejes
    cilindro(0, 272.17, 4.87, -74.77, -49.35), cilindro(0, 272.17, 4.87, 49.35, 74.77),                     // muñones
    cilindro(441.95, 272.17, 3.98, -74.77, -49.35), cilindro(441.95, 272.17, 3.98, 49.35, 74.77),
    cilindro(0, 272.17, 11, -63.11, -56.09), cilindro(0, 272.17, 11, 56.09, 63.11),                         // baleros 627ZZ
    cilindro(441.95, 272.17, 11, -63.11, -56.09), cilindro(441.95, 272.17, 11, 56.09, 63.11),
  ];
  malla(unir(ejes), negroSuave);

  /* ---------- Eslabones blancos (68 mallas que comparten una sola geometría) ---------- */
  const geoEslabon = geometriaEslabon();
  const eslabones = RUTA.map(() => { const m = new THREE.Mesh(geoEslabon, blanco); belt.add(m); return m; });
  function ponerEslabones(shift) {
    const n = RUTA.length, u = shift / PITCH;
    for (let i = 0; i < n; i++) {
      const t = (((i + u) % n) + n) % n;
      const a = Math.floor(t), f = t - a, p = RUTA[a], q = RUTA[(a + 1) % n];
      const da = Math.atan2(Math.sin(q[2] - p[2]), Math.cos(q[2] - p[2]));
      eslabones[i].position.set(p[0] + (q[0] - p[0]) * f, p[1] + (q[1] - p[1]) * f, 0);
      eslabones[i].rotation.z = p[2] + da * f;
    }
  }
  ponerEslabones(0);

  /* ---------- Plataforma de depósito (negra) y cubo ---------- */
  const pieza = (parent, s, c, m) => { const k = new THREE.Mesh(new THREE.BoxGeometry(...s), m); k.position.set(...c); parent.add(k); return k; };
  pieza(fixture, [.15, .034, .135], [0, -.017, 0], negro);
  pieza(fixture, [.12, .012, .105], [0, -.002, 0], negroSuave);
  const cubeMat = new THREE.MeshStandardMaterial({ color: 0xe11d2a, roughness: .5 });
  const cube = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), cubeMat);
  cube.scale.setScalar(.046);
  scene.add(cube, belt, fixture);
  belt.visible = fixture.visible = cube.visible = false;

  const COLORES = { rojo: 0xe11d2a, verde: 0x2fbf5b, azul: 0x2f6fe0, amarillo: 0xf2c418 };
  const colorDe = (nombre = '') => {
    const k = Object.keys(COLORES).find((c) => nombre.toLowerCase().includes(c));
    return k ? COLORES[k] : 0xf2a84f;
  };
  const v = new THREE.Vector3();

  return {
    layout(pick, drop, base, feedFirst = false) {
      const anchor = feedFirst ? pick : drop;
      const platform = feedFirst ? drop : pick;
      const axis = anchor.clone().sub(base); axis.y = 0;
      if (axis.lengthSq() < .001) axis.set(1, 0, 0);
      axis.normalize();
      if (feedFirst) axis.negate();
      belt.rotation.y = -Math.atan2(axis.z, axis.x);
      belt.position.copy(anchor).addScaledVector(axis, feedFirst ? -END : -START);
      belt.position.y = Math.max(.035, anchor.y - .023);
      fixture.position.copy(platform);
      fixture.position.y = Math.max(.02, platform.y - .023);
      belt.updateMatrixWorld(true);
    },
    /**
     * o.show: mostrar banda · o.piece: 'pinza' | 'banda' | 'destino' | 'origen' | null
     * o.tip: punta de la pinza (mundo) · o.shift: avance de los eslabones (m)
     * o.cube: {x,z,size,name} del cubo visto por la cámara (m, respecto al punto de toma)
     * o.progress: 0..1 avance sobre la banda (simulación)
     */
    set(o) {
      belt.visible = fixture.visible = !!o.show;
      ponerEslabones(o.shift || 0);
      let visible = false;
      const size = o.cube?.size || o.cube0?.size || .046;
      cube.scale.setScalar(size);
      const nombre = (o.cube?.name || o.cube0?.name || o.name || 'rojo').toLowerCase();
      const rgb = o.cube?.rgb || o.cube0?.rgb;
      // Colores base con su tono nítido; cualquier otro cubo (p. ej. morado) se pinta con el color real que enseñaste.
      cubeMat.color.setHex(Object.keys(COLORES).some((k) => nombre.includes(k)) || !rgb ? colorDe(nombre) : parseInt(rgb.slice(1), 16));
      if (o.show && o.piece === 'pinza' && o.tip) {
        cube.position.copy(o.tip); visible = true;
      } else if (o.show && o.piece === 'banda') {
        if (o.cube) {
          const x = Math.max(.03, Math.min(.43, END + o.cube.x));
          const z = Math.max(-.045, Math.min(.045, o.cube.z));
          cube.position.copy(belt.localToWorld(v.set(x, size / 2 + .0005, z))); visible = true;
        } else if (o.progress != null) {
          const x0 = o.cube0 && o.cube0.x != null ? Math.max(.03, Math.min(END, END + o.cube0.x)) : START;
          const z0 = Math.max(-.045, Math.min(.045, o.cube0?.z || 0)) * (1 - o.progress);
          cube.position.copy(belt.localToWorld(v.set(x0 + (END - x0) * o.progress, size / 2 + .0005, z0))); visible = true;
        }
      } else if (o.show && (o.piece === 'destino' || o.piece === 'origen')) {
        cube.position.copy(fixture.position).add(v.set(0, size / 2 + .004, 0)); visible = true;
      }
      cube.visible = visible;
    },
    /** Posición del cubo (0..1) a lo largo de la banda, para la barra de avance */
    avanceDe(cubo) {
      return cubo ? Math.max(0, Math.min(1, (END + cubo.x - START) / (END - START))) : 0;
    },
    START, END,
    bounds(box) {
      if (belt.visible) box.expandByObject(belt);
      if (fixture.visible) box.expandByObject(fixture);
    },
    visible: () => belt.visible,
  };
}
