const state = {
  status: null,
  settings: null,
  prices: null,
  plan: null,
  tripsData: null,
};

const $ = (id) => document.getElementById(id);

function showToast(msg) {
  const el = $('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => el.classList.remove('show'), 3200);
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `Fejl (${res.status})`);
  }
  return data;
}

function formatTime(isoStr) {
  if (!isoStr) return '--';
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return isoStr.slice(11, 16) || isoStr;
  return d.toLocaleTimeString('da-DK', { hour: '2-digit', minute: '2-digit' });
}

function formatDateShort(isoStr) {
  if (!isoStr) return '';
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return isoStr;
  return d.toLocaleDateString('da-DK', { day: 'numeric', month: 'short' }) +
    ' · ' + d.toLocaleTimeString('da-DK', { hour: '2-digit', minute: '2-digit' });
}

// --- Navigation ---
function switchTab(tabName) {
  document.querySelectorAll('.view').forEach((v) => v.classList.remove('active'));
  const target = $(`view-${tabName}`);
  if (target) target.classList.add('active');

  document.querySelectorAll('[data-tab]').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.tab === tabName);
  });

  if (tabName === 'charging') {
    loadPricesAndPlan();
  } else if (tabName === 'trips') {
    loadTrips();
  }
}

document.querySelectorAll('[data-tab]').forEach((btn) => {
  btn.addEventListener('click', () => switchTab(btn.dataset.tab));
});

$('btnGoSmartCharge').addEventListener('click', () => switchTab('charging'));

// --- Render Status ---
function renderStatus(s) {
  state.status = s;
  $('carNameHeading').textContent = s.car_name || 'Min Citroën ë-C4';
  $('carVinSub').textContent = `VIN: ${s.vin || '--'}`;

  const pill = $('connectionPill');
  pill.classList.remove('demo', 'offline');
  if (!s.connected) {
    pill.classList.add('offline');
    $('connectionLabel').textContent = 'Offline';
  } else if (s.mode === 'demo') {
    pill.classList.add('demo');
    $('connectionLabel').textContent = 'Demo';
  } else {
    $('connectionLabel').textContent = 'Live';
  }

  $('socValue').textContent = s.soc ?? '--';
  $('rangeValue').textContent = `${s.range_km ?? '--'} km`;
  $('odometerValue').textContent = `${(s.odometer_km || 0).toLocaleString('da-DK')} km`;
  $('locationValue').textContent = s.location?.label || 'Ukendt';
  $('updatedAtValue').textContent = formatTime(s.updated_at);

  const fill = $('batteryFill');
  fill.style.width = `${Math.max(0, Math.min(100, s.soc || 0))}%`;
  const isCharging = String(s.charging_status).toLowerCase() === 'inprogress';
  fill.classList.toggle('charging', isCharging);
  $('batteryLimitMarker').style.left = `${s.charge_limit_pct || 80}%`;

  const chargeChip = $('heroChargeChip');
  chargeChip.classList.toggle('charging', isCharging);
  if (isCharging) {
    chargeChip.textContent = `Lader · ${s.charging_power_kw} kW`;
    $('chargeDetailLabel').textContent = `${s.remaining_time_min} min til ${s.charge_limit_pct}%`;
  } else if (s.plugged) {
    chargeChip.textContent = `Tilsluttet · Grænse ${s.charge_limit_pct}%`;
    $('chargeDetailLabel').textContent = 'Estimeret rækkevidde';
  } else {
    chargeChip.textContent = 'Kabel frakoblet';
    $('chargeDetailLabel').textContent = 'Estimeret rækkevidde';
  }

  const climateChip = $('heroClimateChip');
  climateChip.style.display = s.preconditioning_active ? 'inline-flex' : 'none';
  climateChip.classList.toggle('heating', !!s.preconditioning_active);

  // Control tiles
  const btnClimate = $('btnClimate');
  btnClimate.classList.toggle('active-heat', !!s.preconditioning_active);
  $('climateState').textContent = s.preconditioning_active
    ? `Aktiv · varmer til ${s.target_temp_c || 21}°C`
    : `Slukket · mål ${s.target_temp_c || 21}°C`;

  const btnCharge = $('btnChargeToggle');
  btnCharge.classList.toggle('active-charge', isCharging);
  $('chargeState').textContent = isCharging
    ? `Lader (${s.charging_power_kw} kW)`
    : s.plugged ? 'Klar · tryk for start' : 'Intet kabel';

  const btnLock = $('btnLockToggle');
  btnLock.classList.toggle('active-lock', !!s.locked);
  $('lockState').textContent = s.locked ? 'Låst · tryk for oplås' : 'Ulåst · tryk for lås';

  if (s.error) {
    showToast(s.error);
  }
}

