import * as THREE from 'three';
import { STLLoader } from 'three/addons/loaders/STLLoader.js';
import { ThreeMFLoader } from 'three/addons/loaders/3MFLoader.js';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { unzipSync, strFromU8 } from 'three/addons/libs/fflate.module.js';
import { t, num, errorText, setLanguage, storedLanguage, onLanguageChange, fmtDateTime, fmtDate, fmtShortDateTime, locale, lang } from './i18n.js?v=2.1.0';

const $ = (id) => document.getElementById(id);
const store = {
  get(k, old) { try { const v = localStorage.getItem(k); return v === null && old ? localStorage.getItem(old) : v; } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* no storage */ } },
};
setLanguage(storedLanguage());   // until the settings are loaded: last choice or browser language

// Visible materials and qualities come from the settings since 1.11.0 (/api/options -> settings)
const selection = { quality: null, material: null, rotation: 0, supports: 'off' };
let file = null;
let curJob = null;
let slicedJob = null;   // job id of the slice shown in the result (2.1.0): only for it the slot from step 2 is fixed
let options = null;
let printerReady = false;
let aceSlots = [];
let spools = [];
let colorKey = '';
let activeSlot = null;
let chosenSlot = (() => { const v = store.get('slot', 'fach'); return v === null ? null : Number(v); })();

// --- Several printers, several ACE units (1.12.0) ---
let printerList = [];
let printerId = store.get('printer', 'drucker') || '';
let aceUnits = 1;
// Printer-related paths carry the id of the selected printer
function pq(path, id = printerId) { return id ? `${path}${path.includes('?') ? '&' : '?'}printer=${encodeURIComponent(id)}` : path; }
// Slot number from 0 across all units: unit * 4 + slot
function slotName(i) { i = Number(i); return (aceUnits > 1 || i >= 4) ? t('slot.unitSlot', { unit: Math.floor(i / 4) + 1, slot: (i % 4) + 1 }) : t('slot.slot', { slot: i + 1 }); }
function slotShort(i) { i = Number(i); return (aceUnits > 1 || i >= 4) ? `${Math.floor(i / 4) + 1}.${(i % 4) + 1}` : String(i + 1); }
function printerName(id = printerId) { return (printerList.find((d) => d.id === id) || {}).name || ''; }
const grams = (g) => t('unit.grams', { g: num(Math.round(Number(g) || 0)) });

async function api(path, opt = {}) {
  const r = await fetch(path, opt);
  let j = {};
  try { j = await r.json(); } catch { /* empty */ }
  if (!r.ok) { const e = new Error(j.error ? errorText(j.error) : `HTTP ${r.status}`); e.data = j; throw e; }
  return j;
}

// --- Choice buttons ---
function choose(group, id) {
  document.querySelectorAll(`[data-group="${group}"]`).forEach((b) => {
    const on = b.dataset.id === id; b.setAttribute('aria-checked', on ? 'true' : 'false');
    // A chosen option must never be hidden in a collapsed section (1.10.1)
    const d = b.closest('details'); if (on && d && !d.open) d.open = true;
  });
  selection[group] = id;
  check();
}
// Quality: three levels visible, the others under "More qualities"
const QUALITY_NAME = { '0.12mm Standard': ['quality.fine', 0.12], '0.20mm Standard': ['quality.standard', 0.2], '0.28mm Standard': ['quality.fast', 0.28] };
function qualityLabel(name) { const q = QUALITY_NAME[name]; return q ? t(q[0], { mm: num(q[1], 2) }) : undefined; }
function choiceButton(target, entry, group, text) {
  const b = document.createElement('button');
  b.type = 'button'; b.className = 'choice'; b.setAttribute('role', 'radio'); b.setAttribute('aria-checked', 'false');
  b.textContent = text || entry.name.replace(/^Anycubic /, '');
  b.dataset.group = group; b.dataset.id = entry.id;
  b.onclick = () => choose(group, entry.id);
  target.appendChild(b);
}
document.querySelectorAll('#rotation .choice').forEach((b) => {
  b.onclick = () => {
    document.querySelectorAll('#rotation .choice').forEach((x) => x.setAttribute('aria-checked', x === b ? 'true' : 'false'));
    selection.rotation = Number(b.dataset.value); adjustText();
  };
});
document.querySelectorAll('#supports .choice').forEach((b) => { b.onclick = () => supportsSet(b.dataset.value); });
function supportsSet(w) { document.querySelectorAll('#supports .choice').forEach((x) => x.setAttribute('aria-checked', x.dataset.value === w ? 'true' : 'false')); selection.supports = w; }
const supportsName = (w) => t(`supports.name.${w}`);
function rotationSet(w) { document.querySelectorAll('#rotation .choice').forEach((x) => x.setAttribute('aria-checked', Number(x.dataset.value) === w ? 'true' : 'false')); selection.rotation = w; adjustText(); }
// The "Adjust" summary shows the current values, so that nothing changed stays hidden (1.10.1)
function adjustText() {
  const g = Number($('scale').value) || 100, k = Number($('copies').value) || 1, v = $('preset').value;
  $('adjust-value').textContent = `· ${num(g)} % · ${t('adjust.rotate')} ${selection.rotation ? selection.rotation + '°' : t('rotate.auto')} · ${t('adjust.copies', { n: k, count: num(k) })}${v ? ' · ' + t('adjust.preset', { name: v }) : ''}`;
  $('f-adjust').classList.toggle('changed', g !== 100 || k !== 1 || selection.rotation !== 0 || !!v);
}
$('scale').addEventListener('input', adjustText);
$('copies').addEventListener('input', adjustText);

// Build the quality and material buttons from the settings (1.11.0). preselect=true applies the defaults,
// otherwise the current choice stays (after saving the settings).
function profilesShow(preselect) {
  const e = options.settings || {};
  const visQ = e.visible_qualities || [], visM = e.visible_materials || [];
  ['quality', 'quality-more', 'material', 'material-more'].forEach((id) => { $(id).textContent = ''; });
  const qs = [...options.quality].sort((a, b) => (visQ.indexOf(a.name) + 1 || 99) - (visQ.indexOf(b.name) + 1 || 99));
  qs.forEach((q) => (visQ.includes(q.name) ? choiceButton($('quality'), q, 'quality', qualityLabel(q.name)) : choiceButton($('quality-more'), q, 'quality')));
  $('f-quality-more').hidden = !$('quality-more').children.length;
  const ms = [...options.material].sort((a, b) => (visM.indexOf(a.name) + 1 || 99) - (visM.indexOf(b.name) + 1 || 99));
  ms.forEach((m) => choiceButton(visM.includes(m.name) ? $('material') : $('material-more'), m, 'material'));
  $('f-material-more').hidden = !$('material-more').children.length;
  const find = (list, name) => list.find((x) => x.name === name);
  const q = (!preselect && selection.quality) || (find(options.quality, e.default_quality) || options.quality.find((x) => /0\.20mm Standard/.test(x.name)) || options.quality[0]).id;
  const m = (!preselect && selection.material) || (find(options.material, e.default_material) || find(options.material, 'Anycubic PLA+') || options.material[0]).id;
  choose('quality', q); choose('material', m);
}

function footerDraw() {
  if (!options) return;
  const foot = $('footer'), src = document.createElement('a');
  src.href = options.source; src.target = '_blank'; src.rel = 'noopener';
  src.textContent = t('footer.source'); src.setAttribute('aria-label', t('footer.sourceAria'));
  foot.textContent = [`Kobra S1 Print ${options.version}`, options.slicer ? `Slicer Next ${options.slicer}` : '', String(options.nozzle || '').replace(/^Anycubic /, ''), ''].filter((x, i, a) => x || i === a.length - 1).join(' · ');
  foot.append(src, t('footer.tail'));
}

async function load() {
  options = await api('/api/options');
  if ((options.settings || {}).language) setLanguage(options.settings.language);
  printerReady = options.has_printer;
  printerList = options.printers || [];
  if (!printerList.some((d) => d.id === printerId)) printerId = (printerList[0] || {}).id || '';
  overviewDraw();
  profilesShow(true);
  footerDraw();
  await presetsLoad(); adjustText(); await historyLoad(); printerPoll();
}

// --- Presets ---
let presets = {};
async function presetsLoad() {
  presets = await api('/api/presets');
  const s = $('preset'); s.length = 1;
  Object.keys(presets).sort().forEach((n) => s.add(new Option(n, n)));
}
$('preset').onchange = () => {
  const v = presets[$('preset').value]; if (!v) return;
  if (v.quality) choose('quality', v.quality);
  if (v.material) choose('material', v.material);
  $('scale').value = v.scale; $('copies').value = v.copies; rotationSet(v.rotation); supportsSet(v.supports || 'off');
  adjustText();
};
$('preset-save').onclick = async () => {
  const name = prompt(t('preset.namePrompt'), $('preset').value || ''); if (!name) return;
  presets = await api('/api/presets', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, ...selection, scale: $('scale').value, copies: $('copies').value }) });
  await presetsLoad(); $('preset').value = name; adjustText();
};
$('preset-delete').onclick = async () => {
  const name = $('preset').value; if (!name) return;
  await api('/api/presets', { method: 'DELETE', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name }) });
  await presetsLoad(); adjustText();
};

// --- Drop area text: kept as a function, so that a language change can draw it again ---
let dropText = () => t('drop.prompt');
function dropSet(fn) { dropText = fn; $('drop-text').textContent = fn(); }

// --- 3D view ---
let renderer, scene, camera, controls, mesh;
function viewerBuild() {
  const el = $('viewer'); el.hidden = false;
  if (renderer) return;
  scene = new THREE.Scene();
  camera = new THREE.PerspectiveCamera(45, el.clientWidth / el.clientHeight, 0.1, 5000);
  renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(window.devicePixelRatio); renderer.setSize(el.clientWidth, el.clientHeight);
  el.appendChild(renderer.domElement);
  scene.add(new THREE.HemisphereLight(0xffffff, 0x888888, 2.2));
  const light = new THREE.DirectionalLight(0xffffff, 1.4); light.position.set(1, 2, 3); scene.add(light);
  const bed = new THREE.GridHelper(250, 25, 0x888888, 0xcccccc); bed.rotation.x = Math.PI / 2; scene.add(bed); // 250 x 250 mm
  controls = new OrbitControls(camera, renderer.domElement);
  const loop = () => { controls.update(); renderer.render(scene, camera); requestAnimationFrame(loop); };
  loop();
  new ResizeObserver(() => { camera.aspect = el.clientWidth / el.clientHeight; camera.updateProjectionMatrix(); renderer.setSize(el.clientWidth, el.clientHeight); }).observe(el);
}
const BED_CENTRE = 125; // Kobra S1: bed 250 x 250 mm, slicer coordinates 0..250
function show(object, name, onBed = false) {
  if (mesh) scene.remove(mesh);
  mesh = object;
  const box = new THREE.Box3().setFromObject(mesh);
  const g = box.getSize(new THREE.Vector3()); const m = box.getCenter(new THREE.Vector3());
  // Uploaded: centred on the grid. As printed: real bed position, grid centre = 125/125
  if (onBed) mesh.position.set(-BED_CENTRE, -BED_CENTRE, 0); else mesh.position.sub(new THREE.Vector3(m.x, m.y, box.min.z));
  scene.add(mesh);
  const mx = onBed ? m.x - BED_CENTRE : 0; const my = onBed ? m.y - BED_CENTRE : 0;
  const d = Math.max(g.x, g.y, g.z) * 2.2 || 100;
  camera.up.set(0, 0, 1); camera.position.set(mx + d, my - d, d * 0.8); controls.target.set(mx, my, g.z / 2);
  // rough warning (without rotation); the server checks against the build volume from the profile before slicing
  const tooLarge = !onBed && Math.max(g.x, g.y, g.z) * (Number($('scale').value) || 100) / 100 > 245;
  dropSet(() => `${name}${onBed ? ' · ' + t('drop.asPrinted') : ''} · ${num(Math.round(g.x))} × ${num(Math.round(g.y))} × ${num(Math.round(g.z))} mm${tooLarge ? ' · ' + t('drop.tooLarge') : ''}`);
}
// Model colour = colour of the chosen ACE slot (otherwise the view does not match the spool),
// otherwise the filament colour of the job, otherwise blue
function modelColor(j) {
  const slot = aceSlots.find((a) => a.index === chosenSlot);
  const sp = spools.find((x) => x.slot === chosenSlot);
  const f = (slot && slot.color) || (sp && sp.color) || (j && j.filaments && j.filaments[0] && j.filaments[0].color) || '';
  return /^#[0-9a-f]{6}$/i.test(f) ? f : '#3b82f6';
}
function colorApply() {
  if (!mesh) return;
  // Uploaded 3MF with a colour per part: child i of the group = build item i (3MFLoader creates them in this order)
  if (mesh.userData.parts && mc && mc.kind === 'parts' && !$('mc').hidden) {
    mesh.children.forEach((child, i) => {
      const p = mc.parts[i]; const c = p ? slotColor(mcSlot(p.id)) : modelColor(viewJob);
      child.traverse((k) => { if (k.isMesh) k.material.color.set(c); });
    });
    return;
  }
  mesh.traverse((k) => { if (k.isMesh) k.material.color.set(modelColor(viewJob)); });
}
async function modelShow(data, name, onBed = false) {
  viewerBuild();
  const mat = new THREE.MeshStandardMaterial({ color: modelColor(viewJob), roughness: 0.6, metalness: 0.05 });
  const n = onBed ? 'printed.stl' : name.toLowerCase();
  try {
    if (n.endsWith('.stl')) show(new THREE.Mesh(new STLLoader().parse(data), mat), name, onBed);
    else if (n.endsWith('.3mf')) {
      const gr = new ThreeMFLoader().parse(data);
      gr.children.forEach((child) => { const m = mat.clone(); child.traverse((k) => { if (k.isMesh) k.material = m; }); });
      gr.userData.parts = true; show(gr, name); colorApply();
    }
    else dropSet(() => `${name} (${t('drop.noObjPreview')})`);
  } catch { dropSet(() => `${name} – ${t('drop.previewFailed')}`); }
}

