import random
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from docsistent import load as load_module
from docsistent.document import Doc, chunk, locate, width, wrapped
from docsistent.links import check_links
from docsistent.load import LoadError, _exports, load
from docsistent.pipeline import Checker, chars


def test_locate_ignores_markup_and_wrapping():
    d = Doc("a", ["# T", "", "The **default** `timeout`", "is [30](x.md) seconds.", "other"])
    assert locate(d, "default timeout is 30 seconds") == (3, 4)
    assert locate(d, "default timeout is 60 seconds") is None


def test_locate_prefers_hint():
    d = Doc("a", ["limit is 5", "x", "limit is 5"])
    assert locate(d, "limit is 5", 3) == (3, 3)


def test_chunks_cover_every_line_once():
    lines = [x for i in range(40) for x in (f"## H{i}", "word " * 30, "")]
    cs = chunk(Doc("a", lines), 1000)
    assert len(cs) > 3
    assert [n for c in cs for n in range(c.start, c.end + 1)] == list(range(1, len(lines) + 1))
    assert all(lines[c.start - 1].startswith("## ") for c in cs)


# --- files ---------------------------------------------------------------


def test_load_folder_and_errors(tmp_path):
    (tmp_path / "a.md").write_text("hi", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "b.md").write_text("no", encoding="utf-8")
    assert [d.name for d in load([str(tmp_path), str(tmp_path / "a.md")])] == ["a.md"]
    with pytest.raises(LoadError):
        load([str(tmp_path / "missing")])


def test_encodings(tmp_path):
    for name, codec in (("u16.md", "utf-16"), ("bom.md", "utf-8-sig"), ("win.md", "cp1252")):
        (tmp_path / name).write_bytes("# Café\r\nx".encode(codec))
        assert load([str(tmp_path / name)])[0].lines == ["# Café", "x"]
    (tmp_path / "l2.html").write_bytes('<meta charset="iso-8859-2"><p>Łódź</p>'.encode("iso-8859-2"))
    assert "Łódź" in load([str(tmp_path / "l2.html")])[0].text


def test_binary_file_is_refused(tmp_path):
    (tmp_path / "m.md").write_bytes(b"%PDF-1.7\nhello")
    (tmp_path / "x.md").write_bytes(b"ab\0\0cd")
    for name in ("m.md", "x.md"):
        with pytest.raises(LoadError, match="not a text file"):
            load([str(tmp_path / name)])


def test_binary_file_in_a_folder_is_reported_and_skipped(tmp_path):
    (tmp_path / "a.md").write_text("hi", encoding="utf-8")
    (tmp_path / "x.txt").write_bytes(b"ab\0\0cd")
    warnings = []
    assert [d.name for d in load([str(tmp_path)], warnings=warnings)] == ["a.md"]
    assert len(warnings) == 1 and "x.txt" in warnings[0]


