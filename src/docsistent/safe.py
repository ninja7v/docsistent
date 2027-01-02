"""Guards for running programs and fetching pages while surrounded by somebody else's files."""

from __future__ import annotations

import http.client
import ipaddress
import re
import shutil
import socket
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


def which(command: str) -> str | None:
    """Like shutil.which, but never a program in the current folder.

    Windows looks there first, so a downloaded repository could bring its own claude.exe or git.exe.
    """
    found = shutil.which(command)
    return None if found and found.startswith(".") else found


def clean(text: str) -> str:
    """Without control characters: names and messages from outside must not control the terminal."""
    return re.sub(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]", "", text)


def whole(text: str) -> str:
    """Without halves of characters, which no file and no program can take. Models and file names can have them."""
    return re.sub("[\ud800-\udfff]", "\ufffd", text)


def join(folder: Path, target: str) -> Path:
    """A path that a document gives, which has to be relative.

    Windows would log in to the server of a network path just to look at it. Raises ValueError.
    """
    if re.match(r"\s*(?:[\\/]|[a-zA-Z]:)", target):
        raise ValueError(f"not a relative path: {target}")
    return folder / target


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"redirected to {newurl}", headers, fp)


# urllib would send the API key along to wherever it is redirected.
open_without_redirects = urllib.request.build_opener(_NoRedirect).open


class OwnNetwork(OSError):
    """Something from outside points at this computer or at the network around it."""

    def __init__(self, host: str):
        super().__init__(f"{host} is in your own network")


def is_public(ip: str) -> bool:
    address = ipaddress.ip_address(ip.split("%")[0])
    address = getattr(address, "ipv4_mapped", None) or address
    return address.is_global and not address.is_multicast


def _addresses(host: str, port: int | None = None) -> list[str]:
    return list(dict.fromkeys(x[4][0] for x in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))


def in_own_network(url: str) -> bool:
    """Whether the host has an address that is not on the internet. False if it cannot be looked up."""
    try:
        return not all(map(is_public, _addresses(urllib.parse.urlsplit(url).hostname or "")))
    except (OSError, ValueError):
        return False


def same_server(url: str, other: str) -> bool:
    """Whether both are on one host and port. Another port can be another service, except for http and https."""

    def server(u):
        parts = urllib.parse.urlsplit(u)
        usual = {"http": 80, "https": 443}.get(parts.scheme)
        port = usual if parts.port is None else parts.port
        return parts.hostname, "usual" if port == usual else port

    try:
        return server(url) == server(other)
    except ValueError:
        return False


def _connect(address, timeout=None, source_address=None, **_) -> socket.socket:
    """Connects to the address that was checked: a second lookup of the name could give another one."""
    host, port = address
    ips = [ip for ip in _addresses(host, port) if is_public(ip)]
    if not ips:
        raise OwnNetwork(host if port in (80, 443) else f"{host}:{port}")
    for ip in ips:
        try:
            return socket.create_connection((ip, port), timeout, source_address)
        except OSError as e:
            error = e
    raise error


class _PublicHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._create_connection = _connect


class _PublicHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._create_connection = _connect


def _check_proxied(req: urllib.request.Request) -> None:
    """A proxy is usually in the own network itself, so only what it is asked for is checked, not the connection to it.

    It looks up the name again, and only it knows some names. What those lead to is for the proxy to decide.
    """
    if in_own_network(req.full_url):
        raise OwnNetwork(urllib.parse.urlsplit(req.full_url).hostname)


class _Guard:
    named: str | None = None  # an address in the own network whose server may be read, as the user named it

    def may(self, url: str) -> bool:
        return self.named is not None and same_server(url, self.named)


class _PublicHTTP(_Guard, urllib.request.HTTPHandler):
    def http_open(self, req):
        if self.may(req.full_url):
            return super().http_open(req)
        if not req.has_proxy():
            return self.do_open(_PublicHTTPConnection, req)
        _check_proxied(req)
        return self.do_open(http.client.HTTPConnection, req)


class _PublicHTTPS(_Guard, urllib.request.HTTPSHandler):
    def https_open(self, req):
        if self.may(req.full_url):
            return super().https_open(req)
        proxied = req.has_proxy() or req._tunnel_host
        if proxied:
            _check_proxied(req)
        connection = http.client.HTTPSConnection if proxied else _PublicHTTPSConnection
        return self.do_open(connection, req, context=self._context)


class PublicRedirects(_Guard, urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urllib.parse.urlsplit(newurl)
        if parts.scheme not in ("http", "https"):  # FTP would use a connection that is not checked
            raise urllib.error.HTTPError(req.full_url, code, f"redirected to {newurl}", headers, fp)
        try:
            public = is_public(parts.hostname or "")
        except ValueError:  # a name, which is looked up when connecting
            public = True
        if not public and not self.may(newurl):
            raise OwnNetwork(parts.netloc.rpartition("@")[2])
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def public_opener(redirects: type[PublicRedirects] = PublicRedirects, named: str | None = None):
    """Like urlopen, but it never connects to the own network, wherever names and redirects lead.

    Except to the server of the address `named`, and to nothing else there.
    """
    handlers = [_PublicHTTP(), _PublicHTTPS(), redirects()]
    for x in handlers:
        x.named = named
    return urllib.request.build_opener(*handlers).open


open_public = public_opener()
