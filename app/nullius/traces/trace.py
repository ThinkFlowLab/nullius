"""Load an agent trace (``agent/trace.json``) into rows for a waterfall.

A sidecar to the trajectory, not a replacement: where ``trajectory.json`` carries
one timestamp per step with no duration, a trace carries measured start *and*
end per LLM call, tool call and subagent, with causal parentage.

Two rules shape everything here.

**One global time axis.** Bars are positioned against the whole trace, never
against their parent. Log-derived children routinely start *before* their OTel
parents, because the two come from different clocks; laying out relative to the
parent would force a clamp, and the clamp would hide exactly the discrepancy the
format exists to expose. A *zoom* (``Filter.zoom``) is not a per-parent layout:
it is one explicit window — a subtree's own extent — that the reader asks for,
and everything outside it is left out of the waterfall rather than re-scaled.

**Totals are the producer's job.** ``totals`` is displayed verbatim and never
recomputed from the tree — see :class:`breakdown.Totals`. A filtered view is the one case
that needs its own arithmetic, because hiding a span has to move its time
somewhere and the producer cannot be asked again; that lives in
:class:`breakdown.Breakdown`, is labelled as derived wherever it is shown, and never
overwrites what the file said.

Two normalisations happen on the way in, in that order, and they are the only
two. First, a call the exporter measured is given the log spans for the reply it
produced, which the producer writes as a second copy of the same call when it has
no request id to join them on. See :func:`fold.fold_llm_requests`; it moves rows and
no numbers. Then a span that is a *namespace* for its children rather than an
event of its own is re-kinded ``group`` and reads ``Bash [group]``: Harbor's
Claude Code instrumentation opens a ``claude_code.tool`` span carrying
``tool_name: "Bash"`` and puts the permission wait and the actual ``Bash``
execution inside it. Counting the wrapper as work would double-count the call.
See :func:`spans.is_group`.

The order is load-bearing. An ``llm_request`` holding a single ``reasoning`` or
``output`` block of byte-identical extent is the same
duplication :func:`fold.fold_llm_requests` resolves, and it resolves it better: the
wrapper and its one block collapse into a single span carrying both the
request's tokens and the block's text, where re-kinding leaves two rows and
charges one of them nothing. Folding first leaves ``is_group`` only the wrappers
fold could not match to a call, which is the case it is still needed for.

The span tree is ``spans``, the fold ``fold``, the accounting ``breakdown``, the layout ``waterfall``.

Everything is redacted at load, so templates hold display text only. Stdlib only, no Flask.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from .spans import (
    all_spans, find_span, _int_or_none, KIND_ORDER, mark_groups, MAX_DEPTH, raw_label, raw_spans_of,
    Span, _span,
)
from .fold import fold_llm_requests
from .breakdown import _KIND_CATEGORY, Breakdown, breakdown, category_of, Totals, _totals
from .waterfall import Activity, activity, Extent, extent_of, flatten, in_window, raw_extent, ticks_for

def clean(values) -> tuple:
    """Deduplicated, sorted, blank-free — so one view has exactly one URL."""
    return tuple(sorted({str(v) for v in values if str(v).strip()}))


def toggled(values: tuple, value: str) -> tuple:
    value = str(value)
    return tuple(v for v in values if v != value) if value in values else values + (value,)


@dataclass(frozen=True)
class Filter:
    """What a view is leaving out: span labels, and individual spans by id.

    Both take the span's subtree with them;
    see :func:`prune`.

    Immutable and canonical: every mutation returns a new Filter with its values
    sorted and deduplicated, so the same view always produces the same query
    string, the same saved file and the same provenance block.

    ``zoom`` rides along but is not a filter. It names the span whose subtree the
    waterfall's axis is re-based on (``?zoom=<span id>``), and it hides nothing:
    `active`, `hides` and :func:`filtered_document` are blind to it, and the
    breakdown, the coverage gauge and the charts stay over the whole filtered
    view. It lives here because every control on the trial page links through
    `query`, and a link that dropped it would silently un-zoom the reader.
    """

    names: tuple = ()
    span_ids: tuple = ()
    zoom: str = ""
    # A stretch of the capture the axis is re-based on, ``<from>-<to>`` in ns from its
    # start (``?window=``): a zoom like ``zoom``, on time rather than on a span. One or the other.
    window: str = ""

    @classmethod
    def of(cls, names=(), span_ids=(), zoom=None, window=None) -> "Filter":
        zoom = str(zoom or "").strip()
        return cls(names=clean(names), span_ids=clean(span_ids), zoom=zoom,
                   window="" if zoom else _window_text(window))

    @property
    def window_ns(self) -> tuple | None:
        """(from, to) in ns from the capture's start, or None."""
        if not self.window:
            return None
        low, _, high = self.window.partition("-")
        return int(low), int(high)

    @property
    def active(self) -> bool:
        return bool(self.names or self.span_ids)

    @property
    def query(self) -> dict:
        """Arguments for ``url_for``, so any filtered view is a plain link."""
        out = {"hide": list(self.names), "hide_span": list(self.span_ids)}
        if self.zoom:
            out["zoom"] = self.zoom
        if self.window:
            out["window"] = self.window
        return out

    def hides(self, raw: dict) -> bool:
        """Is this raw span filtered out?

        Matched on the *displayed* label rather than the instrumentation name, so
        what the chips offer, what the URL carries and what the waterfall row
        shows are all one string — and, since that label is already redacted, no
        raw job text ends up in a query string.
        """
        return (
            raw_label(raw) in self.names
            or str(raw.get("span_id") or "") in self.span_ids
        )

    def toggled_name(self, name: str) -> "Filter":
        return Filter.of(toggled(self.names, name), self.span_ids, self.zoom, self.window)

    def toggled_span(self, span_id: str) -> "Filter":
        return Filter.of(self.names, toggled(self.span_ids, span_id), self.zoom, self.window)

    def cleared(self) -> "Filter":
        """Nothing hidden. The zoom is a separate view and keeps its own reset."""
        return Filter(zoom=self.zoom, window=self.window)

    def toggled_names(self, names) -> "Filter":
        """*names* all turned off, or all back on when they already are."""
        names = set(names)
        kept = set(self.names) - names if names <= set(self.names) else set(self.names) | names
        return Filter.of(kept, self.span_ids, self.zoom, self.window)

    def _others(self, category: str, facets: list) -> set:
        """The labels none of whose spans is or holds one of *category*'s.

        A label that wraps such a call (a session, a turn) stays: turning it off
        would take the call with it.
        """
        return {f.name for f in facets if category not in f.categories}

    def shows(self, category: str, facets: list) -> bool:
        """Is every label of another breakdown category turned off?"""
        others = self._others(category, facets)
        return bool(others) and others <= set(self.names)

    def showing(self, category: str, facets: list) -> "Filter":
        """Every label of another breakdown category turned off, or back on when they all are."""
        others = self._others(category, facets)
        names = set(self.names) - others if self.shows(category, facets) else set(self.names) | others
        return Filter.of(names, self.span_ids, self.zoom, self.window)

    def zoomed_to(self, span_id: str) -> "Filter":
        return Filter.of(self.names, self.span_ids, span_id)

    def unzoomed(self) -> "Filter":
        return Filter.of(self.names, self.span_ids)


