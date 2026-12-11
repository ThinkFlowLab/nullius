// A date and time as pages and commands print it (parse.when): "2026-12-10 16:58", in the zone it was written in.
window.nulliusWhen = stamp => String(stamp || '').slice(0, 16).replace('T', ' ');
