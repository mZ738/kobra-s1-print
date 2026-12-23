import * as THREE from 'three';
import { STLLoader } from 'three/addons/loaders/STLLoader.js';
import { ThreeMFLoader } from 'three/addons/loaders/3MFLoader.js';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { unzipSync, strFromU8 } from 'three/addons/libs/fflate.module.js';

const $ = (id) => document.getElementById(id);
// Sichtbare Materialien und Qualitaeten kommen seit 1.11.0 aus den Einstellungen (/api/optionen -> einstellungen)
const auswahl = { qualitaet: null, material: null, drehung: 0, stuetzen: 'aus' };
let datei = null;
let aktJob = null;
let optionen = null;
let druckerDa = false;
let aceFaecher = [];
let spulen = [];
let farbKey = '';
let aktivesFach = null;
let gewaehltesFach = (() => { try { const v = localStorage.getItem('fach'); return v === null ? null : Number(v); } catch { return null; } })();

// --- Mehrere Drucker, mehrere ACE-Einheiten (1.12.0) ---
let druckerListe = [];
let druckerId = (() => { try { return localStorage.getItem('drucker') || ''; } catch { return ''; } })();
let aceEinheiten = 1;
// Drucker-bezogene Pfade tragen die Kennung des gewaehlten Druckers
function dq(pfad, id = druckerId) { return id ? `${pfad}${pfad.includes('?') ? '&' : '?'}d=${encodeURIComponent(id)}` : pfad; }
// Fachnummer ab 0 ueber alle Einheiten: Einheit * 4 + Fach
function fachName(i) { i = Number(i); return (aceEinheiten > 1 || i >= 4) ? `ACE ${Math.floor(i / 4) + 1} · Fach ${(i % 4) + 1}` : `Fach ${i + 1}`; }
function fachKurz(i) { i = Number(i); return (aceEinheiten > 1 || i >= 4) ? `${Math.floor(i / 4) + 1}.${(i % 4) + 1}` : String(i + 1); }
function druckerName(id = druckerId) { return (druckerListe.find((d) => d.id === id) || {}).name || ''; }

async function api(pfad, opt = {}) {
  const r = await fetch(pfad, opt);
  let j = {};
  try { j = await r.json(); } catch { /* leer */ }
  if (!r.ok) { const e = new Error(j.fehler || `HTTP ${r.status}`); e.daten = j; throw e; }
  return j;
}

// --- Auswahlknoepfe ---
function waehlen(gruppe, id) {
  document.querySelectorAll(`[data-gruppe="${gruppe}"]`).forEach((b) => {
    const an = b.dataset.id === id; b.setAttribute('aria-checked', an ? 'true' : 'false');
    // Eine gewaehlte Option darf nie eingeklappt verborgen sein (1.10.1)
    const d = b.closest('details'); if (an && d && !d.open) d.open = true;
  });
  auswahl[gruppe] = id;
  pruefen();
}
// Qualitaet: drei Stufen sichtbar, die uebrigen unter "Weitere Qualitaeten"
const QUALI_NAME = { '0.12mm Standard': 'Fein · 0,12 mm', '0.20mm Standard': 'Standard · 0,20 mm', '0.28mm Standard': 'Schnell · 0,28 mm' };
function knopf(ziel, eintrag, gruppe, text) {
  const b = document.createElement('button');
  b.type = 'button'; b.className = 'wahl'; b.setAttribute('role', 'radio'); b.setAttribute('aria-checked', 'false');
  b.textContent = text || eintrag.name.replace(/^Anycubic /, '');
  b.dataset.gruppe = gruppe; b.dataset.id = eintrag.id;
  b.onclick = () => waehlen(gruppe, eintrag.id);
  ziel.appendChild(b);
}
document.querySelectorAll('#drehung .wahl').forEach((b) => {
  b.onclick = () => {
    document.querySelectorAll('#drehung .wahl').forEach((x) => x.setAttribute('aria-checked', x === b ? 'true' : 'false'));
    auswahl.drehung = Number(b.dataset.wert); anpassenText();
  };
});
document.querySelectorAll('#stuetzen .wahl').forEach((b) => { b.onclick = () => stuetzenSetzen(b.dataset.wert); });
function stuetzenSetzen(w) { document.querySelectorAll('#stuetzen .wahl').forEach((x) => x.setAttribute('aria-checked', x.dataset.wert === w ? 'true' : 'false')); auswahl.stuetzen = w; }
const STUETZEN_NAME = { aus: 'ohne Stützen', baum: 'Stützen „Baum“', normal: 'Stützen „Normal“' };
function drehungSetzen(w) { document.querySelectorAll('#drehung .wahl').forEach((x) => x.setAttribute('aria-checked', Number(x.dataset.wert) === w ? 'true' : 'false')); auswahl.drehung = w; anpassenText(); }
// Titelzeile von "Anpassen" zeigt die aktuellen Werte, damit nichts Geaendertes verborgen bleibt (1.10.1)
function anpassenText() {
  const g = Number($('groesse').value) || 100, k = Number($('kopien').value) || 1, v = $('vorlage').value;
  $('anpassen-wert').textContent = `· ${g} % · Drehen ${auswahl.drehung ? auswahl.drehung + '°' : 'Auto'} · ${k} ${k === 1 ? 'Kopie' : 'Kopien'}${v ? ' · Vorlage „' + v + '“' : ''}`;
  $('k-anpassen').classList.toggle('geaendert', g !== 100 || k !== 1 || auswahl.drehung !== 0 || !!v);
}
$('groesse').addEventListener('input', anpassenText);
$('kopien').addEventListener('input', anpassenText);

// Knoepfe fuer Qualitaet und Material nach den Einstellungen bauen (1.11.0). vorwahl=true setzt die Vorauswahl,
// sonst bleibt die aktuelle Wahl stehen (nach dem Speichern der Einstellungen).
function profileZeigen(vorwahl) {
  const e = optionen.einstellungen || {};
  const sichtQ = e.qualitaeten_sichtbar || [], sichtM = e.materialien_sichtbar || [];
  ['qualitaet', 'qualitaet-mehr', 'material', 'material-mehr'].forEach((id) => { $(id).textContent = ''; });
  const qs = [...optionen.qualitaet].sort((a, b) => (sichtQ.indexOf(a.name) + 1 || 99) - (sichtQ.indexOf(b.name) + 1 || 99));
  qs.forEach((q) => (sichtQ.includes(q.name) ? knopf($('qualitaet'), q, 'qualitaet', QUALI_NAME[q.name]) : knopf($('qualitaet-mehr'), q, 'qualitaet')));
  $('k-qual-mehr').hidden = !$('qualitaet-mehr').children.length;
  const ms = [...optionen.material].sort((a, b) => (sichtM.indexOf(a.name) + 1 || 99) - (sichtM.indexOf(b.name) + 1 || 99));
  ms.forEach((m) => knopf(sichtM.includes(m.name) ? $('material') : $('material-mehr'), m, 'material'));
  $('k-mat-mehr').hidden = !$('material-mehr').children.length;
  const finde = (liste, name) => liste.find((x) => x.name === name);
  const q = (!vorwahl && auswahl.qualitaet) || (finde(optionen.qualitaet, e.standard_qualitaet) || optionen.qualitaet.find((x) => /0\.20mm Standard/.test(x.name)) || optionen.qualitaet[0]).id;
  const m = (!vorwahl && auswahl.material) || (finde(optionen.material, e.standard_material) || finde(optionen.material, 'Anycubic PLA+') || optionen.material[0]).id;
  waehlen('qualitaet', q); waehlen('material', m);
}

async function laden() {
  optionen = await api('/api/optionen');
  druckerDa = optionen.drucker;
  druckerListe = optionen.drucker_liste || [];
  if (!druckerListe.some((d) => d.id === druckerId)) druckerId = (druckerListe[0] || {}).id || '';
  wahlZeichnen();
  profileZeigen(true);
  const fuss = $('fuss'), quelle = document.createElement('a');
  quelle.href = optionen.quelle; quelle.target = '_blank'; quelle.rel = 'noopener';
  quelle.textContent = 'Quellcode auf GitHub ↗'; quelle.setAttribute('aria-label', 'Quellcode auf GitHub (öffnet einen neuen Tab)');
  fuss.textContent = [`Kobra S1 Print ${optionen.version}`, optionen.slicer ? `Slicer Next ${optionen.slicer}` : '', String(optionen.duese || '').replace(/^Anycubic /, ''), ''].filter((x, i, a) => x || i === a.length - 1).join(' · ');
  fuss.append(quelle, ' · MIT-Lizenz · kein Produkt von Anycubic');
  await vorlagenLaden(); anpassenText(); await verlaufLaden(); druckerAbfragen();
}

// --- Vorlagen ---
let vorlagen = {};
async function vorlagenLaden() {
  vorlagen = await api('/api/vorlagen');
  const s = $('vorlage'); s.length = 1;
  Object.keys(vorlagen).sort().forEach((n) => s.add(new Option(n, n)));
}
$('vorlage').onchange = () => {
  const v = vorlagen[$('vorlage').value]; if (!v) return;
  if (v.qualitaet) waehlen('qualitaet', v.qualitaet);
  if (v.material) waehlen('material', v.material);
  $('groesse').value = v.groesse; $('kopien').value = v.kopien; drehungSetzen(v.drehung); stuetzenSetzen(v.stuetzen || 'aus');
  anpassenText();
};
$('vorlage-speichern').onclick = async () => {
  const name = prompt('Name der Vorlage', $('vorlage').value || ''); if (!name) return;
  vorlagen = await api('/api/vorlagen', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, ...auswahl, groesse: $('groesse').value, kopien: $('kopien').value }) });
  await vorlagenLaden(); $('vorlage').value = name; anpassenText();
};
$('vorlage-loeschen').onclick = async () => {
  const name = $('vorlage').value; if (!name) return;
  await api('/api/vorlagen', { method: 'DELETE', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name }) });
  await vorlagenLaden(); anpassenText();
};