def _window_text(value) -> str:
    """``<from>-<to>``, two whole ns offsets with from < to, or "" for anything else."""
    low, sep, high = str(value or "").strip().partition("-")
    if not (sep and low.isdigit() and high.isdigit()) or int(low) >= int(high):
        return ""
    return f"{int(low)}-{int(high)}"


@dataclass
class Facet:
    """One filterable label, with how many spans carry it."""

    name: str
    kind: str = ""              # the commonest kind under this label, for the swatch
    count: int = 0
    categories: tuple = ()      # the breakdown categories its spans or their children count toward
    hidden: bool = False


@dataclass
class Trace:
    run_id: str = ""
    roots: list = field(default_factory=list)
    totals: Totals = field(default_factory=Totals)
    extent: Extent = field(default_factory=Extent)
    axis: Extent = field(default_factory=Extent)   # what the bars are placed on: `extent`, or the zoomed subtree's
    rows: list = field(default_factory=list)
    ticks: list = field(default_factory=list)
    truncated: int = 0          # spans beyond MAX_ROWS, not rendered
    shown: int = 0              # spans in the filtered view, whatever the zoom leaves in the waterfall
    zoomed: "Span | None" = None    # the span the waterfall is re-based on
    zoom_lost: str = ""         # a `zoom` that names no span in this view — shown whole, with a note
    windowed: bool = False      # the axis is a stretch of time (`Filter.window`)
    error: str = ""             # set if the file could not be read
    filter: Filter = field(default_factory=Filter)
    facets: list = field(default_factory=list)      # [Facet], from the unfiltered tree
    facet_groups: list = field(default_factory=list)  # [FacetGroup], the same labels as the Filter card shows them
    hidden_spans: list = field(default_factory=list)  # [(span_id, label)] hidden by id
    hidden_count: int = 0       # spans the filter removed, subtrees included
    activity: Activity = field(default_factory=Activity)   # calls at once along the axis, over the rows drawn
    view: Breakdown = field(default_factory=Breakdown)   # totals over what is left
    baseline: Breakdown = field(default_factory=Breakdown)  # ... and over all of them

    @property
    def has_spans(self) -> bool:
        return bool(self.rows)

    @property
    def visible(self) -> bool:
        """Should the trace panel render at all.

        Not just `has_spans`: a filter can legitimately hide every span, and a
        panel that vanished would take its own Clear control with it.
        """
        return self.has_spans or self.filter.active

    @property
    def zero_measured(self) -> bool:
        """Nothing was measured: every duration below is inferred.

        The signal that instrumentation captured nothing and the producer fell
        back to parsing the agent's own logs. Inferred timings are approximate
        and simply wrong under parallel tool calls, so the UI has to say so.
        """
        return bool(self.totals.span_count) and self.totals.measured_span_count == 0

    @property
    def instrumented_ns(self) -> int:
        """How much wall clock the spans actually cover.

        Off `extent`, never `axis`: a zoom re-bases the waterfall, and the
        coverage gauge describes the capture, not the view.
        """
        return self.extent.span_ns if self.has_spans else 0

    @property
    def zoom_offset_ns(self) -> int:
        """Where the zoomed window starts, as an offset into the capture."""
        return self.axis.start_ns - self.extent.start_ns if self.zoomed or self.windowed else 0

    @property
    def coverage_pct(self) -> float:
        """Share of the run the waterfall can see, 0 when unknowable.

        The axis is derived from the spans, so a run where 1% was instrumented
        renders bars across the full width and looks completely captured. This
        is the number that says otherwise. It compares *durations* only — it
        never places a container-stamped instant on the host's clock.
        """
        wall = self.totals.wall_ns
        if not wall or not self.has_spans:
            return 0.0
        return min(100.0, self.instrumented_ns / wall * 100)

    @property
    def kinds_present(self) -> list:
        seen = {r.span.kind for r in self.rows}
        known = [k for k in KIND_ORDER if k in seen]
        return known + sorted(seen - set(KIND_ORDER))

    @property
    def qualities_present(self) -> list:
        seen = {r.span.timing_quality for r in self.rows}
        return [q for q in ("measured", "inferred", "unknown") if q in seen]


