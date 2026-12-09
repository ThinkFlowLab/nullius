/* Builder page controller: edit recipes, resolve their dependencies, and start an explicit Run. */
(() => {
  'use strict';
  // Saved recipes are the server's (/new-run/recipes, nullius/recipes/store.py); a browser on its host alone writes them.
  // move() sends what this browser kept before (nullius.recipes.v1, and the older nullius.recipes.v1.<workspace> lists)
  // to the lenient import, which skips names already saved, and removes those keys once the server answered. The
  // recipes it refused or skipped are kept under REJECTED, never sent again; move() returns how many of each. On a
  // failure the keys stay for the next visit. `request` is nulliusFetch.
  function recipeStore({request, csrf, storage}) {
    const call = async (url, method, body) => {
      const res = await request(url, method ? {method, headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf}, body: JSON.stringify(body || {})} : {});
      const j = await res.json().catch(() => ({}));
      if (!res.ok || j.ok === false) throw Error(j.error || 'HTTP ' + res.status);
      return j;
    };
    const OLD = 'nullius.recipes.v1', REJECTED = OLD + '.rejected';
    const read = k => { try { const l = JSON.parse(storage.getItem(k)); return Array.isArray(l) ? l : [l]; } catch { return [storage.getItem(k)]; } };
    return {
      list: async () => (await call('/new-run/recipes')).recipes,
      save: async (recipe, id) => (await call('/new-run/recipes', 'POST', {recipe, id})).recipe,
      remove: id => call('/new-run/recipes/' + encodeURIComponent(id), 'DELETE'),
      async move() {
        const keys = Array.from({length: storage.length}, (_, i) => storage.key(i)).filter(k => k !== REJECTED && (k === OLD || k.startsWith(OLD + '.')));
        const recipes = keys.flatMap(read);
        if (!keys.length) return {refused: 0, taken: 0};
        const out = recipes.length ? await call('/new-run/recipes/import', 'POST', {recipes, lenient: true}) : {rejected: [], skipped: []};
        const bad = [...out.rejected, ...out.skipped].map(x => recipes[x.index]);
        if (bad.length) storage.setItem(REJECTED, JSON.stringify([...(storage.getItem(REJECTED) ? read(REJECTED) : []), ...bad]));
        keys.forEach(k => storage.removeItem(k));
        return {refused: out.rejected.length, taken: out.skipped.length};
      },
    };
  }
  // The Saved recipes dialog's list: Delete asks first (C.deleteAsk). A browser on another machine gets Delete greyed, `why` its tooltip.
  function savedList({saved, local, why, esc, button, state}) {
    const del = id => local ? `data-ask="${esc(id)}"` : `aria-disabled="true" title="${esc(why)}"`;
    return saved.length ? saved.map(s => `<div class="nb-savedrow"><span><strong>${esc(s.name)}</strong><small>${esc(s.recipe.harness)} · ${esc(nulliusWhen(s.saved))}${state(s.recipe)}</small></span>`
      + `<div>${button('Load', `data-load="${esc(s.id)}"`)} ${button('Delete', del(s.id))}</div></div>`).join('') : '<p class="nb-note">No saved recipes.</p>';
  }
  // Where the step bar's underline goes: under the active step `on`, raised from the bar's bottom edge (-1px, the last
  // step's row) to on's own row when the steps wrap.
  const underlineAt = (on, last) => ({left: on.offsetLeft, bottom: last.getBoundingClientRect().bottom - on.getBoundingClientRect().bottom - 1, width: on.offsetWidth});
  // Start over's three buttons, by id. An edited recipe is asked about first, in place, as a provider's Remove asks: only Yes
  // resets it, Keep it or Start over again closes the question. An untouched one resets at once.
  function startOver(id, {button, ask, keep}, untouched, reset) {
    const open = button.getAttribute('aria-expanded') === 'true';
    const show = on => { ask.hidden = !on; button.setAttribute('aria-expanded', String(on)); (on ? keep : button).focus({preventScroll: true}); };
    if (id === 'nb-startover' && !open && !untouched()) return show(true);
    show(false);
    if (id === 'nb-startover-yes' || id === 'nb-startover' && !open) reset();
  }
  if (typeof module === 'object' && module.exports) { module.exports = {recipeStore, savedList, underlineAt, startOver}; return; }
  const root = document.getElementById('nullius-builder');
  if (!root) return;
  const schema = JSON.parse(document.getElementById('nb-schema').textContent);
  const C = window.NulliusRecipe(schema), $ = s => root.querySelector(s);
  const {esc, button, tile, radioOf, machineTile, atMost, field, select, note, keepFocus} = window.NulliusParts;
  const steps = C.STEPS, S = C.STEP, REVIEW = S.review;
  const query = Object.fromEntries(new URLSearchParams(location.search));
  let recipe = C.prefill(query);
  let step = C.openingStep(query, recipe), tab = 'select';
  // What the page shows is kept in the browser as a draft on every change, so
  // leaving for another page and coming back finds the recipe as it was left.
  // A run's own recipe (?run=) or a prefill from a run's fields comes first.
  const draftKey = 'nullius.recipe-draft.v1';
  const loadNotes = [];
  let opened = '', savedId = '';   // savedId: the saved recipe this page holds, which a save updates (renames)
  if (schema.loadRecipe) { try { recipe = C.fromJSON(schema.loadRecipe, loadNotes); step = REVIEW; opened = 'Opened the recipe of run “' + schema.loadRun + '”. Run gives it a new name.'; } catch (e) { opened = 'This run’s recipe cannot be read: ' + e.message; } }
  else if (schema.loadLike) { const o = C.fromJob(schema.loadLike); recipe = o.recipe; step = REVIEW; opened = o.notes.join(' '); }
  else if (schema.loadSaved) { try { recipe = C.fromJSON(schema.loadSaved.recipe, loadNotes); savedId = schema.loadSaved.id; step = REVIEW; opened = 'Loaded “' + schema.loadSaved.name + '”.'; } catch (e) { opened = 'This saved recipe cannot be read: ' + e.message; } }
  // An unsupported draft opens nothing; its rejection is shown as a toast.
  else { let d = null; try { d = C.unpackDraft(localStorage.getItem(draftKey), query, loadNotes); } catch {} if (d && d.recipe) { recipe = d.recipe; step = d.step; tab = d.tab; savedId = d.saved; } else if (d && d.gone) opened = d.gone; }
  const saveDraft = () => { try { localStorage.setItem(draftKey, C.packDraft({recipe, step, tab, saved: savedId})); } catch {} };
  // Settings closed: reload from the draft to read what changed, then focus what opened it
  const settingsBack = 'nullius.settings-closed';
  document.addEventListener('close', e => { if (e.target.id === 'settings-modal') { saveDraft(); try { sessionStorage.setItem(settingsBack, '1'); } catch {} location.replace(location.pathname); } }, true);
  let pendingDirs, dirsSequence = 0;
  const r = () => recipe;
  // Agent, Model, Limits, Where, Review and Run, and the compile (recipe/stages.js): they ask for the redraw each change
  // needs; their events are passed on (stages.on)
  const stages = window.NulliusStages({root, schema, C, r, changed: what => ({form: renderForm, plan: refreshPlan, page: render, place: () => inPlace(() => render()), draft: saveDraft})[what](),
    shown: i => i === step, request: nulliusFetch});
  const {benchOptions, controlChip, checkChip, modelChoiceCards, keyLine} = stages;
  const store = recipeStore({request: (...a) => nulliusFetch(...a), csrf: schema.csrf, storage: (() => { try { return localStorage; } catch { return {length: 0}; } })()});
  let saved = [];
  // A message is the shared toast (nulliusNotify), stacked with the page's others; a new one replaces the builder's last.
  const status = text => {
    text = [text, ...loadNotes.splice(0)].filter(Boolean).join(' ');
    if (text) window.nulliusNotify?.(text, {key: 'builder'});
  };
  // Which Harbor runs this recipe: the one it pins (Runner step), or a
  // development checkout typed as a path (a field appears) - labelled as
  // such; Run does not support them.
  const harborExecutableFields = rec => {
    const current = rec.harborDev ? 'dev' : 'path';
    const opts = [['path', 'The Harbor this recipe pins (Runner step)'], ['dev', 'Development checkout · a path, not a release']];
    return `<label class="nb-field">Harbor executable<select data-harbor-choice aria-label="Harbor executable">${opts.map(([v, t]) => `<option value="${esc(v)}" ${v === current ? 'selected' : ''}>${esc(t)}</option>`).join('')}</select></label>`
      + (current === 'dev' ? field('Path to the development harbor', 'harborDev', rec.harborDev, {placeholder: '~/harbor-dev/.venv/bin/harbor', hint: 'Runs from it are labelled development, not acceptance evidence.'}) : '');
  };
  // The Harbor agents as cards, grouped by what they are for. Every selected
  // agent becomes one run command.
  const agentLabel = (id, rec = r()) => C.agentById(id, rec)?.label || id;
  const chip = (id, label, on, extra = '') => `<button type="button" class="nb-agentchip" data-agent="${esc(id)}" aria-pressed="${on}" ${extra}>${esc(label)}${on ? ' <svg class="ic" aria-hidden="true"><use href="#i-check"/></svg>' : ''}</button>`;
  // The agent list: the vocabulary as chips, and custom agents as typed
  // import paths (each one an agent under evaluation).
  const agentCards = rec => {
    const on = id => rec.agents.includes(id);
    const n = rec.agents.length;
    const published = (schema.benchmarks.find(b => b.key === rec.benchmark)?.published || {}).agent;
    const vocab = C.agents().filter(a => !a.benchmarks || a.benchmarks.includes(rec.benchmark)).map(a => a.id === published ? {...a, kind:'reference'} : a);
    let html = `<div class="nb-agentline"><strong>${n} selected${n ? ' · ' + rec.agents.map(id => agentLabel(id, rec)).map(esc).join(', ') : ''}</strong></div>`;
    const ref = vocab.filter(a => a.kind === 'reference'), ctl = vocab.filter(a => a.kind === 'control');
    if (ref.length) html += `<div class="nb-agentrow"><h4>Benchmark reference</h4><div class="nb-chips">${ref.map(a => chip(a.id, a.label, on(a.id), `title="${esc(a.summary || '')}"`)).join('')}</div></div>`;
    html += `<div class="nb-agentrow"><h4>Under evaluation</h4><div class="nb-chips">${vocab.filter(a => a.kind === 'evaluated').map(a => chip(a.id, a.label, on(a.id), `title="${esc(a.summary || '')}"`)).join('')}`
      + rec.customAgents.map((p, i) => `<span class="nb-customagent">${chip('custom-' + i, 'custom', on('custom-' + i))}<input data-custom-agent="${i}" value="${esc(p)}" placeholder="package.module:AgentClass" spellcheck="false" aria-label="Custom agent ${i + 1} import path">${button('<svg class="ic" aria-hidden="true"><use href="#i-x"/></svg>', `data-remove-custom-agent="${i}" aria-label="Remove custom agent ${i + 1}"`, 'nb-remove')}</span>`).join('')
      + button('<svg class="ic" aria-hidden="true"><use href="#i-plus"/></svg> Custom agent', 'id="nb-add-custom-agent"', 'nb-subtab') + '</div></div>';
    // Harbor's own agents: what the recipe's Harbor registers, once it has been scanned (Runner step).
    const builtin = vocab.filter(a => a.kind === 'builtin');
    html += builtin.length ? `<div class="nb-agentrow"><h4>Harbor built-in</h4><div class="nb-chips">${builtin.map(a => chip(a.id, a.label, on(a.id), `title="${esc(a.summary || '')}"`)).join('')}</div></div>`
      : `<p class="nb-note">Harbor's own agents are offered once the Harbor this recipe pins has been scanned: Runner step, <em>Install</em>.</p>`;

    html += `<div class="nb-agentrow"><h4>Controls</h4><div class="nb-chips">${ctl.map(a => chip(a.id, a.label, on(a.id), `title="${esc(a.summary || '')}"`)).join('')}</div></div>`;
    return html;
  };
  // Harbor's per-trial settings, shared by every selected agent.
  // Time limits per phase, in minutes, when the benchmark's declared
  // timeouts are recorded; the multipliers Harbor takes are derived from them
  // and kept out of sight. A benchmark with nothing recorded gets the multipliers.
  const timeLimits = rec => {
    const t = C.effectiveTimeouts(rec);
    if (!t) return `<div class="nb-two">${field('Agent timeout multiplier','timeoutMultiplier',rec.timeoutMultiplier,{type:'number',min:0.01,hint:'This benchmark has no recorded timeouts, so only the multiplier can be set: 1 keeps what each task declares.'})}${field('Agent setup timeout multiplier', 'setupTimeoutMultiplier', rec.setupTimeoutMultiplier, {type: 'number', min: 0.01, placeholder: '1'})}</div>`
      + `<div class="nb-two">${field('Verifier timeout multiplier', 'verifierTimeoutMultiplier', rec.verifierTimeoutMultiplier, {type: 'number', min: 0.01, placeholder: '1'})}${field('Environment build timeout multiplier', 'buildTimeoutMultiplier', rec.buildTimeoutMultiplier, {type: 'number', min: 0.01, placeholder: '1'})}</div>`;
    const fmt=s=>s==null?'–':s>=3600?(s/3600).toFixed(s%3600?1:0)+' h':s>=60&&s%60===0?(s/60)+' min':s>=600?(s/60).toFixed(1)+' min':s+' s';
    return `<div class="nb-note"><table class="nb-timeouts nb-timelimits"><thead><tr><th>Phase</th><th>Declared by the tasks</th><th>Time limit · minutes</th></tr></thead><tbody>${t.phases.map(p=>`<tr><td>${esc(p.label)}</td><td>${fmt(p.declared)}</td><td><input type="number" min="0.1" step="any" data-minutes="${p.key}" value="${p.minutes ?? ''}" aria-label="${esc(p.label)} time limit in minutes"></td></tr>`).join('')}</tbody></table></div>`;
  };
  const commonSettings = rec => `<div class="nb-categoryhead"><h3>Common settings</h3><p>Every trial, whichever agent runs it.</p></div>`
    + `<div id="nb-timeouts">${timeLimits(rec)}</div>`
    + `<div class="nb-two">${field('Attempts per task', 'attempts', rec.attempts, {type: 'number', min: 1, placeholder: '1'})}<span></span></div>`
;
  // One tab per selected agent: the parameters this catalogue knows for it,
  // its extra --ak list, and what else it needs.
  const agentTab = (rec, id) => {
    const a = C.agentById(id, rec);
    let html = `<div class="nb-categoryhead"><h3>${esc(agentLabel(id, rec))}</h3><p>${esc(a?.summary || (a?.custom ? 'Your own agent class, passed to Harbor by import path.' : ''))}</p></div>`;
    if (id === 'tau3-llm-agent') html += parameterRows(id)
      + field('Adapter directory · on the run target', 'adapterPath:' + id, C.adapterPath(rec, id), {list: 'nb-paths', hint: 'Harbor’s source tree holds this agent (adapters/tau3-bench). The run checks this directory before it starts; ~ is the run target’s home.'});
    if (!a?.custom && id !== 'tau3-llm-agent') html += `<p class="nb-note">Harbor lists this agent\'s own options with <code>harbor agents schema ${esc(a?.arg || id)}</code>; this catalogue records none for it.</p>`;
    html += `<div class="fl">Extra --ak for ${esc(agentLabel(id, rec))} only</div><div id="nb-parameters">${customRows(id)}</div>`;
    return html;
  };
  // Switching runner keeps the recipe being edited, one per runner, for as long as the page is open: switching back finds it as it was.
  const keptByRunner = {};
  // Nullius's own mark for the standard; Harbor's for Harbor
  const runnerMark = x => x.standard ? '<span class="brand-mark nb-nullius-mark" aria-hidden="true"></span>'
    : '<svg aria-hidden="true"><use href="/static/brand/marks.svg#harbor"/></svg>';
  // A card per runner that runs the benchmark, alone when only one does: Harbor, and Nullius (the standard).
  const runnerCard = (x, on, label, summary, mark) => tile({attr: 'runner', key: x.key, on, mark, title: label, tip: summary || ''});
  const runnerStep = rec => {
    const has = C.runnersOf(C.benchKey(rec)), list = C.runners().filter(x => x.builtin && has.includes(x.key));
    const cards = list.length ? `<div class="nb-pick-grid">` + list.map(x => runnerCard(x, x.key === rec.harness, x.label, x.summary, runnerMark(x))).join('') + '</div>'
      : `<label class="nb-field ui-field-row"><span class="ui-field-copy">Runner</span><span class="nb-fixed">${esc((C.runners().find(x => x.key === rec.harness) || {}).label || rec.harness)}</span></label>`;
    return `<div class="nb-sectionhead"><h2>What runs it?</h2></div>` + cards + (rec.harness === 'harbor' ? harborPanel(rec) : '');
  };
  // the version a standard recipe names (``key@version``), '' for the default
  const versionOf = rec => C.isStandard(rec) && String(rec.benchmark || '').includes('@') ? String(rec.benchmark).split('@')[1] : '';
  // Every benchmark of both runners in one list, the Benchmarks page's (placeGrid, /new-run/benchmarks); picking one
  // sets the runner that runs it (Nullius when both do).
  const benchmarkStep = rec => {
    const sb = C.standardBase(rec);
    const versions = C.isStandard(rec) && sb && (sb.versions || []).length > 1
      ? `<label class="nb-field ui-field-row"><span class="ui-field-copy">Version of ${esc(sb.label)}<small>Each version pins its own upstream, datasets and proofs.</small></span><select data-std-version>${sb.versions.map(v => `<option value="${esc(v.ref)}" data-origin="${esc(v.origin)}" data-label="${esc(v.choice_label || v.label || v.version)}${v.default ? ' (default)' : ''}" ${v.ref === rec.benchmark || (v.default && rec.benchmark === sb.key) ? 'selected' : ''}>${esc(v.choice_label || v.label || v.version)}${v.origin === 'experiment' ? ' · Experiment' : ' · Official'}${v.default ? ' (default)' : ''}</option>`).join('')}</select></label>` : '';
    return `<div class="nb-sectionhead"><h2>Choose a benchmark.</h2></div><div id="nb-bench-grid"></div>` + versions;
  };
  // Put the recipe on a runner, keeping the one each runner had: the benchmark follows.
  const toRunner = (target, key) => {
    if (target !== r().harness) { keptByRunner[r().harness] = r(); recipe = keptByRunner[target] || (target === 'harbor' ? C.create() : C.createStandard(key)); stages.reset('compile'); tab = 'select'; dropStartOverAsk(); }
    if (C.benchKey(r()) !== key) { if (C.isStandard(r())) C.setStandardBenchmark(r(), key); else C.setBenchmark(r(), key); }
  };
  // Branch, tag or commit first; then that kind's list, or the commit typed, for the
  // repository a Harbor is pinned from: `o.kindAttr` and `o.refAttr` name the data
  // attributes its two controls answer to.
  const KIND_LABEL = {branch: 'Branch', tag: 'Tag', commit: 'Commit'};
  const cap = s => s.charAt(0).toUpperCase() + s.slice(1);
  const refPicker = o => {
    const got = o.got || {loading: true}, kind = o.kind || 'commit';
    const lists = {branch: got.branches || [], tag: got.tags || []}, totals = {branch: got.branches_total || 0, tag: got.tags_total || 0};
    // A segmented control: one pill slides to the kind chosen (placeThumb), a kind with nothing to offer is dimmed.
    const segments = ['branch', 'tag', 'commit'].map(k => {
      const unknown = k !== 'commit' && (got.loading || got.error), none = k !== 'commit' && !unknown && !totals[k];
      const count = k === 'commit' ? '' : `<span class="nb-seg-count" aria-label="${totals[k] || 'none'}">${totals[k] || '0'}</span>`;
      return `<button type="button" class="nb-seg-btn" role="radio" aria-checked="${k === kind}" tabindex="${k === kind ? 0 : -1}" data-${o.kindAttr}="${k}" ${(unknown || none) && k !== kind ? 'disabled' : ''}>${KIND_LABEL[k]}${count}</button>`;
    }).join('');
    const said = got.loading ? 'Reading branches and tags…' : got.error ? cap(got.error) + '.' : '';
    let body;
    if (kind === 'commit') body = o.commitField;
    else {
      const list = lists[kind], extra = list.some(x => x.name === o.revision) ? [] : [{name: o.revision, date: '', commit: ''}];
      const option = x => `<option value="${esc(x.name)}" ${x.name === o.revision ? 'selected' : ''}>${esc(x.name)}${kind === 'branch' && x.name === got.default_branch ? ' · default' : ''}${x.date ? ' · ' + esc(x.date) : ''}${x.commit ? ' · ' + esc(x.commit.slice(0, 12)) : ''}</option>`;
      body = `<label class="nb-field">${KIND_LABEL[kind]}<select data-${o.refAttr} aria-label="${KIND_LABEL[kind]}">${extra.concat(list).map(option).join('')}</select>`
        + `<small>${totals[kind] > list.length ? (kind === 'tag' ? 'The ' + list.length + ' newest of ' + totals[kind] + '. ' : 'The first ' + list.length + ' of ' + totals[kind] + ', the default first. ') : ''}${o.notes[kind]}</small></label>`;
    }
    return `<div class="nb-field"><span>Version of ${esc(o.source)}</span>${segmented(o.seg, 'Version kind', segments)}${said || o.after ? `<small>${esc(said)}${o.after || ''}</small>` : ''}</div>` + body;
  };
  // Which Harbor runs a Harbor recipe (C.harborPin): one of the five newest
  // releases of the official package on PyPI, the newest preselected, or a repository
  // - a private fork included - at a branch, tag or commit, listed with this
  // machine's git credentials. Read after the page loads, never blocking it.
  // Its agents are asked of it on an explicit choice (a release or a ref
  // picked, or Install): the first ask builds a repository's commit
  // here, later asks read what was kept. Nothing is polled.
  const harbor = {releases: null, refs: {}, scans: {}, kept: {}};
  const harborPanel = rec => {
    const h = rec.harbor || {kind: 'release', version: '', extras: []};
    const kinds = [['release', 'Release'], ['repo', 'Repository']].map(([k, t]) => `<button type="button" class="nb-seg-btn" role="radio" aria-checked="${h.kind === k}" tabindex="${h.kind === k ? 0 : -1}" data-harbor-kind="${k}">${t}</button>`).join('');
    let body = '';
    if (h.kind === 'repo') {
      const url = C.harborRepoUrl(h.repo), got = url ? harbor.refs[url] : null;
      body = `<label class="nb-field">Repository<input data-harbor-repo aria-label="Harbor repository" value="${esc(h.repo || '')}" autocomplete="off" spellcheck="false"><small>owner/name or a git URL</small></label>`;
      if (url) {
        const head = ((got && got.branches) || []).find(x => x.name === h.revision)?.commit;
        body += refPicker({got, kind: h.revisionKind, revision: h.revision, source: C.repoLabel(url), seg: 'harbor-ref', kindAttr: 'harbor-ref-kind', refAttr: 'harbor-ref',
          after: got && !got.loading ? ' ' + button('<svg class="ic" aria-hidden="true"><use href="#i-refresh"/></svg> List again', 'data-harbor-refs-fresh', 'nb-inlinebutton') : '',
          commitField: `<label class="nb-field">Commit<input data-harbor-commit aria-label="Harbor commit" value="${esc(h.commit || '')}" autocomplete="off" spellcheck="false"><small>The full 40-character commit: it is the pin.</small></label>`,
          notes: {branch: 'Pinned at the commit shown' + (h.commit ? ', ' + h.commit.slice(0, 12) : '') + ': the recipe keeps it, and a later push to the branch changes nothing until it is chosen again.' + (head && h.commit && head !== h.commit ? ' The branch has moved to ' + head.slice(0, 12) + ' since; choose it again to move the pin.' : ''),
            tag: 'Pinned at the commit the tag names' + (h.commit ? ', ' + h.commit.slice(0, 12) : '') + '.'}});
      }
    } else {
      const got = harbor.releases || {loading: true}, versions = got.versions || [];
      if (got.loading) body = `<p class="nb-note">Reading Harbor's releases on PyPI…</p>`;
      else if (!versions.length) body = `<label class="nb-field">Version<input data-harbor-version aria-label="Harbor version" value="${esc(h.version || '')}" autocomplete="off" spellcheck="false"><small>${esc(cap(got.error || 'PyPI lists no release'))}. Type a version of the harbor package on PyPI.</small></label>`;
      else {
        // the five newest, and the recipe's own version when it is older than them
        const shown = versions.slice(0, 5), extra = !h.version || shown.some(v => v.version === h.version) ? [] : [{version: h.version, date: ''}];
        body = `<label class="nb-field">Version<select data-harbor-version aria-label="Harbor version">${shown.concat(extra).map(v => `<option value="${esc(v.version)}" ${v.version === h.version ? 'selected' : ''}>${esc(v.version)}${v === versions[0] ? ' · newest' : ''}${v.date ? ' · ' + esc(v.date) : ''}</option>`).join('')}</select>`
          + `<small>The five newest releases on PyPI.</small></label>`;
      }
    }
    return `<div class="nb-harbor"><div class="nb-sectionhead"><h3>Which Harbor?</h3></div><div class="nb-field"><span>Harbor</span>${segmented('harbor-kind', 'Harbor source', kinds)}</div>${body}${harborScanLine(rec)}</div>`;
  };
  // The pinned Harbor: installed here once (a repository's commit built), then asked for the agents it registers.
  const harborScanLine = rec => {
    const pin = C.harborPin(rec);
    if (!pin) return '';
    const s = harbor.scans[C.harborKey(pin)] || {state: 'absent'}, ask = t => schema.local ? ' ' + button(t, 'data-harbor-scan', 'nb-inlinebutton') : '';
    let html;
    if (s.state === 'scanning') html = `<p class="nb-note nb-harbor-busy" role="status">${esc(pin.kind === 'repo' ? 'Building harbor from ' + C.repoLabel(pin.url) + ' at ' + pin.commit.slice(0, 12) + ' here, then asking it for its agents…' : 'Installing harbor ' + pin.version + ' and asking it for its agents…')} The first time takes a minute or two.</p>`;
    else if (s.state === 'asking') html = `<p class="nb-note">Looking for what was kept of this Harbor…</p>`;
    else if (s.state === 'failed') html = `<p class="nb-error"><svg class="ic" aria-hidden="true"><use href="#i-alert-circle"/></svg> ${esc(s.error || 'the scan failed')}</p><p class="nb-note">The builder offers its own agents until this Harbor answers.${ask('Try again')}</p>`;
    else if (s.state === 'ready') {
      const n = (s.agents || []).length;
      html = `<p class="nb-note"><svg class="ic" aria-hidden="true"><use href="#i-check-circle"/></svg> ${esc(C.harborLabel({...pin, extras: []}))} installed · ${n} agent${n === 1 ? '' : 's'} on the Setup step</p>`;
    } else html = `<p class="nb-note">${esc(C.harborLabel({...pin, extras: []}))} is not installed here yet.${schema.local ? ask(pin.kind === 'repo' ? 'Build and install' : 'Install') : ' It is installed from a browser on the application host.'}</p>`;
    return html;
  };
  // The scan for the recipe's pin, when there is one, is what the agent list is merged with.
  const applyScan = () => {
    const rec = r(), pin = rec.harness === 'harbor' ? C.harborPin(rec) : null, s = pin ? harbor.scans[C.harborKey(pin)] : null;
    C.setScanned(s && s.state === 'ready' ? s.agents : null, pin && C.harborLabel({...pin, extras: []}));
  };
  const harborRedraw = () => { if (step === S.runner || step === S.agent || step === REVIEW) renderForm(); refreshPlan(); };
  async function askScan(build) {
    const rec = r(), pin = rec.harness === 'harbor' ? C.harborPin(rec) : null;
    applyScan();
    if (!pin) return;
    const key = C.harborKey(pin), had = harbor.scans[key];
    if (had && (['scanning', 'asking', 'ready'].includes(had.state) || !build)) return;
    if (build && !schema.local) return;
    harbor.scans[key] = {state: build ? 'scanning' : 'asking'};
    harborRedraw();
    let got;
    try {
      const res = build
        ? await nulliusFetch('/new-run/harbor/agents', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': schema.csrf}, body: JSON.stringify({harbor: pin})})
        : await nulliusFetch('/new-run/harbor/agents?' + new URLSearchParams({kind: pin.kind, version: pin.version || '', repo: pin.repo || '', revisionKind: pin.revisionKind || '', revision: pin.revision || '', commit: pin.commit || ''}));
      got = await res.json().catch(() => ({}));
      if (!got.state) got = {state: build ? 'failed' : 'absent', error: got.error || 'HTTP ' + res.status};
      if (!build && got.state === 'failed') got = {state: 'absent'};
    } catch (e) { got = {state: build ? 'failed' : 'absent', error: String(e)}; }
    harbor.scans[key] = got;
    applyScan();
    harborRedraw();
  }
  async function loadReleases() {
    if (harbor.releases) return;
    harbor.releases = {loading: true};
    let got;
    try { const res = await nulliusFetch('/new-run/harbor/releases'); got = await res.json(); } catch { got = {versions: [], error: 'PyPI could not be read'}; }
    harbor.releases = got;
    if (step === S.runner) { renderForm(); refreshPlan(); }
  }
  async function loadRefs(url, fresh = false) {
    if (!url || (harbor.refs[url] && !fresh) || !schema.local) return;
    harbor.refs[url] = {loading: true};
    if (step === S.runner) renderForm();
    let got;
    try {
      const res = await nulliusFetch('/new-run/harbor/refs?' + new URLSearchParams({repo: url, ...(fresh ? {fresh: '1'} : {})}));
      got = await res.json();
    } catch { got = {error: 'the branches and tags could not be read'}; }
    harbor.refs[url] = got;
    // a repository just named: its default branch, at its commit, to start with
    const h = r().harbor;
    if (h && h.kind === 'repo' && C.harborRepoUrl(h.repo) === url && !h.commit && h.revisionKind !== 'commit' && !got.error) {
      const list = h.revisionKind === 'tag' ? got.tags || [] : got.branches || [], pick = list.find(x => x.name === (h.revision || got.default_branch)) || list[0];
      if (pick) { h.revision = pick.name; h.commit = pick.commit; }
    }
    if (step === S.runner) renderForm();
    refreshPlan();
    askScan(false);
  }
  // On every render: what the recipe's Harbor needs read, each read once a page.
  const harborFollow = () => {
    const rec = r();
    if (rec.harness !== 'harbor') return applyScan();
    loadReleases();
    if (rec.harbor && rec.harbor.kind === 'repo') loadRefs(C.harborRepoUrl(rec.harbor.repo));
    askScan(false);
  };
  // A release not chosen yet becomes the newest, in front of the person: on the Runner step only.
  const preselectRelease = () => {
    const rec = r(), h = rec.harbor, versions = (harbor.releases && harbor.releases.versions) || [];
    if (step === S.runner && rec.harness === 'harbor' && h && h.kind === 'release' && !h.version && versions.length) h.version = versions[0].version;
  };
  // A segmented control: the segments are buttons with role radio; one pill
  // slides under the chosen one. A re-render draws a new control, so the pill
  // starts where that control's last one was and slides from there. The chosen
  // segment is the group's one tab stop; the arrows choose (keydown below).
  // Harbor's own mark where Harbor fetches the tasks; a plain icon where no one's mark belongs. Square tiles, so
  // a mark is never read as a second radio button.
  const HARBOR_MARK = '<svg class="nb-radio-mark" aria-hidden="true"><use href="/static/brand/marks.svg#harbor"/></svg>';
  const iconTile = name => `<span class="nb-radio-mark nb-radio-icon" aria-hidden="true"><svg class="ic ic-lg"><use href="#i-${name}"/></svg></span>`;
  const SOURCE_MARK = { hub: HARBOR_MARK, registry: HARBOR_MARK,
    local: iconTile('folder'), generate: iconTile('wand') };
  const SOURCE_HINT = { hub: 'Harbor fetches the tasks when the run starts.', registry: 'Harbor fetches the tasks when the run starts.',
    local: 'Task folders already on disk. A run on a host is sent them.', generate: "Built first with the benchmark's own generator, into a folder you name." };
  const segmented = (name, label, segments) => `<div class="nb-seg" role="radiogroup" aria-label="${esc(label)}" data-seg="${name}"><span class="nb-seg-thumb" aria-hidden="true"></span>${segments}</div>`;
  const thumbAt = {};
  const placeThumb = () => {
    for (const seg of root.querySelectorAll('.nb-seg')) {
      const th = seg.querySelector('.nb-seg-thumb'), on = seg.querySelector('[aria-checked="true"]'), was = thumbAt[seg.dataset.seg];
      if (!th || !on) continue;
      const to = {left: on.offsetLeft, width: on.offsetWidth};
      if (was) { th.style.transition = 'none'; th.style.left = was.left + 'px'; th.style.width = was.width + 'px'; th.getBoundingClientRect(); th.style.transition = ''; }
      th.style.left = to.left + 'px'; th.style.width = to.width + 'px'; thumbAt[seg.dataset.seg] = to;
    }
  };
  // The provider is one whose key (an OpenAI-compatible endpoint: its URL) is set in Settings, each endpoint by its
  // name: a select of those alone, at any size; none set, an empty one. A recipe naming one whose key is not set keeps it,
  // shown as nothing chosen, until another is chosen. One set that cannot serve this recipe is shown greyed, with
  // the part it cannot serve.
  const providerField = (rec, offered) => {
    const kind = p => p.split(':')[0], set = C.available();
    const have = set.filter(p => offered.includes(kind(p))), current = C.choiceOf(rec);
    const refused = set.filter(p => !offered.includes(kind(p)));
    return select('Provider', 'provider', current, [...have.map(p => [p, C.labelOf(p)]),
      ...refused.map(p => [p, C.labelOf(p) + ' · does not serve ' + C.refusedPart(rec, kind(p)), true])], 'Choose a provider');
  };
  // The Nullius standard (C.isStandard): a benchmark, then an agent or a Module among every one there is - the
  // ones that have not proved the ports it needs shown greyed, with the reasons - a model and a scope.
  // the first clause of a long description, for a line; the whole goes in its title
  // Only credentials needing attention belong in the builder. Without a dataset's default
  // environment, a credential may be needed; task setup decides. Shared requirements appear once.
  // A data provider's token (its provider, not its name) is set in Data providers; the rest in Custom keys.
  function credentialWarnings(b, datasets) {
    const needed = new Map(), states = ((schema.standardHere || {}).licences || {})[b.key] || {};
    datasets.forEach(ds => Object.entries(b.environments || {}).filter(([n]) => !ds.environment || n === ds.environment)
      .forEach(([, e]) => (e.needs_secrets || []).forEach(s => { const had = needed.get(s.name) || {};
        needed.set(s.name, {required: had.required || !!ds.environment, provider: had.provider || s.provider || ''}); })));
    return [...needed].map(([name, {required, provider}]) => {
      const state = states[name];
      if (state && !state.expired) return '';
      const settings = provider
        ? button('Data providers', 'data-href="/settings#data-providers"', 'nb-inlinebutton')
        : button('Custom keys', `data-href="/settings#access-${esc(b.key)}"`, 'nb-inlinebutton');
      const what = provider ? `${esc(({huggingface: 'Hugging Face'})[provider] || provider)} token` : esc(name);
      return `<p class="nb-note nb-error">${state ? `Replace the expired ${what}` : `Add ${provider ? 'a ' : ''}${what}`} in ${settings}${required ? '' : ' (some tasks may need it)'}.</p>`;
    }).join('');
  }
  // The grids drawn by the server and run by the card toolkit (tables.js): the Benchmark step's (/new-run/benchmarks,
  // one choice) here, the standard's Setup step's in recipe/stages.js, both made and placed by it.
  const benchGrid = stages.grid({slot: 'nb-bench-grid', store: 'nb-bench-view', url: () => '/new-run/benchmarks?', chosen: rec => [C.benchKey(rec)], after: benchTasks});
  const placeGrids = () => stages.placeGrids(benchGrid);
  // Tasks of a benchmark with versions (data-tasks, {version: {text, label}}, the default's under ''): the
  // chosen benchmark's as the version the recipe names reads, any other's its default's
  function benchTasks() {
    const rec = r(), on = C.benchKey(rec), v = versionOf(rec);
    root.querySelectorAll('#nb-bench-grid [data-tasks]').forEach(el => {
      const key = el.querySelector('[data-pick]')?.dataset.pick;
      const by = JSON.parse(el.dataset.tasks), t = by[key === on && by[v] ? v : ''];
      const dd = el.querySelector('.bench-stats dd'), dt = el.querySelector('.bench-stats dt'), td = el.querySelector('td[data-col="tasks"] > span');
      if (dd) { dd.textContent = t.text; dt.textContent = t.label; }
      if (td) td.textContent = t.text;

    });
  }
  function standardForm(rec) {
    const st = C.standard(), b = C.standardBench(rec);
    if (!b) return note('Choose a benchmark first', button('Benchmark step', `data-step="${S.benchmark}"`, 'nb-inlinebutton'));
    if (step === S.dataset) {
      // a benchmark whose lists name the one they are cut from: one dataset each list cut from none, its cuts drawn
      // under Which tasks? as its own task sets (familyChoice); the recipe still names the list a run runs
      const nested = C.nestedDatasets(b), chosen = C.datasetsOf(rec);
      const shown = nested ? b.datasets.filter(x => !x.subset_of) : b.datasets;
      const on = x => nested ? chosen.some(id => C.wholeOf(b, id) === x.id) : chosen.includes(x.id);
      const du = b.units || {noun: 'unit', nouns: 'units'};   // a dataset's count, and a task set's, is the benchmark's, whoever runs it
      const labels = x => !x.labels ? '' : ['capabilities', 'domains'].map(family => !x.labels[family].length ? ''
        : `<span class="run-tags" role="group" aria-label="${esc(words(family) + ': ' + x.labels[family].join(', '))}">${x.labels[family].map(a => `<span class="cat-tag">${esc(a)}</span>`).join('')}</span>`).join('')
        + x.labels.notes.map(n => `<span class="muted small">${esc(n)}</span>`).join('');
      return `<div class="nb-sectionhead"><h2>${b.suite ? 'Members' : 'Which datasets?'}</h2>`
        + (b.suite ? '<div class="bench-card-actions"><button type="button" class="btn ghost sm" data-std-members="all">Select all</button><button type="button" class="btn ghost sm" data-std-members="none">Unselect all</button></div>' : '') + '</div>'
        + `<div class="nb-pick-grid std-optgrid"${b.suite ? ' data-suite-members' : ''}>${shown.map(x => tile({attr: 'std-dataset', key: x.id, on: on(x), title: x.label,
          tip: x.summary || '', badges: b.suite ? labels(x) : '', meta: x.units ? x.units + ' ' + (x.units === 1 ? du.noun : du.nouns) : '', foot: b.suite ? '' : datasetChecks(b, x)})).join('')}</div>`
        + (b.suite ? ''
          : b.datasets.filter(x => chosen.includes(x.id)).map(x => (nested ? familyChoice(rec, b, x, du) : taskSetChoice(rec, b, x, du)) + startChoice(rec, b, x, du)).join('')
            + benchOptions(rec, b, 'dataset') + credentialWarnings(b, b.datasets.filter(x => chosen.includes(x.id))));
    }
    if (step === S.agent) return stages.agent(rec);
    if (step === S.model) return stages.model(rec);
    if (step === S.limits) return stages.limits(rec);
    return '';
  }
  // A chosen dataset's tasks: all of them, or one of its task sets (its name, its number of tasks), small cards, a
  // select past five; and the page of its tasks, where a set is made. A recipe from before sets were frozen may name
  // one NAME@N: it is that set.
  function taskSetChoice(rec, b, x, u) {
    const on = (rec.task_sets || {})[x.id] || '', sets = x.sets || [], ref = s => s.name;
    const all = 'All ' + (x.units ? x.units + ' ' : '') + u.nouns;
    const page = `/benchmarks/${encodeURIComponent(b.key)}/tasks/${encodeURIComponent(x.id)}`;
    const picked = sets.find(s => on === s.name || on.split('@')[0] === s.name);
    // a set made at another version of the benchmark says which: the run refuses a task that version lacks
    // a set of several datasets says so: its ids here, of all it holds
    const made = s => (s.version && b.version && s.version !== b.version ? ' · made at ' + s.version_label : '')
      + ((s.datasets || []).length > 1 ? ` · ${s.whole} in ${s.datasets.length} datasets` : '');
    const choice = sets.length + 1 > 5
      ? `<label class="nb-field">Tasks of ${esc(x.label)}<select data-std-taskset-select="${esc(x.id)}"><option value="">${esc(all)}</option>`
        + sets.map(s => `<option value="${esc(ref(s))}" ${s === picked ? 'selected' : ''}>${esc(s.label)} · ${s.units} ${esc(u.nouns)}${esc(made(s))}</option>`).join('')
        + (on && !picked ? `<option value="${esc(on)}" selected>${esc(on)}</option>` : '') + '</select></label>'
      : `<div class="nb-pick-grid std-optgrid">` + [tile({attr: 'std-taskset', key: '', data: ` data-of="${esc(x.id)}"`, on: !on, title: all}),
          ...sets.map(s => tile({attr: 'std-taskset', key: ref(s), data: ` data-of="${esc(x.id)}"`, on: s === picked, title: s.label, tip: s.description || '',
            meta: `${s.units} ${s.units === 1 ? u.noun : u.nouns}${made(s)}`})),
          ...(on && !picked ? [tile({attr: 'std-taskset', key: on, data: ` data-of="${esc(x.id)}"`, on: true, title: on})] : [])].join('') + '</div>';
    // the dataset's name only where several are chosen: one chosen is the one above
    const head = C.datasetsOf(rec).length > 1 ? esc(x.label) + ': which tasks?' : 'Which tasks?';
    return `<div class="nb-sectionhead std-sethead"><h3>${head}</h3><a class="btn ghost sm" href="${page}${picked ? '?set=' + encodeURIComponent(picked.name) : ''}">${picked ? 'Open ' + esc(picked.name) : 'Choose its tasks'} <svg class="ic" aria-hidden="true"><use href="#i-chevron-right"/></svg></a></div>` + choice;
  }
  // a dataset's proofs as its card shows them: its controls, then whether its ids are stable and nothing leaks
  const datasetChecks = (b, x) => (x.controls || []).map(c => controlChip(c)).join('') + checkChip('stable', (x.proofs || {}).units, (x.failed || {}).units, 'the same ids twice, each unique')
    + ((b.controls || []).some(c => c.key === 'oracle') ? checkChip('no leak', (x.proofs || {}).leak, (x.failed || {}).leak, 'nothing of the reference shows before the run') : '');
  // Which tasks? of a benchmark whose lists are cut from one (subset_of): all of it, the benchmark's own sets (its
  // lists cut from it), then the user's sets of any of them. A choice names the list the run runs (data-was: the
  // one chosen before) and, for a user's set, the set
  function familyChoice(rec, b, x, u) {
    const whole = b.datasets.find(d => d.id === C.wholeOf(b, x.id)) || x, cuts = b.datasets.filter(d => d.subset_of === whole.id);
    const on = (rec.task_sets || {})[x.id] || '', many = n => n + ' ' + (n === 1 ? u.noun : u.nouns), was = ` data-was="${esc(x.id)}"`;
    const mine = [whole, ...cuts].flatMap(d => (d.sets || []).map(s => ({...s, of: d})));
    const picked = mine.find(s => s.of.id === x.id && s.name === on.split('@')[0]);
    const made = s => s.version && b.version && s.version !== b.version ? ' · made at ' + s.version_label : '';
    const own = [tile({attr: 'std-family', key: whole.id, data: was, on: x.id === whole.id && !on, title: 'All of it', meta: whole.units ? many(whole.units) : ''}),
      ...cuts.map(d => tile({attr: 'std-family', key: d.id, data: was, on: x.id === d.id && !on, title: d.label, tip: d.summary || '',
        meta: d.units ? many(d.units) : '', foot: datasetChecks(b, d)}))];
    const yours = [...mine.map(s => tile({attr: 'std-family-set', key: s.name, data: was + ` data-in="${esc(s.of.id)}"`, on: s === picked, title: s.label,
        tip: s.description || '', meta: many(s.units) + made(s)})),
      ...(on && !picked ? [tile({attr: 'std-family-set', key: on, data: was + ` data-in="${esc(x.id)}"`, on: true, title: on})] : [])];
    const page = `/benchmarks/${encodeURIComponent(b.key)}/tasks/${encodeURIComponent(picked ? picked.of.id : whole.id)}`;
    const head = C.datasetsOf(rec).length > 1 ? esc(whole.label) + ': which tasks?' : 'Which tasks?';
    return `<div class="nb-sectionhead std-sethead"><h3>${head}</h3><a class="btn ghost sm" href="${page}${picked ? '?set=' + encodeURIComponent(picked.name) : ''}">${picked ? 'Open ' + esc(picked.label) : 'Choose its tasks'} <svg class="ic" aria-hidden="true"><use href="#i-chevron-right"/></svg></a></div>`
      + `<div class="nb-pick-grid std-optgrid">${own.join('')}</div>` + (yours.length ? `<div class="nb-pick-grid std-optgrid std-yoursets" aria-label="Your task sets">${yours.join('')}</div>` : '');
  }
  // A chosen dataset's plan started on some of it: all of it, or specific tasks, ticked in the list of the plan's tasks (the
  // dataset's, or the set's it runs; pickTasks), the rest planned and run later from the job's page. A recipe from
  // before holds a number or a task set: shown chosen, as it is, until another choice.
  function startChoice(rec, b, x, u) {
    const on = (rec.start_with || {})[x.id] || '', ids = Array.isArray(on) ? on : null, data = ` data-of="${esc(x.id)}"`;
    const set = typeof on === 'string' && on.startsWith('set:') ? (x.sets || []).find(s => s.name === on.slice(4).split('@')[0]) : null;
    const older = typeof on === 'string' && on ? (/^\d+$/.test(on) ? 'The first ' + on : set ? set.label : on.slice(4)) : '';
    // each tile names its dataset (data-of): the step drawn again finds the tile, not the Change button of the same pick
    const tiles = [tile({attr: 'std-start', key: '', data, on: !on, title: 'All of it'}),
      tile({attr: 'std-start-pick', key: x.id, data, on: !!ids, title: 'Specific ' + u.nouns, meta: ids ? ids.length + ' chosen' : ''}),
      ...(older ? [tile({attr: 'std-start', key: on, data, on: true, title: older})] : [])];
    return `<div class="nb-sectionhead std-sethead"><h3>${C.datasetsOf(rec).length > 1 ? esc(x.label) + ': start with' : 'Start with'}</h3>`
      + (ids ? `<button type="button" class="btn ghost sm" data-std-start-pick="${esc(x.id)}">Change the ${esc(u.nouns)} <svg class="ic" aria-hidden="true"><use href="#i-chevron-right"/></svg></button>` : '')
      + `</div><div class="nb-pick-grid std-optgrid">${tiles.join('')}</div>`;
  }
  // Specific tasks: the tasks page's list (catalogue/tasks.js) in a dialog, of the dataset's tasks at the recipe's
  // version, or of the set it runs; each tick goes into the recipe at once. Closed with none ticked: all of it.
  function pickTasks(id) {
    const rec = r(), b = C.standardBench(rec), x = b && b.datasets.find(d => d.id === id), dialog = document.getElementById('nb-tasks');
    if (!x || !dialog || !globalThis.nulliusTasks) return;
    const u = b.units || {noun: 'unit', nouns: 'units'}, plan = ((rec.task_sets || {})[id] || '').split('@')[0], set = plan && (x.sets || []).find(s => s.name === plan);
    const page = document.getElementById('nb-tasks-list').content.firstElementChild.cloneNode(true);
    // the tasks page's routes: this base, the dataset, then listing, prepare or rows
    Object.assign(page.dataset, {base: `/benchmarks/${encodeURIComponent(b.key)}/tasks/`, dataset: id, csrf: schema.csrf || '',
      local: schema.local ? 'true' : 'false', nouns: u.nouns, version: b.version || '', within: set ? set.name : '',
      limit: rec.limit || '', options: JSON.stringify({...(rec.model_choice === 'leaderboard' ? (b.leaderboard || {}).bench_options : {}), ...rec.bench_options})});
    const go = page.querySelector('#tasks-list-go');
    if (go) go.textContent = 'List ' + u.nouns;
    document.getElementById('nb-tasks-body').replaceChildren(page);
    document.getElementById('nb-tasks-title').textContent = 'Start with: ' + (set ? set.label : x.label);
    const was = (rec.start_with || {})[id];
    globalThis.nulliusTasks(page, {chosen: Array.isArray(was) ? was : [], onChange: ids => { C.setStartWith(r(), id, ids); }});
    if (!Array.isArray(was)) C.setStartWith(rec, id, []);
    const close = () => {
      const now = (r().start_with || {})[id];
      if (Array.isArray(now) && !now.length) C.setStartWith(r(), id, '');
      dialog.close(); renderForm(); refreshPlan();
    };
    document.getElementById('nb-tasks-done').onclick = close;
    document.getElementById('nb-tasks-close').onclick = close;
    dialog.oncancel = e => { e.preventDefault(); close(); };
    dialog.showModal();
  }
  function customRows(agent = '') {
    // '' lists the shared entries (every agent, and the other owners); an id lists that agent's own --ak.
    const rows = r().custom.map((p, i) => [p, i]).filter(([p]) => agent ? p.scope === 'agent' && p.agent === agent : !p.agent);
    return (agent ? '' : `<p class="nb-note">Name the parameter, choose its owner and type. An agent parameter here reaches every selected agent; one agent's own go on its tab. Unknown options remain marked for review.</p>`) + rows.map(([p,i])=>`<div class="nb-custom"><div class="nb-rowhead"><span class="nb-badge">Custom override${p.agent ? ' · ' + esc(agentLabel(p.agent)) : ''}</span>${button('Remove',`data-remove="${i}"`,'nb-remove')}</div><div class="nb-two"><label class="nb-field">Owner<select data-custom="${i}:scope" ${p.agent?'disabled':''}>${C.scopes().map(([v,t])=>`<option value="${v}" ${p.scope===v?'selected':''}>${t}</option>`).join('')}</select></label><label class="nb-field">Parameter name<input data-custom="${i}:key" value="${esc(p.key)}" placeholder="custom_setting" spellcheck="false"></label></div><div class="nb-two"><label class="nb-field">Type<select data-custom="${i}:type">${[['string','Text'],['number','Number'],['boolean','Boolean'],['JSON','JSON'],['flag','Flag without value']].map(([v,t])=>`<option value="${v}" ${p.type===v?'selected':''}>${t}</option>`).join('')}</select></label><label class="nb-field">Value<input data-custom="${i}:value" value="${esc(p.value)}" placeholder="${p.type==='boolean'?'true or false':'Value'}" ${p.type==='flag'?'disabled':''} spellcheck="false"></label></div></div>`).join('')+button('+ Add parameter',`id="nb-add" data-add-agent="${esc(agent)}"`);
  }
  // The parameters the launch vocabulary files under one agent (launch.py: a parameter's group is the agent it is sent to).
  function parameterRows(agent) {
    return C.parameters().filter(p=>p.group===agent).map(p=>{
      const value=r().params[p.key];
      const control=field(p.label,'param:'+p.key,value,{type:['number','integer'].includes(p.type)?'number':'text',min:p.min??'',max:p.max??'',hint:p.help,placeholder:p.default==null?'Use agent default':''});
      return `<div class="nb-parameter">${control}</div>`;
    }).join('');
  }
  function categoryContent(category) {
    const rec=r(); let html='';
    if(category==='Model'){
      html='<div class="nb-categoryhead"><h3>Model</h3><p>The model as the provider lists it, e.g. <code>gpt-5.2</code>.</p></div>';
      if(C.needsCredentials(rec)){
        const controlOnly=!rec.agents.some(id=>!schema.agents.find(a=>a.id===id)?.control);
        const tau3=rec.benchmark==='tau3-bench';
        html+=providerField(rec,C.providersOf(rec));
        if(tau3&&controlOnly)html+=`<div class="nb-two">${field('Model · customer','userModel',rec.userModel,{list:'nb-models',placeholder:'vendor/model, as the provider lists it'})}${field('Model · evaluator','evalModel',rec.evalModel,{list:'nb-models',placeholder:'same as the customer'})}</div>`;
        else if(tau3)html+=field('Main model','model',rec.model,{list:'nb-models',placeholder:'vendor/model, as the provider lists it'})+`<div class="nb-two">${field('Model · customer','userModel',rec.userModel,{list:'nb-models',placeholder:'same as main model'})}${field('Model · evaluator','evalModel',rec.evalModel,{list:'nb-models',placeholder:'same as the customer'})}</div>`;
        else html+=field('Model','model',rec.model,{list:'nb-models',placeholder:'vendor/model, as the provider lists it'});
        html+=keyLine(rec);
      }else html+=rec.agents.length?note('No model needed','A control calls no model, and its run is handed no key at all.'):note('Choose an agent','The model step follows the agent.');
    }
    if(category==='Extra parameters')html='<div class="nb-categoryhead"><h3>Extra parameters</h3><p>Pass additional typed options to the agent, to Harbor, to the environment or to the verifier.</p></div>';
    return html;
  }
  function renderForm() {
    preselectRelease();
    root.dataset.modelProvider = C.choiceOf(r());
    root.dataset.paperModels = JSON.stringify(r().model_choice === 'paper' && C.paperListed(r()) ? ((C.paperModels(r()).sent || {})[r().provider] || {}) : null);
    root.dataset.standardModel = String(C.isStandard(r()));
    const rec=r(), d=C.dataset(rec);
    let html='';
    const own=C.isStandard(rec);
    if(step===S.benchmark)html=benchmarkStep(rec);
    else if(step===S.runner)html=runnerStep(rec);
    else if(own&&step<S.where)html=standardForm(rec);
    if(!own&&step===S.dataset){
      html='<div class="nb-sectionhead"><h2>Where do the tasks come from?</h2></div>';
      const radio=radioOf(C.sources(rec).map(([v])=>v),v=>v===rec.source);
      if(C.sources(rec).length>1)html+=`<div class="nb-pick-grid" role="radiogroup" aria-label="Where the tasks come from">${C.sources(rec).map(([v,t])=>tile({attr:'harbor-source',key:v,on:v===rec.source,radio:radio(v),mark:SOURCE_MARK[v],title:t,tip:SOURCE_HINT[v]||''})).join('')}</div>`;
      if(rec.source==='generate'){
        const g=d?.generate||{};
        html+=field(g.checkout||'Generator checkout','generatorRoot',rec.generatorRoot,{list:'nb-paths',placeholder:g.example||''})+field('Generated task destination','path',rec.path,{list:'nb-paths',placeholder:(d?.local)||''});
      }else if(rec.source==='local')html+=field('Task folder','path',rec.path,{list:'nb-paths',placeholder:(d?.local)||'../harbor-datasets/my-tasks'});
      else html+=field('Dataset reference','dataset',rec.dataset,{list:'nb-registry',placeholder:'name@version or org/name'})+button('Refresh Harbor catalogue','id="nb-refresh"');
    }
    if(!own&&step===S.agent){
      const tabs=[['select','Select agents'],['common','Common settings'],...rec.agents.map(id=>[id,agentLabel(id,rec)]),['extra','Extra parameters'+(rec.custom.filter(p=>!p.agent).length?' · '+rec.custom.filter(p=>!p.agent).length:'')]];
      if(!tabs.some(([t])=>t===tab))tab='select';
      html=`<div class="nb-sectionhead"><h2>Configure your agents.</h2></div>`;
      html+=`<nav class="nb-subtabs nb-categories" aria-label="Agent tabs">${tabs.map(([t,label])=>button(esc(label),`data-tab="${esc(t)}" aria-pressed="${tab===t}"`,'nb-subtab')).join('')}</nav>`;
      if(tab==='select')html+=agentCards(rec);
      else if(tab==='common')html+=commonSettings(rec);
      else if(tab==='extra')html+=categoryContent('Extra parameters')+`<div id="nb-parameters">${customRows()}</div>`;
      else html+=agentTab(rec,tab);
    }
    if(!own&&step===S.model){
      html='<div class="nb-sectionhead"><h2>Choose your model.</h2></div>'+modelChoiceCards(rec)+categoryContent('Model');
    }
    if(!own&&step===S.limits){
      html='<div class="nb-sectionhead"><h2>Scope & execution</h2></div>';
      const allTasks=(()=>{const ds=schema.datasets.find(d=>d.benchmark===rec.benchmark);return ds&&ds.tasks?'all '+ds.tasks:'all';})();
      html+=`<div class="nb-two">${field('Number of tasks','tasks',rec.tasks,{type:'number',min:1,placeholder:allTasks,hint:'Empty: '+allTasks+'.'})}${field('Concurrent trials','concurrency',rec.concurrency,{type:'number',min:1})}</div>`;
      html+=`<div class="nb-two">${field('Retries after an error','retries',rec.retries,{type:'number',min:0,placeholder:'0'})}${field('Include task names · optional glob','include',rec.include,{placeholder:'django*'})}</div>`
        +harborExecutableFields(rec);
      html+=field('Output directory','output',rec.output,{});
    }
    if(step===S.where&&C.isStandard(rec)){stages.keepWhere(rec);html=stages.where(rec);}
    else if(step===S.where){
      // Where the recipe runs when Run is pressed: this machine, or a host from Settings.
      const H=schema.hosts||[], rec2=r(), on=v=>rec2.where===v;
      html='<div class="nb-sectionhead"><h2>Where does it run?</h2></div>'
        +`<div class="nb-pick-grid nb-where">${[['local','This machine','Nullius runs the script here, in runs/'+esc(rec2.name)+'.'],...H.map(h=>[h.entry,h.label,own?'Over ssh. uv and a snapshot of this runner are put there if missing; results and proofs come back as it runs.':'Over ssh. The tasks are sent there, and a repository’s Harbor as the wheels built here; uv runs the Harbor the recipe pins; the job comes back as it runs.'])].map(([v,t,sub])=>machineTile('where',v,t,sub,on(v))).join('')}</div>`
        +(H.length?button('Test connection','id="nb-test-host"'+(rec2.where==='local'?' disabled':''))+' <span id="nb-hosttest" class="nb-note"></span>':note('No host yet','Hosts are named in Settings → Hosts; this machine is the only choice until then.'));
    }
    if(step===REVIEW)html=stages.review(rec);
    // a choice draws its step again: the keyboard stays on that choice
    keepFocus($('#nb-form'),()=>{$('#nb-form').innerHTML=html+'<p id="nb-localerrors" class="nb-error" role="status"></p>';placeGrids();});
    if(step===REVIEW&&schema.local){stages.drawPrereq();stages.checkPrereq();}
    $('#nb-back').hidden=step===S.benchmark;
    $('#nb-next').innerHTML=step===REVIEW?'Export recipe JSON':esc(steps[nextShown(step,1)])+' <svg class="ic" aria-hidden="true"><use href="#i-chevron-right"/></svg>';
    placeThumb();
  }
  // The recipe checked again (stages.refresh), then what this page holds of it: Next's state and the draft
  function refreshPlan() {
    stages.refresh();
    $('#nb-next').disabled=step===REVIEW&&stages.compiled().errors.length>0;
    saveDraft();
  }
  // The underline under the active step is one element that slides to it. It follows the nav's own width, not
  // the window's: the Getting started panel narrows the page without a resize event.
  const moveUnderline=()=>{const nav=$('.nb-steps'),on=nav.querySelector('.nb-step[aria-pressed=true]'),bar=nav.querySelector('.nb-stepbar');if(!on||!bar)return;const u=underlineAt(on,[...nav.querySelectorAll('.nb-step')].pop());bar.style.left=u.left+'px';bar.style.bottom=u.bottom+'px';bar.style.width=u.width+'px';};
  new ResizeObserver(moveUnderline).observe($('.nb-steps'));
  // Next and Back skip a step no recipe shows (Setup, its number kept for saved drafts)
  const nextShown=(i,dir)=>{let j=i+dir;while(j>S.benchmark&&j<REVIEW&&!C.stepShown(r(),j))j+=dir;return Math.max(S.benchmark,Math.min(REVIEW,j));};
  // draw again where the reader is: every scrolled box the builder sits in keeps its offset (a pick redraws the step)
  function inPlace(draw){
    const boxes=[];for(let e=root;e;e=e.parentElement)if(e.scrollTop)boxes.push([e,e.scrollTop]);
    const page=document.scrollingElement,y=page?page.scrollTop:0;
    draw();boxes.forEach(([e,t])=>{e.scrollTop=t;});if(page)page.scrollTop=y;
  }
  function render(focus=false,form=true) {
    const nav=$('.nb-steps');
    if(!nav.querySelector('.nb-stepbar'))nav.innerHTML='<span class="nb-stepbar" aria-hidden="true"></span>';
    nav.querySelectorAll('.nb-step').forEach(b=>b.remove());
    if(!C.stepShown(r(),step))step=nextShown(step,step>S.setup?-1:1);
    const shown=steps.map((t,i)=>i).filter(i=>C.stepShown(r(),i));
    nav.insertAdjacentHTML('afterbegin',shown.map((i,n)=>button(`<em>0${n+1}</em>${steps[i]}`,`data-step="${i}" aria-pressed="${step===i}"`,'nb-step')).join(''));
    if(form)renderForm();refreshPlan();moveUnderline();saveDraft();harborFollow();
    if(focus){const heading=$('#nb-form h2');if(heading){heading.tabIndex=-1;heading.focus({preventScroll:true});heading.scrollIntoView({block:'nearest'});}}
  }
  async function loadSaved(){try{saved=await store.list();}catch(e){status('Saved recipes cannot be read: '+e.message);}if($('#nb-saved').open)renderSaved();}
  const recipeSlug = title => title.normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase().replace(/[^a-z0-9._-]+/g,'-').replace(/^[^a-z0-9]+|[-.]+$/g,'').slice(0,72) || 'recipe';
  function savedState(recipe){try{return C.validate(C.fromJSON(recipe)).errors.length?' · Draft':'';}catch{return ' · Needs review';}}
  function renderSaved(){
    $('#nb-saved-list').innerHTML=savedList({saved,local:schema.local,why:schema.recipesWhy,esc,button,state:savedState});
  }
  function download(text,filename,type){const url=URL.createObjectURL(new Blob([text],{type})),link=document.createElement('a');link.href=url;link.download=filename;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
  function updateSavePreview(){
    // as the store decides: the recipe this page holds is updated (renamed), else the one of this name; a name another holds is refused
    const title=$('#nb-recipe-title').value.trim(),held=saved.find(s=>s.id===savedId),other=saved.find(s=>s.name===title&&s!==held);
    $('#nb-recipe-title').setCustomValidity(!title?'Enter a name for this recipe.':held&&other?'Another saved recipe has this name.':'');
    $('#nb-save-submit').textContent=held||other?'Update recipe':'Save recipe';
    $('#nb-save-message').textContent=held&&other?'Another saved recipe has this name.':held&&held.name!==title?'Saving renames “'+held.name+'”.':other?'A recipe with this name exists. Saving will update it.':'';
  }
  function openSave(){
    $('#nb-recipe-title').value=r().title||r().name.replace(/-/g,' ');
    updateSavePreview();$('#nb-save-dialog').showModal();$('#nb-recipe-title').focus();$('#nb-recipe-title').select();
  }
  async function save(){
    const title=$('#nb-recipe-title').value.trim();if(!title){$('#nb-recipe-title').focus();return;}
    const candidate={...C.copy(r()),title,name:recipeSlug(title)};
    if(C.validate(candidate).errors.some(e=>/environment variable name|credentials; do not put/.test(e.message))){$('#nb-save-message').textContent='Use environment variable names for credentials before saving. Their values belong in your shell.';return;}
    try{
      const item=await store.save(candidate,savedId);saved=[item,...saved.filter(s=>s.id!==item.id)];savedId=item.id;
      recipe=candidate;dropStartOverAsk();$('#nb-save-dialog').close();render();renderSaved();
      status('Saved “'+title+'”'+(stages.compiled().errors.length?' as a draft.':'.'));
    }catch(e){ $('#nb-save-message').textContent='Not saved: '+e.message; }
  }
  root.addEventListener('submit',event=>{if(event.target.id==='nb-save-form'){event.preventDefault();save();}});
  // The button says it is reading until the answer's toast replaces it: a toast alone would be gone before a slow answer.
  async function refreshRegistry(){const b=$('#nb-refresh'),label=b.textContent;b.disabled=true;b.classList.add('nb-loading');b.setAttribute('aria-busy','true');b.textContent='Reading Harbor’s catalogue…';try{const response=await nulliusFetch('/new-run/registry');if(!response.ok)throw Error();const data=await response.json(),names=[...new Set([...schema.datasets.map(d=>d.registry),...schema.seenRegistry,...(data.names||[]),...(data.hub||[])])].filter(Boolean);$('#nb-registry').innerHTML=names.map(n=>`<option value="${esc(n)}"></option>`).join('');status(names.length+' catalogue references available. You can also enter one directly.');}catch{status('Catalogue refresh unavailable. Existing references and custom entry still work.');}finally{if(b.isConnected){b.disabled=false;b.classList.remove('nb-loading');b.removeAttribute('aria-busy');b.textContent=label;}}}
  function completeDirectory(value){clearTimeout(pendingDirs);const seq=++dirsSequence;pendingDirs=setTimeout(async()=>{try{const response=await nulliusFetch('/new-run/dirs?path='+encodeURIComponent(value));if(!response.ok)return;const data=await response.json();if(seq===dirsSequence)$('#nb-paths').innerHTML=(data.dirs||[]).map(p=>`<option value="${esc(p)}"></option>`).join('');}catch{}},180);}
  // Start over (startOver): Escape outside a dialog is Keep it; another recipe taking the page's place (a load, an import,
  // the other runner's) drops the question
  const startOverClick=id=>startOver(id,{button:$('#nb-startover'),ask:$('#nb-startover-ask'),keep:$('#nb-startover-keep')},()=>C.atDefaults(r()),()=>{try{localStorage.removeItem(draftKey);}catch{}recipe=C.prefill({});savedId='';stages.reset('start');step=S.benchmark;tab='select';status('Started over from the defaults.');render();});
  const dropStartOverAsk=()=>{$('#nb-startover-ask').hidden=true;$('#nb-startover').setAttribute('aria-expanded','false');};
  // A radio group's arrows, a segmented control's or radioOf's tiles': the next radio that can be chosen, around the ends,
  // is chosen, and the keyboard stays on it even where a click hands it on (Repository: to its field)
  root.addEventListener('keydown',event=>{const on=event.target.closest('[role=radio]'),by={ArrowRight:1,ArrowDown:1,ArrowLeft:-1,ArrowUp:-1}[event.key];if(!on||!by||event.altKey||event.ctrlKey||event.metaKey)return;event.preventDefault();const open=[...on.closest('[role=radiogroup]').querySelectorAll('[role=radio]:not(:disabled)')],next=open[(open.indexOf(on)+by+open.length)%open.length];if(next!==on){next.focus();keepFocus($('#nb-form'),()=>next.click());}});
  root.addEventListener('keydown',event=>{if(event.key==='Escape'&&!$('#nb-startover-ask').hidden&&!event.target.closest('dialog')){event.preventDefault();startOverClick('nb-startover-keep');}});
  // Saved recipes and its Delete's question: dialogs that a click on the backdrop closes, as Esc does (a button's click, by key too, is not one)
  for(const dialog of [$('#nb-saved'),$('#nb-ask')])dialog.addEventListener('click',event=>{if(event.target!==event.currentTarget)return;const box=event.currentTarget.getBoundingClientRect();if(event.clientX<box.left||event.clientX>box.right||event.clientY<box.top||event.clientY>box.bottom)event.currentTarget.close();});
  root.addEventListener('click',async event=>{
    const b=event.target.closest('button');if(!b)return;const d=b.dataset;
    if(d.agent){const on=r().agents.includes(d.agent);r().agents=on?r().agents.filter(id=>id!==d.agent):[...r().agents,d.agent];renderForm();refreshPlan();return;}
    else if(d.href){if(!window.nulliusOpenSettings?.(d.href,b))location.href=d.href;return;}
    else if(b.id==='nb-add-custom-agent'){r().customAgents.push('');r().agents.push('custom-'+(r().customAgents.length-1));renderForm();refreshPlan();root.querySelector('[data-custom-agent="'+(r().customAgents.length-1)+'"]')?.focus();return;}
    else if(d.removeCustomAgent!==undefined){const i=Number(d.removeCustomAgent),rec=r(),kept=rec.agents.filter(id=>id.startsWith('custom-')&&id!=='custom-'+i).map(id=>Number(id.slice(7)));rec.customAgents.splice(i,1);rec.agents=rec.agents.filter(id=>!id.startsWith('custom-')).concat(kept.map(k=>'custom-'+(k>i?k-1:k)));renderForm();refreshPlan();$('#nb-add-custom-agent').focus();return;}   // the next one takes its number: not to its Remove
    // The Harbor panel (Runner step): a release or a repository, a ref of it, installed and asked for its agents.
    else if(d.harborKind){const rec=r(),h=rec.harbor||{},k=d.harborKind;if(k===h.kind)return;harbor.kept[h.kind]=h;rec.harbor=harbor.kept[k]||(k==='repo'?{kind:'repo',repo:'',revisionKind:'branch',revision:'',commit:'',extras:[]}:{kind:'release',version:'',extras:[]});applyScan();renderForm();refreshPlan();harborFollow();root.querySelector(k==='repo'?'[data-harbor-repo]':'[data-harbor-kind="release"]')?.focus();return;}
    else if(d.harborRefKind){const h=r().harbor,got=harbor.refs[C.harborRepoUrl(h.repo)]||{},k=d.harborRefKind;if(k===h.revisionKind)return;h.revisionKind=k;const pick=k==='branch'?(got.branches||[]).find(x=>x.name===got.default_branch)||(got.branches||[])[0]:k==='tag'?(got.tags||[])[0]:null;if(pick){h.revision=pick.name;h.commit=pick.commit;}else if(k==='commit')h.revision=h.commit;else{h.revision='';h.commit='';}applyScan();renderForm();refreshPlan();askScan(false);root.querySelector(`[data-harbor-ref-kind="${k}"]`)?.focus();return;}
    else if(d.harborScan!==undefined){askScan(true);return;}
    else if(d.harborRefsFresh!==undefined){loadRefs(C.harborRepoUrl(r().harbor.repo),true);return;}
    else if(d.runner){toRunner(d.runner,C.benchKey(r()));}
    else if(d.stdBench){C.setStandardBenchmark(r(),d.stdBench);}
    else if(d.stdMembers){const before=C.datasetsOf(r());r().datasets=d.stdMembers==='all'?C.standardBench(r()).datasets.map(x=>x.id):[];delete r().dataset;stages.membersChanged(before);}
    else if(d.stdDataset){const rec=r(),c=C.datasetsOf(rec),b=C.standardBench(rec),mine=c.filter(k=>C.wholeOf(b,k)===d.stdDataset);rec.datasets=mine.length?(b.suite||c.length>mine.length?c.filter(k=>!mine.includes(k)):c):[...c,d.stdDataset];delete rec.dataset;C.keepTaskSets(rec);C.keepStartWith(rec);if(b.suite)stages.membersChanged(c);}
    // the choice's group is drawn again as the chosen list's: so named (data-was), the redraw finds the choice in that group
    else if(d.stdFamily!==undefined){C.swapDataset(r(),d.was,d.stdFamily);d.was=d.stdFamily;}
    else if(d.stdFamilySet!==undefined){C.swapDataset(r(),d.was,d.in);C.setTaskSet(r(),d.in,d.stdFamilySet);d.was=d.in;}
    else if(d.stdTaskset!==undefined){C.setTaskSet(r(),d.of,d.stdTaskset);}
    else if(d.stdStart!==undefined){C.setStartWith(r(),d.of,d.stdStart);}
    else if(d.stdStartPick!==undefined){pickTasks(d.stdStartPick);return;}
    else if(d.harborSource){r().source=d.harborSource;}
    else if(d.benchmark){C.setBenchmark(r(),d.benchmark);}
    else if(d.where!==undefined){r().where=d.where;}
    else if(d.step!==undefined){step=Number(d.step);if(d.configGroup!==undefined){const g=d.configGroup;tab=g==='Extra parameters'?'extra':r().agents.includes(g)?g:'select';}}
    else if(d.tab){tab=d.tab;step=S.agent;}
    else if(d.remove!==undefined){r().custom.splice(Number(d.remove),1);render();$('#nb-add').focus();return;}   // the next row takes its number: not to its Remove
    else if(d.load){try{recipe=C.fromJSON(saved.find(s=>s.id===d.load).recipe, loadNotes);savedId=d.load;step=REVIEW;dropStartOverAsk();$('#nb-saved').close();status('Loaded “'+(recipe.title||recipe.name)+'”.');}catch(error){status('This saved recipe cannot be read: '+error.message);return;}}
    else if(d.ask){const q=$('#nb-ask');q.innerHTML=C.deleteAsk(saved.find(s=>s.id===d.ask),'nb-ask-h',esc);q.showModal();return;}
    else if(d.close!==undefined){$('#nb-ask').close();return;}
    else if(d.delete){$('#nb-ask').close();try{await store.remove(d.delete);saved=saved.filter(s=>s.id!==d.delete);if(savedId===d.delete)savedId='';renderSaved();$('#nb-saved-close').focus();status('Saved recipe deleted.');}catch(e){status('Not deleted: '+e.message);}return;}
    else if(b.id==='nb-add'){r().custom.push({scope:'agent',key:'',type:'string',value:'',...(d.addAgent?{agent:d.addAgent}:{})});}
    else if(b.id==='nb-next'){if(step===REVIEW){if(!stages.compiled().errors.length)download(JSON.stringify(r(),null,2)+'\n',r().name+'.json','application/json');return;}step=nextShown(step,1);}
    else if(b.id==='nb-back')step=nextShown(step,-1);
    else if(b.id==='nb-save'){if(schema.local)openSave();return;}
    else if(b.id.startsWith('nb-startover')){startOverClick(b.id);return;}
    else if(b.id==='nb-save-cancel'){$('#nb-save-dialog').close();return;}
    else if(b.id==='nb-saved-toggle'){renderSaved();$('#nb-saved').showModal();loadSaved();return;}
    else if(b.id==='nb-saved-close'){$('#nb-saved').close();return;}
    else if(b.id==='nb-import'){$('#nb-import-file').click();return;}
    else if(b.id==='nb-refresh'){await refreshRegistry();return;}
    else if(b.id==='nb-run'&&stages.membersPending())step=S.agent;   // re-read a failed/pending eligibility list before Run
    else return stages.on(event);
    render(d.step!==undefined||['nb-next','nb-back'].includes(b.id));
    // Review's link to an error a field holds: to that field, not the step's heading
    const f=d.errorField&&$(`#nb-form [data-field="${d.errorField}"]`);if(f){f.focus({preventScroll:true});f.scrollIntoView({block:'center'});}
  });
  // a benchmark chosen on the Benchmark step's grid (an agent or Module picked or let go on the Setup step's: stages.on);
  // the page stays where it is and the focus on its card
  root.addEventListener('nullius-pick',event=>{const k=event.detail.value;if(!event.target.closest('#nb-bench-grid'))return stages.on(event);toRunner(C.runnerFor(r(),k),k);inPlace(()=>render());event.target.focus({preventScroll:true});});
  root.addEventListener('input',event=>{
    const el=event.target,d=el.dataset,rec=r();
    if(el.id==='nb-recipe-title'){updateSavePreview();return;}
    if(stages.on(event))return;
    if(d.field){const p=d.field.startsWith('param:')?C.parameters().find(p=>p.key===d.field.slice(6)):null;
      const typed=el.type==='number'?(el.value===''?'':Number(el.value)):el.value,value=d.field==='limit'?atMost(el,typed):typed;
      if(p)rec.params[p.key]=p.type==='optional-boolean'?(value==='__default__'?null:value==='true'):value;
      else if(d.field==='timeoutMultiplier'){rec.timeoutMultiplier=value;rec.agentMinutes='';}
      else if(d.field.startsWith('adapterPath:')){const id=d.field.slice(12);if(String(value).trim())rec.adapterPaths[id]=String(value).trim();else delete rec.adapterPaths[id];}
      else if(!d.providerModel&&['model','userModel','evalModel'].includes(d.field)&&/^(openrouter|openai)\//.test(String(value))){C.setChoice(rec,C.providerOf(rec,value));rec[d.field]=C.bareModel(value);
        renderForm();refreshPlan();const f=root.querySelector(`[data-field="${d.field}"]`);if(f){f.focus();f.setSelectionRange(f.value.length,f.value.length);}return;}   // the provider the prefix named, and whether it is set
      else if(d.field==='provider'){C.setChoice(rec,value);renderForm();refreshPlan();return;}
      else if(d.field==='judge_provider'||d.field==='simulator_provider'){C.setRoleChoice(rec,d.field.split('_')[0],value);renderForm();refreshPlan();return;}   // its models, levels and Served by follow it   // whether it is set in Settings, and the names a runner's models are sent as, follow the provider
      else rec[d.field]=value;
      if(el.list?.id==='nb-paths')completeDirectory(el.value);
    }else if(d.minutes){C.setPhaseMinutes(rec,d.minutes,el.value===''?'':Number(el.value));const row=el.closest('tr');if(row){const m=row.querySelector('.nb-mono');const t=C.effectiveTimeouts(rec);const p=t&&t.phases.find(x=>x.key===d.minutes);if(m&&p)m.textContent='×'+p.multiplier;}refreshPlan();return;}
    else if(d.customAgent!==undefined){rec.customAgents[Number(d.customAgent)]=el.value;refreshPlan();return;}
    else if(d.harborRepo!==undefined){const h=rec.harbor;h.repo=el.value;h.commit='';h.revision='';applyScan();}
    else if(d.harborCommit!==undefined){rec.harbor.commit=rec.harbor.revision=el.value.trim();applyScan();}
    else if(d.harborVersion!==undefined){rec.harbor.version=el.value.trim();applyScan();}
    else if(d.custom){const [i,k]=d.custom.split(':');rec.custom[i][k]=el.value;}
    else return;
    refreshPlan();
  });
  root.addEventListener('focusout',event=>stages.on(event));
  root.addEventListener('nb-pick',event=>stages.on(event));
  root.addEventListener('change',async event=>{
    const el=event.target,d=el.dataset;
    if(d.custom?.endsWith(':type'))keepFocus($('#nb-parameters'),()=>{$('#nb-parameters').innerHTML=customRows(!['common','extra'].includes(tab)?tab:'');});
    else if(d.stdVersion!==undefined){   // keep the grid's filters while refreshing the version's origin and settings
      C.setStandardBenchmark(r(),el.value);inPlace(()=>render());}
    else if(d.stdTasksetSelect!==undefined){C.setTaskSet(r(),d.stdTasksetSelect,el.value);renderForm();refreshPlan();}
    // a release or a ref picked, a commit typed: an explicit choice, so its agents are asked for (built here the first time)
    else if(d.harborVersion!==undefined){r().harbor.version=el.value.trim();applyScan();renderForm();refreshPlan();askScan(true);}
    else if(d.harborRef!==undefined){const h=r().harbor,got=harbor.refs[C.harborRepoUrl(h.repo)]||{},x=((h.revisionKind==='tag'?got.tags:got.branches)||[]).find(y=>y.name===el.value);h.revision=el.value;h.commit=x?x.commit:'';applyScan();renderForm();refreshPlan();askScan(true);}
    else if(d.harborCommit!==undefined){const h=r().harbor;h.commit=h.revision=el.value.trim();applyScan();renderForm();refreshPlan();if(C.harborPin(r()))askScan(true);}
    else if(d.harborRepo!==undefined){renderForm();refreshPlan();loadRefs(C.harborRepoUrl(r().harbor.repo));}
    else if(d.harborChoice!==undefined){const rec=r(),v=el.value;if(v==='path')rec.harborDev='';else if(v==='dev')rec.harborDev=rec.harborDev||'~/harbor-dev/.venv/bin/harbor';renderForm();refreshPlan();if(v==='dev')root.querySelector('[data-field="harborDev"]')?.select();}
    else if(el.id==='nb-import-file'){
      const file=el.files[0];if(!file)return;
      try{if(file.size>100000)throw Error('Recipe file is too large.');recipe=C.fromJSON(await file.text(), loadNotes);savedId='';step=REVIEW;dropStartOverAsk();render(true);status('Imported “'+(recipe.title||recipe.name)+'”. Check it, then Run.');}catch(error){status('Could not import recipe: '+error.message);}el.value='';
    }
    else stages.on(event);
  });
  { const dl=document.getElementById('nb-models'); if(dl){const seen=new Set(); for(const o of [...dl.options]){const v=C.bareModel(o.value); if(!v||seen.has(v)){o.remove();continue;} seen.add(v); o.value=v;}} }
  render();
  try { if (sessionStorage.getItem(settingsBack)) { sessionStorage.removeItem(settingsBack); const link = document.querySelector('#side a[href="/settings"]'); (link && !link.closest('[inert]') ? link : document.getElementById('rail-open'))?.focus(); } } catch {}
  status(opened||'');
  (async()=>{if(schema.local)try{const {refused,taken}=await store.move(),n=(k,w)=>k+' old recipe'+(k>1?'s':'')+w;const say=[refused&&n(refused,' could not be moved.'),taken&&n(taken,' not moved: '+(taken>1?'their names are':'its name is')+' already saved.')].filter(Boolean);if(say.length)status(say.join(' '));}catch(e){status('Recipes saved in this browser were not moved to Nullius: '+e.message+'. Trying again next time.');}loadSaved();})();
})();
