"""Check what becomes of the tables in PDF files. Free: no model is asked.

usage: python bench/tables.py [--show] [words of the names of the cases]

The same kinds of tables that manuals have are printed by a browser (Edge or Chrome) and by LaTeX, whichever are
installed, and converted as docsistent does. As the content is known, each value can be looked up:

right    in the row of its name and the column of its title
loose    beside its name, but not in a table: a reader can still tell what belongs together
wrong    in another column or row, or changed: a model would read a wrong value
lost     nowhere near its name, so nothing can be concluded from it

--show prints what each table is converted to.
"""

import html
import re
import shutil
import subprocess
import sys
import tempfile
from itertools import pairwise
from pathlib import Path

from docsistent.formats.pdf import PDF

WORK = Path(__file__).parent / "work" / "tables"
EDGE = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
INTRO = "The program reads these settings when it starts, and a wrong value stops it with a message."

SETTINGS = [
    ["Setting", "Default", "Minimum", "Maximum", "Unit"],
    ["connect_timeout", "30", "1", "600", "s"],
    ["read_timeout", "60", "5", "900", "s"],
    ["max_retries", "3", "0", "10", "times"],
    ["pool_size", "16", "2", "256", "threads"],
    ["buffer_limit", "64", "8", "512", "MB"],
    ["idle_period", "120", "10", "3600", "s"],
]
SPARSE = [
    ["Setting", "Windows", "Linux", "macOS"],
    ["max_files", "", "1024", "256"],
    ["max_path", "260", "4096", ""],
    ["cache_days", "", "", "30"],
    ["log_level", "2", "", "4"],
    ["max_users", "20", "50", "10"],
]
LONG = [
    ["Setting", "Meaning", "Default"],
    ["connect_timeout", "How long the program waits for the server to accept a connection before it gives up and "
     "tries the next address in the list", "30 s"],
    ["max_retries", "How often a request is sent again after the server answered that it is busy, not counting the "
     "first time", "3"],
    ["keep_alive", "Whether a connection stays open when a request is finished, so that the next one starts faster",
     "yes"],
]  # fmt: skip
# None: the cell above goes on. In a header: the cell to the left goes on.
GROUPS = [
    ["Model", "Mode", "Power", "Weight"],
    ["A100", "eco", "40 W", "12 kg"],
    [None, "full", "90 W", None],
    ["B200", "eco", "55 W", "19 kg"],
    [None, "full", "130 W", None],
]
MANY = [["Code", "Limit", "Delay"]] + [[f"E{n}", str(n * 7), f"{n * 3} ms"] for n in range(101, 181)]
# What is written small and high in the table, and how it may be written in text.
SMALL = {"30¹": "30<sup>1</sup>", "10⁵ Pa": "10<sup>5</sup> Pa", "50²": "50<sup>2</sup>"}
NOTES = [
    ["Setting", "Normal", "Longest"],
    ["connect_timeout", "30¹", "90"],
    ["test_pressure", "10⁵ Pa", "50²"],
]
SIGNS = [
    ["Quantity", "Low", "High"],
    ["Temperature", "−40 °C", "+85 °C"],
    ["Voltage", "1.8 V", "3.6 V"],
    ["Cycles", "10 000", "1 000 000"],
    ["Accuracy", "±0.5 %", "≤ 2 %"],
]


def cells(rows, style="", header=True, before="", after=INTRO):
    """A page with a table for the browser."""
    out = []
    for i, row in enumerate(rows):
        line = ""
        for j, x in enumerate(row):
            if x is None:
                continue
            down = next((k for k in range(i + 1, len(rows) + 1) if k == len(rows) or rows[k][j] is not None), i + 1)
            span = f' rowspan="{down - i}"' if down - i > 1 else ""
            tag = "th" if i == 0 else "td"
            line += f"<{tag}{span}>{SMALL.get(x) or html.escape(x)}</{tag}>"
        out.append(f"<tr>{line}</tr>")
    head = f"<thead>{out[0]}</thead>" if header else out[0]
    table = f"<table>{head}<tbody>{''.join(out[1:])}</tbody></table>"
    return page(f"<h1>Settings</h1><p>{INTRO}</p>{before}{table}<p>{after}</p>", style)