// Switch "Uploaded / As printed": viewJob = job whose position can be shown
let viewJob = null;
function viewChoiceSet(value) {
  document.querySelectorAll('#view-choice .choice').forEach((b) => b.setAttribute('aria-checked', String(b.dataset.value === value)));
}
async function viewShow(value) {
  if (!viewJob) return;
  viewChoiceSet(value);
  const j = viewJob;
  if (value === 'printed') {
    const r = await fetch(`/api/jobs/${j.job}/printed`);
    if (r.ok) { if (viewJob === j) modelShow(await r.arrayBuffer(), j.model, true); return; }
    viewChoiceSet('uploaded'); dropSet(() => `${j.model} – ${t('drop.printedUnreadable')}`);
  }
  if (value === 'uploaded' && file && file.name === j.model && curJob === j) { modelShow(await file.arrayBuffer(), file.name); return; }
  const r = await fetch(`/api/jobs/${j.job}/model`); if (r.ok && viewJob === j) modelShow(await r.arrayBuffer(), j.model);
}
function viewForJob(j) {
  viewJob = j; $('view-choice').hidden = false; $('view-note').hidden = false;
  return viewShow('printed');
}
document.querySelectorAll('#view-choice .choice').forEach((b) => { b.onclick = () => viewShow(b.dataset.value); });

const sizeText = (v) => v.size_mm.map((x) => num(Math.round(x))).join(' × ');
function scaledDownText(v) {
  return t('slice.scaledDown', { size: sizeText(v), from: num(v.from), volume: v.build_volume_mm.map((x) => num(x)).join(' × '), to: num(v.to) });
}

// --- Recommendation from a 3MF ---
// Reads Metadata/project_settings.config (BambuStudio/Orca/Slicer Next) in the browser and looks for the matching S1 level.
function rgb(hex) { const m = /^#?([0-9a-f]{6})/i.exec(hex || ''); if (!m) return null; const n = parseInt(m[1], 16); return [n >> 16, (n >> 8) & 255, n & 255]; }
function fileRecommendation(data) {
  let ps;
  try {
    const z = unzipSync(new Uint8Array(data), { filter: (f) => f.name === 'Metadata/project_settings.config' });
    const raw = z['Metadata/project_settings.config']; if (!raw) return null;
    ps = JSON.parse(strFromU8(raw));
  } catch { return null; }
  const first = (v) => (Array.isArray(v) ? v[0] : v);
  const lh = parseFloat(ps.layer_height); const hq = /high quality/i.test(ps.print_settings_id || '');
  const levels = (options?.quality || []).map((q) => ({ q, lh: parseFloat(q.name), hq: /high quality/i.test(q.name) }));
  let level = null;
  if (lh) {
    const same = levels.filter((s) => Math.abs(s.lh - lh) < 0.001);
    level = same.find((s) => s.hq === hq) || same.find((s) => !s.hq) || same[0]
      || levels.filter((s) => !s.hq).sort((a, b) => Math.abs(a.lh - lh) - Math.abs(b.lh - lh))[0] || null;
  }
  // slot with the colour closest to the creator's filament colour
  const target = rgb(first(ps.filament_colour)); let slot = null;
  if (target) {
    let best = Infinity;
    aceSlots.forEach((a) => { const c = rgb(a.color); if (!c) return; const d = c.reduce((s, v, i) => s + (v - target[i]) ** 2, 0); if (d < best) { best = d; slot = a; } });
  }
  return { level, lh, hq, profile: ps.print_settings_id || '', supports: String(ps.enable_support) === '1', supportsType: ps.support_type || '',
           brim: ps.brim_type || '', brimWidth: parseFloat(ps.brim_width) || 0, filament: first(ps.filament_type) || '', color: first(ps.filament_colour) || '', slot };
}
let lastRec = null;
function recommendationShow(e, keepApplied = false) {
  lastRec = e;
  const box = $('rec'); box.hidden = !e; if (!e) return;
  const lines = [];
  lines.push(t('rec.creator', {
    profile: e.profile.split(' @')[0] || '?',
    printer: /@/.test(e.profile) ? ' (' + e.profile.split('@')[1].replace(/ 0\.\d nozzle.*$/, '').trim() + ')' : '',
    filament: e.filament || t('rec.filamentUnknown'), color: e.color ? ' ' + e.color : '',
    supports: e.supports ? t('rec.withSupports', { type: e.supportsType }) : t('rec.withoutSupports'),
    brim: e.brimWidth ? t('rec.brim', { mm: num(e.brimWidth) }) : '' }));
  const proposal = [];
  if (e.level) proposal.push(t('rec.quality', { name: e.level.q.name }) + (e.hq && !e.level.hq ? t('rec.onlyStandard') : ''));
  if (e.slot) proposal.push(t('rec.slot', { slot: slotName(e.slot.index), type: e.slot.type || '?', color: e.color }));
  // Supports as the creator had them (1.8.0): tree* -> tree, otherwise normal; without supports -> off
  const supports = e.supports ? (/^tree/i.test(e.supportsType) ? 'tree' : 'normal') : 'off';
  proposal.push(supportsName(supports));
  if (proposal.length) lines.push(t('rec.proposal', { list: proposal.join(', ') }));
  if (e.supports && /manual/i.test(e.supportsType)) lines.push(t('rec.manualSupports'));
  if (e.brimWidth > 5) lines.push(t('rec.brimNote', { mm: num(e.brimWidth) }));
  $('rec-text').textContent = lines.join(' ');
  const k = $('rec-apply'); k.hidden = !proposal.length;
  const applied = keepApplied && k.disabled;
  k.onclick = () => { if (e.level) choose('quality', e.level.q.id); if (e.slot) slotChoose(e.slot.index); supportsSet(supports); k.textContent = t('rec.applied'); k.disabled = true; };
  k.textContent = applied ? t('rec.applied') : t('rec.apply'); k.disabled = applied;
}

// --- Multi-colour (1.10.0) ---
// kind "parts": 3MF with several parts, one ACE slot per part (default: the slot chosen above). kind "file": the 3MF brings
// its own colours (painted or parts with their own filament), the most similar slot per colour. Otherwise single colour as before.
let mc = null;
function fileParts(data) {
  let z;
  try {
    z = unzipSync(new Uint8Array(data), { filter: (f) => /^3D\/.+\.model$/i.test(f.name) || f.name === 'Metadata/model_settings.config' || f.name === 'Metadata/project_settings.config' });
  } catch { return null; }
  const main = z['3D/3dmodel.model']; if (!main) return null;
  const text = strFromU8(main);
  const objNames = {};
  for (const m of text.matchAll(/<object\s[^>]*>/g)) {
    const id = /\sid="(\d+)"/.exec(m[0]); const n = /\sname="([^"]*)"/.exec(m[0]);
    if (id && n) objNames[id[1]] = n[1];
  }
  const items = [...text.matchAll(/<item\s[^>]*objectid="(\d+)"/g)].map((m) => m[1]);
  const painted = Object.keys(z).some((n) => n.endsWith('.model') && /(paint_color|mmu_segmentation)="/.test(strFromU8(z[n])));
  const names = {}; const used = new Set();
  if (z['Metadata/model_settings.config']) {
    try {
      const doc = new DOMParser().parseFromString(strFromU8(z['Metadata/model_settings.config']), 'application/xml');
      doc.querySelectorAll('object').forEach((o) => {
        o.querySelectorAll(':scope > metadata').forEach((md) => { if (md.getAttribute('key') === 'name') names[o.getAttribute('id')] = md.getAttribute('value'); });
        o.querySelectorAll('metadata[key="extruder"]').forEach((md) => used.add(Number(md.getAttribute('value')) || 1));
      });
    } catch { /* without names */ }
  }
  let colors = [];
  try { const ps = JSON.parse(strFromU8(z['Metadata/project_settings.config'])); colors = Array.isArray(ps.filament_colour) ? ps.filament_colour : []; } catch { /* none */ }
  if (painted) colors.forEach((_, i) => used.add(i + 1));
  if (!used.size) used.add(1);
  const parts = items.map((id, i) => ({ id, name: names[id] || objNames[id] || '', nr: i + 1 }));
  if (colors.length > 1 && used.size > 1) {
    return { kind: 'file', parts, colors, used: [...used].filter((i) => i <= colors.length).sort((a, b) => a - b), painted, choice: {} };
  }
  return parts.length > 1 ? { kind: 'parts', parts, choice: {} } : null;
}
const partName = (p) => p.name || t('mc.part', { n: p.nr });
function nearestSlot(hex) {
  const target = rgb(hex); if (!target) return null; let best = Infinity; let slot = null;
  spools.filter((sp) => sp.occupied).forEach((sp) => { const c = rgb(sp.color); if (!c) return; const d = c.reduce((s, v, i) => s + (v - target[i]) ** 2, 0); if (d < best) { best = d; slot = sp.slot; } });
  return slot;
}
function slotColor(slot) {
  const sp = spools.find((x) => x.slot === slot); const a = aceSlots.find((x) => x.index === slot);
  const f = (sp && sp.color) || (a && a.color) || ''; return /^#[0-9a-f]{6}$/i.test(f) ? f.toUpperCase() : '#808080';
}
function slotMaterial(slot) {
  const sp = spools.find((x) => x.slot === slot);
  const m = sp && sp.material && options && options.material.find((x) => x.name.replace(/^Anycubic /, '').split(' @')[0].toUpperCase() === sp.material.toUpperCase() && /^Anycubic /.test(x.name));
  return m ? m.id : selection.material;
}
// Slot per key (part id or filament number of the file); without an own choice: file -> most similar slot, part -> slot chosen above
function mcSlot(k) {
  if (mc.choice[k] !== undefined) return mc.choice[k];
  if (mc.kind === 'file') { const f = nearestSlot(mc.colors[k - 1]); if (f !== null) return f; }
  return chosenSlot;
}
function mcSlotsUsed() {
  return [...new Set(mc.kind === 'parts' ? mc.parts.map((p) => mcSlot(p.id)) : mc.used.map((k) => mcSlot(k)))].filter((f) => f !== null);
}
function multicolorDraw() {
  const box = $('mc'); const occupied = spools.filter((sp) => sp.occupied);
  box.hidden = !mc || !occupied.length || chosenSlot === null; if (box.hidden) return;
  const target = $('mc-rows'); target.textContent = '';
  const keys = mc.kind === 'parts' ? mc.parts.map((p) => ({ k: p.id, name: partName(p) })) : mc.used.map((k) => ({ k, name: t('mc.fileColor', { n: k }), color: mc.colors[k - 1] }));
  $('mc-title').textContent = mc.kind === 'parts' ? t('mc.titleParts') : t('mc.titleFile');
  keys.forEach(({ k, name, color }) => {
    const z = document.createElement('div'); z.className = 'row mc-row';
    const l = document.createElement('span'); l.className = 'mc-name';
    if (color) l.append(swatch(color), ' ');
    l.append(name);
    const g = document.createElement('div'); g.className = 'buttons'; g.setAttribute('role', 'radiogroup'); g.setAttribute('aria-label', t('mc.slotFor', { name }));
    const cur = mcSlot(k);
    occupied.forEach((sp) => {
      const b = document.createElement('button'); b.type = 'button'; b.className = 'choice slot small'; b.setAttribute('role', 'radio');
      b.setAttribute('aria-checked', String(sp.slot === cur)); b.setAttribute('aria-label', t('mc.slotButton', { short: slotShort(sp.slot), slot: slotName(sp.slot), name, material: sp.material }));
      b.append(swatch(sp.color), slotShort(sp.slot));
      b.onclick = () => { mc.choice[k] = sp.slot; multicolorDraw(); colorApply(); };
      g.appendChild(b);
    });
    z.append(l, g); target.appendChild(z);
  });
  const n = mcSlotsUsed().length;
  $('mc-text').textContent = mc.kind === 'parts'
    ? (n > 1 ? t('mc.partsMany', { n }) : t('mc.partsOne'))
    : t(mc.painted ? 'mc.filePainted' : 'mc.file', { n: mc.colors.length });
  $('mc-single').hidden = !Object.keys(mc.choice).length;
}
$('mc-single').onclick = () => { if (mc) { mc.choice = {}; multicolorDraw(); colorApply(); } };
// Form fields for /api/slice; null = single colour as before
function mcForm() {
  if (!mc || $('mc').hidden) return null;
  if (mc.kind === 'parts') {
    const slots = mcSlotsUsed(); if (slots.length < 2) return null;
    const parts = {}; mc.parts.forEach((p) => { parts[p.id] = slots.indexOf(mcSlot(p.id)) + 1; });
    return { filaments: slots.map((f) => ({ slot: f, material: slotMaterial(f), color: slotColor(f) })), parts };
  }
  return { filaments: mc.colors.map((_, i) => { const f = mcSlot(i + 1); return { slot: f, material: slotMaterial(f), color: slotColor(f) }; }), parts: null };
}

