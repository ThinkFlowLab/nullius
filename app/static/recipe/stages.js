/* The run builder's stages that another page can draw too, each the HTML of a recipe: Agent, with its grid, its
   settings and its checks; Limits; Where, with what its machines are asked. One factory, NulliusStages({root, schema,
   C, r, changed, shown, request}): the page's root, its schema, the recipe core and the recipe it holds (r());
   `changed(what)` draws the page again ('form': the open stage, 'plan': the recipe checked again, 'page': both and the
   page's own parts, 'place': as 'page', where the reader is), `shown(step)` says whether a stage is on screen,
   `request` is nulliusFetch. It adds no listener: the page passes its events to on(event). One window global in a page
   (NulliusStages), the same factory under Node, with memberChoices beside it. */
(function (global, stages) {
  if (typeof module === 'object' && module.exports) module.exports = stages(require('./parts.js'));
  else global.NulliusStages = stages(global.NulliusParts);
})(typeof globalThis !== 'undefined' ? globalThis : this, parts => {
  'use strict';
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
  const {esc, button, words, tile, radioOf, icon, machineTile, field, fixed, note} = parts;
  // what a unit is: the benchmark's, or a setup's own when only setups run (a conversation, where the paper batches its questions)
  const unitsOf = rec => { const b = C.standardBench(rec) || {}, runs = C.runsOf(rec), own = (b.setups || []).filter(x => runs.includes(x.key));
    return own.length && own.length === runs.length ? own[0].units : b.units || {noun: 'unit', nouns: 'units'}; };
  // settings as sub-tabs: [key, label, html]; the open one kept while it is there
  let setTab = '';
  const settingsTabs = panes => { panes = panes.filter(([, , h]) => h); if (!panes.length) return '';
    const open = panes.some(([k]) => k === setTab) ? setTab : panes[0][0];
    return `<div class="nb-sectionhead std-controlshead std-sethead"><h3>Settings</h3></div><nav class="nb-subtabs" aria-label="Settings">${panes.map(([k, l]) => button(esc(l), `data-set-tab="${esc(k)}" aria-pressed="${k === open}"`, 'nb-subtab')).join('')}</nav>`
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
      if (removed.length) window.nulliusNotify?.('Removed setups that cannot run every selected member: ' + removed.map(k => C.standardOthers(r()).find(o => o.key === k)?.label || k).join(', ') + '.');
      changed('plan');
    }
    if (g === grids[0]) changed('form');
    placeGrid(g);
  }
  // The standard's Agent step: who runs it - the agents or Modules on their grid, the chosen ones' settings as sub-tabs,
  // the checks with their proofs.
  function standardAgent(rec) {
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
    return `<div class="nb-sectionhead"><h2>How should it answer?</h2></div>`
      + '<div id="nb-agent-grid"></div>'
      + (others.length || setups.length ? '' : note('None yet', 'Bring one in with the /import-standard skill, or by hand: docs/standard.md.'))
      + settingsTabs([
          ...(chosen.length || onSetups.length ? [['shared', 'Every setup', benchOptions(rec, b, 'shared')]] : []),
          ...(C.runsOf(rec).includes('original') ? [['setup', b.procedure, benchOptions(rec, b, 'setup')]] : []),
          ...(mine.length ? [['yours', agent ? 'Selected agents' : 'Selected Modules', benchOptions(rec, b)]] : []),
          ...chosen.map(o => [o.key, o.label, o.own ? benchOptions(rec, b, 'own', o) : optionsOf(o)])])
      + (controls.length ? `<div class="nb-sectionhead std-controlshead std-sethead"><h3>Checks</h3></div><div class="nb-pick-grid">${controls.map(controlTile).join('')}</div>` : '')
      ;
  }
  // The standard's Limits step: the run's scope, its caps, what the record keeps, its time limits and the benchmark's own bounds.
  function standardLimits(rec) {
    const b = C.standardBench(rec), u = unitsOf(rec);
    const sets = b.datasets.filter(x => C.datasetsOf(rec).includes(x.id)), per = sets.length > 1 ? ' of each dataset' : '';
    // empty is the default, shown as the placeholder: every unit, one at a time, one attempt
    const ds = sets.length === 1 ? sets[0] : null, mine = ds && (ds.sets || []).find(s => s.name === ((rec.task_sets || {})[ds.id] || '').split('@')[0]);
    const all = mine ? String(mine.units) : ds && ds.units ? String(ds.units) : 'all', most = /^\d+$/.test(all) ? all : '';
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
  // The standard's Where step. Machines: hosts (this machine, Settings hosts; one shard each) or Boat sandboxes (a VM
  // per unit, as many at once as the account runs), never both. How it runs: on hosts, local processes or a container;
  // in a sandbox, or for a benchmark whose units boot VMs of their own (which a container cannot start), fixed.
  function standardWhere(rec) {
    const here = schema.standardHere || {}, list = C.whereList(rec), H = schema.hosts || [], b = C.standardBench(rec);
    const sandboxes = rec.backend === 'boat', vms = bootsVms(b), noun = unitsOf(rec).noun;
    const backend = rec.backend || 'local';
    const selected = C.standardOthers(rec).filter(o => C.chosenOf(rec).includes(o.key));
    const dockerWhy = list.includes('local') && here.docker ? 'Not on this machine: ' + here.docker : '';
    // Review's rule (nullius/standard/pages/recipe.py): a setup's image installs what has an install; nothing else reaches its container
    const cannot = selected.some(o => o.setup) ? optionNeeds(rec).host.filter(n => (b.host || {})[n] && !b.host[n].install.length) : [];
    const containerWhy = dockerWhy || (cannot.length ? cannot.map(n => b.host[n].label).join(', ') + ' cannot be provided in a container: choose local processes.' : '');
    const agentRun = b && selected.some(o => !o.control && !o.setup && o.kind === 'agent');      // Review's rule (recipe.py): an agent runs as you
    const kind = (v, label, why = '') => `<button type="button" data-std-machines="${v}" aria-pressed="${(v === 'boat') === sandboxes}"${why ? ` disabled aria-disabled="true" title="${esc(why)}"` : ''}>${label}</button>`;
    const machine = (v, t, sub) => machineTile('std-where', v, t, sub, list.includes(v));
    const how = (v, t, sub, why) => tile({attr: 'std-backend', key: v, on: backend === v && !why, disabled: !!why, why, note: why ? (v === 'local' ? why : 'Not usable here') : v === 'local' ? 'Not sandboxed' : `Each ${noun} in a container`, mark: v === 'local' ? icon('terminal') : icon('container'), title: t, tip: sub});
    const dockerOnly = Object.entries((b || {}).environments || {}).filter(([, e]) => !e.local_ok).map(([n]) => n);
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
    return '<div class="nb-sectionhead"><h2>Where does it run?</h2></div>'
      + `<div class="std-machines" role="group" aria-label="Machines">${kind('hosts', 'Hosts')}${kind('boat', 'Sandboxes', here.boatKey ? here.boat || '' : '')}</div>`
      + (sandboxes ? `<div class="std-boat-card${here.boat ? ' off' : ''}"><strong><img class="std-boat-logo on-light-bg" src="/static/brand/boat.svg" alt="" aria-hidden="true"><img class="std-boat-logo on-dark-bg" src="/static/brand/boat-dark.svg" alt="" aria-hidden="true">Boat</strong>${here.boat ? (here.boatKey ? `<span class="nb-error">${esc(here.boat)}</span>` : button('Add API Key', 'data-href="/settings#sandbox-boat-key"', 'nb-inlinebutton std-boat-key')) : ''}</div>` + sizes
        : `<div class="nb-pick-grid nb-where std-hosts">${machine('local', 'This machine', 'Runs here')}${H.map(h => machine(h.entry, h.label, 'Over SSH')).join('')}</div>`
        + (list.some(w => w !== 'local') ? button('Test connection', 'id="nb-test-host"') + ' <span id="nb-hosttest" class="nb-note"></span>' : ''))
      + '<div class="nb-sectionhead std-wherehead"><h3>Isolation</h3></div>'
      + (sandboxes || vms
        ? (vms && !sandboxes ? `<div class="nb-fixed std-isolation"><span>As you, on the machine</span><small>A container that Nullius starts cannot start the ${esc(noun)}s' VMs</small></div>` : '')
          + `<div class="nb-fixed std-isolation"><span>${vms ? `Each ${esc(noun)} in its own VM` : `The agent alone in each ${esc(noun)}'s VM`}</span>`
          + `<small>${vms ? (provider ? (sandboxes ? `${esc((provider.names || {})[provider.values[0]] || words(provider.values[0]))}, inside the ${esc(noun)}'s Boat VM` : `${esc(provider.label)}: ${esc((provider.names || {})[provider.values[0]] || words(provider.values[0]))}, used by ${esc(b.label)} itself`) : '') : 'Answers and keys stay on this machine'}</small></div>`
        : `<div class="nb-pick-grid std-backends">${how('local', 'Local processes', 'Its commands run as you, on the machine, not sandboxed.', C.containerOnly(rec) ? `Every ${noun} needs a container` : '')}`
          + how('container', 'Container', web ? 'Sandboxed: Nullius starts a container for each unit, whose only ways out are its relay and a public web proxy.'
            : 'Sandboxed: Nullius starts a container for each unit, whose only way out is its relay.', containerWhy) + '</div>'
          + (backend === 'container' ? networkTier(rec, selected.find(o => o.setup)) : ''))
      + (b ? benchOptions(rec, b, 'where') : '')
      + (agentRun && backend === 'local' ? consentBox(rec) : '')
      + (dockerOnly.length && backend !== 'container' && agentRun ? `<p class="nb-note nb-error">${esc(dockerOnly.join(', '))}: ${dockerOnly.length > 1 ? 'these environments need' : 'this environment needs'} a container - ${sandboxes ? 'in a Boat VM' : 'on local processes'} their units are recorded as not run.</p>` : '')
      + (sandboxes ? '' : hostSetup(rec));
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
  // The page's events on what these stages draw: true when one is taken (a click's, once its work is done).
  async function click(event) {
    const b=event.target.closest('button');if(!b)return false;const d=b.dataset;
    if(d.stdExchanges!==undefined){const rec=r();if(d.stdExchanges==='whole')delete rec.exchanges;else rec.exchanges=d.stdExchanges;changed('form');changed('plan');return true;}
    if(d.benchOpt!==undefined){const rec=r(),o=((C.standardBench(rec)||{}).options||{})[d.benchOpt]||{};rec.bench_options={...(rec.bench_options||{})};if(d.benchVal===o.default)delete rec.bench_options[d.benchOpt];else rec.bench_options[d.benchOpt]=d.benchVal;changed('form');changed('plan');return true;}
    if(d.hostreqCheck!==undefined){hostReq(d.hostreqCheck,'check',d.hostreqName);return true;}
    if(d.hostreqInstall!==undefined){hostReq(d.hostreqInstall,'install',d.hostreqName);return true;}
    if(d.copyCode!==undefined){const t=b.closest('.std-code').querySelector('code').textContent;try{await navigator.clipboard.writeText(t);b.textContent='Copied';}catch{b.textContent='Select it';}setTimeout(()=>{b.textContent='Copy';},1500);return true;}
    // the standard's machines: each a toggle, one at least; several split the run into shards
    if(d.stdWhere){const rec=r(),list=C.whereList(rec),on=list.includes(d.stdWhere),next=on?list.filter(w=>w!==d.stdWhere):[...list,d.stdWhere];if(!next.length)return true;rec.where=next.length>1?next:next[0];}
    // hosts or Boat sandboxes: a sandbox run starts from this machine alone
    else if(d.stdMachines){const rec=r();if(d.stdMachines==='boat'){rec.backend='boat';rec.where='local';delete rec.network;delete rec.network_allow;delete rec.network_hosts;}else if(rec.backend==='boat')rec.backend='local';}
    else if(d.stdBackend){const rec=r();rec.backend=d.stdBackend;if(d.stdBackend!=='container'){delete rec.network;delete rec.network_allow;delete rec.network_hosts;}}   // a tier is a container's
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
    const el = event.target, d = el.dataset;
    if(event.type==='input'&&d.stdMinutes){const rec=r(),t=Object.assign({},rec.timeouts);if(el.value===''||!(Number(el.value)>0))delete t[d.stdMinutes];else t[d.stdMinutes]=Number(el.value);if(Object.keys(t).length)rec.timeouts=t;else delete rec.timeouts;changed('plan');return true;}
    if (event.type === 'input') return d.stdUnsandboxed !== undefined;   // a box's value is no tick: its change sets the recipe
    if (event.type !== 'change') return false;
    if(d.stdUnsandboxed!==undefined){r().unsandboxed=el.checked;changed('plan');}
    // an option at its default is left out: the recipe names only what was changed. A select's value can show or hide
    // the options that apply under it (`when`): the step is drawn again; a typed value is left as it is
    else if(d.benchOptSelect!==undefined){const rec=r(),n=d.benchOptSelect,o=((C.standardBench(rec)||{}).options||{})[n]||{};rec.bench_options={...(rec.bench_options||{})};const v=el.value.trim();if(!v||v===o.default)delete rec.bench_options[n];else rec.bench_options[n]=v;
      if(el.tagName==='SELECT')changed('form');changed('plan');}
    else if(d.stdOption!==undefined){const rec=r(),k=d.stdOptionOf,o=(C.standardOthers(rec).find(x=>x.key===k)||{}).options||{},x=o[d.stdOption]||{},v=el.value.trim();rec.options={...(rec.options||{})};const mine={...(rec.options[k]||{})};if(v===''||v===x.default&&d.stdOption!=='way')delete mine[d.stdOption];else mine[d.stdOption]=v;if(Object.keys(mine).length)rec.options[k]=mine;else delete rec.options[k];changed('plan');}
    else return false;
    return true;
  }
  // Forget what the machines answered (hostState) and the settings' open tab
  const reset = () => { for (const k of Object.keys(hostState)) delete hostState[k]; setTab = ''; };
  return {agent: standardAgent, limits: standardLimits, where: standardWhere, keepWhere, unitsOf, benchOptions, benchLimits,
    controlChip, controlChips, checkChip, grid, placeGrids, membersChanged, membersPending: () => !!memberEdits.pending(), on, reset};
  }, {memberChoices});
});
