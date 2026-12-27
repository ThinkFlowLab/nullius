(() => {
  const hash = () => { try { return decodeURIComponent(location.hash.slice(1)); } catch { return ''; } };

  // Hash links (/benchmarks#key, /benchmarks#dataset, /kits#key) open the card's own page.
  const cards = [...document.querySelectorAll('.bench-card[data-keys]')];
  if (cards.length) {
    const key = hash();
    const owner = key && cards.find(c => c.dataset.keys.split(' ').includes(key));
    if (owner) location.replace(owner.querySelector('.card-link').href + (key === owner.dataset.keys.split(' ')[0] ? '' : '#' + encodeURIComponent(key)));
    return;
  }

  // A benchmark's datasets are tabs, with #<dataset key> selecting one.
  const lists = [...document.querySelectorAll('.bench-tabs')];
  const select = (list, tab, focus) => {
    list.querySelectorAll('[role=tab]').forEach(t => {
      const on = t === tab;
      t.setAttribute('aria-selected', String(on));
      t.tabIndex = on ? 0 : -1;
      const panel = document.getElementById(t.getAttribute('aria-controls'));
      if (panel) panel.hidden = !on;
    });
    if (focus) tab.focus();
  };
  lists.forEach(list => {
    const tabs = [...list.querySelectorAll('[role=tab]')];
    list.hidden = false;
    list.closest('section')?.classList.add('tabbed');
    select(list, tabs.find(t => t.getAttribute('aria-selected') === 'true') || tabs[0]);
    list.addEventListener('click', e => {
      const tab = e.target.closest('[role=tab]');
      if (!tab) return;
      select(list, tab);
      history.replaceState(null, '', '#' + tab.getAttribute('aria-controls'));
    });
    list.addEventListener('keydown', e => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      if (!step) return;
      e.preventDefault();
      const at = tabs.indexOf(document.activeElement);
      select(list, tabs[(at + step + tabs.length) % tabs.length], true);
    });
  });
  const fromHash = () => {
    const key = hash();
    const tab = key && [...document.querySelectorAll('.bench-tabs [role=tab]')].find(t => t.getAttribute('aria-controls') === key);
    if (tab) select(tab.closest('.bench-tabs'), tab);
  };
  window.addEventListener('hashchange', fromHash);
  fromHash();
})();

// A code block's Copy button (a benchmark's machine setup).
document.querySelectorAll('.bench-page .std-copy').forEach(b => b.addEventListener('click', async () => {
  const text = b.closest('.std-code').querySelector('code').textContent;
  try { await navigator.clipboard.writeText(text); b.textContent = 'Copied'; } catch { b.textContent = 'Select it'; }
  setTimeout(() => { b.textContent = 'Copy'; }, 1500);
}));

// Run control checks: the judge's providers, or the key they need, and the button follow the dataset chosen
// (web/catalogue.py, _judge_choices); the ones hidden are disabled, so the form sends one provider. The provider
// the person chose last, kept through datasets that offer none, goes on where the dataset's judge can use it; else
// none is, and the form waits for a choice (required). Never one they did not choose.
document.querySelectorAll('.bench-page .std-check select[name=dataset]').forEach(select => {
  let chosen = '', moving = false;
  select.form.addEventListener('change', event => { if (event.target.name === 'provider' && !moving) chosen = event.target.value; });
  const show = () => {
    select.form.querySelectorAll('[data-judge-for]').forEach(el => {
      el.hidden = el.dataset.judgeFor !== select.value;
      el.querySelectorAll('select, button').forEach(c => { c.disabled = el.hidden; });
    });
    const now = select.form.querySelector('select[name=provider]:enabled');
    if (!now || !chosen) return;
    now.value = chosen;
    if (now.value !== chosen) now.selectedIndex = -1;
    moving = true;
    now.dispatchEvent(new Event('change', {bubbles: true}));
    moving = false;
  };
  select.addEventListener('change', show);
  show();
});

// A benchmark's versions: every version is on the page, one shown; a version link swaps them in place and keeps ?v=
// in the address, so the link still opens that version on its own.
document.querySelectorAll('.bench-page .std-versions').forEach(nav => nav.addEventListener('click', event => {
  const link = event.target.closest('a');
  if (!link || event.defaultPrevented || event.button !== 0 ||
      event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const v = new URL(link.href).searchParams.get('v');
  event.preventDefault();
  document.querySelectorAll('.bench-page .std-version[data-version]').forEach(el => { el.hidden = el.dataset.version !== v; });
  nav.querySelectorAll('a').forEach(a => {
    if (a === link) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
  const build = document.querySelector('.bench-page [data-build-run]');    // Build a run opens the version shown
  if (build) { const to = new URL(build.href); to.searchParams.set('standard', link.dataset.ref); build.href = to.pathname + to.search; }
  const url = new URL(location.href);
  url.searchParams.set('v', v);
  history.replaceState(null, '', url.pathname + url.search + location.hash);
}));
