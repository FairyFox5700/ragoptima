"""Phase 2: restricted path language and SSRF egress policy."""

from __future__ import annotations

import pytest

from ragoptima.connectors.paths import MISSING, PathError, get_all, get_value, set_value
from ragoptima.connectors.ssrf import EgressPolicy, SSRFError, classify_ip, resolve_target

# --- paths -----------------------------------------------------------------------------

DOC = {"data": {"answer": "A", "items": [{"id": "d1", "s": 0.5}, {"id": "d2", "s": 0.25}]},
       "a-b": {"c_d": 1}, "weird key": 2}


def test_get_value_dotted_index_and_negative_index():
    assert get_value(DOC, "data.answer") == "A"
    assert get_value(DOC, "data.items[0].id") == "d1"
    assert get_value(DOC, "data.items[-1].id") == "d2"
    assert get_value(DOC, "a-b.c_d") == 1
    assert get_value(DOC, "['weird key']") == 2


def test_get_value_missing_returns_sentinel_or_default():
    assert get_value(DOC, "data.nope") is MISSING
    assert get_value(DOC, "data.items[9].id") is MISSING
    assert get_value(DOC, "data.nope", default=None) is None
    assert get_value(DOC, "data.answer.deeper") is MISSING  # str is not a container


def test_get_all_wildcard():
    assert get_all(DOC, "data.items[*].id") == ["d1", "d2"]
    assert get_all(DOC, "data.nope[*].id") == []
    assert get_all(DOC, "data.answer") == ["A"]


@pytest.mark.parametrize("bad", ["", ".a", "a..b", "a[", "a[x]", "a.b()", "__import__('os')",
                                 "a;b", "a" * 300, "a[0][1][2][3][4][5][6][7][8][9][1][2][3][4][5][6][7]",
                                 "a b", "$(whoami)"])
def test_invalid_paths_rejected(bad):
    with pytest.raises(PathError):
        get_value(DOC, bad)


def test_set_value_builds_nested_structures_without_mutating_shared_state():
    body: dict = {}
    set_value(body, "retrieval.options.top_k", 5)
    set_value(body, "filters[0].name", "x")
    assert body == {"retrieval": {"options": {"top_k": 5}}, "filters": [{"name": "x"}]}


def test_set_value_rejects_wildcards_negative_indices_and_type_conflicts():
    with pytest.raises(PathError):
        set_value({}, "a[*]", 1)
    with pytest.raises(PathError):
        set_value({}, "a[-1]", 1)
    with pytest.raises(PathError, match="conflict"):
        set_value({"a": 1}, "a.b", 2)
    with pytest.raises(PathError):
        set_value({}, "a[1000]", 1)


# --- SSRF ------------------------------------------------------------------------------


def _fake(mapping):
    def resolver(host: str, port: int) -> list[str]:
        if host not in mapping:
            raise OSError("NXDOMAIN")
        return mapping[host]
    return resolver


PUBLIC = "93.184.216.34"
STRICT = EgressPolicy()


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://localhost/", "http://10.1.2.3/", "http://172.16.0.9/",
    "http://192.168.1.1/", "http://169.254.169.254/latest/meta-data/", "http://[::1]/",
    "http://[fd00:ec2::254]/", "http://[::ffff:127.0.0.1]/", "http://[::ffff:7f00:1]/",
    "http://0.0.0.0/", "http://2130706433/", "http://0x7f000001/", "http://017700000001/",
    "http://127.1/", "http://100.64.0.1/", "http://100.100.100.200/", "http://224.0.0.1/",
    "http://[fe80::1]/", "http://[64:ff9b::7f00:1]/", "http://[2002:7f00:1::]/",
    "http://metadata.google.internal/", "http://169.254.170.2/", "http://192.0.0.192/",
    "http://255.255.255.255/",
])
def test_private_loopback_linklocal_and_metadata_targets_are_blocked(url):
    with pytest.raises(SSRFError):
        resolve_target(url, EgressPolicy(allow_insecure_http=True))


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://example.com/", "gopher://example.com/", "javascript:alert(1)",
    "http://user:pw@example.com/", "http://example.com\\@127.0.0.1/", "http:///nohost",
    "http://exa mple.com/", "https://example.com:0/", "https://example.com:99999/", "",
    "//example.com/", "http://[::1/", "https://example.com/\nHost: evil",
])
def test_malformed_or_dangerous_urls_are_rejected(url):
    with pytest.raises(SSRFError):
        resolve_target(url, EgressPolicy(allow_insecure_http=True),
                       resolver=_fake({"example.com": [PUBLIC]}))