def page(body, style=""):
    return f"<!DOCTYPE html><meta charset=utf-8><style>{PLAIN}{style}</style>{body}"


SPANNED = [
    ["Setting", "Default Windows", "Default Linux", "Unit"],
    ["connect_timeout", "30", "45", "s"],
    ["pool_size", "16", "32", "threads"],
    ["buffer_limit", "64", "128", "MB"],
]


def spanned(style=""):
    head = "<tr><th rowspan=2>Setting</th><th colspan=2>Default</th><th rowspan=2>Unit</th></tr>"
    head += "<tr><th>Windows</th><th>Linux</th></tr>"
    body = "".join(f"<tr>{''.join(f'<td>{x}</td>' for x in row)}</tr>" for row in SPANNED[1:])
    return page(f"<h1>Settings</h1><p>{INTRO}</p><table>{head}{body}</table><p>{INTRO}</p>", style)


PLAIN = "body{font:11pt Arial}table{border-collapse:collapse;margin:12pt 0}td,th{padding:3pt 9pt;text-align:left}"
RULED = "td,th{border:1px solid #444}"
LINES = "thead{border-top:2px solid;border-bottom:1px solid}tbody{border-bottom:2px solid}"
ZEBRA = "tr:nth-child(even){background:#e4e8ee}th{background:#345;color:#fff}"
RIGHT = "td:not(:first-child),th:not(:first-child){text-align:right}"
WIDE = "table{width:100%}"
COLUMNS = "body{columns:2;font-size:9pt}table{font-size:8pt}td,th{padding:2pt 4pt}"

BROWSER = {
    "ruled": (SETTINGS, cells(SETTINGS, RULED)),
    "lines above and below": (SETTINGS, cells(SETTINGS, LINES)),
    "no lines": (SETTINGS, cells(SETTINGS)),
    "no lines, wide, numbers to the right": (SETTINGS, cells(SETTINGS, WIDE + RIGHT)),
    "shaded rows": (SETTINGS, cells(SETTINGS, ZEBRA)),
    "empty cells, ruled": (SPARSE, cells(SPARSE, RULED)),
    "empty cells, lines above and below": (SPARSE, cells(SPARSE, LINES)),
    "empty cells, no lines": (SPARSE, cells(SPARSE)),
    "empty cells, shaded rows": (SPARSE, cells(SPARSE, ZEBRA)),
    "long texts, ruled": (LONG, cells(LONG, RULED + "table{width:420pt}")),
    "long texts, lines above and below": (LONG, cells(LONG, LINES + "table{width:420pt}")),
    "long texts, no lines": (LONG, cells(LONG, "table{width:420pt}")),
    "long texts, centred rows": (LONG, cells(LONG, RULED + "table{width:420pt}td{vertical-align:middle}")),
    "joined cells, ruled": (GROUPS, cells(GROUPS, RULED)),
    "joined cells at the top, ruled": (GROUPS, cells(GROUPS, RULED + "td{vertical-align:top}")),
    "joined cells, no lines": (GROUPS, cells(GROUPS, "td{vertical-align:top}")),
    "over pages, title repeated": (MANY, cells(MANY, RULED)),
    "over pages, title once": (MANY, cells(MANY, RULED, header=False)),
    "over pages, no lines, title repeated": (MANY, cells(MANY)),
    "over pages, no lines, title once": (MANY, cells(MANY, header=False)),
    "title above two columns, ruled": (SPANNED, spanned(RULED)),
    "title above two columns, no lines": (SPANNED, spanned()),
    "raised numbers, ruled": (NOTES, cells(NOTES, RULED)),
    "raised numbers, no lines": (NOTES, cells(NOTES)),
    "signs and units, ruled": (SIGNS, cells(SIGNS, RULED)),
    "signs and units, no lines": (SIGNS, cells(SIGNS)),
    "page in two columns, ruled": (SETTINGS, cells(SETTINGS, COLUMNS + RULED, after=f"{INTRO} " * 30)),
    "page in two columns, no lines": (SETTINGS, cells(SETTINGS, COLUMNS, after=f"{INTRO} " * 30)),
}


