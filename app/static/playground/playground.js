// The Playground's frame (templates/playground/playground.html): the benchmark's tasks, a folder each, in a tree beside
// the editor of their files, and the Run of the ticked tasks. Another benchmark chosen in the head opens its tasks,
// New benchmark a key of its own; with no tasks yet, the examples are drafts in a closed folder.
// The tree: a task's folder holds what store.LAYOUT lists and data/. New task, New file, Upload (into data/) and
// Delete act on what is selected. A saved file's text is read when it is opened (/playground/file); a binary or large
// one shows its size. Beside the editor, the selected task's Title, Verifier and Environment write its task.json, its
// verifier file and its Dockerfile. Save sends the tasks changed, whole, in one request; a refusal's lines are said
// under the task or the file each is about. Away from the application host nothing writes.
// Save updates the files in place. Run setup adds task checkboxes and the builder's stages alongside the editor.
// Only a reviewed, saved selection goes to Run. Its ids are checked again before starting.
// A draft per benchmark, the core's (packDraft), keeps the choices, the ticks by task name, the folded folders and the
// tasks changed; never the builder's. One window global under Node only: the parts with logic, for the tests.
(function (global, glue) {
  if (typeof module === 'object' && module.exports) module.exports = glue();
  else glue().page();
})(typeof globalThis !== 'undefined' ? globalThis : this, () => {
  'use strict';
  const DRAFT = 'nullius.playground-draft.v2:', KEPT = 1024 * 1024;
  // the ticks shown: each task's as kept, by its name; a task none was kept for (a new one) ticked, a kept name gone dropped
  const ticksOf = (tasks, kept = {}) => Object.fromEntries(tasks.map(t => [t.name, (kept || {})[t.name] !== false]));
  // what units holds: the ticked tasks' ids, in the list's order
  const idsOf = (tasks, ticks) => tasks.filter(t => ticks[t.name] !== false).map(t => t.id);
  // a benchmark's draft, packed and read by the core: the recipe (none on a page without the stages), and the page's own
  const pack = (C, recipe, page) => C.packDraft({recipe, step: C.STEP.review, tab: '', saved: '', page});
  const unpack = (C, text) => { const d = text ? C.unpackDraft(text, {}, []) : null; return d ? {recipe: d.recipe, page: d.page || {}} : {recipe: null, page: {}}; };
  // task.json as the example writes it: {"title": "T", "image": "...", "workdir": "/w"}, its fields in that order and
  // any other after; none, no file
  const FIELDS = ['title', 'image', 'workdir'];
  const taskJson = o => { const keys = [...FIELDS.filter(k => k in o), ...Object.keys(o).filter(k => !FIELDS.includes(k))];
    return keys.length ? '{' + keys.map(k => JSON.stringify(k) + ': ' + JSON.stringify(o[k])).join(', ') + '}\n' : null; };
  // what a refusal's line is about: [task, path in it, '' the task itself], or null for the benchmark's own
  const about = (line, names) => { const m = /^([a-z][a-z0-9-]*)(?:\/([^:]+))?: /.exec(line); return m && names.includes(m[1]) ? [m[1], m[2] || ''] : null; };
  // a folder's files in the tree's order: store.LAYOUT's, then the others by name
  const ordered = (paths, layout) => [...paths].sort((a, b) => ((layout.indexOf(a) + 1 || 99) - (layout.indexOf(b) + 1 || 99)) || a.localeCompare(b));
  // the tasks changed as the draft keeps them: a file by its text, or by its path while saved and unchanged. A change
  // it cannot hold, an upload not text or text past KEPT, is lost on a reload (unkept): a saved file's own comes back
  // (kept by its path), a file never saved goes
  function draftOf(tasks, dirty) {
    const tree = {}; let held = 0, unkept = false;
    for (const t of tasks) {
      if (!dirty(t)) continue;
      const files = {};
      for (const [p, f] of Object.entries(t.files)) {
        if (!f.edited) files[p] = {keep: 1};
        else if (typeof f.text === 'string' && (held += f.text.length) <= KEPT) files[p] = {text: f.text};
        else { unkept = true; if (f.saved) files[p] = {keep: 1}; }
      }
      tree[t.name] = {saved: t.saved, files};
      if (!t.saved) tree[t.name].example = !!t.example;
    }
    return {tree, unkept};
  }
  // Keep the example-only Save, but don't add untouched samples alongside a person's own task.
  function toSave(tasks, example) {
    if (tasks.every(t => t.example)) return tasks;
    return tasks.filter(t => {
      const original = example[t.name];
      return !t.example || !original || Object.keys(original).length !== Object.keys(t.files).length
        || Object.entries(original).some(([p, text]) => t.files[p]?.text !== text);
    });
  }
  const FILE_ICON = {'instruction.md': '#i-text-lines', 'task.json': '#i-braces', 'answer.txt': '#i-equals', 'verify.sh': '#i-command',
    'rubric.md': '#i-gavel', 'Dockerfile': '#i-cube'};

  function page() {
    const $ = s => document.querySelector(s);
    const P = JSON.parse($('#pg-page').textContent), el = $('#pg-schema'), schema = el ? JSON.parse(el.textContent) : {};
    const {esc, button} = window.NulliusParts;
    let C = window.NulliusRecipe(schema);
    const local = P.local, VER = P.files;
    const store = (() => { try { return localStorage; } catch { return null; } })();
    const key = () => P.new ? ($('#pg-key')?.value.trim() || '') : P.key;
    const read = k => { try { return store.getItem(DRAFT + k); } catch { return null; } };
    const kept = unpack(C, read(P.key));

    // ---- the tasks: {name, id, saved, gone: the saved paths removed, files: {path: {bytes, saved, text, was, edited,
    // upload, binary}}}, the saved ones with the draft's changes over them; none saved, the draft's or the example's
    const tasks = new Map(), size = text => new Blob([text]).size;
    const made = (name, id = '') => { const t = {name, id, saved: !!id, gone: new Set(), files: {}}; tasks.set(name, t); return t; };
    for (const t of P.tasks) made(t.name, t.id).files = Object.fromEntries(t.files.map(f => [f.path, {bytes: f.bytes, saved: true}]));
    for (const [name, d] of Object.entries(kept.page.tree || {})) {
      const t = tasks.get(name);
      if (!t === !!d.saved) continue;                       // a saved task deleted since, or a new one saved since
      const files = {};
      for (const [p, f] of Object.entries(d.files || {}))
        if (f.keep) { if (t?.files[p]) files[p] = t.files[p]; }
        else files[p] = {bytes: size(f.text), text: f.text, edited: true};
      if (t) t.gone = new Set(Object.keys(t.files).filter(p => !(p in files)));
      const restored = t || made(name);
      restored.files = files;
      restored.example = !t && (d.example ?? Object.hasOwn(P.example, name));
    }
    if (!tasks.size && local) for (const [name, files] of Object.entries(P.example)) {
      const t = made(name);
      t.example = true;
      t.files = Object.fromEntries(Object.entries(files).map(([p, text]) => [p, {bytes: size(text), text, edited: true}]));
    }
    const names = () => [...tasks.keys()];
    const dirty = t => !t.saved || t.gone.size > 0 || Object.values(t.files).some(f => f.edited || f.upload);
    let ticks = ticksOf(names().map(name => ({name})), kept.page.ticks), recipe = kept.recipe, lines = [];
    let busy = false, setupOpen = false;
    const pending = () => [...tasks.values()].some(dirty);
    const setup = $('#pg-setup'), saveButton = $('#pg-save');
    function actions() {
      if (!local) return;
      const edited = pending();
      saveButton.disabled = busy || !edited;
      setup.disabled = busy || !tasks.size;
      setup.lastElementChild.textContent = edited && !setupOpen ? 'Save & set up run' : 'Run setup';
      setup.setAttribute('aria-expanded', String(setupOpen));
    }
    // The examples folder is only a group in the tree. A real task can itself be named examples.
    const examples = '/examples', first = names().find(n => !tasks.get(n).example);
    let sel = first ? [first, 'instruction.md'] : null, opened = [], shown = null, asking = null;
    const folded = new Set(kept.page.folded || names().filter(n => n !== first));
    // Older drafts kept only the individual folders, with the first example open.
    for (const t of tasks.values()) if (t.example && !kept.page.tree?.[t.name]?.example) {
      folded.add(examples);
      folded.add(t.name);
    }

    // The draft: the recipe, the ticks, the folded folders and the tasks changed (draftOf); what it cannot keep, said
    function write() {
      const {tree, unkept} = draftOf(tasks.values(), dirty);
      $('#pg-kept').textContent = unkept && local ? 'Save to keep the uploaded files: a reload forgets them.' : '';
      if (local) try { store.setItem(DRAFT + P.key, pack(C, recipe, {ticks, tree, folded: [...folded]})); } catch {}
    }

    // ---- the tree, drawn whole from the tasks; a refusal's line under what it is about
    const box = $('#pg-files-tree'), search = $('#pg-search');
    search.addEventListener('input', drawTree);
    const clearSearch = () => { if (search.value) { search.value = ''; drawTree(); } };
    const icon = href => `<svg class="ic" aria-hidden="true"><use href="${href}"/></svg>`;
    const said = (task, path) => lines.filter(l => { const a = about(l, names()); return a && a[0] === task && a[1] === path; })
      .map(l => `<p class="bad small pg-line">${esc(l.slice(l.indexOf(': ') + 2))}</p>`).join('');
    const isOn = (task, path) => !!sel && sel[0] === task && sel[1] === path;
    const unsaved = '<span class="muted" title="Not saved">•</span>';      // on a task not saved, or a saved task's file changed
    const item = (task, path, label, href, extra = '', more = '') => `<button type="button" class="tree-item${isOn(task, path) ? ' on' : ''}"`
      + ` data-task="${esc(task)}" data-path="${esc(path)}"${isOn(task, path) ? ' aria-current="true"' : ''}${more}>${icon(href)}<span class="lbl mono">${esc(label)}</span>${extra}</button>`;
    // The group and real folders share the same caret, keyboard controls and disclosure.
    function branch(id, label, task, dir, children, tick = '', extra = '') {
      const open = !folded.has(id);
      return `<div class="nav-tree${open ? '' : ' folded'}" data-fold="${esc(id)}"><div class="nav-row">`
        + `<button type="button" class="tree-caret" aria-expanded="${open}" aria-label="${open ? 'Fold' : 'Unfold'} ${esc(label)}">${icon('#i-chev')}</button>${tick}`
        + item(task, dir, label, open ? '#i-folder-open' : '#i-folder', extra, ` aria-expanded="${open}"`) + '</div>' + said(task, dir)
        + `<div class="tree-kids"${open ? '' : ' hidden'}>${children}</div></div>`;
    }
    function folder(task, dir, label, tick = '', extra = '') {
      const t = tasks.get(task), id = dir ? task + '/' + dir : task, at = dir ? dir + '/' : '';
      const here = Object.keys(t.files).filter(p => p.startsWith(at)).map(p => p.slice(at.length));
      const dirs = [...new Set(here.filter(p => p.includes('/')).map(p => p.split('/')[0]))].sort();
      const files = ordered(here.filter(p => !p.includes('/')), dir ? [] : P.layout);
      const children = dirs.map(d => folder(task, at + d, d)).join('')
        + files.map(f => { const p = at + f, x = t.files[p];
          return item(task, p, f, !dir && FILE_ICON[f] || '#i-file', t.saved && (x.edited || x.upload) ? unsaved : '') + said(task, p); }).join('');
      return branch(id, label, task, dir, children, tick, extra);
    }
    function drawTree() {
      // the keyboard's place kept: a tick by its task, a row by its task and path, a caret by its folder
      const on = document.activeElement, at = box.contains(on) ? on : null;
      const again = !at ? '' : at.matches('[data-check]') ? `[data-check][value="${CSS.escape(at.value)}"]`
        : at.matches('.tree-item') ? `.tree-item[data-task="${CSS.escape(at.dataset.task)}"][data-path="${CSS.escape(at.dataset.path)}"]`
        : at.matches('.tree-caret') ? `[data-fold="${CSS.escape(at.closest('[data-fold]').dataset.fold)}"] > .nav-row > .tree-caret` : '';
      let mine = '', samples = '';
      const query = search.value.trim();
      for (const name of names()) {
        const t = tasks.get(name), stuck = P.blocked[name];
        if (query) {
          for (const p of ordered(Object.keys(t.files), P.layout)) {
            const path = name + '/' + p;
            if (NulliusTable.matches(path, query)) mine += item(name, p, path, FILE_ICON[p] || '#i-file');
          }
          continue;
        }
        const tick = setupOpen ? `<input type="checkbox" class="pg-tick" data-check value="${esc(name)}" aria-label="Run ${esc(name)}"${ticks[name] !== false ? ' checked' : ''}>` : '';
        const extra = (dirty(t) ? unsaved : '') + (stuck ? `<svg class="ic bad" role="img" aria-label="${esc(stuck)}"><title>${esc(stuck)}</title><use href="#i-alert-circle"/></svg>` : '');
        const row = folder(name, '', name, tick, extra);
        if (t.example) samples += row;
        else mine += row;
      }
      box.innerHTML = mine + (samples ? branch(examples, 'examples', '', '', samples) : '');
      if (query && !mine) box.innerHTML = '<span class="muted">No matching files</span>';
      if (again) box.querySelector(again)?.focus();
      $('#pg-lines').textContent = lines.filter(l => !about(l, names())).join(' ');
      selection();
    }
    function selection() {
      if (!local) return;
      for (const action of ['file', 'upload', 'remove'])
        $(`[data-pg-act="${action}"]`).disabled = !sel || (action === 'remove' && !sel[1]);
      const d = $('#pg-delete');
      d.hidden = !sel;
      if (!sel || d.querySelector('[name=was]').value !== sel[0]) d.open = false;
      if (sel) { d.querySelector('[name=was]').value = sel[0]; d.querySelector('[data-pg-was]').textContent = sel[0]; }
    }
    const taskOf = () => sel && tasks.get(sel[0]);
    // the folder new files and uploads go into: the selected one, else the selected file's
    const dirOf = () => !sel ? null : taskOf().files[sel[1]] ? sel[1].split('/').slice(0, -1).join('/') : sel[1];

    // ---- the editor: a tab a file opened, the shown one's text, or its size
    const editor = $('#pg-editor'), tabs = $('#pg-open');
    async function load(t, p) {
      const f = t.files[p];
      if (!f || typeof f.text === 'string' || f.binary || !f.saved || f.bytes > P.shown_bytes) return;
      try {
        const j = await (await nulliusFetch('/playground/file?' + new URLSearchParams({benchmark: P.key, task: t.name, path: p}))).json();
        if (typeof j.text === 'string') f.text = f.was = j.text; else f.binary = true;
      } catch { f.binary = true; }
    }
    async function open(task, path) {
      const t = tasks.get(task);
      if (!t?.files[path]) return;
      await load(t, path);
      if (!isOn(task, path) || !t.files[path]) return;
      shown = opened.find(([a, b]) => a === task && b === path);
      if (!shown) { shown = [task, path]; opened.push(shown); }
      drawEditor();
      if (tabs.scrollWidth > tabs.clientWidth)
        tabs.querySelector('[aria-pressed=true]')?.parentElement.scrollIntoView({block: 'nearest', inline: 'nearest'});
    }
    function drawEditor() {
      opened = opened.filter(([a, b]) => tasks.get(a)?.files[b]);
      if (!opened.includes(shown)) shown = opened.at(-1);
      const f = shown && tasks.get(shown[0]).files[shown[1]], text = !!f && typeof f.text === 'string';
      const labels = opened.map(([, p]) => p.split('/').pop());
      tabs.innerHTML = opened.map((file, i) => {
        const [a, b] = file, path = esc(a + '/' + b), name = labels[i];
        const label = labels.indexOf(name) === labels.lastIndexOf(name) ? esc(name) : path;
        return `<span class="pg-tab" data-index="${i}">`
          + `<button type="button" class="tree-item" aria-pressed="${file === shown}" title="${path}" aria-label="${path}">`
          + `<span class="lbl mono">${label}</span></button>`
          + `<button type="button" class="icon-btn" data-close aria-label="Close ${path}" title="Close">${icon('#i-x')}</button></span>`;
      }).join('');
      tabs.hidden = !opened.length;
      $('#pg-empty').hidden = !!f;
      editor.hidden = !text;
      const value = text ? f.text : '';
      if (editor.value !== value) editor.value = value;
      editor.disabled = !text;
      editor.setAttribute('aria-label', shown ? shown.join('/') : 'File');
      $('#pg-binary').hidden = !f || text;
      $('#pg-binary').textContent = f && !text ? `${shown.join('/')}: ${f.bytes} byte${f.bytes === 1 ? '' : 's'}` : '';
      drawTask();
    }
    // a file's text set, or a file made; changed while it differs from what was saved
    const put = (t, p, text) => {
      const f = t.files[p] || (t.files[p] = {});
      Object.assign(f, {text, bytes: size(text), upload: null, binary: false, edited: !f.saved || text !== f.was});
      t.gone.delete(p);
    };
    // a file or a folder removed, with what it holds
    const remove = (t, p) => { for (const q of Object.keys(t.files)) if (q === p || q.startsWith(p + '/')) { if (t.files[q].saved) t.gone.add(q); delete t.files[q]; } };

    // ---- the selected task's row: Title and the image in task.json, Verifier and Environment its files
    const field = id => document.getElementById(id);
    const meta = t => { const f = t.files['task.json'];
      if (!f) return {};
      try { const o = JSON.parse(f.text); return o && typeof o === 'object' && !Array.isArray(o) ? o : null; } catch { return null; } };
    const setMeta = (t, k, v) => { const o = meta(t); if (!o) return;
      if (v) o[k] = v; else delete o[k];
      const text = taskJson(o);
      if (text === null) remove(t, 'task.json'); else put(t, 'task.json', text); };
    const verifierOf = t => Object.keys(VER).find(k => t.files[VER[k]]) || 'none';
    const softwareOf = t => t.files.Dockerfile ? 'dockerfile' : t.image || (meta(t) || {}).image ? 'image' : 'base';
    const ownImage = t => softwareOf(t) === 'image' || /^\s*FROM\s/im.test(t.files.Dockerfile?.text || '');
    // a select's value set from the page: its menu (controls.js) redrawn by the attribute, no change said
    const show = (select, value) => { select.value = value; [...select.options].forEach(o => o.toggleAttribute('selected', o.value === value)); };
    async function drawTask() {
      const t = taskOf(), row = field('pg-task');
      row.hidden = !t;
      if (!t) return;
      $('#pg-name').textContent = t.name;
      await load(t, 'task.json');
      await load(t, 'Dockerfile');
      if (t !== taskOf()) return;
      const o = meta(t), on = document.activeElement, bad = !o;
      for (const [id, k] of [['pg-title', 'title'], ['pg-image', 'image'], ['pg-workdir', 'workdir']]) {
        if (on !== field(id)) field(id).value = (o || {})[k] || '';
        field(id).disabled = !local || bad;
        field(id).title = bad ? 'task.json is not a JSON object: fix it in the editor.' : '';
      }
      show(field('pg-verifier'), verifierOf(t));
      show(field('pg-software'), softwareOf(t));
      row.querySelector('[data-pg-when="image"]').hidden = softwareOf(t) !== 'image';
      row.querySelector('[data-pg-when="own"]').hidden = !ownImage(t);
    }
    // what removes a file with text asks first, in place; an empty one goes at once
    function ask(where, text, yes, go) {
      unask();
      if (!text) { go(); return; }
      const p = $(where);
      asking = go;
      p.innerHTML = `<span>${esc(text)}</span> <button type="button" class="btn danger sm" data-pg-yes>${esc(yes)}</button> <button type="button" class="btn ghost sm" data-pg-no>Keep it</button>`;
      p.hidden = false;
      p.querySelector('[data-pg-no]').focus();
    }
    function unask() { asking = null; for (const p of ['#pg-ask', '#pg-switch']) { $(p).hidden = true; $(p).innerHTML = ''; } }
    document.addEventListener('click', e => {
      if (e.target.closest('[data-pg-yes]')) { const go = asking; unask(); go?.(); }
      else if (e.target.closest('[data-pg-no]')) { unask(); drawTask(); }
    });
    const hasText = (t, p) => !!t.files[p] && t.files[p].bytes > 0;
    // a choice of the row: its files made and opened, or removed after a yes
    function choose(id, value) {
      const t = taskOf(), dockerfile = !!t.files.Dockerfile;
      if (id === 'pg-verifier') {
        const was = verifierOf(t);
        if (value === was) return;
        ask('#pg-switch', was !== 'none' && hasText(t, VER[was]) ? `Remove ${VER[was]}?` : '', 'Yes, remove', () => {
          if (was !== 'none') remove(t, VER[was]);
          if (value !== 'none') { put(t, VER[value], ''); sel = [t.name, VER[value]]; open(t.name, VER[value]); }
          changed();
        });
        return;
      }
      ask('#pg-switch', value !== 'dockerfile' && hasText(t, 'Dockerfile') ? 'Remove Dockerfile?' : '', 'Yes, remove', () => {
        if (value !== 'dockerfile') remove(t, 'Dockerfile');
        t.image = value === 'image';                           // its own image chosen, before one is named
        if (value !== 'image') setMeta(t, 'image', '');
        if (value === 'base') setMeta(t, 'workdir', '');
        if (value === 'dockerfile' && !dockerfile) { put(t, 'Dockerfile', ''); sel = [t.name, 'Dockerfile']; open(t.name, 'Dockerfile'); }
        changed();
        if (value === 'image') field('pg-image').focus();
      });
    }
    for (const id of ['pg-verifier', 'pg-software']) field(id).addEventListener('change', e => { if (local && taskOf()) choose(id, e.target.value); });
    for (const [id, k] of [['pg-title', 'title'], ['pg-image', 'image'], ['pg-workdir', 'workdir']])
      field(id).addEventListener('input', () => { if (local && taskOf()) { setMeta(taskOf(), k, field(id).value.trim()); changed(); } });
    editor.addEventListener('input', () => { if (local && shown) { put(tasks.get(shown[0]), shown[1], editor.value); changed(); } });

    // ---- what changed: the tree drawn again, the editor and the task's row, the draft kept, the run told
    function changed() {
      lines = [];
      drawTree(); drawEditor(); write(); actions();
      if (setupOpen && !pending()) plan();
      else if (setupOpen) hold();
    }

    // ---- the tree's head: New task, New file, Upload, Delete the selected file
    // a name typed in place in the tree: Enter takes it, Escape drops it, leaving takes it
    function prompt(after, label, done) {
      const row = document.createElement('div');
      row.className = 'nav-row';
      row.innerHTML = `<span class="mono pg-name"><input type="text" aria-label="${esc(label)}" placeholder="${esc(label)}" spellcheck="false" autocomplete="off"></span>`;
      after ? after.after(row) : box.prepend(row);
      const input = row.querySelector('input');
      let over = false;
      const end = take => { if (over) return; over = true; const v = input.value.trim(); row.remove(); if (take && v) done(v); };
      input.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); end(true); } else if (e.key === 'Escape') end(false); });
      input.addEventListener('blur', () => end(true));
      input.focus();
    }
    const say = line => window.nulliusNotify?.(line, {error: true});      // a notice: a toast
    $('#pg-create')?.addEventListener('click', () => act('task'));
    function uploadDir() {
      const dir = dirOf() || '';
      return dir === 'data' || dir.startsWith('data/') ? dir : 'data';
    }
    function closeUpload() {
      $('#pg-upload').hidden = true;
      $('[data-pg-act="upload"]').setAttribute('aria-expanded', 'false');
    }
    function act(what) {
      clearSearch();
      unask();
      const t = taskOf();
      if (what === 'task') return prompt(null, 'New task', name => {
        if (!/^[a-z][a-z0-9-]{0,29}$/.test(name)) return say(`${name}: a task's name is lower case letters, digits and dashes, starting with a letter`);
        if (tasks.has(name)) return say(`${name}: there already`);
        put(made(name), 'instruction.md', '');
        ticks[name] = true; sel = [name, 'instruction.md'];
        changed(); open(name, 'instruction.md').then(() => editor.focus());
      });
      if (!t) return say('Select a task first.');
      if (what === 'file') {
        const dir = dirOf(), at = box.querySelector(`.tree-item[data-task="${CSS.escape(t.name)}"][data-path="${CSS.escape(sel[1])}"]`);
        return prompt(at?.closest('.nav-row') || at, 'New file', name => {
          const p = (dir ? dir + '/' : '') + name.replace(/^\/+/, '');
          if (!t.files[p]) put(t, p, '');
          folded.delete(t.name); if (dir) folded.delete(t.name + '/' + dir);
          sel = [t.name, p]; changed(); open(t.name, p).then(() => editor.focus());
        });
      }
      if (what === 'upload') {
        const m = $('#pg-upload'), b = $('[data-pg-act="upload"]');
        if (!m.hidden) return closeUpload();
        $('#pg-destination').textContent = t.name + '/' + uploadDir() + '/';
        m.hidden = false; b.setAttribute('aria-expanded', 'true');
        m.querySelector('button').focus();
        return;
      }
      const p = sel[1], n = Object.keys(t.files).filter(q => q.startsWith(p + '/')).length;
      ask('#pg-ask', t.files[p] ? `Delete ${t.name}/${p}?` : `Delete ${t.name}/${p} and its ${n} file${n === 1 ? '' : 's'}?`, 'Yes, delete', () => {
        remove(t, p); sel = [t.name, '']; changed();
      });
    }
    // files uploaded go into the selected task's data/, or the folder of it selected; a folder by its own name
    async function upload(files) {
      const t = taskOf(), base = uploadDir();
      if (!t) return;
      for (const file of files) {
        const p = base + '/' + (file.webkitRelativePath || file.name);
        let text = null;
        if (file.size <= P.shown_bytes) try { text = new TextDecoder('utf-8', {fatal: true}).decode(await file.arrayBuffer()); } catch {}
        if (text !== null) put(t, p, text);
        else { t.files[p] = {bytes: file.size, upload: file, binary: true, edited: true, saved: !!t.files[p]?.saved}; t.gone.delete(p); }
      }
      folded.delete(t.name);
      for (let at = base; at; at = at.split('/').slice(0, -1).join('/')) folded.delete(t.name + '/' + at);
      changed();
    }
    for (const id of ['pg-files', 'pg-folder']) field(id)?.addEventListener('change', e => { upload([...e.target.files]); e.target.value = ''; });
    document.addEventListener('click', e => { const m = $('#pg-upload'); if (m && !m.hidden && !e.target.closest('#pg-tree .menu-wrap')) closeUpload(); });
    document.addEventListener('keydown', e => { const m = $('#pg-upload'); if (e.key === 'Escape' && m && !m.hidden) { closeUpload(); $('[data-pg-act="upload"]').focus(); } });

    // a folder folded or unfolded where it is, sliding (disclosures.js)
    function fold(node) {
      const id = node.dataset.fold, open = folded.has(id), name = id.split('/').pop();
      open ? folded.delete(id) : folded.add(id);
      node.classList.toggle('folded', !open);
      const caret = node.querySelector(':scope > .nav-row > .tree-caret'), it = node.querySelector(':scope > .nav-row > .tree-item');
      caret.setAttribute('aria-expanded', String(open));
      caret.setAttribute('aria-label', `${open ? 'Fold' : 'Unfold'} ${name}`);
      it.setAttribute('aria-expanded', String(open));
      it.querySelector('use').setAttribute('href', open ? '#i-folder-open' : '#i-folder');
      NulliusDisclosure.setHidden(node.querySelector(':scope > .tree-kids'), open);
      write();
    }
    $('#pg-tree').addEventListener('click', e => {
      const a = e.target.closest('[data-pg-act]'), pick = e.target.closest('[data-pg-pick]');
      if (a) return act(a.dataset.pgAct);
      if (pick) { closeUpload(); field(pick.dataset.pgPick === 'files' ? 'pg-files' : 'pg-folder').click(); return; }
      const caret = e.target.closest('.tree-caret'), it = e.target.closest('.tree-item');
      if (caret || it?.dataset.task === '') return fold((caret || it).closest('[data-fold]'));
      if (!it) return;
      unask();
      sel = [it.dataset.task, it.dataset.path];
      if (search.value) {
        folded.delete(examples);
        folded.delete(sel[0]);
        for (let dir = dirOf(); dir; dir = dir.split('/').slice(0, -1).join('/')) folded.delete(sel[0] + '/' + dir);
        clearSearch();
        box.querySelector('.tree-item.on')?.focus();
        write();
      } else {
        box.querySelectorAll('.tree-item.on').forEach(x => { x.classList.remove('on'); x.removeAttribute('aria-current'); });
        it.classList.add('on'); it.setAttribute('aria-current', 'true');
        selection();
      }
      if (tasks.get(sel[0]).files[sel[1]]) open(...sel);
      else { fold(it.closest('[data-fold]')); drawTask(); }
    });
    tabs.addEventListener('click', e => {
      const button = e.target.closest('button');
      if (!button) return;
      const i = Number(button.closest('[data-index]').dataset.index), file = opened[i];
      if (button.hasAttribute('data-close')) {
        opened.splice(i, 1);
        if (shown === file) shown = opened[i] || opened[i - 1];
      } else shown = file;
      unask();
      sel = shown || null;
      drawTree();
      drawEditor();
      (tabs.querySelector('[aria-pressed=true]') || box.querySelector('button') || $('[data-pg-act="task"]'))?.focus();
    });
    // Delete task: a saved task by the store, after its yes; a task not saved leaves the draft
    $('#pg-delete form')?.addEventListener('submit', e => {
      const t = taskOf();
      if (!t || t.saved) return;
      e.preventDefault();
      tasks.delete(t.name); delete ticks[t.name]; sel = null;
      $('#pg-delete').open = false;
      changed();
    });

    // ---- Save the changed tasks, whole, in one request. Keep the editor, tabs and selection.
    async function save() {
      const k = key(), body = new FormData(), tree = {};
      let n = 0;
      for (const t of toSave([...tasks.values()].filter(dirty), P.example)) {
        const files = {};
        for (const [p, f] of Object.entries(t.files)) {
          if (f.upload) { body.append('u' + n, f.upload, f.upload.name); files[p] = {upload: 'u' + n++}; }
          else files[p] = f.edited ? {text: f.text} : {keep: true};
        }
        tree[t.name] = {new: !t.saved, files};
      }
      if (!Object.keys(tree).length) return true;
      body.append('csrf', $('#pg-csrf').value); body.append('benchmark', k); body.append('tree', JSON.stringify(tree));
      let j;
      try { j = await (await nulliusFetch('/playground', {method: 'POST', headers: {Accept: 'application/json'}, body})).json(); }
      catch (e) { j = {ok: false, lines: ['Not saved: ' + e]}; }
      lines = j.ok ? [] : j.lines || [];
      for (const l of lines) {
        const at = about(l, names());
        if (!at) continue;
        if (tasks.get(at[0]).example) folded.delete(examples);
        folded.delete(at[0]);
        if (at[1].includes('/')) folded.delete(at[0] + '/' + at[1].split('/').slice(0, -1).join('/'));
      }
      if (!j.ok) { clearSearch(); drawTree(); say(lines[0] || 'Could not save tasks.'); return false; }
      if (P.new) {
        try { store.removeItem(DRAFT + P.key); } catch {}
        P.key = k; P.new = false;
        $('#pg-key').parentElement.textContent = k;
        $('#pg-delete [name=benchmark]').value = k;
      }
      for (const t of tasks.values()) {
        if (!Object.hasOwn(j.tasks, t.name)) {
          if (t.example) { tasks.delete(t.name); delete ticks[t.name]; }
          continue;
        }
        t.id = j.tasks[t.name];
        t.saved = true;
        t.example = false;
        t.gone.clear();
        // The store replaces an image tag with its digest in task.json.
        for (const f of Object.values(t.files)) Object.assign(f, {saved: true, edited: false, was: f.text, upload: null});
        const image = meta(t)?.image;
        if (image && !image.includes('@')) {
          delete t.files['task.json'].text;
          await load(t, 'task.json');
        }
      }
      if (sel && !taskOf()) sel = opened.findLast(([name]) => tasks.has(name)) || null;
      if (![...bench.options].some(o => o.value === k)) bench.add(new Option(j.title, k), bench.lastElementChild);
      show(bench, k);
      history.replaceState(null, '', '/playground?benchmark=' + encodeURIComponent(k));
      schema.playground = null;
      drawTree(); drawEditor(); write();
      window.nulliusNotify?.('Tasks saved.', {key: 'pg-saved'});
      return true;
    }

    // the benchmark's own page
    const bench = field('pg-benchmark');
    bench?.addEventListener('change', () => { location.href = bench.value ? '/playground?benchmark=' + encodeURIComponent(bench.value) : '/playground?new='; });

    drawTree();
    if (sel) open(...sel); else drawEditor();
    write();
    if (!local) return;
    actions();

    // ---- Run setup shares the builder's controls. Refresh its data after a save, only when in use.
    const S = C.STEP, mount = $('#pg-stages'), slot = name => mount.querySelector(`[data-pg-slot="${name}"]`), more = $('#pg-more');
    const panel = $('#pg-run'), judged = () => names().some(n => ticks[n] !== false && tasks.get(n).files[VER.rubric]);
    let stages, K;
    const setUnits = () => { recipe.units = {[K]: idsOf(schema.playground.tasks, ticks)}; C.keepUnits(recipe); };
    function lock(value) {
      busy = value;
      mount.inert = bench.disabled = value;
      actions();
    }
    function closeSetup() {
      setupOpen = false; panel.hidden = true;
      drawTree(); actions();
    }
    function started(url) {
      const link = $('#pg-last');
      link.href = url;
      link.hidden = false;
      window.nulliusNotify?.('Run started.', {key: 'pg-started'});
    }
    async function update(openSetup) {
      if (busy) return;
      const focus = document.activeElement;
      lock(true);
      try {
        if (pending() && !await save()) return;
        if (!openSetup) return;
        K = key();
        if (!schema.playground) {
          const fresh = await current(true);
          if (!fresh?.playground) { closeSetup(); say('Could not load run settings. Try Run setup again.'); return; }
          if (fresh.playground.tasks.length !== tasks.size || fresh.playground.tasks.some(t => tasks.get(t.name)?.id !== t.id)) {
            closeSetup(); say('The saved tasks changed. Reload to review them before running.'); return;
          }
          Object.assign(schema, fresh);
          if (!stages) C = window.NulliusRecipe(schema);
          stages?.reset('compile');
        }
        if (!recipe || C.benchKey(recipe) !== K) recipe = Object.assign(C.createStandard(K), {name: K});
        stages ||= window.NulliusStages({root: mount, schema, C, r: () => recipe, shown: () => setupOpen, request: nulliusFetch, onStarted: started,
          changed: what => ({form: draw, plan, page: () => { draw(); plan(); }, place: () => window.NulliusParts.inPlace(mount, () => { draw(); plan(); }), draft: write})[what]()});
        setUnits();
        const opening = !setupOpen;
        setupOpen = true; panel.hidden = false;
        drawTree(); draw(); plan();
        if (opening) {
          panel.parentElement.scrollTop = 0;
          if (panel.getBoundingClientRect().top > innerHeight / 2) panel.scrollIntoView({block: 'start'});
        }
      } finally {
        lock(false);
        if (mount.contains(focus)) focus.focus({preventScroll: true});
      }
    }
    saveButton.addEventListener('click', () => update(setupOpen));
    setup.addEventListener('click', () => setupOpen ? closeSetup() : update(true));
    $('#pg-run-close').addEventListener('click', closeSetup);
    document.addEventListener('keydown', e => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's' && !document.querySelector('dialog[open]')) {
        e.preventDefault(); saveButton.click();
      }
    });
    // Every stage drawn again, each in its slot, but the one a field is being typed in: the recipe holds what it shows,
    // and a compile coming in while it is typed would take the keyboard's place
    function draw() {
      if (!setupOpen) return;
      stages.keepWhere(recipe);
      const on = document.activeElement, model = stages.model(recipe, 'line'), judge = judged() ? stages.model(recipe, 'judge') : '';
      const typing = !!on?.closest('[data-pg-slot]') && on.matches('input:not([type=checkbox]):not([type=radio]), textarea');
      const fill = (name, html) => { const s = slot(name); if (!(typing && s.contains(on))) s.innerHTML = html; };
      window.NulliusParts.keepFocus(mount, () => {
        fill('agent', stages.agentPick(recipe));
        fill('model', model);
        fill('judge', judge);
        fill('where', stages.wherePick(recipe));
        fill('settings', stages.agent(recipe, 'settings'));
        fill('limits', stages.limits(recipe));
        fill('more', stages.where(recipe, 'more'));
        fill('review', stages.review(recipe, 'rows'));
        // no Review row for what this page does not choose (the runner), no Edit where there is nothing to edit
        slot('review').querySelectorAll(`[data-step="${S.runner}"]`).forEach(b => b.closest('.nb-reviewrow').remove());
        if (!bench) slot('review').querySelectorAll(`[data-step="${S.benchmark}"]`).forEach(b => b.remove());
        fill('key', stages.keyLine(recipe));
      });
      mount.querySelector('[data-pg-of="model"]').hidden = !model;
      mount.querySelector('[data-pg-of="judge"]').hidden = !judge;
      if (schema.local) stages.drawPrereq();
      hold();
    }
    // Wait for an agent and a selection before asking the compiler.
    function plan() {
      write();
      if (!setupOpen || pending() || !C.chosenOf(recipe).length || !recipe.units[K]?.length) {
        hold(); return;
      }
      stages.refresh();
      $('#pg-inside').innerHTML = [...more.querySelectorAll('[data-field-error]')].map(m => button(esc(m.textContent),
        `data-step="${S.limits}" data-error-field="${esc(m.id.replace(/^nb-error-/, ''))}"`, 'linkish')).join(' ');
      if (!stages.compiling()) stages.checkPrereq().then(hold);
      hold();
    }
    // Why Run cannot start now, '' when it can: away from the host, no task ticked, a provider not set, the compile on
    // its way or its errors, the machines (stages.waitsFor)
    function why() {
      const out = stages.runnerOut(), errors = ((stages.compiled() || {}).errors || []).map(e => e.message);
      if (pending()) return 'Save changes before running.';
      if (!C.chosenOf(recipe).length) return 'Choose an agent.';
      return !schema.local ? 'Runs start from a browser on the machine Nullius runs on.' : !(recipe.units[K] || []).length ? 'Tick a task to run.'
        : C.unsaidBlocker(recipe, out && out.errors) || (stages.compiling() ? stages.waitsFor() : errors.join(' ') || stages.waitsFor());
    }
    // Run's button: the tasks it takes counted, and why it cannot start as its title while it cannot
    function hold() {
      if (!setupOpen) return;
      const b = $('#nb-run'), n = names().filter(name => ticks[name] !== false).length, u = stages.unitsOf(recipe);
      b.lastElementChild.textContent = ` Run ${n} ${n === 1 ? u.noun : u.nouns}`;
      const hint = $('#pg-hint');
      hint.textContent = pending() ? 'Save changes before running.' : !n ? 'Select at least one task in the file tree.' : '';
      hint.hidden = !hint.textContent;
      b.title = why();
      b.disabled = !!b.title;
    }
    // Reveal the control named in Review or in an error, in the inspector, the dialog or the tree.
    // A row of the Agent step that is not who runs it (recipe.py's row(): Agent, Module, Participant, Check) is one of
    // their settings, in the dialog.
    const AT = {[S.agent]: 'agent', [S.model]: 'model', [S.where]: 'where', [S.limits]: 'limits', [S.review]: 'review'};
    function reveal(step, name, row = '') {
      const named = name && mount.querySelector(`[data-field="${CSS.escape(name)}"]`);
      const setting = step === S.agent && row && !/^(Agent|Module|Participant|Check)$/.test(row);
      const at = named || (setting ? slot('settings') : AT[step] ? slot(AT[step]) : step === S.dataset ? box : bench || box);
      if (more.contains(at)) { if (!more.open) more.showModal(); at.scrollIntoView({block: named ? 'center' : 'start'}); return; }
      if (more.open) more.close();
      const control = at.matches('select') ? at.nextElementSibling : at.matches('input, textarea, button, a') ? at
        : at.querySelector('.ui-select-trigger, input:not([type=hidden]), textarea, button, a');
      (control || at).scrollIntoView({block: 'center'});
      control?.focus({preventScroll: true});
    }
    async function current(withSetup = false) {
      try {
        const url = '/playground?benchmark=' + encodeURIComponent(K) + (withSetup ? '&setup' : '');
        return await (await nulliusFetch(url, {headers: {Accept: 'application/json'}})).json();
      } catch { return null; }
    }
    async function run(event) {
      if (busy || why()) return;
      lock(true);
      try {
        const now = await current();
        if (!now) return say('Could not check the saved tasks. Try again.');
        if (JSON.stringify(now.tasks) !== JSON.stringify(schema.playground.tasks)) return say('The saved tasks changed. Reload to review them before running.');
        if (!why()) await stages.on(event);
      } finally { lock(false); hold(); }
    }
    box.addEventListener('change', e => {
      if (!e.target.matches('[data-check]')) return;
      ticks[e.target.value] = e.target.checked;
      setUnits();
      draw(); plan();
    });
    const theirs = event => !!event.target.closest('#pg-run, #pg-more');
    mount.addEventListener('click', event => {
      const b = event.target.closest('button');
      if (!b || !theirs(event)) return;
      if (b.id === 'pg-more-open') more.showModal();
      else if (b.id === 'pg-more-close') more.close();
      else if (b.dataset.step !== undefined) reveal(Number(b.dataset.step), b.dataset.errorField, b.closest('.nb-reviewrow')?.querySelector('small')?.textContent);
      else if (b.id === 'nb-run') run(event);
      else if (b.id === 'nb-prereq-again') stages.checkPrereq(true).then(hold);
      else stages.on(event);
    });
    for (const type of ['input', 'change', 'focusout', 'nb-pick']) mount.addEventListener(type, event => { if (theirs(event)) stages.on(event); });
    document.addEventListener('close', e => {
      if (e.target.id !== 'settings-modal') return;
      write();
      location.reload();
    }, true);
  }
  return {DRAFT, ticksOf, idsOf, pack, unpack, taskJson, about, ordered, draftOf, toSave, page};
});
