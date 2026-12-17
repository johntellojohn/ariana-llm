/* Ariana LLM Platform — Console Frontend */

const state = {
  days: 7,
  models: [],
  keys: [],
  nodes: [],
  pgMessages: [],
};

// ---------------- Helpers ----------------
async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  });
  if (res.status === 401) {
    window.location.href = '/login';
    throw new Error('Sesión expirada');
  }
  const text = await res.text();
  let data = {};
  try { data = text ? JSON.parse(text) : {}; } catch { data = { raw: text }; }
  if (!res.ok) {
    const msg = (data.detail && (typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail))) || 'Error en la solicitud';
    throw new Error(msg);
  }
  return data;
}

function fmtUsd(val, digits = 4) {
  const n = Number(val || 0);
  return '$' + n.toFixed(digits);
}

function fmtNum(val) {
  return Number(val || 0).toLocaleString('en-US');
}

function fmtDate(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  return d.toLocaleString('es-EC', { dateStyle: 'short', timeStyle: 'short' });
}

function esc(s) {
  return String(s ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;');
}

function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  setTimeout(() => el.classList.remove('show'), 3200);
}

function openModal(html) {
  document.getElementById('modalContent').innerHTML = html;
  document.getElementById('modalBackdrop').classList.add('open');
}

function closeModal() {
  document.getElementById('modalBackdrop').classList.remove('open');
}

document.getElementById('modalBackdrop').addEventListener('click', (e) => {
  if (e.target.id === 'modalBackdrop') closeModal();
});

