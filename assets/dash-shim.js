// Kleine laag die de dashboard-pagina los van Claude laat draaien:
// laadt de gegevens uit deze repository en tekent de onderdelen opnieuw als er iets verandert.
(function () {
  const SOURCES = {
    bg_wvdm2026: { url: 'assets/bg-wvdm2026.jpg?v=3', type: 'dataurl' },
    logo: { url: 'assets/logo.svg', type: 'dataurl' },
    logo_wvdm2026: { url: 'assets/logo-wvdm2026.svg', type: 'dataurl' },
    logo_mediamasters: { url: 'assets/logo-mediamasters.png', type: 'dataurl' },
    ph1: { url: 'assets/placeholder-1.jpg', type: 'dataurl' },
    ph2: { url: 'assets/placeholder-2.jpg', type: 'dataurl' },
    ph3: { url: 'assets/placeholder-3.jpg', type: 'dataurl' },
    ph4: { url: 'assets/placeholder-4.jpg', type: 'dataurl' },
  };
  window.NM_EMBED = true; // op de eigen site: klik op een Instagram-tegel opent de officiële Instagram-weergave
  window.NM_IMAGES = false; // geen afbeeldingen van derden tonen (auteursrecht); alleen eigen beelden
  const VERVERS_MINUTEN = 15; // gegevens opnieuw ophalen terwijl de pagina open staat
  // Eén databestand per monitor (sleutel = waarde in het keuzemenu Onderwerp).
  // Het dashboard laadt alleen het bestand van de gekozen monitor; bij wisselen komt het volgende erbij.
  const BESTANDEN = {
    wvdm2026: 'data/week-van-de-mediawijsheid-2026.json',
    mud: 'data/media-ukkie-dagen.json',
    mdi: 'data/mediadiamant.json',
    mmo: 'data/monitor-mediaopvoeding.json',
  };
  const delen = {};
  let versie = 0;
  let samengesteld = null;
  function huidig() {
    const s = document.querySelector('.nm-onderwerp');
    return s && BESTANDEN[s.value] ? s.value : Object.keys(BESTANDEN)[0];
  }
  // "Laatst bijgewerkt" per monitor: het tijdstip van de laatste wijziging (commit) van het eigen databestand.
  // GitHub Pages geeft alle bestanden hetzelfde tijdstip mee (de laatste publicatie), dus dat is niet bruikbaar.
  // Lukt de vraag aan GitHub niet, dan de datum van de laatst gevonden vermelding in het bestand.
  const REPO_API = 'https://api.github.com/repos/nieuwenhuis-lgtm/nmdashboard/commits?per_page=1&path=';
  function haalCommitTijd(k) {
    fetch(REPO_API + encodeURIComponent(BESTANDEN[k]), { cache: 'no-store' })
      .then((r) => (r.ok ? r.json() : null))
      .then((c) => {
        const t = c && c[0] && c[0].commit && c[0].commit.committer && c[0].commit.committer.date;
        if (t && delen[k] && delen[k].status === 'ok') { delen[k].bijgewerkt = t; versie++; redraw(); }
      })
      .catch(() => { /* geen verbinding met GitHub: datum uit de gegevens blijft staan */ });
  }
  function laadDeel(k, force) {
    if (delen[k] && !force) return;
    if (!delen[k]) delen[k] = { status: 'loading', data: [] };
    fetch(BESTANDEN[k] + '?t=' + Date.now(), { cache: 'no-store' })
      .then((r) => { if (!r.ok) throw new Error(r.status + ' ' + r.statusText); return r.text(); })
      .then((tekst) => {
        const oud = delen[k];
        const d = JSON.parse(tekst);
        const rijen = Array.isArray(d) ? d : [];
        let laatste = null;
        rijen.forEach((r) => { if (r && r.gevonden_op && (!laatste || r.gevonden_op > laatste.gevonden_op)) laatste = r; });
        const zelfde = oud && oud.status === 'ok' && oud.grootte === tekst.length;
        delen[k] = {
          status: 'ok',
          // Vermeldingen die via de beheerpagina zijn verborgen, telt en toont het dashboard niet.
          data: rijen.filter((r) => !(r && r.verborgen === true)),
          grootte: tekst.length,
          bijgewerkt: zelfde ? oud.bijgewerkt : '',
          bijgewerkt_label: laatste ? (laatste.gevonden_op_label || laatste.gevonden_op) : '',
        };
        versie++; redraw();
        if (!zelfde) haalCommitTijd(k);
      })
      .catch((e) => { if (!force) { delen[k] = { status: 'error', data: [], message: String(e) }; versie++; redraw(); } });
  }
  function vermeldingen() {
    const k = huidig();
    laadDeel(k);
    const d = delen[k];
    if (d.status !== 'ok') return { status: d.status, data: [], message: d.message };
    if (!samengesteld || samengesteld.versie !== versie || samengesteld.k !== k) {
      const alle = [];
      Object.keys(delen).forEach((x) => { if (delen[x].status === 'ok') alle.push(...delen[x].data); });
      samengesteld = { versie, k, uit: { status: 'ok', data: alle, bijgewerkt: d.bijgewerkt, bijgewerkt_label: d.bijgewerkt_label } };
    }
    return samengesteld.uit;
  }
  const store = {};
  const calcs = {};
  const draws = {};
  const mounted = new WeakMap();

  function load(id, force) {
    if (store[id] && !force) return;
    const s = SOURCES[id];
    if (!s) { store[id] = { status: 'missing', data: [] }; return; }
    if (!store[id]) store[id] = { status: 'loading', data: [] };
    const url = s.type === 'json' ? s.url + '?t=' + Date.now() : s.url;
    let bijgewerkt = '';
    fetch(url, { cache: s.type === 'json' ? 'no-store' : 'default' })
      .then((r) => { if (!r.ok) throw new Error(r.status + ' ' + r.statusText); bijgewerkt = r.headers.get('Last-Modified') || ''; return s.type === 'json' ? r.json() : r.blob(); })
      .then((d) => s.type === 'dataurl'
        ? new Promise((res) => { const fr = new FileReader(); fr.onload = () => res(fr.result); fr.readAsDataURL(d); })
        : d)
      // Vermeldingen die via de beheerpagina zijn verborgen, telt en toont het dashboard niet.
      .then((d) => (Array.isArray(d) ? d.filter((r) => !(r && r.verborgen === true)) : d))
      .then((d) => { store[id] = { status: 'ok', data: d, bijgewerkt }; redraw(); })
      .catch((e) => { if (!force) { store[id] = { status: 'error', data: [], message: String(e) }; redraw(); } });
  }

  function data(id) {
    if (id === 'vermeldingen') return vermeldingen();
    const c = calcs[id];
    if (c) {
      const ins = c.inputs.map(data);
      if (ins.some((x) => x.status === 'loading')) return { status: 'loading', data: [] };
      const bad = ins.find((x) => x.status !== 'ok');
      if (bad) return { status: bad.status, data: [] };
      try { return { status: 'ok', data: c.fn(...ins.map((x) => x.data)) }; }
      catch (e) { console.error(e); return { status: 'error', data: [], message: String(e) }; }
    }
    load(id);
    return store[id];
  }

  function runDraw(name) {
    const d = draws[name];
    if (!d) return;
    document.querySelectorAll('[data-draw="' + name + '"]').forEach((el) => {
      if (el.closest('[hidden]')) return;
      try {
        if (typeof d === 'function') { d(el); return; }
        if (!mounted.has(el)) mounted.set(el, { v: d.mount ? d.mount(el) : undefined });
        if (d.update) d.update(el, mounted.get(el).v);
      } catch (e) { console.error(e); }
    });
  }
  function redraw() { Object.keys(draws).forEach(runDraw); }

  window.dash = {
    data,
    calc: (id, o) => { calcs[id] = o; },
    draw: (name, fn) => { if (fn === undefined) { runDraw(name); return; } draws[name] = fn; },
    loader: () => {},
    onData: () => {},
    colors: ['#5aa9ff', '#f472b6', '#fbbf24', '#34d399', '#c084fc'],
    params: () => ({}), setParams: () => {}, resetParams: () => {}, setLink: () => {}, refresh: () => {},
  };

  document.addEventListener('DOMContentLoaded', () => {
    redraw();
    let w = window.innerWidth;
    window.addEventListener('resize', () => { if (Math.abs(window.innerWidth - w) > 20) { w = window.innerWidth; redraw(); } });
    document.querySelectorAll('.nm-onderwerp').forEach((s) => s.addEventListener('change', () => setTimeout(redraw, 0)));
    setInterval(() => Object.keys(delen).forEach((k) => laadDeel(k, true)), VERVERS_MINUTEN * 60 * 1000);
  });
})();