function check() { $('slice').disabled = !(file && selection.quality && selection.material); }

$('file').addEventListener('change', async (e) => {
  file = e.target.files[0] || null; $('result').hidden = true; $('print-dialog').hidden = true;
  viewJob = null; $('view-choice').hidden = true; $('view-note').hidden = true; recommendationShow(null); mc = null;
  if (file) {
    const data = await file.arrayBuffer();
    if (file.name.toLowerCase().endsWith('.3mf')) { mc = fileParts(data); recommendationShow(fileRecommendation(data)); }
    modelShow(data, file.name);
  }
  multicolorDraw();
  check();
});
const drop = $('drop');
drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('dragover'); });
drop.addEventListener('dragleave', () => drop.classList.remove('dragover'));
drop.addEventListener('drop', (e) => {
  e.preventDefault(); drop.classList.remove('dragover');
  if (e.dataTransfer.files[0]) { $('file').files = e.dataTransfer.files; $('file').dispatchEvent(new Event('change')); }
});

// --- Slicing ---
function resultFill(j) {
  const v = j.values || {};
  $('r-time').textContent = v.print_time || '–';
  $('r-filament').textContent = v.filament_g ? t('unit.grams', { g: num(Number(v.filament_g), 2) }) : '–';
  $('r-layers').textContent = v.layers ? num(Number(v.layers)) : '–';
  const changes = Number(v.color_changes || 0);
  $('r-changes-box').hidden = !changes; $('r-changes').textContent = changes ? num(changes) : '–';
  $('r-colors').hidden = !(j.colors && j.colors.length > 1);
  if (j.colors && j.colors.length > 1) {
    const g = (j.filaments || []).map((f) => `${slotName((j.colors[f.index] || {}).slot)}: ${grams(f.grams)}`).join(' · ');
    $('r-colors').textContent = t('result.colors', { n: j.colors.length, list: g ? ' · ' + g : '' });
  }
  $('download').href = `/api/jobs/${j.job}/file`;
}
function resultShow(j) {
  toStartPage('result');   // after slicing: focus on the result
  curJob = j; slicedJob = j.job;
  resultFill(j);
  $('result').hidden = false; $('result').classList.remove('appear'); void $('result').offsetWidth; $('result').classList.add('appear');
}
$('slice').addEventListener('click', async () => {
  const fd = new FormData();
  fd.append('file', file); fd.append('quality', selection.quality); fd.append('material', selection.material);
  fd.append('scale', $('scale').value); fd.append('rotation', selection.rotation); fd.append('copies', $('copies').value); fd.append('supports', selection.supports);
  const colors = mcForm();
  if (colors) { fd.append('filaments', JSON.stringify(colors.filaments)); if (colors.parts) fd.append('parts', JSON.stringify(colors.parts)); }
  $('slice').disabled = true; $('result').hidden = true; $('slice-bar').hidden = false;
  $('status').textContent = t('slice.running');
  try {
    let j;
    try { j = await api('/api/slice', { method: 'POST', body: fd }); } catch (e) {
      const tl = e.data && e.data.too_large; if (!tl) throw e;
      // Scale down only after confirmation; otherwise nothing is sliced and there is nothing to print
      if (!confirm(t('slice.tooLargeConfirm', { size: sizeText(tl), from: num(tl.from), volume: tl.build_volume_mm.map((x) => num(x)).join(' × '), to: num(tl.to) }))) {
        $('status').textContent = t('slice.notSliced');
        return;
      }
      fd.set('allow_shrink', '1'); $('status').textContent = t('slice.shrinking', { to: num(tl.to) });
      j = await api('/api/slice', { method: 'POST', body: fd });
    }
    $('status').textContent = t('slice.done', { s: num(j.duration_s, 1) }) + (j.scaled_down ? ` ${scaledDownText(j.scaled_down)}` : '');
    resultShow(j); historyLoad(); viewForJob(j);
  } catch (e) { $('status').textContent = t('common.error', { msg: e.message }); } finally { $('slice-bar').hidden = true; check(); }
});

// --- Print dialog ---
// keep=true (language change): leave the check boxes as they are, do not scroll
function printDialog(j, keep = false) {
  curJob = j;
  const box = $('print-dialog');
  const before = keep ? { bed: $('pd-bed').checked, calib: KALIB.map(([id]) => $(id).checked), open: $('f-calib').open, status: $('pd-status').textContent,
    printer: box.dataset.printer, ace: Object.fromEntries([...document.querySelectorAll('.ace-select')].map((s) => [s.dataset.index, s.value])) } : null;
  box.dataset.printer = printerId;
  box.dataset.slots = slotsKey();
  box.hidden = false; $('pd-bed').checked = false; $('pd-status').textContent = '';
  KALIB.forEach(([id]) => { $(id).checked = false; }); $('f-calib').open = false;
  if (before) { $('pd-bed').checked = before.bed; KALIB.forEach(([id], i) => { $(id).checked = before.calib[i]; }); $('f-calib').open = before.open; $('pd-status').textContent = before.status; }
  calibText();
  const v = j.values || {};
  $('pd-job').textContent = `${j.model} · ${v.print_time || ''} · ${v.filament_g ? t('unit.grams', { g: num(Number(v.filament_g), 2) }) : ''}`;
  if (!keep) toStartPage('pd-title');   // "Reprint" in the history
  $('pd-printer-row').hidden = printerList.length < 2;
  const sel = $('pd-printer'); sel.textContent = '';
  printerList.forEach((d) => sel.add(new Option(d.name, d.id, false, d.id === printerId)));
  const target = $('pd-ace'); target.textContent = '';
  if (aceSlots.length && (j.filaments || []).length) {
    const h = document.createElement('h3'); h.textContent = t('pd.aceSlots'); target.appendChild(h);
    (j.filaments || []).forEach((f) => {
      const z = document.createElement('div'); z.className = 'row';
      const fl = document.createElement('span'); fl.className = 'swatch'; fl.style.background = f.color; fl.title = t('pd.sliceColor', { color: f.color });
      // Colour of the chosen slot (2.1.0): follows the selection; the arrow only when it differs from the sliced colour
      const arrow = document.createElement('span'); arrow.className = 'pd-arrow'; arrow.setAttribute('aria-hidden', 'true'); arrow.textContent = '→';
      const fs = document.createElement('span'); fs.className = 'swatch';
      const fsText = document.createElement('span'); fsText.className = 'sr-only';
      const sid = `pd-ace-${f.index}`;
      const l = document.createElement('label'); l.htmlFor = sid; l.textContent = t('pd.filament', { n: f.index + 1, type: f.type });
      const s = document.createElement('select'); s.id = sid; s.dataset.index = f.index; s.className = 'ace-select';
      s.add(new Option(t('pd.noAce'), ''));
      aceSlots.forEach((a) => s.add(new Option(`${slotName(a.index)}: ${a.type || '?'} ${a.color || ''}`, a.index)));
      const match = aceSlots.find((a) => (a.type || '').toUpperCase() === (f.type || '').toUpperCase());
      const single = (j.filaments || []).length === 1;
      const planned = j.colors && j.colors[f.index] ? j.colors[f.index].slot : null;
      // fixed: the slot comes from slicing (step 2) and still exists; otherwise a fallback is only a suggestion
      const fresh = single && j.job === slicedJob && chosenSlot !== null;   // sliced just now with the slot from step 2
      const hadSlot = planned !== null || fresh;
      let fixed = false;
      if (planned !== null && aceSlots.some((a) => a.index === planned)) { s.value = planned; fixed = true; } // slot chosen per colour when slicing (1.10.0)
      else if (fresh && aceSlots.some((a) => a.index === chosenSlot)) { s.value = chosenSlot; fixed = true; }
      else if (single && chosenSlot !== null && aceSlots.some((a) => a.index === chosenSlot)) s.value = chosenSlot;   // suggestion only
      else if (match) s.value = match.index;
      // rebuilt for the same printer (e.g. language change): keep a slot chosen by hand, if it still exists
      const kept = before && before.printer === printerId ? before.ace[String(f.index)] : undefined;
      if (kept !== undefined && (kept === '' || aceSlots.some((a) => String(a.index) === kept))) s.value = kept;
      const w = document.createElement('span'); w.className = 'warning';
      const restCheck = () => {
        const sp = spools.find((x) => x.slot === Number(s.value)); const need = Number(f.grams || (single ? v.filament_g : 0));
        w.textContent = sp && sp.remaining_g !== undefined && need && sp.remaining_g < need ? t('pd.lowSpool', { left: num(Math.round(sp.remaining_g)), need: num(Math.round(need)) }) : '';
      };
      const colorShow = () => {
        const none = s.value === '';
        const c = none ? '' : slotColor(Number(s.value));
        const same = !none && (f.color || '').toUpperCase() === c.toUpperCase();
        fsText.textContent = none ? '' : t('pd.slotColor', { color: c });   // screen readers always hear the slot colour
        if (!none) { fs.style.background = c; fs.title = t('pd.slotColor', { color: c }); }
        // second swatch and arrow only when the slot colour differs from the slice colour
        fs.hidden = none || same; arrow.hidden = none || same;
      };
      // Single colour: the slot chosen here also colours the 3D preview, like the choice in step 2 (2.1.0)
      s.onchange = () => { restCheck(); colorShow(); if (single && s.value !== '') slotChoose(Number(s.value), false); };
      restCheck(); colorShow();
      // Single colour (2.1.0): the slot is chosen only in step 2. The dialog shows it without a selection field, unless the
      // slot no longer fits (reprint: slot empty or another material), then the field comes back with a hint.
      const a = s.value === '' ? null : aceSlots.find((x) => x.index === Number(s.value));
      // same material family counts as fitting, e.g. PLA and PLA+
      const A = (a && a.type || '').toUpperCase(); const F = (f.type || '').toUpperCase();
      const fits = fixed && a && (!A || !F || A.startsWith(F) || F.startsWith(A));
      if (single && fits) {
        s.hidden = true;
        const info = document.createElement('span'); info.textContent = t('pd.printsFrom', { slot: slotName(a.index), type: a.type || f.type || '?' });
        fs.hidden = false;   // the fixed display shows the slot colour always, it is the only swatch there
        z.append(fs, fsText, info, s, w);
      } else {
        z.append(fl, arrow, fs, fsText, l, s, w);
        if (single && hadSlot) { const hint = document.createElement('p'); hint.className = 'note'; hint.textContent = t('pd.slotRechoose'); target.appendChild(hint); }
      }
      target.appendChild(z);
    });
  } else if (!printerReady) {
    const p = document.createElement('p'); p.className = 'muted'; p.textContent = t('pd.noPrinter'); target.appendChild(p);
  }
  pdCheck();
  if (!keep) box.scrollIntoView({ behavior: smooth() });
}
const KALIB = [['pd-leveling', 'calib.bed'], ['pd-vibration', 'calib.vibration'], ['pd-flow', 'calib.flow']];
function calibText() {
  const on = KALIB.filter(([id]) => $(id).checked).map(([, n]) => t(n));
  $('calib-value').textContent = '· ' + (on.length ? on.join(', ') : t('common.off'));
  $('f-calib').classList.toggle('changed', on.length > 0);
}
KALIB.forEach(([id]) => $(id).addEventListener('change', calibText));
function pdCheck() { $('pd-start').disabled = !(printerReady && $('pd-bed').checked && curJob); }
$('pd-bed').onchange = pdCheck;
// Another printer in the print dialog: applies to the printer card too; slots and bed confirmation again
$('pd-printer').onchange = async () => { await printerSwitch($('pd-printer').value); $('pd-printer').focus(); };
$('print-open').onclick = () => printDialog(curJob);
$('pd-close').onclick = () => { $('print-dialog').hidden = true; };
$('pd-start').onclick = async () => {
  const target = $('print-dialog').dataset.printer || printerId;
  if (target !== printerId) { printDialog(curJob); return; }   // printer changed meanwhile: dialog again, confirm the bed again
  if (!confirm(printerList.length > 1 ? t('pd.confirmOn', { printer: printerName(target) }) : t('pd.confirm'))) return;
  const ace = {}; const aceColor = {};
  document.querySelectorAll('.ace-select').forEach((s) => { if (s.value !== '') ace[s.dataset.index] = Number(s.value); });
  aceSlots.forEach((a) => { aceColor[a.index] = a.color; });
  $('pd-start').disabled = true; $('pd-status').textContent = t('pd.starting');
  try {
    await api(pq('/api/printer/bed-clear', target), { method: 'POST' });
    const r = await api(`/api/jobs/${curJob.job}/print`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ printer: target, ace, ace_color: aceColor, timelapse: $('pd-timelapse').checked, calibration: { leveling: $('pd-leveling').checked, vibration: $('pd-vibration').checked, flow: $('pd-flow').checked } }) });
    const d = r && r.drying;
    const dText = !d ? '' : d.ok ? (d.status === 'already_running' ? ' ' + t('pd.dryingRunning') : ' ' + t('pd.dryingOn', { list: (d.units || []).map((u) => (d.units.length > 1 ? `ACE ${u.unit}: ` : '') + deg(u.temp)).join(', '), h: num(d.minutes / 60) })) : ' ' + t('pd.dryingFailed', { msg: errorText(d.error) });
    $('pd-status').textContent = (printerList.length > 1 ? t('pd.startedOn', { printer: printerName(target) }) : t('pd.started')) + dText; historyLoad(); printerPoll();
  } catch (e) { $('pd-status').textContent = t('common.error', { msg: e.message }); pdCheck(); }
};

