/* Create an empty workspace from either workspace entry point. */
(() => {
  const dialog = document.getElementById('workspace-create');
  let opener;
  document.querySelectorAll('[data-workspace-new]').forEach(button => {
    button.addEventListener('click', () => {
      const pop = document.getElementById('ws-pop');
      const switcher = document.getElementById('ws-btn');
      opener = pop?.contains(button) ? switcher : button;
      if (pop) pop.hidden = true;
      switcher?.setAttribute('aria-expanded', 'false');
      dialog.querySelector('form').reset();
      dialog.showModal();
    });
  });
  dialog.querySelectorAll('[data-workspace-cancel]').forEach(button => {
    button.addEventListener('click', () => dialog.close());
  });
  dialog.addEventListener('click', event => {
    if (event.target !== dialog) return;
    const rect = dialog.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right
        || event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
  });
  dialog.addEventListener('close', () => opener?.focus());
})();
