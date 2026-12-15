/* The run builder's stages that another page can draw too, each the HTML of a recipe: Agent, with its grid, its
   settings and its checks; Model, with its Served by and reasoning; Limits; Where, with what its machines are asked;
   Review with the prerequisites and Run; Agent and Where again as a select each, for a compact page (agentPick,
   wherePick); and the compile they all read (refresh(), compiled()). One factory,
   NulliusStages({root, schema, C, r, changed, shown, request}): the page's root, its schema, the recipe core and the
   recipe it holds (r()); `changed(what)` asks the page for what a change needs ('form': the shown stages drawn again,
   'plan': the recipe checked again, 'page': both and the page's own parts, 'place': as 'page', where the reader is,
   'draft': the recipe kept), `shown(step)` says whether a stage is on screen, `request` is nulliusFetch. The machines
   are asked when the page asks (checkPrereq). An optional onStarted takes the run URL in place of navigation.
   The page passes its events to on(event). Two document listeners, shared across factories, hold a model's
   commit until a press ends. One window global in a page (NulliusStages), the same factory under Node, with servedRows, reasoningSelects and
   memberChoices beside it. */
(function (global, stages) {
  if (typeof module === 'object' && module.exports) module.exports = stages(require('./parts.js'));
  else global.NulliusStages = stages(global.NulliusParts);
})(typeof globalThis !== 'undefined' ? globalThis : this, parts => {
  'use strict';
  // Served by: a row after each model field's, on OpenRouter alone: the serving providers that may answer that model,
  // in order (recipe.py, served_by). Its picker is the Model row's (model-picker.js, list="nb-served"): typing filters
  // the model's providers (POST /new-run/endpoints), a pick or a slug typed and Enter joins the list under it, each
  // removable. Empty: any provider. What a row shows is C.servedRow's; `compiled()` is the server's last compile and
  // the key of the recipe it was made for (C.servedKey).
  // A role whose model is being typed has no row: `typing(role)`.
  function servedRows({C, root, r, compiled, esc, button, providers, typing = () => false}) {
    const NAME = {model: 'model', simulator: 'user simulator', judge: 'judge'};
    // the model a Served by is for, as the step shows it: the field's, else the leaderboard's or the official one
    const shown = (rec, role) => {
      if (role === 'model') return rec.model || '';
      const b = C.standardBench(rec) || {}, lb = rec.model_choice === 'leaderboard' ? C.leaderboard(rec) : null, paper = rec.model_choice === 'paper' || !!lb;
      return (!paper && rec[role + '_model']) || lb && lb[role] || b[role] || '';
    };
    // the server's compile, while what decides the models it names has not changed since
    const known = rec => { const c = compiled(); return c && c.out && c.key === C.servedKey(rec) ? c.out : null; };
    providers.subscribe(model => {
      // A late list for a previous model never draws its row. Shared models update every field still using it,
      // including a list refreshed by opening the picker after the cache expires.
      const current = r(), out = known(current);
      if (C.servedRoles(current).some(role => C.servedModelOf(role, '', out) === model)) sync();
    });
    // A compile's models can still apply after a pin edit; the rest of its answer needs the whole recipe's key.
    const acceptCompile = (rec, last, out, key, currentKey) => ({
      current: key === currentKey,
      served: C.servedKey(JSON.parse(key)) === C.servedKey(rec) ? C.servedCompiled(last, out, key) : last,
    });
    const row = (rec, role) => {
      const out = known(rec), model = C.servedModelOf(role, '', out);
      const entry = C.servedRoles(rec).includes(role) && model ? providers(model) : null;
      return C.servedRow(rec, role, shown(rec, role), out, entry && entry.result);
    };
    const chips = (role, chosen) => chosen.map((slug, i) => `<span class="nb-agentchip std-served-pick"><span class="std-served-slug">${esc(slug) || '“”'}</span>`
      + button('<svg class="ic" aria-hidden="true"><use href="#i-x"/></svg>', `data-served-remove="${i}" data-served-role="${role}" aria-label="Remove ${esc(slug)} from Served by, ${NAME[role]}"`, 'nb-remove') + '</span>').join('');
    const field = (rec, role) => { if (!C.servedRoles(rec).includes(role)) return ''; const s = row(rec, role);
      return `<span class="std-served" title="Tried in this order, and no other provider. Empty: any."${s.visible ? '' : ' hidden'}><input list="nb-served" aria-label="Served by, ${NAME[role]}" data-served-by="${role}" data-served-model="${esc(s.model)}" data-served-pending="${s.pending}" data-chosen="${esc(s.chosen.join(','))}" placeholder="${s.placeholder}" autocomplete="off" spellcheck="false">`
        + `<span class="nb-chips std-served-list" data-served-list="${role}" data-of="${esc(JSON.stringify(s.chosen))}">${chips(role, s.chosen)}</span></span>`; };
    // each Served by drawn again in place, as the recipe holds it now: its list, and the model its providers are listed
    // for. The rest of the form stays as it is: the keyboard stays where it is, and an open menu stays open.
    function sync() {
      const rec = r();
      root.querySelectorAll('input[data-served-by]').forEach(input => {
        const role = input.dataset.servedBy, s = row(rec, role), list = root.querySelector(`[data-served-list="${role}"]`);
        input.closest('.std-served').hidden = !C.servedRoles(rec).includes(role) || !s.visible || typing(role);
        Object.assign(input.dataset, {servedModel: s.model, servedPending: String(s.pending), chosen: s.chosen.join(',')});
        input.placeholder = s.placeholder;
        if (list && list.dataset.of !== JSON.stringify(s.chosen)) { list.dataset.of = JSON.stringify(s.chosen); list.innerHTML = chips(role, s.chosen); }
      });
    }
    return {field, sync, acceptCompile};
  }
  // Reasoning: a select on each model field's line, with the levels its model offers (POST /new-run/reasoning), asked
  // when the model is chosen and kept only while the page is open. A model with none to choose says so, greyed. A field
  // whose agent or benchmark sets its own reasoning in every job (the compile's own_reasoning) shows theirs, greyed.
  function reasoningSelects({C, root, r, esc, request, csrf, compiled}) {
    const FIELD = {model: 'model', simulator: 'simulator_model', judge: 'judge_model'};
    const NAME = {model: 'model', simulator: 'user simulator', judge: 'judge'};
    const asked = new Map();
    const name = v => C.LEVEL_NAMES[v] || v;
    // the model a field names, else the benchmark's official one
    const modelOf = (rec, role) => String(rec[FIELD[role]] || (role === 'model' ? '' : (C.standardBench(rec) || {})[role]) || '').trim();
    function levelsOf(rec, role) {
      const provider = C.roleChoiceOf(rec, role), model = modelOf(rec, role), key = provider + '\n' + model;
      if (!model) return null;
      if (!asked.has(key)) {
        const entry = {result: null};
        asked.set(key, entry);
        request('/new-run/reasoning', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf}, body: JSON.stringify({provider, model})})
          .then(res => res.json()).catch(() => ({ok: false, levels: []}))
          .then(result => { entry.result = result; sync(); });
      }
      return asked.get(key).result;
    }
    function select(rec, role) {
      if (!C.reasoningRoles(rec).includes(role)) return '';
      const label = `aria-label="Reasoning, ${NAME[role]}"`, own = ((compiled() || {}).own_reasoning || {})[role];
      if (own && own.length) return `<select data-reasoning="${role}" ${label} title="Set by ${role === 'model' ? 'the agent' : 'the benchmark'}" disabled>`
        + `<option>${esc(own.length === 1 ? name(own[0]) : 'Set by each agent')}</option></select>`;
      const got = levelsOf(rec, role), levels = got && got.ok && Array.isArray(got.levels) ? got.levels : [];
      if (got && got.ok && !levels.length) return `<select data-reasoning="${role}" ${label} disabled><option>No reasoning</option></select>`;   // the model has none to choose
      if (!levels.length) return '';             // not known yet, or the list could not be read
      // nothing chosen: the model's default, shown as a placeholder is, and any level may still be chosen
      const set = (rec.reasoning || {})[role] || '', chosen = set || got.default || '';
      const unset = v => !set && v === chosen ? ' data-placeholder' : '';
      return `<select data-reasoning="${role}" ${label} data-default="${esc(got.default || '')}">` + (got.default ? '' : `<option value=""${unset('')}>Default</option>`)
        + [...levels, ...(chosen && !levels.includes(chosen) ? [chosen] : [])].map(v => `<option value="${esc(v)}"${v === chosen ? ' selected' : ''}${unset(v)}>${esc(name(v))}${v === got.default ? ' (default)' : ''}</option>`).join('')
        + '</select>';
    }
    const line = (rec, role) => `<span class="nb-reasoning" data-reasoning-of="${role}">${select(rec, role)}</span>`;
    // the column's heading, only while a line has a select: empty means hidden
    const head = rec => C.reasoningRoles(rec).some(role => select(rec, role)) ? 'Reasoning' : '';
    // each select drawn again in place when what it shows has changed: its levels arrived, its model or its owner changed
    function sync() {
      const rec = r();
      root.querySelectorAll('[data-reasoning-of]').forEach(span => {
        const html = select(rec, span.dataset.reasoningOf);
        if (span.drawn !== html) { span.drawn = html; span.innerHTML = html; }
      });
      const heading = root.querySelector('[data-reasoning-head]');
      if (heading) heading.textContent = head(rec);
    }
    return {line, head, sync};
  }
  // A model picked, entered, or left in its field: the recipe takes it at once. What the page shows of it waits for a
  // press to end, so a button pressed to leave the field does not move from under the pointer.
  let pressing=false,afterPress=null;
  if (globalThis.document) {   // a page's: once, however many factories it makes
  document.addEventListener('pointerdown',()=>{pressing=true;},true);
  for(const end of ['pointerup','pointercancel'])document.addEventListener(end,()=>{pressing=false;const show=afterPress;afterPress=null;if(show)setTimeout(show);},true);
  }
  // Only an explicit member edit reconciles participants. A loaded partial recipe keeps its choices; a stale
  // response, a failed request, or an empty member selection never supplies a replacement eligibility list.
  function memberChoices({C, r}) {
    let edited = null;
    const key = (rec, members = C.datasetsOf(rec)) => JSON.stringify([rec.benchmark, [...members].sort()]);
    const pending = () => edited && edited.rec === r() && edited.key === key(r()) ? edited : null;
    const mark = before => {
      const rec = r();
      if (!(C.standardBench(rec) || {}).suite || key(rec, before) === key(rec)) return false;
      edited = {rec, key: key(rec)};
      return true;
    };
    const accept = (ticket, choices) => {
      if (!ticket || ticket !== pending() || !C.datasetsOf(r()).length) return null;
      edited = null;
      const rec = r(), allowed = new Set(Object.keys(choices).filter(k => {
        const way = rec.options?.[k]?.way;
        return way === undefined || !choices[k] || choices[k].includes(way);
      }).concat((C.standardBench(rec).controls || []).map(c => c.key)));
      const removed = C.chosenOf(rec).filter(k => !allowed.has(k));
      if (removed.length) {
        rec.others = C.chosenOf(rec).filter(k => allowed.has(k));
        delete rec.other;
        for (const k of removed) if (rec.options) delete rec.options[k];
      }
      return removed;
    };
    return {mark, pending, accept};
  }
  return Object.assign(function NulliusStages(given) {
  const {root, schema, C, r, changed, shown, request} = given, $ = s => root.querySelector(s);
  const {esc, button, words, tile, radioOf, icon, machineTile, atMost, field, fixed, note, prereqHead, fieldErrors} = parts;
  const S = C.STEP, REVIEW = S.review;
  // what a unit is: the benchmark's, or a setup's own when only setups run (a conversation, where the paper batches its questions)
  const unitsOf = rec => { const b = C.standardBench(rec) || {}, runs = C.runsOf(rec), own = (b.setups || []).filter(x => runs.includes(x.key));
    return own.length && own.length === runs.length ? own[0].units : b.units || {noun: 'unit', nouns: 'units'}; };
  // settings as sub-tabs: [key, label, html]; the open one kept while it is there; `head` false: a page that heads them itself
  let setTab = '';
  const settingsTabs = (panes, head = true) => { panes = panes.filter(([, , h]) => h); if (!panes.length) return '';
    const open = panes.some(([k]) => k === setTab) ? setTab : panes[0][0];
    return (head ? '<div class="nb-sectionhead std-controlshead std-sethead"><h3>Settings</h3></div>' : '') + `<nav class="nb-subtabs" aria-label="Settings">${panes.map(([k, l]) => button(esc(l), `data-set-tab="${esc(k)}" aria-pressed="${k === open}"`, 'nb-subtab')).join('')}</nav>`
      + panes.map(([k, , html]) => `<div data-settings-pane="${esc(k)}"${k === open ? '' : ' hidden'}>${html}</div>`).join(''); };
  // A control's proof on a dataset: ✓ with what passed (when, in its title), ✕ with the value the last try
  // reached against its bound, or not run. Its source (nullius/standard/contract/definitions.py, SOURCES) is in its title.
  const SOURCE_SAYS = {official: 'from the authors', adapter: 'from Harbor\'s adapter', nullius: 'made by Nullius'};
  const bound = e => { const [k, v] = Object.entries(e || {})[0] || ['at_least', 1]; return [k === 'at_most' ? '>' : '<', v]; };
  // short: a proof that met a bound short of the full mark (prove.short_of) - its tick is not green, its bound on hover
  function proofOf(proven, failed, expect, short) {
    if (proven) return {state: short ? 'part' : 'ok', mark: 'check', text: (proven.passed || '') + (proven.limit ? ' · first ' + proven.limit : ''), title: [short, proven.limit && 'over the first ' + proven.limit, proven.shard && 'shard ' + proven.shard].filter(Boolean).join(' · ')};
    if (failed && failed.value !== undefined) { const [op, v] = bound(failed.expect || expect); return {state: 'no', mark: 'x', text: failed.value + ' ' + op + ' ' + v, title: 'not proven: ' + [failed.passed, ...(failed.problems || [])].filter(Boolean).join(' · ')}; }
    if (failed) return {state: 'no', mark: 'x', text: 'not proven', title: (failed.problems || []).join(' · ')};
    return {state: 'none', text: 'not run'};
  }
  const proofSpan = p => `<span class="std-proof std-proof-${p.state}" title="${esc(p.title || p.text)}">${p.mark === 'check' ? '<svg class="ic" aria-hidden="true"><use href="#i-check"/></svg>' : p.mark === 'x' ? '<svg class="ic" aria-hidden="true"><use href="#i-x"/></svg>' : ''} ${esc(p.text)}</span>`;
  // A control or a check as a plain chip: its name and its proof; where the control comes from is in its title.
  const controlChip = (c, proof = true, of = '') => `<span class="std-ctl" title="${of ? esc(of) + ' · ' : ''}${esc((c.key === 'nop' ? 'no answer at all' : c.key === 'oracle' ? 'the reference answers' : '') + ': must score ' + (c.must || (c.key === 'nop' ? 'nothing' : 'everything')))} - ${esc(SOURCE_SAYS[c.source] || c.source)}: ${esc(c.from)}"><b>${esc(c.key)}</b>${of ? `<em>${esc(of)}</em>` : ''}`
    + (proof ? proofSpan(proofOf(c.proven, c.failed, c.expect, c.short)) : '') + '</span>';
  // A check's chips on the Setup step: its proof on each chosen dataset (the first when none is), never a sum,
  // since a proof is a dataset's own and datasets can share tasks (GSM8K-Platinum is GSM8K test, cleaned).
  // Several: one row each, named by its dataset.
  const controlChips = (o, b, ids) => { if (b.suite) return ''; const chosen = b.datasets.filter(x => ids.includes(x.id)), ds = chosen.length ? chosen : b.datasets.slice(0, 1);
    const chip = x => controlChip(((x || {}).controls || []).find(c => c.key === o.key) || {...o, from: o.summary}, true, ds.length > 1 ? x.label : '');
    return ds.length > 1 ? `<span class="std-ctls">${ds.map(chip).join('')}</span>` : chip(ds[0]); };
  const checkChip = (name, proven, failed, says) => { const p = proofOf(proven, failed); if (p.state === 'ok') { p.title = [says, proven.passed, p.title].filter(Boolean).join(' · '); p.text = ''; }
    return `<span class="std-ctl std-checkchip"><b>${esc(name)}</b>${proofSpan(p)}</span>`; };
  // The grids drawn by the server and run by the card toolkit (tables.js): the standard's Setup step's for its benchmark
  // (/new-run/agents, from the Agents page's entries), and a page's own made by grid (the builder's Benchmark step's).
  // Each is kept while what it draws is the same, so a search or a filter survives each render, and its cards are
  // pressed as the recipe chooses (nullius-pick changes the recipe).
  const grid = g => { g.view = 'cards'; g.ref = ''; g.node = null; try { g.view = localStorage.getItem(g.store) === 'table' ? 'table' : 'cards'; } catch {} return g; };
  const grids = [
    {slot: 'nb-agent-grid', store: 'nb-agent-view', url: rec => '/new-run/agents?' + new URLSearchParams({benchmark: rec.benchmark,
      ...((C.standardBench(rec) || {}).suite ? {members: JSON.stringify(C.datasetsOf(rec))} : {})}) + '&', chosen: rec => C.chosenOf(rec)},
  ].map(grid);
  const memberEdits = memberChoices({C, r});
  const gridChoices = node => Object.fromEntries([...node.querySelectorAll('[data-pick]:not([disabled])')].map(e => {
    const ways = e.closest('[data-ways]')?.dataset.ways;
    return [e.dataset.pick, ways ? JSON.parse(ways) : null];
  }));
  const participantWays = (rec, o) => {
    const g = grids[0], ref = g.url(rec) + (g.view === 'table' ? 'view=table' : '');
    return g.node && g.ref === ref ? g.choices[o.key] : o.ways;
  };
  function membersChanged(before) {
    if (!memberEdits.mark(before)) return;
    const g = grids[0];
    g.ref = g.url(r()) + (g.view === 'table' ? 'view=table' : '');
    g.node = null;
    if (C.datasetsOf(r()).length) loadGrid(g, g.ref);
  }
  const placeGrids = (...more) => [...more, ...grids].forEach(placeGrid);
  function placeGrid(g) {
    const slot = $('#' + g.slot), rec = r();
    if (!slot) return;
    const ref = g.url(rec) + (g.view === 'table' ? 'view=table' : '');
    if (g.ref !== ref) { g.ref = ref; g.node = null; loadGrid(g, ref); }
    if (!g.node) { slot.setAttribute('aria-busy', 'true'); slot.innerHTML = '<div class="page-skeleton" aria-hidden="true">' + '<div class="skel skel-block"></div>'.repeat(3) + '</div>'; return; }
    slot.replaceWith(g.node);
    const chosen = g.chosen(rec);
    g.node.querySelectorAll('[data-pick]').forEach(b => {   // a card's toggle, or a row's box
      const on = !b.disabled && chosen.includes(b.dataset.pick);
      if (b.type === 'checkbox' || b.type === 'radio') b.checked = on; else b.setAttribute('aria-pressed', String(on));
    });
    // a choice made elsewhere (a recipe loaded) that the filters hide: the toolkit draws again, and it shows
    if (g.node.dataset.wired && [...g.node.querySelectorAll('[data-pick]')].some(b => b.matches('[aria-pressed="true"], :checked') && b.closest('[data-card], tr').hidden))
      g.node.querySelector('[data-search]')?.dispatchEvent(new Event('input'));
    g.after?.();
    if (!g.node.dataset.wired) {
      g.node.dataset.wired = '1';
      const cards = g.node.querySelector('[data-cards]'), table = g.node.querySelector('table[data-table]');
      if (cards) NulliusTable.cards(cards);
      const setups = g.node.querySelector('[data-setup-picks]');
      if (setups) NulliusTable.picks(setups);
      if (table) { NulliusTable.sticky(table); NulliusTable.wire(table); }
      g.node.querySelectorAll('.seg-toggle a').forEach(a => a.addEventListener('click', e => {
        e.preventDefault();
        g.view = new URL(a.href).searchParams.get('view') === 'table' ? 'table' : 'cards';
        try { localStorage.setItem(g.store, g.view); } catch {}
        placeGrid(g);
      }));
    }
  }
  async function loadGrid(g, ref) {
    const asked = g.request = {}, edit = g === grids[0] ? memberEdits.pending() : null;
    const res = await request(ref).catch(() => null);
    const html = res && res.ok ? await res.text().catch(() => null) : null;
    if (g.request !== asked || g.ref !== ref) return;   // another request, benchmark or view superseded this one
    if (html === null) {         // said once; the next render asks again
      g.ref = '';
      const slot = $('#' + g.slot);
      if (slot) { slot.removeAttribute('aria-busy'); slot.innerHTML = '<p class="nb-note nb-error">Could not load the list. Change step and come back to try again.</p>'; }
      return;
    }
    g.node = Object.assign(document.createElement('div'), {id: g.slot, innerHTML: html});
    g.choices = gridChoices(g.node);
    const removed = memberEdits.accept(edit, g.choices);
    if (removed) {
      if (removed.length) window.nulliusNotify?.('Removed setups that cannot run every selected member: ' + removed.map(k => C.standardOthers(r()).find(o => o.key === k)?.label || k).join(', ') + '.', {key: 'builder'});
      changed('plan');
    }
    if (g === grids[0]) changed('form');
    placeGrid(g);
  }
  // The standard's Agent step: who runs it - the agents or Modules on their grid, the chosen ones' settings as sub-tabs,
  // the checks with their proofs. `part`, for a page that shows the settings apart: 'grid', all but them; 'settings',
  // them alone, unheaded.
  function standardAgent(rec, part = '') {
    const b = C.standardBench(rec);
    const agent = b.family === 'agent', all = C.standardOthers(rec), others = all.filter(o => !o.control && (!o.setup || o.own));
    const setups = all.filter(o => o.setup && !o.own), controls = all.filter(o => o.control);
    // each chosen agent's options, at its vendor's default unless changed: {ref: {name: word}}
    const chosen = others.filter(o => C.chosenOf(rec).includes(o.key) && !o.why.length), mine = chosen.filter(o => !o.own);
    const optionsOf = o => { const mine = (rec.options || {})[o.key] || {}, opts = Object.entries(o.options || {});
      return !opts.length ? '' : `<div class="std-options">` + opts.map(([n, x]) => {
        const label = x.label || words(n);
        // one the benchmark sets for every agent that has it (recipe.py: agent_options), as its rules require
        if ((b.agent_options || {})[n] !== undefined) return fixed(label, (x.names || {})[b.agent_options[n]] || b.agent_options[n], b.label);
        // one a network tier sets the same way (network_requirements.AGENT_OPTIONS): no proxy holds a provider's own search
        const held = rec.network ? (schema.standardHere || {}).networkAgentOptions || {} : {};
        if (held[n] !== undefined) return fixed(label, (x.names || {})[held[n]] || held[n], 'Network');
        const ways = n === 'way' ? participantWays(rec, o) : null;
        const cur = mine[n] ?? ways?.[0] ?? x.default;
        const values = ways ? x.values.filter(v => ways.includes(v) || v === cur) : x.values;
        return x.values
          ? `<label class="nb-field std-optselect" title="${esc(x.summary)}">${esc(label)}<select data-std-option="${esc(n)}" data-std-option-of="${esc(o.key)}">${values.map(v => `<option value="${esc(v)}" ${v === cur ? 'selected' : ''} ${ways && !ways.includes(v) ? 'disabled' : ''}>${esc((x.names || {})[v] ? x.names[v] + (v === x.default ? ' (default)' : '') : v === 'default' ? 'Default' : v + (v === x.default ? ' (default)' : ''))}</option>`).join('')}</select></label>`
          : `<label class="nb-field std-optselect" title="${esc(x.summary)}${x.example ? esc(' e.g. ' + x.example) : ''}">${esc(label)}<input data-std-option="${esc(n)}" data-std-option-of="${esc(o.key)}" value="${esc(mine[n] ?? '')}" placeholder="${esc(x.default ?? '')} (its default)" spellcheck="false" autocomplete="off"></label>`;
      }).join('') + '</div>'; };
    // the chosen ones' settings, one tab each: the benchmark's own way, the benchmark's settings every agent takes, each one's own
    const controlTile = o => tile({attr: 'std-other', key: o.key, on: C.chosenOf(rec).includes(o.key), mark: o.key === 'nop' ? '<span class="brand-mark" aria-hidden="true"></span>' : icon('oracle'), title: o.label,
      tip: o.summary + (b.judged ? ' The judge still runs.' : ''), foot: controlChips(o, b, C.datasetsOf(rec))});
    const onSetups = setups.filter(o => C.chosenOf(rec).includes(o.key)).concat(chosen.some(o => o.own) ? [{label: b.procedure}] : []);
    const settings = settingsTabs([
          ...(chosen.length || onSetups.length ? [['shared', 'Every setup', benchOptions(rec, b, 'shared')]] : []),
          ...(C.runsOf(rec).includes('original') ? [['setup', b.procedure, benchOptions(rec, b, 'setup')]] : []),
          ...(mine.length ? [['yours', agent ? 'Selected agents' : 'Selected Modules', benchOptions(rec, b)]] : []),
          ...chosen.map(o => [o.key, o.label, o.own ? benchOptions(rec, b, 'own', o) : optionsOf(o)])], part !== 'settings');
    if (part === 'settings') return settings;
    return `<div class="nb-sectionhead"><h2>How should it answer?</h2></div>`
      + '<div id="nb-agent-grid"></div>'
      + (others.length || setups.length ? '' : note('None yet', 'Bring one in with the /import-standard skill, or by hand: docs/standard.md.'))
      + (part === 'grid' ? '' : settings)
      + (controls.length ? `<div class="nb-sectionhead std-controlshead std-sethead"><h3>Checks</h3></div><div class="nb-pick-grid">${controls.map(controlTile).join('')}</div>` : '')
      ;
  }
  // The standard's Limits step: the run's scope, its caps, what the record keeps, its time limits and the benchmark's own bounds.
  function standardLimits(rec) {
    const b = C.standardBench(rec), u = unitsOf(rec);
    const sets = b.datasets.filter(x => C.datasetsOf(rec).includes(x.id)), per = sets.length > 1 ? ' of each dataset' : '';
    // empty is the default, shown as the placeholder: every unit, one at a time, one attempt
    // of one dataset: its task set's, or its own list's (units), else all of it
    const ds = sets.length === 1 ? sets[0] : null, mine = ds && (ds.sets || []).find(s => s.name === ((rec.task_sets || {})[ds.id] || '').split('@')[0]);
    const listed = ds && Array.isArray((rec.units || {})[ds.id]) ? new Set(rec.units[ds.id]).size : 0;
    const all = mine ? String(mine.units) : listed ? String(listed) : ds && ds.units ? String(ds.units) : 'all', most = /^\d+$/.test(all) ? all : '';
    // the field takes that many at most: more would be all of them
    return '<div class="nb-sectionhead"><h2>Scope</h2></div><div class="nb-two">'
      + field('Number of ' + u.nouns, 'limit', rec.limit, {type: 'number', min: 1, max: most, placeholder: all,
          hint: 'Empty: all' + (most ? ' ' + most : '') + per + '. Else the first ones, in order.'})
      + field('Concurrent ' + u.nouns, 'concurrency', rec.concurrency, {type: 'number', min: 1, placeholder: rec.backend === 'boat' ? String((schema.standardHere || {}).boatSlots || 'Boat\'s limit') : '1'}) + '</div>'
      + '<div class="nb-two">' + field('Attempts per ' + u.noun, 'repeat', rec.repeat || '', {type: 'number', min: 1, placeholder: '1',
          hint: 'Each ' + esc(u.noun) + ' is run and scored this many times.'})
      + field('Retries after an error', 'retries', rec.retries ?? '', {type: 'number', min: 0, max: 9, placeholder: String(b.retries || 0),
          hint: 'Retry errors such as rate limits or crashes, but not failed ' + esc(u.nouns) + '.'}) + '</div>'
      // a conversation's most agent turns (recipe.py: run --max-turns): only a benchmark that holds conversations has turns
      + ((b.needs || []).includes('agent.conversation/v1')
        ? field('Turns per conversation', 'turns', rec.turns ?? '', {type: 'number', min: 1, placeholder: String((b.timeouts || {}).turns || ''),
            declared: ((b.timeouts || {}).catalogue || []).includes('turns')}) : '')
      // the most model calls a unit's agent may make, the whole unit through (recipe.py: run --max-calls); none calls no model
      // an agent's alone: a Module's route carries the benchmark's reader too (run.py refuses it)
      + (C.standardKeyless(rec) || (b.needs || []).some(n => n.startsWith('cap.')) ? '' : field('Model calls per ' + u.noun, 'max_calls', rec.max_calls ?? '', {type: 'number', min: 1, placeholder: 'none'}))
      // the whole run's, shared by its jobs (recipe.py); a run that calls no model spends nothing: no cap to offer
      + (C.standardKeyless(rec) ? '' : field('Spending cap (USD)', 'max_usd', rec.max_usd ?? '', {type: 'number', min: 0, placeholder: 'none'})
        + field('Spending cap per ' + u.noun + ' (USD)', 'max_usd_per_unit', rec.max_usd_per_unit ?? '', {type: 'number', min: 0, placeholder: 'none'})
        + exchangesKept(rec))
      + standardTimeLimits(rec, b, u) + benchLimits(rec, b);
  }
  // What each unit's relay keeps of its agent's calls, read on the trial's Conversation tab (recipe.py: run --exchanges):
  // the pictures and the text, the text alone (each picture's size and kind kept), or nothing; small cards, the first the default
  const KEEPS = [['whole', 'Pictures and text'], ['text', 'Text alone'], ['off', 'Nothing']];
  const exchangesKept = rec => { const radio = radioOf(KEEPS.map(([v]) => v), v => (rec.exchanges || 'whole') === v);
    return '<div class="std-exchanges-row"><span class="ui-field-copy" title="What each trial keeps of its calls to the model, shown on its Conversation tab. The pictures take most of the room.">Model calls saved</span>'
      + `<div class="std-valgrid std-exchanges" role="radiogroup" aria-label="Model calls saved">${KEEPS.map(([v, t]) => `<button type="button" class="nb-tile std-val" data-std-exchanges="${v}" ${radio(v)}><strong>${t}</strong></button>`).join('')}</div></div>`; };
  // The bounds the benchmark's upstream has of its own (its steps, its errors: options with ``limit``), in a section
  // of the benchmark's name after the run's scope and its time limits: those the chosen datasets and participants
  // take, each empty at its default, shown greyed - an agent's own under ``by`` (OSWorld's agents' steps).
  function benchLimits(rec, b) {
    const chosen = C.runsOf(rec), yours = chosen.some(k => !['original', 'model'].includes(k) && !(b.controls || []).some(x => x.key === k));
    const theirs = chosen.some(k => ['original', 'model'].includes(k));
    // a default by agent: the chosen own agents' one when they share it
    const own = [...new Set(C.ownChosen(rec).map(a => a.agent))], given = rec.bench_options || {};
    const of = k => k === 'agent' && own.length ? (own.length === 1 ? own[0] : '') : given[k] ?? (b.options[k] || {}).default;
    const rows = Object.entries(b.options || {}).filter(([, o]) => o.limit).sort(([, x], [, y]) => x.label.localeCompare(y.label))
      .filter(([, o]) => !o.datasets.length || C.datasetsOf(rec).some(id => o.datasets.includes(id)))
      .filter(([, o]) => (o.setups || ['yours']).some(s => s === 'yours' ? yours : chosen.includes(s)))
      .map(([n, o]) => {
        const [k, by] = Object.entries(o.by || {})[0] || [];
        // an agent's or a Module's run alone gets the benchmark's value for it (``yours``), the benchmark's own agents theirs
        const def = yours ? (!theirs && o.yours) || o.default : (k && by[of(k)]) || o.default;
        return `<label class="nb-field" title="${esc(o.summary)}">${esc(o.label)}<input class="nb-declared" data-bench-opt-select="${esc(n)}" type="number" min="1" step="1" value="${esc(given[n] ?? '')}" placeholder="${esc(def)}" aria-label="${esc(o.label)}" autocomplete="off"></label>`;
      });
    return rows.length ? `<div class="nb-sectionhead nb-sectionnext"><h2>${esc(b.label)}</h2></div>` + rows.join('') : '';
  }
  // a time limit's row, laid out as every other field of the step: its name and its unit
  const LIMIT_TIPS = {agent: 'A task that declares its own limit keeps it unless one is typed here.', verify: 'Each task\'s own check limit unless one is typed here.'};
  const minutesRow = (k, name, value, [placeholder, declared]) => `<label class="nb-field"${LIMIT_TIPS[k] ? ` title="${esc(LIMIT_TIPS[k])}"` : ''}>${esc(name)} (min)`
    + `<input${declared ? ' class="nb-declared"' : ''} aria-label="${esc(name)}" type="number" min="0.1" step="any" data-std-minutes="${k}" value="${value ?? ''}" placeholder="${esc(placeholder)}" autocomplete="off"></label>`;
  // The agent's limit while its field is empty, as [minutes, declared]: by priority, the benchmark's (a setup's own,
  // as its Original declares it, else its limits.turn_seconds), then the agent's, then Nullius's default. Participants
  // that would get different ones read "per setup"; a check (a control) has its own.
  function agentDefault(rec, b) {
    const d = b.timeouts || {}, m = s => String(+(s / 60).toFixed(2)), benchwide = (d.catalogue || []).includes('agent');
    const ofOne = k => { const s = (b.setups || []).find(x => x.key === k); return s && s.turn_seconds ? [s.turn_seconds, true] : [d.agent, benchwide]; };
    const each = C.runsOf(rec).filter(k => !(b.controls || []).some(x => x.key === k)).map(ofOne);
    const all = each.length ? each : [[d.agent, benchwide]];
    if (all.some(x => x[0] !== all[0][0])) return ['per setup', true];
    return [m(all[0][0]), all[0][1]];
  }
  // A unit's time limit for each phase, in minutes, forced on every participant (recipe.py: run --timeout);
  // empty keeps the default: the task's own when it declares one, else the benchmark's, else Nullius's.
  function standardTimeLimits(rec, b, u) {
    const d = b.timeouts || {}, t = rec.timeouts || {};
    // each field shows, greyed, the value used while it is empty; a task that declares its own keeps it
    const m = s => String(+(s / 60).toFixed(2));
    // [placeholder, declared]: the benchmark's or the agent's own reads as a value, Nullius's default stays grey
    const def = {setup: [m(d.setup), (d.catalogue || []).includes('setup')], image: [m(d.image), false], agent: agentDefault(rec, b), verify: ['per task', true], score: [m(d.score), (d.catalogue || []).includes('score')]};
    const label = (k, l) => k === 'agent' ? 'Execution, whole ' + u.noun : l;
    return '<div class="nb-sectionhead nb-sectionnext"><h2>Time limits</h2></div>'
      + C.STANDARD_PHASES.map(([k, l]) => minutesRow(k, label(k, l), t[k], def[k])).join('');
  }
  // The yes to an agent running as you: asked only for the local backend, where it is no sandbox. Its field names the
  // error asking for it, said under the box (fieldErrors).
  const consentBox = rec => `<label class="nb-field nb-consent"><span><input type="checkbox" data-field="unsandboxed" data-std-unsandboxed ${rec.unsandboxed ? 'checked' : ''}> Run it as me, not sandboxed</span></label>`;
  // A benchmark whose units each boot a VM of their own (OSWorld's guest): a Where option has a value declaring
  // one (needs.<value>.vm); vmMemory, that VM's memory in GB under the chosen values, 0 for none.
  const bootsVms = b => Object.values((b || {}).options || {}).some(o => o.step === 'where' && Object.values(o.needs || {}).some(n => n && n.vm));
  const vmMemory = (rec, b) => Math.max(0, ...Object.entries((b || {}).options || {}).filter(([, o]) => o.step === 'where')
    .map(([n, o]) => (((o.needs || {})[(rec.bench_options || {})[n] ?? o.default] || {}).vm || {}).memory_gb || 0));
  // Boat's sizes as the account offers them (nullius/standard/backends/boat.py, SIZES), each with why it cannot be chosen:
  // the account cannot start one, or it is too small to boot the unit's own VM (boat.fits).
  const boatSizes = (rec, b) => { const mem = vmMemory(rec, b);
    return ((schema.standardHere || {}).boatSizes || []).map(z => z.why ? {...z, note: 'Not on this account', why: 'Not on this account: ' + z.why}
      : mem && typeof z.memory_gb === 'number' && z.memory_gb <= mem ? {...z, note: 'Too small', why: `Too small for ${b.label}'s ${mem} GB VM`} : {...z, why: ''}); };
  // A container run's network tier (recipe.py: network, network_allow, network_hosts; run --network, --allow): what the
  // benchmark grants a unit beyond the model route, narrowed. Containers alone hold one, so it is asked under Container.
  function networkTier(rec, own) {
    const here = schema.standardHere || {}, tier = rec.network || '', allow = rec.network_allow || [], presets = C.networkPresets(rec) || [];
    // a setup runs the benchmark's own scripts, whose network no tier holds (recipe.py refuses it): nothing to choose
    const why = own ? `${own.label} runs the benchmark's own scripts, whose network no tier holds` : '';
    return '<div class="nb-sectionhead std-wherehead"><h3>Network</h3></div>'
      + `<div class="nb-pick-grid std-backends std-boat-sizes">${(here.networkTiers || []).map(t => tile({attr: 'std-network', key: t.key, on: tier === t.key && !(why && t.key),
          disabled: !!(why && t.key), why, note: why && t.key ? 'Not with ' + own.label : '', title: t.label, tip: t.says})).join('')}</div>`
      // what an allowlist lets through, under its own head: its presets are no more tiers
      + (tier === 'allowlist' && !why ? '<div class="nb-sectionhead std-wherehead"><h3>Allowlist</h3></div>'
        + (presets.length ? `<div class="nb-pick-grid std-backends std-boat-sizes">${presets.map(p => tile({attr: 'std-allow', key: p.key, on: allow.includes(p.key), title: p.label})).join('')}</div>` : '')
        + field('Hosts', 'network_hosts', rec.network_hosts || '', {placeholder: 'example.com:443 *.example.org'}) : '');
  }
  // Why a container cannot hold the recipe's units on `machines`: this machine's Docker, or what a setup needs of its
  // machine. Review's rule (nullius/standard/pages/recipe.py): a setup's image installs what has an install; nothing
  // else reaches its container
  function containerWhy(rec, machines) {
    const here = schema.standardHere || {}, b = C.standardBench(rec);
    const selected = C.standardOthers(rec).filter(o => C.chosenOf(rec).includes(o.key));
    const cannot = selected.some(o => o.setup) ? optionNeeds(rec).host.filter(n => (b.host || {})[n] && !b.host[n].install.length) : [];
    return (machines.includes('local') && here.docker ? 'Not on this machine: ' + here.docker : '')
      || (cannot.length ? cannot.map(n => b.host[n].label).join(', ') + ' cannot be provided in a container: choose local processes.' : '');
  }
  // an agent of the chosen runs as you on local processes (Review's rule, recipe.py): the yes to it is asked
  const agentRuns = rec => !!C.standardBench(rec) && C.standardOthers(rec).some(o => C.chosenOf(rec).includes(o.key) && !o.control && !o.setup && o.kind === 'agent');
  // How the units run, as a card or a select chooses it: Boat's sandboxes start from this machine alone; a network
  // tier is a container's
  const toBackend = (rec, backend) => {
    rec.backend = backend;
    if (backend === 'boat') rec.where = 'local';
    if (backend !== 'container') { delete rec.network; delete rec.network_allow; delete rec.network_hosts; }
  };
  // The standard's Where step. Machines: hosts (this machine, Settings hosts; one shard each) or Boat sandboxes (a VM
  // per unit, as many at once as the account runs), never both. How it runs: on hosts, local processes or a container;
  // in a sandbox, or for a benchmark whose units boot VMs of their own (which a container cannot start), fixed.
  // `part` 'body', for a page that titles the stage itself: all but its title; 'more', for a page that chooses the
  // machine and how it runs with one select (wherePick): what it leaves, a container's network, Boat's VM size, a
  // host's test, the benchmark's own Where options and what they need of the machines.
  function standardWhere(rec, part = '') {
    const here = schema.standardHere || {}, list = C.whereList(rec), H = schema.hosts || [], b = C.standardBench(rec);
    const sandboxes = rec.backend === 'boat', vms = bootsVms(b), noun = unitsOf(rec).noun;
    const backend = rec.backend || 'local';
    const selected = C.standardOthers(rec).filter(o => C.chosenOf(rec).includes(o.key));
    const agentRun = agentRuns(rec);
    const kind = (v, label, why = '') => `<button type="button" data-std-machines="${v}" aria-pressed="${(v === 'boat') === sandboxes}"${why ? ` disabled aria-disabled="true" title="${esc(why)}"` : ''}>${label}</button>`;
    const machine = (v, t, sub) => machineTile('std-where', v, t, sub, list.includes(v));
    const how = (v, t, sub, why) => tile({attr: 'std-backend', key: v, on: backend === v && !why, disabled: !!why, why, note: why ? (v === 'local' ? why : 'Not usable here') : v === 'local' ? 'Not sandboxed' : `Each ${noun} in a container`, mark: v === 'local' ? icon('terminal') : icon('container'), title: t, tip: sub});
    const hostTest = () => list.some(w => w !== 'local') ? button('Test connection', 'id="nb-test-host"') + ' <span id="nb-hosttest" class="nb-note"></span>' : '';
    // a person's tasks (origin custom) are refused by the compile instead, as recipe.py's note leaves them
    const dockerOnly = (b || {}).origin === 'custom' ? [] : Object.entries((b || {}).environments || {}).filter(([, e]) => !e.local_ok).map(([n]) => n);
    const web = agentRun && Object.values((b || {}).environments || {}).some(e => e.network);   // an agent's public web proxy
    // a VM benchmark's provider of one value goes on the fixed line; several are its cards (benchOptions)
    const provider = vms && Object.values(b.options || {}).find(o => o.step === 'where' && o.values && o.values.length === 1 && Object.values(o.needs || {}).some(n => n && n.vm));
    let sizes = '';
    if (sandboxes && !here.boat) {
      const offered = boatSizes(rec, b);
      const size = rec.boat_size || 'small';
      sizes = '<div class="nb-sectionhead std-wherehead"><h3>VM size</h3></div>'
        + `<div class="nb-pick-grid std-backends std-boat-sizes">${offered.map(z => tile({attr: 'std-boat-size', key: z.key, on: size === z.key && !z.why,
          disabled: !!z.why, why: z.why, note: z.note || z.spec, title: z.label})).join('')}</div>`;
    }
    const dockerNote = dockerOnly.length && backend !== 'container' && agentRun ? `<p class="nb-note nb-error">${esc(dockerOnly.join(', '))}: ${dockerOnly.length > 1 ? 'these environments need' : 'this environment needs'} a container - ${sandboxes ? 'in a Boat VM' : 'on local processes'} their units are recorded as not run.</p>` : '';
    if (part === 'more') return (sandboxes ? sizes : (backend === 'container' && !vms ? networkTier(rec, selected.find(o => o.setup)) : '') + hostTest())
      + (b ? benchOptions(rec, b, 'where') : '') + dockerNote + (sandboxes ? '' : hostSetup(rec));
    return (part === 'body' ? '' : '<div class="nb-sectionhead"><h2>Where does it run?</h2></div>')
      + `<div class="std-machines" role="group" aria-label="Machines">${kind('hosts', 'Hosts')}${kind('boat', 'Sandboxes', here.boatKey ? here.boat || '' : '')}</div>`
      + (sandboxes ? `<div class="std-boat-card${here.boat ? ' off' : ''}"><strong><img class="std-boat-logo on-light-bg" src="/static/brand/boat.svg" alt="" aria-hidden="true"><img class="std-boat-logo on-dark-bg" src="/static/brand/boat-dark.svg" alt="" aria-hidden="true">Boat</strong>${here.boat ? (here.boatKey ? `<span class="nb-error">${esc(here.boat)}</span>` : button('Add API Key', 'data-href="/settings#sandbox-boat-key"', 'nb-inlinebutton std-boat-key')) : ''}</div>` + sizes
        : `<div class="nb-pick-grid nb-where std-hosts">${machine('local', 'This machine', 'Runs here')}${H.map(h => machine(h.entry, h.label, 'Over SSH')).join('')}</div>`
        + hostTest())
      + '<div class="nb-sectionhead std-wherehead"><h3>Isolation</h3></div>'
      + (sandboxes || vms
        ? (vms && !sandboxes ? `<div class="nb-fixed std-isolation"><span>As you, on the machine</span><small>A container that Nullius starts cannot start the ${esc(noun)}s' VMs</small></div>` : '')
          + `<div class="nb-fixed std-isolation"><span>${vms ? `Each ${esc(noun)} in its own VM` : `The agent alone in each ${esc(noun)}'s VM`}</span>`
          + `<small>${vms ? (provider ? (sandboxes ? `${esc((provider.names || {})[provider.values[0]] || words(provider.values[0]))}, inside the ${esc(noun)}'s Boat VM` : `${esc(provider.label)}: ${esc((provider.names || {})[provider.values[0]] || words(provider.values[0]))}, used by ${esc(b.label)} itself`) : '') : 'Answers and keys stay on this machine'}</small></div>`
        : `<div class="nb-pick-grid std-backends">${how('local', 'Local processes', 'Its commands run as you, on the machine, not sandboxed.', C.containerOnly(rec) ? `Every ${noun} needs a container` : '')}`
          + how('container', 'Container', web ? 'Sandboxed: Nullius starts a container for each unit, whose only ways out are its relay and a public web proxy.'
            : 'Sandboxed: Nullius starts a container for each unit, whose only way out is its relay.', containerWhy(rec, list)) + '</div>'
          + (backend === 'container' ? networkTier(rec, selected.find(o => o.setup)) : ''))
      + (b ? benchOptions(rec, b, 'where') : '')
      + (agentRun && backend === 'local' ? consentBox(rec) : '')
      + dockerNote + (sandboxes ? '' : hostSetup(rec));
  }
  // Who runs it and Where, each one select, for a page that holds the run on one row (the Playground): the recipe the
  // cards would leave, by the same changes (on: data-std-agent, data-std-place). A recipe of several, or of what no
  // option is, reads as its own hidden option until another is chosen.
  const held = (value, options, now, placeholder = '') => options.some(([v, , why]) => v === value && !why) ? ''
    : `<option value="" selected hidden${placeholder}>${esc(now)}</option>`;
  const optionsOf = (value, options) => options.map(([v, t, why]) => `<option value="${esc(v)}"${v === value && !why ? ' selected' : ''}${why ? ` disabled title="${esc(why)}"` : ''}>${esc(t)}</option>`).join('');
  // the agents or Modules that fit, a benchmark's own and its setups among them; the checks are no one to choose here
  function agentPick(rec) {
    const b = C.standardBench(rec), chosen = C.chosenOf(rec), agent = b.family === 'agent';
    const all = C.standardOthers(rec).filter(o => !o.control && (!o.why.length || chosen.includes(o.key)));
    const on = all.filter(o => chosen.includes(o.key)), value = on.length === 1 ? on[0].key : '';
    const options = all.map(o => [o.key, o.label, o.why.join(' ')]);
    return `<select data-std-agent aria-label="${agent ? 'Agent' : esc(words(b.kind || 'Module'))}">`
      + held(value, options, on.length ? on.map(o => o.label).join(' + ') : 'Choose ' + (agent ? 'an agent' : 'a ' + (b.kind || 'Module')), on.length ? '' : ' data-placeholder')
      + optionsOf(value, options) + '</select>';
  }
  // each machine with each way to run on it (one way, for units that boot VMs of their own), and Boat's sandboxes; the
  // yes to running unsandboxed beside it while Local processes is chosen
  function wherePick(rec) {
    const here = schema.standardHere || {}, list = C.whereList(rec), vms = bootsVms(C.standardBench(rec));
    const backend = rec.backend || 'local', HOW = {local: 'Local processes', container: 'Container'};
    const boxed = C.containerOnly(rec) ? `Every ${unitsOf(rec).noun} needs a container` : '';     // as Local processes' card
    const options = [...[['local', 'This machine'], ...(schema.hosts || []).map(h => [h.entry, h.label])].flatMap(([m, t]) => vms ? [['local:' + m, t]]
      : [['local:' + m, t + ' · ' + HOW.local, boxed], ['container:' + m, t + ' · ' + HOW.container, containerWhy(rec, [m])]]),
      ['boat:local', 'Boat sandboxes', here.boatKey ? here.boat || '' : '']];
    const value = backend === 'boat' ? 'boat:local' : list.length === 1 ? (vms ? 'local' : backend) + ':' + list[0] : '';
    const now = backend === 'boat' ? 'Boat sandboxes' : C.whereLabel(rec) + (vms ? '' : ' · ' + (HOW[backend] || backend));
    return `<span><select data-std-place aria-label="Where">${held(value, options, now)}${optionsOf(value, options)}</select></span>`
      + (agentRuns(rec) && backend === 'local' ? consentBox(rec) : '');
  }
  // What the chosen options of the benchmark need: an embedding model, requirements of the machine (standard.json host).
  function optionNeeds(rec) {
    const b = C.standardBench(rec), out = {embeddings: [], host: []};
    if (!b) return out;
    // each participant's values, as the run gets them (definitions.bench_options_of): the setups chosen, and
    // 'yours' for every agent, Module or check; an option applies under its setups and its `when`
    const runs = C.runsOf(rec), setups = (b.setups || []).map(x => x.key);
    const scopes = [...runs.filter(k => setups.includes(k)), ...(runs.some(k => !setups.includes(k)) || !runs.length ? ['yours'] : [])];
    for (const scope of scopes) {
      const opts = Object.entries(b.options || {}).filter(([, o]) => (!o.datasets.length || C.datasetsOf(rec).some(id => o.datasets.includes(id)))
        && (o.setups || ['yours']).some(s => s === scope || (scope === 'yours' && s === 'agent')));
      const vals = Object.fromEntries(opts.map(([n, o]) => [n, (rec.bench_options || {})[n]
        ?? (scope === 'yours' && o.yours && !Object.keys(o.by || {}).length ? o.yours : o.default)]));
      for (const [n, o] of opts) {
        if (!Object.entries(o.when || {}).every(([k, vs]) => vs.includes(vals[k] ?? (b.options[k] || {}).default))) continue;
        const need = (o.needs || {})[vals[n]] || {};
        if (need.embeddings && !out.embeddings.includes(need.embeddings)) out.embeddings.push(need.embeddings);
        for (const h of need.host || []) if (!out.host.includes(h)) out.host.push(h);
      }
    }
    return out;
  }
  // The machines' setup for those requirements: each chosen machine's state, a check, an install on an explicit
  // click (sudo -n: a machine whose sudo asks for a password is told the commands instead), the commands to copy.
  const hostState = {};                                       // benchmark:entry:requirement -> {missing, error, said}
  function hostSetup(rec) {
    const b = C.standardBench(rec), need = optionNeeds(rec).host;
    if (!b || !need.length) return '';
    // a container setup's image installs what it can, and Review refuses the rest: nothing is asked of a machine
    const chosen = C.standardOthers(rec).filter(o => C.chosenOf(rec).includes(o.key));
    if ((rec.backend || 'local') === 'container' && chosen.length && chosen.every(o => o.setup)) return '';
    const reqs = need.map(n => [n, (b.host || {})[n]]).filter(([, r]) => r);
    const local = ((schema.standardHere || {}).host || {})[b.key] || {};
    const lacks = [];                     // a chosen machine known to lack one: said once, under the requirements
    return reqs.map(([name, req]) => {
      const lines = req.install || [];
      const machines = C.whereList(rec);
      const rows = machines.map(w => {
        const st = hostState[b.key + ':' + w + ':' + name] || (w === 'local' ? {missing: local[name] ? {[name]: local[name]} : {}} : null);
        const missing = st && st.missing && st.missing[name];
        if (missing && missing.length) lacks.push(`${w === 'local' ? 'This machine' : C.machineLabel(w)} lacks ${req.label} (${missing.join(', ')})`);
        const state = !st ? 'Not checked' : st.error ? st.error : missing && missing.length ? 'Missing' : 'Ready';
        const attrs = `data-hostreq-name="${esc(name)}"`;
        return `<div class="std-hostreq-row">${machines.length > 1 || w !== 'local' ? `<strong>${esc(w === 'local' ? 'This machine' : C.machineLabel(w))}</strong>` : ''}`
          + `<span class="std-hostreq-names">${esc(req.summary || req.label)}</span>`
          + `<div class="std-hostreq-actions"><span class="${!st || st.error || missing && missing.length ? 'nb-error' : ''}"${missing ? ` title="${esc(missing.join(', '))}"` : ''}>${esc(state)}</span>`
          + button('Check', `data-hostreq-check="${esc(w)}" ${attrs}`, 'nb-button')
          + (lines.length && (missing && missing.length || st && st.error) ? button('Install', `data-hostreq-install="${esc(w)}" ${attrs}`, 'nb-button nb-primary') : '')
          + `</div>${st && st.said ? `<small>${esc(st.said)}</small>` : ''}</div>`;
      }).join('');
      return `<div class="nb-sectionhead std-wherehead"><h3>${esc(req.label)}</h3></div><div class="std-hostreq">${rows}`
        + (lines.length ? `<details><summary>Install manually</summary><div class="std-code"><div class="std-code-head"><span></span><button type="button" class="std-copy" data-copy-code>Copy</button></div><pre><code>${esc(lines.join('\n'))}</code></pre></div></details>` : '') + '</div>';
    }).join('') + (lacks.length ? `<p class="nb-note nb-error std-hostreq-lacks" role="status">${esc(lacks.join('; '))}: ${esc(b.label)} cannot run there. Run waits until it is there.</p>` : '');
  }
  async function hostReq(entry, what, name) {
    const rec = r(), b = C.standardBench(rec), key = b.key + ':' + entry + ':' + name;
    hostState[key] = {...(hostState[key] || {}), said: what === 'install' ? 'Installing…' : 'Checking…', error: ''};
    changed('form');
    try {
      const res = await request('/new-run/host/' + what, {method: 'POST', headers: {'X-CSRF-Token': schema.csrf},
        body: new URLSearchParams({entry, benchmark: b.key, requirements: name})});
      const j = await res.json();
      if (what === 'install' && j.ok) return hostReq(entry, 'check', name);
      hostState[key] = j.ok ? {missing: j.missing || {}} : {...(hostState[key] || {}), error: j.error || ('HTTP ' + res.status), said: j.manual ? 'Use Install manually below' : ''};
    } catch (e) { hostState[key] = {error: String(e)}; }
    changed('form');
  }
  // A benchmark's own options (a search, a mode), for the chosen datasets they apply to, and what a value needs of this
  // machine. Those an agent's or Module's run takes ('yours') on the Setup step, with the agents; those only a setup
  // takes (a retriever, a top-k of the paper's pipeline) in the procedure's tab, while it runs.
  // A benchmark with agents of its own: its agent option is each one's own choice, and an option whose `when` names
  // agents is in the tab of each of them (scope 'own', `agent` the one); else the options of `scope`.
  function benchOptions(rec, b, scope = 'yours', agent = null) {
    const local = ((schema.standardHere || {}).host || {})[b.key] || {};
    const chosen = C.runsOf(rec), owned = C.ownAgentsOf(b).length > 0;
    const given = {...(rec.bench_options || {}), ...(agent ? {agent: agent.agent} : {})};
    return Object.entries(b.options || {}).filter(([, o]) => !o.limit && o.step === (['where', 'dataset'].includes(scope) ? scope : ''))   // a bound of the upstream's own is with the limits
      .filter(([n, o]) => !owned || (n !== 'agent' && (scope === 'own') === !!(o.when || {}).agent))
      .filter(([, o]) => !o.datasets.length || C.datasetsOf(rec).some(id => o.datasets.includes(id)))
      // one that applies only under another's values (a top-k, only with a retrieval) is left out otherwise
      .filter(([, o]) => Object.entries(o.when || {}).every(([k, vs]) => vs.includes(given[k] ?? (b.options[k] || {}).default)))
      .filter(([, o]) => {
        if (scope === 'own') return true;
        const on = o.setups || ['yours'];
        if (o.step) return on.some(s => s === 'yours' ? chosen.some(k => !(b.setups || []).some(x => x.key === k)) : chosen.includes(s));
        const shared = on.includes('yours') && on.includes('original');
        if (scope === 'shared') return shared;
        if (shared) return false;
        // 'agent': an agent's run alone takes it, shown with the agents
        return scope === 'setup' ? !on.includes('yours') && !on.includes('agent') && on.some(k => chosen.includes(k)) : on.includes('yours') || on.includes('agent');
      })
      .map(([n, o]) => {
      // the defaults of the participants it applies to: the setups' own, an agent's or a Module's (yours) when it
      // has one; a value some setups alone take (only) is left out when none of them runs
      const yours = ['shared', 'yours'].includes(scope) && chosen.some(k => !(b.setups || []).some(x => x.key === k)),
        theirs = scope !== 'yours' && (o.setups || []).some(s => chosen.includes(s));
      const defaults = new Set([...(theirs || !yours ? [o.default] : []), ...(yours ? [o.yours && !Object.keys(o.by || {}).length ? o.yours : o.default] : [])]);
      const values = o.values && o.values.filter(v => !(o.only || {})[v] || o.only[v].some(s => chosen.includes(s)));
      const given_ = (rec.bench_options || {})[n], cur = given_ ?? [...defaults][0];
      if (values) o = {...o, values};
      if (scope === 'where' && o.values.length === 1 && Object.values(o.needs || {}).some(x => x && x.vm)) return '';   // on the How it runs line
      if (scope === 'where' && o.values.length === 1) return `<div class="nb-sectionhead std-wherehead"><h3 title="${esc(o.summary)}">${esc(o.label)}</h3></div><p class="nb-fixed"${(o.about || {})[cur] ? ` title="${esc(o.about[cur])}"` : ''}>${esc((o.names || {})[cur] || cur)}</p>`;
      if (o.pattern) return `<label class="nb-field std-optselect" title="${esc(o.summary)}${o.example ? esc(' e.g. ' + o.example) : ''}">${esc(o.label)}<input data-bench-opt-select="${esc(n)}" value="${esc(cur === o.default ? '' : cur)}" placeholder="${esc(o.default === 'default' && !o.limit ? 'Provider default' : o.default)}" aria-label="${esc(o.label)}" pattern="${esc(o.pattern)}" autocomplete="off" spellcheck="false"></label>`;
      const on = v => given_ === undefined ? defaults.has(v) : v === cur, radio = radioOf(o.values, on);
      const tileOf = v => { const need = (o.needs || {})[v] || {};
        const foot = [need.embeddings ? `<span class="nb-tick" title="${esc(need.embeddings)} through the run's relay">${need.embeddings.includes('/') ? 'OpenRouter key' : 'OpenAI or OpenRouter key'}</span>` : '',
          need.reranker ? `<span class="nb-tick">reranker ${esc(need.reranker)}</span>` : '',
          ...(need.host || []).filter(h => local[h]).map(h => `<span class="nb-tick no" title="${esc(((b.host || {})[h] || {}).summary || '')}">needs ${esc(((b.host || {})[h] || {}).label || h)}</span>`),
          defaults.has(v) ? '<span class="nb-tag">default</span>' : ''].join('');
        return tile({attr: 'bench-opt', key: n, data: ` data-bench-val="${esc(v)}"`, on: on(v), radio: radio(v), title: (o.names || {})[v] || v, mark: '', tip: (o.about || {})[v] || '', foot}); };
      return `<div class="nb-sectionhead std-wherehead"><h3 title="${esc(o.summary)}">${esc(o.label)}${o.datasets.length ? ' · ' + esc(o.datasets.join(', ')) : ''}</h3></div>`
        // by the data: every value with its line (or a need) - cards of one size, the line whole; plain values - one small
        // card each, all one size, or a select past five of them (a line some have is their tooltip)
        + (o.values.some(v => ((o.needs || {})[v] || {}).embeddings || ((o.needs || {})[v] || {}).reranker || (((o.needs || {})[v] || {}).host || []).some(h => local[h]))
          ? `<div class="nb-pick-grid std-optgrid" role="radiogroup" aria-label="${esc(o.label)}">${o.values.map(tileOf).join('')}</div>`
          : o.values.length > 5
          ? `<label class="nb-field std-optselect"><select data-bench-opt-select="${esc(n)}" aria-label="${esc(o.label)}">${o.values.map(v => `<option value="${esc(v)}"${v === cur ? ' selected' : ''} title="${esc((o.about || {})[v] || '')}">${esc(v === 'default' && !(o.names || {})[v] ? 'Default' : ((o.names || {})[v] || v) + (defaults.has(v) ? ' (default)' : ''))}</option>`).join('')}</select></label>`
          : `<div class="std-valgrid" style="--w:${Math.max(7, ...o.values.map(v => String((o.names || {})[v] || v).length))}ch" role="radiogroup" aria-label="${esc(o.label)}">${o.values.map(v => `<button class="nb-tile std-val" data-bench-opt="${esc(n)}" data-bench-val="${esc(v)}" ${radio(v)} title="${esc((o.about || {})[v] || (defaults.has(v) ? 'default' : v))}"><strong>${esc((o.names || {})[v] || v)}</strong>${defaults.has(v) ? '<small>default</small>' : ''}</button>`).join('')}</div>`);
    }).join('');
  }
  // What Where holds that its benchmark or the account cannot take, changed before Where is drawn (drawing changes
  // nothing): a container for units that boot VMs, local processes where every unit needs a container, a Boat size the
  // account cannot start or too small for their VM.
  function keepWhere(rec) {
    const here = schema.standardHere || {}, b = C.standardBench(rec), vms = bootsVms(b);
    if (vms && rec.backend === 'container') {                               // recipe.py refuses it: nothing to choose
      rec.backend = 'local'; delete rec.network; delete rec.network_allow; delete rec.network_hosts;      // a tier is a container's
    }
    C.keepContainer(rec);
    if (rec.backend === 'boat' && !here.boat) {
      const offered = boatSizes(rec, b), fit = offered.find(z => !z.why);
      if (fit && !offered.some(z => z.key === (rec.boat_size || 'small') && !z.why)) rec.boat_size = fit.key;
    }
  }
  async function testHost(entry){
    if(entry==='local')return;
    const out=$('#nb-hosttest'), st=root.querySelector(`[data-host-state="${CSS.escape(entry)}"]`);
    out.textContent='testing…';
    try{const res=await request('/settings/hosts/test',{method:'POST',headers:{'X-CSRF-Token':schema.csrf},body:new URLSearchParams({entry})});const j=await res.json();
      // only what can stop this recipe there: docker for a Harbor run, docker or podman for the standard's container backend (uv is installed when missing)
      const rec=r(),harbor=rec.harness==='harbor',needsEngine=harbor||(C.isStandard(rec)&&rec.backend==='container');
      const engine=harbor?(j.docker?'docker':null):j.engine,engineOk=engine&&j[engine+'_ok'];
      out.innerHTML=!j.ok?'<svg class="ic" aria-hidden="true"><use href="#i-alert-circle"/></svg> '+esc(j.error||('HTTP '+res.status)):needsEngine&&!engineOk?'<svg class="ic" aria-hidden="true"><use href="#i-check-circle"/></svg> Connected · <svg class="ic" aria-hidden="true"><use href="#i-alert-circle"/></svg> '+esc((engine?engine+' not usable by this user':(harbor?'docker':'docker or podman')+' missing')+': this run needs it'):'<svg class="ic" aria-hidden="true"><use href="#i-check-circle"/></svg> Connected';
      if(st){st.textContent=j.ok?'connected':'unreachable';st.className='nb-state nb-hoststate '+(j.ok?'':'warn');}
      if(j.ok&&C.isStandard(r())&&optionNeeds(r()).host.length)hostReq(entry,'check');   // and what the chosen search needs of it
    }catch(e){out.innerHTML='<svg class="ic" aria-hidden="true"><use href="#i-alert-circle"/></svg> '+esc(e);}
  }
  // The standard's recipe as the server compiles it from the definitions (POST
  // /new-run/runner). Nothing typed here is a command; Run sends the choices.
  let runnerOut = null, runnerKey = '', runnerOutKey = '', runnerTimer, runnerServed = null;
  let compiled;   // what the page checks: refreshPlan's
  // Served by's rows (servedRows above), given the models the server last named and what decided them (C.servedCompiled),
  // and the reasoning selects: each made when first used, so that making the factory asks nothing of the page. Served
  // by's providers are the picker's (model-picker.js, loaded first by a page that draws these stages)
  let servedMade, reasoningMade;
  const served = () => servedMade || (servedMade = servedRows({C, root, r, esc, button, compiled: () => runnerServed, providers: window.NulliusServingProviders,
    typing: role => !!root.querySelector(`[data-field="${role === 'model' ? role : role + '_model'}"][data-typing]`)}));
  const reasoning = () => reasoningMade || (reasoningMade = reasoningSelects({C, root, r, esc, request, csrf: schema.csrf, compiled: () => runnerOut}));
  const servedField = (rec, role) => served().field(rec, role), syncServed = () => served().sync(), acceptCompile = (...a) => served().acceptCompile(...a);
  const reasoningLine = (rec, role) => reasoning().line(rec, role), reasoningHead = rec => reasoning().head(rec), syncReasoning = () => reasoning().sync();
  // The standard's, a role's on its line, the same choices; the judge's and the user simulator's are Same as the
  // agent, or another that serves chat.
  const roleProvider = (rec, role, who) => {
    const own = role !== 'model', offered = own ? C.roleProvidersOf() : C.providersOf(rec), agent = C.choiceOf(rec);
    const kind = p => p.split(':')[0], set = C.available();
    const have = set.filter(p => offered.includes(kind(p))), current = own ? (C.ownRole(rec, role) ? C.roleChoiceOf(rec, role) : '') : agent;
    // the agent's line: one set that cannot serve it, greyed, with what it cannot serve
    const refused = own ? [] : set.filter(p => !offered.includes(kind(p)));
    // only those set. A recipe's own choice not among them shows as none chosen.
    const shown = have.filter(p => !own || p !== agent);
    const options = [...(own ? ['', ...shown] : shown).map(p => [p, p ? C.labelOf(p) : 'Same as ' + who.toLowerCase().replace('module', 'Module')]),
      ...refused.map(p => [p, C.labelOf(p) + ' · does not serve ' + C.refusedPart(rec, kind(p)), true])];
    const none = !options.some(([v, , off]) => v === current && !off) ? '<option value="" selected hidden data-placeholder>Choose a provider</option>' : '';
    return `<select data-field="${own ? role + '_provider' : 'provider'}" aria-label="Provider, ${esc(own ? role : who.toLowerCase())}"${options.some(([, , off]) => !off) ? '' : ' disabled'}>${none}${options.map(([v, t, off]) => `<option value="${esc(v)}" ${v === current && !off ? 'selected' : ''}${off ? ' disabled' : ''}>${esc(t)}</option>`).join('')}</select>`;
  };
  // A role's model field, listing its own provider's models (model-picker.js), or its fixed model like the paper.
  // None while its provider is not one set in Settings, as its Provider list then shows none chosen.
  const modelInput = (rec, role, key, value, placeholder, name) => !C.available().includes(C.roleChoiceOf(rec, role)) ? '' : `<input aria-label="Model, ${esc(name.toLowerCase())}" data-field="${key}" value="${esc(value)}" list="nb-models" data-model-provider="${esc(C.roleChoiceOf(rec, role))}" placeholder="${esc(placeholder)}" autocomplete="off" spellcheck="false">`;
  const fixedModel = (value, whose) => `<span class="nb-fixed">${esc(value)} (${whose})</span>`;
  // One line of the Model step: the role, what it does on hover, its provider, model, reasoning and Served by. Each
  // cell's own word shows where the lines stack (a phone), the heads above them elsewhere.
  // `line`, a role's cells alone on a line of the page's own: no empty Served by, no word of a cell's own (its page names
  // them once)
  const cell = (word, html) => `<span class="nb-field std-role-cell"><small class="std-role-word">${word}</small>${html}</span>`;
  const roleCells = (rec, role, model, who, line = false) => { const at = (word, html) => cell(line ? '' : word, html);
    return at('Provider', roleProvider(rec, role, who)) + at('Model', model) + at('Reasoning', reasoningLine(rec, role))
      + (line && !C.servedRoles(rec).includes(role) ? '' : at(C.servedRoles(rec).includes(role) ? 'Served by' : '', servedField(rec, role))); };
  const roleLine = (rec, role, name, tip, model, who) => `<div class="std-role" data-role-line="${role}"><span class="ui-field-copy std-role-name"${tip ? ` title="${esc(tip)}"` : ''}>${esc(name)}</span>`
    + roleCells(rec, role, model, who) + '</div>';
  // What Run waits for, said once here: a key not set, headed so, with its Settings link; a provider that cannot serve
  // the recipe as an error, left to a standard recipe's compile (localErrors, recipe.py). A set key says nothing.
  const keyLine = rec => {
    const blocked = C.providerBlocker(rec, ''), p = C.blockedProvider(rec);
    if (!blocked) return '';
    if (C.unservedBlocker(rec)) return C.isStandard(rec) ? '' : `<p class="nb-error">${esc(blocked)}</p>`;
    // none set: Settings opens on its providers, to add any; else on the key this recipe waits for
    const at = C.available().length ? C.needsOf(p) : 'providers';
    return note('Not set in Settings', esc(blocked) + (p ? ' ' + button('Settings', `data-href="/settings#${at}"`, 'nb-inlinebutton') : ''));
  };
  function modelChoiceCards(rec) {
    if ((C.standardBench(rec) || {}).suite) return '';     // each member keeps its own judge and user simulator
    if ((C.standardBench(rec) || {}).origin === 'custom') return '';     // a person's own tasks: no paper, no leaderboard
    const hasPaper = C.paperOffered(rec), on = rec.model_choice || 'any';
    return `<div class="nb-pick-grid std-optgrid" role="group" aria-label="Model choice">${tile({attr:'model-choice',key:'paper',title:'Like the paper',on:on==='paper',disabled:!hasPaper,why:'Paper models unavailable',note:hasPaper?'':'Paper models unavailable'})}`
      + (C.leaderboard(rec) ? tile({attr:'model-choice',key:'leaderboard',title:'Like the leaderboard',on:on==='leaderboard'}) : '')
      + `${tile({attr:'model-choice',key:'any',title:'Any of your choice',on:on==='any'})}</div>`;
  }
  // The standard's Model step: a line per role, each its provider, its model, its reasoning and its Served by; like the
  // paper or the leaderboard, their models. `part` 'line', for a page that holds the run on one row: the agent's
  // cells alone, none for a run that calls no model; 'judge', the judge's cells alone.
  function standardModel(rec, part = '') {
    const b = C.standardBench(rec);
    if (C.standardKeyless(rec))
      return part === 'line' ? '' : `<div class="nb-sectionhead"><h2>Choose the model.</h2></div>` + note('No model needed', 'A control calls no model, and its run is handed no key at all.');
    const lb = rec.model_choice === 'leaderboard' ? C.leaderboard(rec) : null, paper = rec.model_choice === 'paper' || !!lb;
    // a line per role: the agent's model, the user simulator its conversations need, the judge that grades - each its
    // official one unless named; like the paper, the official one; like the leaderboard, its own and the options it fixes
    const who = 'Main model';
    const model = modelInput(rec, 'model', 'model', rec.model, paper && C.paperListed(rec) ? 'Choose a paper model' : 'Search or enter a model ID', who);
    if (part === 'line') return roleCells(rec, 'model', model, who, true);
    // the judge's model: the official one unless named; with none (retired, or each run names one), named here
    const named = b.judge_retired || !b.judge, judgeModel = () => modelInput(rec, 'judge', 'judge_model', rec.judge_model || '', named ? 'Search or enter a model ID' : C.judgeOf(rec) + ' (official)', 'Judge');
    if (part === 'judge') return roleCells(rec, 'judge', judgeModel(), who, true);
    const lines = [roleLine(rec, 'model', who, '', model, who)];
    if (b.simulator) lines.push(roleLine(rec, 'simulator', 'User simulator', (b.needs.includes('agent.conversation/v1') ? 'Plays the user in every conversation.' : 'Plays the desktop’s chat contacts.') + ' Empty: ' + b.label + "'s official one; another compares only with runs that used it.",
      paper ? fixedModel(lb && lb.simulator || b.simulator, lb && lb.simulator ? 'leaderboard' : 'official') : modelInput(rec, 'simulator', 'simulator_model', rec.simulator_model || '', b.simulator + ' (official)', 'User simulator'), who));
    if (b.judged) lines.push(roleLine(rec, 'judge', 'Judge', named ? 'Grades the answers.' : 'Grades the answers. Empty: ' + b.label + "'s official judge; another compares only with runs that used it.",
      paper ? fixedModel(lb && lb.judge || C.judgeOf(rec), lb && lb.judge ? 'leaderboard' : 'official') : judgeModel(), who));
    // a judge beside the benchmark's score, never its own: run only when a model is named
    if (b.experiment_judge && !paper) lines.push(roleLine(rec, 'judge', b.experiment_judge.label + ' (experiment)', 'A second score beside ' + b.label + "'s, never in its place. Empty: none. Its source used " + b.experiment_judge.model + '.',
      modelInput(rec, 'judge', 'judge_model', rec.judge_model || '', 'None', b.experiment_judge.label), who));
    // the Model heading, only while a line shows a model
    const modelHead = /list="nb-models"|class="nb-fixed"/.test(lines.join('')) ? 'Model' : '';
    return `<div class="nb-sectionhead"><h2>Choose the model.</h2></div>` + modelChoiceCards(rec)
      + `<div class="std-roles" role="group" aria-label="Models"><div class="std-roles-head" aria-hidden="true"><span></span><small>Provider</small><small>${modelHead}</small><small data-reasoning-head>${reasoningHead(rec)}</small><small>${C.servedRoles(rec).length ? 'Served by' : ''}</small></div>${lines.join('')}</div>`
      + (lb ? Object.entries(lb.bench_options || {}).map(([k, v]) => fixed((b.options[k] || {}).label || k, ((b.options[k] || {}).names || {})[v] || v, 'leaderboard')).join('') : '')
      + keyLine(rec);
  }
  // the tasks ticked that the plan no longer holds (a lower number, another option): unticked, said once
  function dropStartTasks(rec, errors) {
    let changed = false;
    for (const e of errors || []) {
      const chosen = (rec.start_with || {})[e.dataset];
      if (!e.dropped || !Array.isArray(chosen)) continue;
      const gone = chosen.filter(id => e.dropped.includes(id)), u = (C.standardBench(rec) || {}).units || {noun: 'unit', nouns: 'units'};
      if (!gone.length) continue;
      C.setStartWith(rec, e.dataset, chosen.filter(id => !e.dropped.includes(id)));
      window.nulliusNotify?.(`Unticked ${gone.length} ${gone.length === 1 ? u.noun : u.nouns} no longer in the plan: ${gone.join(', ')}.`);
      changed = true;
    }
    return changed;
  }
  function compileRunner() {
    const rec = r(), key = JSON.stringify(rec);
    if (key === runnerKey) return;
    runnerKey = key;
    if (shown(REVIEW)) holdRun();
    if (Object.values(rec.start_with || {}).some(Array.isArray)) {
      runnerOut = {errors: [{step: S.dataset, message: 'Checking the tasks ticked.'}], notes: [], review: []};
      if (shown(REVIEW)) changed('form');
    }
    clearTimeout(runnerTimer);
    runnerTimer = setTimeout(async () => {
      let out;
      try {
        const res = await request('/new-run/runner', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': schema.csrf}, body: JSON.stringify({recipe: rec})});
        out = await res.json();
      } catch (e) { out = {errors: [{step: REVIEW, message: 'The recipe could not be compiled here: ' + e}], notes: [], review: []}; }
      const accepted = acceptCompile(r(), runnerServed, out, key, runnerKey);
      runnerServed = accepted.served;
      if (shown(S.model)) syncServed();
      if (!accepted.current) return;
      const dropped = dropStartTasks(r(), out.errors);
      runnerOut = out; runnerOutKey = key;
      if (shown(S.model)) syncReasoning();
      if (shown(REVIEW) || dropped && shown(S.dataset)) changed('form');
      changed('plan');
    }, 120);
  }
  // The Review step: a row per step with its errors under it, the notes, the prerequisites' place and the run panel. Harbor's
  // rows are the core's. `part`, for a page that shows every stage at once and their errors once (localErrors): 'rows',
  // the rows alone; 'run', the notes, the prerequisites and the run panel.
  function review(rec, part = '') {
    const own=C.isStandard(rec);
    // the standard's review names Where itself (recipe.py): its machines and its backend
    const rows=own?[...((runnerOut&&runnerOut.review)||[]),...(C.isStandard(rec)?[]:[[S.where,'Where',C.whereLabel(rec)]])]:C.review(rec);
    const run='<div id="nb-reviewnotes"></div>'+(schema.local?'<section id="nb-prereq" class="nb-prereq" aria-live="polite"></section>':'')+runPanel();
    // a step's errors under its last row (refreshPlan); those of a step with no row, after them all
    const lists=part!=='rows', row=([i,t,v],k)=>`<div class="nb-reviewrow"><div><small>${t}</small><strong>${esc(v)}</strong></div>${button('Edit',`data-step="${i}"`)}</div>`+(!lists||rows.slice(k+1).some(([j])=>j===i)?'':`<div class="nb-errorlist" data-errors-of="${i}" hidden></div>`);
    if(part==='rows')return rows.map(row).join('');
    if(part==='run')return run;
    return '<div class="nb-sectionhead"><h2>Review the experiment.</h2></div>'+rows.map(row).join('')+'<div id="nb-errors" class="nb-errorlist" hidden></div>'+run;
  }
  // The errors of the steps shown. The Model step says none over a model being typed, nor before one is chosen or its
  // field left (or Review shown, the person gone past it or shown it beside the rest).
  let modelActed=false;
  function localErrors() {
    const rec=r(),el=document.activeElement,typing=root.contains(el)&&el.dataset.typing;
    if(shown(REVIEW))modelActed=true;
    // nor the last check's while the next is on its way
    const quiet=shown(S.model)&&(typing||C.isStandard(rec)&&runnerKey!==runnerOutKey);
    $('#nb-localerrors').textContent=fieldErrors($('#nb-form'),compiled.errors.filter(e=>shown(e.step)&&!(quiet&&e.step===S.model)&&!e.shown&&!(e.unset&&!modelActed)),esc).map(e=>e.message).join(' ');
  }
  function commitModel(el) {
    if(document.activeElement===el&&!document.hasFocus())return;   // the window lost the focus, not the field: still being typed
    const rec=r(),key=el.dataset.field,value=el.value.trim(),edited=value!==(rec[key]||'');
    modelActed=true;delete el.dataset.typing;
    if(edited){
      if(rec.modelFormat!=='provider-id'){for(const k of ['model','userModel','evalModel'])if(typeof rec[k]==='string')rec[k]=C.bareModel(rec[k]);rec.modelFormat='provider-id';}
      C.setModelOf(rec,key,value);changed('draft');   // the field's pin goes with its model
    }
    const show=()=>{syncServed();syncReasoning();changed('plan');};      // asks nothing of a recipe already checked
    if(pressing)afterPress=show;
    else queueMicrotask(show);
  }
  // The recipe checked again: by the server for the standard, by the core for Harbor; its errors said under the steps shown,
  // and under Review's rows.
  function refreshPlan() {
    const rec=r();
    if(C.isStandard(rec)){
      compileRunner();
      const out=runnerOut||{errors:[],notes:[]};
      compiled={errors:out.errors||[],notes:out.notes||[]};
    }else{compiled=C.compile(rec);}
    localErrors();
    const errors=$('#nb-errors');
    if(errors){
      const lists=[...root.querySelectorAll('[data-errors-of]'),errors],at=e=>lists.find(l=>l.dataset.errorsOf===String(e.step))||errors;
      for(const list of lists){
        const mine=compiled.errors.filter(e=>at(e)===list);
        list.hidden=!mine.length;
        list.innerHTML=mine.map(e=>button(esc(e.message),`data-step="${e.step}" ${e.field?`data-error-field="${esc(e.field)}" `:''}${e.step===S.agent&&!C.isStandard(rec)?`data-config-group="${esc(e.group||'')}"`:""}`,'')).join('');
      }
    }
    if($('#nb-reviewnotes'))$('#nb-reviewnotes').innerHTML=compiled.notes.map(t=>`<p class="nb-note">${esc(t)}</p>`).join('');
  }
  // Running from here: the runner script is posted with the target; the page follows the log until the run ends.
  const runPanel=()=>{
    const rec=r(), where=C.isStandard(rec)&&rec.backend==='boat'?'Boat sandboxes':C.whereList(rec).map(w=>w==='local'?'this machine':C.machineLabel(w)).join(' + ');
    if(!schema.local)return note('Run from the application host','Runs start from a browser on the machine Nullius runs on.');
    // A provider not set in Settings: Run waits and says why. One that cannot serve a standard recipe its compile has
    // said under Model (recipe.py): not said twice, nor where the Model stage is on screen beside Run (keyLine says it).
    const blocked=C.unsaidBlocker(rec,runnerOut&&runnerOut.errors);
    if(blocked)return `<div class="nb-runbox" id="nb-runbox"><div class="nb-runline">${button('<svg class="ic" aria-hidden="true"><use href="#i-play"/></svg> Run on '+esc(where),'id="nb-run" disabled data-held title="'+esc(blocked)+'"','nb-button nb-primary')}</div>${shown(S.model)?'':`<p class="nb-note nb-error">${esc(blocked)} ${button('Model step','data-step="'+S.model+'"','nb-inlinebutton')} · ${button('Settings','data-href="/settings#'+C.needsOf(C.blockedProvider(rec))+'"','nb-inlinebutton')}</p>`}</div>`;
    if(C.isStandard(rec)){
      const out=runnerOut||{errors:[{message:'Compiling the recipe…'}]}, noun=C.isStandard(rec)?unitsOf(rec).noun:'item';
      return `<div class="nb-runbox" id="nb-runbox">${(out.errors||[]).length?(runnerOut?[]:out.errors).map(e=>`<p class="nb-note">${esc(e.message)}</p>`).join(''):`<div class="nb-runline">${button('<svg class="ic" aria-hidden="true"><use href="#i-play"/></svg> Run on '+esc(where),'id="nb-run"','nb-button nb-primary')}<span id="nb-runstate" class="nb-note"></span></div>`+(out.confirm?`<p class="nb-note nb-nolimit">${/^Run /.test(out.confirm)?`No ${esc(noun)} limit: `+esc(out.confirm.replace(/^Run /,'').replace(/\?$/,'')):esc(out.confirm.replace(/\?$/,''))}. Run asks before it starts.</p>`:'')}</div>`;
    }
    const plan=C.runnable(rec), listed=C.compile(rec).errors.map(e=>e.message);   // the red box's, not said twice
    return `<div class="nb-runbox" id="nb-runbox">${plan.errors.length?plan.errors.filter(e=>!listed.includes(e)).map(e=>`<p class="nb-note">${esc(e)}</p>`).join(''):`<div class="nb-runline">${button('<svg class="ic" aria-hidden="true"><use href="#i-play"/></svg> Run on '+esc(where),'id="nb-run"'+(C.validate(rec).errors.length?' disabled data-held':''),'nb-button nb-primary')}<span id="nb-runstate" class="nb-note"></span></div>`+(plan.confirm?`<p class="nb-note nb-nolimit">No task limit: ${esc(plan.confirm.replace(/^Run /,'').replace(/\?$/,''))}. Run asks before it starts.</p>`:'')}</div>`;
  };
  // Prerequisites: what the recipe needs of each machine it runs on, asked when Review opens and on Check again
  // (/new-run/prerequisites, nullius/prerequisites.py). Run waits until every row is ready; the run asks again as it starts.
  let prereq={sig:'',busy:false,out:null};
  const prereqSig=rec=>JSON.stringify({...rec,name:'',title:''});
  async function checkPrereq(force=false){
    const rec=r(), sig=prereqSig(rec);
    if(!force&&prereq.sig===sig)return;
    prereq={sig,busy:true,out:null};drawPrereq();
    let out;
    try{const res=await request('/new-run/prerequisites',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':schema.csrf},body:JSON.stringify({recipe:rec,provider:C.choiceOf(rec)})});
      out=res.ok?await res.json():{machines:[],ready:false,errors:['The machines could not be checked: HTTP '+res.status]};}
    catch(e){out={machines:[],ready:false,errors:['The machines could not be checked: '+e]};}
    if(prereq.sig!==sig)return;   // the recipe changed while it was asked: the newer check stands
    prereq={sig,busy:false,out};drawPrereq();
  }
  function drawPrereq(){
    const el=$('#nb-prereq'); if(!el)return;
    const out=prereq.out;
    // a page with room for a line (data-one-line, the Playground): what the answer says is missing, nothing once
    // ready; the last answer stays while the next is asked, and Run's title says it is on its way (waitsFor)
    if(el.hasAttribute('data-one-line')){
      if(!prereq.busy){
        const lacks=out?out.machines.flatMap(m=>m.rows.filter(x=>x.state==='missing').map(x=>(out.machines.length>1?m.label+': ':'')+x.label+(x.detail?' ('+x.detail+')':''))):[];
        const said=out?[...(out.errors||[]),...(out.notes||[]),...(lacks.length?['Missing: '+lacks.join(', ')]:[])]:[];
        el.innerHTML=said.length?esc(said.join(' '))+' '+button('Check again','id="nb-prereq-again"','linkish'):'';
        el.hidden=!said.length;
      }
      holdRun();return;
    }
    const mark={ok:'<svg class="ic" aria-hidden="true"><use href="#i-check"/></svg>',missing:'<svg class="ic" aria-hidden="true"><use href="#i-x"/></svg>',install:'<svg class="ic" aria-hidden="true"><use href="#i-arrow-down-to-line"/></svg>'};
    const rows=m=>m.rows.map(x=>`<li class="nb-prereq-${x.state}"><span class="nb-prereq-mark" aria-hidden="true">${mark[x.state]}</span><span><strong>${esc(x.label)}</strong>${x.detail?` <small>${esc(x.detail)}</small>`:''}${x.state==='missing'&&x.install.length?`<code class="nb-prereq-fix">${x.install.map(esc).join('<br>')}</code>`:''}</span></li>`).join('');
    const head=prereqHead(out,prereq.busy,$('#nb-run'));
    el.innerHTML=`<div class="nb-prereq-head"><h3>Prerequisites</h3>${head}${button('Check again','id="nb-prereq-again"'+(prereq.busy?' disabled':''),'nb-inlinebutton')}</div>`
      +(out?(out.errors||[]).map(e=>`<p class="nb-note nb-error">${esc(e)}</p>`).join('')+(out.notes||[]).map(n=>`<p class="nb-notice">${esc(n)}</p>`).join('')
        +out.machines.map(m=>`<div class="nb-prereq-machine">${out.machines.length>1?`<small>${esc(m.label)}</small>`:''}<ul>${rows(m)}</ul></div>`).join(''):'');
    // a need some of a suite's members alone have (builder.py: members): each of them fails as it starts, said on its Review row
    root.querySelectorAll('[data-prereq-member]').forEach(x=>x.remove());
    for(const m of out?out.machines:[])for(const x of m.rows)for(const label of x.members||[]){
      const at=[...root.querySelectorAll('.nb-reviewrow small')].find(s=>s.textContent===label);
      if(at)at.parentNode.insertAdjacentHTML('beforeend',`<small class="nb-error" data-prereq-member>Fails as it starts${out.machines.length>1?' on '+esc(m.label):''}: ${esc(x.label)}, ${esc(x.detail)}</small>`);
    }
    // a recipe with errors asks no machine (builder.py): nothing to list, so no heading either
    el.hidden=!prereq.busy&&!(out&&(out.machines.length||(out.errors||[]).length||(out.notes||[]).length));
    holdRun();
  }
  // Run waits for the prerequisites, for the compile of the recipe shown (its question is the one Run asks), and
  // for a suite's members' eligibility list
  const compiling=()=>C.isStandard(r())&&runnerKey!==runnerOutKey;
  // what Run waits for, in a line ('' once nothing): the compile of the recipe shown, then the machines (checkPrereq).
  // A held Run (data-held) is the page's to say.
  const waitsFor=()=>compiling()?'Checking the recipe…':prereq.busy?'Checking the machines…':prereq.out&&prereq.out.ready?'':prereq.out?'A machine lacks what this recipe needs.':'The machines are not checked yet.';
  function holdRun(){const b=$('#nb-run');if(b&&!b.hasAttribute('data-held'))b.disabled=!!waitsFor()||!!memberEdits.pending();}
  const say=(t,cls='')=>{const el=$('#nb-runstate');if(el){el.textContent=t;if(cls==='nb-error')el.insertAdjacentHTML('afterbegin','<svg class="ic" aria-hidden="true"><use href="#i-alert-circle"/></svg> ');el.className='nb-note '+cls;}};
  async function startRun(){
    // Each Run is a new job: the recipe's name plus the second, so a second press does not resume the first (Harbor refuses a job directory whose config differs and resumes one whose config matches).
    const now=new Date(), pad=n=>String(n).padStart(2,'0'), stamp=pad(now.getMonth()+1)+pad(now.getDate())+'-'+pad(now.getHours())+pad(now.getMinutes())+pad(now.getSeconds());
    const rec={...r(),name:r().name+'-'+stamp};
    let body, ask;
    if(C.providerBlocker(rec))return;   // the button is disabled then; /run refuses the same
    if(!(prereq.out&&prereq.out.ready)||compiling())return;   // Run waits for the prerequisites and the compile
    // A runner of its own sends its choices only: /run compiles them again from the definition file.
    if(C.isStandard(rec)){body={name:rec.name,where:rec.where,recipe:rec};ask=runnerOut&&runnerOut.confirm;}
    else{const plan=C.runnable(rec); if(plan.errors.length)return; body={name:rec.name,script:plan.script,where:rec.where,tasks:plan.tasks,model:plan.model,jobs:plan.jobs,parts:plan.parts,recipe:rec}; ask=plan.confirm;}   // the recipe travels with the run
    if(ask){if(!window.confirm(ask)){say('Not started.');return;}body.confirm=true;}   // the yes travels: /run asks the same question
    const b=$('#nb-run'); b.disabled=true; say('starting…');
    const post=async()=>{const res=await request('/run',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':schema.csrf},body:JSON.stringify(body)});return [res.status,await res.json()];};
    try{
      let [status,j]=await post();
      // /run asks the machines and the question again (execute.py, review_problem). A machine short: Prerequisites shows
      // what it found, and Run waits for Check again. A question this page had not asked: asked, and the yes posted.
      if(status===409&&j.ready===false){prereq={...prereq,busy:false,out:{machines:j.machines||[],ready:false,errors:[],notes:[]}};drawPrereq();say('Not started: a machine lacks what this recipe needs.','nb-error');return;}
      if(status===409&&j.confirm&&body.confirm!==true){if(!window.confirm(j.confirm)){say('Not started.');b.disabled=false;return;}body.confirm=true;[status,j]=await post();}
      if(!j.ok){say((j.error||('HTTP '+status)),'nb-error');b.disabled=false;return;}
      const url = j.open || '/runs?view=launch';
      if (given.onStarted) { say(''); given.onStarted(url); }
      else location.href = url;
    }catch(e){say(e,'nb-error');b.disabled=false;}
  }
  // The page's events on what these stages draw: true when one is taken (a click's, once its work is done).
  async function click(event) {
    const b=event.target.closest('button');if(!b)return false;const d=b.dataset;
    if(d.href){if(!window.nulliusOpenSettings?.(d.href,b))location.href=d.href;return true;}   // Settings, over the page when it can
    if(d.stdExchanges!==undefined){const rec=r();if(d.stdExchanges==='whole')delete rec.exchanges;else rec.exchanges=d.stdExchanges;changed('form');changed('plan');return true;}
    if(d.benchOpt!==undefined){const rec=r(),o=((C.standardBench(rec)||{}).options||{})[d.benchOpt]||{};rec.bench_options={...(rec.bench_options||{})};if(d.benchVal===o.default)delete rec.bench_options[d.benchOpt];else rec.bench_options[d.benchOpt]=d.benchVal;changed('form');changed('plan');return true;}
    if(d.hostreqCheck!==undefined){hostReq(d.hostreqCheck,'check',d.hostreqName);return true;}
    if(d.hostreqInstall!==undefined){hostReq(d.hostreqInstall,'install',d.hostreqName);return true;}
    if(d.modelChoice){C.setModelChoice(r(),d.modelChoice);changed('form');changed('plan');return true;}
    // a provider taken out of a Served by. Its row's label does not then focus the field (its menu would open); by
    // key, the keyboard goes back to that field
    if(d.servedRemove!==undefined){event.preventDefault();C.removeServed(r(),d.servedRole,d.servedRemove);syncServed();changed('plan');if(event.detail===0)root.querySelector(`input[data-served-by="${d.servedRole}"]`)?.focus();return true;}
    if(b.id==='nb-run'){await startRun();return true;}
    if(b.id==='nb-prereq-again'){checkPrereq(true);return true;}
    if(d.copyCode!==undefined){const t=b.closest('.std-code').querySelector('code').textContent;try{await navigator.clipboard.writeText(t);b.textContent='Copied';}catch{b.textContent='Select it';}setTimeout(()=>{b.textContent='Copy';},1500);return true;}
    // the standard's machines: each a toggle, one at least; several split the run into shards
    if(d.stdWhere){const rec=r(),list=C.whereList(rec),on=list.includes(d.stdWhere),next=on?list.filter(w=>w!==d.stdWhere):[...list,d.stdWhere];if(!next.length)return true;rec.where=next.length>1?next:next[0];}
    // hosts or Boat sandboxes: a sandbox run starts from this machine alone
    else if(d.stdMachines){const rec=r();if(d.stdMachines==='boat')toBackend(rec,'boat');else if(rec.backend==='boat')toBackend(rec,'local');}
    else if(d.stdBackend){toBackend(r(),d.stdBackend);}
    else if(d.stdNetwork!==undefined){const rec=r();if(d.stdNetwork)rec.network=d.stdNetwork;else delete rec.network;}   // an allowlist's entries stay for when it is chosen again: another tier takes none (recipe.py)
    else if(d.stdAllow){const rec=r(),on=rec.network_allow||[];rec.network_allow=on.includes(d.stdAllow)?on.filter(k=>k!==d.stdAllow):[...on,d.stdAllow];}
    else if(d.stdBoatSize){r().boat_size=d.stdBoatSize;}
    else if(b.id==='nb-test-host'){for(const w of C.whereList(r()))if(w!=='local')await testHost(w);return true;}
    else if(d.stdOther){C.toggleParticipant(r(),d.stdOther);}   // a check
    else if(d.setTab!==undefined){
      setTab=d.setTab;
      // Keep the surrounding form and focused tab in place when changing settings.
      root.querySelectorAll('[data-set-tab]').forEach(t=>t.setAttribute('aria-pressed',t.dataset.setTab===setTab));
      root.querySelectorAll('[data-settings-pane]').forEach(p=>{p.hidden=p.dataset.settingsPane!==setTab;});
      return true;
    }
    else return false;
    changed('page');
    return true;
  }
  function on(event) {
    if (event.type === 'click') return click(event);
    if(event.type==='nullius-pick'){const k=event.detail.value;C.toggleParticipant(r(),k,participantWays(r(),C.standardOthers(r()).find(o=>o.key===k)||{}));changed('place');event.target.focus({preventScroll:true});return true;}   // an agent or Module picked or let go on the grid
    // a provider picked in a Served by, or slugs typed there and Enter: they join its list, after the ones there
    if(event.type==='nb-pick'){const role=event.target.dataset.servedBy;if(!role)return false;C.addServed(r(),role,event.detail);syncServed();changed('plan');return true;}
    const el = event.target, d = el.dataset;
    if(event.type==='input'&&d.servedBy!==undefined)return true;   // what is typed in a Served by filters its menu: a pick, or Enter, adds it (nb-pick)
    if(event.type==='input'&&d.providerModel){d.typing='true';syncServed();localErrors();return true;}   // what is typed in a model field filters its list: a pick, Enter or leaving the field sets it
    // a number field left holding what is no number ("1e", "-") reads as empty to the page: a cap typed that way would be
    // no cap, unsaid. It is said, and the field emptied, so that it shows what the recipe holds
    if(event.type==='focusout'){
      if(el.dataset.providerModel)commitModel(el);      // a change undone by hand since the focus fires no change event
      if(el.type==='number'&&(el.dataset.field||el.dataset.stdMinutes||el.dataset.benchOptSelect)&&el.validity&&el.validity.badInput){el.value='';window.nulliusNotify?.(`${el.getAttribute('aria-label')}: enter a number.`,{error:true,key:'bad-number'});}
      else if(el.dataset.field==='limit'&&el.value!==''&&atMost(el,Number(el.value))!==Number(el.value)){el.value=el.max;window.nulliusNotify?.(`${el.getAttribute('aria-label')}: at most ${el.max}, all of them.`,{key:'at-most'});}
      return true;
    }
    if(event.type==='input'&&d.stdMinutes){const rec=r(),t=Object.assign({},rec.timeouts);if(el.value===''||!(Number(el.value)>0))delete t[d.stdMinutes];else t[d.stdMinutes]=Number(el.value);if(Object.keys(t).length)rec.timeouts=t;else delete rec.timeouts;changed('plan');return true;}
    // a field drawn here (field(), a provider's select, a provider's for Harbor too): the recipe takes it as typed, a number as
    // one and the limit at most all of them; a provider draws the stages again, its models, levels and Served by following it
    if(event.type==='input'&&d.field&&d.stdUnsandboxed===undefined&&(d.field==='provider'||C.isStandard(r())&&d.field!=='model')){
      const rec=r(),typed=el.type==='number'?(el.value===''?'':Number(el.value)):el.value;
      if(d.field==='provider')C.setChoice(rec,typed);
      else if(d.field==='judge_provider'||d.field==='simulator_provider')C.setRoleChoice(rec,d.field.split('_')[0],typed);
      else{rec[d.field]=d.field==='limit'?atMost(el,typed):typed;changed('plan');return true;}
      changed('form');changed('plan');return true;
    }
    if (event.type === 'input') return d.stdUnsandboxed !== undefined;   // a box's value is no tick: its change sets the recipe
    if (event.type !== 'change') return false;
    if(d.stdUnsandboxed!==undefined){r().unsandboxed=el.checked;changed('plan');}
    // the one chosen in the agents' select (agentPick), the others let go, as their cards would be; a machine and how
    // it runs on it, or Boat's sandboxes, in Where's (wherePick)
    else if(d.stdAgent!==undefined){const rec=r(),key=el.value;if(!key)return true;if(!C.chosenOf(rec).includes(key))C.toggleParticipant(rec,key);for(const k of C.chosenOf(rec))if(k!==key)C.toggleParticipant(rec,k);changed('page');}
    else if(d.stdPlace!==undefined){const rec=r(),v=el.value,i=v.indexOf(':');if(!v)return true;toBackend(rec,v.slice(0,i));if(v.slice(0,i)!=='boat')rec.where=v.slice(i+1);changed('page');}
    // an option at its default is left out: the recipe names only what was changed. A select's value can show or hide
    // the options that apply under it (`when`): the step is drawn again; a typed value is left as it is
    else if(d.benchOptSelect!==undefined){const rec=r(),n=d.benchOptSelect,o=((C.standardBench(rec)||{}).options||{})[n]||{};rec.bench_options={...(rec.bench_options||{})};const v=el.value.trim();if(!v||v===o.default)delete rec.bench_options[n];else rec.bench_options[n]=v;
      if(el.tagName==='SELECT')changed('form');changed('plan');}
    else if(d.stdOption!==undefined){const rec=r(),k=d.stdOptionOf,o=(C.standardOthers(rec).find(x=>x.key===k)||{}).options||{},x=o[d.stdOption]||{},v=el.value.trim();rec.options={...(rec.options||{})};const mine={...(rec.options[k]||{})};if(v===''||v===x.default&&d.stdOption!=='way')delete mine[d.stdOption];else mine[d.stdOption]=v;if(Object.keys(mine).length)rec.options[k]=mine;else delete rec.options[k];changed('plan');}
    else if(d.providerModel)commitModel(el);
    else if(d.reasoning!==undefined){C.setReasoning(r(),d.reasoning,el.value===(d.default||'')?'':el.value);changed('plan');}   // the default is no level: the provider's
    else return false;
    return true;
  }
  // Forget what the page held for its recipe: 'compile', the last compile (another recipe takes its place); 'start', that
  // and whether the model was acted on (a new start); nothing named, also what the machines answered (hostState) and
  // the settings' open tab
  const reset = what => { runnerOut = null; runnerKey = ''; if (what === 'compile') return; modelActed = false; if (what === 'start') return;
    for (const k of Object.keys(hostState)) delete hostState[k]; setTab = ''; };
  return {agent: standardAgent, model: standardModel, limits: standardLimits, where: standardWhere, review, keepWhere, unitsOf, benchOptions, benchLimits,
    agentPick, wherePick, controlChip, controlChips, checkChip, modelChoiceCards, keyLine, grid, placeGrids, refresh: refreshPlan, compileRunner,
    runnerOut: () => runnerOut, compiled: () => compiled, compiling, waitsFor, checkPrereq, drawPrereq, membersChanged, membersPending: () => !!memberEdits.pending(), on, reset};
  }, {servedRows, reasoningSelects, memberChoices});
});