async function refreshStatus() {
  const s = await api('/api/status?from_cache=1');
  renderStatus(s);
}

async function refreshLog() {
  const data = await api('/api/log');
  const container = $('commandLogList');
  const entries = data.entries || [];
  if (!entries.length) {
    container.innerHTML = '<div class="list-sub">Ingen kommandoer sendt endnu.</div>';
    return;
  }
  container.innerHTML = entries.slice(0, 6).map((e) => `
    <div class="list-row">
      <div class="list-main">
        <span class="list-title">${e.command}</span>
        <span class="list-sub">${e.detail}</span>
      </div>
      <div class="list-right">
        <span class="list-sub tabular">${formatTime(e.created_at)}</span>
      </div>
    </div>
  `).join('');
}

// --- Remote Actions ---
$('btnWakeup').addEventListener('click', async () => {
  try {
    const res = await api('/api/wakeup', { method: 'POST' });
    showToast(res.message);
    await Promise.all([refreshStatus(), refreshLog()]);
  } catch (err) {
    showToast(err.message);
  }
});

$('btnClimate').addEventListener('click', async () => {
  const active = !state.status?.preconditioning_active;
  try {
    const res = await api('/api/preconditioning', {
      method: 'POST',
      body: JSON.stringify({ active }),
    });
    showToast(res.message);
    await Promise.all([refreshStatus(), refreshLog()]);
  } catch (err) {
    showToast(err.message);
  }
});

$('btnChargeToggle').addEventListener('click', async () => {
  const isCharging = String(state.status?.charging_status).toLowerCase() === 'inprogress';
  try {
    const res = await api('/api/charge/now', {
      method: 'POST',
      body: JSON.stringify({ active: !isCharging }),
    });
    showToast(res.message);
    await Promise.all([refreshStatus(), refreshLog()]);
  } catch (err) {
    showToast(err.message);
  }
});

$('btnLockToggle').addEventListener('click', async () => {
  const nextLock = !state.status?.locked;
  try {
    const res = await api('/api/doors/lock', {
      method: 'POST',
      body: JSON.stringify({ active: nextLock }),
    });
    showToast(res.message);
    await Promise.all([refreshStatus(), refreshLog()]);
  } catch (err) {
    showToast(err.message);
  }
});

$('btnLights').addEventListener('click', async () => {
  try {
    const res = await api('/api/lights', { method: 'POST' });
    showToast(res.message);
    await refreshLog();
  } catch (err) {
    showToast(err.message);
  }
});

$('btnHorn').addEventListener('click', async () => {
  try {
    const res = await api('/api/horn', { method: 'POST' });
    showToast(res.message);
    await refreshLog();
  } catch (err) {
    showToast(err.message);
  }
});

// --- Smart Charging & Elpriser ---
function renderPriceChart(priceData, selectedHours = []) {
  const chart = $('priceChart');
  const hours = (priceData.hours || []).slice(0, 24);
  if (!hours.length) {
    chart.innerHTML = '<div class="list-sub">Ingen elprisdata tilgængelig.</div>';
    return;
  }

  const maxVal = Math.max(...hours.map((h) => h.total_dkk_kwh), 0.5);
  const avgVal = priceData.avg_price_dkk_kwh || maxVal / 2;
  const selectedSet = new Set(selectedHours);

  chart.innerHTML = hours.map((h) => {
    const pct = Math.max(8, Math.round((h.total_dkk_kwh / maxVal) * 100));
    let cls = 'price-bar';
    if (selectedSet.has(h.hour_dk)) {
      cls += ' selected';
    } else if (h.total_dkk_kwh <= avgVal * 0.85) {
      cls += ' cheap';
    } else if (h.total_dkk_kwh >= avgVal * 1.15) {
      cls += ' expensive';
    }
    if (h.is_current) cls += ' current';

    return `
      <div class="price-bar-col" title="${h.label}: ${h.total_dkk_kwh.toFixed(2)} kr/kWh">
        <span class="price-bar-val tabular">${h.total_dkk_kwh.toFixed(1)}</span>
        <div class="${cls}" style="height: ${pct}%"></div>
        <span class="price-bar-label tabular">${h.label.slice(0, 2)}</span>
      </div>
    `;
  }).join('');
}