// --- History ---
// Consumption per print is shown on the history entry since 1.11.0
function usageRow(b) {
  const z = document.createElement('div'); z.className = 'usage' + (b.open ? ' open-row' : ''); z.tabIndex = -1; z.dataset.booking = b.id || '';
  const when = fmtShortDateTime(b.time || '');
  const s = document.createElement('span');
  const slots = Object.entries(b.grams_per_slot || {});
  s.textContent = `${t('history.printed', { when })} · ${grams(b.grams)}${b.cost !== null && b.cost !== undefined && !b.ignored ? ' · ' + money(b.cost) : ''}${printerList.length > 1 && b.printer ? ' · ' + b.printer : ''}`;
  z.appendChild(s);
  if (b.open && b.printer_id && b.printer_id !== printerId) {
    // slots belong to another printer: assign there
    const h = document.createElement('span'); h.className = 'warn-text'; h.textContent = ' · ' + t('history.unclearOther', { printer: b.printer || t('history.otherPrinter') }); z.appendChild(h);
  } else if (b.open) {
    const h = document.createElement('span'); h.className = 'warn-text'; h.textContent = ' · ' + t('history.unclear'); z.appendChild(h);
    const k = document.createElement('div'); k.className = 'buttons assign'; k.setAttribute('role', 'group'); k.setAttribute('aria-label', when ? t('history.assignFrom', { when }) : t('history.assignNoDate'));
    spools.filter((sp) => sp.occupied).forEach((sp) => {
      const x = document.createElement('button'); x.type = 'button'; x.textContent = slotName(sp.slot); x.dataset.role = `slot-${sp.slot}`;
      x.append(' ', swatch(sp.color));
      x.onclick = () => bookingAssign(b.id, sp.slot, when);
      k.appendChild(x);
    });
    const n = document.createElement('button'); n.type = 'button'; n.textContent = t('history.notAce'); n.dataset.role = 'not-ace';
    n.onclick = () => bookingAssign(b.id, null, when);
    k.appendChild(n); z.appendChild(k);
  } else if (b.ignored) {
    s.textContent += ' · ' + t('history.notCounted');
  } else {
    // Without a colour dot: the booking only knows the slot, not the spool colour at the time
    slots.forEach(([f, g]) => {
      const c = document.createElement('span'); c.className = 'chip';
      const from = document.createElement('span'); from.className = 'sr-only'; from.textContent = t('history.from') + ' ';
      c.append(from, `${slotName(f)}${slots.length > 1 ? ' · ' + grams(g) : ''}`);
      z.appendChild(c);
    });
  }
  return z;
}
// --- History as a page of its own (1.12.0): #history, Back at the top left and via browser/phone ---
let fromStart = false, startScroll = 0;
// old bookmarks of 1.x used #verlauf
if (location.hash === '#verlauf') history.replaceState(null, '', '#history');
// statistics page since 2.3.0 (#stats), same pattern
function onHistory() { return location.hash === '#history'; }
function onStats() { return location.hash === '#stats'; }
let pageFrom = 'h-open';
function pageTitle() { document.title = onHistory() ? `${t('history.title')} – ${t('app.title')}` : onStats() ? `${t('stats.title')} – ${t('app.title')}` : t('app.title'); }
function pageShow(focus) {
  const h = onHistory(), st = onStats(), v = h || st;
  if ($('page-history').hidden === !h && $('page-stats').hidden === !st) return;
  if (v && !$('page-start').hidden) startScroll = window.scrollY;
  $('page-start').hidden = v; $('page-history').hidden = !h; $('page-stats').hidden = !st;
  overviewDraw();
  pageTitle();
  if (h) { window.scrollTo(0, 0); $('h-title').focus({ preventScroll: true }); historyLoad().catch(() => {}); }
  else if (st) { window.scrollTo(0, 0); $('st-title').focus({ preventScroll: true }); statsLoad().catch(() => {}); }
  else { window.scrollTo(0, startScroll); (typeof focus === 'string' && $(focus) || $(pageFrom)).focus({ preventScroll: true }); }
}
function toStartPage(focus) {
  if (!onHistory() && !onStats()) return;
  history.replaceState(null, '', location.pathname + location.search); fromStart = false; pageShow(focus);
}
window.addEventListener('hashchange', () => pageShow());
$('h-open').onclick = () => { fromStart = true; pageFrom = 'h-open'; location.hash = 'history'; };
$('h-back').onclick = () => { if (fromStart) history.back(); else toStartPage(); };
$('st-open').onclick = () => { fromStart = true; pageFrom = 'st-open'; location.hash = 'stats'; };
$('st-back').onclick = () => { if (fromStart) history.back(); else toStartPage(); };
function money(v) {
  if (v === null || v === undefined) return '';
  return new Intl.NumberFormat(locale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(v) + ' ' + ((options && options.settings && options.settings.currency) || '€');
}
async function statsLoad() {
  const d = await api('/api/stats');
  const costs = !!d.costs;
  const tt = d.total || {};
  const box = $('st-total'); box.textContent = '';
  [[t('stats.prints'), num(tt.prints || 0)], [t('stats.grams'), grams(tt.grams || 0)], [t('stats.hours'), num(tt.hours || 0)],
    [t('stats.cancelled'), num(tt.cancelled || 0)], ...(costs ? [[t('stats.cost'), money(tt.cost || 0)]] : [])].forEach(([k, v]) => {
    const e = document.createElement('div'); const a = document.createElement('span'); a.className = 'muted'; a.textContent = k;
    const b = document.createElement('strong'); b.textContent = v; e.append(a, b); box.appendChild(e);
  });
  const head = [t('stats.month'), t('stats.prints'), t('stats.grams'), t('stats.hours'), t('stats.cancelled'), ...(costs ? [t('stats.cost')] : [])];
  const th = $('st-table').tHead; th.textContent = ''; const hr = th.insertRow();
  head.forEach((x, i) => { const c = document.createElement('th'); c.scope = 'col'; c.textContent = x; if (i) c.className = 'num'; hr.appendChild(c); });
  const tb = $('st-table').tBodies[0]; tb.textContent = '';
  (d.months || []).forEach((m) => {
    const r = tb.insertRow();
    const [y, mo] = String(m.month).split('-').map(Number);
    const name = y && mo ? new Intl.DateTimeFormat(locale(), { month: 'long', year: 'numeric' }).format(new Date(y, mo - 1, 1)) : m.month;
    const c0 = document.createElement('th'); c0.scope = 'row'; c0.textContent = name; r.appendChild(c0);
    [num(m.prints), grams(m.grams), num(m.hours), num(m.cancelled), ...(costs ? [money(m.cost)] : [])].forEach((v) => { const c = r.insertCell(); c.className = 'num'; c.textContent = v; });
  });
  if (!(d.months || []).length) { const r = tb.insertRow(); const c = r.insertCell(); c.colSpan = head.length; c.className = 'muted'; c.textContent = t('stats.none'); }
  const ul = $('st-materials'); ul.textContent = '';
  const mats = Object.entries(tt.materials || {}).sort((a, b) => b[1] - a[1]);
  if (!mats.length) listMessage(ul, t('stats.none'));
  mats.forEach(([k, g]) => { const li = document.createElement('li'); const a = document.createElement('span'); a.textContent = k === '?' ? t('stats.unknownMaterial') : k; const b = document.createElement('span'); b.className = 'muted'; b.textContent = grams(g); li.append(a, b); ul.appendChild(li); });
  setText('st-note', t('stats.note', { since: d.since ? fmtDate(d.since.slice(0, 10)) : '–' }));
}

let historyNr = 0, historyFocus = null;
async function historyLoad() {
  const nr = ++historyNr;
  const list = await api('/api/history'); const ul = $('history');
  if (nr !== historyNr) return;   // a newer request is already running
  const openCount = list.reduce((s, e) => s + (e.bookings || []).filter((b) => b.open && !b.ignored).length, 0);
  setText('h-count', `· ${t('history.entries', { n: list.length, count: num(list.length) })}${openCount ? ' · ' + t('history.open', { n: num(openCount) }) : ''}`);
  const key = JSON.stringify([lang(), list, spools.map((s) => [s.slot, s.color, s.occupied])]);
  if (key === historyLoad.key) return;
  historyLoad.key = key;
  // Remember the focus: entry + role of the button; after assigning, historyFocus gives the target
  const a = document.activeElement;
  let target = historyFocus; historyFocus = null;
  if (!target && a && ul.contains(a)) {
    const li = a.closest('li');
    const neighbour = li && (li.nextElementSibling || li.previousElementSibling);
    target = { li: li?.dataset.id, role: a.dataset?.role, neighbour: neighbour?.dataset.id };
  }
  ul.textContent = '';
  if (!list.length) { const li = document.createElement('li'); li.className = 'muted'; li.textContent = t('history.empty'); ul.appendChild(li); return; }
  list.forEach((j) => {
    const li = document.createElement('li'); li.tabIndex = -1;
    li.dataset.id = j.job || ((j.bookings || [])[0] || {}).id || '';
    const head = document.createElement('div');
    const strong = document.createElement('strong'); const meta = document.createElement('span'); meta.className = 'muted';
    head.append(strong, meta);
    if (j.kind === 'print') {
      li.className = 'external';
      strong.textContent = (j.model || t('history.unknownPrint')).replace(/\.gcode(\.3mf)?$/i, '');
      meta.textContent = ' · ' + (j.job_removed ? t('history.jobRemoved') : t('history.notFromApp'));
      li.append(head, ...j.bookings.map(usageRow)); ul.appendChild(li);
      return;
    }
    const v = j.values || {};
    strong.textContent = j.model;
    meta.textContent = ` ${j.time ? fmtDateTime(j.time) : t('history.noDate')} · ${(j.quality || '').split(' @')[0]} · ${j.colors && j.colors.length > 1 ? t('history.colors', { n: j.colors.length }) : (j.material || '').split(' @')[0].replace('Anycubic ', '')} · ${v.print_time || ''}${v.filament_g ? ' · ' + t('history.planned', { g: num(Number(v.filament_g), 2) }) : ''}${j.scaled_down ? ' · ' + t('history.scaledTo', { to: num(j.scaled_down.to) }) : ''}`;
    li.append(head, ...(j.bookings || []).map(usageRow));
    if (!(j.bookings || []).length && j.printed?.length) {
      const z = document.createElement('div'); z.className = 'usage muted'; z.textContent = t('history.startedNoUsage', { n: j.printed.length }); li.appendChild(z);
    }
    const k = document.createElement('div'); k.className = 'buttons';
    const dl = document.createElement('a'); dl.className = 'btn'; dl.href = `/api/jobs/${j.job}/file`; dl.textContent = t('history.file'); dl.dataset.role = 'file';
    const d = document.createElement('button'); d.textContent = t('history.reprint'); d.dataset.role = 'reprint'; d.onclick = () => printDialog(j);
    const z = document.createElement('button'); z.textContent = t('history.view'); z.dataset.role = 'view'; z.onclick = async () => {
      // the view is on the start page: go back first, then focus the view choice (1.12.0)
      toStartPage();
      await viewForJob(j);
      const w = document.querySelector('#view-choice .choice[aria-checked="true"]') || document.querySelector('#view-choice .choice');
      if (w) w.focus({ preventScroll: true });
      $('viewer').scrollIntoView({ behavior: smooth(), block: 'center' });
    };
    const x = document.createElement('button'); x.textContent = t('history.remove'); x.dataset.role = 'remove'; x.onclick = async () => { if (confirm(t('history.removeConfirm'))) { await api(`/api/jobs/${j.job}`, { method: 'DELETE' }); historyLoad(); } };
    k.append(dl, d, z, x); li.append(k); ul.appendChild(li);
  });
  if (target) {
    const find = (id) => [...ul.children].find((x) => x.dataset.id === id);
    const li = find(target.li);
    const el = (li && ((target.booking && li.querySelector(`.usage[data-booking="${CSS.escape(target.booking)}"]`)) || (target.role && li.querySelector(`[data-role="${target.role}"]`)) || li))
      || find(target.neighbour) || $('h-title');
    el.focus({ preventScroll: true });
  }
}

// --- Printer state, control, camera ---
function finishAt(min) {
  const e = new Date(Date.now() + min * 60000); const today = new Date();
  const clock = e.toLocaleTimeString(locale(), { hour: '2-digit', minute: '2-digit' });
  if (e.toDateString() === today.toDateString()) return clock;
  const tomorrow = new Date(today); tomorrow.setDate(today.getDate() + 1);
  return (e.toDateString() === tomorrow.toDateString() ? t('time.tomorrow') + ' ' : e.toLocaleDateString(locale(), { weekday: 'short' }) + ' ') + clock;
}
function timeText(s) { s = Number(s); if (!s) return '–'; const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60); return h ? t('time.hm', { h: num(h), m: num(m) }) : t('time.m', { m: num(m) }); }
// Live values (1.10.1):
// The backend keeps the MQTT reports in memory, the request is cheap. Every 2 s while the page is visible.
const STATE = { printing: ['printing', 'printing'], preheating: ['preheating', 'printing'], paused: ['paused', 'paused'], pause: ['paused', 'paused'],
  finished: ['finished', 'done'], free: ['ready', 'ready'], idle: ['ready', 'ready'], ready: ['ready', 'ready'], busy: ['busy', 'printing'] };
