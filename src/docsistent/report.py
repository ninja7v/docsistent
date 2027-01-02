"""Render results as text, Markdown, JSON or SARIF."""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict
from pathlib import Path
from urllib.parse import quote

from .findings import Finding, Result
from .links import checkable

# Only in the reports for people; JSON and SARIF stay plain.
VERDICT_ICONS = {"contradiction": "❌", "gap": "🧩", "ambiguous": "❓"}
SEVERITY_ICONS = {"high": "🔴", "medium": "🟠", "low": "🟡"}


def icons(f: Finding) -> tuple[str, str]:
    return VERDICT_ICONS.get(f.verdict, "•"), SEVERITY_ICONS.get(f.severity, "⚪")


def basis_icon(f: Finding) -> str:
    """A check mark only for real support: weak support still needs a look."""
    return "✅" if f.proved and f.kind != "overlap" and f.seen != "potential" else "👀"


def summary_icon(r: Result) -> str:
    return "📊" if r.findings or r.links or r.warnings else "✅"


SEEN = {
    "confirmed": "a second look at the picture agrees with what was read in it",
    "potential": "a second look at the picture did not settle it, so check the picture yourself",
}


def place(r: Result, e) -> str:
    return r.place(e.doc, e.line) + (f", picture: {e.picture}" if e.picture else "")


def basis(f: Finding) -> str:
    raised = {"reader": "found by reading", "solver": "found by solver search"}
    s = " and ".join(raised[x] for x in sorted(f.sources))
    if f.seen:
        seen = SEEN[f.seen]
        s += f"; {seen.replace('at the picture', 'at the picture by the same model', 1) if f.same_model else seen}"
    if not f.proved:
        return s + "; not confirmed by the solver, so check the wording yourself"
    s += {
        "conflict": "; supported by the solver: as translated, the statements conflict",
        "overlap": "; weakly supported by the solver: the rules clash only if both conditions can apply at once",
        "dead_rule": "; supported by the solver: as translated, one statement describes a case the others rule out",
        "gap": "; supported by the solver: as translated, no rule covers the boundary",
    }[f.kind]
    used = [str(n) for n, e in enumerate(f.evidence, 1) if e.proved]
    if used and len(used) < len(f.evidence):
        which = " and ".join([", ".join(used[:-1]), used[-1]] if len(used) > 1 else used)
        s += f" (based on statement{'s' * (len(used) > 1)} {which} of {len(f.evidence)})"
    return s


def summary(r: Result) -> str:
    checked = sum(map(checkable, r.docs))
    links = f"{len(r.links)} broken links in {checked} local files" if checked else "links not checked"
    if r.accepted or r.accepted_links:
        links += f"; {len(r.accepted) + len(r.accepted_links)} more accepted in the baseline"
    if r.links_only:
        return links
    n = {k: sum(f.verdict == k for f in r.findings) for k in ("contradiction", "gap", "ambiguous")}
    return (
        f"{len(r.docs)} documents: {n['contradiction']} contradictions, {n['gap']} gaps, "
        f"{n['ambiguous']} ambiguous ({len(r.dismissed)} suspicions dismissed); {links}"
        + (f"; {len(r.pictures)} picture{'s' * (len(r.pictures) != 1)} compared with the text" if r.pictures else "")
    )


def unread(r: Result) -> str:
    n = len(r.images)
    if r.pictures:
        return f"{n} image{'s' * (n != 1)} not checked"
    return f"{n} image{'s' * (n != 1)} not checked: charts, screenshots and diagrams saved as pictures are not read"


def accepted(r: Result) -> list[str]:
    return [f"{f.title}: " + ", ".join(r.place(e.doc, e.line) for e in f.evidence) for f in r.accepted] + [
        f"{r.place(b.doc, b.line)}: {b.target} ({b.reason})" for b in r.accepted_links
    ]


CAVEAT = "An empty report does not prove the documentation correct: contradictions can be missed."


def caveat(r: Result) -> str:
    if r.stats.get("compared") != "related excerpts":
        return CAVEAT
    return (
        f"{CAVEAT} The set was too large to compare everything with everything, so each document was compared "
        "with the most similar excerpts from the others."
    )