def latex(rows, rules, form):
    def tex(x):
        x = "" if x is None else x
        x = x.replace("¹", r"\textsuperscript{1}").replace("²", r"\textsuperscript{2}").replace("⁵", r"$^5$")
        x = x.replace("−", "$-$").replace("±", r"$\pm$").replace("≤", r"$\leq$").replace("°", r"$^\circ$")
        return re.sub(r"([_%])", r"\\\1", x)

    lines = [" & ".join(map(tex, row)) + r" \\" for row in rows]
    top, middle, bottom = {"all": (r"\hline",) * 3, "few": (r"\toprule", r"\midrule", r"\bottomrule")}[rules]
    between = f"{middle}\n" if rules == "all" else ""
    table = f"{top}\n{lines[0]}\n{middle}\n" + f"\n{between}".join(lines[1:]) + f"\n{bottom}"
    return (
        r"\documentclass[11pt]{article}\usepackage{booktabs,longtable}\begin{document}"
        rf"\section{{Settings}}{INTRO}\par\begin{{longtable}}{{{form}}}{table}\end{{longtable}}{INTRO}\end{{document}}"
    )


LATEX = {
    "LaTeX, ruled": (SETTINGS, latex(SETTINGS, "all", "|l|r|r|r|l|")),
    "LaTeX, booktabs": (SETTINGS, latex(SETTINGS, "few", "lrrrl")),
    "LaTeX, empty cells, ruled": (SPARSE, latex(SPARSE, "all", "|l|r|r|r|")),
    "LaTeX, empty cells, booktabs": (SPARSE, latex(SPARSE, "few", "lrrr")),
    "LaTeX, long texts, booktabs": (LONG, latex(LONG, "few", "lp{7cm}l")),
    "LaTeX, long texts, ruled": (LONG, latex(LONG, "all", "|l|p{7cm}|l|")),
    "LaTeX, joined cells, booktabs": (GROUPS, latex(GROUPS, "few", "llrr")),
    "LaTeX, over pages": (MANY, latex(MANY, "few", "lrr")),
    "LaTeX, raised numbers": (NOTES, latex(NOTES, "few", "lrr")),
    "LaTeX, signs and units": (SIGNS, latex(SIGNS, "few", "lrr")),
}


def plain(x: str) -> str:
    """Without what only changes the look. Raised digits are kept apart from others."""
    x = re.sub(r"<sup>(.*?)</sup>|\^(\d)", lambda m: "^" + (m[1] or m[2]), x)
    x = x.translate({ord("¹"): "^1", ord("²"): "^2", ord("⁵"): "^5", ord("−"): "-", ord("–"): "-"})
    x = re.sub(r"(?<=[a-z])- ?(?=[a-z])", "", x)  # a word that was divided at the end of a line
    x = x.replace(r"^{\circ}", "°").replace(r"\leq", "≤").replace("$", "")
    return re.sub(r"[\s*`\\_]|</?(?:br|u)>", "", x).lower()