const IDLE_STATES = ['free', 'idle', 'ready', 'finished', ''];
const RING_U = 2 * Math.PI * 52;
let spoolsTime = 0, pollRunning = false, failures = 0, lastState = '';
const smooth = () => (matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth');
function setText(id, text) { const e = $(id); if (e.textContent !== text) e.textContent = text; }
const deg = (v) => t('unit.deg', { v: num(v) });
function tile(id, value, target, share, heating) {
  const k = $(id); const w = k.querySelector('.t-value'), s = k.querySelector('.t-target'), m = k.querySelector('.mini > div');
  if (w.textContent !== value) w.textContent = value;
  if (s.textContent !== target) s.textContent = target;
  s.dataset.heating = t('tile.heating');
  if (m) m.style.width = `${Math.max(0, Math.min(100, share || 0))}%`;
  k.classList.toggle('heating', !!heating);
}
function stateShow(text, cls) {
  $('p-state').hidden = false; setText('p-state-text', text);
  if ($('p-state').className !== `badge ${cls}`) $('p-state').className = `badge ${cls}`;
  if (text !== lastState) { if (lastState) $('announce').textContent = t('printer.announce', { state: text }); lastState = text; }
}
function stale(yes) {
  $('printer-card').classList.toggle('stale', yes);
  if (yes) stateShow(t('state.noData'), 'offline');
}
// Light and print speed (2.3.0)
let controlBusy = false;
function controlsShow(z, active, info) {
  const c = $('p-controls');
  c.hidden = !z.connected;
  if (!z.connected) return;
  const l = $('p-light');
  l.hidden = !z.light;
  if (z.light) l.setAttribute('aria-pressed', z.light.on ? 'true' : 'false');
  const sp = $('p-speed'); sp.hidden = !active;
  const mode = Number(info.print_speed_mode);
  sp.querySelectorAll('button').forEach((b) => { b.setAttribute('aria-pressed', Number(b.dataset.mode) === mode ? 'true' : 'false'); b.disabled = controlBusy; });
  l.disabled = controlBusy;
}
async function controlSend(path, ok) {
  if (controlBusy) return;
  controlBusy = true; $('p-light').disabled = true;
  try { await api(pq(path, printerId), { method: 'POST' }); $('announce').textContent = ok; }
  catch (e) { alert(t('common.error', { msg: e.message })); }
  finally { controlBusy = false; printerPoll(); }
}
$('p-light').onclick = () => { const on = $('p-light').getAttribute('aria-pressed') !== 'true'; controlSend(`/api/printer/light/${on ? 'on' : 'off'}`, on ? t('printer.lightOn') : t('printer.lightOff')); };
$('p-speed').querySelectorAll('button').forEach((b) => { b.onclick = () => controlSend(`/api/printer/speed/${b.dataset.mode}`, t('printer.speedSet', { mode: b.textContent })); });
function buttonsShow(visible, raw) {
  const hadFocus = $('p-buttons').contains(document.activeElement);
  $('p-buttons').hidden = !visible;
  const paused = raw === 'paused' || raw === 'pause';
  $('p-pause').hidden = paused; $('p-resume').hidden = !paused;
  if (!visible && hadFocus) $('p-state').focus();
}
async function printerPoll() {
  if (pollRunning) return;
  pollRunning = true;
  let z;
  allPoll();
  const forId = printerId;
  try { z = await api(pq('/api/printer/status'), { signal: AbortSignal.timeout(5000) }); failures = 0; }
  catch { if (++failures >= 3) stale(true); return; }
  finally { pollRunning = false; }
  if (forId !== printerId) return;   // another printer was chosen meanwhile
  $('printer-card').dataset.for = forId;
  if (!z.configured) { printerClear(t('printer.notConfigured')); printerReady = false; return; }
  printerReady = !!z.connected;
  const info = z.info || {};
  // In LAN mode the running job is in the info report under project (remain_time in minutes).
  // The print report is never cleared; it only counts while info.project is there.
  const proj = info.project || {};
  const raw = String(proj.state || info.state || (z.connected ? 'ready' : '')).toLowerCase();
  const active = z.connected && !IDLE_STATES.includes(raw);
  const p = info.project ? { ...(z.print || {}), ...proj } : {};
  const tp = Object.keys(z.temperature || {}).length ? z.temperature : (info.temp || {});
  const known = STATE[raw];
  const [stext, scls] = z.connected ? (known ? [t(`state.${known[0]}`), known[1]] : [raw || t('state.unknown'), '']) : [t('state.disconnected'), 'offline'];
  const old = z.connected && Number(z.age_s) > 30;
  $('printer-card').classList.toggle('stale', old);
  if (old) stateShow(t('state.noData'), 'offline'); else stateShow(stext, scls);
  setText('p-status', z.connected ? '' : t('printer.notConnected') + (z.error ? ' – ' + errorText(z.error) : '')); $('p-status').hidden = !!z.connected;
  const progress = Math.round(Number(p.progress ?? p.print_progress ?? NaN));
  const live = active && !isNaN(progress);
  $('p-live').hidden = !live;
  if (live) {
    const restMin = Number(p.remain_time ?? p.remaining_time);
    const layer = p.curr_layer ?? '–';
    $('p-ring').style.strokeDashoffset = String(RING_U * (1 - Math.max(0, Math.min(100, progress)) / 100));
    $('p-ring-box').setAttribute('aria-valuenow', String(progress));
    $('p-ring-box').setAttribute('aria-valuetext', `${num(progress)} %` + (p.total_layers ? ', ' + t('printer.layerOf', { layer, total: p.total_layers }) : '') + (restMin > 0 ? ', ' + t('printer.remaining', { time: timeText(restMin * 60) }) : ''));
    setText('p-percent', `${num(progress)} %`);
    setText('p-layer', p.total_layers ? t('printer.layerShort', { layer, total: p.total_layers }) : '');
    setText('p-file', (p.display_filename || p.filename || '–').replace(/\.gcode(\.3mf)?$/i, ''));
    setText('p-remaining', restMin > 0 ? timeText(restMin * 60) : '–');
    setText('p-finish', restMin > 0 ? finishAt(restMin) : '–');
  }
  $('p-tiles').hidden = !z.connected;
  if (z.connected) {
    const nI = Number(tp.curr_nozzle_temp ?? tp.nozzle_temp), nS = Number(tp.target_nozzle_temp);
    const bI = Number(tp.curr_hotbed_temp ?? tp.hotbed_temp), bS = Number(tp.target_hotbed_temp);
    const targetText = (s) => (isNaN(s) ? '' : s > 0 ? t('tile.target', { v: deg(s) }) : t('common.off'));
    tile('t-nozzle', isNaN(nI) ? '–' : deg(nI), targetText(nS), nS > 0 ? nI / nS * 100 : 0, nS > 0 && nI < nS - 3);
    tile('t-bed', isNaN(bI) ? '–' : deg(bI), targetText(bS), bS > 0 ? bI / bS * 100 : 0, bS > 0 && bI < bS - 2);
    const f = Number(info.fan_speed_pct), fa = Number(info.aux_fan_speed_pct);
    $('t-fan').hidden = isNaN(f);
    if (!isNaN(f)) tile('t-fan', `${num(f)} %`, isNaN(fa) ? '' : t('tile.aux', { v: num(fa) }), f, false);
    const units = (z.ace_flat || {}).units || [];
    $('t-ace').hidden = !units.length;
    if (units.length) {
      // temperature and humidity per unit; with several, the number in front (1.12.0)
      const climate = (e) => [e.temp != null ? deg(e.temp) : '', e.humidity != null ? `${num(e.humidity)} %` : ''].filter(Boolean).join(' · ') || '–';
      const value = units.length > 1 ? units.map((e) => `${e.id + 1}: ${climate(e)}`).join('; ') : climate(units[0]);
      const drying = units.filter((e) => (e.drying_status || {}).status === 1 && e.drying_status.remain_time > 0);
      const target = drying.length ? (units.length > 1 ? t('tile.dryingUnits', { list: drying.map((e) => e.id + 1).join(', ') }) : t('tile.dryingLeft', { time: timeText(drying[0].drying_status.remain_time * 60) })) : t('tile.climate');
      setText('t-ace-name', units.length > 1 ? `${units.length} ACE` : 'ACE');
      tile('t-ace', value, target, 0, false);
    }
  }
  buttonsShow(active, raw);
  controlsShow(z, active, info);
  // timelapse only where the printer reports support (info.features.camera_timelapse_support)
  $('pd-tl-row').hidden = ((info.features || {}).camera_timelapse_support === false);
  const af = z.ace_flat || {};
  aceUnits = Math.max(1, (af.units || []).length);
  activeSlot = active && Number.isInteger(af.loaded) ? af.loaded : null;
  const slots = af.slots || [];
  aceSlots = slots.map((s, i) => ({ index: s.index ?? i, unit: s.unit ?? 0, type: s.type || s.material_type || '', color: Array.isArray(s.color) ? '#' + s.color.slice(0, 3).map((c) => Number(c).toString(16).padStart(2, '0')).join('') : (s.color || '') }));
  if (!$('print-dialog').hidden && curJob && $('print-dialog').dataset.printer === printerId && $('print-dialog').dataset.slots !== slotsKey()) printDialog(curJob);
  pdCheck();
  if (Date.now() - spoolsTime > 10000) { spoolsTime = Date.now(); spoolsLoad(); } else spoolsShort();
  aceDryDraw(z);
}

// --- ACE drying per unit (2.2.0): temperature from the materials in the unit, start and stop without a print ---
let aceDryBusy = false;
function aceDryDraw(z) {
  const ul = $('ace-dry');
  const units = (z.connected && (z.ace_flat || {}).units) || [];
  ul.hidden = !units.length;
  if (!units.length) return;
  const rows = units.map((e) => {
    const ds = e.drying_status || {}; const plan = e.drying_plan || {};
    const running = ds.status === 1 && ds.remain_time > 0;
    return { id: e.id, running, temp: running ? ds.target_temp : plan.temp, left: running ? ds.remain_time : 0, materials: plan.materials || [] };
  });
  const key = JSON.stringify([lang(), aceDryBusy, z.drying_hours, rows.map((r) => [r.id, r.running, r.temp, Math.round(r.left / 5), r.materials])]);
  if (ul.dataset.key === key) return;
  const focus = document.activeElement && ul.contains(document.activeElement) ? document.activeElement.dataset.unit : null;
  ul.dataset.key = key; ul.textContent = '';
  rows.forEach((r) => {
    const li = document.createElement('li'); if (r.running) li.className = 'running';
    const name = document.createElement('span'); name.className = 'ad-name';
    name.textContent = units.length > 1 ? t('dry.unit', { unit: r.id + 1 }) : t('dry.title');
    const text = document.createElement('span'); text.className = 'ad-text';
    const what = r.materials.length ? r.materials.join(', ') : t('dry.empty');
    text.textContent = r.running ? t('dry.running', { temp: deg(r.temp), time: timeText(r.left * 60) })
      : t('dry.idle', { temp: deg(r.temp), what });
    const b = document.createElement('button'); b.type = 'button'; b.dataset.unit = String(r.id); b.disabled = aceDryBusy;
    b.textContent = r.running ? t('dry.stop') : t('dry.start', { h: num(z.drying_hours || 6) });
    if (units.length > 1) b.setAttribute('aria-label', (r.running ? t('dry.stop') : t('dry.start', { h: num(z.drying_hours || 6) })) + ', ' + t('dry.unit', { unit: r.id + 1 }));
    b.onclick = () => aceDry(r.id, r.running ? 'stop' : 'start');
    li.append(name, text, b);
    ul.appendChild(li);
  });
  if (focus !== null) { const f = ul.querySelector(`button[data-unit="${focus}"]`); if (f) f.focus(); }
}
async function aceDry(unit, action) {
  if (aceDryBusy) return;
  aceDryBusy = true; $('ace-dry').dataset.key = '';
  try {
    const r = await api(pq(`/api/printer/ace/${unit}/drying/${action}`, printerId), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    $('announce').textContent = action === 'stop' ? t('dry.stopped', { unit: unit + 1 }) : t('dry.started', { unit: unit + 1, temp: deg(r.temp), h: num(r.hours) });
  } catch (e) { alert(t('dry.failed', { msg: e.message })); }
  finally { aceDryBusy = false; $('ace-dry').dataset.key = ''; printerPoll(); }
}

// --- Spool stock and colour choice ---
function swatch(hex) { const f = document.createElement('span'); f.className = 'swatch'; f.style.background = hex || '#808080'; f.title = hex || ''; return f; }
function materialForSlot(sp) {
  if (!options || !sp.material) return;
  const m = options.material.find((x) => x.name.replace(/^Anycubic /, '').split(' @')[0].toUpperCase() === sp.material.toUpperCase() && /^Anycubic /.test(x.name));
  if (m) choose('material', m.id);
}
function slotChoose(slot, withMaterial = true) {
  chosenSlot = slot;
  store.set('slot', String(slot));
  document.querySelectorAll('#slot-choice .choice').forEach((b) => b.setAttribute('aria-checked', Number(b.dataset.slot) === slot ? 'true' : 'false'));
  const sp = spools.find((x) => x.slot === slot); if (sp && withMaterial) materialForSlot(sp);
  multicolorDraw(); colorApply();
}
function listMessage(ul, text) { ul.textContent = ''; const li = document.createElement('li'); li.className = 'muted'; li.textContent = text; ul.appendChild(li); }
// --- Consumption per print, prints from other sources too (1.9.0) ---
function spoolsShort() {
  const ul = $('spools-short');
  if (!spools.length) { const k = 'empty:' + lang(); if (ul.dataset.key !== k) { ul.dataset.key = k; listMessage(ul, t('spools.noData')); } return; }
  const key = JSON.stringify([lang(), aceUnits, activeSlot, spools.map((sp) => [sp.slot, sp.occupied, sp.color, sp.material, sp.remaining_pct])]);
  if (ul.dataset.key === key) return; ul.dataset.key = key; ul.textContent = '';
  // with several ACE, one row per unit with a heading (1.12.0)
  ul.classList.toggle('multi', aceUnits > 1);
  let unit = -1;
  spools.forEach((sp) => {
    if (aceUnits > 1 && Math.floor(sp.slot / 4) !== unit) {
      unit = Math.floor(sp.slot / 4);
      const k = document.createElement('li'); k.className = 'ss-unit'; k.setAttribute('aria-hidden', 'true'); k.textContent = `ACE ${unit + 1}`;
      ul.appendChild(k);
    }
    const li = document.createElement('li'); if (sp.slot === activeSlot) li.className = 'active';
    const n = document.createElement('span'); n.className = 'ss-name';
    // with several ACE the unit is the row heading; visible "Slot n", the full name for screen readers (1.12.0)
    if (aceUnits > 1) {
      const k = document.createElement('span'); k.setAttribute('aria-hidden', 'true'); k.textContent = t('slot.slot', { slot: (sp.slot % 4) + 1 });
      const v = document.createElement('span'); v.className = 'sr-only'; v.textContent = slotName(sp.slot);
      n.append(k, v);
    } else n.textContent = slotName(sp.slot);
    const w = document.createElement('span'); w.className = 'ss-value';
    w.textContent = !sp.occupied ? t('spools.empty') : sp.remaining_pct !== undefined ? `${num(sp.remaining_pct)} %${sp.remaining_pct < 15 ? ' · ' + t('spools.low') : ''}` : sp.material;
    if (sp.occupied) { const sr = document.createElement('span'); sr.className = 'sr-only'; sr.textContent = `, ${sp.material}`; n.appendChild(sr); }
    li.append(swatch(sp.occupied ? sp.color : '#00000000'), n, w);
    if (sp.slot === activeSlot) { const a = document.createElement('span'); a.className = 'ss-active'; a.textContent = t('spools.active'); li.appendChild(a); }
    if (sp.occupied && sp.remaining_pct !== undefined) {
      const b = document.createElement('div'); b.className = 'mini' + (sp.remaining_pct < 15 ? ' low' : '');
      const f = document.createElement('div'); f.style.width = `${Math.max(0, Math.min(100, sp.remaining_pct))}%`; b.appendChild(f); li.appendChild(b);
    }
    ul.appendChild(li);
  });
}
$('open-assign').onclick = async () => {
  if (!onHistory()) { fromStart = true; location.hash = 'history'; pageShow(); }
  let target = document.querySelector('#history .assign button');
  if (!target) { historyLoad.key = null; try { await historyLoad(); } catch { /* message below */ } target = document.querySelector('#history .assign button'); }
  if (!target) { $('history-status').textContent = t('history.noOpen'); return; }
  target.focus({ preventScroll: true }); target.closest('li').scrollIntoView({ behavior: smooth(), block: 'center' });
};
function bookingsShow(d) {
  const open = d.open_count ?? (d.bookings || []).filter((b) => b.open).length;
  $('open-note').hidden = !open;
  $('open-text').textContent = t('spools.openNote', { n: open, count: num(open) });
  historyLoad().catch(() => {});
}
async function bookingAssign(id, slot, when) {
  try {
    await api(pq('/api/spools/booking'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id, slot }) });
    const li = document.querySelector(`#history .usage[data-booking="${CSS.escape(id)}"]`)?.closest('li');
    historyFocus = { li: li?.dataset.id, booking: id };
    $('history-status').textContent = slot === null ? t(when ? 'history.assignedNotAceFrom' : 'history.assignedNotAce', { when })
      : t(when ? 'history.assignedFrom' : 'history.assigned', { when, slot: slotName(slot) });
    spoolsLoad();
  } catch (e) { alert(e.message); }
}
async function spoolsLoad() {
  let d;
  const forId = printerId;
  try { d = await api(pq('/api/spools')); } catch { return; }
  if (forId !== printerId) return;
  spools = d.slots || [];
  const sKey = JSON.stringify([lang(), d.slots, d.bookings]);
  if (sKey === spoolsLoad.key) { spoolsShort(); return; }
  spoolsLoad.key = sKey;
  const ul = $('spools'); ul.textContent = '';
  if (!spools.length) listMessage(ul, t('spools.noData'));
  spools.forEach((sp) => {
    const li = document.createElement('li');
    const head = document.createElement('div'); const strong = document.createElement('strong'); const sku = document.createElement('span'); sku.className = 'muted';
    head.append(strong, ' ', sku);
    strong.textContent = `${slotName(sp.slot)} · ${sp.occupied ? sp.material : t('spools.empty')}`;
    sku.textContent = sp.sku ? `(${sp.sku})` : '';
    li.append(swatch(sp.occupied ? sp.color : '#00000000'), head);
    if (sp.occupied && sp.remaining_g !== undefined) {
      const info = document.createElement('div');
      const b = document.createElement('div'); b.className = 'bar' + (sp.remaining_pct < 15 ? ' low' : '');
      const fill = document.createElement('div'); fill.style.width = `${Math.max(0, Math.min(100, sp.remaining_pct))}%`; b.appendChild(fill);
      b.setAttribute('role', 'meter'); b.setAttribute('aria-valuemin', '0'); b.setAttribute('aria-valuemax', '100'); b.setAttribute('aria-valuenow', String(sp.remaining_pct)); b.setAttribute('aria-label', t('spools.remainingOf', { slot: slotName(sp.slot) }));
      const s = document.createElement('span');
      s.textContent = t('spools.detail', { rest: grams(sp.remaining_g), weight: grams(sp.weight_g), pct: num(sp.remaining_pct), used: grams(sp.used_g) }) + (sp.since ? ' ' + t('spools.since', { date: fmtDate(sp.since) }) : '');
      info.append(b, s); li.appendChild(info);
      const k = document.createElement('div'); k.className = 'buttons';
      const g = document.createElement('button'); g.type = 'button'; g.textContent = t('spools.weight');
      g.onclick = async () => {
        const v = prompt(t('spools.weightPrompt', { slot: slotName(sp.slot) }), String(Math.round(sp.weight_g)));
        if (!v) return;
        try { await api(pq(`/api/spools/${sp.slot}/weight`), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ grams: Number(v.replace(',', '.')) }) }); spoolsLoad(); } catch (e) { alert(e.message); }
      };
      const n = document.createElement('button'); n.type = 'button'; n.textContent = t('spools.new');
      n.onclick = async () => {
        if (!confirm(t('spools.newConfirm', { slot: slotName(sp.slot) }))) return;
        try { await api(pq(`/api/spools/${sp.slot}/new`), { method: 'POST' }); spoolsLoad(); } catch (e) { alert(e.message); }
      };
      const pr = document.createElement('button'); pr.type = 'button'; pr.textContent = sp.price_per_kg ? t('spools.priceIs', { price: money(sp.price_per_kg) }) : t('spools.price');
      pr.onclick = async () => {
        const v = prompt(t('spools.pricePrompt', { slot: slotName(sp.slot), currency: (options.settings || {}).currency || '€' }), sp.price_per_kg ? String(sp.price_per_kg) : '');
        if (v === null) return;
        try { await api(pq(`/api/spools/${sp.slot}/price`), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ price_per_kg: v.trim() }) }); spoolsLoad.key = ''; spoolsLoad(); } catch (e) { alert(e.message); }
      };
      k.append(g, n, pr); li.appendChild(k);
    }
    ul.appendChild(li);
  });
  spoolsShort();
  bookingsShow(d);
  // Draw the colour choice again only if something changed (no flicker with the 10 s poll)
  const occupied = spools.filter((sp) => sp.occupied);
  const key = JSON.stringify([lang(), occupied.map((sp) => [sp.slot, sp.material, sp.color, Math.round(sp.remaining_g ?? -1)])]);
  if (key === colorKey) return;
  colorKey = key;
  const fw = $('slot-choice'); fw.textContent = '';
  if (!occupied.length) { const s = document.createElement('span'); s.className = 'muted'; s.textContent = t('spools.none'); fw.appendChild(s); return; }
  occupied.forEach((sp) => {
    const b = document.createElement('button'); b.type = 'button'; b.className = 'choice slot'; b.setAttribute('role', 'radio');
    b.dataset.slot = sp.slot; b.setAttribute('aria-checked', sp.slot === chosenSlot ? 'true' : 'false');
    const s = document.createElement('span'); s.textContent = `${slotShort(sp.slot)} · ${sp.material}${sp.remaining_g !== undefined ? ' · ' + grams(sp.remaining_g) : ''}`;
    b.append(swatch(sp.color), s);
    b.setAttribute('aria-label', t('spools.choiceLabel', { text: s.textContent, slot: slotName(sp.slot), color: sp.color }));
    b.onclick = () => slotChoose(sp.slot);
    fw.appendChild(b);
  });
  if (chosenSlot === null || !occupied.some((sp) => sp.slot === chosenSlot)) slotChoose(occupied[0].slot, false);
  else { multicolorDraw(); colorApply(); }
}
// Next poll only 2 s after the previous one ended; paused while the page is hidden
async function tick() { if (!document.hidden) await printerPoll(); setTimeout(tick, 2000); }
setTimeout(tick, 2000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) printerPoll(); });
// Arrow keys in choice groups (role=radio), visible buttons only
document.addEventListener('keydown', (e) => {
  const r = e.target.closest?.('[role=radio]'); if (!r || !/^Arrow(Left|Right|Up|Down)$/.test(e.key)) return;
  const g = r.closest('[role=radiogroup]'); if (!g) return;
  const all = [...g.querySelectorAll('[role=radio]')].filter((x) => x.offsetParent);
  const n = all[(all.indexOf(r) + (/Right|Down/.test(e.key) ? 1 : -1) + all.length) % all.length];
  e.preventDefault(); n.focus(); n.click();
});
for (const [id, action, question] of [['p-pause', 'pause'], ['p-resume', 'resume'], ['p-stop', 'stop', 'printer.stopConfirm']]) {
  $(id).onclick = async () => {
    const forId = $('printer-card').dataset.for;
    if (!forId || forId !== printerId) return;   // the view still belongs to the previous printer
    if (question && !confirm(printerList.length > 1 ? t(question + 'On', { printer: printerName(forId) }) : t(question))) return;
    try { await api(pq(`/api/printer/command/${action}`, forId), { method: 'POST' }); printerPoll(); } catch (e) { alert(e.message); }
  };
}
let player = null;
function cameraTextDefault() { if (!$('f-camera').open) $('camera-text').textContent = t('camera.hint'); }
$('f-camera').addEventListener('toggle', () => {
  const v = $('camera');
  if (!$('f-camera').open) { if (player) { player.destroy(); player = null; } v.hidden = true; return; }
  if (!printerReady) { $('camera-text').textContent = t('camera.notConnected'); return; }
  if (!window.mpegts || !mpegts.isSupported()) { $('camera-text').textContent = t('camera.unsupported'); return; }
  player = mpegts.createPlayer({ type: 'flv', isLive: true, url: `${location.origin}${pq('/api/printer/camera')}` }, { enableStashBuffer: false });
  player.attachMediaElement(v); player.load(); v.hidden = false; $('camera-text').textContent = '';
  player.play().catch(() => {});
});

