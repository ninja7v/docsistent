"""Whatever documents and models contain, docsistent goes on or says what is wrong. Each run tries the same odd cases;
with ROUNDS=100 in the environment there are 100 times as many."""

import contextlib
import io
import json
import os
import random
import re
import zipfile
from types import SimpleNamespace

import pytest
import test_mail
import test_office
import test_pdf
import test_spreadsheet
from conftest import directly
from test_backends import ANSWERS, GOOD, SCHEMA, TEXT
from test_pipeline import DOCS

from docsistent.baseline import Baseline, BaselineError
from docsistent.config import ConfigError, options
from docsistent.document import chunk, locate, wrapped
from docsistent.errors import LLMError
from docsistent.formats import format_of, isolated
from docsistent.formats.isolated import convert
from docsistent.links import check_links
from docsistent.llm import LLM
from docsistent.load import LoadError, load
from docsistent.logic import Rule, RuleError, Theory, Var
from docsistent.pairs import statements
from docsistent.pipeline import Checker
from docsistent.report import FORMATS

ROUNDS = int(os.environ.get("ROUNDS", 1))
ODD = [
    "\x00",
    "\x1b[31m",
    "\u202e",
    "\ufeff",
    "\ud800",
    "\U0001f600",
    "\u00ad",
    "\u2028",
    "\x0c",
    "\t",
    "\r",
    "e\u0301",
]
MARKS = {
    "md": "# |## |===|---|```|~~~|[|](|)|![|]: |<img src=|<a href='|>|`|* |1. || a | b ||$$|<!--|-->|{#x}|[^1]|\\|    ",
    "rst": "===|---|.. |:: |:doc:`|`_|`__|.. _|.. image:: |.. include:: |.. code::|``|\\|   |* |:ref:`|<|>`|.. |x| image:: ",
    "adoc": "= |== |----|....|include::|image::|[|]|<<|>>|link:|xref:|====|//|////||===|a|",
    "tex": "\\section{|}|\\begin{|verbatim}|\\end{|\\input{|\\includegraphics{|\\label{|\\ref{|%|$|{|\\\\|\\verb||\\SI{3}{|[|]|\\",
    "html": "<p>|</p>|<h1>|</h2>|<table>|<td>|<tr>|<img src='|'>|<a href='|<svg>|</svg>|<pre>|<!--|-->|<|>|&#0;|&#xD800;|&|<br>|<script>",
    "csv": ',|;|"|""|\t|=1/0|1e999|-|\'|,,,,',
    "tsv": '\t|"|""|,|\\t|=A1',
    "txt": "===|1.1 |....|* ",
}


def odd_text(pick, kind, most=60):
    bits = [
        *re.split(r"(?<=.)\|(?=.)", MARKS[kind]),
        *ODD,
        "\n",
        "\n",
        "\n\n",
        " ",
        "word",
        "a.md",
        "3",
        "x" * 50,
        "../",
        "é",
    ]
    return "".join(pick.choice(bits) for _ in range(pick.randint(0, most)))


