// The Playground's form (templates/playground/playground.html) and its Run. Another benchmark chosen opens its tasks. A
// pick card chooses the verifier or the environment: the fields that go with it are shown and sent, the others hidden
// and not sent; the working directory goes with an own image, an image or a Dockerfile with its own FROM
// (store.own_image). A data folder's row is added or removed, its path completed on the application host
// (directories.js). Away from the application host (data-pg-readonly) every field stays disabled. Landing on the form
// (#pg-form, after a save, a refusal or a card's click), its first field has the focus.
// Run: the run builder's stages (recipe/stages.js), drawn in their slots, on a recipe the core makes (command-builder-core.js)
// whose units are the ticked tasks, and a new task being written, by its name until it is saved. Its press saves the
// task being edited first when it changed (the save's JSON answer), else asks the benchmark's tasks now; when the page
// no longer shows them, the page is loaded again and Run goes on there, so what runs is what the page shows. Then it
// waits for the compile and the machines, and the stages' own Run goes on.
// A draft per benchmark, the core's (packDraft), keeps the choices, the ticks by task name and the form's unsaved text;
// never the builder's. One window global under Node only: the parts with logic, for the tests.
(function (global, glue) {
  if (typeof module === 'object' && module.exports) module.exports = glue();
  else glue().page();
})(typeof globalThis !== 'undefined' ? globalThis : this, () => {
  'use strict';
  const DRAFT = 'nullius.playground-draft.v1:', GOING = 'nullius.playground-run';
  // the ticks shown: each task's as kept, by its name; a task none was kept for (a new one) ticked, a kept name gone dropped
  const ticksOf = (tasks, kept = {}) => Object.fromEntries(tasks.map(t => [t.name, (kept || {})[t.name] !== false]));
  // what units holds: the ticked tasks' ids, in the list's order
  const idsOf = (tasks, ticks) => tasks.filter(t => ticks[t.name] !== false).map(t => t.id);
  // a form a draft keeps, as the page writes it: the name of the task it edits and its fields, [name, value] each
  const formOf = f => f && typeof f.was === 'string' && Array.isArray(f.fields)
    && f.fields.every(x => Array.isArray(x) && x.length === 2 && x.every(v => typeof v === 'string')) ? f : null;
  // a benchmark's draft, packed and read by the core: the recipe (none on a page without the stages), and the page's own
  const pack = (C, recipe, page) => C.packDraft({recipe, step: C.STEP.review, tab: '', saved: '', page});
  const unpack = (C, text) => { const d = text ? C.unpackDraft(text, {}, []) : null; return d ? {recipe: d.recipe, page: d.page || {}} : {recipe: null, page: {}}; };

  function page() {
    const $ = s => document.querySelector(s);
    const form = $('#pg-form'), readonly = form.hasAttribute('data-pg-readonly');
    const el = $('#pg-schema'), schema = el ? JSON.parse(el.textContent) : null;
    const C = window.NulliusRecipe(schema || {});
    const store = (() => { try { return localStorage; } catch { return null; } })();
    const read = k => { try { return store.getItem(DRAFT + k); } catch { return null; } };
    const field = name => form.elements.namedItem(name);
    const key = schema ? schema.playground.key : field('new') ? '' : (field('benchmark') || {}).value || '';
    const kept = unpack(C, read(key));
    let tasks = schema ? schema.playground.tasks : [], ticks = ticksOf(tasks, kept.page.ticks), recipe = kept.recipe;
    // a kept form of a task gone since is forgotten
    let formDraft = formOf(kept.page.form), unsaved = form.hasAttribute('data-pg-unsaved');
    if (schema && formDraft && formDraft.was && !tasks.some(t => t.name === formDraft.was)) formDraft = null;
    const write = () => { try { store.setItem(DRAFT + key, pack(C, recipe, {ticks, ...(formDraft ? {form: formDraft} : {})})); } catch {} };

    // the benchmark's own page, at the task its draft was editing
    const bench = $('#pg-benchmark');
    bench?.addEventListener('change', () => {
      const other = formOf(unpack(C, read(bench.value)).page.form);
      location.href = '/playground?benchmark=' + encodeURIComponent(bench.value) + (other && other.was ? '&task=' + encodeURIComponent(other.was) : '') + (other ? '#pg-form' : '');
    });
    const value = name => document.querySelector(`[data-pg-choice="${name}"] > input`).value;
    const dockerfile = document.getElementById('pg-dockerfile');
    const own = () => value('software') === 'image' || (value('software') === 'dockerfile' && /^\s*FROM\s/im.test(dockerfile.value));
    const sync = () => form.querySelectorAll('[data-pg-when]').forEach(el => {
      const [name, wanted] = el.dataset.pgWhen.split(' ');
      const on = name === 'own' ? own() : value(name) === wanted;
      el.hidden = !on;
      el.querySelectorAll('input, textarea').forEach(field => { field.disabled = !on || readonly; });
    });
    document.querySelectorAll('[data-pg-choice]').forEach(group => {
      NulliusTable.picks(group);
      group.addEventListener('nullius-pick', e => { group.querySelector('input').value = e.detail.value; sync(); keepForm(); });
    });
    dockerfile.addEventListener('input', sync);
    const rows = document.getElementById('pg-data');
    const add = document.getElementById('pg-data-add');
    const newRow = () => { const row = document.getElementById('pg-data-row').content.firstElementChild.cloneNode(true); rows.append(row); return row; };
    add?.addEventListener('click', () => { newRow().querySelector('input').focus(); keepForm(); });
    rows.addEventListener('click', e => {
      const remove = e.target.closest('[data-pg-remove]');
      if (!remove) return;
      const row = remove.closest('[data-pg-row]');
      const next = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      (next ? next.querySelector('input') : add)?.focus();          // the keyboard stays in the rows
      keepForm();
    });
    rows.addEventListener('input', e => { if (e.target.list) nulliusDirectories(e.target); });
    // after the browser's own move to the fragment, which leaves the focus on the body
    if (location.hash === '#' + form.id && !readonly) addEventListener('load', () => setTimeout(() =>
      form.querySelector('textarea:not(:disabled), input:not([type=hidden]):not(:disabled)')?.focus({preventScroll: true})));

    // The form's text as typed, kept in the draft while it differs from what the page was loaded with (or a refusal
    // left it unsaved), and put back on a page of the same task; forgotten once saved or typed back. One form a
    // benchmark: another task's page leaves it be until its own form is changed.
    const was = () => (field('was') || {}).value || '';
    const fields = () => [...new FormData(form)].filter(([n]) => n !== 'csrf').map(([n, v]) => [n, String(v)]);
    let clean = JSON.stringify(fields());
    const dirty = () => !readonly && (unsaved || JSON.stringify(fields()) !== clean);
    const mine = () => formDraft && formDraft.was === was();
    function keepForm() { if (dirty()) formDraft = {was: was(), fields: fields()}; else if (mine()) formDraft = null; write(); }
    function restore(saved) {
      const of = n => saved.filter(([k]) => k === n).map(([, v]) => v), names = of('data_name'), paths = of('data_path');
      if (JSON.stringify([names, paths]) !== JSON.stringify([fields().filter(([k]) => k === 'data_name').map(([, v]) => v), fields().filter(([k]) => k === 'data_path').map(([, v]) => v)])) {
        rows.querySelectorAll('[data-pg-row]').forEach(row => row.remove());
        names.forEach((n, i) => { const row = newRow(); row.querySelector('[name=data_name]').value = n; row.querySelector('[name=data_path]').value = paths[i] || ''; });
      }
      for (const name of ['verifier', 'software']) { const v = of(name)[0]; if (v !== undefined && v !== value(name)) document.querySelector(`[data-pg-choice="${name}"] [data-pick="${CSS.escape(v)}"]`)?.click(); }
      for (const [n, v] of saved) if (!['benchmark', 'new', 'was', 'verifier', 'software', 'data_name', 'data_path'].includes(n) && field(n) && 'value' in field(n)) field(n).value = v;
      sync();
    }
    if (!readonly && !unsaved && mine()) restore(formDraft.fields);
    if (!readonly) keepForm();
    let formChanged = () => {};                     // the stages' units follow a new task's name
    for (const type of ['input', 'change']) document.addEventListener(type, e => { if (e.target.form === form && e.target !== bench) { keepForm(); formChanged(); } });
    form.addEventListener('submit', () => { if (mine()) { formDraft = null; write(); } });   // a refusal's page keeps it again

    if (!schema) return;
    // The stages: the recipe of the draft, else a new one of this benchmark, named after it; its units the ticked tasks
    const S = C.STEP, mount = $('#pg-stages'), slot = name => mount.querySelector(`[data-pg-slot="${name}"]`);
    recipe = recipe && C.benchKey(recipe) === key ? recipe : Object.assign(C.createStandard(key), {name: key});
    const boxes = () => [...document.querySelectorAll('#pg-tasks [data-check]')];
    boxes().forEach(b => { b.checked = ticks[b.value] !== false; });
    // a new task being written is ticked, as every task starts: its name stands for its id until Run saves it
    const standIn = () => { const n = field('name'); return !was() && dirty() && n && /^[a-z][a-z0-9-]*$/.test(n.value) ? n.value : ''; };
    const setUnits = () => { recipe.units = {[key]: [...idsOf(tasks, ticks), ...(standIn() ? [standIn()] : [])]}; C.keepUnits(recipe); };
    let stood = standIn();
    formChanged = () => { if (standIn() !== stood) { stood = standIn(); setUnits(); plan(); } };
    let running = false, leaving = false, waiting = [];
    const stages = window.NulliusStages({root: mount, schema, C, r: () => recipe, shown: () => true, request: nulliusFetch,
      changed: what => ({form: draw, plan, page: () => { draw(); plan(); }, place: () => window.NulliusParts.inPlace(mount, () => { draw(); plan(); }), draft: write})[what]()});
    // Every stage drawn again, each in its slot, but the one a field is being typed in: the recipe holds what it shows,
    // and a compile coming in while it is typed would take the keyboard's place
    function draw() {
      stages.keepWhere(recipe);
      const settings = stages.agent(recipe, 'settings'), on = document.activeElement;
      const typing = mount.contains(on) && on.matches('input:not([type=checkbox]):not([type=radio]), textarea');
      const fill = (name, html) => { const s = slot(name); if (!(typing && s.contains(on))) s.innerHTML = html; };
      window.NulliusParts.keepFocus(mount, () => {
        fill('agent', stages.agent(recipe, 'grid'));
        fill('settings', settings);
        fill('model', stages.model(recipe));
        fill('limits', stages.limits(recipe));
        fill('where', stages.where(recipe, 'body'));
        fill('review', stages.review(recipe, 'rows'));
        // no Review row for what this page does not choose (the runner), no Edit where there is nothing to edit
        slot('review').querySelectorAll(`[data-step="${S.runner}"]`).forEach(b => b.closest('.nb-reviewrow').remove());
        if (!bench) slot('review').querySelectorAll(`[data-step="${S.benchmark}"]`).forEach(b => b.remove());
        fill('run', stages.review(recipe, 'run'));
        stages.placeGrids();
      });
      mount.querySelector('[data-pg-of="settings"]').hidden = !settings;
      if (schema.local) stages.drawPrereq();
    }
    // The recipe checked again; once its compile is in, what waited for it goes on, and the prerequisites are asked, as
    // the builder's Review asks them: a recipe with an error asks no machine, and its answer empties the last one's rows
    // (Run asks them itself). A field's error is said in its disclosure, opened.
    function plan() {
      stages.refresh();
      write();
      mount.querySelectorAll('[data-field-error]').forEach(m => { const d = m.closest('details'); if (d) d.open = true; });
      if (stages.compiling()) return;
      waiting.splice(0).forEach(go => go());
      if (schema.local && !running) stages.checkPrereq();
    }
    const compiled = () => new Promise(go => { waiting.push(go); plan(); });
    // a step a Review row or an error names: its stage, its disclosure opened; the tasks or the benchmark above
    const AT = {[S.agent]: 'agent', [S.model]: 'model', [S.limits]: 'limits', [S.where]: 'where', [S.review]: 'review'};
    function reveal(step, name) {
      const named = name && mount.querySelector(`[data-field="${CSS.escape(name)}"]`);
      const at = named || (AT[step] ? slot(AT[step]) : step === S.dataset ? $('#pg-tasks-h') || $('#pg-task-h') : $('#pg-bench-h'));
      const d = at.closest('details');
      if (d) d.open = true;
      at.scrollIntoView({block: named ? 'center' : 'start'});       // a stage from its start
    }
    // The task being edited, saved by the form's own address answering JSON: the task saved ({name, id}), else null
    // and the refusal said, each line a toast
    async function saveTask() {
      if (!form.reportValidity()) return null;
      let res, j;
      try {
        res = await nulliusFetch(form.action, {method: 'POST', headers: {Accept: 'application/json', 'X-CSRF-Token': field('csrf').value}, body: new FormData(form)});
        j = await res.json();
      } catch (e) { j = {ok: false, lines: ['Not saved: ' + (res ? 'HTTP ' + res.status : e)]}; }
      if (!j.ok) { (j.lines || []).forEach(line => window.nulliusNotify?.(line, {error: true})); return null; }
      formDraft = null;          // the form's own, being changed: saved now
      return j.task;
    }
    // the benchmark's tasks now ({name, id} each), by the page's own address; null when it does not answer
    async function current() {
      try { return (await (await nulliusFetch('/playground?benchmark=' + encodeURIComponent(key), {headers: {Accept: 'application/json'}})).json()).tasks; }
      catch { return null; }
    }
    // the page loaded again at `to`, and Run going on there once it is drawn
    function again(to) { leaving = true; write(); try { sessionStorage.setItem(GOING, key); } catch {} location.replace(to); }
    async function run(event, resumed = false) {
      if (running) return;
      running = true;
      try {
        if (dirty()) {
          const saved = await saveTask();
          if (saved) again('/playground?benchmark=' + encodeURIComponent(key) + '&task=' + encodeURIComponent(saved.name));
          return;
        }
        const now = resumed ? null : await current();
        if (now && JSON.stringify(now) !== JSON.stringify(tasks)) { again(location.pathname + location.search); return; }
        setUnits();
        await compiled();
        if (schema.local) await stages.checkPrereq();
        const b = mount.querySelector('#nb-run');
        if (b && !b.disabled) await stages.on(event || {type: 'click', target: b});   // else the page says why: an error, or a machine short
      } finally { if (!leaving) running = false; }
    }
    document.addEventListener('change', e => {
      if (!e.target.closest('#pg-tasks') || !e.target.matches('[data-check], [data-check-all]')) return;
      ticks = {...ticks, ...Object.fromEntries(boxes().map(b => [b.value, b.checked]))};
      setUnits(); plan();
    });
    mount.addEventListener('click', event => {
      const b = event.target.closest('button');
      if (b && b.dataset.step !== undefined) reveal(Number(b.dataset.step), b.dataset.errorField);
      else if (b && b.id === 'nb-run') run(event);
      else stages.on(event);
    });
    for (const type of ['input', 'change', 'focusout', 'nullius-pick', 'nb-pick']) mount.addEventListener(type, event => stages.on(event));
    // Settings closed: the page again, to read what changed
    document.addEventListener('close', e => { if (e.target.id === 'settings-modal') { write(); location.replace(location.pathname + location.search); } }, true);
    let going = false;
    try { going = sessionStorage.getItem(GOING) === key; sessionStorage.removeItem(GOING); } catch {}
    setUnits();
    draw();
    plan();
    if (going) { slot('run').scrollIntoView({block: 'center'}); run(null, true); }
  }
  return {DRAFT, ticksOf, idsOf, formOf, pack, unpack, page};
});