// --- Overview (1.12.0): one card per printer with a drawn picture; tapping opens and closes the details ---
let allState = {};
let detailsOpen = store.get('details') !== '0';
const CARD_CLASS = { printing: 'printing', heating: 'printing', paused: 'paused', done: 'done', ready: 'ready', offline: 'offline', unknown: '' };
const cardText = (art) => t(`card.${art}`);
const rgbHex = (c) => (Array.isArray(c) ? '#' + c.slice(0, 3).map((x) => Math.max(0, Math.min(255, Number(x) | 0)).toString(16).padStart(2, '0')).join('') : '#9ca3af');
function pictureState(s) {
  if (!s) return 'unknown';
  if (!s.connected) return 'offline';
  const z = s.state || '';
  if (z === 'paused' || z === 'pause') return 'paused';
  if (z === 'finished' || z === 'complete') return 'done';
  if (z === 'preheating') return 'heating';
  if (z === 'printing' || z === 'busy') return 'printing';
  const warm = (w) => Array.isArray(w) && Number(w[1]) > 0 && Number(w[0]) < Number(w[1]) - 3;
  return warm(s.nozzle) || warm(s.bed) ? 'heating' : 'ready';
}
// Own simplified drawing in the style of the Kobra S1 (after product photos): silver case with rounded corners,
// dark tinted door with handle on the right, double rail at the top (CoreXY) with a silver head, screen at the top right on
// the case. Above it one row per ACE unit: dark body, tinted hood, four spools seen from the front as
// coloured bars, orange latches. While printing the bed lowers and the part grows (style .table/.part).
function printerPicture(s, art) {
  const units = ((s && s.units) || []).slice(0, 4);
  const slots = (s && s.slots) || [];
  const loaded = s && Number.isInteger(s.loaded) ? s.loaded : null;
  const act = slots.find((f) => f.index === loaded);
  const partColor = act ? rgbHex(act.color) : 'var(--accent)';
  const uid = String((s && s.id) || 'x').replace(/[^\w-]/g, '');
  const H = 50, oy = Math.max(18, 2 + units.length * H), p = (y) => oy + y;
  let ace = '', defs = '';
  // top row = last unit, ACE 1 stands directly on the printer
  units.forEach((e, k) => {
    const y = 2 + (units.length - 1 - k) * H;
    let reels = '';
    for (let n = 0; n < 4; n++) {
      const idx = Number(e.id) * 4 + n, f = slots.find((x) => x.index === idx);
      const x = 17 + n * 23, cid = `sp-${uid}-${idx}`;
      defs += `<clipPath id="${cid}"><rect x="${x}" y="${y + 8}" width="17" height="18" rx="3"/></clipPath>`;
      reels += `<g class="spool${idx === loaded ? ' active' : ''}${f ? '' : ' empty'}"><rect x="${x}" y="${y + 8}" width="17" height="18" rx="3" fill="${f ? rgbHex(f.color) : 'none'}" class="body"/>`
        + (f ? `<g clip-path="url(#${cid})"><g class="winding">${[-4, 2, 8, 14, 20].map((d) => `<rect x="${x}" y="${y + 8 + d}" width="17" height="1.2"/>`).join('')}</g></g>` : '')
        + `<rect x="${x + 6.5}" y="${y + 28}" width="4" height="3" rx="1" class="latch"/></g>`;
    }
    const waves = e.drying ? `<g class="waves">${[28, 51, 74, 97].map((x) => `<path d="M${x} ${y + 24} q2 -3 0 -6 q-2 -3 0 -6"/>`).join('')}</g>` : '';
    ace += `<g class="ace${e.drying ? ' drying' : ''}"><rect x="10" y="${y + 28}" width="100" height="20" rx="5" class="ace-body"/>`
      + `<rect x="10" y="${y}" width="100" height="32" rx="9" class="hood"/><rect x="14" y="${y + 5}" width="92" height="24" rx="4" class="window"/>`
      + `${reels}<rect x="52" y="${y + 36}" width="16" height="5" rx="2.5" class="silver"/>${waves}</g>`;
  });
  const symbol = art === 'paused' ? `<g class="symbol"><rect x="51" y="${p(48)}" width="7" height="20" rx="1.5"/><rect x="62" y="${p(48)}" width="7" height="20" rx="1.5"/></g>`
    : art === 'done' ? `<path class="check-mark" d="M46 ${p(60)} l9 9 l18 -18"/>` : '';
  return `<svg class="pimg ${art}" viewBox="0 0 120 ${oy + 114}" aria-hidden="true" focusable="false"><defs>${defs}</defs>${ace}`
    + `<rect x="6" y="${p(0)}" width="108" height="112" rx="11" class="case"/><rect x="13" y="${p(8)}" width="94" height="96" rx="6" class="door"/>`
    + `<g class="table"><rect x="46" y="${p(-12)}" width="28" height="48" rx="1.5" class="part" fill="${partColor}"/><rect x="18" y="${p(36)}" width="84" height="4" rx="1" class="bed"/></g>`
    + `<rect x="17" y="${p(16)}" width="86" height="2" rx="1" class="rail"/><rect x="17" y="${p(23)}" width="86" height="2" rx="1" class="rail"/>`
    + `<g class="head"><rect x="20" y="${p(13)}" width="16" height="15" rx="2.5" class="head-body"/><circle cx="28" cy="${p(19.5)}" r="3.2" class="lens"/>`
    + `<rect x="20" y="${p(26)}" width="16" height="3" rx="1" class="head-red"/><path d="M25 ${p(29)} h6 l-3 4 z" class="nozzle"/></g>`
    + `<rect x="13" y="${p(8)}" width="94" height="96" rx="6" class="glass"/><rect x="101" y="${p(48)}" width="4" height="17" rx="2" class="silver"/>`
    + `${symbol}<rect x="34" y="${p(-3)}" width="14" height="3" rx="1.5" class="silver"/>`
    + `<rect x="94" y="${p(-2)}" width="6" height="3" rx="1" class="silver"/><rect x="78" y="${p(-17)}" width="30" height="16" rx="3" class="screen-rim"/>`
    + `<rect x="80" y="${p(-15)}" width="26" height="12" rx="2" class="screen"/><rect x="82" y="${p(-13)}" width="9" height="2" rx="1" class="screen-status"/></svg>`;
}
function overviewDraw() {
  const box = $('overview');
  setText('device', printerList.length === 1 ? printerList[0].name : (printerList.length ? '' : t('header.noPrinter')));
  $('printer-card').hidden = printerList.length > 0 && !detailsOpen;
  box.hidden = !printerList.length;
  if (box.hidden) return;
  const ids = printerList.map((d) => `${d.id}:${d.name}`).join('|');
  if (box.dataset.ids !== ids) {
    const focus = box.contains(document.activeElement) ? document.activeElement.dataset.id : null;
    box.dataset.ids = ids; box.textContent = '';
    printerList.forEach((d) => {
      const b = document.createElement('button'); b.type = 'button'; b.className = 'p-card'; b.dataset.id = d.id;
      b.setAttribute('aria-controls', 'printer-card');
      b.innerHTML = '<span class="p-img"></span><span class="p-text"><strong class="p-name"></strong><span class="badge"><span class="dot" aria-hidden="true"></span><span class="p-label"></span></span>'
        + '<span class="p-info muted"></span></span><span class="p-arrow" aria-hidden="true">▾</span><span class="p-bar" aria-hidden="true" hidden><span></span></span>';
      b.querySelector('.p-name').textContent = d.name;
      b.onclick = () => cardChosen(d.id);
      box.appendChild(b);
      if (focus === d.id) b.focus();
    });
  }
  box.querySelectorAll('.p-card').forEach((b) => cardUpdate(b, allState[b.dataset.id]));
  if (!$('motion')) {
    const k = document.createElement('button'); k.type = 'button'; k.id = 'motion'; k.className = 'text-btn';
    k.onclick = () => { motionPaused = !motionPaused; store.set('motionPaused', motionPaused ? '1' : '0'); motionSet(); };
    box.after(k);
  }
  motionSet();
}
const cardStates = {};
function cardUpdate(b, s) {
  const id = b.dataset.id, art = pictureState(s), chosen = id === printerId;
  // announce a change of another printer (the chosen one is announced through the detail card)
  if (s && cardStates[id] && cardStates[id] !== art && !chosen && art !== 'unknown') $('announce').textContent = `${printerName(id)}: ${cardText(art)}`;
  if (s) cardStates[id] = art;
  b.classList.toggle('selected', chosen);
  b.setAttribute('aria-expanded', chosen && detailsOpen ? 'true' : 'false');
  if (chosen) b.setAttribute('aria-current', 'true'); else b.removeAttribute('aria-current');
  const p = Number(s && s.progress);
  const withP = (art === 'printing' || art === 'paused') && !isNaN(p);
  const share = art === 'done' ? 1 : withP ? Math.max(0, Math.min(100, p)) / 100 : 0;
  // rebuild the picture only when its structure changes; progress runs through the style so the animation does not restart
  const pic = b.querySelector('.p-img');
  const key = JSON.stringify([art, s && s.units, s && s.slots, s && s.loaded]);
  if (pic.dataset.key !== key) { pic.dataset.key = key; pic.innerHTML = printerPicture(s, art); }
  pic.querySelector('.part').style.transform = `scaleY(${share})`;
  pic.querySelector('.table').style.transform = `translateY(${48 * share}px)`;
  const st = cardText(art) + (withP ? ` ${num(Math.round(p))} %` : '');
  const pl = b.querySelector('.badge'), kl = `badge ${CARD_CLASS[art] || ''}`.trim();
  if (pl.className !== kl) pl.className = kl;
  const z = b.querySelector('.p-label'); if (z.textContent !== st) z.textContent = st;
  let info = '';
  if (s && s.connected) {
    const rest = Number(s.remaining_min), degs = (w) => (Array.isArray(w) && w[0] != null ? `${num(w[0])}${Number(w[1]) > 0 ? ' / ' + num(w[1]) : ''} °C` : '–');
    if (withP && rest > 0) info = t('card.infoRemaining', { time: timeText(rest * 60), at: finishAt(rest) });
    else if (art === 'heating') info = t('card.infoHeating', { nozzle: degs(s.nozzle), bed: degs(s.bed) });
    else if (art === 'done') info = (s.file || '').replace(/\.gcode(\.3mf)?$/i, '') || t('card.infoDone');
    const e = s.units || [];
    const ace = e.length ? (e.length > 1 ? `${e.length} ACE` : 'ACE') + (e.some((x) => x.drying) ? ' ' + t('card.drying') : '') : '';
    info = [info, ace].filter(Boolean).join(' · ');
  } else if (s) info = t('card.noConnection');
  const i = b.querySelector('.p-info'); if (i.textContent !== info) i.textContent = info;
  const bar = b.querySelector('.p-bar'); bar.hidden = !withP; bar.firstChild.style.width = `${share * 100}%`;
}
let motionPaused = store.get('motionPaused', 'still') === '1';
function motionSet() {
  document.body.classList.toggle('motion-paused', motionPaused);
  const k = $('motion'); if (!k) return;
  k.setAttribute('aria-pressed', String(motionPaused)); k.textContent = motionPaused ? t('motion.resume') : t('motion.pause');
}
function cardChosen(id) {
  const other = id !== printerId;
  detailsOpen = other ? true : !detailsOpen;
  store.set('details', detailsOpen ? '1' : '0');
  if (other) printerSwitch(id); else overviewDraw();
}
let allNr = 0;
async function allPoll() {
  const nr = ++allNr;
  let l;
  try { l = await api('/api/printers', { signal: AbortSignal.timeout(5000) }); } catch { return; }   // next tick
  if (nr !== allNr) return;
  allState = Object.fromEntries(l.map((x) => [x.id, x]));
  // list changed in another tab: take it over, switch to the first printer if the chosen one is gone
  if (l.map((x) => `${x.id}:${x.name}`).join('|') !== printerList.map((d) => `${d.id}:${d.name}`).join('|')) {
    printerList = l.map((x) => ({ id: x.id, name: x.name }));
    if (printerList.length && !printerList.some((d) => d.id === printerId)) { printerSwitch(printerList[0].id); return; }
  }
  overviewDraw();
}
async function printerSwitch(id) {
  if (!printerList.some((d) => d.id === id) || id === printerId) return;
  printerId = id;
  store.set('printer', id);
  // drop the view of the old printer until the new values are there
  aceSlots = []; spools = []; activeSlot = null; printerReady = false; lastState = '';
  $('spools-short').dataset.key = ''; colorKey = ''; spoolsLoad.key = null;
  printerClear(t('common.loading'));
  if ($('f-camera').open) $('f-camera').open = false;   // end the stream of the old printer
  $('announce').textContent = t('printer.chosen', { printer: printerName(id) });
  overviewDraw();
  spoolsTime = 0;
  await printerPoll();
  setTimeout(printerPoll, 400);   // in case a request for the old printer was still running
  if (!$('print-dialog').hidden && curJob) printDialog(curJob);
}
function printerClear(text) {
  ['p-buttons', 'p-live', 'p-tiles', 'p-state'].forEach((x) => { $(x).hidden = true; });
  $('printer-card').dataset.for = ''; lastState = '';
  $('p-status').hidden = false; $('p-status').textContent = text;
}
function slotsKey() { return JSON.stringify([printerId, aceSlots.map((a) => [a.index, a.color, a.type])]); }