@pytest.mark.parametrize("kind", MARKS)
def test_odd_texts(kind, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    pick = random.Random(kind)
    for _ in range(40 * ROUNDS):
        text = odd_text(pick, kind)
        file = tmp_path / f"a.{kind}"
        file.write_bytes(text.encode("utf-8", "surrogatepass"))
        try:
            docs = load([str(file)], warnings=[])
        except LoadError:
            continue
        for doc in docs:
            last = len(doc.lines)
            places = [n for n, *_ in [*doc.markup.headings(doc.lines), *doc.markup.links(doc.lines), *doc.images()]]
            assert all(1 <= n <= last for n in places), repr(text)
            doc.markup.anchors(doc.lines)
            for n in range(1, last + 1):
                assert doc.place(n) and doc.source_line(n) >= 1 and doc.heading_path(n) is not None
                if doc.lines[n - 1].strip():
                    locate(doc, doc.lines[n - 1], n)
            parts = chunk(wrapped(doc, 50), 100)
            read = [n for x in parts for n in range(x.start, x.end + 1)]
            assert read == sorted(set(read))
            assert {n for n, x in enumerate(wrapped(doc, 50).lines, 1) if x.strip()} <= set(read)
            statements([doc])
        check_links(docs)
        assert Checker(None, batch_chars=300).batches(docs) is not None


def samples():
    office, sheet = test_office, test_spreadsheet
    row = sheet.row(1, "Name", "3") + sheet.row(2, "b", "4")
    return {
        "docx": office.docx(office.p("Title", 1), office.p("The limit is 5."), office.picture("x")),
        "odt": office.odt(office.h("Title"), office.tp("The limit is 5."), office.frame()),
        "pptx": office.pptx(office.sp("Title", kind="title") + office.sp("The limit is 5."), notes="Say it."),
        "odp": office.odt(office.page(office.box(office.tp("The limit is 5."))), kind="presentation"),
        "xlsx": sheet.xlsx(("Limits", row)),
        "ods": sheet.ods(sheet.sheet(sheet.line("Name", "3"), sheet.line("b", "4"))),
        "eml": test_mail.multi(
            test_mail.part("The limit is 5."),
            test_mail.part("<p>x</p>", "text/html"),
            test_mail.part(b"a,b", "text/csv", "a.csv"),
        ),
        "pdf": test_pdf.pdf(test_pdf.text("The limit is 5."), test_pdf.text("It is 6.")),
    }


@pytest.mark.process
@pytest.mark.parametrize("kind", ["docx", "odt", "pptx", "odp", "xlsx", "ods", "eml", "pdf", "svg"])
def test_the_worker_says_the_same_in_its_own_process(kind):
    """The other tests call it directly, which is much faster."""
    body = b"<svg><text>a</text></svg>" if kind == "svg" else samples()[kind]
    for what in {"eml": ["mail"], "docx": ["docx", "docx-pictures"], "pdf": ["pdf", "pdf-pictures"]}.get(kind, [kind]):
        answer = isolated._ask(what, body)
        assert answer == directly(what, body) and "error" not in answer
    if kind != "svg":
        assert set(isolated._ask("mail" if kind == "eml" else kind, b"PK\3\4 damaged")) in (
            {"error"},
            {"text", "attachments"},
        )


def damaged(pick, data):
    """With a part that is missing, repeated, changed or an extreme number."""
    a = pick.randrange(len(data) + 1)
    b = min(len(data), a + pick.choice([1, 2, 10, 100, len(data)]))
    numbers = list(re.finditer(rb"\d+", data))
    if numbers and pick.random() < 0.4:
        m = pick.choice(numbers)
        return (
            data[: m.start()]
            + pick.choice([b"", b"0", b"-1", b"99999999999999999999", b"1e400", b"nan"])
            + data[m.end() :]
        )
    return data[:a] + pick.choice([b"", data[a:b] * 2, bytes([pick.randrange(256)]), b"<", b'"', b"&#0;"]) + data[b:]


def damaged_zip(pick, body):
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(body)) as old, zipfile.ZipFile(out, "w") as new:
        names = old.namelist()
        hit = pick.choice(names)
        for name in names:
            if name != hit:
                new.writestr(name, old.read(name))
            elif pick.random() < 0.9:
                new.writestr(name, damaged(pick, old.read(name)))
    return out.getvalue()


@pytest.mark.parametrize("kind", ["docx", "odt", "pptx", "odp", "xlsx", "ods", "eml", "pdf"])
def test_damaged_files(kind):
    pick, good = random.Random(kind), samples()[kind]
    form = format_of(f"a.{kind}")
    assert form.read(good).lines
    for n in range(25 * ROUNDS):
        body = damaged_zip(pick, good) if good[:2] == b"PK" and n % 5 else damaged(pick, good)
        for act in (form.read, form.pictures):
            try:
                act(body)
            except ValueError as e:
                assert str(e).strip(), (act, body)


def test_damaged_drawings():
    pick = random.Random(1)
    good = (
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 50"><g transform="translate(3 4) scale(2)">'
        b'<rect x="0" y="0" width="100" height="50"/><text x="20" y="30">Web</text><path d="M100,25 C1,2 3,4 200,25 Z"/>'
        b'<rect x="200" width="100" height="50"/><text x="220" y="30">Cache</text><polygon points="1,2 3,4 5,6"/></g></svg>'
    )
    for _ in range(150 * ROUNDS):
        try:
            convert("svg", damaged(pick, good))
        except ValueError as e:
            assert str(e).strip()


def anything(pick, schema):
    """An answer that the schema allows, and nothing more can be said for it."""
    if "enum" in schema:
        return pick.choice(schema["enum"])
    kind = schema["type"]
    if kind == "object":
        return {k: anything(pick, x) for k, x in schema["properties"].items()}
    if kind == "array":
        return [anything(pick, schema["items"]) for _ in range(pick.randint(0, 4))]
    if kind == "boolean":
        return pick.random() < 0.5
    if kind in ("integer", "number"):
        return pick.choice([1, 2, 1, 2, 3, 0, -1, 10**12])
    quotes = [
        "default timeout is 30 seconds",
        "timeout defaults to 60 seconds",
        "a.md",
        "b.md",
        "timeout",
        "timeout == 30",
    ]
    return pick.choice(
        [*quotes, *quotes, "timeout > 30", "True", "int", "", " ", "\x1b[2J", "\ud800", "]]>`|\n# x", "x" * 5000]
    )