function drawSparkline(svgId, values, color) {
  const svg = document.getElementById(svgId);
  if (!svg) return;
  if (!values || !values.length) { svg.innerHTML = ''; return; }
  const max = Math.max(...values, 1);
  const w = 200, h = 34, pad = 3;
  const step = values.length > 1 ? (w - pad * 2) / (values.length - 1) : 0;
  const pts = values.map((v, i) => {
    const x = pad + i * step;
    const y = h - pad - ((v / max) * (h - pad * 2));
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(' ');
  svg.innerHTML = `<polyline fill="none" stroke="${color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" points="${pts}" />`;
}

// ---------------- Navigation ----------------
function switchView(name) {
  document.querySelectorAll('.view-panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.nav-item[data-view]').forEach(b => b.classList.remove('active'));
  const panel = document.getElementById('view-' + name);
  if (panel) panel.classList.add('active');
  const nav = document.querySelector(`.nav-item[data-view="${name}"]`);
  if (nav) nav.classList.add('active');

  if (name === 'home') loadDashboard();
  if (name === 'models') loadModels();
  if (name === 'keys') loadKeys();
  if (name === 'billing') loadBilling();
  if (name === 'logs') loadLogs();
  if (name === 'playground') initPlayground();
  if (name === 'datasets') loadDatasets();
  if (name === 'nodes') loadNodes();
}

document.querySelectorAll('.nav-item[data-view]').forEach(btn => {
  btn.addEventListener('click', () => switchView(btn.dataset.view));
});

document.querySelectorAll('#rangePills .range-pill').forEach(pill => {
  pill.addEventListener('click', () => {
    document.querySelectorAll('#rangePills .range-pill').forEach(p => p.classList.remove('active'));
    pill.classList.add('active');
    state.days = Number(pill.dataset.days);
    loadDashboard();
  });
});

document.getElementById('logoutBtn').addEventListener('click', async () => {
  await api('/api/admin/auth/logout', { method: 'POST' });
  window.location.href = '/login';
});

// ---------------- Dashboard ----------------
async function loadDashboard() {
  try {
    const data = await api(`/api/admin/dashboard?days=${state.days}`);
    const k = data.kpis;
    document.getElementById('kpiTotalTokens').textContent = fmtNum(k.total_tokens);
    document.getElementById('kpiTokensSub').textContent = `${fmtNum(k.prompt_tokens)} in / ${fmtNum(k.completion_tokens)} out`;
    document.getElementById('kpiTotalRequests').textContent = fmtNum(k.total_requests);
    document.getElementById('kpiLatencySub').textContent = k.avg_tokens_per_sec ? `${k.avg_tokens_per_sec} tok/s` : '—';
    document.getElementById('kpiPeriodSpend').textContent = fmtUsd(k.period_spend_usd, 4);
    document.getElementById('kpiAmountDue').textContent = fmtUsd(k.total_amount_due_usd, 4);
    document.getElementById('kpiCreditBalance').textContent = fmtUsd(k.total_credit_balance_usd, 4);
    document.getElementById('kpiKeysFoot').textContent = `${k.active_keys} activas / ${k.total_keys} totales`;

    const badge = document.getElementById('kpiNodesBadge');
    badge.textContent = `${k.nodes_online}/${k.nodes_total} online`;
    badge.className = 'badge ' + (k.nodes_online > 0 ? 'badge-green' : 'badge-rose');

    if (data.gpu && data.gpu.available && data.gpu.gpus.length) {
      const g = data.gpu.gpus[0];
      document.getElementById('kpiGpuMem').textContent = `${(g.memory_used_mib / 1024).toFixed(1)} / ${(g.memory_total_mib / 1024).toFixed(1)} GB`;
      document.getElementById('kpiGpuBar').style.width = `${g.memory_used_pct}%`;
      document.getElementById('kpiGpuFoot').textContent = `${g.name} · ${g.temperature_c}°C · ${g.utilization_pct}% GPU`;
    } else {
      document.getElementById('kpiGpuMem').textContent = 'Sin GPU local';
      document.getElementById('kpiGpuBar').style.width = '0%';
      document.getElementById('kpiGpuFoot').textContent = 'Ollama remoto o sin nvidia-smi';
    }

    drawSparkline('sparkTokens', data.series.map(s => s.tokens), '#f43f5e');
    drawSparkline('sparkRequests', data.series.map(s => s.requests), '#10a37f');
    drawSparkline('sparkSpend', data.series.map(s => s.cost_usd), '#7c5cff');

    // Running models in VRAM
    const runBox = document.getElementById('homeRunningModels');
    if (data.running_models && data.running_models.length) {
      runBox.innerHTML = data.running_models.map(r => {
        const gb = r.size_vram ? (r.size_vram / 1e9).toFixed(2) + ' GB VRAM' : '';
        return `<span class="badge badge-green" style="margin:3px;">● ${esc(r.name)} (${esc(r.node)}) ${gb}</span>`;
      }).join('');
    } else {
      runBox.textContent = 'Ningún modelo cargado actualmente en VRAM (se cargan bajo demanda al recibir una petición).';
    }

    // Right rail models
    state.models = data.recommended_models || [];
    const rail = document.getElementById('homeModelsRail');
    rail.innerHTML = state.models.map(m => {
      const code = m.tier.slice(0, 3).toUpperCase();
      const statusDot = m.is_loaded_in_vram
        ? '<span class="badge badge-green">VRAM</span>'
        : (m.is_installed_on_node === true ? '<span class="badge">Listo</span>' : '');
      return `
        <div class="model-rail-item" onclick="switchView('models')">
          <div class="model-badge-icon tier-${esc(m.tier)}">${esc(code)}</div>
          <div style="min-width:0; flex:1;">
            <div style="display:flex; justify-content:space-between; gap:6px; align-items:center;">
              <strong style="font-size:13px;">${esc(m.display_name)}</strong>
              ${statusDot}
            </div>
            <div class="mono muted" style="font-size:11px;">${esc(m.alias)} · ${fmtUsd(m.current_input_price_per_1m, 2)}/${fmtUsd(m.current_output_price_per_1m, 2)}</div>
            <div class="muted" style="font-size:11.5px; margin-top:2px; line-height:1.35;">${esc(m.reference_equivalent)}</div>
          </div>
        </div>
      `;
    }).join('');
  } catch (e) {
    toast(e.message);
  }
}

// ---------------- Models & Versioned Pricing ----------------
async function loadModels() {
  try {
    const [mData, nData] = await Promise.all([api('/api/admin/models'), api('/api/admin/nodes')]);
    state.models = mData.models || [];
    state.nodes = nData.nodes || [];
    const tbody = document.getElementById('modelsTableBody');
    tbody.innerHTML = state.models.map(m => {
      const nodeBadge = m.is_loaded_in_vram
        ? '<span class="badge badge-green">En VRAM</span>'
        : (m.is_installed_on_node === true
          ? '<span class="badge badge-cyan">Instalado</span>'
          : (m.is_installed_on_node === false ? '<span class="badge badge-amber">Sin descargar</span>' : '<span class="badge">Externo</span>'));
      return `
        <tr>
          <td>
            <div style="display:flex; align-items:center; gap:9px;">
              <div class="model-badge-icon tier-${esc(m.tier)}" style="width:28px; height:28px; font-size:9px;">${esc(m.tier.slice(0,3).toUpperCase())}</div>
              <div>
                <div class="mono" style="font-weight:700;">${esc(m.alias)}</div>
                <div class="muted" style="font-size:11.5px;">${esc(m.display_name)}</div>
              </div>
            </div>
          </td>
          <td>
            <span class="badge badge-violet">${esc(m.tier_label)}</span>
            <div class="muted" style="font-size:11.5px; margin-top:4px; max-width:260px;">${esc(m.reference_equivalent)}</div>
          </td>
          <td>
            <div class="mono">${esc(m.backend_model)}</div>
            <div class="muted" style="font-size:11px;">Nodo: ${esc(m.node_name || '—')}</div>
          </td>
          <td class="mono">~${m.vram_estimate_gb} GB<div class="muted" style="font-size:11px;">keep_alive: ${esc(m.keep_alive)}</div></td>
          <td>
            <div class="mono">In: <strong>${fmtUsd(m.current_input_price_per_1m, 4)}</strong></div>
            <div class="mono">Out: <strong>${fmtUsd(m.current_output_price_per_1m, 4)}</strong></div>
            <span class="badge" style="margin-top:3px;">Tarifa v${m.active_price_version}</span>
          </td>
          <td>
            ${m.is_active ? '<span class="badge badge-green">Activo</span>' : '<span class="badge badge-rose">Pausado</span>'}
            <div style="margin-top:4px;">${nodeBadge}</div>
          </td>
          <td>
            <div style="display:flex; gap:6px; flex-wrap:wrap;">
              <button class="btn btn-sm btn-accent" onclick="openPriceModal(${m.id})">Precio</button>
              <button class="btn btn-sm" onclick="openPriceHistoryModal(${m.id})">Historial</button>
              <button class="btn btn-sm" onclick="openEditModelModal(${m.id})">Editar</button>
            </div>
          </td>
        </tr>
      `;
    }).join('');
  } catch (e) {
    toast(e.message);
  }
}

function openPriceModal(modelId) {
  const m = state.models.find(x => x.id === modelId);
  if (!m) return;
  openModal(`
    <div class="modal-header">
      <h3>Cambiar tarifa — <span class="mono">${esc(m.alias)}</span></h3>
      <button class="btn btn-sm" onclick="closeModal()">✕</button>
    </div>
    <p class="muted" style="font-size:12.5px; margin-top:0;">
      Tarifa vigente actual (v${m.active_price_version}): Entrada <strong>${fmtUsd(m.current_input_price_per_1m, 4)}</strong> / Salida <strong>${fmtUsd(m.current_output_price_per_1m, 4)}</strong> por 1M tokens.<br/>
      <strong>Garantía histórica:</strong> este cambio crea la versión v${m.active_price_version + 1} desde ahora; todo consumo previo mantiene su tarifa anterior.
    </p>
    <div class="form-grid">
      <div class="field">
        <label>Nuevo precio Entrada (USD / 1M tokens)</label>
        <input id="pIn" type="number" step="0.0001" min="0" class="input" value="${m.current_input_price_per_1m}" />
      </div>
      <div class="field">
        <label>Nuevo precio Salida (USD / 1M tokens)</label>
        <input id="pOut" type="number" step="0.0001" min="0" class="input" value="${m.current_output_price_per_1m}" />
      </div>
      <div class="field full">
        <label>Motivo / Nota del cambio</label>
        <input id="pNote" class="input" placeholder="Ej. Ajuste de tarifa Q1 por actualización de modelo" value="Actualización de tarifa" />
      </div>
    </div>
    <div class="modal-footer">
      <button class="btn" onclick="closeModal()">Cancelar</button>
      <button class="btn btn-primary" onclick="submitPriceChange(${m.id})">Guardar nueva versión</button>
    </div>
  `);
}

async function submitPriceChange(modelId) {
  try {
    const res = await api(`/api/admin/models/${modelId}/price`, {
      method: 'POST',
      body: JSON.stringify({
        input_price_per_1m: Number(document.getElementById('pIn').value),
        output_price_per_1m: Number(document.getElementById('pOut').value),
        change_note: document.getElementById('pNote').value.trim() || 'Actualización de tarifa',
      }),
    });
    closeModal();
    toast(`Tarifa actualizada a v${res.new_version} (historial preservado)`);
    loadModels();
  } catch (e) { toast(e.message); }
}

async function openPriceHistoryModal(modelId) {
  try {
    const data = await api(`/api/admin/models/${modelId}/price-history`);
    openModal(`
      <div class="modal-header">
        <h3>Historial de tarifas — <span class="mono">${esc(data.model_alias)}</span></h3>
        <button class="btn btn-sm" onclick="closeModal()">✕</button>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Ver.</th><th>Entrada / 1M</th><th>Salida / 1M</th><th>Vigente desde</th><th>Vigente hasta</th><th>Nota</th></tr></thead>
          <tbody>
            ${data.history.map(h => `
              <tr>
                <td><span class="badge ${h.is_current ? 'badge-green' : ''}">v${h.version}</span></td>
                <td class="mono">${fmtUsd(h.input_price_per_1m, 4)}</td>
                <td class="mono">${fmtUsd(h.output_price_per_1m, 4)}</td>
                <td class="mono">${fmtDate(h.effective_from)}</td>
                <td class="mono">${h.effective_to ? fmtDate(h.effective_to) : '<span class="badge badge-green">Vigente</span>'}</td>
                <td>${esc(h.change_note)}</td>
              </tr>
            `).join('')}
          </tbody>
        </table>
      </div>
      <div class="modal-footer"><button class="btn" onclick="closeModal()">Cerrar</button></div>
    `);
  } catch (e) { toast(e.message); }
}

function openCreateModelModal() {
  const nodeOpts = state.nodes.map(n => `<option value="${n.id}">${esc(n.name)} (${esc(n.engine)})</option>`).join('');
  openModal(`
    <div class="modal-header"><h3>Nuevo Modelo en Catálogo Ariana</h3><button class="btn btn-sm" onclick="closeModal()">✕</button></div>
    <div class="form-grid">
      <div class="field"><label>Alias API (ej. ariana-ultra)</label><input id="mAlias" class="input mono" placeholder="ariana-ultra" /></div>
      <div class="field"><label>Nombre visible</label><input id="mDisplay" class="input" placeholder="Ariana Ultra" /></div>
      <div class="field"><label>Nivel (tier)</label>
        <select id="mTier" class="select">
          <option value="fast">fast</option><option value="pro" selected>pro</option>
          <option value="vision">vision</option><option value="embed">embed</option>
          <option value="reason">reason</option><option value="ultra">ultra</option><option value="custom">custom (Propio ML)</option>
        </select>
      </div>
      <div class="field"><label>Etiqueta Nivel</label><input id="mTierLabel" class="input" value="Nivel 3 — Alto Razonamiento" /></div>
      <div class="field full"><label>Equivalencia de referencia (visible en panel y docs)</label><input id="mRef" class="input" placeholder="Ref. cercano a GPT-4o en español y tool calling" /></div>
      <div class="field"><label>Nodo GPU</label><select id="mNode" class="select">${nodeOpts}</select></div>
      <div class="field"><label>Modelo real en Ollama / vLLM</label><input id="mBackend" class="input mono" placeholder="qwen3:32b" /></div>
      <div class="field"><label>Precio Entrada (USD/1M)</label><input id="mIn" type="number" step="0.0001" value="0.25" class="input" /></div>
      <div class="field"><label>Precio Salida (USD/1M)</label><input id="mOut" type="number" step="0.0001" value="0.75" class="input" /></div>
      <div class="field"><label>VRAM aprox. (GB)</label><input id="mVram" type="number" step="0.5" value="9.0" class="input" /></div>
      <div class="field"><label>Keep Alive Ollama</label><input id="mKeep" class="input mono" value="10m" /></div>
      <div class="field full"><label>Descripción</label><textarea id="mDesc" class="textarea"></textarea></div>
    </div>
    <div class="modal-footer">
      <button class="btn" onclick="closeModal()">Cancelar</button>
      <button class="btn btn-primary" onclick="submitCreateModel()">Crear modelo</button>
    </div>
  `);
}

async function submitCreateModel() {
  try {
    await api('/api/admin/models', {
      method: 'POST',
      body: JSON.stringify({
        alias: document.getElementById('mAlias').value.trim(),
        display_name: document.getElementById('mDisplay').value.trim(),
        tier: document.getElementById('mTier').value,
        tier_label: document.getElementById('mTierLabel').value.trim(),
        reference_equivalent: document.getElementById('mRef').value.trim(),
        node_id: Number(document.getElementById('mNode').value),
        backend_model: document.getElementById('mBackend').value.trim(),
        input_price_per_1m: Number(document.getElementById('mIn').value),
        output_price_per_1m: Number(document.getElementById('mOut').value),
        vram_estimate_gb: Number(document.getElementById('mVram').value),
        keep_alive: document.getElementById('mKeep').value.trim() || '10m',
        description: document.getElementById('mDesc').value.trim(),
      }),
    });
    closeModal();
    toast('Modelo creado con tarifa v1');
    loadModels();
  } catch (e) { toast(e.message); }
}

function openEditModelModal(modelId) {
  const m = state.models.find(x => x.id === modelId);
  if (!m) return;
  const nodeOpts = state.nodes.map(n => `<option value="${n.id}" ${n.id === m.node_id ? 'selected' : ''}>${esc(n.name)}</option>`).join('');
  openModal(`
    <div class="modal-header"><h3>Editar <span class="mono">${esc(m.alias)}</span></h3><button class="btn btn-sm" onclick="closeModal()">✕</button></div>
    <div class="form-grid">
      <div class="field"><label>Nombre visible</label><input id="emDisplay" class="input" value="${esc(m.display_name)}" /></div>
      <div class="field"><label>Etiqueta Nivel</label><input id="emTierLabel" class="input" value="${esc(m.tier_label)}" /></div>
      <div class="field full"><label>Equivalencia de referencia</label><input id="emRef" class="input" value="${esc(m.reference_equivalent)}" /></div>
      <div class="field"><label>Nodo GPU</label><select id="emNode" class="select">${nodeOpts}</select></div>
      <div class="field"><label>Modelo Backend (Ollama/vLLM)</label><input id="emBackend" class="input mono" value="${esc(m.backend_model)}" /></div>
      <div class="field"><label>Context Window</label><input id="emCtx" type="number" class="input" value="${m.context_window}" /></div>
      <div class="field"><label>Keep Alive</label><input id="emKeep" class="input mono" value="${esc(m.keep_alive)}" /></div>
      <div class="field"><label>Estado</label>
        <select id="emActive" class="select"><option value="true" ${m.is_active ? 'selected' : ''}>Activo</option><option value="false" ${!m.is_active ? 'selected' : ''}>Pausado</option></select>
      </div>
      <div class="field"><label>Visible en Docs públicas</label>
        <select id="emPublic" class="select"><option value="true" ${m.is_public ? 'selected' : ''}>Sí</option><option value="false" ${!m.is_public ? 'selected' : ''}>Solo interno</option></select>
      </div>
    </div>
    <div class="modal-footer">
      <button class="btn" onclick="closeModal()">Cancelar</button>
      <button class="btn btn-primary" onclick="submitEditModel(${m.id})">Guardar cambios</button>
    </div>
  `);
}

async function submitEditModel(modelId) {
  try {
    await api(`/api/admin/models/${modelId}`, {
      method: 'PATCH',
      body: JSON.stringify({
        display_name: document.getElementById('emDisplay').value.trim(),
        tier_label: document.getElementById('emTierLabel').value.trim(),
        reference_equivalent: document.getElementById('emRef').value.trim(),
        node_id: Number(document.getElementById('emNode').value),
        backend_model: document.getElementById('emBackend').value.trim(),
        context_window: Number(document.getElementById('emCtx').value),
        keep_alive: document.getElementById('emKeep').value.trim(),
        is_active: document.getElementById('emActive').value === 'true',
        is_public: document.getElementById('emPublic').value === 'true',
      }),
    });
    closeModal();
    toast('Modelo actualizado');
    loadModels();
  } catch (e) { toast(e.message); }
}

// ---------------- API Keys ----------------
async function loadKeys() {
  try {
    const data = await api('/api/admin/keys');
    state.keys = data.keys || [];
    const tbody = document.getElementById('keysTableBody');
    if (!state.keys.length) {
      tbody.innerHTML = '<tr><td colspan="8" class="muted">Todavía no has creado API Keys. Crea una para EVA o para cada demo.</td></tr>';
      return;
    }
    tbody.innerHTML = state.keys.map(k => {
      const modeBadge = k.billing_mode === 'prepaid'
        ? '<span class="badge badge-cyan">Pre-pago</span>'
        : '<span class="badge badge-amber">Post-pago</span>';
      const balanceCell = k.billing_mode === 'prepaid'
        ? `<div class="mono" style="color:#67e8f9;">Saldo: ${fmtUsd(k.credit_balance_usd, 4)}</div>`
        : `<div class="mono" style="color:#fbbf24;">Debe: ${fmtUsd(k.amount_due_usd, 4)}</div>`;
      return `
        <tr>
          <td>
            <strong>${esc(k.name)}</strong>
            <div class="muted" style="font-size:11.5px;">${esc(k.owner_label)} · <span class="badge">${esc(k.environment)}</span></div>
          </td>
          <td class="mono">${esc(k.key_prefix)}</td>
          <td>${modeBadge}<div class="muted mono" style="font-size:11px; margin-top:3px;">${k.rpm_limit} RPM</div></td>
          <td class="mono" style="font-size:11.5px;">${k.allowed_models.includes('*') ? 'Todos (*)' : esc(k.allowed_models.join(', '))}</td>
          <td class="mono">${fmtUsd(k.total_consumed_usd, 4)}<div class="muted" style="font-size:11px;">${fmtNum(k.total_requests)} req · ${fmtNum(k.total_tokens)} tok</div></td>
          <td>${balanceCell}</td>
          <td>${k.is_active ? '<span class="badge badge-green">Activa</span>' : '<span class="badge badge-rose">Pausada</span>'}</td>
          <td>
            <div style="display:flex; gap:6px; flex-wrap:wrap;">
              <button class="btn btn-sm" onclick="viewKeyBilling(${k.id})">Cuenta</button>
              <button class="btn btn-sm ${k.is_active ? 'btn-danger' : 'btn-accent'}" onclick="toggleKeyStatus(${k.id}, ${!k.is_active})">${k.is_active ? 'Pausar' : 'Activar'}</button>
            </div>
          </td>
        </tr>
      `;
    }).join('');
  } catch (e) { toast(e.message); }
}

async function openCreateKeyModal() {
  if (!state.models.length) {
    try { const m = await api('/api/admin/models'); state.models = m.models || []; } catch {}
  }
  const modelChecks = state.models.map(m =>
    `<label style="display:inline-flex; gap:6px; align-items:center; margin-right:12px; font-size:12.5px;"><input type="checkbox" class="kModelChk" value="${esc(m.alias)}" /> <span class="mono">${esc(m.alias)}</span></label>`
  ).join('');
  openModal(`
    <div class="modal-header"><h3>Crear nueva API Key</h3><button class="btn btn-sm" onclick="closeModal()">✕</button></div>
    <div class="form-grid">
      <div class="field"><label>Nombre del Token</label><input id="kName" class="input" placeholder="Ej. EVA Producción / Demo Clínica Norte" /></div>
      <div class="field"><label>Cliente / Proyecto (dueño)</label><input id="kOwner" class="input" placeholder="Ej. Clínica Norte" /></div>
      <div class="field"><label>Entorno</label>
        <select id="kEnv" class="select"><option value="prod">Producción (ak_live_)</option><option value="demo" selected>Demo (ak_demo_)</option><option value="internal">Interno (ak_int_)</option></select>
      </div>
      <div class="field"><label>Modalidad de cobro</label>
        <select id="kBillMode" class="select"><option value="postpaid" selected>Post-pago (cuánto consumí / debo)</option><option value="prepaid">Pre-pago (saldo de créditos USD)</option></select>
      </div>
      <div class="field"><label>Crédito inicial USD (si es Pre-pago)</label><input id="kCredit" type="number" step="0.5" min="0" value="0" class="input" /></div>
      <div class="field"><label>Límite mensual USD (opcional Post-pago)</label><input id="kLimit" type="number" step="1" min="0" placeholder="Sin límite" class="input" /></div>
      <div class="field"><label>Límite velocidad (RPM)</label><input id="kRpm" type="number" min="0" value="60" class="input" /></div>
      <div class="field" style="justify-content:center;">
        <label style="display:flex; gap:8px; align-items:center; margin-top:16px; cursor:pointer;">
          <input id="kCapture" type="checkbox" /> Capturar muestras para Dataset ML (opt-in)
        </label>
      </div>
      <div class="field full">
        <label>Modelos permitidos (deja todos sin marcar para permitir <code>*</code>)</label>
        <div style="padding:8px 0;">${modelChecks}</div>
      </div>
    </div>
    <div class="modal-footer">
      <button class="btn" onclick="closeModal()">Cancelar</button>
      <button class="btn btn-primary" onclick="submitCreateKey()">Generar API Key</button>
    </div>
  `);
}

async function submitCreateKey() {
  try {
    const selected = [...document.querySelectorAll('.kModelChk:checked')].map(c => c.value);
    const limRaw = document.getElementById('kLimit').value.trim();
    const res = await api('/api/admin/keys', {
      method: 'POST',
      body: JSON.stringify({
        name: document.getElementById('kName').value.trim(),
        owner_label: document.getElementById('kOwner').value.trim() || 'Interno',
        environment: document.getElementById('kEnv').value,
        billing_mode: document.getElementById('kBillMode').value,
        initial_credit_usd: Number(document.getElementById('kCredit').value || 0),
        monthly_limit_usd: limRaw !== '' ? Number(limRaw) : null,
        rpm_limit: Number(document.getElementById('kRpm').value || 60),
        capture_dataset_opt_in: document.getElementById('kCapture').checked,
        allowed_models: selected.length ? selected : ['*'],
      }),
    });

    openModal(`
      <div class="modal-header"><h3>¡API Key creada! Guárdala ahora</h3><button class="btn btn-sm" onclick="closeModal()">✕</button></div>
      <p class="muted" style="font-size:13px;">Por seguridad esta clave completa solo se muestra <strong>una única vez</strong>:</p>
      <div class="code-block" style="color:#34d399; font-weight:700; margin-bottom:14px;">${esc(res.api_key)}</div>
      <p class="muted" style="font-size:12.5px;">Configuración lista para EVA o cliente OpenAI:</p>
      <div class="code-block">BASE_URL=${esc(window.ARIANA_PUBLIC_URL)}/v1
API_KEY=${esc(res.api_key)}</div>
      <div class="modal-footer">
        <button class="btn btn-accent" onclick="navigator.clipboard.writeText('${esc(res.api_key)}'); toast('Token copiado al portapapeles');">Copiar API Key</button>
        <button class="btn btn-primary" onclick="closeModal(); loadKeys(); loadDashboard();">Listo</button>
      </div>
    `);
  } catch (e) { toast(e.message); }
}

async function toggleKeyStatus(id, active) {
  try {
    await api(`/api/admin/keys/${id}`, { method: 'PATCH', body: JSON.stringify({ is_active: active }) });
    toast(active ? 'API Key activada' : 'API Key pausada');
    loadKeys();
  } catch (e) { toast(e.message); }
}

function viewKeyBilling(keyId) {
  switchView('billing');
  setTimeout(() => {
    document.getElementById('billKeySelect').value = String(keyId);
    loadBilling();
  }, 120);
}

// ---------------- Billing ----------------
async function loadBilling() {
  try {
    if (!state.keys.length) {
      const kd = await api('/api/admin/keys');
      state.keys = kd.keys || [];
    }
    const sel = document.getElementById('billKeySelect');
    const prevVal = sel.value;
    sel.innerHTML = '<option value="">Todos los clientes (Global)</option>' +
      state.keys.map(k => `<option value="${k.id}">${esc(k.name)} — ${esc(k.owner_label)}</option>`).join('');
    sel.value = prevVal;

    const params = new URLSearchParams();
    if (sel.value) params.set('api_key_id', sel.value);
    const sd = document.getElementById('billStartDate').value;
    const ed = document.getElementById('billEndDate').value;
    if (sd) params.set('start_date', sd);
    if (ed) params.set('end_date', ed);

    const data = await api(`/api/admin/billing/statement?${params.toString()}`);
    const ledgerBox = document.getElementById('billLedgerContainer');

    let breakdown = [];
    if (data.scope === 'key') {
      const s = data.statement;
      document.getElementById('billPeriodCost').textContent = fmtUsd(s.period.cost_usd, 4);
      document.getElementById('billLifetimeConsumed').textContent = fmtUsd(s.lifetime.total_consumed_usd, 4);
      document.getElementById('billLifetimePaid').textContent = fmtUsd(s.billing_mode === 'prepaid' ? s.lifetime.total_topups_usd : s.lifetime.total_payments_usd, 4);
      document.getElementById('billBalanceDue').textContent = s.billing_mode === 'prepaid'
        ? `Crédito ${fmtUsd(s.lifetime.credit_balance_usd, 4)}`
        : `Debe ${fmtUsd(s.lifetime.amount_due_usd, 4)}`;
      breakdown = s.tariff_breakdown || [];

      ledgerBox.style.display = 'block';
      const lbody = document.getElementById('billLedgerBody');
      lbody.innerHTML = (s.ledger || []).length
        ? s.ledger.map(e => `
            <tr>
              <td class="mono">${fmtDate(e.created_at)}</td>
              <td><span class="badge badge-green">${esc(e.entry_type)}</span></td>
              <td class="mono">${fmtUsd(e.amount_usd, 4)}</td>
              <td class="mono">${esc(e.reference || '—')}</td>
              <td>${esc(e.note)}</td>
              <td>${esc(e.created_by)}</td>
            </tr>`).join('')
        : '<tr><td colspan="6" class="muted">Sin pagos ni recargas registradas para este token.</td></tr>';
    } else {
      const sm = data.summary;
      document.getElementById('billPeriodCost').textContent = fmtUsd(sm.period_cost_usd, 4);
      document.getElementById('billLifetimeConsumed').textContent = fmtUsd(sm.lifetime_consumed_usd, 4);
      document.getElementById('billLifetimePaid').textContent = fmtUsd(sm.lifetime_payments_usd, 4);
      document.getElementById('billBalanceDue').textContent = `Debe ${fmtUsd(sm.total_amount_due_usd, 4)}`;
      breakdown = data.tariff_breakdown || [];
      ledgerBox.style.display = 'none';
    }

    const tb = document.getElementById('billTariffBody');
    tb.innerHTML = breakdown.length
      ? breakdown.map(r => `
          <tr>
            <td class="mono"><strong>${esc(r.model_alias)}</strong></td>
            <td><span class="badge">Tarifa #${r.price_version_id || '—'}</span></td>
            <td class="mono">${fmtUsd(r.applied_input_price_per_1m, 4)} / ${fmtUsd(r.applied_output_price_per_1m, 4)}</td>
            <td class="mono muted">${fmtDate(r.first_seen)} → ${fmtDate(r.last_seen)}</td>
            <td class="mono">${fmtNum(r.requests)}</td>
            <td class="mono">${fmtNum(r.prompt_tokens)} / ${fmtNum(r.completion_tokens)}</td>
            <td class="mono"><strong>${fmtUsd(r.cost_usd, 6)}</strong></td>
          </tr>`).join('')
      : '<tr><td colspan="7" class="muted">Aún no hay consumo registrado en este rango.</td></tr>';
  } catch (e) { toast(e.message); }
}

function openLedgerModal() {
  const opts = state.keys.map(k => `<option value="${k.id}">${esc(k.name)} (${esc(k.billing_mode)})</option>`).join('');
  openModal(`
    <div class="modal-header"><h3>Registrar Pago o Recarga de Crédito</h3><button class="btn btn-sm" onclick="closeModal()">✕</button></div>
    <div class="form-grid">
      <div class="field full"><label>API Key / Cliente</label><select id="lKey" class="select">${opts}</select></div>
      <div class="field"><label>Tipo de movimiento</label>
        <select id="lType" class="select">
          <option value="payment_received">Pago recibido (baja deuda post-pago)</option>
          <option value="credit_topup">Recarga de crédito (suma saldo pre-pago)</option>
          <option value="adjustment">Ajuste manual</option>
        </select>
      </div>
      <div class="field"><label>Monto USD</label><input id="lAmt" type="number" step="0.01" class="input" value="10.00" /></div>
      <div class="field"><label>Referencia / Factura</label><input id="lRef" class="input" placeholder="Ej. FAC-00123 / Transferencia" /></div>
      <div class="field"><label>Nota</label><input id="lNote" class="input" placeholder="Pago mes actual" /></div>
    </div>
    <div class="modal-footer">
      <button class="btn" onclick="closeModal()">Cancelar</button>
      <button class="btn btn-primary" onclick="submitLedger()">Guardar movimiento</button>
    </div>
  `);
}

async function submitLedger() {
  try {
    await api('/api/admin/billing/ledger', {
      method: 'POST',
      body: JSON.stringify({
        api_key_id: Number(document.getElementById('lKey').value),
        entry_type: document.getElementById('lType').value,
        amount_usd: Number(document.getElementById('lAmt').value),
        reference: document.getElementById('lRef').value.trim(),
        note: document.getElementById('lNote').value.trim(),
      }),
    });
    closeModal();
    toast('Movimiento contable registrado');
    loadBilling();
  } catch (e) { toast(e.message); }
}

function exportBillingCsv() {
  const params = new URLSearchParams();
  const k = document.getElementById('billKeySelect').value;
  const sd = document.getElementById('billStartDate').value;
  const ed = document.getElementById('billEndDate').value;
  if (k) params.set('api_key_id', k);
  if (sd) params.set('start_date', sd);
  if (ed) params.set('end_date', ed);
  window.location.href = `/api/admin/billing/export.csv?${params.toString()}`;
}

// ---------------- Logs ----------------
async function loadLogs() {
  try {
    const data = await api('/api/admin/logs?limit=100');
    const tbody = document.getElementById('logsTableBody');
    tbody.innerHTML = (data.logs || []).length
      ? data.logs.map(l => `
          <tr>
            <td class="mono muted">${fmtDate(l.created_at)}</td>
            <td><strong>${esc(l.api_key_name)}</strong><div class="muted" style="font-size:11px;">${esc(l.owner_label)}</div></td>
            <td class="mono">${esc(l.model_alias)}<div class="muted" style="font-size:10.5px;">${esc(l.backend_model)}</div></td>
            <td class="mono">${fmtNum(l.prompt_tokens)} / ${fmtNum(l.completion_tokens)}</td>
            <td class="mono muted">${fmtUsd(l.applied_input_price_per_1m, 3)} / ${fmtUsd(l.applied_output_price_per_1m, 3)}</td>
            <td class="mono"><strong>${fmtUsd(l.cost_usd, 6)}</strong></td>
            <td class="mono">${l.total_ms} ms ${l.tokens_per_sec ? `· ${l.tokens_per_sec} t/s` : ''}</td>
            <td><span class="badge ${l.status_code < 400 ? 'badge-green' : 'badge-rose'}">${l.status_code}</span></td>
          </tr>`).join('')
      : '<tr><td colspan="8" class="muted">Sin peticiones registradas aún.</td></tr>';
  } catch (e) { toast(e.message); }
}

// ---------------- Playground ----------------
async function initPlayground() {
  if (!state.models.length) {
    try { const d = await api('/api/admin/models'); state.models = d.models || []; } catch {}
  }
  const sel = document.getElementById('pgModel');
  const chatModels = state.models.filter(m => m.is_active && !(m.capabilities || []).includes('embeddings'));
  sel.innerHTML = chatModels.map(m => `<option value="${esc(m.alias)}">${esc(m.display_name)} (${esc(m.alias)})</option>`).join('');
}

function clearPlayground() {
  state.pgMessages = [];
  document.getElementById('pgChatBox').innerHTML = '<div class="muted" style="font-size:13px;">Conversación reiniciada.</div>';
  document.getElementById('pgMetrics').textContent = '';
}

async function sendPlayground() {
  const input = document.getElementById('pgInput');
  const text = input.value.trim();
  if (!text) return;
  input.value = '';
  state.pgMessages.push({ role: 'user', content: text });
  renderPlayground();
  const btn = document.getElementById('pgSendBtn');
  btn.disabled = true;
  btn.textContent = 'Generando...';
  try {
    const res = await api('/api/admin/playground/chat', {
      method: 'POST',
      body: JSON.stringify({
        model: document.getElementById('pgModel').value,
        system_prompt: document.getElementById('pgSystem').value,
        temperature: Number(document.getElementById('pgTemp').value || 0.35),
        messages: state.pgMessages,
      }),
    });
    const content = res.response?.choices?.[0]?.message?.content || JSON.stringify(res.response);
    state.pgMessages.push({ role: 'assistant', content });
    renderPlayground();
    const m = res.metrics;
    document.getElementById('pgMetrics').innerHTML =
      `Tokens: ${m.prompt_tokens} in / ${m.completion_tokens} out<br/>Latencia: ${m.total_ms} ms<br/>Costo est. (v${m.price_version}): ${fmtUsd(m.estimated_cost_usd, 6)}`;
  } catch (e) {
    toast(e.message);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Enviar';
  }
}

function renderPlayground() {
  const box = document.getElementById('pgChatBox');
  box.innerHTML = state.pgMessages.map(m => `<div class="msg ${esc(m.role)}">${esc(m.content)}</div>`).join('');
  box.scrollTop = box.scrollHeight;
}

// ---------------- Datasets ----------------
async function loadDatasets() {
  try {
    const data = await api('/api/admin/datasets');
    const tbody = document.getElementById('datasetsTableBody');
    tbody.innerHTML = (data.samples || []).length
      ? data.samples.map(s => {
          const lastUser = (s.messages || []).filter(m => m.role === 'user').pop()?.content || '';
          const ans = s.assistant_response?.content || '';
          return `
            <tr>
              <td class="mono">#${s.id}</td>
              <td class="mono">${esc(s.model_alias)}</td>
              <td><span class="badge">${esc(s.vertical_tag)}</span></td>
              <td style="max-width:420px;">
                <div style="font-size:12px;"><strong>U:</strong> ${esc(String(lastUser).slice(0, 120))}</div>
                <div class="muted" style="font-size:12px; margin-top:3px;"><strong>A:</strong> ${esc(String(ans).slice(0, 140))}</div>
              </td>
              <td><span class="badge ${s.quality_rating === 'approved' ? 'badge-green' : (s.quality_rating === 'rejected' ? 'badge-rose' : 'badge-amber')}">${esc(s.quality_rating)}</span></td>
              <td>
                <button class="btn btn-sm btn-accent" onclick="rateSample(${s.id}, 'approved')">Aprobar</button>
                <button class="btn btn-sm btn-danger" onclick="rateSample(${s.id}, 'rejected')">Rechazar</button>
              </td>
            </tr>`;
        }).join('')
      : '<tr><td colspan="6" class="muted">Sin muestras capturadas. Activa "Capturar muestras para Dataset ML" en una API Key.</td></tr>';
  } catch (e) { toast(e.message); }
}

async function rateSample(id, rating) {
  try {
    await api(`/api/admin/datasets/${id}`, { method: 'PATCH', body: JSON.stringify({ quality_rating: rating }) });
    loadDatasets();
  } catch (e) { toast(e.message); }
}

// ---------------- Nodes & Ollama ----------------
async function loadNodes() {
  try {
    const data = await api('/api/admin/nodes');
    state.nodes = data.nodes || [];
    const box = document.getElementById('nodesContainer');
    box.innerHTML = state.nodes.map(n => `
      <div class="card">
        <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px;">
          <div>
            <h3 style="margin:0 0 4px;">${esc(n.name)} <span class="badge ${n.health.online ? 'badge-green' : 'badge-rose'}">${n.health.online ? 'Online' : 'Offline'}</span></h3>
            <div class="mono muted">${esc(n.engine)} · ${esc(n.base_url)} · ${esc(n.gpu_label)} (${n.vram_gb} GB VRAM)</div>
          </div>
          ${n.engine === 'ollama' ? `<button class="btn btn-sm btn-accent" onclick="openPullModal(${n.id}, '${esc(n.name)}')">⬇ Descargar modelo (ollama pull)</button>` : ''}
        </div>
        ${n.installed_models && n.installed_models.length ? `
          <div style="margin-top:14px;">
            <div class="muted" style="font-size:12px; margin-bottom:6px;">Modelos instalados en este nodo (${n.installed_models.length}):</div>
            <div style="display:flex; flex-wrap:wrap; gap:6px;">
              ${n.installed_models.map(im => `<span class="badge mono">${esc(im.name)} (${(im.size / 1e9).toFixed(1)} GB)</span>`).join('')}
            </div>
          </div>` : `<div class="muted" style="margin-top:10px; font-size:12.5px;">${n.health.online ? 'Sin modelos instalados reportados.' : esc(n.health.error || 'Nodo inaccesible desde este servidor.')}</div>`}
      </div>
    `).join('');
  } catch (e) { toast(e.message); }
}

function openCreateNodeModal() {
  openModal(`
    <div class="modal-header"><h3>Agregar Nodo GPU / Inferencia</h3><button class="btn btn-sm" onclick="closeModal()">✕</button></div>
    <div class="form-grid">
      <div class="field"><label>Nombre del Nodo</label><input id="nName" class="input" placeholder="rtx-5090-node2" /></div>
      <div class="field"><label>Motor</label><select id="nEngine" class="select"><option value="ollama">Ollama</option><option value="vllm">vLLM (OpenAI-compat)</option><option value="openai_compat">OpenAI-compatible</option></select></div>
      <div class="field full"><label>URL Base</label><input id="nUrl" class="input mono" placeholder="http://192.168.100.40:11434" /></div>
      <div class="field"><label>GPU</label><input id="nGpu" class="input" placeholder="NVIDIA RTX 5090" /></div>
      <div class="field"><label>VRAM Total (GB)</label><input id="nVram" type="number" value="32" class="input" /></div>
      <div class="field full"><label>Bearer Token (opcional si el nodo requiere auth)</label><input id="nToken" type="password" class="input" /></div>
    </div>
    <div class="modal-footer">
      <button class="btn" onclick="closeModal()">Cancelar</button>
      <button class="btn btn-primary" onclick="submitCreateNode()">Guardar nodo</button>
    </div>
  `);
}

async function submitCreateNode() {
  try {
    await api('/api/admin/nodes', {
      method: 'POST',
      body: JSON.stringify({
        name: document.getElementById('nName').value.trim(),
        engine: document.getElementById('nEngine').value,
        base_url: document.getElementById('nUrl').value.trim(),
        gpu_label: document.getElementById('nGpu').value.trim() || 'NVIDIA GPU',
        vram_gb: Number(document.getElementById('nVram').value || 16),
        auth_token: document.getElementById('nToken').value.trim() || null,
      }),
    });
    closeModal();
    toast('Nodo agregado');
    loadNodes();
  } catch (e) { toast(e.message); }
}

function openPullModal(nodeId, nodeName) {
  openModal(`
    <div class="modal-header"><h3>Descargar modelo en ${esc(nodeName)}</h3><button class="btn btn-sm" onclick="closeModal()">✕</button></div>
    <p class="muted" style="font-size:13px;">Ingresa el tag exacto de Ollama (ej. <code>qwen3:8b</code>, <code>qwen2.5vl:7b</code>, <code>bge-m3</code>). La descarga puede tardar varios minutos según el peso.</p>
    <div class="field"><label>Modelo Ollama</label><input id="pullName" class="input mono" placeholder="qwen3:8b" /></div>
    <div class="modal-footer">
      <button class="btn" onclick="closeModal()">Cancelar</button>
      <button id="pullBtn" class="btn btn-accent" onclick="submitPull(${nodeId})">Iniciar descarga</button>
    </div>
  `);
}

async function submitPull(nodeId) {
  const btn = document.getElementById('pullBtn');
  btn.disabled = true;
  btn.textContent = 'Descargando...';
  try {
    await api(`/api/admin/nodes/${nodeId}/pull`, {
      method: 'POST',
      body: JSON.stringify({ model_name: document.getElementById('pullName').value.trim() }),
    });
    closeModal();
    toast('Modelo descargado correctamente');
    loadNodes();
  } catch (e) {
    toast(e.message);
    btn.disabled = false;
    btn.textContent = 'Iniciar descarga';
  }
}

// ---------------- Settings ----------------
async function changeAdminPassword() {
  try {
    await api('/api/admin/auth/password', {
      method: 'POST',
      body: JSON.stringify({
        current_password: document.getElementById('curPass').value,
        new_password: document.getElementById('newPass').value,
      }),
    });
    document.getElementById('curPass').value = '';
    document.getElementById('newPass').value = '';
    toast('Contraseña actualizada correctamente');
  } catch (e) { toast(e.message); }
}

// Initial boot
loadDashboard();