// --- Language change (2.0.0): draw everything that was built in JavaScript again ---
// texts shown until the first data from the server arrives
function startTexts() {
  $('p-status').textContent = t('common.loading');
  $('spools-short').dataset.key = '';
  listMessage($('spools-short'), t('common.loading'));
  listMessage($('spools'), t('common.loading'));
  const s = document.createElement('span'); s.className = 'muted'; s.textContent = t('spools.loading'); $('slot-choice').replaceChildren(s);
}
function langTexts() { dropSet(dropText); cameraTextDefault(); calibText(); pageTitle(); }
startTexts(); langTexts();
onLanguageChange(() => {
  langTexts();
  if (!options) { startTexts(); return; }
  footerDraw(); profilesShow(false); adjustText(); multicolorDraw();
  if (lastRec) recommendationShow(lastRec, true);
  if (curJob && !$('result').hidden) resultFill(curJob);
  if (!$('print-dialog').hidden && curJob) printDialog(curJob, true);
  $('overview').dataset.ids = ''; overviewDraw();
  colorKey = ''; spoolsLoad.key = null; historyLoad.key = null; $('spools-short').dataset.key = '';
  lastState = ''; spoolsTime = 0; printerPoll();
  if (onHistory()) historyLoad().catch(() => {});
});

load().then(pageShow);   // called with #history (bookmark, reload)