class Odd(LLM):
    def __init__(self, seed):
        super().__init__("openai-compatible", "m", None, "http://127.0.0.1:1/v1")
        self.pick = random.Random(seed)

    def _other(self, system, prompt, schema, *rest, **more):
        if self.pick.random() < 0.3:
            raise LLMError("no answer")
        return anything(self.pick, schema)


@pytest.mark.parametrize("way", ["standard", "deep", "small"])
def test_absurd_answers_of_a_model(way, tmp_path):
    for seed in range(25 * ROUNDS):
        checker = Checker(Odd(seed), "deep" if way == "deep" else "standard", workers=1, small=way == "small")
        try:
            res = checker.run(DOCS)
        except LLMError:
            continue
        base = Baseline()
        base.update(res)
        base.write(tmp_path / "base.json")
        for name, report in FORMATS.items():
            for verbose in (False, True):
                out = report(res, verbose)
                out.encode()
                assert "\x1b" not in out
                if name in ("json", "sarif"):
                    json.loads(out)
        Baseline.read(tmp_path / "base.json").apply(res)
        assert not res.findings and not res.links


def test_absurd_rules():
    pick = random.Random(1)
    bits = [
        "n",
        "n",
        "x",
        "b",
        "p",
        "True",
        "False",
        "1",
        "0",
        "-1",
        "1e999",
        "0.5",
        "==",
        "!=",
        "<",
        "<=",
        ">",
        ">=",
        "and",
        "or",
        "not",
        "+",
        "-",
        "*",
        "/",
        "%",
        "**",
        "(",
        ")",
        ",",
        "'",
        "'x'",
        "'y'",
        "implies(",
        "iff(",
        "if",
        "else",
        "is",
        "in",
        "[",
        "]",
        ".",
        ":",
        "=",
        "lambda",
        "é",
    ]
    vs = [Var("n", "int"), Var("x", "real"), Var("b", "bool"), Var("p", "enum", ("x", "y"), closed=True)]
    for _ in range(40 * ROUNDS):
        rules = [
            Rule(
                str(i),
                *(
                    pick.choice(["True", "n > 1", "p == 'x'", " ".join(pick.choices(bits, k=pick.randint(0, 7)))])
                    for _ in "ab"
                ),
            )
            for i in range(3)
        ]
        theory = Theory(vs, rules)
        for found in [*theory.conflicts(), *theory.gaps()]:
            assert set(found.claims) <= {"0", "1", "2"}
        for text in (r.then for r in rules):
            try:
                theory.parse_bool(text)
            except RuleError as e:
                assert str(e)


def test_odd_settings_and_baselines(tmp_path, monkeypatch):
    values = ["1", "-1", "true", '"x"', "[]", "[1]", '["a"]', "{}", "{a=1}", "1.5", "nan", '""', "1979-05-27"]
    names = ["mode", "max_batches", "exclude", "backend", "max_cost", "price", "images", "accept", "no_such", "output"]
    monkeypatch.chdir(tmp_path)
    for name in names:
        for value in values:
            (tmp_path / "pyproject.toml").write_text(f"[tool.docsistent]\n{name} = {value}\n")
            try:
                assert all(isinstance(x, str) for x in options())
            except ConfigError as e:
                assert name in str(e).replace("-", "_")
    file = tmp_path / "b.json"
    for text in ("", "[]", "{}", "null", "1", '{"findings": 1, "broken_links": []}', '{"findings": [{}], "broken_links": [{}]}',
                 '{"findings": [[]], "broken_links": [1]}', '{"findings": [], "broken_links": null}', "\x00", "[" * 100_000,
                 '{"version": 99, "findings": [{"evidence": 3}], "broken_links": []}', '{"findings": [], "broken_links": [{"doc": 1, "target": 2}]}'):  # fmt: skip
        file.write_text(text)
        with pytest.raises(BaselineError):
            Baseline.read(file)


def changed(pick, x):
    """The same JSON with one part missing or of another kind."""
    if isinstance(x, dict) and x and pick.random() < 0.8:
        k = pick.choice(list(x))
        return {a: b for a, b in x.items() if a != k} if pick.random() < 0.2 else x | {k: changed(pick, x[k])}
    if isinstance(x, list) and x and pick.random() < 0.8:
        n = pick.randrange(len(x))
        return [*x[:n], changed(pick, x[n]), *x[n + 1 :]]
    return pick.choice([None, 0, -1, 1e308, "", "x", [], {}, [None], {"x": None}, True, "nan", [[]]])