def test_plain_http_is_blocked_by_default_but_https_passes():
    r = _fake({"api.example.com": [PUBLIC]})
    with pytest.raises(SSRFError, match="https"):
        resolve_target("http://api.example.com/q", STRICT, resolver=r)
    t = resolve_target("https://api.example.com/q?x=1", STRICT, resolver=r)
    assert (t.scheme, t.host, t.port, t.addresses) == ("https", "api.example.com", 443, [PUBLIC])
    assert t.path_and_query == "/q?x=1"


def test_hostname_resolving_to_private_address_is_blocked():
    r = _fake({"evil.example.com": ["10.0.0.5"]})
    with pytest.raises(SSRFError, match="private"):
        resolve_target("https://evil.example.com/", STRICT, resolver=r)


def test_mixed_public_and_private_records_are_blocked():
    r = _fake({"mixed.example.com": [PUBLIC, "127.0.0.1"]})
    with pytest.raises(SSRFError):
        resolve_target("https://mixed.example.com/", STRICT, resolver=r)


def test_unresolvable_host_is_an_error_not_a_pass():
    with pytest.raises(SSRFError, match="resolve"):
        resolve_target("https://nx.example.com/", STRICT, resolver=_fake({}))


def test_allow_private_networks_permits_private_but_never_link_local_or_metadata():
    pol = EgressPolicy(allow_private_networks=True, allow_insecure_http=True)
    for ok in ("http://127.0.0.1:8080/", "http://10.0.0.7/", "http://192.168.0.2/",
               "http://[::1]:9/"):
        assert resolve_target(ok, pol).addresses
    for bad in ("http://169.254.169.254/", "http://[fe80::1]/", "http://metadata.google.internal/",
                "http://100.100.100.200/", "http://0.0.0.0/", "http://224.0.0.1/"):
        with pytest.raises(SSRFError):
            resolve_target(bad, pol)


def test_trusted_internal_hosts_are_exempt_from_the_private_check_only():
    pol = EgressPolicy(trusted_internal_hosts=["rag.corp.internal"])
    r = _fake({"rag.corp.internal": ["10.2.3.4"], "other.corp.internal": ["10.2.3.5"],
               "rag2.corp.internal": ["169.254.169.254"]})
    assert resolve_target("https://rag.corp.internal/", pol, resolver=r).addresses == ["10.2.3.4"]
    with pytest.raises(SSRFError):
        resolve_target("https://other.corp.internal/", pol, resolver=r)
    pol2 = EgressPolicy(trusted_internal_hosts=["rag2.corp.internal"])
    with pytest.raises(SSRFError):
        resolve_target("https://rag2.corp.internal/", pol2, resolver=r)


def test_allow_list_restricts_hosts_with_wildcards():
    pol = EgressPolicy(allowed_hosts=["api.example.com", "*.rag.example.org"])
    r = _fake({"api.example.com": [PUBLIC], "x.rag.example.org": [PUBLIC],
               "other.example.com": [PUBLIC], "rag.example.org": [PUBLIC]})
    assert resolve_target("https://api.example.com/", pol, resolver=r)
    assert resolve_target("https://x.rag.example.org/", pol, resolver=r)
    for h in ("other.example.com", "rag.example.org"):
        with pytest.raises(SSRFError, match="allow-list"):
            resolve_target(f"https://{h}/", pol, resolver=r)


def test_allowed_ports():
    pol = EgressPolicy(allowed_ports=[443, 8443])
    r = _fake({"a.example.com": [PUBLIC]})
    assert resolve_target("https://a.example.com:8443/", pol, resolver=r).port == 8443
    with pytest.raises(SSRFError, match="port"):
        resolve_target("https://a.example.com:22/", pol, resolver=r)


def test_dns_names_are_normalised_case_and_trailing_dot():
    pol = EgressPolicy(allowed_hosts=["api.example.com"])
    r = _fake({"api.example.com": [PUBLIC]})
    assert resolve_target("https://API.Example.com./x", pol, resolver=r).host == "api.example.com"


def test_classify_ip_reasons():
    assert classify_ip("127.0.0.1") == "loopback"
    assert classify_ip("10.0.0.1") == "private"
    assert classify_ip("169.254.169.254") == "metadata"
    assert classify_ip("169.254.1.1") == "link_local"
    assert classify_ip("::ffff:10.0.0.1") == "private"
    assert classify_ip("93.184.216.34") is None
    assert classify_ip("2606:2800:220:1:248:1893:25c8:1946") is None