// --- 3D-Ansicht ---
let renderer, scene, camera, controls, mesh;
function ansichtAufbauen() {
  const el = $('ansicht'); el.hidden = false;
  if (renderer) return;
  scene = new THREE.Scene();
  camera = new THREE.PerspectiveCamera(45, el.clientWidth / el.clientHeight, 0.1, 5000);
  renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(window.devicePixelRatio); renderer.setSize(el.clientWidth, el.clientHeight);
  el.appendChild(renderer.domElement);
  scene.add(new THREE.HemisphereLight(0xffffff, 0x888888, 2.2));
  const licht = new THREE.DirectionalLight(0xffffff, 1.4); licht.position.set(1, 2, 3); scene.add(licht);
  const bett = new THREE.GridHelper(250, 25, 0x888888, 0xcccccc); bett.rotation.x = Math.PI / 2; scene.add(bett); // 250 x 250 mm
  controls = new OrbitControls(camera, renderer.domElement);
  const schleife = () => { controls.update(); renderer.render(scene, camera); requestAnimationFrame(schleife); };
  schleife();
  new ResizeObserver(() => { camera.aspect = el.clientWidth / el.clientHeight; camera.updateProjectionMatrix(); renderer.setSize(el.clientWidth, el.clientHeight); }).observe(el);
}
const BETT_MITTE = 125; // Kobra S1: Bett 250 x 250 mm, Slicer-Koordinaten 0..250
function zeigen(objekt, name, aufBett = false) {
  if (mesh) scene.remove(mesh);
  mesh = objekt;
  const box = new THREE.Box3().setFromObject(mesh);
  const g = box.getSize(new THREE.Vector3()); const m = box.getCenter(new THREE.Vector3());
  // Hochgeladen: mittig aufs Raster. Wie gedruckt: echte Bettposition, Raster-Mitte = 125/125
  if (aufBett) mesh.position.set(-BETT_MITTE, -BETT_MITTE, 0); else mesh.position.sub(new THREE.Vector3(m.x, m.y, box.min.z));
  scene.add(mesh);
  const mx = aufBett ? m.x - BETT_MITTE : 0; const my = aufBett ? m.y - BETT_MITTE : 0;
  const d = Math.max(g.x, g.y, g.z) * 2.2 || 100;
  camera.up.set(0, 0, 1); camera.position.set(mx + d, my - d, d * 0.8); controls.target.set(mx, my, g.z / 2);
  // grobe Vorwarnung (ohne Drehung); verbindlich prueft der Server vor dem Slicen gegen den Bauraum aus dem Profil
  const zuGross = !aufBett && Math.max(g.x, g.y, g.z) * (Number($('groesse').value) || 100) / 100 > 245;
  $('ablage-text').textContent = `${name}${aufBett ? ' · wie gedruckt' : ''} · ${g.x.toFixed(0)} × ${g.y.toFixed(0)} × ${g.z.toFixed(0)} mm${zuGross ? ' · größer als das Bett, Verkleinern wird vor dem Slicen abgefragt' : ''}`;
}
// Modellfarbe = Farbe des gewaehlten ACE-Fachs (sonst passt die Anzeige nicht zur Spule),
// sonst Filamentfarbe des Auftrags, sonst Blau
function modellFarbe(j) {
  const fach = aceFaecher.find((a) => a.index === gewaehltesFach);
  const sp = spulen.find((x) => x.fach === gewaehltesFach);
  const f = (fach && fach.farbe) || (sp && sp.farbe) || (j && j.filamente && j.filamente[0] && j.filamente[0].farbe) || '';
  return /^#[0-9a-f]{6}$/i.test(f) ? f : '#3b82f6';
}
function farbeSetzen() {
  if (!mesh) return;
  // Hochgeladene 3MF mit Farbe je Teil: Kind i der Gruppe = Build-Eintrag i (3MFLoader legt sie in dieser Reihenfolge an)
  if (mesh.userData.teile && mf && mf.art === 'teile' && !$('mehrfarb').hidden) {
    mesh.children.forEach((kind, i) => {
      const t = mf.teile[i]; const c = t ? fachFarbe(mfFach(t.id)) : modellFarbe(ansichtJob);
      kind.traverse((k) => { if (k.isMesh) k.material.color.set(c); });
    });
    return;
  }
  mesh.traverse((k) => { if (k.isMesh) k.material.color.set(modellFarbe(ansichtJob)); });
}
async function modellAnzeigen(daten, name, aufBett = false) {
  ansichtAufbauen();
  const mat = new THREE.MeshStandardMaterial({ color: modellFarbe(ansichtJob), roughness: 0.6, metalness: 0.05 });
  const n = aufBett ? 'gedruckt.stl' : name.toLowerCase();
  try {
    if (n.endsWith('.stl')) zeigen(new THREE.Mesh(new STLLoader().parse(daten), mat), name, aufBett);
    else if (n.endsWith('.3mf')) {
      const gr = new ThreeMFLoader().parse(daten);
      gr.children.forEach((kind) => { const m = mat.clone(); kind.traverse((k) => { if (k.isMesh) k.material = m; }); });
      gr.userData.teile = true; zeigen(gr, name); farbeSetzen();
    }
    else $('ablage-text').textContent = `${name} (keine 3D-Vorschau für OBJ)`;
  } catch { $('ablage-text').textContent = `${name} – Vorschau nicht möglich, Slicen geht trotzdem`; }
}

// Umschalter "Hochgeladen / Wie gedruckt": ansichtJob = Auftrag, dessen Lage gezeigt werden kann
let ansichtJob = null;
function ansichtWahlSetzen(wert) {
  document.querySelectorAll('#ansicht-wahl .wahl').forEach((b) => b.setAttribute('aria-checked', String(b.dataset.wert === wert)));
}
async function ansichtZeigen(wert) {
  if (!ansichtJob) return;
  ansichtWahlSetzen(wert);
  const j = ansichtJob;
  if (wert === 'gedruckt') {
    const r = await fetch(`/api/jobs/${j.job}/gedruckt`);
    if (r.ok) { if (ansichtJob === j) modellAnzeigen(await r.arrayBuffer(), j.modell, true); return; }
    ansichtWahlSetzen('hochgeladen'); $('ablage-text').textContent = `${j.modell} – Lage nach dem Slicen nicht lesbar, zeige das hochgeladene Modell`;
  }
  if (wert === 'hochgeladen' && datei && datei.name === j.modell && aktJob === j) { modellAnzeigen(await datei.arrayBuffer(), datei.name); return; }
  const r = await fetch(`/api/jobs/${j.job}/modell`); if (r.ok && ansichtJob === j) modellAnzeigen(await r.arrayBuffer(), j.modell);
}
function ansichtFuerJob(j) {
  ansichtJob = j; $('ansicht-wahl').hidden = false; $('ansicht-hinweis').hidden = false;
  return ansichtZeigen('gedruckt');
}
document.querySelectorAll('#ansicht-wahl .wahl').forEach((b) => { b.onclick = () => ansichtZeigen(b.dataset.wert); });

function verkleinertText(v) {
  const m = v.masse_mm.map((x) => Math.round(x)).join(' × ');
  return `Zu groß für das Bett (${m} mm bei ${v.von} %, Bauraum ${v.bauraum_mm.join(' × ')} mm): automatisch auf ${v.auf} % verkleinert.`;
}

// --- Empfehlung aus einer 3MF ---
// Liest Metadata/project_settings.config (BambuStudio/Orca/Slicer Next) im Browser und sucht die passende S1-Stufe.
function rgb(hex) { const m = /^#?([0-9a-f]{6})/i.exec(hex || ''); if (!m) return null; const n = parseInt(m[1], 16); return [n >> 16, (n >> 8) & 255, n & 255]; }
function dateiEmpfehlung(daten) {
  let ps;
  try {
    const z = unzipSync(new Uint8Array(daten), { filter: (f) => f.name === 'Metadata/project_settings.config' });
    const roh = z['Metadata/project_settings.config']; if (!roh) return null;
    ps = JSON.parse(strFromU8(roh));
  } catch { return null; }
  const erst = (v) => (Array.isArray(v) ? v[0] : v);
  const lh = parseFloat(ps.layer_height); const hq = /high quality/i.test(ps.print_settings_id || '');
  const stufen = (optionen?.qualitaet || []).map((q) => ({ q, lh: parseFloat(q.name), hq: /high quality/i.test(q.name) }));
  let stufe = null;
  if (lh) {
    const gleich = stufen.filter((s) => Math.abs(s.lh - lh) < 0.001);
    stufe = gleich.find((s) => s.hq === hq) || gleich.find((s) => !s.hq) || gleich[0]
      || stufen.filter((s) => !s.hq).sort((a, b) => Math.abs(a.lh - lh) - Math.abs(b.lh - lh))[0] || null;
  }
  // Fach mit der naechsten Farbe zur Filamentfarbe des Erstellers
  const ziel = rgb(erst(ps.filament_colour)); let fach = null;
  if (ziel) {
    let best = Infinity;
    aceFaecher.forEach((a) => { const c = rgb(a.farbe); if (!c) return; const d = c.reduce((s, v, i) => s + (v - ziel[i]) ** 2, 0); if (d < best) { best = d; fach = a; } });
  }
  return { stufe, lh, hq, profil: ps.print_settings_id || '', stuetzen: String(ps.enable_support) === '1', stuetzenTyp: ps.support_type || '',
           rand: ps.brim_type || '', randBreite: parseFloat(ps.brim_width) || 0, filament: erst(ps.filament_type) || '', farbe: erst(ps.filament_colour) || '', fach };
}
function empfehlungZeigen(e) {
  const box = $('empfehlung'); box.hidden = !e; if (!e) return;
  const zeilen = [];
  zeilen.push(`Der Ersteller druckte mit „${e.profil.split(' @')[0] || '?'}“${/@/.test(e.profil) ? ' (' + e.profil.split('@')[1].replace(/ 0\.\d nozzle.*$/, '').trim() + ')' : ''}, ${e.filament || 'Filament ?'}${e.farbe ? ' ' + e.farbe : ''}, ${e.stuetzen ? 'mit Stützen (' + e.stuetzenTyp + ')' : 'ohne Stützen'}${e.randBreite ? ', Rand ' + e.randBreite + ' mm' : ''}.`);
  const vorschlag = [];
  if (e.stufe) vorschlag.push(`Qualität „${e.stufe.q.name}“` + (e.hq && !e.stufe.hq ? ' (diese Schichthöhe gibt es für den S1 nur als Standard)' : ''));
  if (e.fach) vorschlag.push(`${fachName(e.fach.index)} (${e.fach.typ || '?'}, Farbe am nächsten an ${e.farbe})`);
  // Stuetzen wie beim Ersteller (1.8.0): tree* -> Baum, sonst Normal; ohne Stuetzen -> aus
  const stuetzen = e.stuetzen ? (/^tree/i.test(e.stuetzenTyp) ? 'baum' : 'normal') : 'aus';
  vorschlag.push(STUETZEN_NAME[stuetzen]);
  if (vorschlag.length) zeilen.push('Empfehlung: ' + vorschlag.join(', ') + '.');
  if (e.stuetzen && /manual/i.test(e.stuetzenTyp)) zeilen.push('Hinweis: Der Ersteller hat Stützen von Hand gesetzt. Die App setzt sie automatisch überall, wo der Slicer sie braucht.');
  if (e.randBreite > 5) zeilen.push(`Rand: Das S1-Profil setzt automatisch einen Rand von 5 mm, nicht ${e.randBreite} mm.`);
  $('empfehlung-text').textContent = zeilen.join(' ');
  const k = $('empfehlung-uebernehmen'); k.hidden = !vorschlag.length;
  k.onclick = () => { if (e.stufe) waehlen('qualitaet', e.stufe.q.id); if (e.fach) fachWaehlen(e.fach.index); stuetzenSetzen(stuetzen); k.textContent = 'Übernommen'; k.disabled = true; };
  k.textContent = 'Übernehmen'; k.disabled = false;
}

// --- Mehrfarbig (1.10.0) ---
// art "teile": 3MF mit mehreren Teilen, je Teil ein ACE-Fach (Standard: das oben gewaehlte). art "datei": die 3MF bringt
// eigene Farben mit (bemalt oder Teile mit eigenem Filament), je Farbe das aehnlichste Fach. Sonst einfarbig wie bisher.
let mf = null;
function dateiTeile(daten) {
  let z;
  try {
    z = unzipSync(new Uint8Array(daten), { filter: (f) => /^3D\/.+\.model$/i.test(f.name) || f.name === 'Metadata/model_settings.config' || f.name === 'Metadata/project_settings.config' });
  } catch { return null; }
  const haupt = z['3D/3dmodel.model']; if (!haupt) return null;
  const text = strFromU8(haupt);
  const objNamen = {};
  for (const m of text.matchAll(/<object\s[^>]*>/g)) {
    const id = /\sid="(\d+)"/.exec(m[0]); const n = /\sname="([^"]*)"/.exec(m[0]);
    if (id && n) objNamen[id[1]] = n[1];
  }
  const items = [...text.matchAll(/<item\s[^>]*objectid="(\d+)"/g)].map((m) => m[1]);
  const bemalt = Object.keys(z).some((n) => n.endsWith('.model') && /(paint_color|mmu_segmentation)="/.test(strFromU8(z[n])));
  const namen = {}; const benutzt = new Set();
  if (z['Metadata/model_settings.config']) {
    try {
      const doc = new DOMParser().parseFromString(strFromU8(z['Metadata/model_settings.config']), 'application/xml');
      doc.querySelectorAll('object').forEach((o) => {
        o.querySelectorAll(':scope > metadata').forEach((md) => { if (md.getAttribute('key') === 'name') namen[o.getAttribute('id')] = md.getAttribute('value'); });
        o.querySelectorAll('metadata[key="extruder"]').forEach((md) => benutzt.add(Number(md.getAttribute('value')) || 1));
      });
    } catch { /* ohne Namen */ }
  }
  let farben = [];
  try { const ps = JSON.parse(strFromU8(z['Metadata/project_settings.config'])); farben = Array.isArray(ps.filament_colour) ? ps.filament_colour : []; } catch { /* keine */ }
  if (bemalt) farben.forEach((_, i) => benutzt.add(i + 1));
  if (!benutzt.size) benutzt.add(1);
  const teile = items.map((id, i) => ({ id, name: namen[id] || objNamen[id] || `Teil ${i + 1}` }));
  if (farben.length > 1 && benutzt.size > 1) {
    return { art: 'datei', teile, farben, benutzt: [...benutzt].filter((i) => i <= farben.length).sort((a, b) => a - b), bemalt, wahl: {} };
  }
  return teile.length > 1 ? { art: 'teile', teile, wahl: {} } : null;
}
function naechstesFach(hex) {
  const ziel = rgb(hex); if (!ziel) return null; let best = Infinity; let fach = null;
  spulen.filter((sp) => sp.belegt).forEach((sp) => { const c = rgb(sp.farbe); if (!c) return; const d = c.reduce((s, v, i) => s + (v - ziel[i]) ** 2, 0); if (d < best) { best = d; fach = sp.fach; } });
  return fach;
}
function fachFarbe(fach) {
  const sp = spulen.find((x) => x.fach === fach); const a = aceFaecher.find((x) => x.index === fach);
  const f = (sp && sp.farbe) || (a && a.farbe) || ''; return /^#[0-9a-f]{6}$/i.test(f) ? f.toUpperCase() : '#808080';
}
function fachMaterial(fach) {
  const sp = spulen.find((x) => x.fach === fach);
  const m = sp && sp.material && optionen && optionen.material.find((x) => x.name.replace(/^Anycubic /, '').split(' @')[0].toUpperCase() === sp.material.toUpperCase() && /^Anycubic /.test(x.name));
  return m ? m.id : auswahl.material;
}
// Fach je Schluessel (Teil-ID bzw. Filamentnummer der Datei); ohne eigene Wahl: Datei -> aehnlichstes Fach, Teil -> oben gewaehltes
function mfFach(k) {
  if (mf.wahl[k] !== undefined) return mf.wahl[k];
  if (mf.art === 'datei') { const f = naechstesFach(mf.farben[k - 1]); if (f !== null) return f; }
  return gewaehltesFach;
}
function mfFaecherBenutzt() {
  return [...new Set(mf.art === 'teile' ? mf.teile.map((t) => mfFach(t.id)) : mf.benutzt.map((k) => mfFach(k)))].filter((f) => f !== null);
}
function mehrfarbZeichnen() {
  const box = $('mehrfarb'); const belegt = spulen.filter((sp) => sp.belegt);
  box.hidden = !mf || !belegt.length || gewaehltesFach === null; if (box.hidden) return;
  const ziel = $('mehrfarb-zeilen'); ziel.textContent = '';
  const schluessel = mf.art === 'teile' ? mf.teile.map((t) => ({ k: t.id, name: t.name })) : mf.benutzt.map((k) => ({ k, name: `Farbe ${k} der Datei`, farbe: mf.farben[k - 1] }));
  $('mehrfarb-titel').textContent = mf.art === 'teile' ? 'Farbe je Teil' : 'Farben aus der Datei';
  schluessel.forEach(({ k, name, farbe }) => {
    const z = document.createElement('div'); z.className = 'zeile mf-zeile';
    const l = document.createElement('span'); l.className = 'mf-name';
    if (farbe) l.append(farbfleck(farbe), ' ');
    l.append(name);
    const g = document.createElement('div'); g.className = 'knoepfe'; g.setAttribute('role', 'radiogroup'); g.setAttribute('aria-label', `Fach für ${name}`);
    const akt = mfFach(k);
    belegt.forEach((sp) => {
      const b = document.createElement('button'); b.type = 'button'; b.className = 'wahl fach klein'; b.setAttribute('role', 'radio');
      b.setAttribute('aria-checked', String(sp.fach === akt)); b.setAttribute('aria-label', `${fachKurz(sp.fach)} (${fachName(sp.fach)}) für ${name}, ${sp.material}`);
      b.append(farbfleck(sp.farbe), fachKurz(sp.fach));
      b.onclick = () => { mf.wahl[k] = sp.fach; mehrfarbZeichnen(); farbeSetzen(); };
      g.appendChild(b);
    });
    z.append(l, g); ziel.appendChild(z);
  });
  const n = mfFaecherBenutzt().length;
  $('mehrfarb-text').textContent = mf.art === 'teile'
    ? (n > 1 ? `${n} Farben. Der Drucker wechselt in jeder Schicht, in der Teile verschiedener Farben liegen, die Farbe und spült dabei Filament aus. Das kostet Zeit und Material; beides steht nach dem Slicen im Ergebnis.`
      : 'Ohne Änderung druckt alles aus dem oben gewählten Fach. Ein Teil antippen, um es aus einem anderen Fach zu drucken.')
    : `Die Datei bringt ${mf.farben.length} Farben mit${mf.bemalt ? ' (bemalt)' : ''}. Jeder Farbe ist das Fach mit der ähnlichsten Spulenfarbe zugeordnet; zum Ändern antippen. Jeder Farbwechsel spült Filament aus, Zeit und Material stehen nach dem Slicen im Ergebnis.`;
  $('mehrfarb-einfarbig').hidden = !Object.keys(mf.wahl).length;
}
$('mehrfarb-einfarbig').onclick = () => { if (mf) { mf.wahl = {}; mehrfarbZeichnen(); farbeSetzen(); } };
// Formularfelder fuer /api/slicen; null = einfarbig wie bisher
function mfFormular() {
  if (!mf || $('mehrfarb').hidden) return null;
  if (mf.art === 'teile') {
    const faecher = mfFaecherBenutzt(); if (faecher.length < 2) return null;
    const teile = {}; mf.teile.forEach((t) => { teile[t.id] = faecher.indexOf(mfFach(t.id)) + 1; });
    return { filamente: faecher.map((f) => ({ fach: f, material: fachMaterial(f), farbe: fachFarbe(f) })), teile };
  }
  return { filamente: mf.farben.map((_, i) => { const f = mfFach(i + 1); return { fach: f, material: fachMaterial(f), farbe: fachFarbe(f) }; }), teile: null };
}