def test_absurd_answers_of_a_server(monkeypatch):
    pick = random.Random(1)
    choice = {
        "message": {"content": TEXT},
        "finish_reason": "stop",
        "logprobs": {"content": [{"top_logprobs": [{"token": "yes", "logprob": -1}, {"token": "no", "logprob": -2}]}]},
    }
    usage = {
        "prompt_tokens": 9,
        "completion_tokens": 2,
        "total_tokens": 11,
        "prompt_tokens_details": {"cached_tokens": 1},
    }
    chat_api = {"choices": [choice], "usage": usage, "model": "m"}
    ollama = {
        "message": {"content": TEXT},
        "response": TEXT,
        "done_reason": "stop",
        "prompt_eval_count": 9,
        "eval_count": 2,
        "logprobs": choice["logprobs"]["content"],
    }
    now = {}
    monkeypatch.setattr("docsistent.chat._post", lambda *a: now["answer"])
    for backend, good in (("openai-compatible", chat_api), ("ollama", ollama)):
        for n in range(400 * ROUNDS):
            now["answer"] = changed(pick, good) if n else good
            llm = LLM(backend, "m", None, "http://127.0.0.1:1/v1", max_calls=100)
            for act in (lambda: llm.ask("s", "p", SCHEMA), lambda: llm.odds("s", "p")):  # noqa: B023
                try:
                    act()
                except LLMError as e:
                    assert n and str(e)


@pytest.mark.parametrize("backend", ANSWERS)
def test_absurd_output_of_an_agent(backend, monkeypatch):
    pick, now = random.Random(backend), {}

    def run(cmd, stdin, env, cwd, timeout):
        if cmd[1:] == ["--version"]:
            return 0, "opencode v1.19.6", ""
        if now["file"] is not None:
            (cwd / "answer.json").write_text(now["file"], encoding="utf-8")
        return now["code"], now["out"], ""

    monkeypatch.setattr("docsistent.agents.run", run)
    monkeypatch.setattr("docsistent.safe.shutil.which", lambda name: f"/bin/{name}")
    good = ANSWERS[backend]
    for _ in range(60 * ROUNDS):
        found = good.split("\n")
        n = pick.randrange(len(found))
        with contextlib.suppress(ValueError):
            found[n] = json.dumps(changed(pick, json.loads(found[n])))
        out = "\n".join(found) if pick.random() < 0.7 else damaged(pick, good.encode()).decode("utf-8", "replace")
        now |= {"out": out, "code": pick.choice([0, 0, 0, 1]), "file": pick.choice([TEXT, "", None, "[]", "{"])}
        try:
            LLM(backend).ask("s", "p", SCHEMA)
        except LLMError as e:
            assert str(e)


@pytest.mark.parametrize("backend", [*ANSWERS, "openai-compatible", "ollama"])
def test_a_model_that_repeats_a_bracket_without_end(backend, monkeypatch):
    endless = '{"x": ' + "[" * 100_000 + "]}"
    answer = {"choices": [{"message": {"content": endless}}], "message": {"content": endless}}
    monkeypatch.setattr("docsistent.chat._post", lambda *a: answer)
    monkeypatch.setattr("docsistent.safe.shutil.which", lambda name: f"/bin/{name}")
    usual = ANSWERS.get(backend, "")
    for out in {endless, usual.replace(json.dumps(TEXT), json.dumps(endless)).replace(json.dumps(GOOD), "null")} - {
        usual
    }:
        monkeypatch.setattr("docsistent.agents.opencode_version", lambda exe: 1)
        monkeypatch.setattr("docsistent.agents.run", lambda *a, out=out: (0, out, ""))
        with pytest.raises(LLMError):
            LLM(backend, "m", None, "http://127.0.0.1:1/v1" if backend not in ANSWERS else None).ask("s", "p", SCHEMA)


def test_absurd_output_of_claude(monkeypatch):
    pick, now = random.Random(1), {}
    good = {"total_cost_usd": 0.01, "is_error": False, "result": "x", "structured_output": json.loads(TEXT)}
    monkeypatch.setattr("docsistent.safe.shutil.which", lambda name: f"/bin/{name}")
    monkeypatch.setattr("docsistent.llm.subprocess.run", lambda *a, **k: now["run"])
    for n in range(400 * ROUNDS):
        out = json.dumps(changed(pick, good) if n else good)
        now["run"] = SimpleNamespace(
            stdout=out if n % 9 else out[: pick.randrange(len(out))] if n else out, stderr="", returncode=0
        )
        try:
            LLM("cli").ask("s", "p", SCHEMA)
        except LLMError as e:
            assert n and str(e)
