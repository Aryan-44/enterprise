"""The web page fetcher against a real local HTTP server.

The server runs on 127.0.0.1, which the fetcher normally refuses, so these tests
treat exactly that address as public. Every other internal address stays blocked.
"""
import gzip
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from Basic_Rag.Text_extractors import url_to_text
from Basic_Rag.Text_extractors.url_to_text import BlockedAddressError, url_to_blocks

PAGE = b"<html><body><h1>Guide</h1><p>The budget is five million dollars.</p></body></html>"


class Handler(BaseHTTPRequestHandler):
    connections = []

    def log_message(self, *args):
        pass

    def send(self, status, body=b"", content_type="text/html", headers=()):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, location):
        self.send(302, headers=[("Location", location), ("Content-Length", "0")])

    def do_GET(self):
        Handler.connections.append(self.path)
        port = self.server.server_address[1]
        routes = {
            "/page": lambda: self.send(200, PAGE),
            "/text": lambda: self.send(200, b"First line.\nSecond line.", "text/plain; charset=utf-8"),
            "/redirect-to-page": lambda: self.redirect("/page"),
            "/redirect-to-metadata": lambda: self.redirect("http://169.254.169.254/latest/meta-data/"),
            "/redirect-to-private": lambda: self.redirect("http://10.0.0.1/admin"),
            "/redirect-to-localhost": lambda: self.redirect(f"http://localhost:{port}/page"),
            "/redirect-to-file": lambda: self.redirect("file:///etc/passwd"),
            "/redirect-loop": lambda: self.redirect("/redirect-loop"),
            "/pdf": lambda: self.send(200, b"%PDF-1.7", "application/pdf"),
            "/missing": lambda: self.send(404, b"Not here"),
            "/big": lambda: self.send(200, b"<p>" + b"x" * 5000 + b"</p>"),
            "/slow-headers": self.slow_headers,
            "/drip": self.drip,
            "/trickle": self.trickle,
            "/gzip": lambda: self.send(200, gzip.compress(PAGE), headers=[("Content-Encoding", "gzip")]),
            "/gzip-bomb": lambda: self.send(
                200, gzip.compress(b"<p>" + b"0" * 50 * 1024 * 1024), headers=[("Content-Encoding", "gzip")]
            ),
        }
        routes.get(self.path, lambda: self.send(404))()

    def slow_headers(self):
        time.sleep(2)
        self.send(200, PAGE)

    def drip(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        try:
            for _ in range(40):
                self.wfile.write(b"<p>more</p>" * 2000)
                self.wfile.flush()
                time.sleep(0.1)
        except OSError:
            pass  # the fetcher gave up and closed the connection


    def trickle(self):
        # One byte at a time, each within the read timeout: only the total limit stops it.
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        try:
            for _ in range(60):
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(0.2)
        except OSError:
            pass


@pytest.fixture
def server(monkeypatch):
    really_public = url_to_text.is_public_address
    monkeypatch.setattr(url_to_text, "is_public_address", lambda address: address == "127.0.0.1" or really_public(address))
    Handler.connections = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def test_a_public_page_is_fetched(server):
    assert [block["text"] for block in url_to_blocks(f"{server}/page")] == ["Guide", "The budget is five million dollars."]
    assert [block["text"] for block in url_to_blocks(f"{server}/text")] == ["First line.", "Second line."]


def test_redirects_within_public_addresses_are_followed(server):
    assert url_to_blocks(f"{server}/redirect-to-page")[0]["text"] == "Guide"
    assert Handler.connections == ["/redirect-to-page", "/page"]


@pytest.mark.parametrize("path", ["/redirect-to-metadata", "/redirect-to-private", "/redirect-to-localhost"])
def test_redirects_to_internal_addresses_are_blocked(server, path):
    with pytest.raises(BlockedAddressError):
        url_to_blocks(f"{server}{path}")
    assert Handler.connections == [path], "the internal address must never be requested"


def test_redirects_to_other_schemes_are_refused(server):
    with pytest.raises(ValueError, match="Could not connect"):
        url_to_blocks(f"{server}/redirect-to-file")


def test_redirect_loops_stop(server):
    with pytest.raises(ValueError, match="redirected too many times"):
        url_to_blocks(f"{server}/redirect-loop")
    assert len(Handler.connections) == url_to_text.MAX_REDIRECTS + 1


def test_a_host_with_any_internal_address_is_blocked_before_connecting(monkeypatch):
    def resolve(host, port, *args, **kwargs):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port)),
        ]

    def no_connections(*args, **kwargs):
        raise AssertionError("no connection may be opened")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "socket", no_connections)
    with pytest.raises(BlockedAddressError):
        url_to_blocks("http://rebinding.example/")


def test_slow_servers_time_out(server, monkeypatch):
    monkeypatch.setattr(url_to_text, "READ_TIMEOUT", 0.5)
    started = time.monotonic()
    with pytest.raises(ValueError, match="took too long"):
        url_to_blocks(f"{server}/slow-headers")
    assert time.monotonic() - started < 1.9


def test_downloads_that_never_finish_are_stopped(server, monkeypatch):
    monkeypatch.setattr(url_to_text, "TOTAL_DOWNLOAD_TIMEOUT", 0.5)
    monkeypatch.setattr(url_to_text, "MAX_PAGE_SIZE", 100 * 1024 * 1024)
    started = time.monotonic()
    with pytest.raises(ValueError, match="took too long"):
        url_to_blocks(f"{server}/drip")
    assert time.monotonic() - started < 3


def test_a_byte_at_a_time_cannot_outlast_the_total_limit(server, monkeypatch):
    monkeypatch.setattr(url_to_text, "READ_TIMEOUT", 1)
    monkeypatch.setattr(url_to_text, "TOTAL_DOWNLOAD_TIMEOUT", 1)
    started = time.monotonic()
    with pytest.raises(ValueError, match="took too long"):
        url_to_blocks(f"{server}/trickle")
    assert time.monotonic() - started < 3


def test_pages_over_the_size_limit_are_refused(server, monkeypatch):
    monkeypatch.setattr(url_to_text, "MAX_PAGE_SIZE", 1000)
    with pytest.raises(ValueError, match="10 MB or smaller"):
        url_to_blocks(f"{server}/big")


def test_compressed_pages_are_decoded(server):
    assert url_to_blocks(f"{server}/gzip")[0]["text"] == "Guide"


def test_a_small_download_that_unpacks_into_a_huge_page_is_refused(server, monkeypatch):
    monkeypatch.setattr(url_to_text, "MAX_PAGE_SIZE", 1024 * 1024)
    with pytest.raises(ValueError, match="10 MB or smaller"):
        url_to_blocks(f"{server}/gzip-bomb")


def test_other_content_and_errors_are_explained(server):
    with pytest.raises(ValueError, match="did not return a web page"):
        url_to_blocks(f"{server}/pdf")
    with pytest.raises(ValueError, match="HTTP 404"):
        url_to_blocks(f"{server}/missing")
