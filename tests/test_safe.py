import os
import shutil
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from docsistent import chat, links
from docsistent.llm import LLM, LLMError, fits
from docsistent.load import LoadError, fetch, load
from docsistent.load import _fetch as load_page
from docsistent.safe import is_public, public_opener, same_server, which


@pytest.fixture
def redirect():
    """A server that redirects to a second one, and the requests that the second one gets."""
    got, where = [], []

    class Redirect(tuple):
        def to(self, target):  # None: the first server answers by itself
            where[:] = [target]

        def only_once(self):
            where.append("once")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.do_GET()

        def do_GET(self):
            if self.server is second or where == [None] or ("once" in where and self.path == "/new/"):
                got.append(self.headers.get("Authorization"))
                self.send_response(200)
            else:
                self.send_response(302)
                self.send_header("Location", where[0] if where else f"http://127.0.0.1:{second.server_port}/")
            self.end_headers()

        do_HEAD = do_GET

        def log_message(self, *a):
            pass

    first, second = (HTTPServer(("127.0.0.1", 0), Handler) for _ in range(2))
    for s in (first, second):
        threading.Thread(target=s.serve_forever, args=(0.01,), daemon=True).start()
    Redirect.second = second.server_port
    yield Redirect((f"http://127.0.0.1:{first.server_port}", got))
    for s in (first, second):
        s.shutdown()
        s.server_close()


def test_the_api_key_does_not_follow_a_redirect(redirect, monkeypatch):
    url, got = redirect
    monkeypatch.setenv("DOCSISTENT_API_KEY", "secret")
    with pytest.raises(LLMError, match="redirected"):
        chat.call("openai-compatible", url, "m", "s", "p", {}, "low", print)
    assert not got


def test_checked_links_do_not_lead_into_the_own_network(redirect, monkeypatch):
    url, got = redirect
    assert "own network" in links._status(url)  # whatever the name in the link looks like
    assert "own network" in links._status(url.replace("127.0.0.1", "localhost"))
    monkeypatch.setattr("docsistent.safe.is_public", lambda ip: True)
    assert links._status(url) == 302 and not got  # the address in the redirect


@pytest.mark.parametrize("target", ["http://127.0.0.2/", "http://inside.test/", "ftp://127.0.0.1/"])
def test_a_page_cannot_lead_into_the_own_network(redirect, monkeypatch, target):
    """Its text would go to the AI provider."""
    url, got = redirect
    monkeypatch.setattr("docsistent.safe.is_public", lambda ip: ip == "127.0.0.1")  # where the first server is
    lookup = socket.getaddrinfo

    def fake(host, *a, **k):
        return lookup("127.0.0.2" if host == "inside.test" else host, *a, **k)

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    redirect.to(target)
    with pytest.raises(LoadError, match="ftp" if target.startswith("ftp") else "own network"):
        load_page(url)
    assert not got


def test_a_server_in_the_own_network_can_be_named(redirect):
    url, got = redirect
    redirect.to(None)
    assert load_page(url).own and len(got) == 1


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "localhost", "inside.test"])
def test_a_named_server_does_not_lead_to_others_in_the_own_network(redirect, monkeypatch, host):
    """Neither on another port nor at another address, for pages and for pictures."""
    url, got = redirect
    lookup = socket.getaddrinfo
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda h, *a, **k: lookup("127.0.0.1" if h == "inside.test" else h, *a, **k)
    )
    redirect.to(f"http://{host}:{redirect.second}/")
    for read in (lambda: load_page(url), lambda: fetch(f"{url}/a.png", True, 100)):
        with pytest.raises(LoadError, match=f"{host}:{redirect.second} is in your own network"):  # the one to name
            read()
    assert not got


def test_a_named_server_can_redirect_to_itself_and_to_the_internet(redirect, monkeypatch):
    url, got = redirect
    redirect.to(f"{url}/new/")
    redirect.only_once()
    page = load_page(f"{url}/old")
    assert page.url == f"{url}/new/" and page.own and len(got) == 1
    redirect.to(f"http://127.0.0.1:{redirect.second}/")
    monkeypatch.setattr("docsistent.safe.is_public", lambda ip: True)
    assert not load_page(url, True).own  # so that its pictures cannot lead back inside


@pytest.mark.parametrize(
    "a, b, same",
    [
        ("http://wiki/a", "https://WIKI/b", True),
        ("http://wiki:80/", "http://wiki/", True),
        ("http://wiki:8080/", "http://wiki:8080/x", True),
        ("http://wiki/", "http://wiki:8080/", False),
        ("http://wiki/", "http://wiki:0/", False),
        ("http://wiki/", "http://wiki.evil.org/", False),
        ("http://wiki/", "http://wiki:port/", False),
    ],
)
def test_same_server(a, b, same):
    assert same_server(a, b) == same


