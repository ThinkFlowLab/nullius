"""A trace's view as Chrome's trace event JSON, the format Perfetto and chrome://tracing open.

Spans become complete events (``ph: X``) in microseconds from the capture's start.
A track (``tid``) holds only spans that nest, which is what the format requires:
calls that overlap without nesting, such as subagents running side by side, are
laid on tracks of their own, in the order they start. Labels are the redacted ones
the page shows; no prompt or reply goes into the file.
"""

from __future__ import annotations

from .spans import all_spans

NS_PER_US = 1000


def events(trace) -> dict:
    """``{"traceEvents": [...]}`` for the spans of *trace*'s view, filter and zoom applied."""
    origin = trace.extent.start_ns
    spans = sorted((s for s in all_spans([r.span for r in trace.rows if r.depth == 0])),
                   key=lambda s: (s.start_ns, -(s.end_ns or s.start_ns)))
    lanes: list = []        # per track, the ends of the spans still open on it
    out: list = []
    for span in spans:
        end = span.end_ns if span.end_ns is not None else span.start_ns
        lane = _lane(lanes, span.start_ns, end)
        args = {"kind": span.kind, "timing": span.timing_quality}
        args.update({k: v for k, v in span.tokens.items() if isinstance(v, int)})
        event = {"name": span.label or span.name or span.kind, "cat": span.kind or "span",
                 "pid": 1, "tid": lane + 1, "ts": (span.start_ns - origin) / NS_PER_US, "args": args}
        if span.end_ns is None:
            event.update(ph="i", s="t")
        else:
            event.update(ph="X", dur=(end - span.start_ns) / NS_PER_US)
        out.append(event)
    names = [{"ph": "M", "name": "process_name", "pid": 1, "args": {"name": trace.run_id or "trace"}}]
    names += [{"ph": "M", "name": "thread_name", "pid": 1, "tid": i + 1,
               "args": {"name": "Agent" if i == 0 else "Parallel"}} for i in range(len(lanes))]
    return {"traceEvents": names + out, "displayTimeUnit": "ms"}


def _lane(lanes: list, start: int, end: int) -> int:
    """The first track where [start, end] nests inside what is open there, or a new one."""
    for i, open_ends in enumerate(lanes):
        while open_ends and open_ends[-1] <= start:
            open_ends.pop()
        if not open_ends or end <= open_ends[-1]:
            open_ends.append(end)
            return i
    lanes.append([end])
    return len(lanes) - 1
