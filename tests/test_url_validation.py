import pytest

from Basic_Rag.Text_extractors.url_to_text import BlockedAddressError, html_to_blocks, is_public_address, url_to_blocks


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.5.4",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "fe80::1",
        "fc00::1",
        "::ffff:127.0.0.1",
    ],
)
def test_internal_addresses_are_not_public(address):
    assert not is_public_address(address)


@pytest.mark.parametrize("address", ["93.184.216.34", "1.1.1.1", "2606:4700:4700::1111"])
def test_public_addresses_are_public(address):
    assert is_public_address(address)


@pytest.mark.parametrize(
    "url",
    ["file:///etc/passwd", "ftp://example.com/file", "javascript:alert(1)", "example.com", "http://"],
)
def test_non_http_urls_are_rejected(url):
    with pytest.raises(ValueError, match="http"):
        url_to_blocks(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://localhost:8000/api/chats",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/",
        "http://[::1]/",
    ],
)
def test_internal_urls_are_blocked_before_connecting(url):
    with pytest.raises(BlockedAddressError):
        url_to_blocks(url)


def test_html_keeps_headings_lists_and_tables_in_order():
    html = b"""<html><head><style>p {}</style><script>var x;</script></head><body>
      <nav>Menu</nav><h1>Guide</h1><p>Intro text.</p>
      <h2>Setup</h2><ul><li>Install <b>it</b></li><li>Run it</li></ul>
      <table><tr><th>Name</th><th>Value</th></tr><tr><td>a|b</td><td>1</td></tr></table>
      <footer>Copyright</footer></body></html>"""
    blocks = html_to_blocks(html)
    assert [(b["type"], b.get("level"), b["text"]) for b in blocks] == [
        ("heading", 1, "Guide"),
        ("paragraph", None, "Intro text."),
        ("heading", 2, "Setup"),
        ("paragraph", None, "- Install it"),
        ("paragraph", None, "- Run it"),
        ("table", None, "| Name | Value |\n|---|---|\n| a\\|b | 1 |"),
    ]


def test_pages_without_structure_fall_back_to_their_text():
    html = b"<html><body><div>Line one of the article.</div><div>Line two of the article.</div></body></html>"
    assert [b["text"] for b in html_to_blocks(html)] == ["Line one of the article.", "Line two of the article."]