function pruefen() { $('slicen').disabled = !(datei && auswahl.qualitaet && auswahl.material); }

$('datei').addEventListener('change', async (e) => {
  datei = e.target.files[0] || null; $('ergebnis').hidden = true; $('druckdialog').hidden = true;
  ansichtJob = null; $('ansicht-wahl').hidden = true; $('ansicht-hinweis').hidden = true; empfehlungZeigen(null); mf = null;
  if (datei) {
    const daten = await datei.arrayBuffer();
    if (datei.name.toLowerCase().endsWith('.3mf')) { mf = dateiTeile(daten); empfehlungZeigen(dateiEmpfehlung(daten)); }
    modellAnzeigen(daten, datei.name);
  }
  mehrfarbZeichnen();
  pruefen();
});
const ablage = $('ablage');
ablage.addEventListener('dragover', (e) => { e.preventDefault(); ablage.classList.add('ueber'); });
ablage.addEventListener('dragleave', () => ablage.classList.remove('ueber'));
ablage.addEventListener('drop', (e) => {
  e.preventDefault(); ablage.classList.remove('ueber');
  if (e.dataTransfer.files[0]) { $('datei').files = e.dataTransfer.files; $('datei').dispatchEvent(new Event('change')); }
});

// --- Slicen ---
function ergebnisZeigen(j) {
  zurStartseite('ergebnis');   // nach dem Slicen: Fokus auf das Ergebnis
  aktJob = j;
  $('w-zeit').textContent = j.werte.druckzeit || '–';
  $('w-filament').textContent = j.werte.filament_g ? `${j.werte.filament_g} g` : '–';
  $('w-schichten').textContent = j.werte.schichten || '–';
  const wechsel = Number(j.werte.farbwechsel || 0);
  $('w-wechsel-feld').hidden = !wechsel; $('w-wechsel').textContent = wechsel ? String(wechsel) : '–';
  $('w-farben').hidden = !(j.farben && j.farben.length > 1);
  if (j.farben && j.farben.length > 1) {
    const g = (j.filamente || []).map((f) => `${fachName((j.farben[f.index] || {}).fach)}: ${Math.round(Number(f.gramm) || 0)} g`).join(' · ');
    $('w-farben').textContent = `${j.farben.length} Farben${g ? ' · ' + g : ''}. Die Gramm enthalten das beim Farbwechsel ausgespülte Filament.`;
  }
  $('herunterladen').href = `/api/jobs/${j.job}/datei`;
  $('ergebnis').hidden = false; $('ergebnis').classList.remove('auftauchen'); void $('ergebnis').offsetWidth; $('ergebnis').classList.add('auftauchen');
}
$('slicen').addEventListener('click', async () => {
  const fd = new FormData();
  fd.append('datei', datei); fd.append('qualitaet', auswahl.qualitaet); fd.append('material', auswahl.material);
  fd.append('groesse', $('groesse').value); fd.append('drehung', auswahl.drehung); fd.append('kopien', $('kopien').value); fd.append('stuetzen', auswahl.stuetzen);
  const farben = mfFormular();
  if (farben) { fd.append('filamente', JSON.stringify(farben.filamente)); if (farben.teile) fd.append('teile', JSON.stringify(farben.teile)); }
  $('slicen').disabled = true; $('ergebnis').hidden = true; $('slice-balken').hidden = false;
  $('status').textContent = 'Wird geslict … je nach Modell einige Sekunden bis Minuten.';
  try {
    let j;
    try { j = await api('/api/slicen', { method: 'POST', body: fd }); } catch (e) {
      const zg = e.daten && e.daten.zu_gross; if (!zg) throw e;
      const m = zg.masse_mm.map((x) => Math.round(x)).join(' × ');
      // Verkleinern nur nach Bestaetigung; sonst wird nicht geslict und es gibt nichts zu drucken
      if (!confirm(`Das Modell ist zu groß für das Bett (${m} mm bei ${zg.von} %, Bauraum ${zg.bauraum_mm.join(' × ')} mm).\n\nAuf ${zg.auf} % verkleinern und slicen?`)) {
        $('status').textContent = 'Nicht geslict: Das Modell ist größer als das Bett. Größe kleiner stellen oder das Verkleinern bestätigen.';
        return;
      }
      fd.set('verkleinern', '1'); $('status').textContent = `Wird auf ${zg.auf} % verkleinert und geslict …`;
      j = await api('/api/slicen', { method: 'POST', body: fd });
    }
    $('status').textContent = `Fertig in ${j.dauer_s} s.` + (j.verkleinert ? ` ${verkleinertText(j.verkleinert)}` : '');
    ergebnisZeigen(j); verlaufLaden(); ansichtFuerJob(j);
  } catch (e) { $('status').textContent = `Fehler: ${e.message}`; } finally { $('slice-balken').hidden = true; pruefen(); }
});

