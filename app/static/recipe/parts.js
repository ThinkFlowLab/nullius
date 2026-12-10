/* The run builder's drawing helpers, in a file of their own so another page can load them: the HTML of a tile, a field
   or a button, an error said under its field, the focus kept across a redraw. One window global in a page
   (NulliusParts), the same object under Node. */
(function (root, parts) {
  if (typeof module === 'object' && module.exports) module.exports = parts;
  else root.NulliusParts = parts;
})(typeof globalThis !== 'undefined' ? globalThis : this, (() => {
  'use strict';
  // The Prerequisites head: a status only beside a Run the machines alone hold; a held or absent Run says why itself.
  function prereqHead(out, busy, run) {
    if (busy) return '<span class="nb-note">checking…</span>';
    if (!out || !run || run.hasAttribute('data-held')) return '';
    return out.ready ? '<span class="nb-note nb-ok">Ready</span>' : '<span class="nb-note nb-error">Missing something: Run waits</span>';
  }
  // An error the server ties to a field (recipe.py: `field`) is said under that field of the open step, the field marked
  // invalid and described by it; each said earlier is taken away first. Returns the step's errors no field here says.
  function fieldErrors(form, errors, esc) {
    form.querySelectorAll('[data-field-error]').forEach(m => m.remove());
    form.querySelectorAll('[aria-invalid][data-field]').forEach(f => { f.removeAttribute('aria-invalid'); f.removeAttribute('aria-describedby'); });
    return errors.filter(e => {
      const f = e.field && form.querySelector(`[data-field="${e.field}"]`);
      if (!f) return true;
      f.setAttribute('aria-invalid', 'true');
      f.setAttribute('aria-describedby', 'nb-error-' + e.field);
      f.closest('.nb-field').insertAdjacentHTML('beforeend', `<small id="nb-error-${e.field}" class="nb-error" data-field-error>${esc(e.message)}</small>`);
      return false;
    });
  }
  // Draws `box` again with the keyboard where it was: on the control drawn in the focused one's place (the same id, else
  // the same tag and data attributes, else the first of them alone: a choice can change the others), and in a field on
  // the same selection. A select's menu button (controls.js) is told by its select; the new select takes the focus and
  // hands it to its own button.
  function keepFocus(box, draw) {
    const on = document.activeElement, was = on.matches('.ui-select-trigger') ? on.previousElementSibling : on;
    const data = [...was.attributes].filter(a => a.name.startsWith('data-')), by = some => was.tagName + some.map(a => `[${a.name}="${CSS.escape(a.value)}"]`).join('');
    const at = !box.contains(on) ? [] : was.id ? ['#' + CSS.escape(was.id)] : data.length ? [by(data), by(data.slice(0, 1))] : [];
    draw();
    const now = at.map(sel => box.querySelector(sel)).find(Boolean);
    if (!now) return;
    now.focus({preventScroll: true});
    if (typeof on.selectionStart === 'number') now.setSelectionRange(on.selectionStart, on.selectionEnd, on.selectionDirection);
  }
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const button = (label,attrs='',cls='nb-button') => `<button type="button" class="${cls}" ${attrs}>${label}</button>`;
  // an option's key read as words: reasoning_effort -> Reasoning effort
  const words = k => { const t = String(k).replace(/[_-]+/g, ' ').trim(); return t.charAt(0).toUpperCase() + t.slice(1); };
  // one tile: {attr, key, on, title, mark, badges, line, note, meta, foot, data (more attributes), tip (its title), radio (its role
  // and state in a group that holds one value, radioOf; else a toggle)}
  const tile = t => `<button class="nb-tile${t.disabled ? ' nb-tile-unfit' : ''}" data-${t.attr}="${esc(t.key)}" ${t.radio || `aria-pressed="${t.on}"`}${t.data || ''}${t.disabled ? ` disabled aria-disabled="true" title="${esc(t.why || '')}"` : t.tip ? ` title="${esc(t.tip)}"` : ''}>`
    + `<span class="nb-tile-head">${t.mark ? `<span class="nb-mark">${t.mark}</span>` : ''}<strong>${esc(t.title)}</strong><span class="nb-tile-check" aria-hidden="true">${t.on ? '<svg class="ic"><use href="#i-check"/></svg>' : ''}</span></span>`
    + (t.badges || '')
    + (t.line ? `<span class="nb-tile-line" title="${esc(t.line)}">${esc(t.line)}</span>` : '') + (t.note ? `<span class="nb-tile-note">${esc(t.note)}</span>` : '')
    + (t.meta || t.foot ? `<span class="nb-tile-foot">${t.meta ? `<span>${esc(t.meta)}</span>` : ''}${t.foot || ''}</span>` : '') + '</button>';
  // A group that holds one value, as radios: radioOf(values, on)(v) is v's role and state. Its one tab stop is the first
  // checked, else the first (two are checked where each participant keeps its own default); the arrows choose (keydown below).
  const radioOf = (values, on) => { const stop = values.find(on) ?? values[0]; return v => `role="radio" aria-checked="${on(v)}" tabindex="${v === stop ? 0 : -1}"`; };
  // a machine to run on: this one or a host, its connection state filled in by Test connection
  const icon = name => `<svg class="ic ic-lg" aria-hidden="true"><use href="#i-${name}"/></svg>`;
  const machineTile = (attr, v, t, sub, on) => tile({attr, key: v, on, mark: v === 'local' ? icon('machine') : icon('network'), title: t, tip: sub,
    foot: v !== 'local' ? `<span class="nb-state nb-hoststate" data-host-state="${esc(v)}"></span>` : ''});
  // the number of units a run takes, as typed: a number past the most the field takes is that most
  const atMost = (el, value) => el.max !== '' && value !== '' && Number(value) > Number(el.max) ? Number(el.max) : value;
  // after: what sits on the input's line, after it (a model's reasoning)
  const field = (label,key,value,{type='text',hint='',list='',min='',max='',placeholder='',declared=false}={}) => { const input = `<input${declared?' class="nb-declared"':''} aria-label="${esc(label)}" data-field="${key}" type="${type}" value="${esc(value)}" ${list?`list="${list}"`:''} ${min!==''?`min="${min}"`:''} ${max!==''?`max="${max}"`:''} ${type==='number'?'step="any"':''} placeholder="${esc(placeholder)}" autocomplete="off" spellcheck="false">`; return `<label class="nb-field">${label}${input}${hint?`<small>${hint}</small>`:''}</label>`; };
  // placeholder: shown while value is none of the options
  // a select with nothing to choose is disabled, so it never opens an empty menu
  const select = (label,key,value,options,placeholder='') => `<label class="nb-field">${label}<select data-field="${key}"${options.some(([,,off])=>!off)?'':' disabled'}>${placeholder&&!options.some(([v,,off])=>v===value&&!off)?`<option value="" selected hidden data-placeholder>${esc(placeholder)}</option>`:''}${options.map(([v,t,off])=>`<option value="${esc(v)}" ${v===value&&!off?'selected':''}${off?' disabled':''}>${esc(t)}</option>`).join('')}</select></label>`;
  const fixed = (label,value,whose='official') => `<label class="nb-field ui-field-row"><span class="ui-field-copy">${esc(label)}</span><span class="nb-fixed">${esc(value)} (${whose})</span></label>`;
  const note = (title,text) => `<div class="nb-notice"><strong>${title}</strong>${text}</div>`;
  // `draw` run with the reader where they were: the page's scroll, and each box around `root` that scrolls
  function inPlace(root, draw) {
    const boxes=[];for(let e=root;e;e=e.parentElement)if(e.scrollTop)boxes.push([e,e.scrollTop]);
    const page=document.scrollingElement,y=page?page.scrollTop:0;
    draw();boxes.forEach(([e,t])=>{e.scrollTop=t;});if(page)page.scrollTop=y;
  }
  return {esc, button, words, tile, radioOf, icon, machineTile, atMost, field, select, fixed, note, prereqHead, fieldErrors, keepFocus, inPlace};
})());