def unjudged(r: Result) -> str:
    n = len(r.unjudged)
    return f"{n} suspicion{'s' * (n != 1)} not judged, so {'they' if n != 1 else 'it'} can be wrong"


def text(r: Result, verbose: bool = False) -> str:
    out = []
    for f in r.findings:
        verdict, severity = icons(f)
        out.append(f"{verdict} {f.verdict.upper()} [{severity} {f.severity}] {f.title}  #{f.id}")
        for e in f.evidence:
            quote = "" if e.excerpt else f'  "{" ".join(e.quote.split())}"'
            out.append(f"  {'🖼️' if e.picture else '📄'} {place(r, e)}{quote}")
            out += [f"    {x}" for x in e.excerpt]
            if verbose:
                out += [f"      {x}" for x in e.rules]
        if verbose:
            out += [f"    {name}: {meaning}" for name, meaning in f.names.items()]
        out.append(f"  💬 {f.explanation}")
        if f.scenario:
            out.append("  🔎 Example case: " + ", ".join(f"{k} = {v}" for k, v in f.scenario.items()))
        out.append(f"  🔧 Fix: {f.suggestion}")
        out.append(f"  {basis_icon(f)} Basis: {basis(f)}\n")
    for b in r.links:
        out.append(f"🔗 BROKEN LINK {r.place(b.doc, b.line)}  {b.target} ({b.reason})")
    if r.links:
        out.append("")
    if r.unjudged:
        out.append(f"❔ {unjudged(r)}:")
        out += [f"  {', '.join(r.place(e.doc, e.line) for e in f.evidence)}: {f.reason}" for f in r.unjudged] + [""]
    if verbose and r.dismissed:
        out.append("Dismissed suspicions:")
        for f in r.dismissed:
            out.append(f"  {f.title}: " + ", ".join(r.place(e.doc, e.line) for e in f.evidence) + f" - {f.explanation}")
        out.append("")
    if verbose and (r.accepted or r.accepted_links):
        out.append("Accepted in the baseline:")
        out += [f"  {x}" for x in accepted(r)] + [""]
    if r.images:
        shown = r.images if verbose else r.images[:10]
        out.append(f"🖼️ {unread(r)}:")
        out += [f"  {r.place(doc, line)}  {target}" for doc, line, target in shown]
        if len(shown) < len(r.images):
            out.append(f"  and {len(r.images) - len(shown)} more (-v shows all)")
        out.append("")
    out += [f"⚠️ warning: {w}" for w in r.warnings]
    out += [f"{summary_icon(r)} {summary(r)}"] + ([] if r.links_only else [caveat(r)])
    return _printable("\n".join(out))


def _printable(text: str) -> str:
    """Quotes come from the documents, which must not be able to control the terminal."""
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", text)


def fenced(lines: list[str]) -> list[str]:
    """As a code block that nothing in the lines can end."""
    fence = "`" * max(3, 1 + max((len(x) for x in re.findall("`+", "\n".join(lines))), default=0))
    return [f"{fence}text", *lines, fence]