// --- Druckdialog ---
function druckDialog(j) {
  aktJob = j;
  $('druckdialog').dataset.drucker = druckerId;
  $('druckdialog').dataset.faecher = faecherKey();
  $('druckdialog').hidden = false; $('dd-bett').checked = false; $('dd-status').textContent = '';
  ['dd-nivellieren', 'dd-vibration', 'dd-fluss'].forEach((id) => { $(id).checked = false; }); kalibText(); $('k-kalib').open = false;
  $('dd-job').textContent = `${j.modell} · ${j.werte.druckzeit || ''} · ${j.werte.filament_g ? j.werte.filament_g + ' g' : ''}`;
  zurStartseite('dd-titel');   // "Nachdrucken" im Verlauf
  $('dd-drucker-zeile').hidden = druckerListe.length < 2;
  const sel = $('dd-drucker'); sel.textContent = '';
  druckerListe.forEach((d) => sel.add(new Option(d.name, d.id, false, d.id === druckerId)));
  const ziel = $('dd-ace'); ziel.textContent = '';
  if (aceFaecher.length && (j.filamente || []).length) {
    const h = document.createElement('h3'); h.textContent = 'ACE-Fächer'; ziel.appendChild(h);
    (j.filamente || []).forEach((f) => {
      const z = document.createElement('div'); z.className = 'zeile';
      const fl = document.createElement('span'); fl.className = 'farbe'; fl.style.background = f.farbe; fl.title = f.farbe;
      const l = document.createElement('label'); l.textContent = `Filament ${f.index + 1} (${f.typ})`;
      const s = document.createElement('select'); s.dataset.index = f.index; s.className = 'ace-wahl';
      s.add(new Option('ohne ACE', ''));
      aceFaecher.forEach((a) => s.add(new Option(`${fachName(a.index)}: ${a.typ || '?'} ${a.farbe || ''}`, a.index)));
      const passend = aceFaecher.find((a) => (a.typ || '').toUpperCase() === (f.typ || '').toUpperCase());
      const einzeln = (j.filamente || []).length === 1;
      const geplant = j.farben && j.farben[f.index] ? j.farben[f.index].fach : null;
      if (geplant !== null && aceFaecher.some((a) => a.index === geplant)) s.value = geplant; // beim Slicen je Farbe gewaehltes Fach (1.10.0)
      else if (einzeln && gewaehltesFach !== null && aceFaecher.some((a) => a.index === gewaehltesFach)) s.value = gewaehltesFach;
      else if (passend) s.value = passend.index;
      const w = document.createElement('span'); w.className = 'warnung';
      const restPruefen = () => {
        const sp = spulen.find((x) => x.fach === Number(s.value)); const bedarf = Number(f.gramm || (einzeln ? j.werte.filament_g : 0));
        w.textContent = sp && sp.rest_g !== undefined && bedarf && sp.rest_g < bedarf ? `Nur noch ${Math.round(sp.rest_g)} g, benötigt ${Math.round(bedarf)} g` : '';
      };
      s.onchange = restPruefen; restPruefen();
      z.append(fl, l, s, w); ziel.appendChild(z);
    });
  } else if (!druckerDa) {
    ziel.innerHTML = '<p class="leise">Drucker ist noch nicht angebunden – Drucken ist gesperrt.</p>';
  }
  ddPruefen();
  $('druckdialog').scrollIntoView({ behavior: sanft() });
}
const KALIB = [['dd-nivellieren', 'Bett'], ['dd-vibration', 'Vibration'], ['dd-fluss', 'Fluss']];
function kalibText() {
  const an = KALIB.filter(([id]) => $(id).checked).map(([, n]) => n);
  $('kalib-wert').textContent = '· ' + (an.length ? an.join(', ') : 'aus');
  $('k-kalib').classList.toggle('geaendert', an.length > 0);
}
KALIB.forEach(([id]) => $(id).addEventListener('change', kalibText));
function ddPruefen() { $('dd-start').disabled = !(druckerDa && $('dd-bett').checked && aktJob); }
$('dd-bett').onchange = ddPruefen;
// Anderer Drucker im Druckdialog: gilt auch fuer die Druckerkarte; Faecher und Bett-Bestaetigung neu
$('dd-drucker').onchange = async () => { await druckerWechseln($('dd-drucker').value); $('dd-drucker').focus(); };
$('druck-oeffnen').onclick = () => druckDialog(aktJob);
$('dd-abbruch').onclick = () => { $('druckdialog').hidden = true; };
$('dd-start').onclick = async () => {
  const ziel = $('druckdialog').dataset.drucker || druckerId;
  if (ziel !== druckerId) { druckDialog(aktJob); return; }   // Drucker inzwischen gewechselt: Dialog neu, Bett neu bestaetigen
  if (!confirm(druckerListe.length > 1 ? `Druck auf „${druckerName(ziel)}“ jetzt starten?` : 'Druck jetzt starten?')) return;
  const ace = {}; const aceFarbe = {};
  document.querySelectorAll('.ace-wahl').forEach((s) => { if (s.value !== '') ace[s.dataset.index] = Number(s.value); });
  aceFaecher.forEach((a) => { aceFarbe[a.index] = a.farbe; });
  $('dd-start').disabled = true; $('dd-status').textContent = 'Wird hochgeladen und gestartet …';
  try {
    await api(dq('/api/drucker/bett-frei', ziel), { method: 'POST' });
    const r = await api(`/api/jobs/${aktJob.job}/drucken`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ drucker: ziel, ace, ace_farbe: aceFarbe, kalibrierung: { nivellieren: $('dd-nivellieren').checked, vibration: $('dd-vibration').checked, fluss: $('dd-fluss').checked } }) });
    const t = r && r.trocknung;
    const tText = !t ? '' : t.ok ? (t.status === 'laeuft bereits' ? ' ACE-Trocknung lief schon und läuft weiter.' : ` ACE trocknet mit ${t.temp} °C für ${t.minuten / 60} h.`) : ` ACE-Trocknung nicht eingeschaltet: ${t.fehler}`;
    $('dd-status').textContent = (druckerListe.length > 1 ? `Druck auf ${druckerName(ziel)} gestartet.` : 'Druck gestartet.') + tText; verlaufLaden(); druckerAbfragen();
  } catch (e) { $('dd-status').textContent = `Fehler: ${e.message}`; ddPruefen(); }
};

// --- Verlauf ---
// Verbrauch je Druck steht seit 1.11.0 direkt am Verlaufseintrag
function verbrauchZeile(b) {
  const z = document.createElement('div'); z.className = 'verbrauch' + (b.offen ? ' offen-zeile' : ''); z.tabIndex = -1; z.dataset.buchung = b.id || '';
  const zeit = (b.zeit || '').replace(/^(\d{4})-(\d\d)-(\d\d) /, (_, y, m, d) => `${Number(d)}.${Number(m)}. `);
  const t = document.createElement('span');
  const faecher = Object.entries(b.gramm_je_fach || {});
  t.textContent = `Gedruckt ${zeit} · ${Math.round(b.gramm || 0)} g${druckerListe.length > 1 && b.drucker ? ' · ' + b.drucker : ''}`;
  z.appendChild(t);
  if (b.offen && b.drucker_id && b.drucker_id !== druckerId) {
    // Faecher gehoeren zu einem anderen Drucker: dort zuordnen
    const h = document.createElement('span'); h.className = 'warn-text'; h.textContent = ` · Fach unklar – zuordnen unter ${b.drucker || 'dem anderen Drucker'}`; z.appendChild(h);
  } else if (b.offen) {
    const h = document.createElement('span'); h.className = 'warn-text'; h.textContent = ' · Fach unklar'; z.appendChild(h);
    const k = document.createElement('div'); k.className = 'knoepfe zuordnen'; k.setAttribute('role', 'group'); k.setAttribute('aria-label', zeit ? `Verbrauch vom ${zeit.trim()} zuordnen` : 'Verbrauch ohne Datum zuordnen');
    spulen.filter((sp) => sp.belegt).forEach((sp) => {
      const x = document.createElement('button'); x.type = 'button'; x.textContent = fachName(sp.fach); x.dataset.rolle = `fach-${sp.fach}`;
      x.append(' ', farbfleck(sp.farbe));
      x.onclick = () => buchungZuordnen(b.id, sp.fach, zeit.trim());
      k.appendChild(x);
    });
    const n = document.createElement('button'); n.type = 'button'; n.textContent = 'Nicht aus dem ACE'; n.dataset.rolle = 'nicht-ace';
    n.onclick = () => buchungZuordnen(b.id, null, zeit.trim());
    k.appendChild(n); z.appendChild(k);
  } else if (b.ignoriert) {
    t.textContent += ' · nicht gezählt';
  } else {
    // Ohne Farbpunkt: Die Buchung kennt nur das Fach, nicht die damalige Spulenfarbe
    faecher.forEach(([f, g]) => {
      const c = document.createElement('span'); c.className = 'chip';
      const aus = document.createElement('span'); aus.className = 'sr-only'; aus.textContent = 'aus ';
      c.append(aus, `${fachName(f)}${faecher.length > 1 ? ' · ' + Math.round(g) + ' g' : ''}`);
      z.appendChild(c);
    });
  }
  return z;
}
// --- Verlauf als eigene Seite (1.12.0): #verlauf, Zurueck oben links und per Browser/Handy ---
let vonStart = false, startScroll = 0;
function aufVerlauf() { return location.hash === '#verlauf'; }
function seiteZeigen(fokus) {
  const v = aufVerlauf();
  if ($('seite-verlauf').hidden === !v) return;
  if (v) startScroll = window.scrollY;
  $('seite-start').hidden = v; $('seite-verlauf').hidden = !v;
  wahlZeichnen();
  document.title = v ? 'Verlauf – 3D-Druck' : '3D-Druck';
  if (v) { window.scrollTo(0, 0); $('h-verlauf').focus({ preventScroll: true }); verlaufLaden().catch(() => {}); }
  else { window.scrollTo(0, startScroll); (typeof fokus === 'string' && $(fokus) || $('v-oeffnen')).focus({ preventScroll: true }); }
}
function zurStartseite(fokus) {
  if (!aufVerlauf()) return;
  history.replaceState(null, '', location.pathname + location.search); vonStart = false; seiteZeigen(fokus);
}
window.addEventListener('hashchange', () => seiteZeigen());
$('v-oeffnen').onclick = () => { vonStart = true; location.hash = 'verlauf'; };
$('v-zurueck').onclick = () => { if (vonStart) history.back(); else zurStartseite(); };

let verlaufNr = 0, verlaufFokus = null;
async function verlaufLaden() {
  const nr = ++verlaufNr;
  const liste = await api('/api/verlauf'); const ul = $('verlauf');
  if (nr !== verlaufNr) return;   // eine juengere Abfrage laeuft schon
  const offenZahl = liste.reduce((s, e) => s + (e.buchungen || []).filter((b) => b.offen && !b.ignoriert).length, 0);
  setzen('v-anzahl', `· ${liste.length} ${liste.length === 1 ? 'Eintrag' : 'Einträge'}${offenZahl ? ` · ${offenZahl} offen` : ''}`);
  const key = JSON.stringify([liste, spulen.map((s) => [s.fach, s.farbe, s.belegt])]);
  if (key === verlaufLaden.key) return;
  verlaufLaden.key = key;
  // Fokus merken: Eintrag + Rolle des Knopfs; nach dem Zuordnen gibt verlaufFokus das Ziel vor
  const a = document.activeElement;
  let ziel = verlaufFokus; verlaufFokus = null;
  if (!ziel && a && ul.contains(a)) {
    const li = a.closest('li');
    const nachbar = li && (li.nextElementSibling || li.previousElementSibling);
    ziel = { li: li?.dataset.id, rolle: a.dataset?.rolle, nachbar: nachbar?.dataset.id };
  }
  ul.textContent = '';
  if (!liste.length) { ul.innerHTML = '<li class="leise">Noch keine Aufträge.</li>'; return; }
  liste.forEach((j) => {
    const li = document.createElement('li'); li.tabIndex = -1;
    li.dataset.id = j.job || ((j.buchungen || [])[0] || {}).id || '';
    const t = document.createElement('div');
    t.innerHTML = `<strong></strong><span class="leise"></span>`;
    if (j.art === 'druck') {
      li.className = 'fremd';
      t.querySelector('strong').textContent = (j.modell || 'Unbekannter Druck').replace(/\.gcode(\.3mf)?$/i, '');
      t.querySelector('span').textContent = j.auftrag_entfernt ? ' · aus der App, Auftrag entfernt' : ' · nicht aus der App';
      li.append(t, ...j.buchungen.map(verbrauchZeile)); ul.appendChild(li);
      return;
    }
    t.querySelector('strong').textContent = j.modell;
    t.querySelector('span').textContent = ` ${j.zeit || 'ohne Datum'} · ${(j.qualitaet || '').split(' @')[0]} · ${j.farben && j.farben.length > 1 ? j.farben.length + ' Farben' : (j.material || '').split(' @')[0].replace('Anycubic ', '')} · ${j.werte.druckzeit || ''}${j.werte.filament_g ? ' · geplant ' + j.werte.filament_g + ' g' : ''}${j.verkleinert ? ' · verkleinert auf ' + j.verkleinert.auf + ' %' : ''}`;
    li.append(t, ...(j.buchungen || []).map(verbrauchZeile));
    if (!(j.buchungen || []).length && j.gedruckt?.length) {
      const z = document.createElement('div'); z.className = 'verbrauch leise'; z.textContent = `Gestartet ${j.gedruckt.length}× · kein Verbrauch gemeldet (Druck läuft noch, oder die App war beim Druckende aus)`; li.appendChild(z);
    }
    const k = document.createElement('div'); k.className = 'knoepfe';
    const a = document.createElement('a'); a.className = 'knopf'; a.href = `/api/jobs/${j.job}/datei`; a.textContent = 'Datei'; a.dataset.rolle = 'datei';
    const d = document.createElement('button'); d.textContent = 'Nachdrucken'; d.dataset.rolle = 'nachdrucken'; d.onclick = () => druckDialog(j);
    const z = document.createElement('button'); z.textContent = 'Ansehen'; z.dataset.rolle = 'ansehen'; z.onclick = async () => {
      // Ansicht liegt auf der Startseite: erst zurueck, dann Fokus auf die Ansichtswahl (1.12.0)
      zurStartseite();
      await ansichtFuerJob(j);
      const w = document.querySelector('#ansicht-wahl .wahl[aria-checked="true"]') || document.querySelector('#ansicht-wahl .wahl');
      if (w) w.focus({ preventScroll: true });
      $('ansicht').scrollIntoView({ behavior: sanft(), block: 'center' });
    };
    const x = document.createElement('button'); x.textContent = 'Entfernen'; x.dataset.rolle = 'entfernen'; x.onclick = async () => { if (confirm('Auftrag entfernen?')) { await api(`/api/jobs/${j.job}`, { method: 'DELETE' }); verlaufLaden(); } };
    k.append(a, d, z, x); li.append(k); ul.appendChild(li);
  });
  if (ziel) {
    const finde = (id) => [...ul.children].find((x) => x.dataset.id === id);
    const li = finde(ziel.li);
    const el = (li && ((ziel.buchung && li.querySelector(`.verbrauch[data-buchung="${CSS.escape(ziel.buchung)}"]`)) || (ziel.rolle && li.querySelector(`[data-rolle="${ziel.rolle}"]`)) || li))
      || finde(ziel.nachbar) || $('h-verlauf');
    el.focus({ preventScroll: true });
  }
}