def _held_categories(spans: list, depth: int = 0, out: dict | None = None) -> dict:
    """id(raw span) -> the breakdown categories of it and everything under it."""
    out = {} if out is None else out
    for raw in spans:
        if not isinstance(raw, dict):
            continue
        children = (raw.get("children") or []) if depth < MAX_DEPTH else []
        _held_categories(children, depth + 1, out)
        mine = {category_of(raw)} - {None}
        for child in children:
            if isinstance(child, dict):
                mine |= out.get(id(child), set())
        out[id(raw)] = mine
    return out


def inventory(spans: list, filt: "Filter | None" = None) -> list:
    """Every distinct span label in the document, with how many spans carry it.

    Built from the *unfiltered* tree: a hidden label still needs its chip, or
    there would be no way left to bring it back.
    """
    filt = filt or Filter()
    counts: dict = {}
    kinds: dict = {}
    categories: dict = {}
    held = _held_categories(spans)
    for raw in raw_spans_of(spans):
        name = raw_label(raw)
        counts[name] = counts.get(name, 0) + 1
        categories.setdefault(name, set()).update(held.get(id(raw), ()))
        seen = kinds.setdefault(name, {})
        kind = str(raw.get("kind") or "")
        seen[kind] = seen.get(kind, 0) + 1
    out = [
        Facet(
            name=name,
            # One label can span kinds (a merged parent and its child both read
            # "Write"); the commonest wins, since it only picks the swatch.
            kind=max(kinds[name].items(), key=lambda kv: (kv[1], kv[0]))[0],
            count=count,
            categories=tuple(sorted(categories.get(name, ()))),
            hidden=name in filt.names,
        )
        for name, count in counts.items()
    ]
    # Commonest first, then by name, numbers by value: turn 2 before turn 10.
    out.sort(key=lambda f: (-f.count, _natural(f.name)))
    return out


