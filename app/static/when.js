// A date and time as pages and commands print it (parse.when): "2026-12-10 17:58 CET", in this browser's zone and
// naming it as the time zone database does, else by its offset ("-03"); a stamp with no zone is UTC, a date alone stays one.
(() => {
  const pad = n => String(n).padStart(2, '0');
  const zone = at => {
    for (const locale of ['en-US', 'en-GB', 'en-AU', 'en-IN', 'ja-JP']) {
      const name = new Intl.DateTimeFormat(locale, {timeZoneName: 'short'}).formatToParts(at).find(p => p.type === 'timeZoneName').value;
      if (/^[A-Z]{2,5}$/.test(name)) return name;
    }
    const m = -at.getTimezoneOffset(), a = Math.abs(m);
    return (m < 0 ? '-' : '+') + pad(Math.floor(a / 60)) + (a % 60 ? pad(a % 60) : '');
  };
  window.nulliusWhen = stamp => {
    const s = String(stamp || '');
    const iso = s.replace(' ', 'T').replace(/(\.\d{3})\d+/, '$1');
    const at = s.length > 10 ? new Date(/(Z|[+-]\d\d:?\d\d)$/i.test(iso) ? iso : iso + 'Z') : null;
    if (!at || isNaN(at)) return s.slice(0, 16).replace('T', ' ');
    return `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())} ${pad(at.getHours())}:${pad(at.getMinutes())} ${zone(at)}`;
  };
  // The server prints a <time datetime> in its own zone, and a title's time beside data-when: both again in this one,
  // as the page is parsed and whenever content arrives.
  if (typeof document === 'undefined') return;
  const local = el => {
    if (el.matches('time[datetime]')) {
      const text = nulliusWhen(el.dateTime);
      if (el.textContent !== text) el.textContent = text;
    } else if (el.matches('[data-when][title]')) {
      el.title = el.title.replace(/\d{4}-\d\d-\d\d \d\d:\d\d (?:[A-Za-z]+|[+-]\d{2,4})/, nulliusWhen(el.dataset.when));
    }
  };
  const within = node => {
    if (node.nodeType !== 1) return;
    local(node);
    if (node.firstElementChild) node.querySelectorAll('time[datetime], [data-when][title]').forEach(local);
  };
  new MutationObserver(records => records.forEach(r => {
    if (r.target.nodeType === 1 && r.target.matches('time[datetime]')) local(r.target);
    r.addedNodes.forEach(within);
  })).observe(document.documentElement, {childList: true, subtree: true});
  within(document.documentElement);
})();
