import ipaddress
import socket
import time
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from ..parsing import table_to_markdown
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
import urllib3
from urllib3.exceptions import ConnectTimeoutError, NameResolutionError, NewConnectionError, ReadTimeoutError

MAX_PAGE_SIZE = 10 * 1024 * 1024
CONNECT_TIMEOUT = 5
READ_TIMEOUT = 20
TOTAL_DOWNLOAD_TIMEOUT = 60
MAX_REDIRECTS = 5
NON_CONTENT_TAGS = ["script", "style", "noscript", "template", "svg", "nav", "header", "footer", "aside", "form"]


class BlockedAddressError(ValueError):
    pass


def is_public_address(address):
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


BLOCKED_ADDRESS_MESSAGE = "URLs that point to private or internal addresses are not allowed."


class _PublicOnlyConnectionMixin:
    # Runs for every connection, including redirects. Resolve the host once, refuse
    # it if any address is internal, then connect only to the checked addresses so
    # DNS cannot change in between. TLS and the request happen after this.
    def _new_conn(self):
        try:
            addresses = socket.getaddrinfo(self._dns_host, self.port, type=socket.SOCK_STREAM)
        except socket.gaierror as error:
            raise NameResolutionError(self.host, self, error) from error
        if not addresses or any(not is_public_address(address[4][0]) for address in addresses):
            raise BlockedAddressError(BLOCKED_ADDRESS_MESSAGE)

        # Try IPv4 first: some networks return IPv6 addresses they cannot reach.
        addresses.sort(key=lambda address: address[0] != socket.AF_INET)
        timeout = self.timeout if isinstance(self.timeout, (int, float)) else None
        last_error = None
        for family, socket_type, protocol, _, address in addresses:
            sock = socket.socket(family, socket_type, protocol)
            try:
                for option in self.socket_options or []:
                    sock.setsockopt(*option)
                sock.settimeout(timeout)
                sock.connect(address)
                return sock
            except OSError as error:
                sock.close()
                last_error = error

        if isinstance(last_error, TimeoutError):
            raise ConnectTimeoutError(self, f"Connection to {self.host} timed out.") from last_error
        raise NewConnectionError(self, f"Failed to establish a new connection: {last_error}") from last_error


class _PublicHTTPConnection(_PublicOnlyConnectionMixin, HTTPConnection):
    pass


class _PublicHTTPSConnection(_PublicOnlyConnectionMixin, HTTPSConnection):
    pass


class _PublicHTTPConnectionPool(HTTPConnectionPool):
    ConnectionCls = _PublicHTTPConnection


class _PublicHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = _PublicHTTPSConnection


class _PublicOnlyAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {
            "http": _PublicHTTPConnectionPool,
            "https": _PublicHTTPSConnectionPool,
        }


def _public_session():
    session = requests.Session()
    # Ignore proxy settings so the connected address is always the website itself.
    session.trust_env = False
    session.max_redirects = MAX_REDIRECTS
    adapter = _PublicOnlyAdapter()
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


def url_to_blocks(url):
    parsed_url = urlparse(url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.hostname:
        raise ValueError("Enter a full http:// or https:// URL.")

    started = time.monotonic()
    try:
        with _public_session() as session, session.get(
            url,
            stream=True,
            timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
            headers={"User-Agent": "Mozilla/5.0 (compatible; DocumentAssistant/1.0)"},
        ) as response:
            response.raise_for_status()
            content_type = response.headers.get("content-type", "")
            if "html" not in content_type and "text/plain" not in content_type:
                raise ValueError(f"The URL did not return a web page ({content_type or 'unknown type'}).")

            content = bytearray()
            while True:
                # read1 returns as soon as any data arrives, unlike iter_content, which
                # waits for a full chunk: a server sending a byte at a time cannot
                # keep the download going past the total limit.
                block = response.raw.read1(64 * 1024, decode_content=True)
                if not block:
                    break
                content += block
                if len(content) > MAX_PAGE_SIZE:
                    raise ValueError("Web pages must be 10 MB or smaller.")
                if time.monotonic() - started > TOTAL_DOWNLOAD_TIMEOUT:
                    raise ValueError("The website took too long to respond.")
            content = bytes(content)
            encoding = response.encoding
    except requests.HTTPError as error:
        raise ValueError(f"The website returned HTTP {error.response.status_code}.") from error
    except requests.TooManyRedirects as error:
        raise ValueError("The URL redirected too many times.") from error
    except (requests.Timeout, ReadTimeoutError) as error:
        raise ValueError("The website took too long to respond.") from error
    # The raw reads above raise urllib3's own errors, which requests does not wrap.
    except (requests.RequestException, urllib3.exceptions.HTTPError, OSError) as error:
        raise ValueError("Could not connect to the website.") from error

    if "text/plain" in content_type:
        return _plain_text_blocks(content.decode(encoding or "utf-8", errors="replace"))
    return html_to_blocks(content)


STRUCTURE_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "table", "pre", "blockquote", "dt", "dd"}


def _plain_text_blocks(text):
    lines = (line.strip() for line in text.splitlines())
    return [{"type": "paragraph", "text": line, "page": None} for line in lines if line]


def html_to_blocks(html):
    """Headings, paragraphs, list items and tables of a web page, in reading order."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(NON_CONTENT_TAGS):
        tag.decompose()

    blocks = []
    for element in soup.find_all(STRUCTURE_TAGS):
        # Nested structure (a paragraph inside a list item or table) is covered by its outer element.
        if any(parent.name in STRUCTURE_TAGS for parent in element.parents):
            continue
        if element.name == "table":
            rows = [
                [cell.get_text(" ", strip=True) for cell in row.find_all(["th", "td"])]
                for row in element.find_all("tr")
            ]
            markdown = table_to_markdown(rows)
            if markdown:
                blocks.append({"type": "table", "text": markdown, "page": None})
            continue
        text = " ".join(element.get_text(" ", strip=True).split())
        if not text:
            continue
        if element.name[0] == "h":
            blocks.append({"type": "heading", "text": text, "level": int(element.name[1]), "page": None})
        elif element.name in {"li", "dd"}:
            blocks.append({"type": "paragraph", "text": f"- {text}", "page": None})
        else:
            blocks.append({"type": "paragraph", "text": text, "page": None})

    # Pages that put their text straight into <div>s have little structure to find;
    # fall back to their visible text so nothing is lost.
    structured_length = sum(len(block["text"]) for block in blocks)
    visible_text = "\n".join(line.strip() for line in soup.get_text("\n").splitlines() if line.strip())
    if structured_length < len(visible_text) * 0.5:
        return _plain_text_blocks(visible_text)
    return blocks