# What the Filter card calls a kind's group; a kind not here shows its own name.
KIND_NAMES = {"llm_request": "LLM", "user_message": "User message"}

# Labels sharing a first word fold into one chip from this many on: a tool that
# names each call after its argument ("Fetching robots.txt") is one thing to filter.
FOLD_AT = 3


@dataclass
class FacetFold:
    """Labels sharing a first word, filtered together or opened one by one."""

    word: str
    facets: list

    @property
    def count(self) -> int:
        return sum(f.count for f in self.facets)

    @property
    def names(self) -> list:
        return [f.name for f in self.facets]

    @property
    def hidden(self) -> bool:
        return all(f.hidden for f in self.facets)

    @property
    def mixed(self) -> bool:
        return not self.hidden and any(f.hidden for f in self.facets)


@dataclass
class FacetGroup:
    """One kind's labels in the Filter card, commonest first."""

    kind: str
    name: str
    category: str = ""          # its time breakdown category, if it has one
    items: list = field(default_factory=list)      # [Facet | FacetFold]

    @property
    def count(self) -> int:
        return sum(i.count for i in self.items)


def _natural(name: str) -> list:
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", name)]


def kind_name(kind: str) -> str:
    """A span kind as the page names it: `user_message` reads "User message"."""
    return KIND_NAMES.get(kind, kind.replace("_", " ").capitalize())


def facet_groups(facets: list) -> list:
    """*facets* by kind, in `KIND_ORDER`, with labels sharing a first word folded."""
    by_kind: dict = {}
    for f in facets:
        by_kind.setdefault(f.kind, []).append(f)
    order = [k for k in KIND_ORDER if k in by_kind] + sorted(set(by_kind) - set(KIND_ORDER))
    groups = []
    for kind in order:
        by_word: dict = {}
        for f in by_kind[kind]:
            word, sep, _ = f.name.partition(" ")
            # A label of one word is its own chip, even when it is the word others start with.
            by_word.setdefault((word, bool(sep)), []).append(f)
        items = []
        for (word, _), fs in by_word.items():
            items.extend([FacetFold(word, fs)] if len(fs) >= FOLD_AT else fs)
        items.sort(key=lambda i: -i.count)
        groups.append(FacetGroup(kind=kind, name=kind_name(kind),
                                 category=_KIND_CATEGORY.get(kind, ""), items=items))
    return groups


def labels_by_id(spans: list) -> dict:
    """span_id → label, over the whole unfiltered document.

    So a span hidden by id can still be named in the UI that offers to unhide it.
    """
    return {
        str(raw.get("span_id") or ""): raw_label(raw)
        for raw in raw_spans_of(spans)
        if raw.get("span_id")
    }


