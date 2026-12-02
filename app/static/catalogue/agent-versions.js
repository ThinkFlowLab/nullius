/* Each card's version picks the same definition and proofs as its detail page. */
document.addEventListener('change', (event) => {
  const select = event.target.closest('[data-agent-version]');
  if (!select) return;
  const url = new URL(location.href);
  url.searchParams.set('v:' + select.dataset.agentVersion, select.value);
  location.assign(url);
});
