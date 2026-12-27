// The animations on /guide. Each entry of `make(kit)` builds one scene and returns it with:
//   update(t, dt, look)  t = seconds since the scene (or its current mode) started
//   set(key, value)      a button or slider changed (state also lands in S.state)
//   poster               the moment to show when animation is off
//   loop                 seconds before t starts again
// kit is passed in, not imported, so guide.js can version both files' URLs together.
export function make(k) {
  const {T, C, at, ball, cardTex, clamp, cutPath, cutter, cyl, domes, face, flat, glass, group, holoMat, hop, lay, LAYOUT,
    leaf, lerp, mesh, onSheet, pop, printer, applicator, rbox, ribbon, rng, scissors, seg, sheetMat, sheetPath, sheetTex,
    slab, stage, sticker, strip, sunny, toon, canvasTex} = k;
  const u = m => m.material.userData.u;
  const TAU = Math.PI * 2;
  const v3 = new T.Vector3(), m4 = new T.Matrix4();

  // ------------------------------------------------------------------- hero

  /** The front of the house is one big sticker. Peel it and the lab is inside. */
  function hero() {
    const W = 8.6, H = 3.9, RISE = 3.1, D = 3.6;
    const S = stage({at: [0, 3.35, 0], fit: [10.4, 8.3], az: 0.12, el: 0.16});
    const wallTex = canvasTex(512, 256, (c, w, h) => {
      c.fillStyle = "#fff1d2"; c.fillRect(0, 0, w, h); c.fillStyle = "#f6d9a4";
      for (let y = 0; y < 8; y++) for (let x = 0; x < 16; x++) { c.beginPath(); c.arc(x * 32 + (y % 2) * 16 + 8, y * 32 + 16, 4, 0, 7); c.fill(); }
    });
    const shell = group(
      at(rbox(W + 0.5, 0.24, D + 0.4, 0.1, C.kraft), 0, 0, 0),
      at(rbox(W, 0.2, D, 0.08, C.kraft), 0, H, 0),
      at(rbox(0.22, H, D, 0.08, C.cream), -W / 2 + 0.1, H / 2, 0),
      at(rbox(0.22, H, D, 0.08, C.cream), W / 2 - 0.1, H / 2, 0),
    );
    const back = new T.Mesh(new T.PlaneGeometry(W, H), toon(C.white, {map: wallTex})); back.receiveShadow = true;
    const gable = new T.Mesh(new T.ShapeGeometry(new T.Shape([[-W / 2, 0], [W / 2, 0], [0, RISE]].map(p => new T.Vector2(...p)))), toon(0xffd9b8, {side: T.DoubleSide}));
    shell.add(at(back, 0, H / 2, -D / 2 + 0.05), at(gable, 0, H, -D / 2 + 0.05));
    const slope = Math.hypot(W / 2 + 0.5, RISE), ang = Math.atan2(RISE, W / 2 + 0.2);
    for (const s of [-1, 1]) {
      const r = rbox(slope + 0.35, 0.26, D + 0.5, 0.1, C.tomato); r.rotation.z = -s * ang;
      shell.add(at(r, s * (W / 4 + 0.12), H + RISE / 2 + 0.12, 0));
    }
    shell.add(at(rbox(0.7, 1.5, 0.7, 0.08, C.tomato), 2.6, H + 2.2, -0.6));
    shell.traverse(o => { o.castShadow = false; }); // keep the rooms bright
    S.scene.add(shell);

    const p = printer(); p.scale.setScalar(0.92); at(p, -2.25, 0.12, 0);
    const paper = strip(2.1, 2.97, sheetMat(sheetTex("print"))); p.add(paper);
    const c = cutter(); c.scale.setScalar(0.82); at(c, 2.15, 0.12, 0.1);
    const a = applicator(); a.scale.setScalar(0.82); at(a, -1.05, H + 0.1, 0.4); a.rotation.y = 0.18;
    const films = group(); // a few sheets of clear film, fanned out
    for (let i = 0; i < 4; i++) { const f = slab(1.25, 0.03, 1.5, glass(C.film, 0.45), {shadow: false}); f.rotation.y = 0.25 - i * 0.14; films.add(at(f, 0, i * 0.09, 0)); }
    at(films, 1.35, H + 0.15, 0.35);
    const cat = sticker("cat", 0.52); at(cat, 0.15, H + 1.75, -0.6);
    const stacks = group(); [C.white, C.mint, C.white, C.sun].forEach((col, i) => stacks.add(at(rbox(1.0, 0.07, 1.3, 0.02, col, {ink: 0.012}), 0, i * 0.075, 0)));
    at(stacks, 2.65, H + 0.15, 0.6);
    S.scene.add(p, c, a, films, cat, stacks);

    // The facade: a house-shaped picture that curls away.
    const fw = W + 1.2, fh = H + RISE + 0.7;
    const px = x => (x + fw / 2) * 100, py = y => (fh - y) * 100;
    const front = canvasTex(fw * 100, fh * 100, (g, w, h) => {
      const house = grow => { g.beginPath(); [[-W / 2, 0], [W / 2, 0], [W / 2, H], [W / 2 + 0.35, H], [0, H + RISE + 0.35], [-W / 2 - 0.35, H], [-W / 2, H]].forEach(([x, y], i) => g[i ? "lineTo" : "moveTo"](px(x), py(y + 0.12))); g.closePath(); g.lineJoin = "round"; if (grow) { g.lineWidth = grow; g.stroke(); } g.fill(); };
      g.fillStyle = g.strokeStyle = "#fff"; house(24);
      g.fillStyle = "#fff6e0"; g.strokeStyle = "#23263a"; house(8);
      g.save(); g.clip();
      g.fillStyle = "#e8553e"; g.beginPath(); g.moveTo(px(-W / 2 - 0.5), py(H)); g.lineTo(px(0), py(H + RISE + 0.6)); g.lineTo(px(W / 2 + 0.5), py(H)); g.fill();
      g.fillStyle = "#23263a"; g.fillRect(0, py(H), w, 8);
      g.restore();
      const box = (x, y, bw, bh, col, r = 18) => { g.fillStyle = col; g.strokeStyle = "#23263a"; g.lineWidth = 8; g.beginPath(); g.roundRect(px(x), py(y), bw * 100, bh * 100, r); g.fill(); g.stroke(); };
      for (const x of [-3.5, 1.9]) { box(x, 3.0, 1.6, 1.5, "#a9ddd2"); g.fillRect(px(x + 0.8) - 4, py(3.0), 8, 150); g.beginPath(); g.moveTo(px(x), py(2.25)); g.lineTo(px(x + 1.6), py(2.25)); g.stroke(); }
      box(-0.8, 2.5, 1.6, 2.4, "#2fa39a", 70); g.fillStyle = "#f7c948"; g.beginPath(); g.arc(px(0.5), py(1.2), 11, 0, 7); g.fill();
      box(-1.9, 3.55, 3.8, 0.72, "#f7c948", 22);
      g.fillStyle = "#23263a"; g.font = "900 46px ui-rounded, 'SF Pro Rounded', Nunito, 'Varela Round', system-ui, sans-serif"; g.textAlign = "center"; g.textBaseline = "middle";
      g.fillText("STICKER LAB", px(0), py(3.18));
      g.translate(px(0), py(H + 1.35)); g.scale(82, 82); k.paintSticker(g, "star");
    });
    const facade = leaf(fw, fh, sheetMat(front, {alphaTest: 0.5, back: 0xe4ebf2}), {n: 48});
    facade.material.onBeforeCompile = (prev => s => { prev(s); s.fragmentShader = s.fragmentShader.replace("art = vec4(uBack, 1.0)", "art = vec4(uBack, art.a)"); })(facade.material.onBeforeCompile);
    facade.material.customProgramCacheKey = () => "facade";
    facade.castShadow = facade.receiveShadow = false; at(facade, 0, fh / 2 - 0.12, D / 2 + 0.25); S.scene.add(facade);

    // Everyone introduces themselves in turn.
    const cast = [
      [p, "Printer", "#printer", "I put the art on", [0, 1.55, 1.2]],
      [a, "Roller", "#roller", "I squash bubbles", [0, 1.1, 0.5]],
      [films, "Laminate", "#laminate", "I keep water out", [-0.25, 1.4, 0]],
      [stacks, "Sticker paper", "#paper", "I'm the sticky one", [0.1, 0.55, 0.3]],
      [c, "Cutter", "#cutter", "I follow the line", [0, 1.65, 0.4]],
    ];
    cast.forEach(([o, name, href, sub, off], i) => {
      o.userData.y = o.position.y;
      S.label(() => (S.labels[i].active() ? sub : name), o, {off, href, name, when: () => S.t > 2.5 + i * 0.12});
      S.labels[i].active = () => S.t > 4 && Math.floor((S.t - 4) / 2.6) % cast.length === i;
    });
    S.pick = cast.map(([o, , href]) => [o, href]);
    const poke = cast.map(() => -9);
    S.poke = i => { poke[i] = S.t; };
    const path = sheetPath();
    S.poster = 5; S.loop = Infinity;
    S.update = (t, dt, look) => {
      const peel = seg(t, 0.7, 2.7);
      facade.visible = peel < 1;
      if (facade.visible) facade.curl(-2.45 + Math.PI, lerp(6.4, -7.5, peel), 0.75);
      facade.position.x = -seg(t, 2.0, 2.8) * 4; facade.position.y = fh / 2 - 0.12 + seg(t, 2.0, 2.8) * 3;
      cast.forEach(([o], i) => {
        const turn = (t - 4) / 2.6, mine = t > 4 && Math.floor(turn) % cast.length === i ? (turn % 1) * 2.6 : 9;
        const j = hop(mine, 0, 0.45) + 0.5 * hop(mine, 0.45, 0.75) + hop(t - poke[i], 0, 0.45);
        o.position.y = o.userData.y + j * 0.32;
      });
      const cyc = (t + 1) % 9;
      paper.place(lerp(p.START, 0.95, seg(cyc, 0, 5) * (1 - seg(cyc, 8, 9))), p.path);
      u(paper).uReveal.value = 1;
      const q = path[Math.floor(t * 55) % path.length]; c.go(q[0], -q[1]); c.blade(q.jump);
      c.beam.visible = false;
      a.turn(t * 1.4);
      cat.rotation.z = Math.sin(t * 2.2) * 0.12; cat.rotation.y = look.x * 0.4;
      for (const f of [p.face, c.face, a.face]) f.tick(t, look);
    };
    return S;
  }

  // ------------------------------------------------------------- ink on paper

  /** Three slices of paper, three ways to colour them; then a splash and a sunny year. */
  function inks() {
    const S = stage({at: [0, 1.75, 0], fit: [9.5, 6.0], az: 0.0, el: 0.42});
    const X = [-3.1, 0, 3.1], BW = 2.8, BD = 2.6, COAT = 1.1, BASE = 0.75, TOP = COAT + BASE;
    const cols = [C.cyan, C.magenta, C.yellow], dots = [-0.88, 0, 0.88], R = 0.42, Z = BD / 2;
    for (const x of X) S.scene.add(at(slab(BW, BASE, BD, C.kraft), x, BASE / 2, 0), at(slab(BW, COAT, BD, C.white), x, BASE + COAT / 2, 0));

    const rgb = (c, a) => { const q = new T.Color(c); q.convertLinearToSRGB(); return `rgb(${q.r * 255 | 0} ${q.g * 255 | 0} ${q.b * 255 | 0} / ${a})`; };
    // Dye lives inside the coating: paint it on the front (cut) face and the top.
    const fTex = canvasTex(560, 220, () => {}), tTex = canvasTex(560, 520, () => {});
    const overlay = tex => new T.MeshBasicMaterial({map: tex, transparent: true, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -2});
    const fP = at(new T.Mesh(new T.PlaneGeometry(BW, COAT), overlay(fTex)), X[0], BASE + COAT / 2, Z + 0.006);
    const tP = at(lay(new T.Mesh(new T.PlaneGeometry(BW, BD), overlay(tTex))), X[0], TOP + 0.006, 0);
    S.scene.add(fP, tP);
    let last = "";
    function dye(soak, wet, sun) {
      const key = [soak.map(x => x.toFixed(2)), wet.toFixed(2), sun.toFixed(2)].join();
      if (key === last) return; last = key;
      const paint = (tex, h, cy, ry0, ry1) => tex.redraw((c, w) => {
        c.clearRect(0, 0, w, h); c.globalCompositeOperation = "multiply";
        dots.forEach((x, i) => {
          if (soak[i] < 0.02) return;
          const rx = (R * (0.6 + 0.5 * soak[i]) + wet * 0.55) * 200, ry = (ry0 * soak[i] + ry1 * wet) * 200;
          c.save(); c.translate((x + BW / 2) * 200, cy); c.scale(rx, ry);
          const g = c.createRadialGradient(0, 0, 0, 0, 0, 1), a = (0.95 - 0.35 * wet) * (1 - 0.78 * sun);
          g.addColorStop(0, rgb(cols[i], a)); g.addColorStop(0.72 - 0.5 * wet, rgb(cols[i], a * 0.85)); g.addColorStop(1, rgb(cols[i], 0));
          c.fillStyle = g; c.fillRect(-1, -1, 2, 2); c.restore();
        });
      });
      paint(fTex, 220, 0, 0.78, 0.2); paint(tTex, 520, 520, R * 1.08, 0.7);
    }

    // Pigment and toner are solid grains on top.
    const N = 60, r = rng(5);
    const grains = (geo, mat) => { const m = new T.InstancedMesh(geo, mat, N * 3); m.castShadow = true; m.frustumCulled = false; S.scene.add(m); return m; };
    const pig = grains(new T.SphereGeometry(0.085, 10, 8), toon(C.white)), ton = grains(new T.IcosahedronGeometry(0.085, 0), toon(C.white));
    const spots = Array.from({length: N * 3}, (_, i) => {
      const a = Math.PI + r() * Math.PI, d = Math.sqrt(r()) * R;
      return {i: Math.floor(i / N), x: dots[Math.floor(i / N)] + Math.cos(a) * d, z: Z - 0.03 + Math.sin(a) * d, y: (1 - d / R) * 0.26 * r() + 0.045, w: r(), dx: (r() - 0.5) * 0.5, dz: r() * 0.4};
    });
    const cc = new T.Color(), pale = new T.Color(0xfdf6ea);
    const fused = dots.map((x, i) => {
      const d = new T.ExtrudeGeometry(new T.Shape(Array.from({length: 25}, (_, j) => new T.Vector2(Math.cos(j / 24 * Math.PI) * R * 1.04, Math.sin(j / 24 * Math.PI) * R * 1.04))), {depth: 0.1, bevelEnabled: false});
      const m = lay(mesh(d, toon(cols[i]), {ink: 0})); at(m, X[2] + x, TOP, Z); S.scene.add(m); return m;
    });
    const fuser = at(cyl(0.34, BD + 0.5, 0xff7a4d, {axis: "z", rim: 0.05}), 0, TOP + 0.42, 0.05); S.scene.add(fuser);
    const glow = at(lay(new T.Mesh(new T.PlaneGeometry(0.9, BD), flat(0xff6a3a, {transparent: true, opacity: 0.3, depthWrite: false}))), 0, TOP + 0.015, 0); S.scene.add(glow);

    // Falling ink drops (dye and pigment), then the splash and the sun.
    const drops = [0, 1].flatMap(b => dots.map((x, i) => { const m = ball(0.2, cols[i], {ink: 0.022}); at(m, X[b] + x, 0, Z - 0.12); S.scene.add(m); return m; }));
    const water = X.map(x => { const m = ball(0.42, C.sky); at(m, x, 0, 0.3); S.scene.add(m); return m; });
    const puddle = domes(X.map(x => [x, TOP + 0.01, 0.35, 1.0]), glass(C.sky, 0.42)); S.scene.add(puddle);
    const sun = sunny(0.5); S.scene.add(sun);

    const say = {
      print: ["Dye soaks in", "Pigment sits on top", "Toner melts on"],
      water: ["Dye runs", "Pigment mostly stays", "Toner stays"],
      sun: ["Dye fades first", "Pigment lasts", "Toner lasts"],
    };
    X.forEach((x, i) => S.label(() => say[S.state.mode || "print"][i], [x, -0.12, Z + 0.35]));
    S.labels.forEach(l => { l.below = true; });
    S.modes = {print: [4.4, 7.5], water: [4.6, 8], sun: [4.8, 8]};
    S.update = (t, dt, look) => {
      const mode = S.state.mode || "print", pr = mode === "print";
      const land = i => (pr ? t - 0.75 - i * 0.28 : 9);
      drops.forEach((m, n) => { const i = n % 3, k = clamp((t - 0.25 - i * 0.28) / 0.5); m.visible = pr && k > 0 && k < 1; m.position.y = lerp(4.6, TOP, k * k); });
      const wet = mode === "water" ? seg(t, 1.1, 4.4) : 0, fade = mode === "sun" ? seg(t, 1.2, 4.6) : 0;
      dye([0, 1, 2].map(i => seg(land(i), 0, 1.3)), wet, fade);
      const roller = pr ? lerp(-2.1, 2.1, clamp((t - 2.1) / 1.6)) : 2.1;
      fuser.visible = glow.visible = pr && t > 1.8 && t < 3.9;
      fuser.position.x = glow.position.x = X[2] + roller; fuser.rotation.z = -roller / 0.34;
      spots.forEach((s, n) => {
        const l = seg(land(s.i), -0.03, 0.25 + s.w * 0.2), shown = land(s.i) > -0.03 ? 1 : 0;
        m4.makeScale(shown, shown, shown); m4.setPosition(X[1] + lerp(dots[s.i], s.x + s.dx * wet * 0.12, l), TOP + s.y, lerp(Z - 0.12, s.z, l));
        pig.setMatrixAt(n, m4); pig.setColorAt(n, cc.set(cols[s.i]).lerp(pale, fade * 0.14));
        const f = pr ? seg(t, 0.3 + s.w * 0.6, 0.9 + s.w * 0.6) : 1, melt = clamp((roller - (s.x - 0.25)) / 0.3);
        const sh = f > 0 && melt < 1 ? 1 : 0;
        m4.makeScale(sh, sh * (1 - 0.6 * melt), sh); m4.setPosition(X[2] + s.x + s.dx * (1 - f), TOP + s.y * (1 - 0.7 * melt) + (1 - f) * 1.9, s.z - s.dz * (1 - f));
        ton.setMatrixAt(n, m4); ton.setColorAt(n, cc.set(cols[s.i]));
      });
      for (const m of [pig, ton]) { m.instanceMatrix.needsUpdate = true; m.instanceColor.needsUpdate = true; }
      fused.forEach((m, i) => { const q = clamp((roller - dots[i]) / 0.35); m.visible = q > 0; m.scale.set(0.8 + 0.2 * q, 0.8 + 0.2 * q, 1); m.material.color.set(cols[i]).lerp(pale, fade * 0.12); });
      water.forEach((m, i) => { const q = clamp((t - 0.35 - i * 0.12) / 0.5); m.visible = mode === "water" && q < 1; m.position.y = lerp(5.2, TOP + 0.1, q * q); m.scale.set(1 - 0.15 * q, 1 + 0.35 * q, 1 - 0.15 * q); });
      X.forEach((_, i) => puddle.size(i, mode === "water" ? pop(t, 0.85 + i * 0.12, 1.3 + i * 0.12) * (1 - seg(t, 4.6, 6)) : 0, 0.22));
      sun.visible = mode === "sun"; at(sun, lerp(-3.8, 3.4, clamp(t / 6)), 3.6 + Math.sin(clamp(t / 6) * Math.PI) * 0.35, -0.6); sun.tick(t, look);
    };
    return S;
  }

  // ------------------------------------------------------- inside the printers

  function printers() {
    const S = stage({at: [0, 0.85, 0.35], fit: [5.4, 3.9], az: 0.62, el: 0.42});
    const box = new T.BoxGeometry(3.4, 1.75, 2.5);
    const shell = at(new T.Mesh(box, glass(C.cream, 0.16, {side: T.DoubleSide})), 0, 0.95, 0);
    shell.add(new T.LineSegments(new T.EdgesGeometry(box), new T.LineBasicMaterial({color: C.ink})));
    S.scene.add(shell, at(rbox(3.4, 0.12, 2.5, 0.04, C.cream), 0, 0.12, 0));
    const PY = 0.5, mat = sheetMat(sheetTex("print")), paper = strip(2.1, 2.97, mat, {n: 8}); S.scene.add(paper);
    const path = s => [PY - 0.36 * seg(s, 1.3, 2.6), s];

    const jet = group(at(cyl(0.05, 3.2, C.steel, {axis: "x", ink: 0.014}), 0, 1.12, 0));
    const head = group(at(rbox(1.0, 0.36, 0.52, 0.08, C.dark), 0, 0.98, 0));
    [C.cyan, C.magenta, C.yellow, 0x2b2b33].forEach((c, i) => head.add(at(rbox(0.2, 0.34, 0.42, 0.05, c, {ink: 0.014}), -0.345 + i * 0.23, 1.28, 0)));
    const f1 = at(face(0.5), 0, 0.98, 0.27); head.add(f1);
    const sprays = Array.from({length: 16}, (_, i) => { const m = ball(0.026, [C.cyan, C.magenta, C.yellow, C.ink][i % 4], {ink: 0}); head.add(m); return m; });
    jet.add(head);

    const las = group();
    const drum = at(cyl(0.36, 2.4, C.teal, {axis: "x", rim: 0.04}), 0, PY + 0.37, -0.35);
    for (let i = 0; i < 4; i++) { const a = i * TAU / 4, b = mesh(new T.BoxGeometry(2.2, 0.012, 0.05), flat(0x8fd6cd), {ink: 0, shadow: false}); b.rotation.x = -a; drum.add(at(b, 0, Math.cos(a) * 0.358, -Math.sin(a) * 0.358)); }
    const toner = at(rbox(2.4, 0.34, 0.46, 0.1, C.dark), 0, 1.5, -0.1);
    const f2 = at(face(0.55), 0, 1.5, 0.14);
    const src = at(rbox(0.4, 0.26, 0.3, 0.06, C.tomato), 0, 1.55, -0.95);
    const beam = mesh(new T.BoxGeometry(0.03, 0.03, 1), flat(0xff2a2a), {ink: 0, shadow: false});
    const hot = [at(cyl(0.2, 2.4, 0xff7a4d, {axis: "x", rim: 0.03}), 0, PY + 0.205, 0.72), at(cyl(0.2, 2.4, C.grey, {axis: "x", rim: 0.03}), 0, PY - 0.205, 0.72)];
    las.add(drum, toner, f2, src, beam, ...hot);
    S.scene.add(jet, las);

    const ij = () => S.state.type !== "laser";
    S.label("Print head sprays tiny drops", head, {off: [0, 1.5, 0], when: ij});
    S.label("Laser draws on the drum", src, {off: [0, 0.2, 0], when: () => !ij()});
    S.label("Hot fuser melts the toner", hot[0], {off: [0.7, 0.15, 0.2], when: () => !ij()});
    S.modes = {inkjet: [4.2, 9], laser: [3.4, 7]}; S.modeKey = "type";
    S.update = (t, dt, look) => {
      const i = ij(); jet.visible = i; las.visible = !i;
      if (i) {
        const rows = 13, q = clamp((t - 0.4) / 7) * rows, row = Math.floor(q), fr = q - row;
        const x = (row % 2 ? 1 : -1) * lerp(-1, 1, seg(fr, 0, 0.8)) * 1.02; head.position.x = x;
        const lead = lerp(-0.1, 2.95, (row + seg(fr, 0.8, 1)) / rows); paper.place(lead + seg(t, 7.6, 8.4) * 1.2, path);
        u(paper).uReveal.value = clamp(lead / 2.97);
        sprays.forEach((m, n) => { const w = (t * 5 + n * 0.37) % 1; at(m, -0.38 + (n % 8) * 0.108, lerp(0.8, PY, w), ((n * 7) % 5 - 2) * 0.05); m.visible = fr < 0.8 && q < rows; });
      } else {
        const lead = lerp(-1.3, 4.1, clamp((t - 0.3) / 5.6)); paper.place(lead, path);
        u(paper).uReveal.value = clamp((lead + 0.35) / 2.97);
        drum.rotation.x = -lead / 0.36; hot[0].rotation.x = -lead / 0.2; hot[1].rotation.x = lead / 0.2;
        const bx = Math.sin(t * 9) * 0.95, from = v3.set(0, 1.5, -0.95).clone(), to = new T.Vector3(bx, PY + 0.55, -0.68);
        beam.position.copy(from).lerp(to, 0.5); beam.lookAt(to); beam.scale.z = from.distanceTo(to); beam.visible = lead > -0.9 && lead < 2.8;
      }
      f1.tick(t, look); f2.tick(t, look);
    };
    return S;
  }

  // -------------------------------------------------------------- sticker paper

  function paper() {
    const S = stage({at: [0.15, 1.3, 0], fit: [6.0, 4.7], az: 0.55, el: 0.42});
    const Q = 2.9;
    const liner = rbox(Q, 0.07, Q, 0.02, C.kraft), glue = rbox(Q, 0.05, Q, 0.02, 0xffd94f);
    const opaque = cardTex("cat", {r: 0.66}), clearT = cardTex("cat", {paper: null, r: 0.66, cut: false});
    const top = lay(leaf(Q, Q, sheetMat(opaque, {back: 0xffe48a}), {n: 40}));
    const see = lay(leaf(Q, Q, sheetMat(clearT, {back: 0xffe48a, transparent: true, alphaTest: 0.02}), {n: 1}));
    const filmy = lay(new T.Mesh(new T.PlaneGeometry(Q, Q), glass(C.film, 0.4, {side: T.DoubleSide}))); see.add(filmy); filmy.rotation.x = 0; filmy.position.z = -0.01;
    filmy.add(new T.LineSegments(new T.EdgesGeometry(filmy.geometry), new T.LineBasicMaterial({color: C.ink})));
    top.receiveShadow = false;
    S.scene.add(liner, glue, top, see);
    const apart = () => S.t > 1.5 && S.t < 5.6;
    S.label("Face: takes the ink", [Q / 2 - 0.12, 2.52, -Q / 2 + 0.12], {when: apart});
    S.label("Glue", [Q / 2 - 0.12, 1.32, -Q / 2 + 0.12], {when: apart});
    S.label("Backing: peels off", [Q / 2 - 0.12, 0.14, -Q / 2 + 0.12], {when: apart});
    S.modes = {}; S.poster = 3.4; S.loop = 11; S.keepTime = true;
    S.update = t => {
      const kind = S.state.kind || "matte", e = seg(t, 0.8, 1.8) * (1 - seg(t, 5.2, 6));
      at(liner, 0, 0.08, 0); at(glue, 0, 0.15 + e * 1.1, 0);
      const y = 0.19 + e * 2.3, clear = kind === "clear";
      top.visible = !clear; see.visible = clear; at(top, 0, y, 0); at(see, 0, y, 0);
      const peel = seg(t, 6.3, 8) * (1 - seg(t, 9.6, 10.6));
      top.curl(Math.PI / 4, lerp(2.2, 0.15, peel), kind === "vinyl" ? 0.34 : 0.55);
      glue.visible = peel < 0.02 || clear;
      see.position.y += clear ? peel * 0.9 : 0;
      for (const m of [top, see]) { const q = u(m); q.uTime.value = t; q.uGloss.value = {glossy: 1, vinyl: 0.55, holo: 0.7, clear: 0.5}[kind] || 0; q.uHolo.value = kind === "holo" ? 0.9 : 0; }
    };
    return S;
  }

  // -------------------------------------------------------------------- cutting

  function cutMachine() {
    const S = stage({at: [0, 0.55, 0.6], fit: [5.4, 5.0], az: 0.38, el: 0.62});
    const c = cutter(); S.scene.add(c);
    const path = sheetPath(), line = ribbon(path, 0.035, C.tomato), found = ribbon(path, 0.035, 0x23c483);
    line.position.z = 0.008; found.position.z = 0.005; c.sheet.add(found, line);
    const bits = LAYOUT.map(l => { const m = sticker(l.name, l.s / 100), [x, y] = onSheet(l); m.rotation.z = -l.rot; at(m, x, y, 0.01); c.sheet.add(m); return m; });
    const phase = () => (S.t < 2.6 ? 0 : S.t < 9.4 ? 1 : 2);
    S.label("1. Scan: find the black lines", c.car, {off: [0, 1.6, 0], when: () => phase() === 0});
    S.label("2. Cut along each one", c.car, {off: [0, 1.6, 0], when: () => phase() === 1});
    S.label("3. Peel", c.mat, {off: [0, 1.0, 0.2], when: () => phase() === 2});
    S.poster = 6; S.loop = 13;
    S.update = (t, dt, look) => {
      if (t < 2.6) { c.go(-1.25, lerp(2.0, -1.6, seg(t, 0.2, 2.5))); c.blade(true); }
      else if (t < 9.4) {
        const q = clamp((t - 2.8) / 6.4) * (path.length - 1), i = Math.floor(q), a = path[i], b = path[Math.min(i + 1, path.length - 1)], f = q - i;
        c.go(lerp(a[0], b[0], f), -lerp(a[1], b[1], f)); c.blade(!!b.jump);
      } else c.go(lerp(0.55, -1.2, seg(t, 9.4, 10)), lerp(1.05, 1.2, seg(t, 9.4, 10.2)));
      // The bar lights what has passed under it; those outlines turn green.
      c.beam.visible = t > 0.2 && t < 2.5;
      found.draw(clamp((t - 0.7) / 1.6)); found.visible = t < 9.4;
      line.draw(clamp((t - 2.8) / 6.4)); line.visible = t > 2.8 && t < 9.6;
      u(c.sheet).uMix.value = t > 10 ? 1 : 0;
      bits.forEach((m, i) => { const s = seg(t, 10 + i * 0.06, 10.8 + i * 0.06); m.visible = t > 10; m.position.z = 0.012 + s * (0.55 + (i % 3) * 0.12); m.rotation.x = s * (0.5 + 0.1 * Math.sin(t * 2 + i)); });
      c.face.tick(t, look);
    };
    return S;
  }

  function cutters() {
    const M = cutMachine(), S = stage({at: [0, 0.35, 0.15], fit: [5.0, 4.0], az: 0.2, el: 0.85});
    const R = 1.05, map = canvasTex(800, 800, (g, w) => { g.fillStyle = "#fff"; g.fillRect(0, 0, w, w); g.translate(w / 2, w / 2); g.scale(w / 2 / 1.75 * R, w / 2 / 1.75 * R); k.paintSticker(g, "star", {cut: true}); });
    const hole = canvasTex(800, 800, (g, w) => { g.fillStyle = "#fff"; g.fillRect(0, 0, w, w); g.translate(w / 2, w / 2); g.scale(w / 2 / 1.75 * R, w / 2 / 1.75 * R); k.paintSticker(g, "star", {cut: true, art: false}); });
    const card = lay(leaf(3.5, 3.5, sheetMat(map, {map2: hole}), {n: 1})); card.position.y = 0.04; S.scene.add(card);
    const path = cutPath("star").map(([x, y]) => [x * R, -y * R]); path.push(path[0]);
    const cut = ribbon(path, 0.05, C.tomato); cut.position.z = 0.01; card.add(cut);
    const st = sticker("star", R); card.add(st);
    const sc = scissors(); card.add(sc);
    S.label("Turn the paper, not the scissors", [0, 0.1, 1.75], {when: () => S.t < 7});
    S.label("Round corners beat sharp ones", [0, 1.5, 0], {when: () => S.t > 7.6});
    S.update = t => {
      const q = clamp((t - 0.6) / 6.2), i = q * (path.length - 1), a = path[Math.floor(i)], b = path[Math.min(Math.ceil(i), path.length - 1)], f = i % 1;
      const ahead = path[(Math.floor(i) + 4) % (path.length - 1)], x = lerp(a[0], b[0], f), y = lerp(a[1], b[1], f);
      const want = Math.atan2(ahead[1] - y, ahead[0] - x);
      if (S.ang === undefined || q === 0) S.ang = want;
      S.ang += Math.atan2(Math.sin(want - S.ang), Math.cos(want - S.ang)) * 0.2;
      const snip = q > 0 && q < 1 ? 0.13 + 0.12 * Math.sin(t * 16) : 0.25, out = seg(t, 6.9, 7.8);
      sc.rotation.set(0, 0, S.ang); at(sc, x - Math.cos(S.ang) * (0.55 + out * 3), y - Math.sin(S.ang) * (0.55 + out * 3), 0.1 + out); sc.open(snip); sc.visible = out < 1;
      cut.draw(q); cut.visible = t < 7;
      u(card).uMix.value = t > 7 ? 1 : 0; st.visible = t > 7;
      const up = seg(t, 7.2, 8.4); at(st, 0, 0, 0.02 + up * 0.75); st.rotation.x = up * (0.55 + 0.08 * Math.sin(t * 2)); st.rotation.z = up * Math.sin(t * 1.4) * 0.12;
    };
    // One stage, two complete scenes: guide.js asks `current` which to draw.
    return {scenes: {machine: M, scissors: S}, state: {}, modeKey: "tool", modes: {machine: [6, 13], scissors: [4, 11]}, get current() { return this.scenes[this.state.tool || "machine"]; }};
  }

  /** Cross-section with a blade: what "half cut" means. */
  function depth() {
    const S = stage({at: [0, 1.5, 0], fit: [5.7, 4.6], az: 0.32, el: 0.26});
    const layers = [["mat", 0.45, C.mint], ["backing", 0.42, C.kraft], ["glue", 0.24, 0xffd94f], ["paper", 0.36, C.white], ["laminate", 0.24, C.film]];
    const W = 2.4, D = 1.7, halves = {}; let y = 0;
    for (const [n, h, c] of layers) {
      const l = group(at(slab(W, h, D, c), -W / 2 - 0.02, y + h / 2, 0)), r = group(at(slab(W, h, D, c), -W / 2, y + h / 2, 0));
      const whole = at(slab(W * 2 + 0.04, h, D, c), 0, y + h / 2, 0); // until the blade is through this layer
      at(r, W + 0.02, 0, 0); halves[n] = {l, r, whole, y}; y += h; S.scene.add(l, r, whole);
      S.label(n[0].toUpperCase() + n.slice(1), [-W + 0.15, y - h / 2, D / 2 + 0.02], {});
    }
    S.labels.forEach(l => { l.mid = true; });
    const TOP = y, blade = group(at(cyl(0.22, 0.95, C.steel), 0, 1.1, 0), at(rbox(0.62, 0.55, 0.55, 0.14, C.tomato), 0, 1.65, 0));
    const f = at(face(0.6), 0, 1.65, 0.28); blade.add(f);
    const tip = mesh(new T.ConeGeometry(0.12, 0.7, 4), toon(C.dark), {ink: 0.014}); tip.rotation.x = Math.PI; blade.add(at(tip, 0, 0.35, 0)); S.scene.add(blade);
    const notch = new T.Mesh(new T.BufferGeometry(), flat(C.ink, {side: T.DoubleSide})); S.scene.add(notch);
    notch.geometry.setAttribute("position", new T.BufferAttribute(new Float32Array(9), 3)); notch.frustumCulled = false;
    let d = 0.4; S.poster = 2.6; S.loop = 5; S.keepTime = true;
    S.update = (t, dt, look) => {
      d += (((S.state.depth ?? 62) / 100) - d) * Math.min(1, dt * 9 || 1);
      const cutY = TOP - 0.03 - d * 1.6, through = cutY <= halves.backing.y + 0.01, kiss = !through && cutY <= halves.glue.y - 0.005;
      const go = seg(t, 0.2, 1.4), lift = seg(t, 1.6, 2.4) * (1 - seg(t, 4.3, 4.9));
      at(blade, 0, cutY + lift * 0.9, lerp(-D / 2, D / 2 + 0.05, go)); blade.visible = true;
      const p = notch.geometry.attributes.position, wd = 0.06, z = D / 2 + 0.012;
      p.setXYZ(0, -wd, TOP + 0.001, z); p.setXYZ(1, wd, TOP + 0.001, z); p.setXYZ(2, 0, cutY, z); p.needsUpdate = true; notch.visible = go > 0.95 && !kiss && !through;
      for (const n in halves) { const h = halves[n], open = go > 0.95 && cutY <= h.y + 0.01; h.l.visible = h.r.visible = open; h.whole.visible = !open; }
      for (const n of ["glue", "paper", "laminate"]) { const r = halves[n].r; r.rotation.z = kiss ? -lift * 0.3 : 0; r.position.y = kiss ? lift * 0.05 : 0; r.position.x = W + 0.02 + (through ? lift * 0.45 : 0); }
      halves.backing.r.position.x = W + 0.02 + (through ? lift * 0.45 : 0);
      f.tick(t, look);
    };
    return S;
  }

  /** Why the blade should run a little inside the black line. True to the app's defaults: 2 mm of
      white, a 0.35 mm line, and a scan that is 0.2 mm off. 1 mm = 0.24 units. */
  function inset() {
    const S = stage({at: [0.25, 0.2, 0.15], fit: [6.2, 4.7], az: 0, el: 1.05});
    const MM = 0.24, ART = 1.4, IN = ART + 2 * MM, OUT = IN + 0.35 * MM, DRIFT = 0.17 * MM, SPAN = 2.4;
    const map = canvasTex(1200, 1200, (g, w) => {
      const s = w / 2 / SPAN, disc = (r, c) => { g.fillStyle = c; g.beginPath(); g.arc(w / 2, w / 2, r * s, 0, 7); g.fill(); };
      g.fillStyle = "#fff"; g.fillRect(0, 0, w, w); disc(OUT, "#111"); disc(IN, "#fff"); disc(ART, "#2fa39a");
      g.lineWidth = 14; g.strokeStyle = "#23263a"; g.stroke();
      g.translate(w / 2, w / 2); g.scale(s * 0.95, s * 0.95); k.paintSticker(g, "star");
    });
    const uvs = g => { const p = g.attributes.position, uv = g.attributes.uv; for (let i = 0; i < p.count; i++) uv.setXY(i, p.getX(i) / SPAN / 2 + 0.5, p.getY(i) / SPAN / 2 + 0.5); return g; };
    const ring = r => Array.from({length: 97}, (_, i) => { const a = i / 96 * TAU + 1.2; return new T.Vector2(Math.cos(a) * r + DRIFT, Math.sin(a) * r + DRIFT * 0.6); });
    const piece = mesh(new T.BufferGeometry(), sheetMat(map), {ink: 0}), waste = mesh(new T.BufferGeometry(), sheetMat(map), {ink: 0});
    const g = lay(group(waste, piece)); g.position.y = 0.05; S.scene.add(g);
    const mark = group(); g.add(mark);
    const blade = group(at(cyl(0.16, 0.5, C.steel), 0, 0.5, 0), at(rbox(0.6, 0.5, 0.5, 0.14, C.tomato), 0, 0.95, 0)); const f = at(face(0.6), 0, 0.95, 0.26); blade.add(f);
    const tip = mesh(new T.ConeGeometry(0.06, 0.25, 10), toon(C.dark), {ink: 0}); tip.rotation.x = Math.PI; blade.add(at(tip, 0, 0.13, 0)); S.scene.add(blade);
    let built = null, r = OUT, trail = null;
    function build(v) {
      built = v; r = OUT + v * MM;
      piece.geometry.dispose(); waste.geometry.dispose(); trail?.geometry.dispose(); mark.clear();
      piece.geometry = uvs(new T.ShapeGeometry(new T.Shape(ring(r)), 1));
      const sh = new T.Shape([[-SPAN, -SPAN], [SPAN, -SPAN], [SPAN, SPAN], [-SPAN, SPAN]].map(p => new T.Vector2(...p))); sh.holes.push(new T.Path(ring(r)));
      waste.geometry = uvs(new T.ShapeGeometry(sh, 1));
      trail = ribbon(ring(r).map(p => [p.x, p.y]), 0.035, C.tomato); trail.position.z = 0.012; mark.add(trail);
    }
    S.poster = 5.4; S.loop = 7.5;
    S.set = (key, v) => { build(+v); };
    S.update = (t, dt, look) => {
      if (built === null) build(+(S.state.inset ?? -0.5));
      const q = seg(t, 0.4, 3.2), a = q * TAU + 1.2, off = seg(t, 3.6, 4.8), back = seg(t, 6.8, 7.4);
      at(blade, Math.cos(a) * r + DRIFT, 0.05 + off * 0.6, -(Math.sin(a) * r + DRIFT * 0.6)); blade.visible = off < 0.95;
      trail.visible = off < 0.02; trail.draw(q);
      at(waste, 0, 0, 0); waste.position.x = -(off - back) * 7; at(piece, 0, 0, 0.004 + hop(t, 3.6, 6.8) * 0.35);
      f.tick(t, look);
    };
    return S;
  }

  // ------------------------------------------------------------------ lamination

  function laminate() {
    const S = stage({at: [0, 0.2, -0.1], fit: [6.3, 4.6], az: 0, el: 0.95});
    const Q = 2.6, X = [-1.6, 1.6], r = rng(23);
    const wet = (g, w) => { const src = document.createElement("canvas"); src.width = src.height = w; const c = src.getContext("2d"); c.drawImage(g.canvas, 0, 0);
      for (let i = 0; i < 26; i++) { const x = (0.12 + 0.76 * r()) * w, y = (0.12 + 0.7 * r()) * w, s = (0.05 + 0.07 * r()) * w; g.save(); g.globalAlpha = 0.5; g.beginPath(); g.ellipse(x, y + s * 0.5, s, s * 1.5, 0, 0, 7); g.clip(); g.filter = "blur(9px)"; g.drawImage(src, 0, s * 0.9); g.restore(); } };
    const scratched = (g, w) => { g.lineCap = "round"; for (let i = 0; i < 30; i++) { const y = (0.2 + 0.6 * r()) * w, x = (0.15 + 0.2 * r()) * w; g.strokeStyle = `rgb(255 255 255 / ${0.7 + 0.3 * r()})`; g.lineWidth = 2 + 6 * r(); g.beginPath(); g.moveTo(x, y); g.lineTo(x + (0.3 + 0.35 * r()) * w, y - 60 * r()); g.stroke(); } };
    const faded = (g, w) => { g.fillStyle = "rgb(255 249 232 / 0.72)"; g.fillRect(0, 0, w, w); };
    const maps = {water: cardTex("cat", {mutate: wet, key: "wet"}), scratch: cardTex("cat", {mutate: scratched, key: "scr"}), sun: cardTex("cat", {mutate: faded, key: "sun"})};
    const cards = X.map(x => { const m = lay(leaf(Q, Q, sheetMat(cardTex("cat")), {n: 1})); at(m, x, 0.06, 0); m.userData.base = at(rbox(Q, 0.05, Q, 0.02, C.white), x, 0.028, 0); S.scene.add(m.userData.base, m); return m; });
    const film = lay(leaf(Q, Q, glass(C.film, 0.2, {side: T.DoubleSide}), {n: 36, shadow: false})); at(film, X[1], 0.085, 0); film.renderOrder = 2; S.scene.add(film);
    const pts = Array.from({length: 11}, () => [(r() - 0.5) * 2.0, (r() - 0.5) * 2.0, 0.1 + r() * 0.12]);
    const drops = X.map(x => pts.map(([px, pz, s]) => { const m = ball(s * 0.7, C.sky, {ink: 0.012}); at(m, x + px, 3, pz); S.scene.add(m); return m; }));
    const beads = X.map((x, i) => { const d = domes(pts.map(([px, pz, s]) => [x + px, 0.09, pz, s * (i ? 0.95 : 1.25)]), i ? toon(0x74c3ff) : glass(0x58aef0, 0.55), i ? 0.1 : 0); S.scene.add(d); return d; });
    const keys = X.map(x => { const g = group(at(rbox(0.9, 0.09, 0.16, 0.03, C.sun), 0.35, 0, 0), at(rbox(0.09, 0.09, 0.2, 0.02, C.sun), 0.1, 0, 0.14), at(rbox(0.09, 0.09, 0.15, 0.02, C.sun), 0.28, 0, 0.12)); const h = mesh(new T.TorusGeometry(0.24, 0.075, 12, 28), toon(C.sun)); h.rotation.x = Math.PI / 2; g.add(at(h, 1.0, 0, 0)); g.rotation.z = 0.35; S.scene.add(g); return g; });
    const sun = sunny(0.42); S.scene.add(sun);
    // Decorative films: the same print again, on a card that tilts to catch the light.
    const FILMS = ["Rainbow", "Glitter", "Stars", "Cracked glass"], EACH = 3.4;
    const foil = lay(leaf(Q, Q, holoMat(), {n: 36, shadow: false})); at(foil, 0, 0.045, 0); foil.renderOrder = 2;
    const fancy = group(at(rbox(Q, 0.05, Q, 0.02, C.white), 0, 0, 0), at(lay(leaf(Q, Q, sheetMat(cardTex("cat")), {n: 1})), 0, 0.03, 0), foil); S.scene.add(fancy);
    const plainRight = [film, cards[1], cards[1].userData.base];
    const pretty = () => S.state.mode === "holo";
    S.label(() => (pretty() ? "Plain print" : "Bare print"), [X[0], 0.05, Q / 2 + 0.15]);
    S.label(() => (pretty() ? FILMS[Math.min(3, Math.floor(S.t / EACH))] : "With laminate"), [X[1], 0.05, Q / 2 + 0.15]);
    S.labels.forEach(l => { l.below = true; });
    S.modes = {water: [4.6, 8], scratch: [4.6, 8], sun: [5.2, 8], holo: [2, EACH * 4]};
    S.update = (t, dt, look) => {
      const mode = S.state.mode || "water", holo = pretty();
      fancy.visible = holo; for (const o of plainRight) o.visible = !holo;
      if (holo) {
        const n = Math.min(3, Math.floor(t / EACH)), q = t - n * EACH, sway = seg(q, 0.9, 1.4) * (1 - seg(q, EACH - 0.35, EACH));
        foil.curl(Math.PI / 2, lerp(-1.5, 1.4, seg(q, 0.05, 0.9)), 0.45);
        const roll = Math.sin((q - 0.9) * 2.5) * 0.24 * sway, pitch = Math.cos((q - 0.9) * 2.5) * 0.1 * sway;
        at(fancy, X[1], 0.03 + sway * 0.4, 0); fancy.rotation.set(0.16 * sway + pitch, 0, roll);
        u(foil).uKind.value = n; u(foil).uTilt.value = roll * 1.5 + q * 0.06;
      }
      film.curl(Math.PI / 2, lerp(-1.5, 1.4, seg(t, 0.1, 1.4)), 0.45);
      const hurt = seg(t, 2.2, 4.4), g = u(cards[1]); g.uGloss.value = 0.6 * seg(t, 1.2, 1.6); g.uTime.value = t + 2;
      cards.forEach((m, i) => { u(m).uMap2.value = maps[mode] || maps.sun; u(m).uMix.value = (holo ? 0 : hurt) * (i ? (mode === "sun" ? 0.3 : 0) : 1); });
      drops.forEach((ds, i) => ds.forEach((m, n) => { const q = clamp((t - 1.4 - n * 0.09) / 0.45); m.visible = mode === "water" && q > 0 && q < 1; m.position.y = lerp(3.6, 0.1, q * q); }));
      beads.forEach((d, i) => pts.forEach((_, n) => {
        const on = pop(t, 1.85 + n * 0.09, 2.15 + n * 0.09) * (t > 1.85 + n * 0.09 ? 1 : 0);
        // Bare paper drinks the drop; on film it stays a bead and then runs off.
        const run = i ? seg(t, 5.2 + n * 0.08, 6.4 + n * 0.08) : 0;
        d.size(n, mode === "water" ? on * (i ? 1 - seg(run, 0.8, 1) : 1 - seg(t, 2.6 + n * 0.1, 4 + n * 0.1)) : 0, i ? 0.75 : 0.25);
        d.children[n].position.z = pts[n][1] + run * 1.6;
      }));
      keys.forEach((g, i) => { const w = t > 1.8 && t < 4.6 ? Math.sin(t * 9) * 0.6 : 0.6, up = 1 - seg(t, 1.5, 1.9) + seg(t, 4.6, 5.2); g.visible = mode === "scratch"; at(g, X[i] - 0.35 + w, 0.16 + up * 1.6, lerp(-0.6, 0.6, clamp((t - 1.8) / 2.8))); });
      sun.visible = mode === "sun"; at(sun, lerp(-2.6, 2.6, clamp(t / 7)), 1.2, -1.75); sun.tick(t, look);
    };
    return S;
  }

  /** Laminating with a sheet of film: clamp both sheets, stick the first strip by rolling back,
      then roll everything through. `s` is the distance in front of the nip along the paper. */
  function roller() {
    const S = stage({at: [0, 0.95, 0.1], fit: [5.0, 4.9], az: 0.62, el: 0.52});
    const a = applicator(); S.scene.add(a);
    const LEN = 2.97, STRIP = 0.55, FED = 1.25; // the bared strip, and how far "a few centimetres" is
    const sheet = strip(2.1, LEN, sheetMat(sheetTex("print")), {edge: true});
    const film = strip(2.1, LEN, glass(C.film, 0.3, {side: T.DoubleSide}), {shadow: false, edge: true});
    const backing = strip(2.1, LEN, toon(0xf0d9b5, {side: T.DoubleSide}), {n: 120, edge: true});
    const glue = strip(2.1, STRIP, flat(C.sun, {transparent: true, opacity: 0.6, side: T.DoubleSide, depthWrite: false}), {n: 12, shadow: false});
    film.renderOrder = 2; glue.renderOrder = 3; S.scene.add(sheet, film, backing, glue);
    const N = a.NIP, base = s => (s < 0 ? N - 0.46 * seg(-s, 0.3, 1.8) : N - 0.46 * seg(s, 0.5, 1.9));
    // The sheet's path, bent up by `front` radians before the rollers and `rear` behind them.
    const bent = (s, front, rear) => {
      if (s > 0.08) { const d = s - 0.08; return [base(s) + d * Math.sin(front), 0.08 + d * Math.cos(front)]; }
      if (s < -0.12) { const d = -0.12 - s; return [base(s) + d * Math.sin(rear) * seg(d, -0.1, 0.4), -0.12 - d * Math.cos(rear)]; }
      return [base(s), s];
    };
    // By hand: the film goes down on its own and traps air.
    const hSheet = lay(leaf(2.1, 2.97, sheetMat(sheetTex("print")), {n: 1})), hFilm = lay(leaf(2.14, 3.0, glass(C.film, 0.26, {side: T.DoubleSide}), {n: 36, shadow: false}));
    at(hSheet, 0, 0.03, 0.4); at(hFilm, 0, 0.05, 0.4); hFilm.renderOrder = 2;
    const r = rng(77), spots = Array.from({length: 17}, () => [(r() - 0.5) * 1.8, 0.05, 0.4 + (r() - 0.5) * 2.6, 0.07 + r() * 0.13]);
    const air = domes(spots, toon(0xd3edfb), 0.09), card = at(rbox(1.5, 0.75, 0.07, 0.03, C.sun), 0, 0, 0); card.rotation.x = -0.5;
    S.scene.add(hSheet, hFilm, air, card);
    const puffs = Array.from({length: 10}, () => { const m = ball(0.07, flat(C.white), {ink: 0.012}); S.scene.add(m); return m; });
    const rolled = () => S.state.how !== "hand";
    const moves = [[0, "1. Line up both sheets"], [2, "2. Feed in a few centimetres"], [3.5, "3. Peel a strip, tuck it under"], [6.5, "4. Roll back: the strip sticks"], [8.6, "5. Pull the backing, roll on"], [15.2, "Sealed, straight, no bubbles"], [99]];
    moves.slice(0, -1).forEach(([from, text], i) => S.label(text, [0, 1.75, -0.2], {when: () => rolled() && S.t >= from && S.t < moves[i + 1][0]}));
    S.label("Trapped air", [spots[3][0], 0.15, spots[3][2]], {when: () => !rolled() && S.t > 3.4});
    S.modes = {roller: [12, 17.5], hand: [4.6, 7]}; S.modeKey = "how";
    S.update = (t, dt, look) => {
      const R = rolled();
      Object.assign(S.view, R ? {} : {at: [0, 0.25, 0.4], fit: [3.9, 3.4], az: 0.6, el: 0.5});
      for (const o of [a, sheet, film, backing, glue]) o.visible = R;
      for (const o of [hSheet, hFilm, air, card]) o.visible = !R;
      if (R) {
        // Come round to the side for the fiddly part, then back out for the long roll.
        const near = seg(t, 2.6, 3.8) * (1 - seg(t, 8.2, 9.4)), end = seg(t, 10.5, 14);
        S.view.az = lerp(0.62, 1.0, near); S.view.el = lerp(0.52, 0.44, near);
        S.view.at = [0, lerp(0.95, 0.8, near), lerp(0.1, 0.35, near) + end * 0.45]; S.view.fit = [lerp(5.0, 3.9, near), lerp(4.6, 3.5, near)];
        const drop = 1 - seg(t, 0.3, 1.5), lift = seg(t, 3.6, 4.5) - seg(t, 5.7, 6.3), tuck = seg(t, 4.5, 5.6);
        const lead = -0.1 + (FED + 0.1) * seg(t, 2.1, 3.2) - (FED - 0.12) * seg(t, 6.7, 8.1) + 2.95 * clamp((t - 10) / 4.9);
        const rear = 0.62 * seg(t, 8.7, 9.6) * (1 - seg(lead, 1.9, 2.8)), away = seg(t, 9.4, 13), front = lift * 0.95, crease = lead - STRIP;
        const up = (p, h) => [p[0] + h, p[1]];
        sheet.place(lead, s => [base(s), s]);
        film.place(lead, s => up(bent(s, front, rear), 0.055)); film.position.set(drop * 0.5, drop * 1.0, -drop * 0.3);
        backing.place(lead, s => {
          if (s <= crease) return up(bent(s, front, rear * 0.5), 0.042);
          const [y, z] = bent(crease, front, rear * 0.5), d = s - crease, turn = front - Math.PI * tuck; // the freed strip folds under
          const [by, bz] = bent(crease - d, front, rear * 0.5), flat = seg(tuck, 0.85, 1); // tucked, it lies along the paper
          return [lerp(y + 0.042 + d * Math.sin(turn), by + 0.018, flat), lerp(z + d * Math.cos(turn), bz, flat)];
        });
        // Once the first strip holds, the backing slides out behind while the film goes through.
        backing.position.copy(film.position); backing.position.z -= away * 4.2 + (t > 10 ? lead - 0.12 : 0); backing.position.y += away * 1.5; backing.visible = away < 1;
        glue.place(lead, s => up(bent(s, front, rear), 0.05)); glue.visible = tuck > 0.3 && t < 10.4; glue.material.opacity = 0.5 + 0.2 * Math.sin(t * 6);
        u(sheet).uGloss.value = 0.6 * seg(t, 10, 11); u(sheet).uTime.value = t; a.turn(lead / 0.17); a.face.tick(t, look);
      } else {
        const q = clamp((t - 0.3) / 3.2), z = lerp(-1.6, 1.6, q);
        hFilm.curl(-Math.PI / 2, lerp(-1.45, 1.55, q), 0.42);
        at(card, Math.sin(t * 6) * 0.2, 0.42 + seg(t, 3.6, 4.2) * 1.4, z + 0.1); card.visible = t < 4.3;
        spots.forEach((s, i) => air.size(i, z + 0.4 > s[2] ? pop(t, 0.3 + (s[2] + 1.2) / 3.2 * 3.2, 0.7 + (s[2] + 1.2) / 3.2 * 3.2) * (1 + 0.05 * Math.sin(t * 3 + i)) : 0));
      }
      puffs.forEach((m, i) => { const w = (t * 0.8 + i / 10) % 1; m.visible = R && t > 10.3 && t < 14; at(m, ((i * 37) % 10 / 9 - 0.5) * 2, N + 0.14 + w * 0.4, -0.2 - w * 0.55); m.scale.setScalar(Math.sin(w * Math.PI) + 0.001); });
    };
    return S;
  }

  // ------------------------------------------------------------ the walkthrough

  function step1() {
    const S = stage({at: [0, 1.35, 0], fit: [6.4, 4.7], az: 0.18, el: 0.26});
    const ui = canvasTex(900, 560, (g, w, h) => {
      g.fillStyle = "#fff6e0"; g.fillRect(0, 0, w, h); g.fillStyle = "#fffdf6"; g.fillRect(0, 0, w, 78); g.fillStyle = "#23263a"; g.fillRect(0, 78, w, 5);
      g.font = "900 38px ui-rounded, Nunito, system-ui, sans-serif"; g.textBaseline = "middle"; g.fillText("sticker", 78, 40); const n = g.measureText("sticker").width; g.fillStyle = "#e8553e"; g.fillText(".homes", 78 + n, 40);
      g.save(); g.translate(42, 42); g.scale(24, 24); k.paintSticker(g, "house", {white: 0}); g.restore();
      for (let i = 0; i < 8; i++) { g.fillStyle = "#fffdf6"; g.strokeStyle = "#d9cfb8"; g.lineWidth = 4; g.beginPath(); g.roundRect(36 + (i % 4) * 212, 112 + (i >> 2) * 218, 192, 196, 24); g.fill(); g.stroke(); }
    });
    const lap = group(at(rbox(3.7, 0.15, 2.3, 0.07, C.steel), 0, 0.08, 0.5), at(rbox(3.2, 0.02, 1.0, 0.01, C.dark, {ink: 0}), 0, 0.16, 0.25), at(rbox(1.0, 0.02, 0.5, 0.01, C.grey, {ink: 0}), 0, 0.16, 1.2));
    const lid = group(at(rbox(3.7, 2.4, 0.12, 0.06, C.dark), 0, 1.2, -0.07)); const scr = new T.Mesh(new T.PlaneGeometry(3.5, 2.178), flat(C.white, {map: ui})); lid.add(at(scr, 0, 1.2, 0.001)); at(lid, 0, 0.15, -0.65); lid.rotation.x = -0.2; lap.add(lid);
    const folder = group(at(rbox(1.2, 0.9, 0.1, 0.05, 0xe0b02f), 0, 0.5, -0.06), at(rbox(0.5, 0.2, 0.1, 0.05, 0xe0b02f), -0.3, 0.97, -0.06), at(rbox(1.2, 0.75, 0.1, 0.05, C.sun), 0, 0.42, 0.12)); at(folder, -2.5, 0, 1.0); folder.rotation.y = 0.4;
    const lib = group(at(rbox(1.3, 1.25, 0.5, 0.07, C.teal), 0, 0.64, 0)); [[-0.28, 0.9, "heart"], [0.28, 0.9, "cloud"], [-0.28, 0.38, "flower"], [0.28, 0.38, "star"]].forEach(([x, y, n]) => { lib.add(at(rbox(0.5, 0.46, 0.05, 0.05, C.cream, {ink: 0.012}), x, y, 0.25)); lib.add(at(sticker(n, 0.15), x, y, 0.3)); }); at(lib, 2.5, 0, 0.8); lib.rotation.y = -0.4;
    S.scene.add(lap, folder, lib);
    const fly = Array.from({length: 8}, (_, i) => { const m = sticker(k.DESIGNS[i % 7], 0.27); lid.add(m); return m; });
    S.label("Your art", folder, {off: [0, 1.3, 0]}); S.label("Public library", lib, {off: [0, 1.5, 0]});
    S.poster = 5.5; S.loop = 8;
    S.update = t => fly.forEach((m, i) => {
      const q = seg(t, 0.4 + i * 0.42, 1.4 + i * 0.42), left = i % 2 === 0, x = -1.75 + (36 + 96 + (i % 4) * 212) / 900 * 3.5, y = 1.2 + 1.089 - (112 + 98 + (i >> 2) * 218) / 560 * 2.178;
      at(m, lerp(left ? -2.5 : 2.5, x, q), lerp(0.6, y, q) + Math.sin(q * Math.PI) * 0.7, lerp(1.4, 0.03, q)); m.scale.setScalar(0.3 + 0.7 * seg(q, 0, 0.3)); m.rotation.z = (1 - q) * (left ? 3 : -3); m.visible = q > 0;
    });
    return S;
  }

  function step2() {
    const S = stage({at: [0, 1.85, 0], fit: [5.4, 4.8], az: 0.32, el: 0.2});
    const h = group(at(rbox(3.4, 2.1, 2.0, 0.14, C.cream), 0, 1.05, 0));
    const tri = new T.Shape([[-2.05, 0], [2.05, 0], [0, 1.45]].map(p => new T.Vector2(...p)));
    const rg = new T.ExtrudeGeometry(tri, {depth: 2.1, bevelEnabled: true, bevelSize: 0.08, bevelThickness: 0.08, bevelSegments: 3}); const roof = mesh(rg, toon(C.tomato), {ink: 0}); roof.add(new T.LineSegments(new T.EdgesGeometry(rg, 40), new T.LineBasicMaterial({color: C.ink})));
    at(roof, 0, 2.12, -1.05); h.add(roof, at(rbox(0.45, 1.0, 0.45, 0.06, C.tomato), 1.05, 3.05, -0.4));
    const f = at(face(1.3), 0, 2.68, 1.15); h.add(f);
    const plate = canvasTex(640, 120, (g, w, hh) => { g.fillStyle = "#f7c948"; g.fillRect(0, 0, w, hh); g.fillStyle = "#23263a"; g.font = "900 58px ui-rounded, Nunito, system-ui, sans-serif"; g.textAlign = "center"; g.textBaseline = "middle"; g.fillText("fridge crew", w / 2, hh / 2 + 4); });
    h.add(at(rbox(2.3, 0.46, 0.1, 0.05, C.sun), 0, 0.34, 1.03), at(new T.Mesh(new T.PlaneGeometry(2.15, 0.4), flat(C.white, {map: plate})), 0, 0.34, 1.085));
    S.scene.add(h);
    const st = ["cat", "star", "heart", "shroom", "cloud", "flower"].map(n => { const m = sticker(n, 0.29); S.scene.add(m); return m; });
    S.label("One home = one theme", [0, 3.7, 0], {});
    S.poster = 5; S.loop = 8;
    S.update = (t, dt, look) => {
      let bump = 0;
      st.forEach((m, i) => { const q = seg(t, 0.4 + i * 0.5, 1.1 + i * 0.5), x = (i % 3 - 1) * 0.98, y = 1.66 - Math.floor(i / 3) * 0.74; m.visible = q > 0; at(m, lerp(i % 2 ? 3.2 : -3.2, x, q), lerp(3.6, y, q), lerp(2.6, 1.025, q)); m.rotation.z = lerp(4, [-0.12, 0.08, -0.05, 0.15, -0.08, 0.05][i], q); bump += hop(t, 1.05 + i * 0.5, 1.3 + i * 0.5); });
      h.scale.set(1 + bump * 0.025, 1 - bump * 0.03, 1); f.tick(t, look);
    };
    return S;
  }

  function step3() {
    const S = stage({at: [0, 1.6, 0], fit: [5.0, 4.4], az: 0.3, el: 0.22}), q = 1.12;
    const sheet = leaf(2.1, 2.97, sheetMat(sheetTex("blank"), {map2: sheetTex("print")}), {n: 1}), g = group(sheet); g.scale.setScalar(q); at(g, 0, 1.78, 0); g.rotation.x = -0.12; S.scene.add(g);
    sheet.add(new T.LineSegments(new T.EdgesGeometry(sheet.geometry), new T.LineBasicMaterial({color: C.ink})));
    const bits = LAYOUT.map(l => { const m = sticker(l.name, l.s / 100); sheet.add(m); return m; });
    const line = ribbon(sheetPath(), 0.022, C.tomato); line.position.z = 0.02; sheet.add(line);
    S.label("Turned and nested to save paper", [0, 3.62, 0], {when: () => S.t < 4.6}); S.label("Every sticker gets a cut line", [0, 3.62, 0], {when: () => S.t >= 4.6});
    S.poster = 6.4; S.loop = 9;
    const r = rng(9), from = LAYOUT.map((_, i) => [(i % 2 ? 1 : -1) * (1.7 + r() * 0.6), -1.2 + r() * 2.2, 0.6 + r() * 0.6, r() * 5]);
    S.update = t => {
      bits.forEach((m, i) => { const l = LAYOUT[i], [x, y] = onSheet(l), a = seg(t, 0.4 + i * 0.28, 1.2 + i * 0.28), f = from[i]; at(m, lerp(f[0], x, a), lerp(f[1] + Math.sin(t * 2 + i) * 0.05, y, a), lerp(f[2], 0.015, a)); m.rotation.z = lerp(f[3], -l.rot, a); m.visible = t < 6.2; });
      line.draw(clamp((t - 4.6) / 1.5)); line.visible = t > 4.6 && t < 6.2; u(sheet).uMix.value = t >= 6.2 ? 1 : 0;
      g.rotation.y = Math.sin(t * 0.8) * 0.1;
    };
    return S;
  }

  function step4() {
    const S = stage({at: [0, 1.35, 1.1], fit: [5.6, 5.9], az: 0.42, el: 0.36});
    const p = printer(), paper = strip(2.1, 2.97, sheetMat(sheetTex("print"))); p.add(paper); S.scene.add(p);
    const clock = group(cyl(0.62, 0.16, C.tomato, {axis: "z"}), at(cyl(0.52, 0.04, C.white, {axis: "z", ink: 0}), 0, 0, 0.08));
    for (let i = 0; i < 12; i++) clock.add(at(mesh(new T.BoxGeometry(0.03, 0.08, 0.01), flat(C.ink), {ink: 0, shadow: false}), Math.sin(i * TAU / 12) * 0.43, Math.cos(i * TAU / 12) * 0.43, 0.105)), clock.children.at(-1).rotation.z = -i * TAU / 12;
    const hand = (l, w, c) => { const g = group(at(mesh(new T.BoxGeometry(w, l, 0.015), flat(c), {ink: 0, shadow: false}), 0, l / 2, 0.12)); clock.add(g); return g; };
    const hh = hand(0.25, 0.05, C.ink), mm = hand(0.37, 0.035, C.tomato); S.scene.add(clock);
    S.label("Actual size, best quality", p, {off: [0, 1.75, 1.0], when: () => S.t < 4.4}); S.label("Let it dry: overnight is best", clock, {off: [0, 0.85, 0], when: () => S.t > 5});
    S.poster = 7; S.loop = 10;
    S.update = (t, dt, look) => {
      const a = clamp((t - 0.5) / 3.8); paper.place(lerp(p.START, p.END, a), p.path); p.position.x = Math.sin(t * 30) * 0.012 * (a > 0 && a < 1 ? 1 : 0); p.face.tick(t, look);
      const c = pop(t, 4.6, 5.3); clock.visible = t > 4.6; at(clock, 1.75, 0.85, 2.3); clock.scale.setScalar(Math.max(0.001, t > 4.6 ? c : 0)); clock.rotation.x = -0.15; const s = seg(t, 5.2, 9.2); hh.rotation.z = -s * TAU * 2; mm.rotation.z = -s * TAU * 24;
    };
    return S;
  }

  return {hero, inks, printers, paper, cutters, depth, inset, laminate, roller, step1, step2, step3, step4, step5: roller, step6: cutMachine};
}