// --- Drucker-Status, Steuerung, Kamera ---
function fertigUm(min) {
  const e = new Date(Date.now() + min * 60000); const heute = new Date();
  const uhr = e.toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' });
  if (e.toDateString() === heute.toDateString()) return uhr;
  const morgen = new Date(heute); morgen.setDate(heute.getDate() + 1);
  return (e.toDateString() === morgen.toDateString() ? 'morgen ' : e.toLocaleDateString('de-DE', { weekday: 'short' }) + ' ') + uhr;
}
function zeitText(s) { s = Number(s); if (!s) return '–'; const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60); return h ? `${h} h ${m} min` : `${m} min`; }
// Live-Werte (1.10.1):
// Das Backend haelt die MQTT-Berichte im Speicher, der Abruf ist billig. Alle 2 s, solange die Seite sichtbar ist.
const ZUSTAND = { printing: ['Druckt', 'druckt'], preheating: ['Heizt auf', 'druckt'], paused: ['Pausiert', 'pause'], pause: ['Pausiert', 'pause'],
  finished: ['Fertig', 'fertig'], free: ['Bereit', 'bereit'], idle: ['Bereit', 'bereit'], ready: ['Bereit', 'bereit'], busy: ['Beschäftigt', 'druckt'] };
const RUHE = ['free', 'idle', 'ready', 'finished', ''];
const RING_U = 2 * Math.PI * 52;
let spulenZeit = 0, abfrageLaeuft = false, fehlversuche = 0, letzterZustand = '';
const sanft = () => (matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth');
function setzen(id, text) { const e = $(id); if (e.textContent !== text) e.textContent = text; }
function kachel(id, wert, soll, anteil, heizt) {
  const k = $(id); const w = k.querySelector('.k-wert'), s = k.querySelector('.k-soll'), m = k.querySelector('.mini > div');
  if (w.textContent !== wert) w.textContent = wert;
  if (s.textContent !== soll) s.textContent = soll;
  if (m) m.style.width = `${Math.max(0, Math.min(100, anteil || 0))}%`;
  k.classList.toggle('heizt', !!heizt);
}
function zustandZeigen(text, klasse) {
  $('d-zustand').hidden = false; setzen('d-zustand-text', text);
  if ($('d-zustand').className !== `plakette ${klasse}`) $('d-zustand').className = `plakette ${klasse}`;
  if (text !== letzterZustand) { if (letzterZustand) $('d-ansage').textContent = `Drucker: ${text}`; letzterZustand = text; }
}
function veraltet(ja) {
  $('k-drucker').classList.toggle('veraltet', ja);
  if (ja) zustandZeigen('Keine aktuellen Daten', 'getrennt');
}
function knoepfeZeigen(sichtbar, roh) {
  const hatteFokus = $('d-knoepfe').contains(document.activeElement);
  $('d-knoepfe').hidden = !sichtbar;
  const pausiert = roh === 'paused' || roh === 'pause';
  $('d-pause').hidden = pausiert; $('d-weiter').hidden = !pausiert;
  if (!sichtbar && hatteFokus) $('d-zustand').focus();
}
async function druckerAbfragen() {
  if (abfrageLaeuft) return;
  abfrageLaeuft = true;
  let z;
  alleAbfragen();
  const fuer = druckerId;
  try { z = await api(dq('/api/drucker/status'), { signal: AbortSignal.timeout(5000) }); fehlversuche = 0; }
  catch { if (++fehlversuche >= 3) veraltet(true); return; }
  finally { abfrageLaeuft = false; }
  if (fuer !== druckerId) return;   // inzwischen anderer Drucker gewaehlt
  $('k-drucker').dataset.fuer = fuer;
  if (!z.angebunden) { druckerLeeren('Drucker noch nicht angebunden.'); druckerDa = false; return; }
  druckerDa = !!z.verbunden;
  const info = z.info || {};
  // Im LAN-Modus steht der laufende Auftrag im info-Bericht unter project (remain_time in Minuten).
  // Der print-Bericht wird nie geleert; er zaehlt nur, solange info.project da ist.
  const proj = info.project || {};
  const roh = String(proj.state || info.state || (z.verbunden ? 'ready' : '')).toLowerCase();
  const aktiv = z.verbunden && !RUHE.includes(roh);
  const p = info.project ? { ...(z.druck || {}), ...proj } : {};
  const t = Object.keys(z.temperatur || {}).length ? z.temperatur : (info.temp || {});
  const [ztext, zklasse] = z.verbunden ? (ZUSTAND[roh] || [roh || 'unbekannt', '']) : ['Getrennt', 'getrennt'];
  const alt = z.verbunden && Number(z.alter_s) > 30;
  $('k-drucker').classList.toggle('veraltet', alt);
  if (alt) zustandZeigen('Keine aktuellen Daten', 'getrennt'); else zustandZeigen(ztext, zklasse);
  setzen('d-status', z.verbunden ? '' : `Nicht verbunden${z.fehler ? ' – ' + z.fehler : ''}`); $('d-status').hidden = !!z.verbunden;
  const fortschritt = Math.round(Number(p.progress ?? p.print_progress ?? NaN));
  const live = aktiv && !isNaN(fortschritt);
  $('d-live').hidden = !live;
  if (live) {
    const restMin = Number(p.remain_time ?? p.remaining_time);
    $('d-ring').style.strokeDashoffset = String(RING_U * (1 - Math.max(0, Math.min(100, fortschritt)) / 100));
    $('d-ring-feld').setAttribute('aria-valuenow', String(fortschritt));
    $('d-ring-feld').setAttribute('aria-valuetext', `${fortschritt} %` + (p.total_layers ? `, Schicht ${p.curr_layer ?? '–'} von ${p.total_layers}` : '') + (restMin > 0 ? `, noch ${zeitText(restMin * 60)}` : ''));
    setzen('d-prozent', `${fortschritt} %`);
    setzen('d-schicht', p.total_layers ? `Schicht ${p.curr_layer ?? '–'} / ${p.total_layers}` : '');
    setzen('d-datei', (p.display_filename || p.filename || '–').replace(/\.gcode(\.3mf)?$/i, ''));
    setzen('d-rest', restMin > 0 ? zeitText(restMin * 60) : '–');
    setzen('d-ende', restMin > 0 ? fertigUm(restMin) : '–');
  }
  $('d-kacheln').hidden = !z.verbunden;
  if (z.verbunden) {
    const dI = Number(t.curr_nozzle_temp ?? t.nozzle_temp), dS = Number(t.target_nozzle_temp);
    const bI = Number(t.curr_hotbed_temp ?? t.hotbed_temp), bS = Number(t.target_hotbed_temp);
    const sollText = (s) => (isNaN(s) ? '' : s > 0 ? `Soll ${s} °C` : 'aus');
    kachel('k-duese', isNaN(dI) ? '–' : `${dI} °C`, sollText(dS), dS > 0 ? dI / dS * 100 : 0, dS > 0 && dI < dS - 3);
    kachel('k-bett', isNaN(bI) ? '–' : `${bI} °C`, sollText(bS), bS > 0 ? bI / bS * 100 : 0, bS > 0 && bI < bS - 2);
    const f = Number(info.fan_speed_pct), fa = Number(info.aux_fan_speed_pct);
    $('k-luefter').hidden = isNaN(f);
    if (!isNaN(f)) kachel('k-luefter', `${f} %`, isNaN(fa) ? '' : `Zusatz ${fa} %`, f, false);
    const einheiten = (z.ace_flach || {}).einheiten || [];
    $('k-ace').hidden = !einheiten.length;
    if (einheiten.length) {
      // je Einheit Temperatur und Luftfeuchte; bei mehreren mit Nummer davor (1.12.0)
      const klima = (e) => [e.temp != null ? `${e.temp} °C` : '', e.humidity != null ? `${e.humidity} %` : ''].filter(Boolean).join(' · ') || '–';
      const wert = einheiten.length > 1 ? einheiten.map((e) => `${e.id + 1}: ${klima(e)}`).join('; ') : klima(einheiten[0]);
      const trocknend = einheiten.filter((e) => (e.drying_status || {}).status === 1 && e.drying_status.remain_time > 0);
      const soll = trocknend.length ? (einheiten.length > 1 ? `trocknet: ACE ${trocknend.map((e) => e.id + 1).join(', ')}` : `trocknet, noch ${zeitText(trocknend[0].drying_status.remain_time * 60)}`) : 'Temperatur · Luftfeuchte';
      setzen('k-ace-name', einheiten.length > 1 ? `${einheiten.length} ACE` : 'ACE');
      kachel('k-ace', wert, soll, 0, false);
    }
  }
  knoepfeZeigen(aktiv, roh);
  const af = z.ace_flach || {};
  aceEinheiten = Math.max(1, (af.einheiten || []).length);
  aktivesFach = aktiv && Number.isInteger(af.geladen) ? af.geladen : null;
  const slots = af.faecher || [];
  aceFaecher = slots.map((s, i) => ({ index: s.index ?? i, einheit: s.einheit ?? 0, typ: s.type || s.material_type || '', farbe: Array.isArray(s.color) ? '#' + s.color.slice(0, 3).map((c) => Number(c).toString(16).padStart(2, '0')).join('') : (s.color || '') }));
  if (!$('druckdialog').hidden && aktJob && $('druckdialog').dataset.drucker === druckerId && $('druckdialog').dataset.faecher !== faecherKey()) druckDialog(aktJob);
  ddPruefen();
  if (Date.now() - spulenZeit > 10000) { spulenZeit = Date.now(); spulenLaden(); } else spulenKurz();
}

// --- Spulenbestand und Farbwahl ---
function farbfleck(hex) { const f = document.createElement('span'); f.className = 'farbe'; f.style.background = hex || '#808080'; f.title = hex || ''; return f; }
function materialZuFach(sp) {
  if (!optionen || !sp.material) return;
  const m = optionen.material.find((x) => x.name.replace(/^Anycubic /, '').split(' @')[0].toUpperCase() === sp.material.toUpperCase() && /^Anycubic /.test(x.name));
  if (m) waehlen('material', m.id);
}
function fachWaehlen(fach, materialMit = true) {
  gewaehltesFach = fach;
  try { localStorage.setItem('fach', String(fach)); } catch { /* ohne Speicher */ }
  document.querySelectorAll('#farbwahl .wahl').forEach((b) => b.setAttribute('aria-checked', Number(b.dataset.fach) === fach ? 'true' : 'false'));
  const sp = spulen.find((x) => x.fach === fach); if (sp && materialMit) materialZuFach(sp);
  mehrfarbZeichnen(); farbeSetzen();
}
// --- Verbrauch je Druck, auch fremde Drucke (1.9.0) ---
function spulenKurz() {
  const ul = $('spulen-kurz');
  if (!spulen.length) { if (ul.dataset.key !== 'leer') { ul.dataset.key = 'leer'; ul.innerHTML = '<li class="leise">Keine ACE-Daten – Drucker nicht verbunden?</li>'; } return; }
  const key = JSON.stringify([aceEinheiten, aktivesFach, spulen.map((sp) => [sp.fach, sp.belegt, sp.farbe, sp.material, sp.rest_prozent])]);
  if (ul.dataset.key === key) return; ul.dataset.key = key; ul.textContent = '';
  // bei mehreren ACE eine Zeile je Einheit mit Ueberschrift (1.12.0)
  ul.classList.toggle('mehrere', aceEinheiten > 1);
  let einheit = -1;
  spulen.forEach((sp) => {
    if (aceEinheiten > 1 && Math.floor(sp.fach / 4) !== einheit) {
      einheit = Math.floor(sp.fach / 4);
      const k = document.createElement('li'); k.className = 'sk-einheit'; k.setAttribute('aria-hidden', 'true'); k.textContent = `ACE ${einheit + 1}`;
      ul.appendChild(k);
    }
    const li = document.createElement('li'); if (sp.fach === aktivesFach) li.className = 'aktiv';
    const n = document.createElement('span'); n.className = 'sk-name';
    // bei mehreren ACE steht die Einheit als Zeilenueberschrift; sichtbar "Fach n", der volle Name fuer Screenreader (1.12.0)
    if (aceEinheiten > 1) {
      const k = document.createElement('span'); k.setAttribute('aria-hidden', 'true'); k.textContent = `Fach ${(sp.fach % 4) + 1}`;
      const v = document.createElement('span'); v.className = 'sr-only'; v.textContent = fachName(sp.fach);
      n.append(k, v);
    } else n.textContent = fachName(sp.fach);
    const w = document.createElement('span'); w.className = 'sk-wert';
    w.textContent = !sp.belegt ? 'leer' : sp.rest_prozent !== undefined ? `${sp.rest_prozent} %${sp.rest_prozent < 15 ? ' · knapp' : ''}` : sp.material;
    if (sp.belegt) { const sr = document.createElement('span'); sr.className = 'sr-only'; sr.textContent = `, ${sp.material}`; n.appendChild(sr); }
    li.append(farbfleck(sp.belegt ? sp.farbe : '#00000000'), n, w);
    if (sp.fach === aktivesFach) { const a = document.createElement('span'); a.className = 'sk-aktiv'; a.textContent = 'aktiv'; li.appendChild(a); }
    if (sp.belegt && sp.rest_prozent !== undefined) {
      const b = document.createElement('div'); b.className = 'mini' + (sp.rest_prozent < 15 ? ' knapp' : '');
      const f = document.createElement('div'); f.style.width = `${Math.max(0, Math.min(100, sp.rest_prozent))}%`; b.appendChild(f); li.appendChild(b);
    }
    ul.appendChild(li);
  });
}
$('offen-zuordnen').onclick = async () => {
  if (!aufVerlauf()) { vonStart = true; location.hash = 'verlauf'; seiteZeigen(); }
  let ziel = document.querySelector('#verlauf .zuordnen button');
  if (!ziel) { verlaufLaden.key = null; try { await verlaufLaden(); } catch { /* Meldung unten */ } ziel = document.querySelector('#verlauf .zuordnen button'); }
  if (!ziel) { $('verlauf-status').textContent = 'Kein offener Druck gefunden. Der Verlauf konnte nicht geladen werden oder ist schon zugeordnet.'; return; }
  ziel.focus({ preventScroll: true }); ziel.closest('li').scrollIntoView({ behavior: sanft(), block: 'center' });
};
function buchungenZeigen(d) {
  const offen = d.offen_anzahl ?? (d.buchungen || []).filter((b) => b.offen).length;
  $('offen-hinweis').hidden = !offen;
  $('offen-text').textContent = offen === 1 ? 'Ein Druck ist keinem Fach zugeordnet.' : `${offen} Drucke sind keinem Fach zugeordnet.`;
  verlaufLaden().catch(() => {});
}
async function buchungZuordnen(id, fach, zeit) {
  try {
    await api(dq('/api/spulen/buchung'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id, fach }) });
    const li = document.querySelector(`#verlauf .verbrauch[data-buchung="${CSS.escape(id)}"]`)?.closest('li');
    verlaufFokus = { li: li?.dataset.id, buchung: id };
    $('verlauf-status').textContent = `Verbrauch${zeit ? ' vom ' + zeit : ''} ${fach === null ? 'als nicht aus dem ACE markiert' : fachName(fach) + ' zugeordnet'}.`;
    spulenLaden();
  } catch (e) { alert(e.message); }
}
async function spulenLaden() {
  let d;
  const fuer = druckerId;
  try { d = await api(dq('/api/spulen')); } catch { return; }
  if (fuer !== druckerId) return;
  spulen = d.faecher || [];
  const sKey = JSON.stringify([d.faecher, d.buchungen]);
  if (sKey === spulenLaden.key) { spulenKurz(); return; }
  spulenLaden.key = sKey;
  const ul = $('spulen'); ul.textContent = '';
  if (!spulen.length) { ul.innerHTML = '<li class="leise">Keine ACE-Daten – Drucker nicht verbunden?</li>'; }
  spulen.forEach((sp) => {
    const li = document.createElement('li');
    const kopf = document.createElement('div'); kopf.innerHTML = '<strong></strong> <span class="leise"></span>';
    kopf.querySelector('strong').textContent = `${fachName(sp.fach)} · ${sp.belegt ? sp.material : 'leer'}`;
    kopf.querySelector('span').textContent = sp.sku ? `(${sp.sku})` : '';
    li.append(farbfleck(sp.belegt ? sp.farbe : '#00000000'), kopf);
    if (sp.belegt && sp.rest_g !== undefined) {
      const info = document.createElement('div');
      const b = document.createElement('div'); b.className = 'balken' + (sp.rest_prozent < 15 ? ' knapp' : '');
      const fuell = document.createElement('div'); fuell.style.width = `${Math.max(0, Math.min(100, sp.rest_prozent))}%`; b.appendChild(fuell);
      b.setAttribute('role', 'meter'); b.setAttribute('aria-valuemin', '0'); b.setAttribute('aria-valuemax', '100'); b.setAttribute('aria-valuenow', String(sp.rest_prozent)); b.setAttribute('aria-label', `Rest ${fachName(sp.fach)}`);
      const t = document.createElement('span');
      t.textContent = `Rest ${Math.round(sp.rest_g)} g von ${Math.round(sp.gewicht_g)} g (${sp.rest_prozent} %) · verbraucht ${Math.round(sp.verbraucht_g)} g${sp.seit ? ' seit ' + sp.seit : ''}`;
      info.append(b, t); li.appendChild(info);
      const k = document.createElement('div'); k.className = 'knoepfe';
      const g = document.createElement('button'); g.type = 'button'; g.textContent = 'Spulengewicht';
      g.onclick = async () => {
        const v = prompt(`Startgewicht der Spule in ${fachName(sp.fach)} (Gramm Filament, ohne Spulenkörper)`, String(Math.round(sp.gewicht_g)));
        if (!v) return;
        try { await api(dq(`/api/spulen/${sp.fach}/gewicht`), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ gramm: Number(v) }) }); spulenLaden(); } catch (e) { alert(e.message); }
      };
      const n = document.createElement('button'); n.type = 'button'; n.textContent = 'Neue Spule';
      n.onclick = async () => {
        if (!confirm(`${fachName(sp.fach)}: Neue, volle Spule eingelegt? Der Verbrauch wird auf 0 gesetzt.`)) return;
        try { await api(dq(`/api/spulen/${sp.fach}/neu`), { method: 'POST' }); spulenLaden(); } catch (e) { alert(e.message); }
      };
      k.append(g, n); li.appendChild(k);
    }
    ul.appendChild(li);
  });
  spulenKurz();
  buchungenZeigen(d);
  // Farbwahl nur neu zeichnen, wenn sich etwas geaendert hat (kein Flackern beim 10-s-Abruf)
  const belegt = spulen.filter((sp) => sp.belegt);
  const key = JSON.stringify(belegt.map((sp) => [sp.fach, sp.material, sp.farbe, Math.round(sp.rest_g ?? -1)]));
  if (key === farbKey) return;
  farbKey = key;
  const fw = $('farbwahl'); fw.textContent = '';
  if (!belegt.length) { fw.innerHTML = '<span class="leise">Keine Spulen erkannt.</span>'; return; }
  belegt.forEach((sp) => {
    const b = document.createElement('button'); b.type = 'button'; b.className = 'wahl fach'; b.setAttribute('role', 'radio');
    b.dataset.fach = sp.fach; b.setAttribute('aria-checked', sp.fach === gewaehltesFach ? 'true' : 'false');
    const t = document.createElement('span'); t.textContent = `${fachKurz(sp.fach)} · ${sp.material}${sp.rest_g !== undefined ? ' · ' + Math.round(sp.rest_g) + ' g' : ''}`;
    b.append(farbfleck(sp.farbe), t);
    b.setAttribute('aria-label', `${t.textContent} (${fachName(sp.fach)}), Farbe ${sp.farbe}`);
    b.onclick = () => fachWaehlen(sp.fach);
    fw.appendChild(b);
  });
  if (gewaehltesFach === null || !belegt.some((sp) => sp.fach === gewaehltesFach)) fachWaehlen(belegt[0].fach, false);
  else { mehrfarbZeichnen(); farbeSetzen(); }
}
// Naechster Abruf erst 2 s nach dem Ende des vorigen; bei verborgener Seite Pause
async function takt() { if (!document.hidden) await druckerAbfragen(); setTimeout(takt, 2000); }
setTimeout(takt, 2000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) druckerAbfragen(); });
// Pfeiltasten in Auswahlgruppen (role=radio), nur sichtbare Knoepfe
document.addEventListener('keydown', (e) => {
  const r = e.target.closest?.('[role=radio]'); if (!r || !/^Arrow(Left|Right|Up|Down)$/.test(e.key)) return;
  const g = r.closest('[role=radiogroup]'); if (!g) return;
  const alle = [...g.querySelectorAll('[role=radio]')].filter((x) => x.offsetParent);
  const n = alle[(alle.indexOf(r) + (/Right|Down/.test(e.key) ? 1 : -1) + alle.length) % alle.length];
  e.preventDefault(); n.focus(); n.click();
});
for (const [id, aktion, frage] of [['d-pause', 'pause'], ['d-weiter', 'resume'], ['d-stopp', 'stop', 'Druck wirklich abbrechen?']]) {
  $(id).onclick = async () => {
    const fuer = $('k-drucker').dataset.fuer;
    if (!fuer || fuer !== druckerId) return;   // Anzeige gehoert noch zum vorigen Drucker
    if (frage && !confirm(druckerListe.length > 1 ? `${frage.replace('?', '')} („${druckerName(fuer)}“)?` : frage)) return;
    try { await api(dq(`/api/drucker/befehl/${aktion}`, fuer), { method: 'POST' }); druckerAbfragen(); } catch (e) { alert(e.message); }
  };
}
let spieler = null;
$('k-kamera').addEventListener('toggle', () => {
  const v = $('kamera');
  if (!$('k-kamera').open) { if (spieler) { spieler.destroy(); spieler = null; } v.hidden = true; return; }
  if (!druckerDa) { $('kamera-text').textContent = 'Drucker ist nicht verbunden.'; return; }
  if (!window.mpegts || !mpegts.isSupported()) { $('kamera-text').textContent = 'Dieser Browser kann den Kamerastrom nicht abspielen (unter iOS fehlt die nötige Schnittstelle).'; return; }
  spieler = mpegts.createPlayer({ type: 'flv', isLive: true, url: `${location.origin}${dq('/api/drucker/kamera')}` }, { enableStashBuffer: false });
  spieler.attachMediaElement(v); spieler.load(); v.hidden = false; $('kamera-text').textContent = '';
  spieler.play().catch(() => {});
});

