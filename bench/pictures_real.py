"""Score --images on real pictures, with claims about them that were judged right or wrong by other people.

usage: uv run --with python-docx python bench/pictures_real.py make                                 (free, downloads)
       uv run python bench/pictures_real.py charts|new-charts|diagrams|screens [--saved] [docsistent options]  (paid)

charts    figures of scientific papers, with claims by experts, one version of each right and one wrong (SciVer)
new-charts  40 more of them, that were not looked at before the last changes to the program
diagrams  figures of school books, with questions, the right answer and wrong ones (AI2D)
screens   screens of Android apps, with questions and answers by people (ScreenQA). A wrong answer is the one that
          belongs to another screen for the same question

A random choice that is always the same takes 40 pictures of each kind. Half of them get a right claim, half a wrong
one, each in a Word document of its own. All 40 are checked together. With --saved nothing is paid.

All of one kind cost $2 to $5 at list price. For a quick look, --first 10 takes only ten documents, and
--model claude-sonnet-5-6 is cheaper than the usual model. The published results are of all 40 with the usual models.
"""

import ast
import hashlib
import io
import json
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import docsistent.cli as cli

WORK = Path(__file__).parent / "work" / "others"
EACH = 20  # right and wrong ones
FILES = "https://huggingface.co/datasets/chengyewang/SciVer/resolve/5695ac384d247ae5df2a7b73568dc63d189296b0/"
ROWS = "https://datasets-server.huggingface.co/rows?"


def fetch(url: str) -> bytes:
    """A file or an answer of the server. Each is downloaded once."""
    lasting = url if url.startswith(ROWS) else url.split("?")[0]  # the rest is a signature that expires
    path = WORK / "data" / hashlib.sha256(lasting.encode()).hexdigest()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        for pause in (5, 20, 60, 120, 0):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})) as r:
                    path.write_bytes(r.read(30_000_000))
                break
            except urllib.error.HTTPError as e:
                if e.code not in (429, 500, 502, 503) or not pause:
                    raise
                time.sleep(pause)
    return path.read_bytes()


def rows(dataset: str, offset: int, number: int) -> list[dict]:
    query = {"dataset": dataset, "config": "default", "split": "test", "offset": offset, "length": number}
    return [x["row"] for x in json.loads(fetch(ROWS + urllib.parse.urlencode(query)))["rows"]]


def plain(text: str) -> str:
    return " ".join(re.sub(r"\W+", " ", str(text).lower()).split())


# Each gives (picture, caption, claim if right, claim if wrong), as many as are asked for.


def charts(pick: random.Random, number: int, skip: int = 0):
    data = json.loads(fetch(FILES + "testset.json"))
    # The other claims need several figures, or knowledge about the subject.
    data = [x for x in data if x["claim_type"] == "direct" and x["type"] == "chart"]
    pick.shuffle(data)
    seen = set()
    for x in data:
        if x["paperid"] in seen or len(seen) == skip + number:
            continue
        seen.add(x["paperid"])
        if len(seen) <= skip:
            continue
        paper = json.loads(fetch(FILES + "papers/" + x["paper_path"].rsplit("/", 1)[-1]))
        figure = paper["image_paths"][str(x["item"])]
        image = fetch(FILES + "images/" + urllib.parse.quote(x["image_path"].rsplit("/", 1)[-1]))
        yield image, " ".join(figure["caption"].split()), x["origin_statement"], x["perturbed_statement"]


def diagrams(pick: random.Random, number: int):
    vague = re.compile(r"\b(all|none|both|neither) of\b|cannot|not enough|^(both|none|all)\b", re.I)
    for offset in pick.sample(range(0, 3000), number * 2):
        if number == 0:
            break
        x = rows("lmms-lab-encoder/ai2d", offset, 1)[0]
        options, answer = ast.literal_eval(str(x["options"])), int(x["answer"])
        if any(vague.search(o) for o in options) or len(set(map(plain, options))) < len(options):
            continue
        number -= 1
        wrong = pick.choice([o for n, o in enumerate(options) if n != answer])
        ask = x["question"].strip()
        yield fetch(x["image"]["src"]), "Diagram", f"{ask} Answer: {options[answer]}", f"{ask} Answer: {wrong}"