def score(rows: list[list[str | None]], lines: list[str]) -> dict[str, int]:
    """What became of each value."""
    full = [list(row) for row in rows]
    for above, row in pairwise(full):
        row[:] = [a if x is None else x for a, x in zip(above, row, strict=True)]
    tables, now = [], []
    for x in [*lines, ""]:
        if x.lstrip().startswith("|"):
            parts = [plain(c) for c in re.split(r"(?<!\\)\|", x.strip().strip("|") + " ")]
            if not all(re.fullmatch(r":?-+:?", c) for c in parts):
                if now and parts and not parts[0] and now[-1][0].strip("?"):  # below the name of its group
                    parts[0] = "?" + now[-1][0].strip("?")
                now.append(parts)
        elif x.strip() and now:
            tables.append(now)
            now = []
    tables += [now] if now else []
    count = dict.fromkeys(("right", "loose", "wrong", "lost"), 0)
    # Names that occur once find the row; otherwise the first two cells do.
    names = [plain(r[0]) for r in full[1:]]
    keys = [0] if len(set(names)) == len(names) else [0, 1]
    titles = [plain(x) for x in full[0]]
    for row, given in zip(full[1:], rows[1:], strict=True):
        name = [plain(row[k]) for k in keys]

        def named(r, name=name):
            return len(r) > max(keys) and [r[k].strip("?") for k in keys] == name

        place = next(((t, i) for t in tables for i, r in enumerate(t) if named(r)), None)
        for j in range(len(keys), len(row)):
            value = plain(row[j])
            if place:
                table, i = place
                # The title of a table that goes on over the page is the one of the page before.
                head = next((r for t in [table, *tables] for r in t if r == titles), None)
                lower = not head and next(
                    (r for r in table if all(map(str.endswith, titles, [x or "?" for x in r]))), None
                )
                head = head or lower
                at = j if head else None
                got = table[i][at] if at is not None and at < len(table[i]) else None
                if got == value:
                    partly = lower and lower[at] != titles[j]  # without the upper title
                    count["loose" if table[i][0][:1] == "?" or partly else "right"] += 1
                elif value and given[j] is None and got == "":
                    count["loose"] += 1  # an empty cell below the value of its group
                else:
                    count["wrong" if got or value in table[i] or not value else "lost"] += 1
            elif value:
                beside = any(
                    all(x in plain(line) for x in name) and value in plain(line).split(name[0])[-1] for line in lines
                )
                count["loose" if beside else "lost"] += 1
    return count


def printed(name: str, source: str) -> bytes | None:
    """The PDF, or None if there is no program for it."""
    WORK.mkdir(parents=True, exist_ok=True)
    out = WORK / (re.sub(r"\W+", "-", name) + ".pdf")
    if source.startswith("<"):
        found = next(filter(None, map(shutil.which, ("msedge", "chrome", "chromium", "google-chrome"))), None)
        program = str(EDGE) if EDGE.exists() else found
        if not program:
            return None
        page = out.with_suffix(".html")
        page.write_text(source, encoding="utf-8")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
            options = ["--headless", "--disable-gpu", f"--user-data-dir={profile}", "--no-pdf-header-footer"]
            subprocess.run([program, *options, f"--print-to-pdf={out}", page.as_uri()], capture_output=True, timeout=90)
    else:
        if not shutil.which("pdflatex"):
            return None
        out.with_suffix(".tex").write_text(source, encoding="utf-8")
        for _ in range(2):  # the widths of the columns are known after the first time
            subprocess.run(
                ["pdflatex", "-interaction=nonstopmode", out.with_suffix(".tex").name],
                cwd=WORK, capture_output=True, timeout=300,
            )  # fmt: skip
    return out.read_bytes()


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    words = [x for x in sys.argv[1:] if x != "--show"]
    total = dict.fromkeys(("right", "loose", "wrong", "lost"), 0)
    print(f"{'':42}" + "".join(f"{x:>7}" for x in total))
    for name, (rows, source) in (BROWSER | LATEX).items():
        if not all(x in name for x in words):
            continue
        body = printed(name, source)
        if body is None:
            print(f"{name:42} no program to make it")
            continue
        lines = PDF.read(body).lines
        count = score(rows, lines)
        for k, n in count.items():
            total[k] += n
        print(f"{name:42}" + "".join(f"{n or '':>7}" for n in count.values()))
        if "--show" in sys.argv:
            print("\n".join(f"    {x}" for x in lines))
    print(f"{'all':42}" + "".join(f"{n:>7}" for n in total.values()))


if __name__ == "__main__":
    main()