// --- Uebersicht (1.12.0); wahlZeichnen ist der alte Name aus dem Umschalter und zeichnet die Karten: eine Karte je Drucker mit gezeichnetem Bild; Tippen klappt die Details auf und zu ---
let alleStand = {};
let detailsOffen = (() => { try { return localStorage.getItem('details') !== '0'; } catch { return true; } })();
const BILD_TEXT = { druckt: 'Druckt', heizt: 'Heizt auf', pause: 'Pausiert', fertig: 'Fertig', bereit: 'Bereit', getrennt: 'Getrennt', unbekannt: 'Wird abgefragt' };
const PLAKETTE = { druckt: 'druckt', heizt: 'druckt', pause: 'pause', fertig: 'fertig', bereit: 'bereit', getrennt: 'getrennt', unbekannt: '' };
const rgbHex = (c) => (Array.isArray(c) ? '#' + c.slice(0, 3).map((x) => Math.max(0, Math.min(255, Number(x) | 0)).toString(16).padStart(2, '0')).join('') : '#9ca3af');
function bildZustand(s) {
  if (!s) return 'unbekannt';
  if (!s.verbunden) return 'getrennt';
  const z = s.zustand || '';
  if (z === 'paused' || z === 'pause') return 'pause';
  if (z === 'finished' || z === 'complete') return 'fertig';
  if (z === 'preheating') return 'heizt';
  if (z === 'printing' || z === 'busy') return 'druckt';
  const warm = (w) => Array.isArray(w) && Number(w[1]) > 0 && Number(w[0]) < Number(w[1]) - 3;
  return warm(s.duese) || warm(s.bett) ? 'heizt' : 'bereit';
}
// Eigene, vereinfachte Zeichnung im Stil des Kobra S1 (nach Produktfotos): silbernes Gehaeuse mit runden Ecken,
// dunkel getoente Tuer mit Griff rechts, Doppelschiene oben (CoreXY) mit silbernem Kopf, Bildschirm oben rechts auf
// dem Gehaeuse. Darueber je ACE-Einheit eine Zeile: dunkles Gehaeuse, getoente Haube, vier Spulen von vorn als
// farbige Streifen, orange Riegel. Beim Drucken senkt sich das Bett und das Teil waechst (Stil .tisch/.teil).
function druckerBild(s, art) {
  const einheiten = ((s && s.einheiten) || []).slice(0, 4);
  const faecher = (s && s.faecher) || [];
  const geladen = s && Number.isInteger(s.geladen) ? s.geladen : null;
  const aktiv = faecher.find((f) => f.index === geladen);
  const teilFarbe = aktiv ? rgbHex(aktiv.color) : 'var(--akzent)';
  const uid = String((s && s.id) || 'x').replace(/[^\w-]/g, '');
  const H = 50, oy = Math.max(18, 2 + einheiten.length * H), p = (y) => oy + y;
  let ace = '', defs = '';
  // oberste Zeile = letzte Einheit, ACE 1 steht direkt auf dem Drucker
  einheiten.forEach((e, k) => {
    const y = 2 + (einheiten.length - 1 - k) * H;
    let spulen = '';
    for (let n = 0; n < 4; n++) {
      const idx = Number(e.id) * 4 + n, f = faecher.find((x) => x.index === idx);
      const x = 17 + n * 23, cid = `sp-${uid}-${idx}`;
      defs += `<clipPath id="${cid}"><rect x="${x}" y="${y + 8}" width="17" height="18" rx="3"/></clipPath>`;
      spulen += `<g class="spule${idx === geladen ? ' aktiv' : ''}${f ? '' : ' leer'}"><rect x="${x}" y="${y + 8}" width="17" height="18" rx="3" fill="${f ? rgbHex(f.color) : 'none'}" class="koerper"/>`
        + (f ? `<g clip-path="url(#${cid})"><g class="wicklung">${[-4, 2, 8, 14, 20].map((d) => `<rect x="${x}" y="${y + 8 + d}" width="17" height="1.2"/>`).join('')}</g></g>` : '')
        + `<rect x="${x + 6.5}" y="${y + 28}" width="4" height="3" rx="1" class="riegel"/></g>`;
    }
    const wellen = e.trocknet ? `<g class="wellen">${[28, 51, 74, 97].map((x) => `<path d="M${x} ${y + 24} q2 -3 0 -6 q-2 -3 0 -6"/>`).join('')}</g>` : '';
    ace += `<g class="ace${e.trocknet ? ' trocknet' : ''}"><rect x="10" y="${y + 28}" width="100" height="20" rx="5" class="ace-koerper"/>`
      + `<rect x="10" y="${y}" width="100" height="32" rx="9" class="haube"/><rect x="14" y="${y + 5}" width="92" height="24" rx="4" class="fenster"/>`
      + `${spulen}<rect x="52" y="${y + 36}" width="16" height="5" rx="2.5" class="silber"/>${wellen}</g>`;
  });
  const symbol = art === 'pause' ? `<g class="symbol"><rect x="51" y="${p(48)}" width="7" height="20" rx="1.5"/><rect x="62" y="${p(48)}" width="7" height="20" rx="1.5"/></g>`
    : art === 'fertig' ? `<path class="haken" d="M46 ${p(60)} l9 9 l18 -18"/>` : '';
  return `<svg class="dbild ${art}" viewBox="0 0 120 ${oy + 114}" aria-hidden="true" focusable="false"><defs>${defs}</defs>${ace}`
    + `<rect x="6" y="${p(0)}" width="108" height="112" rx="11" class="gehaeuse"/><rect x="13" y="${p(8)}" width="94" height="96" rx="6" class="tuer"/>`
    + `<g class="tisch"><rect x="46" y="${p(-12)}" width="28" height="48" rx="1.5" class="teil" fill="${teilFarbe}"/><rect x="18" y="${p(36)}" width="84" height="4" rx="1" class="bett"/></g>`
    + `<rect x="17" y="${p(16)}" width="86" height="2" rx="1" class="schiene"/><rect x="17" y="${p(23)}" width="86" height="2" rx="1" class="schiene"/>`
    + `<g class="kopf"><rect x="20" y="${p(13)}" width="16" height="15" rx="2.5" class="kopfkoerper"/><circle cx="28" cy="${p(19.5)}" r="3.2" class="linse"/>`
    + `<rect x="20" y="${p(26)}" width="16" height="3" rx="1" class="kopfrot"/><path d="M25 ${p(29)} h6 l-3 4 z" class="duese"/></g>`
    + `<rect x="13" y="${p(8)}" width="94" height="96" rx="6" class="glas"/><rect x="101" y="${p(48)}" width="4" height="17" rx="2" class="silber"/>`
    + `${symbol}<rect x="34" y="${p(-3)}" width="14" height="3" rx="1.5" class="silber"/>`
    + `<rect x="94" y="${p(-2)}" width="6" height="3" rx="1" class="silber"/><rect x="78" y="${p(-17)}" width="30" height="16" rx="3" class="schirm-rand"/>`
    + `<rect x="80" y="${p(-15)}" width="26" height="12" rx="2" class="schirm"/><rect x="82" y="${p(-13)}" width="9" height="2" rx="1" class="schirm-status"/></svg>`;
}
function wahlZeichnen() {
  const box = $('uebersicht');
  setzen('geraet', druckerListe.length === 1 ? druckerListe[0].name : (druckerListe.length ? '' : 'Kein Drucker'));
  $('k-drucker').hidden = druckerListe.length > 0 && !detailsOffen;
  box.hidden = !druckerListe.length;
  if (box.hidden) return;
  const ids = druckerListe.map((d) => `${d.id}:${d.name}`).join('|');
  if (box.dataset.ids !== ids) {
    const fokus = box.contains(document.activeElement) ? document.activeElement.dataset.id : null;
    box.dataset.ids = ids; box.textContent = '';
    druckerListe.forEach((d) => {
      const b = document.createElement('button'); b.type = 'button'; b.className = 'd-karte'; b.dataset.id = d.id;
      b.setAttribute('aria-controls', 'k-drucker');
      b.innerHTML = '<span class="d-bild"></span><span class="d-text"><strong class="d-name"></strong><span class="plakette"><span class="punkt" aria-hidden="true"></span><span class="d-z"></span></span>'
        + '<span class="d-info leise"></span></span><span class="d-pfeil" aria-hidden="true">▾</span><span class="d-balken" aria-hidden="true" hidden><span></span></span>';
      b.querySelector('.d-name').textContent = d.name;
      b.onclick = () => karteGewaehlt(d.id);
      box.appendChild(b);
      if (fokus === d.id) b.focus();
    });
  }
  box.querySelectorAll('.d-karte').forEach((b) => karteAktualisieren(b, alleStand[b.dataset.id]));
  if (!$('bewegung')) {
    const k = document.createElement('button'); k.type = 'button'; k.id = 'bewegung'; k.className = 'leise-knopf';
    k.onclick = () => { still = !still; try { localStorage.setItem('still', still ? '1' : '0'); } catch { /* ohne Speicher */ } stillSetzen(); };
    box.after(k); stillSetzen();
  }
}
const kartenZustand = {};
function karteAktualisieren(b, s) {
  const id = b.dataset.id, art = bildZustand(s), gewaehlt = id === druckerId;
  // Wechsel eines anderen Druckers ansagen (der gewaehlte wird ueber die Detailkarte angesagt)
  if (s && kartenZustand[id] && kartenZustand[id] !== art && !gewaehlt && art !== 'unbekannt') $('d-ansage').textContent = `${druckerName(id)}: ${BILD_TEXT[art] || art}`;
  if (s) kartenZustand[id] = art;
  b.classList.toggle('gewaehlt', gewaehlt);
  b.setAttribute('aria-expanded', gewaehlt && detailsOffen ? 'true' : 'false');
  if (gewaehlt) b.setAttribute('aria-current', 'true'); else b.removeAttribute('aria-current');
  const p = Number(s && s.fortschritt);
  const mitP = (art === 'druckt' || art === 'pause') && !isNaN(p);
  const anteil = art === 'fertig' ? 1 : mitP ? Math.max(0, Math.min(100, p)) / 100 : 0;
  // Bild nur neu aufbauen, wenn sich der Aufbau aendert; der Fortschritt laeuft ueber den Stil, damit die Animation nicht neu startet
  const bild = b.querySelector('.d-bild');
  const key = JSON.stringify([art, s && s.einheiten, s && s.faecher, s && s.geladen]);
  if (bild.dataset.key !== key) { bild.dataset.key = key; bild.innerHTML = druckerBild(s, art); }
  bild.querySelector('.teil').style.transform = `scaleY(${anteil})`;
  bild.querySelector('.tisch').style.transform = `translateY(${48 * anteil}px)`;
  const zt = (BILD_TEXT[art] || art) + (mitP ? ` ${Math.round(p)} %` : '');
  const pl = b.querySelector('.plakette'), kl = `plakette ${PLAKETTE[art] || ''}`.trim();
  if (pl.className !== kl) pl.className = kl;
  const z = b.querySelector('.d-z'); if (z.textContent !== zt) z.textContent = zt;
  let info = '';
  if (s && s.verbunden) {
    const rest = Number(s.rest_min), grad = (w) => (Array.isArray(w) && w[0] != null ? `${w[0]}${Number(w[1]) > 0 ? ' / ' + w[1] : ''} °C` : '–');
    if (mitP && rest > 0) info = `noch ${zeitText(rest * 60)} · fertig ${fertigUm(rest)}`;
    else if (art === 'heizt') info = `Düse ${grad(s.duese)} · Bett ${grad(s.bett)}`;
    else if (art === 'fertig') info = (s.datei || '').replace(/\.gcode(\.3mf)?$/i, '') || 'Druck abgeschlossen';
    const e = s.einheiten || [];
    const ace = e.length ? (e.length > 1 ? `${e.length} ACE` : 'ACE') + (e.some((x) => x.trocknet) ? ' trocknet' : '') : '';
    info = [info, ace].filter(Boolean).join(' · ');
  } else if (s) info = 'Keine Verbindung';
  const i = b.querySelector('.d-info'); if (i.textContent !== info) i.textContent = info;
  const bal = b.querySelector('.d-balken'); bal.hidden = !mitP; bal.firstChild.style.width = `${anteil * 100}%`;
}
let still = (() => { try { return localStorage.getItem('still') === '1'; } catch { return false; } })();
function stillSetzen() {
  document.body.classList.toggle('still', still);
  const k = $('bewegung'); if (!k) return;
  k.setAttribute('aria-pressed', String(still)); k.textContent = still ? 'Bewegung fortsetzen' : 'Bewegung anhalten';
}
function karteGewaehlt(id) {
  const anderer = id !== druckerId;
  detailsOffen = anderer ? true : !detailsOffen;
  try { localStorage.setItem('details', detailsOffen ? '1' : '0'); } catch { /* ohne Speicher */ }
  if (anderer) druckerWechseln(id); else wahlZeichnen();
}
let alleNr = 0;
async function alleAbfragen() {
  const nr = ++alleNr;
  let l;
  try { l = await api('/api/drucker/alle', { signal: AbortSignal.timeout(5000) }); } catch { return; }   // naechster Takt
  if (nr !== alleNr) return;
  alleStand = Object.fromEntries(l.map((x) => [x.id, x]));
  // Liste in einem anderen Tab geaendert: uebernehmen, bei Wegfall auf den ersten Drucker wechseln
  if (l.map((x) => `${x.id}:${x.name}`).join('|') !== druckerListe.map((d) => `${d.id}:${d.name}`).join('|')) {
    druckerListe = l.map((x) => ({ id: x.id, name: x.name }));
    if (druckerListe.length && !druckerListe.some((d) => d.id === druckerId)) { druckerWechseln(druckerListe[0].id); return; }
  }
  wahlZeichnen();
}
async function druckerWechseln(id) {
  if (!druckerListe.some((d) => d.id === id) || id === druckerId) return;
  druckerId = id;
  try { localStorage.setItem('drucker', id); } catch { /* ohne Speicher */ }
  // Anzeige des alten Druckers verwerfen, bis die neuen Werte da sind
  aceFaecher = []; spulen = []; aktivesFach = null; druckerDa = false; letzterZustand = '';
  $('spulen-kurz').dataset.key = ''; farbKey = ''; spulenLaden.key = null;
  druckerLeeren('Wird abgefragt …');
  if ($('k-kamera').open) $('k-kamera').open = false;   // Strom des alten Druckers beenden
  $('d-ansage').textContent = `${druckerName(id)} gewählt.`;
  wahlZeichnen();
  spulenZeit = 0;
  await druckerAbfragen();
  setTimeout(druckerAbfragen, 400);   // falls gerade noch eine Abfrage des alten Druckers lief
  if (!$('druckdialog').hidden && aktJob) druckDialog(aktJob);
}
function druckerLeeren(text) {
  ['d-knoepfe', 'd-live', 'd-kacheln', 'd-zustand'].forEach((x) => { $(x).hidden = true; });
  $('k-drucker').dataset.fuer = ''; letzterZustand = '';
  $('d-status').hidden = false; $('d-status').textContent = text;
}
function faecherKey() { return JSON.stringify([druckerId, aceFaecher.map((a) => [a.index, a.farbe, a.typ])]); }

