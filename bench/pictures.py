"""Score --images on documents made for it: does it notice when a picture contradicts the text, and only then?

usage: uv run --with matplotlib --with python-docx --with python-pptx python bench/pictures.py make     (free)
       uv run python bench/pictures.py wrong|right [--saved] [docsistent options]                       (costs money)

Every case is a document with one picture that matters, made twice. In "wrong" one sentence contradicts the picture,
in "right" it agrees. The pictures are the same, and every document also has the same logo.
With --saved only the answers of earlier runs are used, so nothing is paid.
"""

import io
import json
import sys
from pathlib import Path

import docsistent.cli as cli

HERE = Path(__file__).parent
WORK = HERE / "work" / "pictures"

# name: (format, kind, title, caption, text that is always there, sentence if wrong, sentence if right)
CASES = {
    "pump": (
        "pdf",
        "chart",
        "Pump P20 test report",
        "Figure 1: Measured pressure of the P20 against speed",
        "The P20 was tested with water at 20 degrees.",
        "At 3000 rpm the P20 reaches a pressure of 60 bar.",
        "At 3000 rpm the P20 reaches a pressure of roughly 41 bar.",
    ),
    "visitors": (
        "pptx",
        "chart",
        "Museum visitors",
        "Figure 1: Visitors of both museums per year",
        "Both museums are open all year.",
        "The number of visitors of the City Museum has fallen every year since 2021.",
        "The number of visitors of the City Museum has grown every year since 2021.",
    ),
    "budget": (
        "docx",
        "chart",
        "Budget of the association",
        "Figure 1: Share of each area in the budget of 2025",
        "The budget was approved in January.",
        "Events are the largest area of the budget of 2025.",
        "Staff is the largest area of the budget of 2025.",
    ),
    "login": (
        "docx",
        "diagram",
        "How the login works",
        "Figure 1: Steps of the login",
        "The login is the same on all devices.",
        "The login sends the code before it checks the password.",
        "The login checks the password before it sends the code.",
    ),
    "services": (
        "pdf",
        "diagram",
        "Architecture of the shop",
        "Figure 1: Services of the shop and who calls whom",
        "All services run in containers.",
        "The web server never talks to the database directly; every query goes through the order service.",
        "The web server calls the order service and also queries the database directly.",
    ),
    "bracket": (
        "pdf",
        "drawing",
        "Mounting bracket B7",
        "Figure 1: Dimensions of the bracket B7 in millimetres",
        "The bracket is made of steel.",
        "The bracket B7 is 120 mm wide and has four holes.",
        "The bracket B7 is 140 mm wide and has two holes.",
    ),
    "tank": (
        "pptx",
        "drawing",
        "Water tank",
        "Figure 1: Connections of the tank",
        "The tank holds 300 litres.",
        "Connect the inlet at the bottom of the tank and the overflow at the top.",
        "Connect the inlet at the top of the tank and the drain at the bottom.",
    ),
    "settings": (
        "docx",
        "screenshot",
        "Backup settings",
        "Figure 1: The backup page after a new installation",
        "Open Settings and choose Backup.",
        "After a new installation, automatic backup is switched on and keeps 30 copies.",
        "After a new installation, automatic backup is switched off and 14 copies are kept.",
    ),
    "export": (
        "pptx",
        "screenshot",
        "Exporting a report",
        # A trap: the figure shows a file name, but only as an example.
        "Figure 1: An example of the export window with a file name filled in",
        "The export window has a field for the file name.",
        "The export window offers the formats PDF, Word and HTML.",
        "The file name is empty when the export window opens, and the format is PDF or CSV.",
    ),
    "campus": (
        "pdf",
        "map",
        "Finding your way",
        "Figure 1: Map of the campus, north is up",
        "The campus is open from 7 to 22.",
        "The library is west of the main gate.",
        "The library is east of the main gate.",
    ),
}


# --- making the documents ------------------------------------------------