@pytest.mark.parametrize(
    "ip, public",
    [
        ("8.8.8.8", True),
        ("2606:4700::1111", True),
        ("127.0.0.1", False),
        ("10.0.0.1", False),
        ("169.254.169.254", False),
        ("100.64.0.1", False),
        ("224.0.0.1", False),
        ("0.0.0.0", False),
        ("::1", False),
        ("fe80::1%eth0", False),
        ("::ffff:127.0.0.1", False),
    ],
)
def test_public_addresses(ip, public):
    assert is_public(ip) == public


def test_a_proxy_in_the_own_network_works(redirect, monkeypatch):
    url, got = redirect
    redirect.to(None)
    monkeypatch.setenv("http_proxy", url)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    with public_opener()("http://example.org/", timeout=5) as r:
        assert r.status == 200 and len(got) == 1


@pytest.mark.parametrize("host", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "localhost", "wiki.inside.test"])
def test_a_proxy_is_not_asked_for_the_own_network(redirect, monkeypatch, host):
    url, got = redirect
    redirect.to(None)
    for name in ("http_proxy", "https_proxy"):
        monkeypatch.setenv(name, url)
    monkeypatch.setenv("no_proxy", "unused.test")
    monkeypatch.setattr("docsistent.load.open_public", public_opener())  # it takes the proxy from the environment
    lookup = socket.getaddrinfo
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda h, *a, **k: lookup("10.0.0.2" if h == "wiki.inside.test" else h, *a, **k)
    )
    for scheme in ("http", "https"):
        with pytest.raises(LoadError, match="own network"):
            fetch(f"{scheme}://{host}/a.png", False, 100)
    assert not got


def test_a_redirect_through_a_proxy_does_not_lead_into_the_own_network(redirect, monkeypatch):
    url, got = redirect
    redirect.to("http://localhost/a.png")
    monkeypatch.setenv("http_proxy", url)
    monkeypatch.setenv("no_proxy", "unused.test")
    monkeypatch.setattr("docsistent.load.open_public", public_opener())
    with pytest.raises(LoadError, match="own network"):
        fetch("http://8.8.8.8/a.png", False, 100)
    assert not got


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows looks in the current folder")
def test_programs_in_the_current_folder_are_not_run(tmp_path, monkeypatch):
    shutil.copy(os.path.join(os.environ["SYSTEMROOT"], "System32", "whoami.exe"), tmp_path / "claude.exe")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    (tmp_path / "bin").mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    assert shutil.which("claude") and which("claude") is None


@pytest.mark.parametrize("backend", ["api", "cli", "codex"])
def test_a_model_name_cannot_be_an_option(backend, monkeypatch):
    monkeypatch.setattr("docsistent.safe.shutil.which", lambda name: name)
    with pytest.raises(LLMError, match="model name"):
        LLM(backend, "--yolo")


@pytest.mark.parametrize(
    "name, text",
    [
        ("a.md", r"[x](\\server\s\a.md) [y](%5C%5Cserver/s/a.md) [z](%2F%2Fserver/s/a.md) [w](\\server\s\)"),
        ("a.rst", r":doc:`\\server\s\a` `x <\\server\s\a.md>`_"),
        ("a.adoc", r"link:\\server\s\a.pdf[x] xref:\\server\s\a.adoc[y]"),
        ("a.tex", r"\input{//server/s/a} \include{//server/s/b} \href{//server/s/a.pdf}{x}"),
    ],
)
def test_documents_cannot_make_windows_log_in_to_a_server(name, text, tmp_path, monkeypatch):
    (tmp_path / name).write_text(text, encoding="utf-8")
    touched = []

    def spied(original):
        return lambda self, *a, **k: touched.append(str(self)) or original(self, *a, **k)

    for method in ("exists", "is_file", "resolve"):
        monkeypatch.setattr(Path, method, spied(getattr(Path, method)))
    links.check_links(load([str(tmp_path / name)]))
    assert touched and not [x for x in touched if "server" in x]


@pytest.mark.parametrize("value, good", [(1, True), (1.5, True), (True, False), ("1", False), (None, False)])
def test_numbers_in_answers(value, good):
    assert fits({"odds": value}, {"type": "object", "properties": {"odds": {"type": "number"}}}) == good