laden().then(seiteZeigen);   // Aufruf mit #verlauf (Lesezeichen, Neuladen)

// --- Einstellungen (1.11.0) ---
const E = $('einstellungen');
function hakenListe(ziel, liste, gewaehlt, wertId) {
  ziel.textContent = '';
  liste.forEach((x, i) => {
    const l = document.createElement('label'); l.className = 'haken-zeile';
    const c = document.createElement('input'); c.type = 'checkbox'; c.value = x.name; c.checked = gewaehlt.includes(x.name); c.id = `${ziel.id}-${i}`;
    c.onchange = () => hakenWert(ziel, wertId);
    l.append(c, ' ', x.name.replace(/^Anycubic /, '')); ziel.appendChild(l);
  });
  hakenWert(ziel, wertId);
}
function hakenWert(ziel, wertId) { setzen(wertId, `· ${ziel.querySelectorAll('input:checked').length} gewählt`); }
function auswahlListe(sel, liste, wert) {
  sel.textContent = '';
  liste.forEach((x) => { const o = document.createElement('option'); o.value = x.name; o.textContent = x.name.replace(/^Anycubic /, ''); o.selected = x.name === wert; sel.appendChild(o); });
}
// Druckerliste (1.12.0): Zeilen mit Name und IP; Feldnamen drucker-<n>-name/-ip vom Server
function druckerZeile(d, n) {
  const box = document.createElement('div'); box.className = 'drucker-zeile'; box.dataset.id = d.id || '';
  box.setAttribute('role', 'group'); box.setAttribute('aria-labelledby', `e-d-${n}-titel`);
  const h = document.createElement('h3'); h.id = `e-d-${n}-titel`; h.textContent = `Drucker ${n + 1}`;
  const ln = document.createElement('label'); ln.htmlFor = `e-d-${n}-name`; ln.textContent = 'Name';
  const iname = document.createElement('input'); iname.id = `e-d-${n}-name`; iname.maxLength = 40; iname.value = d.name || ''; iname.autocomplete = 'off';
  const li = document.createElement('label'); li.htmlFor = `e-d-${n}-ip`; li.textContent = 'IP-Adresse';
  const ip = document.createElement('input'); ip.id = `e-d-${n}-ip`; ip.inputMode = 'url'; ip.autocomplete = 'off'; ip.spellcheck = false; ip.placeholder = 'z. B. 192.168.1.50'; ip.value = d.ip || '';
  ip.setAttribute('aria-describedby', `e-ip-hinweis e-d-${n}-test-text`);
  const zeile = document.createElement('div'); zeile.className = 'zeile-feld';
  const test = document.createElement('button'); test.type = 'button'; test.textContent = 'Verbindung testen';
  const weg = document.createElement('button'); weg.type = 'button'; weg.textContent = 'Entfernen'; weg.setAttribute('aria-label', `Drucker ${n + 1} entfernen`);
  const tt = document.createElement('p'); tt.id = `e-d-${n}-test-text`; tt.className = 'hinweis'; tt.setAttribute('role', 'status');
  test.onclick = async () => {
    if (test.getAttribute('aria-disabled') === 'true') return;
    test.setAttribute('aria-disabled', 'true'); tt.textContent = 'Wird getestet …';
    try {
      const r = await api('/api/einstellungen/test', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ip: ip.value.trim() }) });
      tt.textContent = `Antwort: ${r.modell || 'Modell ' + r.model_id}` + (r.unterstuetzt ? '' : ' · dieses Modell unterstützt die App nicht') + (r.lan_modus ? '' : ' · Drucker ist im Cloud-Modus, bitte LAN-Modus einschalten');
      if (!iname.value.trim() && r.modell) iname.value = r.modell;
    } catch (e) { tt.textContent = e.message; }
    test.removeAttribute('aria-disabled');
  };
  weg.onclick = () => {
    const daten = druckerAusFormular().filter((_, i) => i !== n);
    druckerListeZeichnen(daten);
    const ziel = $(`e-d-${Math.min(n, daten.length - 1)}-name`) || $('e-drucker-neu'); ziel.focus();
    $('e-status').textContent = `Drucker ${n + 1} entfernt. Wirksam nach „Speichern“.`;
  };
  zeile.append(ip, test);
  box.append(h, ln, iname, li, zeile, tt, weg);
  return box;
}
function druckerListeZeichnen(liste) {
  const ziel = $('e-drucker-liste'); ziel.textContent = '';
  liste.forEach((d, n) => ziel.appendChild(druckerZeile(d, n)));
  $('e-drucker-neu').hidden = liste.length >= 8;
}
function druckerAusFormular() {
  return [...$('e-drucker-liste').querySelectorAll('.drucker-zeile')].map((box, n) => ({ id: box.dataset.id || null, name: $(`e-d-${n}-name`).value.trim(), ip: $(`e-d-${n}-ip`).value.trim() }));
}
$('e-drucker-neu').onclick = () => {
  const daten = druckerAusFormular(); daten.push({ id: null, name: daten.length ? '' : 'Kobra S1', ip: '' });
  druckerListeZeichnen(daten); $(`e-d-${daten.length - 1}-name`).focus();
};
const E_FELD = { takt_druck_s: 'e-takt-druck', takt_leer_s: 'e-takt-leer', keep_jobs: 'e-keep',
  standard_qualitaet: 'e-std-qual', standard_material: 'e-std-mat', qualitaeten_sichtbar: 'e-qual', materialien_sichtbar: 'e-mat' };
