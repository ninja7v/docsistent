import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from docsistent import links
from docsistent.links import _public, _status, check_links, check_urls
from docsistent.load import load


def broken(folder, name, text):
    (folder / name).parent.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8")
    return [b.target for b in check_links(load([str(folder)])) if b.doc == name]


@pytest.fixture
def docs(tmp_path):
    (tmp_path / "ok.md").write_text("# Title", encoding="utf-8")
    (tmp_path / "ok (1).md").write_text("# Title", encoding="utf-8")
    (tmp_path / "page.rst").write_text("text", encoding="utf-8")
    (tmp_path / "page.adoc").write_text("text", encoding="utf-8")
    return tmp_path


def test_markdown_definitions(docs):
    text = (
        "[a][x] [y]\n\n[x]: no.md\n[y]: <ok.md#nope> 'Title'\n[z]: ok.md#title\n[^1]: note.md is a file\n"
        "[w]: https://x.org\n```\n[c]: gone.md\n```\n[p](ok%20(1).md)\n"
    )
    assert broken(docs, "t.md", text) == ["no.md", "ok.md#nope"]


def test_restructuredtext(docs):
    text = """
:doc:`page` :doc:`Text <page>` :doc:`gone` :doc:`Text <sub/gone>` :doc:`python:x` :doc:`/unknown-root`
`a <no.rst>`_ and `b <page.html>`__ and `c <alias_>`_ and `d <https://x.org>`_ and ``<e.rst>`_``
:download:`f <no.zip>` and `long
text <no2.md>`_

.. _target: no3.md
.. _other: page.rst
.. _alias: target_

.. code-block:: rst

   `x <example.rst>`_

Literal::

   :doc:`example`

.. note::

   `in a note <no4.md>`_
"""
    assert broken(docs, "t.rst", text) == ["gone", "sub/gone", "no.rst", "no.zip", "no2.md", "no3.md", "no4.md"]


def test_sphinx_root(docs):
    (docs / "conf.py").write_text("", encoding="utf-8")
    assert broken(docs, "sub/t.rst", ":doc:`/page` :doc:`/gone`") == ["/gone"]


def test_asciidoc(docs):
    text = """
link:no.pdf[a] link:page.html[b] link:{url}/x.pdf[c] https://x.org/a.pdf[d] `link:code.pdf[e]`
xref:page.adoc#any[f] xref:gone.adoc[g] xref:anchor[h] xref:other:page.adoc[i] <<anchor,j>> <<gone2.adoc#x,k>>
// link:comment.pdf[l]
----
link:block.pdf[m]
----
"""
    assert broken(docs, "t.adoc", text) == ["no.pdf", "gone.adoc", "gone2.adoc#x"]


def test_antora_pages_count_from_the_pages_folder(docs):
    pages = docs / "modules" / "ROOT" / "pages"
    pages.mkdir(parents=True)
    (pages / "a.adoc").write_text("text", encoding="utf-8")
    assert broken(docs, "modules/ROOT/pages/sub/t.adoc", "xref:a.adoc[] xref:./a.adoc[]") == ["./a.adoc"]
    assert broken(docs, "modules/ROOT/nav.adoc", "* xref:a.adoc[] xref:b.adoc[]") == ["b.adoc"]


@pytest.mark.parametrize(
    "url, public",
    [
        ("https://docs.python.org/3/", True),
        ("http://localhost:8000/", False),
        ("http://192.168.1.1/x", False),
        ("http://[::1]/", False),
        ("https://api.example.com/v1", False),
        ("https://x.org/{id}", False),
        ("https://me:pw@x.org/", False),
        ("http://intranet/", False),
        ("ftp://x.org/", False),
        ("no.md", False),
    ],
)
def test_only_public_addresses_are_requested(url, public):
    assert _public(url) is public


def test_only_missing_pages_are_broken(tmp_path, monkeypatch):
    answers = {
        "https://a.org/ok": 200,
        "https://a.org/gone": 404,
        "https://a.org/no": 403,
        "https://b.org/w_(x)": 410,
        "https://c.org/": "timed out",
    }
    asked, log = [], []
    monkeypatch.setattr(links, "_status", lambda u: asked.append(u) or answers[u])
    (tmp_path / "a.md").write_text(
        "[a](https://a.org/ok) [b](https://a.org/gone#x) <https://a.org/gone> [c](https://a.org/no)\n"
        "[d](https://b.org/w_(x)) `<https://code.org>`\n\n[e]: https://c.org/\n",
        encoding="utf-8",
    )
    found = check_urls(load([str(tmp_path)]), log.append)
    assert [b.target for b in found] == ["https://a.org/gone#x", "https://a.org/gone", "https://b.org/w_(x)"]
    assert sorted(asked) == sorted(answers)
    assert any("403" in x for x in log) and any("timed out" in x for x in log)


def test_status_asks_again_when_head_is_refused(monkeypatch):
    monkeypatch.setattr("docsistent.safe.is_public", lambda ip: True)  # the server is on this computer

    class Server(BaseHTTPRequestHandler):
        def do_HEAD(self):
            if self.path != "/gone":  # there, it hangs up
                self.send_error(404)

        def do_GET(self):
            if self.path == "/gone":
                return
            self.send_response(200 if self.path == "/ok" else 410)
            self.end_headers()

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        assert _status(f"{base}/ok") == 200 and _status(f"{base}/x") == 410
        assert isinstance(_status(f"{base}/gone"), str)
    finally:
        server.shutdown()
        server.server_close()


def test_an_address_that_cannot_be_written_is_no_crash():
    assert isinstance(_status("https://example.com/\ud800"), str)