async function loadPricesAndPlan() {
  try {
    const priceData = await api('/api/elpriser');
    state.prices = priceData;
    $('priceAreaBadge').textContent = priceData.price_area;
    $('priceSourceLabel').textContent =
      `${priceData.source} · ${priceData.include_tariffs_vat ? 'Inkl. afgifter & moms' : 'Kun spotpris'}`;

    if (priceData.current_price_dkk_kwh != null) {
      $('currentPriceTile').textContent =
        `Nu: ${priceData.current_price_dkk_kwh.toFixed(2)} kr/kWh`;
    }

    await computePlan();
  } catch (err) {
    showToast(`Elpris-fejl: ${err.message}`);
  }
}

async function computePlan() {
  const targetSoc = Number($('targetSocSlider').value);
  const departureTime = $('departureTimeInput').value || '07:00';
  $('targetSocLabel').textContent = `${targetSoc}%`;

  const plan = await api('/api/elpriser/plan', {
    method: 'POST',
    body: JSON.stringify({ target_soc: targetSoc, departure_time: departureTime }),
  });
  state.plan = plan;

  $('planWindow').textContent = plan.recommended_start
    ? `${plan.recommended_start}–${plan.recommended_end}`
    : 'Ingen ladning';
  $('planCost').textContent = `${plan.estimated_cost_dkk.toFixed(2)} kr`;
  $('planSavings').textContent = plan.savings_dkk > 0
    ? `Spar ${plan.savings_dkk.toFixed(2)} kr`
    : 'Optimal nu';

  if (state.prices) {
    renderPriceChart(state.prices, plan.selected_hours || []);
  }
}

$('targetSocSlider').addEventListener('input', () => {
  $('targetSocLabel').textContent = `${$('targetSocSlider').value}%`;
});
$('targetSocSlider').addEventListener('change', computePlan);
$('departureTimeInput').addEventListener('change', computePlan);

$('btnApplySmartPlan').addEventListener('click', async () => {
  const targetSoc = Number($('targetSocSlider').value);
  const payload = { percentage: targetSoc };
  if (state.plan?.recommended_start_hour != null) {
    payload.hour = state.plan.recommended_start_hour;
    payload.minute = state.plan.recommended_start_minute || 0;
  }
  try {
    const res = await api('/api/charge/control', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
    showToast(res.message);
    await Promise.all([refreshStatus(), refreshLog()]);
  } catch (err) {
    showToast(err.message);
  }
});

document.querySelectorAll('[data-quick-limit]').forEach((btn) => {
  btn.addEventListener('click', async () => {
    const pct = Number(btn.dataset.quickLimit);
    $('targetSocSlider').value = pct;
    $('targetSocLabel').textContent = `${pct}%`;
    try {
      const res = await api('/api/charge/control', {
        method: 'POST',
        body: JSON.stringify({ percentage: pct }),
      });
      showToast(res.message);
      await Promise.all([refreshStatus(), refreshLog(), computePlan()]);
    } catch (err) {
      showToast(err.message);
    }
  });
});

// --- Kørebog ---
async function loadTrips() {
  const data = await api('/api/trips');
  state.tripsData = data;
  const st = data.stats;

  $('kpiTotalKm').textContent = `${st.total_km.toLocaleString('da-DK')} km`;
  $('kpiAvgCons').textContent = `${st.avg_consumption_kwh_100km} kWh`;
  $('kpiAvgPrice').textContent = `${st.avg_kwh_price_dkk.toFixed(2)} kr`;
  $('kpiCostKm').textContent = `${st.estimated_cost_per_km_dkk.toFixed(2)} kr`;

  $('tripsList').innerHTML = (data.trips || []).map((t) => `
    <div class="list-row">
      <div class="list-main">
        <span class="list-title">${t.from_label} → ${t.to_label}</span>
        <span class="list-sub">${formatDateShort(t.started_at)} · <span class="badge">${t.category}</span></span>
      </div>
      <div class="list-right">
        <div class="list-title tabular">${t.distance_km.toFixed(1)} km</div>
        <div class="list-sub tabular">${t.consumption_kwh_100km} kWh/100 km</div>
      </div>
    </div>
  `).join('');

  $('chargesList').innerHTML = (data.charges || []).map((c) => `
    <div class="list-row">
      <div class="list-main">
        <span class="list-title">${c.location}</span>
        <span class="list-sub">${formatDateShort(c.started_at)} · ${c.start_soc}% → ${c.end_soc}% ${c.smart_charged ? '<span class="badge smart">Smart</span>' : ''}</span>
      </div>
      <div class="list-right">
        <div class="list-title tabular">${c.cost_dkk.toFixed(2)} kr</div>
        <div class="list-sub tabular">+${c.energy_kwh.toFixed(1)} kWh (${c.avg_price_dkk_kwh.toFixed(2)} kr)</div>
      </div>
    </div>
  `).join('');
}

document.querySelectorAll('[data-log-view]').forEach((btn) => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('[data-log-view]').forEach((b) => b.classList.remove('active'));
    btn.classList.add('active');
    const isTrips = btn.dataset.logView === 'trips';
    $('tripsList').style.display = isTrips ? 'flex' : 'none';
    $('chargesList').style.display = isTrips ? 'none' : 'flex';
  });
});