function feldFehler(feld) {
  E.querySelectorAll('[aria-invalid]').forEach((x) => { x.removeAttribute('aria-invalid'); x.setAttribute('aria-describedby', (x.getAttribute('aria-describedby') || '').replace(/\s*e-status/, '').trim()); });
  const id = feld && (E_FELD[feld] || (/^drucker-\d+-(name|ip)$/.test(feld) ? 'e-' + feld.replace('drucker-', 'd-') : feld === 'drucker' ? 'e-drucker-neu' : null));
  if (!id || !$(id)) return null;
  const el = $(id);
  const d = el.closest('details'); if (d) d.open = true;
  el.setAttribute('aria-invalid', 'true');
  el.setAttribute('aria-describedby', `${el.getAttribute('aria-describedby') || ''} e-status`.trim());
  return el.matches('input, select') ? el : el.querySelector('input');
}
$('e-oeffnen').onclick = async () => {
  $('e-status').textContent = ''; feldFehler(null);
  let d;
  try { d = await api('/api/einstellungen'); } catch (e) { alert(`Einstellungen nicht abrufbar: ${e.message}`); return; }
  const w = d.werte;
  druckerListeZeichnen(w.drucker || []); $('e-takt-druck').value = w.takt_druck_s; $('e-takt-leer').value = w.takt_leer_s; $('e-keep').value = w.keep_jobs;
  auswahlListe($('e-std-qual'), optionen.qualitaet, w.standard_qualitaet);
  auswahlListe($('e-std-mat'), optionen.material, w.standard_material);
  hakenListe($('e-qual'), optionen.qualitaet, w.qualitaeten_sichtbar, 'e-qual-wert');
  hakenListe($('e-mat'), optionen.material, w.materialien_sichtbar, 'e-mat-wert');
  E.showModal();
};
$('e-zu').onclick = () => E.close();
$('e-abbrechen').onclick = () => E.close();
$('e-form').onsubmit = async (ev) => {
  ev.preventDefault();
  // Bisherige Reihenfolge behalten, neu Angehakte hinten anfuegen
  const haken = (id, alt) => { const an = [...$(id).querySelectorAll('input:checked')].map((c) => c.value); return [...alt.filter((x) => an.includes(x)), ...an.filter((x) => !alt.includes(x))]; };
  const e0 = optionen.einstellungen || {};
  const daten = { drucker: druckerAusFormular(), takt_druck_s: Number($('e-takt-druck').value), takt_leer_s: Number($('e-takt-leer').value),
    keep_jobs: Number($('e-keep').value), standard_qualitaet: $('e-std-qual').value, standard_material: $('e-std-mat').value,
    qualitaeten_sichtbar: haken('e-qual', e0.qualitaeten_sichtbar || []), materialien_sichtbar: haken('e-mat', e0.materialien_sichtbar || []) };
  const s = $('e-speichern');
  if (s.getAttribute('aria-disabled') === 'true') return;
  s.setAttribute('aria-disabled', 'true'); $('e-status').textContent = ''; feldFehler(null);
  try {
    const r = await api('/api/einstellungen', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(daten) });
    optionen.einstellungen = r.werte; profileZeigen(false);
    druckerListe = (r.werte.drucker || []).map((d) => ({ id: d.id, name: d.name })); optionen.drucker = druckerListe.length > 0;
    if (!druckerListe.some((d) => d.id === druckerId)) { druckerId = (druckerListe[0] || {}).id || ''; try { localStorage.setItem('drucker', druckerId); } catch { /* ohne Speicher */ } }
    alleStand = {}; wahlZeichnen(); spulenZeit = 0;
    E.close(); $('e-oeffnen').focus(); $('d-ansage').textContent = 'Einstellungen gespeichert.'; druckerAbfragen();
  } catch (e) {
    $('e-status').textContent = `Nicht gespeichert: ${e.message}`;
    const f = feldFehler(e.daten && e.daten.feld);
    if (f) f.focus();
  }
  s.removeAttribute('aria-disabled');
};
