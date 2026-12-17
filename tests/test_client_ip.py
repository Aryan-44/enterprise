from Basic_Rag.client_ip import client_ip

SECRET = "shared-proxy-secret"


def test_the_address_render_appended_is_used_not_a_forged_one():
    # A client sent "1.2.3.4" itself; Render appended the real address.
    assert client_ip({"x-forwarded-for": "1.2.3.4, 81.2.69.9"}, "10.0.0.2") == "81.2.69.9"


def test_internal_hops_after_the_client_are_skipped():
    headers = {"x-forwarded-for": "81.2.69.9, 10.1.2.3, 172.16.0.4"}
    assert client_ip(headers, "10.0.0.2") == "81.2.69.9"


def test_without_a_public_forwarded_address_the_connecting_address_is_used():
    assert client_ip({}, "127.0.0.1") == "127.0.0.1"
    assert client_ip({"x-forwarded-for": "not-an-ip, 10.0.0.1"}, "192.168.1.5") == "192.168.1.5"
    assert client_ip({}, None) == "unknown"


def test_the_websites_browser_address_is_trusted_only_with_the_secret():
    headers = {"x-forwarded-for": "93.184.216.20", "x-client-ip": "81.2.69.9", "x-frontend-proxy-secret": SECRET}
    assert client_ip(headers, "10.0.0.2", SECRET) == "81.2.69.9"

    forged = {**headers, "x-frontend-proxy-secret": "guess"}
    assert client_ip(forged, "10.0.0.2", SECRET) == "93.184.216.20"
    # Without a secret configured, X-Client-IP is never trusted.
    assert client_ip(headers, "10.0.0.2", None) == "93.184.216.20"
    # A trusted header must still hold an address.
    assert client_ip({**headers, "x-client-ip": "anything"}, "10.0.0.2", SECRET) == "93.184.216.20"


def test_ipv6_addresses_work():
    assert client_ip({"x-forwarded-for": "2001:db8::1, 2606:4700::1111"}, None) == "2606:4700::1111"


# Header shapes recorded on the live Render service.
DIRECT = {
    "x-forwarded-for": "192.140.152.167, 104.23.160.215, 10.196.107.79",
    "cf-connecting-ip": "192.140.152.167",
    "true-client-ip": "192.140.152.167",
}
FORGED = {
    "x-forwarded-for": "9.9.9.9,192.140.152.167, 104.23.160.104, 10.196.107.79",
    "cf-connecting-ip": "192.140.152.167",
    "true-client-ip": "192.140.152.167",
}
VIA_WEBSITE = {
    "x-forwarded-for": "192.140.152.167, 104.23.160.192, 10.198.101.12,74.220.48.202, 104.22.72.41, 10.196.107.79",
    "cf-connecting-ip": "74.220.48.202",
    "true-client-ip": "74.220.48.202",
}


def test_on_render_the_address_cloudflare_saw_is_used():
    # Not the Cloudflare edge (104.23.x), which changes from request to request.
    assert client_ip(DIRECT, "192.140.152.167") == "192.140.152.167"


def test_a_forged_x_forwarded_for_changes_nothing_on_render():
    # Uvicorn even reports the forged address as the peer.
    assert client_ip(FORGED, "9.9.9.9") == "192.140.152.167"


def test_website_requests_are_the_frontends_address_unless_vouched_for():
    assert client_ip(VIA_WEBSITE, "192.140.152.167") == "74.220.48.202"
    vouched = {**VIA_WEBSITE, "x-client-ip": "192.140.152.167", "x-frontend-proxy-secret": SECRET}
    assert client_ip(vouched, "192.140.152.167", SECRET) == "192.140.152.167"