def test_names_are_unique(tmp_path, monkeypatch):
    for p in ("packages/docs", "docs"):
        (tmp_path / p).mkdir(parents=True)
        (tmp_path / p / "README.md").write_text(p, encoding="utf-8")
    (tmp_path / "README.md").write_text("root", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    names = [d.name for d in load(["packages", "docs", "README.md"])]
    assert len(names) == len(set(names)) == 3


# --- links ---------------------------------------------------------------


def broken(tmp_path, **files):
    for name, text in files.items():
        (tmp_path / f"{name}.md").write_text(text, encoding="utf-8")
    return [(b.target, b.reason) for b in check_links(load([str(tmp_path)]))]


def test_links(tmp_path):
    assert broken(
        tmp_path,
        a="# One\n[ok](b.md#two-words) [bad](b.md#nope) [gone](c.md) [self](#one) [web](https://x.y/z)\n`[code](d.md)`",
        b="## Two words",
    ) == [("b.md#nope", "no such heading"), ("c.md", "file does not exist")]


@pytest.mark.parametrize(
    "text",
    [
        "````\n```\n[x](no.md)\n```\n````",
        "[x](releases/v1.2)",
        "## Title { #custom }\n[x](#custom)",
        "## Title {: #custom .wide }\n[x](#custom)",
        "A long title\n---\n\n[x](#a-long-title)",
    ],
)
def test_correct_links_are_not_reported(tmp_path, text):
    assert broken(tmp_path, a=text) == []


def test_links_after_a_one_line_code_span_are_checked(tmp_path):
    assert broken(tmp_path, a="```npm i```\n\n[x](no.md)") == [("no.md", "file does not exist")]


# --- web -----------------------------------------------------------------


@pytest.fixture
def web(monkeypatch):
    """A fake web: {url: links, or an exception, or (final url, links)}."""

    def install(pages):
        got = []

        def fetch(url, own):
            got.append(url)
            page = pages[url]
            if isinstance(page, Exception):
                raise page
            final, links = page if isinstance(page, tuple) else (url, page)
            return Doc(url, ["text"], url=final, links=links)

        monkeypatch.setattr(load_module, "_fetch", fetch)
        monkeypatch.setattr(load_module, "in_own_network", lambda url: False)  # no lookups
        return got

    return install


@pytest.mark.parametrize("start", ["https://e.com", "https://e.com/"])
def test_crawl_of_a_bare_host_stays_on_it(web, start):
    got = web({start: ["https://other.org/a", "https://e.com.evil.org/", "//other.org/b", "/b"], "https://e.com/b": []})
    load([start], 9)
    assert got == [start, "https://e.com/b"]


def test_crawl_treats_a_top_level_path_as_a_folder(web):
    got = web({"https://e.com/docs": ["/blog", "/docs/a", "/docsother/a"], "https://e.com/docs/a": []})
    load(["https://e.com/docs"], 9)
    assert got == ["https://e.com/docs", "https://e.com/docs/a"]


def test_crawl_covers_siblings_of_a_page(web):
    got = web({"https://e.com/docs/a.html": ["b.html", "../c.html"], "https://e.com/docs/b.html": []})
    load(["https://e.com/docs/a.html"], 9)
    assert got == ["https://e.com/docs/a.html", "https://e.com/docs/b.html"]


def test_crawl_follows_a_redirected_start_and_drops_pages_that_leave(web):
    web(
        {
            "http://e.com/docs/": ("https://www.e.com/docs/", ["a", "b"]),
            "https://www.e.com/docs/a": [],
            "https://www.e.com/docs/b": ("https://login.org/", []),
        }
    )
    assert [d.url for d in load(["http://e.com/docs/"], 9)] == ["https://www.e.com/docs/", "https://www.e.com/docs/a"]


def test_crawl_reports_pages_it_could_not_read(web):
    web({"https://e.com/d/": ["a", "b"], "https://e.com/d/a": LoadError("503"), "https://e.com/d/b": []})
    warnings = []
    assert len(load(["https://e.com/d/"], 9, warnings)) == 2
    assert len(warnings) == 1 and "503" in warnings[0]


def test_crawl_does_not_call_a_dead_link_an_incomplete_check(web):
    web({"https://e.com/d/": ["a"], "https://e.com/d/a": load_module.NotADocument("404")})
    warnings, notes = [], []
    load(["https://e.com/d/"], 9, warnings, notes.append)
    assert not warnings and "404" in notes[0]


@pytest.fixture
def site():
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            code = 404 if "gone" in self.path else 503 if "busy" in self.path else 200
            self.send_response(code)
            kind = "image/png" if "picture" in self.path else "application/pdf" if "pdf" in self.path else "text/plain"
            self.send_header("content-type", f"{kind}; charset=" + ("nonsense" if "odd" in self.path else "utf-8"))
            self.send_header("content-length", "99" if "cut" in self.path else "4")
            self.end_headers()
            self.wfile.write(b"text")

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()
    srv.server_close()


def test_fetch_copes_with_odd_pages(site):
    for path in ("/my page.html", "/caf\u00e9", "/a%20b", "/odd"):
        assert load_module._fetch(site + path).lines == ["text"]
    for path in ("/cut", "/busy"):
        with pytest.raises(LoadError) as e:
            load_module._fetch(site + path)
        assert not isinstance(e.value, load_module.NotADocument)
    with pytest.raises(load_module.NotADocument):
        load_module._fetch(site + "/gone")


def test_huge_pages_are_refused(site, monkeypatch):
    monkeypatch.setattr(load_module, "MAX_PAGE", 3)
    with pytest.raises(LoadError, match="too large"):
        load_module._fetch(site)


def test_links_out_of_the_folder_are_not_followed(tmp_path):
    """Somebody else's folder could otherwise send any file of this computer to the model."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "secret").write_text("key", encoding="utf-8")
    (tmp_path / "docs" / "a.md").write_text("# A", encoding="utf-8")
    try:
        (tmp_path / "docs" / "b.md").symlink_to(tmp_path / "secret")
        (tmp_path / "docs" / "c.md").symlink_to(tmp_path / "docs" / "a.md")
    except OSError:
        pytest.skip("symbolic links need extra rights on Windows")
    warnings = []
    assert [d.text for d in load([str(tmp_path / "docs")], warnings=warnings)] == ["# A"]
    assert len(warnings) == 1 and "b.md" in warnings[0]


@pytest.mark.parametrize("target", ["%00.md", "a" * 400 + ".md"])
def test_impossible_link_targets(tmp_path, target):
    (tmp_path / "a.md").write_text(f"[x]({target})", encoding="utf-8")
    assert [b.reason for b in check_links(load([str(tmp_path / "a.md")]))] == ["file does not exist"]


@pytest.mark.parametrize("size", [2000, 20_000, 100_000])
@pytest.mark.parametrize("compare", ["all", "related"])
def test_no_call_is_larger_than_the_limit(size, compare):
    texts = {
        "words": ["word " * 30_000],
        "no-space": ["x" * 30_000],
        "japanese": ["\u65e5\u672c\u8a9e\u3002" * 9000],
        "lines": ["\u65e5\u672c" * 40] * 300,
        "headings": [x for n in range(300) for x in (f"# Part {n}", "text " * (n % 90))],
    }
    checker = Checker(None, batch_chars=size, compare=compare)
    docs = checker.prepared([Doc(f"{k}.md", v) for k, v in texts.items()])
    for d in docs:
        assert "".join(d.lines) == "".join(texts[d.name[:-3]])
    batches = checker.batches(docs)
    sizes = {(id(c.doc), c.start, c.end): chars(c) for b in batches for c in b}  # most come many times
    assert max(sum(sizes[id(c.doc), c.start, c.end] for c in b) for b in batches) <= size
    for d in docs:
        seen = {n for doc, start, end in sizes if doc == id(d) for n in range(start, end + 1)}
        assert all(n in seen for n, x in enumerate(d.lines, 1) if x.strip())


def test_a_quote_in_a_very_long_line_keeps_its_place():
    long = "Filler words here. " * 600 + "The limit is 5 files. " + "More words follow. " * 600
    doc = Doc("a.md", ["# A", long, "End."])
    cut = wrapped(doc)
    start, _ = locate(cut, "The limit is 5 files.")
    assert len(cut.lines) > 5 and cut.source_line(start) == 2 and cut.source_line(len(cut.lines)) == 3
    assert wrapped(Doc("b.md", ["short"])).linemap is None


def test_cut_lines_lose_nothing_and_fit():
    pick = random.Random(3)
    for _ in range(1000):
        texts = ["".join(pick.choice("ab \u65e5\u3002\u00e9") for _ in range(pick.randint(0, 300))) for _ in range(2)]
        limit = pick.choice([20, 50, 51])
        cut = wrapped(Doc("a.md", texts), limit)
        assert max(map(width, cut.lines)) <= limit
        for n, text in enumerate(texts, 1):
            assert "".join(x for i, x in enumerate(cut.lines, 1) if cut.source_line(i) == n) == text


def test_files_that_are_not_read_are_mentioned(tmp_path):
    for name in ("a.md", "old/letter.DOC", "scan.jpg", "LICENSE", "x.tmp", ".hidden.doc", "Thumbs.db", "~$letter.doc"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("text")
    said = []
    load([str(tmp_path)], log=said.append, exclude=["*.tmp"])
    assert said == [f"3 files in {tmp_path} not read as documents: LICENSE, old/letter.DOC, scan.jpg"]
    for n in range(20):
        (tmp_path / f"{n}.zip").write_text("x")
    for n in range(16):
        (tmp_path / f"a.k{n}").write_text("x")
    said.clear()
    load([str(tmp_path)], log=said.append, exclude=["*.tmp"])
    assert said[0].startswith(f"39 files in {tmp_path} not read as documents: 20 .zip, ")
    assert said[0].endswith(", 5 others")
    (tmp_path / "a.md").unlink()
    said.clear()
    with pytest.raises(LoadError, match="no documentation files"):
        load([str(tmp_path)], log=said.append)
    assert said  # which tells why


def test_ctrl_c_leaves_out_the_files_that_wait(tmp_path, monkeypatch):
    for n in range(200):
        (tmp_path / f"{n:03}.md").write_text("text")
    started = []

    def stopped(path, *_):
        started.append(path)
        time.sleep(0.01)
        raise KeyboardInterrupt

    monkeypatch.setattr("docsistent.load._read", stopped)
    with pytest.raises(KeyboardInterrupt):
        load([str(tmp_path)])
    assert len(started) < 100


def test_a_pdf_with_another_name_is_no_export():
    """Also on Windows, where Guide and guide are the same file."""
    files = [Path(x) for x in ("a/Guide.md", "a/guide.pdf", "a/b.md", "a/b.PDF", "b.pdf")]
    assert _exports(files) == [Path("a/b.PDF")]


def test_odd_names_of_files_and_folders(tmp_path):
    folder = tmp_path / "a [b] (c) #1 %20 é日本 & 'x'"
    folder.mkdir()
    names = ["[x].md", "a b.md", "%00.md", "é日本.MD", "x.y.z.md", "-v.md", "UPPER.RST", "#.md", "a;b&c.md"]
    for name in names:
        (folder / name).write_text("text", encoding="utf-8")
    (folder / ".hidden.md").write_text("no", encoding="utf-8")
    (folder / "~$open.docx").write_bytes(b"no")
    (folder / "folder.md").mkdir()  # not a file
    warnings = []
    assert sorted(d.name for d in load([str(folder)], warnings=warnings)) == sorted(names) and not warnings
    assert load([str(folder / "[x].md")])[0].text == "text"
    assert len(load([str(folder), str(folder / "a b.md"), str(folder)])) == len(names)  # each once


def test_what_git_cannot_say_is_mentioned_once(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    (tmp_path / "a.md").write_text("text")
    (tmp_path / "b.png").write_text("text")

    def fail(*a, **k):
        raise OSError("no")

    for target, stand_in in (("which", lambda name: None), ("subprocess.run", fail)):
        with monkeypatch.context() as m:
            m.setattr(f"docsistent.load.{target}", stand_in)
            said = []
            assert len(load([str(tmp_path)], log=said.append)) == 1
            assert sum("Git could not say" in x for x in said) == 1


def test_git_is_not_started_without_a_repository(tmp_path, monkeypatch):
    (tmp_path / "a.md").write_text("text")
    monkeypatch.setattr("docsistent.load.subprocess.run", lambda *a, **k: 1 / 0)
    assert len(load([str(tmp_path)])) == 1


def test_a_folder_that_cannot_be_opened_does_not_cost_the_others(tmp_path, monkeypatch):
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "x.md").write_text("text")
    scan = load_module.os.scandir

    def refuse(path):
        if Path(path).name == "a":
            raise PermissionError("no")
        return scan(path)

    monkeypatch.setattr("docsistent.load.os.scandir", refuse)
    assert [d.name for d in load([str(tmp_path)])] == ["b/x.md"]


def test_pages_that_are_no_documents(site):
    for path, why in (("/picture", "image/png, not a document"), ("/damaged.pdf", "pdf")):
        with pytest.raises(load_module.NotADocument, match=why):
            load_module._fetch(site + path)


def test_repeated_words_in_a_quote():
    doc = Doc("a", ["the limit is", "the limit is", "the limit is 5", "end"])
    assert locate(doc, "the limit is 5", 1) == (3, 3)
