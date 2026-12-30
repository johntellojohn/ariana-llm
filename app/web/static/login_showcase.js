/* Ariana LLM — Interactive Model Showcase & Login Engine (Vanilla JS, Zero Bundler) */
(() => {
  'use strict';

  const NODE_COUNT = 84;
  const REFRESH_INTERVAL_MS = 60_000;
  const REDUCED_MOTION = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const PUBLIC_BASE_URL = (window.ARIANA_PUBLIC_URL || window.location.origin).replace(/\/+$/, '');

  // ---------------- State ----------------
  let models = Array.isArray(window.ARIANA_INITIAL_MODELS) ? window.ARIANA_INITIAL_MODELS.slice() : [];
  let activeIndex = 0;
  let activeModalId = null;

  // Pointer & Canvas state
  const pointer = { x: -9999, y: -9999, active: false };
  const orbPointer = { x: 0.5, y: 0.5, inside: false, dragging: false, px: 0, py: 0, lastX: 0, lastY: 0 };

  // Accumulated phases (prevent jumps/jitter on model switch)
  let llmPhase = 0;
  let llmBreathPhase = 0;
  let llmScanPhase = 0;
  const llmRipples = [];
  const llmDragTrail = [];

  // Elastic membrane offsets (84 radial nodes)
  const nodeDisp = new Float32Array(NODE_COUNT);
  const nodeVel = new Float32Array(NODE_COUNT);

  // Smoothed morph state
  const morph = {
    r: 91, g: 88, b: 146,
    r2: 16, g2: 163, b2: 127,
    r3: 124, g3: 92, b3: 255,
    h2: 0.0, h3: 0.0, h4: 0.08, h5: 0.0, h6: 0.0, h8: 0.0,
    aspectX: 1.0, aspectY: 1.0,
    driftSpeed: 1.1,
    breathFreq: 1.2,
    breathAmp: 0.045,
    ringScale: 0.62,
    lineWidth: 2.0,
    springK: 26.0,
    waveCoupling: 18.0,
    rippleSpeed: 1.0,
    rippleRadius: 1.0,
    phaseOffset: 0.0,
  };
  let targetPhysics = null;

  // Animation loop state
  let rafId = null;
  let lastFrameTs = 0;
  let isHidden = document.hidden;

  // ---------------- DOM References ----------------
  const dotCanvas = document.getElementById('dotBg');
  const dotCtx = dotCanvas ? dotCanvas.getContext('2d') : null;
  const modelCanvas = document.getElementById('modelCanvas');
  const modelCtx = modelCanvas ? modelCanvas.getContext('2d') : null;

  const spotlightCard = document.getElementById('spotlightCard');
  const spotlightContent = document.getElementById('spotlightContent');
  const emptyState = document.getElementById('emptyState');
  const prevBtn = document.getElementById('prevBtn');
  const nextBtn = document.getElementById('nextBtn');
  const quickBar = document.getElementById('quickBar');
  const themeToggle = document.getElementById('themeToggle');
  const toastEl = document.getElementById('toast');

  // Spotlight text nodes
  const elTier = document.getElementById('modelTier');
  const elCode = document.getElementById('modelCode');
  const elName = document.getElementById('modelName');
  const elPurpose = document.getElementById('modelPurpose');
  const elPowerVal = document.getElementById('powerVal');
  const elPowerBar = document.getElementById('powerBar');
  const elSpeedVal = document.getElementById('speedVal');
  const elSpeedBar = document.getElementById('speedBar');
  const elRateIn = document.getElementById('rateIn');
  const elRateOut = document.getElementById('rateOut');
  const elCounter = document.getElementById('modelCounter');

  // ---------------- Helpers ----------------
  function lerp(a, b, t) {
    return a + (b - a) * t;
  }

  function clamp(v, lo, hi) {
    return v < lo ? lo : v > hi ? hi : v;
  }

  function hashString(str) {
    let h = 2166136261;
    const s = String(str || 'ariana');
    for (let i = 0; i < s.length; i++) {
      h ^= s.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return h >>> 0;
  }

  function hslToRgb(h, s, l) {
    const hue = ((h % 360) + 360) % 360;
    const c = (1 - Math.abs(2 * l - 1)) * s;
    const x = c * (1 - Math.abs(((hue / 60) % 2) - 1));
    const m = l - c / 2;
    let r = 0, g = 0, b = 0;
    if (hue < 60) { r = c; g = x; }
    else if (hue < 120) { r = x; g = c; }
    else if (hue < 180) { g = c; b = x; }
    else if (hue < 240) { g = x; b = c; }
    else if (hue < 300) { r = x; b = c; }
    else { r = c; b = x; }
    return [
      Math.round((r + m) * 255),
      Math.round((g + m) * 255),
      Math.round((b + m) * 255),
    ];
  }

  function rgbToHex(rgb) {
    if (!Array.isArray(rgb) || rgb.length < 3) return '#10a37f';
    return (
      '#' +
      rgb
        .slice(0, 3)
        .map((c) => clamp(Math.round(c), 0, 255).toString(16).padStart(2, '0'))
        .join('')
    );
  }

  function hexToRgb(hex) {
    const clean = String(hex || '').replace('#', '').trim();
    if (!/^[0-9a-fA-F]{6}$/.test(clean)) return null;
    return [
      parseInt(clean.slice(0, 2), 16),
      parseInt(clean.slice(2, 4), 16),
      parseInt(clean.slice(4, 6), 16),
    ];
  }

  function fmtUsd(val) {
    const n = Number(val || 0);
    if (n === 0) return '$0.00';
    return '$' + (n < 0.01 ? n.toFixed(4) : n.toFixed(2));
  }

  function showToast(msg) {
    if (!toastEl) return;
    toastEl.textContent = msg;
    toastEl.classList.add('show');
    window.clearTimeout(showToast._t);
    showToast._t = window.setTimeout(() => toastEl.classList.remove('show'), 2600);
  }

  async function copyText(text, msg = 'Copiado al portapapeles') {
    try {
      await navigator.clipboard.writeText(text);
      showToast(msg);
    } catch {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand('copy'); showToast(msg); } catch {}
      document.body.removeChild(ta);
    }
  }

  // ---------------- Deterministic Procedural Physics ----------------
  function buildModelPhysics(model) {
    const code = model?.code || 'ariana-default';
    const category = String(model?.category || 'general').toLowerCase();
    const power = clamp(Number(model?.power || 3), 1, 5);
    const speed = clamp(Number(model?.speed || 3), 1, 5);

    const h = hashString(code);
    const n1 = ((h & 0xff) / 255);
    const n2 = (((h >>> 8) & 0xff) / 255);
    const n3 = (((h >>> 16) & 0xff) / 255);

    // Base hue derived from hash (spread across pleasant cyan/emerald/indigo/violet/amber arcs)
    const categoryHueShift = {
      fast: 158,
      general: 238,
      vision: 192,
      'ocr-es': 205,
      'ocr-pro': 266,
      embed: 142,
      reason: 278,
      coder: 218,
    };
    const baseHue = (categoryHueShift[category] ?? 220) + (n1 - 0.5) * 48;
    const accentRgb = hexToRgb(model?.accent_hex);

    const rgb = accentRgb || hslToRgb(baseHue, 0.58 + n2 * 0.14, 0.58);
    const accentHex = accentRgb ? String(model.accent_hex) : rgbToHex(rgb);
    const rgb2 = hslToRgb(baseHue + 38 + n3 * 24, 0.62, 0.56);
    const rgb3 = hslToRgb(baseHue - 42 - n2 * 22, 0.54, 0.60);

    // Silhouette harmonics & aspect ratios by category
    let shape = { h2: 0.0, h3: 0.0, h4: 0.075, h5: 0.0, h6: 0.0, h8: 0.0, aspectX: 1.0, aspectY: 1.0 };
    if (category === 'fast') {
      shape = { h2: 0.02, h3: 0.11, h4: 0.02, h5: 0.0, h6: 0.0, h8: 0.0, aspectX: 1.03, aspectY: 0.98 };
    } else if (category === 'vision') {
      shape = { h2: 0.04, h3: 0.0, h4: 0.03, h5: 0.0, h6: 0.0, h8: 0.0, aspectX: 1.26, aspectY: 0.84 };
    } else if (category === 'ocr-es' || category === 'ocr-pro') {
      shape = { h2: 0.0, h3: 0.0, h4: 0.015, h5: 0.0, h6: category === 'ocr-pro' ? 0.095 : 0.075, h8: 0.0, aspectX: 1.02, aspectY: 1.02 };
    } else if (category === 'embed') {
      shape = { h2: 0.0, h3: 0.0, h4: 0.0, h5: 0.095, h6: 0.0, h8: 0.0, aspectX: 1.0, aspectY: 1.0 };
    } else if (category === 'reason') {
      shape = { h2: 0.03, h3: 0.01, h4: 0.055, h5: 0.0, h6: 0.0, h8: 0.0, aspectX: 0.88, aspectY: 1.15 };
    } else if (category === 'coder') {
      shape = { h2: 0.0, h3: 0.0, h4: 0.068, h5: 0.0, h6: 0.0, h8: 0.034, aspectX: 1.0, aspectY: 1.0 };
    }

    // Small hash-based variance so two models of the same category are never identical
    shape.h2 += (n1 - 0.5) * 0.016;
    shape.h3 += (n2 - 0.5) * 0.016;
    shape.h4 += (n3 - 0.5) * 0.018;

    const motionScale = REDUCED_MOTION ? 0.25 : 1.0;

    return {
      category,
      power,
      speed,
      accentHex,
      rgb,
      rgb2,
      rgb3,
      ...shape,
      driftSpeed: (0.42 + speed * 0.26) * motionScale,
      breathFreq: (0.55 + speed * 0.24) * motionScale,
      breathAmp: 0.024 + power * 0.0085,
      ringScale: 0.52 + power * 0.042,
      lineWidth: 1.35 + power * 0.42,
      springK: 16 + speed * 5.2,
      waveCoupling: 10 + speed * 3.8,
      rippleSpeed: 0.65 + speed * 0.22,
      rippleRadius: 0.68 + power * 0.14,
      doubleCrest: power >= 4,
      phaseOffset: n1 * Math.PI * 2,
      seed: h,
    };
  }

  function updateAccentCss(accentHex, rgb) {
    const hex = accentHex || '#10a37f';
    document.documentElement.style.setProperty('--accent', hex);
    const c = rgb || hexToRgb(hex) || [16, 163, 127];
    document.documentElement.style.setProperty('--orb-accent', `${c[0]}, ${c[1]}, ${c[2]}`);
  }

  // ---------------- Theme Management ----------------
  function setTheme(theme) {
    const t = theme === 'light' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', t);
    try { localStorage.setItem('ariana_login_theme', t); } catch {}
    const sun = document.getElementById('iconSun');
    const moon = document.getElementById('iconMoon');
    if (sun && moon) {
      sun.classList.toggle('is-hidden', t === 'light');
      moon.classList.toggle('is-hidden', t === 'dark');
    }
  }

  function initTheme() {
    let saved = 'dark';
    try {
      const s = localStorage.getItem('ariana_login_theme');
      if (s === 'light' || s === 'dark') saved = s;
    } catch {}
    setTheme(saved);
  }

  // ---------------- Spotlight & Quick-Switch UI ----------------
  function renderSegments(container, value) {
    if (!container) return;
    container.innerHTML = '';
    const filled = clamp(Math.round(Number(value || 0)), 0, 5);
    for (let i = 1; i <= 5; i++) {
      const seg = document.createElement('span');
      seg.className = 'seg' + (i <= filled ? ' filled' : '');
      container.appendChild(seg);
    }
  }

  function renderQuickBar() {
    if (!quickBar) return;
    quickBar.innerHTML = '';
    if (!models.length) return;
    models.forEach((m, idx) => {
      const p = buildModelPhysics(m);
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'quick-pill' + (idx === activeIndex ? ' active' : '');
      btn.addEventListener('click', () => selectModel(idx));

      const dot = document.createElement('span');
      dot.className = 'quick-dot';
      dot.style.background = `rgb(${p.rgb[0]}, ${p.rgb[1]}, ${p.rgb[2]})`;

      const label = document.createElement('span');
      label.textContent = m.name;

      btn.appendChild(dot);
      btn.appendChild(label);
      quickBar.appendChild(btn);
    });
  }

  function renderSpotlight() {
    const hasModels = models.length > 0;
    if (spotlightContent) spotlightContent.classList.toggle('is-hidden', !hasModels);
    if (emptyState) emptyState.classList.toggle('is-hidden', hasModels);
    if (prevBtn) prevBtn.disabled = models.length <= 1;
    if (nextBtn) nextBtn.disabled = models.length <= 1;

    if (!hasModels) {
      renderQuickBar();
      return;
    }

    if (activeIndex >= models.length) activeIndex = 0;
    if (activeIndex < 0) activeIndex = models.length - 1;

    const m = models[activeIndex];
    targetPhysics = buildModelPhysics(m);
    updateAccentCss(targetPhysics.accentHex, targetPhysics.rgb);

    if (elTier) elTier.textContent = m.tier || 'Profesional';
    if (elCode) elCode.textContent = m.code;
    if (elName) elName.textContent = m.name;
    if (elPurpose) elPurpose.textContent = m.purpose || '';
    if (elPowerVal) elPowerVal.textContent = `${m.power}/5`;
    renderSegments(elPowerBar, m.power);
    if (elSpeedVal) elSpeedVal.textContent = m.speed_label || `${m.speed}/5`;
    renderSegments(elSpeedBar, m.speed);
    if (elRateIn) elRateIn.textContent = fmtUsd(m.rate_in);
    if (elRateOut) elRateOut.textContent = fmtUsd(m.rate_out);
    if (elCounter) elCounter.textContent = `${activeIndex + 1} / ${models.length}`;

    renderQuickBar();
  }

  function selectModel(idx) {
    if (!models.length) return;
    activeIndex = ((idx % models.length) + models.length) % models.length;
    renderSpotlight();
  }

  function getActiveModelCode() {
    return models[activeIndex]?.code || 'ariana-pro';
  }

  // ---------------- Live Sync with /api/public/models ----------------
  async function refreshModels() {
    try {
      const res = await fetch('/api/public/models', { cache: 'no-store' });
      if (!res.ok) return;
      const data = await res.json();
      if (!Array.isArray(data.models)) return;
      const prevCode = models[activeIndex]?.code;
      models = data.models;
      if (prevCode) {
        const found = models.findIndex((m) => m.code === prevCode);
        activeIndex = found >= 0 ? found : 0;
      } else {
        activeIndex = 0;
      }
      renderSpotlight();
    } catch {
      // Keep current rendered models safely on transient network error
    }
  }

  // ---------------- Canvas Sizing ----------------
  let dotW = 0, dotH = 0, orbW = 0, orbH = 0;

  function resizeCanvases() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);

    if (dotCanvas && dotCtx) {
      dotW = window.innerWidth;
      dotH = window.innerHeight;
      dotCanvas.width = Math.max(1, Math.round(dotW * dpr));
      dotCanvas.height = Math.max(1, Math.round(dotH * dpr));
      dotCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }

    if (modelCanvas && modelCtx) {
      const rect = modelCanvas.getBoundingClientRect();
      orbW = Math.max(1, rect.width);
      orbH = Math.max(1, rect.height);
      modelCanvas.width = Math.max(1, Math.round(orbW * dpr));
      modelCanvas.height = Math.max(1, Math.round(orbH * dpr));
      modelCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
  }

  // ---------------- Dot-Matrix Background ----------------
  function drawDotMatrix() {
    if (!dotCtx || dotW <= 0 || dotH <= 0) return;
    dotCtx.clearRect(0, 0, dotW, dotH);

    const styles = getComputedStyle(document.documentElement);
    const dotRgb = styles.getPropertyValue('--dot-color').trim() || '148, 163, 184';
    const baseAlpha = parseFloat(styles.getPropertyValue('--dot-base-alpha')) || 0.2;
    const activeRgb = hexToRgb(targetPhysics?.accentHex) || [
      Math.round(morph.r),
      Math.round(morph.g),
      Math.round(morph.b),
    ];
    const spacing = clamp(Math.round(Math.min(dotW, dotH) / 24), 22, 34);
    const radius = 140;
    const radiusSq = radius * radius;

    for (let y = spacing * 0.5; y < dotH; y += spacing) {
      for (let x = spacing * 0.5; x < dotW; x += spacing) {
        let px = x;
        let py = y;
        let r = 1.25;
        let alpha = baseAlpha;
        let fillRgb = dotRgb;

        if (pointer.active) {
          const dx = x - pointer.x;
          const dy = y - pointer.y;
          const dSq = dx * dx + dy * dy;
          if (dSq < radiusSq && dSq > 0.01) {
            const d = Math.sqrt(dSq);
            const t = 1 - d / radius;
            const push = t * t * 11;
            px += (dx / d) * push;
            py += (dy / d) * push;
            r += t * 1.6;
            alpha = Math.min(0.86, baseAlpha + t * 0.56);
            fillRgb = `${activeRgb[0]}, ${activeRgb[1]}, ${activeRgb[2]}`;
          }
        }

        dotCtx.fillStyle = `rgba(${fillRgb}, ${alpha.toFixed(3)})`;
        dotCtx.beginPath();
        dotCtx.arc(px, py, r, 0, Math.PI * 2);
        dotCtx.fill();
      }
    }
  }

  // ---------------- Procedural Membrane & Motifs ----------------
  function stepPhysics(dt) {
    if (!targetPhysics && models.length) {
      targetPhysics = buildModelPhysics(models[activeIndex]);
    }
    const tgt = targetPhysics || buildModelPhysics({ code: 'ariana-pro', category: 'general', power: 4, speed: 4 });

    // Frame-rate independent exponential smoothing
    const k = 1 - Math.exp(-dt * 4.0);
    morph.r = lerp(morph.r, tgt.rgb[0], k);
    morph.g = lerp(morph.g, tgt.rgb[1], k);
    morph.b = lerp(morph.b, tgt.rgb[2], k);
    morph.r2 = lerp(morph.r2, tgt.rgb2[0], k);
    morph.g2 = lerp(morph.g2, tgt.rgb2[1], k);
    morph.b2 = lerp(morph.b2, tgt.rgb2[2], k);
    morph.r3 = lerp(morph.r3, tgt.rgb3[0], k);
    morph.g3 = lerp(morph.g3, tgt.rgb3[1], k);
    morph.b3 = lerp(morph.b3, tgt.rgb3[2], k);

    morph.h2 = lerp(morph.h2, tgt.h2, k);
    morph.h3 = lerp(morph.h3, tgt.h3, k);
    morph.h4 = lerp(morph.h4, tgt.h4, k);
    morph.h5 = lerp(morph.h5, tgt.h5, k);
    morph.h6 = lerp(morph.h6, tgt.h6, k);
    morph.h8 = lerp(morph.h8, tgt.h8, k);
    morph.aspectX = lerp(morph.aspectX, tgt.aspectX, k);
    morph.aspectY = lerp(morph.aspectY, tgt.aspectY, k);
    morph.driftSpeed = lerp(morph.driftSpeed, tgt.driftSpeed, k);
    morph.breathFreq = lerp(morph.breathFreq, tgt.breathFreq, k);
    morph.breathAmp = lerp(morph.breathAmp, tgt.breathAmp, k);
    morph.ringScale = lerp(morph.ringScale, tgt.ringScale, k);
    morph.lineWidth = lerp(morph.lineWidth, tgt.lineWidth, k);
    morph.springK = lerp(morph.springK, tgt.springK, k);
    morph.waveCoupling = lerp(morph.waveCoupling, tgt.waveCoupling, k);
    morph.rippleSpeed = lerp(morph.rippleSpeed, tgt.rippleSpeed, k);
    morph.rippleRadius = lerp(morph.rippleRadius, tgt.rippleRadius, k);
    morph.phaseOffset = lerp(morph.phaseOffset, tgt.phaseOffset, k);

    // Accumulated phases — zero jitter on speed change
    llmPhase += dt * morph.driftSpeed;
    llmBreathPhase += dt * morph.breathFreq;
    llmScanPhase += dt * (0.9 + morph.driftSpeed * 0.45);

    // Elastic 84-node membrane spring + neighbor wave coupling
    const damping = Math.exp(-dt * 4.8);
    for (let i = 0; i < NODE_COUNT; i++) {
      const prev = nodeDisp[(i - 1 + NODE_COUNT) % NODE_COUNT];
      const next = nodeDisp[(i + 1) % NODE_COUNT];
      const force = -morph.springK * nodeDisp[i] + morph.waveCoupling * (prev + next - 2 * nodeDisp[i]);
      nodeVel[i] = (nodeVel[i] + force * dt) * damping;
    }
    for (let i = 0; i < NODE_COUNT; i++) {
      nodeDisp[i] += nodeVel[i] * dt;
      nodeDisp[i] = clamp(nodeDisp[i], -0.34, 0.34);
    }

    // Update internal ripples
    for (let i = llmRipples.length - 1; i >= 0; i--) {
      const rp = llmRipples[i];
      rp.life += dt * rp.speed;
      if (rp.life >= 1.0) llmRipples.splice(i, 1);
    }

    // Update internal drag trail
    for (let i = llmDragTrail.length - 1; i >= 0; i--) {
      const pt = llmDragTrail[i];
      pt.life -= dt * 2.4;
      pt.r += dt * 18;
      if (pt.life <= 0) llmDragTrail.splice(i, 1);
    }
  }

  function buildMembranePath(ctx, cx, cy, baseR) {
    const breath = 1 + Math.sin(llmBreathPhase) * morph.breathAmp;
    const pts = [];
    for (let i = 0; i < NODE_COUNT; i++) {
      const a = (i / NODE_COUNT) * Math.PI * 2;
      const harmonic =
        1
        + morph.h2 * Math.cos(2 * a + llmPhase * 0.5 + morph.phaseOffset)
        + morph.h3 * Math.cos(3 * a - llmPhase * 0.65)
        + morph.h4 * Math.cos(4 * a + llmPhase * 0.45)
        + morph.h5 * Math.cos(5 * a - llmPhase * 0.55)
        + morph.h6 * Math.cos(6 * a + llmPhase * 0.35)
        + morph.h8 * Math.cos(8 * a - llmPhase * 0.4);
      const r = baseR * breath * harmonic * (1 + nodeDisp[i]);
      pts.push({
        x: cx + Math.cos(a) * r * morph.aspectX,
        y: cy + Math.sin(a) * r * morph.aspectY,
      });
    }

    ctx.beginPath();
    for (let i = 0; i < NODE_COUNT; i++) {
      const curr = pts[i];
      const next = pts[(i + 1) % NODE_COUNT];
      const mx = (curr.x + next.x) * 0.5;
      const my = (curr.y + next.y) * 0.5;
      if (i === 0) {
        const prev = pts[NODE_COUNT - 1];
        ctx.moveTo((prev.x + curr.x) * 0.5, (prev.y + curr.y) * 0.5);
      }
      ctx.quadraticCurveTo(curr.x, curr.y, mx, my);
    }
    ctx.closePath();
    return pts;
  }

  function drawCategoryMotif(ctx, cx, cy, baseR, category, c1, c2) {
    ctx.save();
    if (category === 'vision') {
      const lookX = (orbPointer.inside ? orbPointer.x - 0.5 : Math.sin(llmPhase * 0.4) * 0.08) * baseR * 0.42;
      const lookY = (orbPointer.inside ? orbPointer.y - 0.5 : Math.cos(llmPhase * 0.35) * 0.06) * baseR * 0.3;
      const irisR = baseR * 0.34;
      const grad = ctx.createRadialGradient(cx + lookX, cy + lookY, irisR * 0.1, cx + lookX, cy + lookY, irisR);
      grad.addColorStop(0, `rgba(255,255,255,0.88)`);
      grad.addColorStop(0.32, `rgba(${c2},0.72)`);
      grad.addColorStop(0.75, `rgba(${c1},0.35)`);
      grad.addColorStop(1, `rgba(${c1},0)`);
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.arc(cx + lookX, cy + lookY, irisR, 0, Math.PI * 2);
      ctx.fill();

      ctx.strokeStyle = `rgba(255,255,255,0.42)`;
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.arc(cx + lookX, cy + lookY, irisR * 0.58, 0, Math.PI * 2);
      ctx.stroke();

      ctx.fillStyle = 'rgba(10, 14, 26, 0.72)';
      ctx.beginPath();
      ctx.arc(cx + lookX, cy + lookY, irisR * 0.24, 0, Math.PI * 2);
      ctx.fill();
    } else if (category === 'ocr-es' || category === 'ocr-pro') {
      const scanY = cy + Math.sin(llmScanPhase) * baseR * 0.78;
      const beamGrad = ctx.createLinearGradient(0, scanY - baseR * 0.18, 0, scanY + baseR * 0.18);
      beamGrad.addColorStop(0, `rgba(${c2}, 0)`);
      beamGrad.addColorStop(0.5, `rgba(255, 255, 255, 0.42)`);
      beamGrad.addColorStop(1, `rgba(${c2}, 0)`);
      ctx.fillStyle = beamGrad;
      ctx.fillRect(cx - baseR * 1.3, scanY - baseR * 0.18, baseR * 2.6, baseR * 0.36);

      ctx.strokeStyle = `rgba(255,255,255,0.28)`;
      ctx.lineWidth = 1;
      for (let row = -2; row <= 2; row++) {
        const y = cy + row * baseR * 0.24;
        ctx.beginPath();
        ctx.moveTo(cx - baseR * 0.56, y);
        ctx.lineTo(cx + baseR * (row % 2 === 0 ? 0.56 : 0.36), y);
        ctx.stroke();
      }
    } else if (category === 'embed') {
      const nodeCount = 9;
      const coords = [];
      for (let i = 0; i < nodeCount; i++) {
        const ang = (i / nodeCount) * Math.PI * 2 + llmPhase * 0.25;
        const rad = baseR * (0.28 + 0.34 * ((i * 37) % 10) / 10);
        coords.push({
          x: cx + Math.cos(ang) * rad,
          y: cy + Math.sin(ang * 1.15) * rad * 0.85,
        });
      }
      ctx.strokeStyle = `rgba(255,255,255,0.28)`;
      ctx.lineWidth = 1.1;
      for (let i = 0; i < coords.length; i++) {
        for (let j = i + 1; j < coords.length; j++) {
          const dx = coords[i].x - coords[j].x;
          const dy = coords[i].y - coords[j].y;
          if (dx * dx + dy * dy < (baseR * 0.68) ** 2) {
            ctx.beginPath();
            ctx.moveTo(coords[i].x, coords[i].y);
            ctx.lineTo(coords[j].x, coords[j].y);
            ctx.stroke();
          }
        }
      }
      for (const p of coords) {
        ctx.fillStyle = 'rgba(255,255,255,0.85)';
        ctx.beginPath();
        ctx.arc(p.x, p.y, 2.7, 0, Math.PI * 2);
        ctx.fill();
      }
    } else if (category === 'reason') {
      for (let ring = 1; ring <= 3; ring++) {
        const r = baseR * (0.2 + ring * 0.2 + Math.sin(llmBreathPhase + ring) * 0.03);
        ctx.strokeStyle = `rgba(255,255,255,${(0.42 - ring * 0.09).toFixed(2)})`;
        ctx.lineWidth = 1.3;
        ctx.beginPath();
        ctx.ellipse(cx, cy, r * 0.82, r * 1.08, llmPhase * 0.15 * ring, 0, Math.PI * 2);
        ctx.stroke();
      }
    } else if (category === 'coder') {
      const step = baseR * 0.26;
      ctx.strokeStyle = 'rgba(255,255,255,0.16)';
      ctx.lineWidth = 1;
      for (let g = -3; g <= 3; g++) {
        ctx.beginPath();
        ctx.moveTo(cx + g * step, cy - baseR);
        ctx.lineTo(cx + g * step, cy + baseR);
        ctx.stroke();
        ctx.beginPath();
        ctx.moveTo(cx - baseR, cy + g * step);
        ctx.lineTo(cx + baseR, cy + g * step);
        ctx.stroke();
      }
      ctx.strokeStyle = `rgba(${c2}, 0.55)`;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.arc(cx, cy, baseR * 0.32, llmPhase * 0.5, llmPhase * 0.5 + Math.PI * 1.35);
      ctx.stroke();
    }
    ctx.restore();
  }

  function drawModelOrb() {
    if (!modelCtx || orbW <= 0 || orbH <= 0) return;
    modelCtx.clearRect(0, 0, orbW, orbH);

    const cx = orbW * 0.5;
    const cy = orbH * 0.49;
    const baseR = Math.min(orbW, orbH) * 0.47 * morph.ringScale;

    const c1 = `${Math.round(morph.r)}, ${Math.round(morph.g)}, ${Math.round(morph.b)}`;
    const c2 = `${Math.round(morph.r2)}, ${Math.round(morph.g2)}, ${Math.round(morph.b2)}`;
    const c3 = `${Math.round(morph.r3)}, ${Math.round(morph.g3)}, ${Math.round(morph.b3)}`;

    // Soft ambient outer glow
    const glow = modelCtx.createRadialGradient(cx, cy, baseR * 0.2, cx, cy, baseR * 1.55);
    glow.addColorStop(0, `rgba(${c1}, 0.34)`);
    glow.addColorStop(0.55, `rgba(${c2}, 0.14)`);
    glow.addColorStop(1, `rgba(${c1}, 0)`);
    modelCtx.fillStyle = glow;
    modelCtx.beginPath();
    modelCtx.arc(cx, cy, baseR * 1.55, 0, Math.PI * 2);
    modelCtx.fill();

    // Closed membrane path
    buildMembranePath(modelCtx, cx, cy, baseR);

    // Inner clipped rendering (body gradient, category motif, click ripples, drag trail)
    modelCtx.save();
    modelCtx.clip();

    const gx = cx + Math.cos(llmPhase * 0.45) * baseR * 0.32;
    const gy = cy + Math.sin(llmPhase * 0.38) * baseR * 0.32;
    const bodyGrad = modelCtx.createRadialGradient(gx, gy, baseR * 0.08, cx, cy, baseR * 1.35);
    bodyGrad.addColorStop(0, `rgba(255, 255, 255, 0.34)`);
    bodyGrad.addColorStop(0.28, `rgba(${c2}, 0.80)`);
    bodyGrad.addColorStop(0.68, `rgba(${c1}, 0.88)`);
    bodyGrad.addColorStop(1, `rgba(${c3}, 0.94)`);
    modelCtx.fillStyle = bodyGrad;
    modelCtx.fillRect(0, 0, orbW, orbH);

    // Category-specific internal motif
    drawCategoryMotif(modelCtx, cx, cy, baseR, targetPhysics?.category || 'general', c1, c2);

    // Drag trail particles (inside membrane)
    for (const pt of llmDragTrail) {
      const a = clamp(pt.life, 0, 1);
      const tg = modelCtx.createRadialGradient(pt.x, pt.y, 0, pt.x, pt.y, pt.r);
      tg.addColorStop(0, `rgba(255, 255, 255, ${(a * 0.55).toFixed(3)})`);
      tg.addColorStop(1, `rgba(${c2}, 0)`);
      modelCtx.fillStyle = tg;
      modelCtx.beginPath();
      modelCtx.arc(pt.x, pt.y, pt.r, 0, Math.PI * 2);
      modelCtx.fill();
    }

    // Expanding internal ripples from exact click coordinates
    for (const rp of llmRipples) {
      const p = rp.life;
      const ease = 1 - Math.pow(1 - p, 2.4);
      const rad = ease * baseR * 1.95 * rp.maxRadius;
      const alpha = (1 - p) * 0.78;
      modelCtx.strokeStyle = `rgba(255, 255, 255, ${alpha.toFixed(3)})`;
      modelCtx.lineWidth = Math.max(1, (1 - p) * 3.8);
      modelCtx.beginPath();
      modelCtx.arc(rp.x, rp.y, rad, 0, Math.PI * 2);
      modelCtx.stroke();

      if (rp.doubleCrest && p > 0.14) {
        const p2 = (p - 0.14) / 0.86;
        const rad2 = (1 - Math.pow(1 - p2, 2.2)) * baseR * 1.5 * rp.maxRadius;
        modelCtx.strokeStyle = `rgba(${c2}, ${((1 - p2) * 0.65).toFixed(3)})`;
        modelCtx.lineWidth = Math.max(0.8, (1 - p2) * 2.5);
        modelCtx.beginPath();
        modelCtx.arc(rp.x, rp.y, rad2, 0, Math.PI * 2);
        modelCtx.stroke();
      }
    }

    modelCtx.restore();

    // Luminous rim stroke
    buildMembranePath(modelCtx, cx, cy, baseR);
    modelCtx.strokeStyle = `rgba(255, 255, 255, 0.42)`;
    modelCtx.lineWidth = morph.lineWidth;
    modelCtx.stroke();
  }

  // ---------------- Animation Loop ----------------
  function frame(ts) {
    if (isHidden) {
      rafId = null;
      return;
    }
    const dt = lastFrameTs ? Math.min(0.05, (ts - lastFrameTs) / 1000) : 0.016;
    lastFrameTs = ts;

    stepPhysics(dt);
    drawDotMatrix();
    drawModelOrb();

    rafId = window.requestAnimationFrame(frame);
  }

  function startLoop() {
    if (rafId != null || isHidden) return;
    lastFrameTs = 0;
    rafId = window.requestAnimationFrame(frame);
  }

  // ---------------- Canvas Pointer Interaction ----------------
  function disturbMembrane(localX, localY, strength) {
    const cx = orbW * 0.5;
    const cy = orbH * 0.49;
    const ang = Math.atan2(localY - cy, localX - cx);
    for (let i = 0; i < NODE_COUNT; i++) {
      const a = (i / NODE_COUNT) * Math.PI * 2;
      let diff = a - ang;
      while (diff > Math.PI) diff -= Math.PI * 2;
      while (diff < -Math.PI) diff += Math.PI * 2;
      const influence = Math.exp(-(diff * diff) / 0.18);
      nodeVel[i] += influence * strength;
    }
  }

  if (modelCanvas) {
    modelCanvas.addEventListener('pointerdown', (e) => {
      const rect = modelCanvas.getBoundingClientRect();
      const x = e.clientX - rect.left;
      const y = e.clientY - rect.top;
      orbPointer.dragging = true;
      orbPointer.inside = true;
      orbPointer.px = x;
      orbPointer.py = y;
      orbPointer.lastX = x;
      orbPointer.lastY = y;
      orbPointer.x = clamp(x / rect.width, 0, 1);
      orbPointer.y = clamp(y / rect.height, 0, 1);
      modelCanvas.classList.add('dragging');
      modelCanvas.setPointerCapture?.(e.pointerId);

      // Spawn internal ripple at exact cursor coordinates
      llmRipples.push({
        x,
        y,
        life: 0,
        speed: morph.rippleSpeed,
        maxRadius: morph.rippleRadius,
        doubleCrest: Boolean(targetPhysics?.doubleCrest),
      });
      if (llmRipples.length > 6) llmRipples.shift();
      disturbMembrane(x, y, 2.2);
    });

    modelCanvas.addEventListener('pointermove', (e) => {
      const rect = modelCanvas.getBoundingClientRect();
      const x = e.clientX - rect.left;
      const y = e.clientY - rect.top;
      orbPointer.inside = true;
      orbPointer.x = clamp(x / rect.width, 0, 1);
      orbPointer.y = clamp(y / rect.height, 0, 1);

      if (orbPointer.dragging) {
        const dx = x - orbPointer.lastX;
        const dy = y - orbPointer.lastY;
        const dist = Math.hypot(dx, dy);
        if (dist > 2) {
          disturbMembrane(x, y, clamp(dist * 0.085, 0.25, 1.9));
          llmDragTrail.push({ x, y, r: 10 + Math.min(dist, 18), life: 0.9 });
          if (llmDragTrail.length > 26) llmDragTrail.shift();
          orbPointer.lastX = x;
          orbPointer.lastY = y;
        }
      }
    });

    const endDrag = () => {
      orbPointer.dragging = false;
      modelCanvas.classList.remove('dragging');
    };
    modelCanvas.addEventListener('pointerup', endDrag);
    modelCanvas.addEventListener('pointercancel', endDrag);
    modelCanvas.addEventListener('pointerleave', () => {
      orbPointer.inside = false;
      endDrag();
    });
  }

  window.addEventListener('pointermove', (e) => {
    pointer.x = e.clientX;
    pointer.y = e.clientY;
    pointer.active = true;
  }, { passive: true });

  window.addEventListener('pointerleave', () => {
    pointer.active = false;
  });

  // ---------------- Modals ----------------
  function openModal(id) {
    closeAllModals();
    const el = document.getElementById(id);
    if (!el) return;
    el.classList.add('open');
    activeModalId = id;
    if (id === 'loginModal') {
      window.setTimeout(() => document.getElementById('identifier')?.focus(), 80);
    }
  }

  function closeAllModals() {
    document.querySelectorAll('.modal-backdrop.open').forEach((m) => m.classList.remove('open'));
    activeModalId = null;
  }

  // Wire modal triggers & backdrop close
  document.querySelectorAll('[data-open-modal]').forEach((btn) => {
    btn.addEventListener('click', () => openModal(btn.getAttribute('data-open-modal')));
  });
  document.querySelectorAll('[data-close-modal]').forEach((btn) => {
    btn.addEventListener('click', closeAllModals);
  });
  document.querySelectorAll('.modal-backdrop').forEach((backdrop) => {
    backdrop.addEventListener('click', (e) => {
      if (e.target === backdrop) closeAllModals();
    });
  });

  document.getElementById('copyModelCodeBtn')?.addEventListener('click', () => {
    copyText(getActiveModelCode(), `Código ${getActiveModelCode()} copiado`);
  });

  // ---------------- Catalog Navigation & Keyboard ----------------
  prevBtn?.addEventListener('click', () => selectModel(activeIndex - 1));
  nextBtn?.addEventListener('click', () => selectModel(activeIndex + 1));

  themeToggle?.addEventListener('click', () => {
    const curr = document.documentElement.getAttribute('data-theme') || 'dark';
    setTheme(curr === 'dark' ? 'light' : 'dark');
  });

  window.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && activeModalId) {
      closeAllModals();
      return;
    }
    if (activeModalId) return;
    const tag = (e.target?.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
    if (e.key === 'ArrowLeft') selectModel(activeIndex - 1);
    else if (e.key === 'ArrowRight') selectModel(activeIndex + 1);
  });

  // ---------------- Admin Login Form (Preserved Contract) ----------------
  const loginForm = document.getElementById('loginForm');
  const loginError = document.getElementById('loginError');
  const loginBtn = document.getElementById('loginBtn');

  loginForm?.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!loginError || !loginBtn) return;
    loginError.style.display = 'none';
    loginBtn.disabled = true;
    loginBtn.textContent = 'Verificando...';

    try {
      const res = await fetch('/api/admin/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          identifier: document.getElementById('identifier').value.trim(),
          password: document.getElementById('password').value,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || 'Error al iniciar sesión');
      window.location.href = '/app';
    } catch (err) {
      loginError.textContent = err.message;
      loginError.style.display = 'block';
      loginBtn.disabled = false;
      loginBtn.textContent = 'Continuar';
    }
  });

  // ---------------- Lifecycle ----------------
  document.addEventListener('visibilitychange', () => {
    isHidden = document.hidden;
    if (!isHidden) {
      refreshModels();
      startLoop();
    }
  });

  window.addEventListener('resize', resizeCanvases, { passive: true });
  if (typeof ResizeObserver !== 'undefined' && modelCanvas) {
    new ResizeObserver(resizeCanvases).observe(modelCanvas);
  }

  initTheme();
  renderSpotlight();
  resizeCanvases();
  startLoop();
  refreshModels();
  window.setInterval(() => {
    if (!document.hidden) refreshModels();
  }, REFRESH_INTERVAL_MS);
})();
