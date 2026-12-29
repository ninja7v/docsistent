import os
import shutil
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from docsistent import chat, links
from docsistent.llm import LLM, LLMError
from docsistent.load import load
from docsistent.safe import which


@pytest.fixture
def redirect():
    """A server that redirects to a second one, and the requests that the second one gets."""
    got = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.do_GET()

        def do_GET(self):
            if self.server is second:
                got.append(self.headers.get("Authorization"))
                self.send_response(200)
            else:
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{second.server_port}/")
            self.end_headers()

        do_HEAD = do_GET

        def log_message(self, *a):
            pass

    first, second = (HTTPServer(("127.0.0.1", 0), Handler) for _ in range(2))
    for s in (first, second):
        threading.Thread(target=s.serve_forever, args=(0.01,), daemon=True).start()
    yield f"http://127.0.0.1:{first.server_port}", got
    for s in (first, second):
        s.shutdown()
        s.server_close()


def test_the_api_key_does_not_follow_a_redirect(redirect, monkeypatch):
    url, got = redirect
    monkeypatch.setenv("DOCSISTENT_API_KEY", "secret")
    with pytest.raises(LLMError, match="redirected"):
        chat.call("openai-compatible", url, "m", "s", "p", {})
    assert not got


def test_checked_links_do_not_lead_into_the_own_network(redirect):
    url, got = redirect
    assert links._status(url) == 302 and not got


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