def markdown(r: Result, verbose: bool = False) -> str:
    out = ["# Documentation consistency report", "", f"{summary_icon(r)} {summary(r)}.", ""]
    out += [] if r.links_only else [f"_{caveat(r)}_", ""]
    out += [f"> ⚠️ Warning: {w}\n" for w in r.warnings]
    if len(r.findings) > 10:
        out += ["| | Finding | Severity | Place |", "|---|---|---|---|"]
        for i, f in enumerate(r.findings, 1):
            places = ", ".join(dict.fromkeys(r.place(e.doc, e.line) for e in f.evidence))
            cells = (x.replace("|", "\\|") for x in (f.title, f"{icons(f)[1]} {f.severity}", places))
            out.append(f"| {i} {icons(f)[0]} | {' | '.join(cells)} |")
        out.append("")
    for i, f in enumerate(r.findings, 1):
        verdict, severity = icons(f)
        out += [f"## {i}. {f.title}", ""]
        out += [f"{verdict} **{f.verdict.capitalize()}**, {severity} {f.severity} severity, `#{f.id}`", ""]
        for e in f.evidence:
            if e.excerpt:
                out += [f"{'🖼️' if e.picture else '📄'} `{place(r, e).replace('`', "'")}`", "", *fenced(e.excerpt), ""]
            else:
                quote = " ".join(e.quote.split()).replace("`", "'")
                out += [f'📄 `{r.place(e.doc, e.line)}`: "{quote}"', ""]
        out += [f"💬 {f.explanation}", ""]
        if f.scenario:
            out += ["🔎 Example case: " + ", ".join(f"`{k} = {v}`" for k, v in f.scenario.items()), ""]
        out += [f"🔧 **Fix:** {f.suggestion}", "", f"{basis_icon(f)} **Basis:** {basis(f)}", ""]
        rules = [f"statement {n}: {x}" for n, e in enumerate(f.evidence, 1) for x in e.rules]
        if rules:
            names = [f"{name}: {meaning}" for name, meaning in f.names.items()]
            logic = fenced([*rules, *([""] if names else []), *names])
            out += ["<details><summary>Logic used</summary>", "", *logic, "", "</details>", ""]
    if r.unjudged:
        out += ["## ❔ Suspicions not judged", "", f"{unjudged(r)}. Run the check again to have them judged.", ""]
        for f in r.unjudged:
            out += [f"- {f.reason}"]
            out += [
                f'  - `{r.place(e.doc, e.line)}`: "{" ".join(e.quote.split()).replace("`", chr(39))}"'
                for e in f.evidence
            ]
        out.append("")
    if r.links:
        out += ["## 🔗 Broken links", ""]
        out += [f"- `{r.place(b.doc, b.line)}`: `{b.target}` ({b.reason})" for b in r.links] + [""]
    if r.images:
        out += ["## 🖼️ Images not checked", "", f"{unread(r)}. Compare the important ones by hand.", ""]
        out += [f"- `{r.place(doc, line)}`: `{target}`" for doc, line, target in r.images] + [""]
    if verbose and r.dismissed:
        out += ["## Dismissed suspicions", ""]
        out += [
            f"- {f.title} (" + ", ".join(f"`{r.place(e.doc, e.line)}`" for e in f.evidence) + f"): {f.explanation}"
            for f in r.dismissed
        ] + [""]
    if verbose and (r.accepted or r.accepted_links):
        out += ["## Accepted in the baseline", ""] + [f"- {x}" for x in accepted(r)]
    return _printable("\n".join(out)).rstrip() + "\n"


def _plain(f: Finding) -> dict:
    d = {"id": f.id} | asdict(f)
    d["sources"] = sorted(f.sources)
    for e in d["evidence"]:
        del e["excerpt"]  # made of the documents, for people
        del e["image"]
        if not e["picture"]:
            del e["picture"]
    if not d["seen"]:
        del d["seen"]
    if not d["same_model"]:
        del d["same_model"]
    return d


def _in_sheets(r: Result, x):
    """With the sheet and its own row numbers, for everything that is in a spreadsheet."""
    if isinstance(x, list):
        return [_in_sheets(r, y) for y in x]
    if not isinstance(x, dict):
        return x
    x = {k: _in_sheets(r, v) for k, v in x.items()}
    if "doc" in x and "line" in x and (rows := r.doc(x["doc"]).rows):
        x["sheet"] = rows[x["line"] - 1][0]
        x |= {k: rows[x[k] - 1][1] for k in ("line", "end") if k in x}
    return x


def as_json(r: Result, verbose: bool = False) -> str:
    return json.dumps(
        {
            "summary": summary(r),
            "documents": [d.name for d in r.docs],
            "units": {d.name: d.unit for d in r.docs if d.unit != "line"},
            "findings": _in_sheets(r, [_plain(f) for f in r.findings]),
            "dismissed": _in_sheets(r, [_plain(f) for f in r.dismissed]),
            "not_judged": _in_sheets(r, [_plain(f) for f in r.unjudged]),
            "broken_links": [asdict(b) for b in r.links],
            "accepted": {
                "findings": _in_sheets(r, [_plain(f) for f in r.accepted]),
                "broken_links": [asdict(b) for b in r.accepted_links],
            },
            "claims": _in_sheets(r, [asdict(c) for c in r.claims]),
            "images_not_checked": {
                "summary": unread(r),
                "places": _in_sheets(r, [{"doc": d, "line": line, "target": target} for d, line, target in r.images]),
            }
            if r.images
            else None,
            "warnings": r.warnings,
            "stats": r.stats,
        },
        indent=2,
        ensure_ascii=False,
    )


def sarif(r: Result, verbose: bool = False) -> str:
    paths = {d.name: d.path.resolve() for d in r.docs if d.path}

    def holder(doc):
        """The mail that it was attached to, or else the document itself."""
        d = r.doc(doc)
        if d.path or d.url:
            return doc
        return next((x.name for x in r.docs if (x.path or x.url) and doc.startswith(f"{x.name}/")), doc)

    def uri(doc):  # code hosts expect paths relative to the repository, i.e. where the tool is run
        doc = holder(doc)
        p = paths.get(doc)
        if p is None:
            return doc
        return quote(os.fsencode(p.relative_to(Path.cwd()).as_posix())) if p.is_relative_to(Path.cwd()) else p.as_uri()

    def loc(doc, line, end=None, message=None):
        if r.doc(doc).unit != "line" or holder(doc) != doc:  # GitHub needs a line, so the text tells the place
            message = r.place(doc, line) + (f": {message}" if message else "")
            line = end = 1
        x = {
            "physicalLocation": {
                "artifactLocation": {"uri": uri(doc)},
                "region": {"startLine": line, "endLine": end or line},
            }
        }
        return x | ({"message": {"text": message}} if message else {})

    level = {"contradiction": "error", "gap": "warning", "ambiguous": "note"}
    results = []
    for f in r.findings:
        first, *rest = f.evidence
        own_line = r.doc(first.doc).unit == "line" and holder(first.doc) == first.doc
        where = "" if own_line else f"{r.place(first.doc, first.line)}: "
        results.append(
            {
                "ruleId": f.verdict,
                "level": level[f.verdict],
                "message": {"text": f"{where}{f.title}. {f.explanation} {f.suggestion} (#{f.id})"},
                "locations": [loc(first.doc, first.line, first.end)],
                "relatedLocations": [loc(e.doc, e.line, e.end, e.quote) for e in rest],
            }
        )
    results += [
        {
            "ruleId": "broken-link",
            "level": "warning",
            "message": {"text": f"{b.target}: {b.reason}"},
            "locations": [loc(b.doc, b.line)],
        }
        for b in r.links
    ]
    rules = [{"id": x} for x in (*level, "broken-link")]
    return json.dumps(
        {
            "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
            "version": "2.1.0",
            "runs": [
                {
                    "tool": {"driver": {"name": "docsistent", "rules": rules}},
                    "results": results,
                    "invocations": [
                        {
                            "executionSuccessful": not r.warnings,
                            "toolExecutionNotifications": [
                                {"level": "warning", "message": {"text": w}} for w in r.warnings
                            ]
                            + [
                                {
                                    "level": "note",
                                    "message": {"text": f"Suspicion that was not judged: {f.reason}"},
                                    "locations": [loc(e.doc, e.line, e.end, e.quote) for e in f.evidence],
                                }
                                for f in r.unjudged
                            ]
                            + (
                                [
                                    {
                                        "level": "note",
                                        "message": {"text": unread(r)},
                                        "locations": [loc(doc, line, message=target) for doc, line, target in r.images],
                                    }
                                ]
                                if r.images
                                else []
                            ),
                        }
                    ],
                }
            ],
        },
        indent=2,
    )


FORMATS = {"text": text, "md": markdown, "json": as_json, "sarif": sarif}


def is_report(content: str) -> bool:
    """Whether this was written by this program, so that a new report may replace it."""
    if content.startswith("# Documentation consistency report\n") or re.match(r'\{\s*"summary": "', content):
        return True
    if content.startswith("{"):
        return '"name": "docsistent"' in content[:500]
    # A text report ends with the summary. Documents can show one too, but not as their last words.
    lines = [x for x in content.splitlines() if x.strip()]
    end = lines[-2:] if lines and lines[-1].startswith(CAVEAT) else lines[-1:]
    return bool(end) and bool(
        re.match(r"(?:\W+ )?(?:\d+ documents: \d+ contradictions, |\d+ broken links in |links not checked)", end[0])
    )
