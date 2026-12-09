// Directory completion on the application host (GET /new-run/dirs): the folders a typed path goes on with, as the
// options of the input's own datalist. The run builder's paths and the Playground's data folders.
(() => {
  let pending, sequence = 0;
  window.nulliusDirectories = input => {
    clearTimeout(pending); const seq = ++sequence;
    pending = setTimeout(async () => {
      try {
        const response = await nulliusFetch('/new-run/dirs?path=' + encodeURIComponent(input.value));
        if (!response.ok) return;
        const data = await response.json();
        if (seq === sequence && input.list) input.list.replaceChildren(...(data.dirs || []).map(p => new Option('', p)));
      } catch {}
    }, 180);
  };
})();