def prune(spans: list, filt: "Filter | None" = None, depth: int = 0) -> tuple:
    """(kept, removed) — hidden spans dropped, with their subtrees.

    A hidden span takes its children with it. Keeping them would leave a tool's
    inner spans floating with no call around them, and hiding a call is a request
    to take its whole cost out of the picture — including the cost of what it did.

    Copy-on-write: a subtree nothing was removed from is passed through by
    reference, so the caller's document is never mutated and saving a filtered
    view cannot corrupt the original.
    """
    filt = filt or Filter()
    kept: list = []
    removed = 0
    for raw in spans:
        if not isinstance(raw, dict):
            continue
        if filt.hides(raw):
            removed += 1 + sum(1 for _ in raw_spans_of(raw.get("children") or []))
            continue
        children = raw.get("children") or []
        if children and depth < MAX_DEPTH:
            children, dropped = prune(children, filt, depth + 1)
            if dropped:
                removed += dropped
                raw = dict(raw, children=children)
        kept.append(raw)
    return kept, removed


# Stamped into a saved view as both its producer and the hand that filtered it.
FILTER_PRODUCER = "app/nullius/trace.py (filtered view)"


def filtered_document(data: dict, filt: "Filter | None" = None) -> dict:
    """*data* with the hidden spans gone and ``totals`` recomputed over the rest.

    What gets written to disk, and the reason :func:`prune` works on raw dicts.
    Three things are load-bearing about the result:

    * it is still a ``harbor-trace-v1`` document, so this app can open it;
    * ``wall_ns`` is the source's, so removed time surfaces as ``unaccounted``
      rather than vanishing into a shorter run;
    * the producer's own ``totals`` survives verbatim under ``filtered``, since a
      derived number that has overwritten the measured one is unfalsifiable.

    Filtering a view that was itself saved from a filtered view works, and the
    chain is kept under ``filtered.previous`` rather than overwritten — otherwise
    the second save would present derived totals as if they were measured.
    """
    filt = filt or Filter()
    # The same two normalisations `parse` does, in the same order, and each for
    # its own reason. Folding first because hiding a call takes its subtree with
    # it and folding is what puts the reply's blocks in that subtree, so an
    # unfolded save would drop a different set of spans than the page showed;
    # `mark_groups` because `hide` carries the displayed label, and "Bash [group]"
    # only matches a span that has been re-kinded. Both are written out with the
    # spans.
    kept, removed = prune(mark_groups(fold_llm_requests(data.get("spans") or [])), filt)
    source_totals = data.get("totals") or {}
    view = breakdown(kept, _int_or_none(source_totals.get("wall_ns")) or 0)
    out = dict(data)
    out["spans"] = kept
    out["totals"] = view.as_totals()
    # This file was written here, whatever wrote the spans — `producer` naming a
    # script that never saw these totals would misattribute them. The original moves
    # into the block below rather than being dropped.
    out["producer"] = FILTER_PRODUCER
    out["filtered"] = {
        "by": FILTER_PRODUCER,
        "source_producer": str(data.get("producer") or ""),
        "hide": list(filt.names),
        "hide_span": list(filt.span_ids),
        "spans_removed": removed,
        "note": (
            "totals recomputed from the spans left, by charging every instant to one "
            "category at priority idle > tool > reasoning > llm; wall_ns is the source's, "
            "so the removed time reads as unaccounted; log request spans matched to the "
            "measured call they belong to were folded under it first (app.merged_from), "
            "and spans that only bracket a same-named child are re-kinded 'group' and "
            "charged no time"
        ),
        "source_totals": source_totals,
    }
    previous = data.get("filtered")
    if isinstance(previous, dict):
        out["filtered"]["previous"] = previous
    return out


def _raw_of(kept: list, zoomed) -> list:
    """The raw spans the waterfall draws: the view's, or the zoomed span's subtree alone."""
    if zoomed is None:
        return kept
    return next(([raw] for raw in raw_spans_of(kept) if str(raw.get("span_id") or "") == zoomed.span_id), [])


