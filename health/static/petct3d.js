// 3D-модель очагов ПЭТ/КТ: эллипсоиды по размерам из протоколов (по мотивам pet-ct-3d).
// Старые исследования — полупрозрачные, последнее — сплошное.
(() => {
  const MODEL = JSON.parse(document.getElementById("model-data").textContent);
  const PALETTE = [0xd85a30, 0xba7517, 0x8a8a2a, 0x3a8fb7, 0x1d9e75];
  const colorOf = (i, n) => PALETTE[Math.max(0, PALETTE.length - n + i)];
  const el = document.getElementById("view");
  const dark = matchMedia("(prefers-color-scheme: dark)").matches;
  const r = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  r.setPixelRatio(devicePixelRatio);
  el.appendChild(r.domElement);
  const scene = new THREE.Scene();
  const cam = new THREE.PerspectiveCamera(40, 1, 1, 3000);
  scene.add(new THREE.AmbientLight(0xffffff, 0.6));
  const dl = new THREE.DirectionalLight(0xffffff, 0.7);
  dl.position.set(150, 200, 250);
  scene.add(dl);
  const root = new THREE.Group();
  scene.add(root);
  let content = new THREE.Group();
  root.add(content);
  let groups = [], vis = [], dist = 300, rx = 0.35, ry = -0.6;

  function ellipsoid(sx, sy, sz, c, last, early) {
    const out = new THREE.Group();
    const mat = last
      ? new THREE.MeshPhongMaterial({ color: c, shininess: 40 })
      : new THREE.MeshPhongMaterial({ color: c, transparent: true, opacity: early ? 0.18 : 0.35, depthWrite: false });
    const m = new THREE.Mesh(new THREE.SphereGeometry(0.5, 64, 40), mat);
    m.scale.set(sx, sy, sz);
    out.add(m);
    if (!last) {
      const w = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.SphereGeometry(0.5, 18, 12)),
        new THREE.LineBasicMaterial({ color: c, transparent: true, opacity: 0.45 }));
      w.scale.set(sx, sy, sz);
      out.add(w);
    }
    return out;
  }

  function build(k) {
    root.remove(content);
    content = new THREE.Group();
    root.add(content);
    const items = MODEL[k].items, n = items.length;
    groups = []; vis = items.map(() => true);
    let maxY = 0, maxW = 0;
    items.forEach((it, i) => {
      const [ap, tr, cc] = it.dims;
      maxY = Math.max(maxY, cc); maxW = Math.max(maxW, tr, ap);
      const g = ellipsoid(tr, cc, ap, colorOf(i, n), i === n - 1, i === 0 && n > 2);
      groups.push(g); content.add(g);
    });
    const size = Math.ceil(Math.max(maxW, maxY) / 10) * 10 + 40;
    const grid = new THREE.GridHelper(size, size / 10, dark ? 0x555555 : 0xbbbbbb, dark ? 0x333333 : 0xdddddd);
    grid.position.y = -maxY / 2 - 8;
    content.add(grid);
    dist = size * 2.1;
    const legend = document.getElementById("legend");
    legend.innerHTML = "";
    items.forEach((it, i) => {
      const label = document.createElement("label");
      const cb = document.createElement("input");
      cb.type = "checkbox"; cb.checked = true;
      cb.addEventListener("change", () => { groups[i].visible = cb.checked; draw(); });
      const dot = document.createElement("span");
      dot.className = "dot";
      dot.style.background = "#" + colorOf(i, n).toString(16).padStart(6, "0");
      label.append(cb, " ", dot, `${it.date} — ${it.size || ""}${it.guessed ? " (условно)" : ""}`);
      legend.append(label);
    });
    draw();
  }

  function draw() {
    cam.position.set(0, 0, dist); cam.lookAt(0, 0, 0);
    root.rotation.set(rx, ry, 0);
    r.render(scene, cam);
  }
  function resize() {
    const w = el.clientWidth, h = el.clientHeight;
    r.setSize(w, h); cam.aspect = w / h; cam.updateProjectionMatrix(); draw();
  }
  new ResizeObserver(resize).observe(el);

  let drag = null;
  el.addEventListener("pointerdown", (e) => { drag = [e.clientX, e.clientY]; el.setPointerCapture(e.pointerId); el.style.cursor = "grabbing"; });
  el.addEventListener("pointermove", (e) => {
    if (!drag) return;
    ry += (e.clientX - drag[0]) * 0.01; rx += (e.clientY - drag[1]) * 0.01;
    rx = Math.max(-1.57, Math.min(1.57, rx)); drag = [e.clientX, e.clientY]; draw();
  });
  el.addEventListener("pointerup", () => { drag = null; el.style.cursor = "grab"; });
  el.addEventListener("wheel", (e) => { e.preventDefault(); dist = Math.max(80, Math.min(1200, dist * (1 + e.deltaY * 0.001))); draw(); }, { passive: false });
  const VIEWS = { front: [0, 0], top: [Math.PI / 2, 0], side: [0, -Math.PI / 2], iso: [0.35, -0.6] };
  document.querySelectorAll("[data-v]").forEach((b) => b.addEventListener("click", () => { [rx, ry] = VIEWS[b.dataset.v]; draw(); }));
  document.getElementById("focus").addEventListener("change", (e) => build(+e.target.value));
  build(0);
})();
