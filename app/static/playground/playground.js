// The Playground's form (templates/playground/playground.html). Another benchmark chosen opens its tasks. A pick card
// chooses the verifier or the environment: the fields that go with it are shown and sent, the others hidden and not
// sent; the working directory goes with an own image, an image or a Dockerfile with its own FROM (store.own_image).
// A data folder's row is added or removed, its path completed on the application host (directories.js). Away from
// the application host (data-pg-readonly) every field stays disabled. Landing on the form (#pg-form, after a save,
// a refusal or a card's click), its first field has the focus.
(() => {
  const bench = document.getElementById('pg-benchmark');
  bench?.addEventListener('change', () => { location.href = '/playground?benchmark=' + encodeURIComponent(bench.value); });
  const form = document.getElementById('pg-form');
  const readonly = form.hasAttribute('data-pg-readonly');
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
    group.addEventListener('nullius-pick', e => { group.querySelector('input').value = e.detail.value; sync(); });
  });
  dockerfile.addEventListener('input', sync);
  const rows = document.getElementById('pg-data');
  const add = document.getElementById('pg-data-add');
  add?.addEventListener('click', () => {
    const row = document.getElementById('pg-data-row').content.firstElementChild.cloneNode(true);
    rows.append(row);
    row.querySelector('input').focus();
  });
  rows.addEventListener('click', e => {
    const remove = e.target.closest('[data-pg-remove]');
    if (!remove) return;
    const row = remove.closest('[data-pg-row]');
    const next = row.nextElementSibling || row.previousElementSibling;
    row.remove();
    (next ? next.querySelector('input') : add)?.focus();          // the keyboard stays in the rows
  });
  rows.addEventListener('input', e => { if (e.target.list) nulliusDirectories(e.target); });
  // after the browser's own move to the fragment, which leaves the focus on the body
  if (location.hash === '#' + form.id && !readonly) addEventListener('load', () => setTimeout(() =>
    form.querySelector('textarea:not(:disabled), input:not([type=hidden]):not(:disabled)')?.focus({preventScroll: true})));
})();