def draw(name, ax):
    from matplotlib.patches import Circle, FancyArrowPatch, Rectangle

    def box(x, y, text, w=2.4, h=1, color="white"):
        ax.add_patch(Rectangle((x - w / 2, y - h / 2), w, h, facecolor=color, edgecolor="black"))
        ax.text(x, y, text, ha="center", va="center", fontsize=9)

    def arrow(a, b, style="-|>"):
        ax.add_patch(FancyArrowPatch(a, b, arrowstyle=style, mutation_scale=14, color="black", shrinkA=0, shrinkB=0))

    def canvas(w, h):
        ax.set_xlim(0, w)
        ax.set_ylim(0, h)
        ax.axis("off")

    if name == "pump":
        ax.plot([0, 1000, 2000, 3000], [0, 10, 25, 40], "o-")
        ax.set(xlabel="Speed (rpm)", ylabel="Pressure (bar)", ylim=(0, 70))
        ax.grid(True)
    elif name == "visitors":
        years = ["2021", "2022", "2023", "2024"]
        ax.plot(years, [20, 32, 45, 60], "o-", color="tab:green", label="City Museum")
        ax.plot(years, [55, 48, 41, 30], "s--", color="tab:red", label="Railway Museum")
        ax.set(xlabel="Year", ylabel="Visitors (thousands)", ylim=(0, 70))
        ax.legend()
    elif name == "budget":
        bars = ax.bar(["Staff", "Events", "Rent", "Other"], [45, 25, 20, 10])
        ax.bar_label(bars, fmt="%d %%")
        ax.set(ylabel="Share of the budget (%)", ylim=(0, 55))
    elif name == "login":
        canvas(12, 3)
        steps = ["Enter name\nand password", "Check\npassword", "Send code", "Check code"]
        for i, text in enumerate(steps):
            box(1.5 + 3 * i, 1.5, text, h=1.2)
            if i:
                arrow((3 * i - 0.3, 1.5), (0.3 + 3 * i, 1.5))
    elif name == "services":
        canvas(10, 6)
        box(2, 3, "Web server")
        box(7.5, 4.8, "Order service")
        box(7.5, 1.2, "Database", color="lightgrey")
        arrow((3.2, 3.3), (6.3, 4.8))
        arrow((3.2, 2.7), (6.3, 1.2))
        arrow((7.5, 4.3), (7.5, 1.7))
    elif name == "bracket":
        canvas(18, 10)
        ax.set_aspect("equal")
        ax.add_patch(Rectangle((2, 3), 14, 5, fill=False, linewidth=1.5))
        for x in (4, 14):
            ax.add_patch(Circle((x, 5.5), 0.6, fill=False, linewidth=1.5))
        arrow((2, 1.6), (16, 1.6), "<|-|>")
        ax.text(9, 1.9, "140", ha="center")
        arrow((1.2, 3), (1.2, 8), "<|-|>")
        ax.text(0.3, 5.5, "50", va="center")
        arrow((4, 9), (14, 9), "<|-|>")
        ax.text(9, 9.2, "100", ha="center")
    elif name == "tank":
        canvas(12, 8)
        ax.add_patch(Rectangle((4, 1.5), 4, 5, facecolor="aliceblue", edgecolor="black"))
        for y, text, side in ((6, "Inlet", 0), (5, "Overflow", 1), (2, "Drain", 1)):
            a, b = ((2.5, y), (4, y)) if side == 0 else ((8, y), (9.5, y))
            arrow(a, b)
            ax.text(a[0] - 0.2 if side == 0 else b[0] + 0.2, y, text, va="center", ha="left" if side else "right")
    elif name == "settings":
        canvas(12, 7)
        ax.add_patch(Rectangle((0.3, 0.3), 11.4, 6.4, facecolor="whitesmoke", edgecolor="grey"))
        ax.add_patch(Rectangle((0.3, 5.9), 11.4, 0.8, facecolor="steelblue"))
        ax.text(0.6, 6.3, "Settings > Backup", color="white", va="center", weight="bold")
        ax.text(1, 4.8, "Automatic backup", va="center")
        ax.add_patch(Rectangle((8, 4.5), 1.4, 0.6, facecolor="lightgrey", edgecolor="grey"))
        ax.add_patch(Circle((8.35, 4.8), 0.24, facecolor="white", edgecolor="grey"))
        ax.text(9.7, 4.8, "Off", va="center")
        ax.text(1, 3.5, "Copies to keep", va="center")
        ax.add_patch(Rectangle((8, 3.2), 1.6, 0.6, facecolor="white", edgecolor="grey"))
        ax.text(8.8, 3.5, "14", va="center", ha="center")
        box(9.8, 1.2, "Save", 2, 0.8, "lightgrey")
    elif name == "export":
        canvas(12, 7)
        ax.add_patch(Rectangle((0.3, 0.3), 11.4, 6.4, facecolor="whitesmoke", edgecolor="grey"))
        ax.text(0.8, 6.1, "Export report", weight="bold")
        ax.text(0.8, 4.9, "File name", va="center")
        ax.add_patch(Rectangle((3.5, 4.55), 6, 0.7, facecolor="white", edgecolor="grey"))
        ax.text(3.7, 4.9, "sales-march", va="center")
        ax.text(0.8, 3.4, "Format", va="center")
        for x, text, on in ((3.8, "PDF", True), (6.3, "CSV", False)):
            ax.add_patch(Circle((x, 3.4), 0.25, facecolor="white", edgecolor="black"))
            if on:
                ax.add_patch(Circle((x, 3.4), 0.12, facecolor="black"))
            ax.text(x + 0.4, 3.4, text, va="center")
        box(7.4, 1.2, "Cancel", 2, 0.8, "white")
        box(10, 1.2, "Export", 2, 0.8, "lightgrey")
    elif name == "campus":
        canvas(12, 8)
        ax.add_patch(Rectangle((0.3, 0.3), 11.4, 7.4, facecolor="honeydew", edgecolor="black"))
        ax.plot([0.3, 11.7], [2.4, 2.4], color="grey", linewidth=6)
        box(5, 1.2, "Main gate")
        box(9.8, 1.2, "Library")
        box(3, 5.5, "Canteen")
        box(8.5, 5.5, "Lecture hall", 3)
        arrow((11, 6.2), (11, 7.3))
        ax.text(11, 5.9, "N", ha="center", va="center", weight="bold")