$('addTripForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const now = new Date();
  const started = new Date(now.getTime() - 30 * 60000);
  const payload = {
    started_at: started.toISOString().slice(0, 16),
    ended_at: now.toISOString().slice(0, 16),
    from_label: $('tripFrom').value.trim(),
    to_label: $('tripTo').value.trim(),
    distance_km: Number($('tripKm').value),
    energy_kwh: Number($('tripKwh').value),
    start_soc: state.status?.soc ?? 75,
    end_soc: Math.max(0, (state.status?.soc ?? 75) - 10),
    category: $('tripCategory').value,
  };
  try {
    await api('/api/trips', { method: 'POST', body: JSON.stringify(payload) });
    e.target.reset();
    showToast('Tur gemt i kørebogen.');
    await loadTrips();
  } catch (err) {
    showToast(err.message);
  }
});

// --- Indstillinger ---
async function loadSettings() {
  const s = await api('/api/settings');
  state.settings = s;
  $('setMode').value = s.mode;
  $('setCarName').value = s.car_name;
  $('setPsaccUrl').value = s.psacc_url;
  $('setVin').value = s.vin;
  $('setPriceArea').value = s.price_area;
  $('setChargerPower').value = s.charger_power_kw;
  $('setBatteryCap').value = s.battery_capacity_kwh;
  $('setTariff').value = s.tariff_dkk_kwh;
  $('setIncludeVat').checked = !!s.include_tariffs_vat;
  $('targetSocSlider').value = s.target_soc_default || 80;
  $('targetSocLabel').textContent = `${s.target_soc_default || 80}%`;
  $('departureTimeInput').value = s.departure_time_default || '07:00';
}

$('settingsForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const payload = {
    ...(state.settings || {}),
    mode: $('setMode').value,
    car_name: $('setCarName').value.trim() || 'Min Citroën ë-C4',
    psacc_url: $('setPsaccUrl').value.trim() || 'http://localhost:5000',
    vin: $('setVin').value.trim(),
    price_area: $('setPriceArea').value,
    charger_power_kw: Number($('setChargerPower').value) || 11.0,
    battery_capacity_kwh: Number($('setBatteryCap').value) || 46.3,
    tariff_dkk_kwh: Number($('setTariff').value) || 0.95,
    include_tariffs_vat: $('setIncludeVat').checked,
  };
  try {
    state.settings = await api('/api/settings', {
      method: 'PUT',
      body: JSON.stringify(payload),
    });
    showToast('Indstillinger gemt.');
    await Promise.all([refreshStatus(), loadPricesAndPlan(), refreshLog()]);
  } catch (err) {
    showToast(err.message);
  }
});

$('btnDiscoverVin').addEventListener('click', async () => {
  try {
    const res = await api('/api/psacc/vehicles');
    const list = res.vehicles;
    if (Array.isArray(list) && list.length > 0) {
      const first = list[0];
      const vin = typeof first === 'string' ? first : first.vin;
      if (vin) {
        $('setVin').value = vin;
        showToast(`Fandt bil med VIN: ${vin}`);
        return;
      }
    }
    showToast('Ingen biler fundet – tjek at PSA Car Controller kører.');
  } catch (err) {
    showToast(err.message);
  }
});

// --- Init & PWA Service Worker ---
async function init() {
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  }
  await loadSettings();
  await Promise.all([refreshStatus(), refreshLog(), loadPricesAndPlan()]);
}

init();