def screens(pick: random.Random, number: int):
    # Neighbouring questions are often about the same screen, so many places are needed.
    same: dict[str, list[dict]] = {}
    images = {}
    for offset in pick.sample(range(0, 8300, 100), 30):
        for x in rows("bevaya/RICO-ScreenQA-Short", offset, 100):
            answers = ast.literal_eval(str(x["ground_truth"]))
            if "<no answer>" not in answers:
                same.setdefault(x["question"].strip(), []).append(x | {"answers": answers})
                images[x["screen_id"]] = x["image"]["src"]
    questions = sorted(q for q, found in same.items() if len(found) > 1)
    pick.shuffle(questions)
    used = set()
    for q in questions:
        x, *others = pick.sample(same[q], len(same[q]))
        mine = {plain(a) for a in x["answers"]}
        # An answer inside another one, such as 5 and 5:30, may not be wrong.
        others = [o for o in others if not any(plain(a) in m or m in plain(a) for a in o["answers"] for m in mine)]
        if not others or x["screen_id"] in used or len(used) == number:
            continue
        used.add(x["screen_id"])
        yield (
            fetch(images[x["screen_id"]]),
            "Screen of the app",
            f"{q} Answer: {x['answers'][0]}",
            f"{q} Answer: {others[0]['answers'][0]}",
        )


def new_charts(pick: random.Random, number: int):
    pick.seed("docsistent charts")  # the same order, but the next ones
    pick.sample([True, False] * EACH, 2 * EACH)
    return charts(pick, number, skip=number)


KINDS = {"charts": charts, "new-charts": new_charts, "diagrams": diagrams, "screens": screens}


def make() -> None:
    import docx

    for kind, source in KINDS.items():
        folder = WORK / kind
        folder.mkdir(parents=True, exist_ok=True)
        pick = random.Random(f"docsistent {kind}")
        wrong = pick.sample([True, False] * EACH, 2 * EACH)
        key = {}
        for n, (image, caption, good, bad) in enumerate(source(pick, 2 * EACH), 1):
            name = f"{kind[:-1]}-{n:02}"
            d = docx.Document()
            d.add_heading(f"{kind[:-1].capitalize()} {n}", 1)
            d.add_paragraph(bad if wrong[n - 1] else good)
            d.add_picture(io.BytesIO(image), width=docx.shared.Inches(5))
            d.add_paragraph(f"Figure {n}: {caption}", style="Caption")
            d.save(folder / f"{name}.docx")
            key[name] = {"wrong": wrong[n - 1], "claim": bad if wrong[n - 1] else good, "truth": good}
        (WORK / f"{kind}.key.json").write_text(json.dumps(key, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"{kind}: {len(key)} documents, {sum(k['wrong'] for k in key.values())} of them with a wrong claim")


def score(kind: str, options: list[str]) -> None:
    saved = "--saved" in options
    options = [x for x in options if x != "--saved"] + (["--max-calls", "0"] if saved else [])
    key = json.loads((WORK / f"{kind}.key.json").read_text(encoding="utf-8"))
    sources = [str(WORK / kind)]  # the saved answers are for the names that this gives
    if "--first" in options:
        at = options.index("--first")
        key = dict(list(key.items())[: int(options[at + 1])])
        del options[at : at + 2]
        sources = [str(WORK / kind / f"{name}.docx") for name in key]
    out = WORK / f"{kind}.json"
    out.unlink(missing_ok=True)
    usual = ["--images", "--no-gitignore", "--format", "json", "--fail-on", "never", "-o", str(out)]
    cli.main([*sources, *usual, "--cache-dir", str(WORK / "answers"), *options])
    if not out.exists() or not out.stat().st_size:
        raise SystemExit("the check did not finish")
    data = json.loads(out.read_text(encoding="utf-8"))
    if data["warnings"]:
        raise SystemExit("some calls failed, so there is no valid score:\n" + "\n".join(data["warnings"]))
    found = {name: [] for name in key}
    for f in data["findings"]:
        docs = {Path(e["doc"]).stem for e in f["evidence"]}
        if f.get("seen") and len(docs) == 1:
            found[docs.pop()].append(f)
        else:
            print(f"  not counted, as it is not about one picture and its claim: {f['title']}")
    for name, k in key.items():
        if k["wrong"] == bool(found[name]):
            continue
        print(f"  {name} {'MISSED' if k['wrong'] else 'FALSE ALARM'}: {k['claim'][:300]}")
        if k["wrong"]:
            print(f"      right would be: {k['truth'][:300]}")
        for f in found[name]:
            print(f"      {f['verdict']} [{f['severity']}] {f['seen']}: {f['explanation'][:400]}")
    for title, count in (("", any), (" counting only confirmed ones", lambda x: "confirmed" in x)):
        hits = [name for name in key if count([f["seen"] for f in found[name]])]
        wrong = sum(key[name]["wrong"] for name in hits)
        total = sum(k["wrong"] for k in key.values())
        print(f"{kind}{title}: found {wrong} of {total}, false alarms {len(hits) - wrong} of {len(key) - total}")
    left = data["images_not_checked"]
    print("not checked:", [x["target"] for x in left["places"]] if left else "none")
    print({k: data["stats"].get(k) for k in ("calls", "cached_calls", "cost_by_stage")})


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    command, *rest = sys.argv[1:] or [""]
    if command == "make":
        make()
    elif command in KINDS:
        score(command, rest)
    else:
        raise SystemExit(__doc__)