def picture(paint, size=(6.4, 3.8)):
    import matplotlib.pyplot as plt

    f = plt.figure(figsize=size)
    paint(f.add_axes([0.13, 0.17, 0.82, 0.76]))
    out = io.BytesIO()
    f.savefig(out, format="png", dpi=130)
    plt.close(f)
    out.seek(0)
    return out


def logo(ax):
    from matplotlib.patches import Circle

    ax.set(xlim=(0, 4), ylim=(0, 1))
    ax.axis("off")
    ax.add_patch(Circle((0.5, 0.5), 0.4, color="orange"))
    ax.text(1.1, 0.5, "ACME", va="center", weight="bold")


def make():
    import docx
    import matplotlib
    from pptx import Presentation
    from pptx.util import Inches

    matplotlib.use("pdf")
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages

    for version in ("wrong", "right"):
        folder = WORK / version
        folder.mkdir(parents=True, exist_ok=True)
        for name, (kind, _, title, caption, common, wrong, right) in CASES.items():
            said, path = wrong if version == "wrong" else right, folder / f"{name}.{kind}"
            if kind == "pdf":  # the figure is drawn on the page, not an image in it
                with PdfPages(path) as pdf:
                    f = plt.figure(figsize=(8.27, 11.69))
                    logo(f.add_axes([0.7, 0.93, 0.2, 0.04]))
                    f.text(0.1, 0.88, title, size=18)
                    f.text(0.1, 0.84, common, size=11)
                    f.text(0.1, 0.81, said, size=11 if len(said) < 80 else 9)
                    draw(name, f.add_axes([0.17, 0.46, 0.68, 0.29]))
                    f.text(0.1, 0.4, caption, size=10)
                    pdf.savefig(f)
                    plt.close(f)
            elif kind == "docx":
                d = docx.Document()
                d.add_picture(picture(logo, (1.6, 0.5)))
                d.add_heading(title, 1)
                d.add_paragraph(common)
                d.add_paragraph(said)
                d.add_picture(picture(lambda ax, n=name: draw(n, ax)), width=docx.shared.Inches(5.5))
                d.add_paragraph(caption, style="Caption")
                d.save(path)
            else:
                p = Presentation()
                s = p.slides.add_slide(p.slide_layouts[5])
                s.shapes.title.text = title
                s.shapes.add_picture(picture(logo, (1.6, 0.5)), Inches(8), Inches(0.1))
                for top, text in ((1.4, common), (1.8, said), (6.6, caption)):
                    s.shapes.add_textbox(Inches(0.6), Inches(top), Inches(8.6), Inches(0.4)).text_frame.text = text
                s.shapes.add_picture(picture(lambda ax, n=name: draw(n, ax)), Inches(1.4), Inches(2.6), Inches(6.4))
                p.save(path)
    print(f"{len(CASES)} documents in two versions in {WORK}")


# --- scoring -------------------------------------------------------------


def score(version: str, options: list[str]) -> None:
    saved = "--saved" in options
    options = [x for x in options if x != "--saved"] + (["--max-calls", "0"] if saved else [])
    out = WORK / f"{version}.json"
    out.unlink(missing_ok=True)
    usual = [
        "--images",
        "--no-gitignore",
        "--format",
        "json",
        "--fail-on",
        "never",
        "--cache-dir",
        str(WORK / "answers"),
    ]
    cli.main([str(WORK / version), "-o", str(out), *usual, *options])
    if not out.exists() or not out.stat().st_size:
        raise SystemExit("the check did not finish")
    data = json.loads(out.read_text(encoding="utf-8"))
    if data["warnings"]:
        raise SystemExit("some calls failed, so there is no valid score:\n" + "\n".join(data["warnings"]))
    found = {name: [] for name in CASES}
    for f in data["findings"]:
        for doc in {e["doc"] for e in f["evidence"]}:
            found[doc.split(".")[0]].append(f)
    for name, (kind, what, *_) in CASES.items():
        print(f"  {name:9} {kind:5} {what:11}", "" if found[name] else "nothing reported")
        for f in found[name]:
            print(f"      {f['verdict']} [{f['severity']}] {f.get('seen') or 'text only'}: {f['title']}")
    right = [name for name in CASES if any(f.get("seen") for f in found[name])]
    sure = [name for name in right if any(f.get("seen") == "confirmed" for f in found[name])]
    what = "contradictions found" if version == "wrong" else "documents with a false alarm"
    print(f"{what}: {len(right)} of {len(CASES)}, {len(sure)} of them confirmed by a second look")
    print("not checked:", data["images_not_checked"] and [x["target"] for x in data["images_not_checked"]["places"]])
    print({k: data["stats"].get(k) for k in ("calls", "cached_calls", "cost_by_stage")})


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    command, *rest = sys.argv[1:] or [""]
    if command == "make":
        make()
    elif command in ("wrong", "right"):
        score(command, rest)
    else:
        raise SystemExit(__doc__)