// --- Settings (1.11.0) ---
const S = $('settings');
function checkList(target, list, chosen, valueId) {
  target.textContent = '';
  list.forEach((x, i) => {
    const l = document.createElement('label'); l.className = 'check-row';
    const c = document.createElement('input'); c.type = 'checkbox'; c.value = x.name; c.checked = chosen.includes(x.name); c.id = `${target.id}-${i}`;
    c.onchange = () => checkCount(target, valueId);
    l.append(c, ' ', x.name.replace(/^Anycubic /, '')); target.appendChild(l);
  });
  checkCount(target, valueId);
}
function checkCount(target, valueId) { setText(valueId, `· ${t('settings.selected', { n: num(target.querySelectorAll('input:checked').length) })}`); }
function selectList(sel, list, value) {
  sel.textContent = '';
  list.forEach((x) => { const o = document.createElement('option'); o.value = x.name; o.textContent = x.name.replace(/^Anycubic /, ''); o.selected = x.name === value; sel.appendChild(o); });
}
// Printer list (1.12.0): rows with name and IP; field ids printers-<n>-name/-ip from the server
function printerRow(d, n) {
  const box = document.createElement('div'); box.className = 'printer-row'; box.dataset.id = d.id || '';
  box.setAttribute('role', 'group'); box.setAttribute('aria-labelledby', `s-p-${n}-title`);
  const h = document.createElement('h3'); h.id = `s-p-${n}-title`; h.textContent = t('settings.printerN', { n: n + 1 });
  const ln = document.createElement('label'); ln.htmlFor = `s-p-${n}-name`; ln.textContent = t('settings.name');
  const iname = document.createElement('input'); iname.id = `s-p-${n}-name`; iname.maxLength = 40; iname.value = d.name || ''; iname.autocomplete = 'off';
  const li = document.createElement('label'); li.htmlFor = `s-p-${n}-ip`; li.textContent = t('settings.ip');
  const ip = document.createElement('input'); ip.id = `s-p-${n}-ip`; ip.inputMode = 'url'; ip.autocomplete = 'off'; ip.spellcheck = false; ip.placeholder = t('settings.ipPlaceholder'); ip.value = d.ip || '';
  ip.setAttribute('aria-describedby', `s-ip-note s-p-${n}-test-text`);
  const row = document.createElement('div'); row.className = 'field-row';
  const test = document.createElement('button'); test.type = 'button'; test.textContent = t('settings.test');
  const del = document.createElement('button'); del.type = 'button'; del.textContent = t('settings.remove'); del.setAttribute('aria-label', t('settings.removeN', { n: n + 1 }));
  const tt = document.createElement('p'); tt.id = `s-p-${n}-test-text`; tt.className = 'note'; tt.setAttribute('role', 'status');
  test.onclick = async () => {
    if (test.getAttribute('aria-disabled') === 'true') return;
    test.setAttribute('aria-disabled', 'true'); tt.textContent = t('settings.testing');
    try {
      const r = await api('/api/settings/test', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ip: ip.value.trim() }) });
      tt.textContent = t('settings.answer', { model: r.model || t('settings.modelId', { id: r.model_id }) }) + (r.supported ? '' : ' · ' + t('settings.unsupported')) + (r.lan_mode ? '' : ' · ' + t('settings.cloudMode'));
      if (!iname.value.trim() && r.model) iname.value = r.model;
    } catch (e) { tt.textContent = e.message; }
    test.removeAttribute('aria-disabled');
  };
  del.onclick = () => {
    const data = printersFromForm().filter((_, i) => i !== n);
    printersDraw(data);
    const target = $(`s-p-${Math.min(n, data.length - 1)}-name`) || $('s-printer-add'); target.focus();
    $('s-status').textContent = t('settings.removed', { n: n + 1 });
  };
  row.append(ip, test);
  box.append(h, ln, iname, li, row, tt, del);
  return box;
}
function printersDraw(list) {
  const target = $('s-printers'); target.textContent = '';
  list.forEach((d, n) => target.appendChild(printerRow(d, n)));
  $('s-printer-add').hidden = list.length >= 8;
}
function printersFromForm() {
  return [...$('s-printers').querySelectorAll('.printer-row')].map((box, n) => ({ id: box.dataset.id || null, name: $(`s-p-${n}-name`).value.trim(), ip: $(`s-p-${n}-ip`).value.trim() }));
}
$('s-printer-add').onclick = () => {
  const data = printersFromForm(); data.push({ id: null, name: data.length ? '' : 'Kobra S1', ip: '' });
  printersDraw(data); $(`s-p-${data.length - 1}-name`).focus();
};
const S_FIELD = { poll_printing_s: 's-poll-printing', poll_idle_s: 's-poll-idle', keep_jobs: 's-keep', language: 's-language',
  drying_temp_pla: 's-dry-pla', drying_temp_petg: 's-dry-petg', drying_temp_other: 's-dry-other', drying_hours: 's-dry-hours',
  auto_dry_humidity: 's-dry-auto', auto_dry_lock_h: 's-dry-lock', price_per_kg: 's-price', currency: 's-currency',
  default_quality: 's-def-quality', default_material: 's-def-material', visible_qualities: 's-quality', visible_materials: 's-material' };
function fieldError(field) {
  S.querySelectorAll('[aria-invalid]').forEach((x) => { x.removeAttribute('aria-invalid'); x.setAttribute('aria-describedby', (x.getAttribute('aria-describedby') || '').replace(/\s*s-status/, '').trim()); });
  const id = field && (S_FIELD[field] || (/^printers-\d+-(name|ip)$/.test(field) ? 's-' + field.replace('printers-', 'p-') : field === 'printers' ? 's-printer-add' : null));
  if (!id || !$(id)) return null;
  const el = $(id);
  const d = el.closest('details'); if (d) d.open = true;
  el.setAttribute('aria-invalid', 'true');
  el.setAttribute('aria-describedby', `${el.getAttribute('aria-describedby') || ''} s-status`.trim());
  return el.matches('input, select') ? el : el.querySelector('input');
}
$('s-open').onclick = async () => {
  $('s-status').textContent = ''; fieldError(null);
  let d;
  try { d = await api('/api/settings'); } catch (e) { alert(t('settings.loadFailed', { msg: e.message })); return; }
  const w = d.values;
  printersDraw(w.printers || []); $('s-poll-printing').value = w.poll_printing_s; $('s-poll-idle').value = w.poll_idle_s; $('s-keep').value = w.keep_jobs;
  $('s-language').value = w.language || 'auto';
  $('s-dry-pla').value = w.drying_temp_pla; $('s-dry-petg').value = w.drying_temp_petg; $('s-dry-other').value = w.drying_temp_other; $('s-dry-hours').value = w.drying_hours;
  $('s-dry-auto').value = w.auto_dry_humidity; $('s-dry-lock').value = w.auto_dry_lock_h; $('s-price').value = w.price_per_kg; $('s-currency').value = w.currency;
  selectList($('s-def-quality'), options.quality, w.default_quality);
  selectList($('s-def-material'), options.material, w.default_material);
  checkList($('s-quality'), options.quality, w.visible_qualities, 's-quality-value');
  checkList($('s-material'), options.material, w.visible_materials, 's-material-value');
  S.showModal();
};
$('s-close').onclick = () => S.close();
$('s-cancel').onclick = () => S.close();
$('s-form').onsubmit = async (ev) => {
  ev.preventDefault();
  // keep the previous order, append newly ticked ones at the end
  const ticked = (id, old) => { const on = [...$(id).querySelectorAll('input:checked')].map((c) => c.value); return [...old.filter((x) => on.includes(x)), ...on.filter((x) => !old.includes(x))]; };
  const e0 = options.settings || {};
  const data = { printers: printersFromForm(), poll_printing_s: Number($('s-poll-printing').value), poll_idle_s: Number($('s-poll-idle').value),
    keep_jobs: Number($('s-keep').value), default_quality: $('s-def-quality').value, default_material: $('s-def-material').value,
    visible_qualities: ticked('s-quality', e0.visible_qualities || []), visible_materials: ticked('s-material', e0.visible_materials || []),
    language: $('s-language').value,
    drying_temp_pla: Number($('s-dry-pla').value), drying_temp_petg: Number($('s-dry-petg').value),
    drying_temp_other: Number($('s-dry-other').value), drying_hours: Number($('s-dry-hours').value),
    auto_dry_humidity: Number($('s-dry-auto').value), auto_dry_lock_h: Number($('s-dry-lock').value),
    price_per_kg: $('s-price').value === '' ? 0 : Number($('s-price').value.replace(',', '.')), currency: $('s-currency').value };
  const s = $('s-save');
  if (s.getAttribute('aria-disabled') === 'true') return;
  s.setAttribute('aria-disabled', 'true'); $('s-status').textContent = ''; fieldError(null);
  try {
    const r = await api('/api/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) });
    options.settings = r.values;
    printerList = (r.values.printers || []).map((d) => ({ id: d.id, name: d.name })); options.has_printer = printerList.length > 0;
    if (!printerList.some((d) => d.id === printerId)) { printerId = (printerList[0] || {}).id || ''; store.set('printer', printerId); }
    allState = {}; spoolsTime = 0;
    setLanguage(r.values.language);   // draws everything in the new language (without reload)
    profilesShow(false); overviewDraw();
    S.close(); $('s-open').focus(); $('announce').textContent = t('settings.saved'); printerPoll();
  } catch (e) {
    const err = e.data && e.data.error;
    $('s-status').textContent = t('settings.notSaved', { msg: e.message });
    const f = fieldError(err && err.field);
    if (f) f.focus();
  }
  s.removeAttribute('aria-disabled');
};