def parse(data: dict, filt: "Filter | None" = None) -> Trace:
    """Build a Trace from already-decoded JSON. Pure — what the tests drive.

    *filt* hides spans from the view (see :class:`Filter`). Everything the filter
    controls needs the unfiltered document too, and for different reasons: the
    chips have to offer labels that are currently hidden, the axis has to stay
    where it was so the surviving bars do not move, and the producer's `totals`
    is reported whatever is on screen.
    """
    if not isinstance(data, dict):
        return Trace(error="trace.json is not an object")

    filt = filt or Filter()
    # Normalised before anything reads it, so `raw` is the unfiltered document as
    # the page will name it — the chips, the axis, the filter and the baseline
    # breakdown all come off this list, and a span has to be folded and named the
    # same way in every one of them. Same order, and the same list, as
    # `filtered_document` writes out.
    raw = mark_groups(fold_llm_requests(data.get("spans") or []))
    kept, hidden = prune(raw, filt)
    roots = [_span(s) for s in kept]
    extent = raw_extent(raw)
    # The zoom is a second, explicit window on top of the filter — never a
    # re-scaling of the filtered view. It is looked up in the *pruned* tree, so a
    # zoom on a span the filter hides falls back to the whole trace with a note,
    # and the axis it re-bases on is the subtree's own extent.
    axis, zoomed, zoom_lost = extent, None, ""
    drawn, drawn_raw = roots, kept
    if filt.zoom:
        zoomed = find_span(roots, filt.zoom)
        if zoomed is None:
            zoom_lost = filt.zoom
        else:
            axis = extent_of([zoomed])
            drawn, drawn_raw = [zoomed], _raw_of(kept, zoomed)
    window = filt.window_ns
    if window and window[0] < extent.span_ns:
        low, high = extent.start_ns + window[0], min(extent.start_ns + window[1], extent.end_ns)
        axis = Extent(start_ns=low, end_ns=high, span_ns=max(high - low, 1))
        # A stretch of time draws the calls it holds, cut at its edges; the rest are left out.
        drawn = in_window(roots, low, high)
    rows, truncated = flatten(drawn, extent=axis)
    facets = inventory(raw, filt)
    totals = _totals(data.get("totals") or {})
    names = labels_by_id(raw) if filt.span_ids else {}

    return Trace(
        # Real files emit `trial_name`; the format doc calls it `run_id`. Take
        # either, prefer what the producer actually writes.
        run_id=str(data.get("trial_name") or data.get("run_id") or ""),
        roots=roots,
        totals=totals,
        extent=extent,
        axis=axis,
        rows=rows,
        ticks=ticks_for(axis) if rows else [],
        activity=activity(drawn_raw, axis) if rows else Activity(),
        windowed=bool(window and window[0] < extent.span_ns),
        truncated=truncated,
        shown=sum(1 for _ in all_spans(roots)),
        zoomed=zoomed,
        zoom_lost=zoom_lost,
        filter=filt,
        facets=facets,
        facet_groups=facet_groups(facets),
        hidden_spans=[(sid, names.get(sid, sid)) for sid in filt.span_ids],
        hidden_count=hidden,
        # The wall clock is the run's, not the view's — see `Breakdown`. With no
        # `totals` block to take it from, the instrumented window is the best
        # denominator available, and it is the one the axis already uses.
        view=breakdown(kept, totals.wall_ns or extent.span_ns),
        # The same arithmetic over the unfiltered tree, so the view can show what
        # the filter changed without the producer's own accounting in the way.
        baseline=breakdown(raw, totals.wall_ns or extent.span_ns),
    )


def load(path: str, filt: "Filter | None" = None) -> Trace:
    """Read *path*, or return a Trace carrying the error.

    A trace is an observability sidecar: a missing or broken one must never take
    the trial page down with it.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        return Trace(error=str(exc))
    return parse(data, filt)
