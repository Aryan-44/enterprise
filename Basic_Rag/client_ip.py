"""The address of whoever sent a request, behind Render's proxies and the website's.

Render serves through Cloudflare, which sets CF-Connecting-IP and True-Client-IP to
the address that connected to it. A client cannot forge them: Cloudflare refuses a
request that sends CF-Connecting-IP and overwrites True-Client-IP. X-Forwarded-For
can be forged (anything the client sends is kept at its start, and Cloudflare's
and Render's own hops follow), so it is only a fallback for other setups.

Requests from the website arrive from the frontend server, whose address is shared
by every visitor. The frontend therefore sends the browser's address in X-Client-IP,
which is trusted only together with the shared FRONTEND_PROXY_SECRET.
"""
import hmac
import ipaddress

from .Text_extractors.url_to_text import is_public_address

PROXY_SECRET_HEADER = "x-frontend-proxy-secret"
CLIENT_IP_HEADER = "x-client-ip"
EDGE_HEADERS = ("cf-connecting-ip", "true-client-ip")


def _address(value):
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def is_public(address):
    try:
        return is_public_address(address)
    except ValueError:
        return False


def client_ip(headers, peer, proxy_secret=None):
    """The client's address for rate limiting: a trusted X-Client-IP, else the address
    Cloudflare saw, else the right-most public X-Forwarded-For entry, else the peer."""
    if proxy_secret:
        supplied = headers.get(PROXY_SECRET_HEADER, "")
        forwarded = _address(headers.get(CLIENT_IP_HEADER, ""))
        if forwarded and hmac.compare_digest(supplied.encode(), proxy_secret.encode()):
            return forwarded
    for name in EDGE_HEADERS:
        address = _address(headers.get(name, ""))
        if address:
            return address
    for entry in reversed(headers.get("x-forwarded-for", "").split(",")):
        address = _address(entry)
        if address and is_public(address):
            return address
    return peer or "unknown"
