"""Finding the relay over a VPN or at home, and importing a setup link. No real network beyond
127.0.0.1, no real tailscale, and only made-up names and addresses."""
import json
import socket
import time
from types import SimpleNamespace as NS
from urllib.parse import parse_qs, urlsplit

import pytest

import discover
from mock_relay import TOKEN, MockRelay
from test_client import dead_port, relay

LINK = "soundripple://setup?v=1&token=tok%26en+1&tls=0&host=10.0.0.5%3A8765&host=100.64.0.7%3A9000"
ANYWHERE = lambda host: True  # lets the tests reach 127.0.0.1


# Setup links

def test_setup_link_gives_the_address_lines():
    lines = discover.parse_setup_link(LINK)
    assert lines == ["ws://10.0.0.5:8765/?token=tok%26en%201", "ws://100.64.0.7:9000/?token=tok%26en%201"]
    assert parse_qs(urlsplit(lines[0]).query)["token"] == ["tok&en 1"]
    assert discover.parse_setup_link(LINK.replace("tls=0", "tls=1"))[0].startswith("wss://")


@pytest.mark.parametrize("bad", [
    "", "ws://10.0.0.5:8765/?token=abc", "soundripple://setup", "soundripple://other?v=1&token=t&host=a%3A1",
    "soundripple://setup?v=2&token=t&host=a%3A1", "soundripple://setup?v=1&host=a%3A1",
    "soundripple://setup?v=1&token=t", "soundripple://setup?v=1&token=t&host=nohostport",
    "soundripple://setup?v=1&token=t&host=a%3A99999", "soundripple://setup?v=1&token=t&host=a%2Fb%3A1",
    "soundripple://[bad"])
def test_a_link_that_cannot_be_read_gives_nothing(bad):
    assert discover.parse_setup_link(bad) is None


def test_expanding_links_in_the_address_box():
    text = f"ws://old:1/?token=x\n  {LINK}\nnot a link soundripple://setup?v=9\nsoundripple://setup?v=9"
    out = discover.expand_setup_links(text).splitlines()
    assert out == ["ws://old:1/?token=x", "ws://10.0.0.5:8765/?token=tok%26en%201",
                   "ws://100.64.0.7:9000/?token=tok%26en%201", "not a link soundripple://setup?v=9",
                   "soundripple://setup?v=9"]
    assert discover.expand_setup_links("ws://a:1/?token=t") == "ws://a:1/?token=t"
    assert discover.expand_setup_links("") == ""


def test_saved_login():
    assert discover.saved_login(["ws://h/", "ws://10.0.0.5:9000/?token=abc"]) == ("abc", 9000, False)
    assert discover.saved_login(["wss://h/?token=abc"]) == ("abc", discover.RELAY_PORT, True)
    assert discover.saved_login(["ws://h:1/", "garbage"]) is None and discover.saved_login([]) is None


# Which addresses are asked at all

def test_only_private_and_vpn_addresses_are_acceptable():
    for good in ("10.1.2.3", "172.16.0.9", "172.31.255.1", "192.168.1.5", "100.64.0.1", "100.127.255.254"):
        assert discover.acceptable(good), good
    for bad in ("8.8.8.8", "127.0.0.1", "169.254.1.1", "100.128.0.1", "172.32.0.1", "0.0.0.0", "224.0.0.251",
                "fd7a::1", "::1", "soundripple", "", "10.0.0"):
        assert not discover.acceptable(bad), bad


# Probing

def test_hello_tells_a_relay_from_the_rest_and_checks_the_proof():
    with relay() as r, relay(hello="noproof") as noproof, relay(hello="wrongproof") as wrong, \
            relay(hello="otherhost") as elsewhere, relay(hello="old") as old, \
            relay(hello='{"app": "other"}') as other, relay(hello="not json") as junk:
        probe = lambda s, token=TOKEN: discover.probe_hello("127.0.0.1", s.port, False, token)
        assert probe(r) == {"name": "Test relay", "verified": True}
        assert probe(r, None) == {"name": "Test relay", "verified": False}, "no token: nothing to check"
        assert probe(r, "some-other-token") is None, "a relay that does not know our token"
        for fake in (noproof, wrong, elsewhere, old, other, junk):
            assert probe(fake) is None
        assert probe(noproof, None) == {"name": "Test relay", "verified": False}
        # What was sent: the Host it was dialed by, a fresh nonce each time, and never the token.
        assert r.hellos[0][1] == f"127.0.0.1:{r.port}"
        nonces = [parse_qs(urlsplit(path).query)["nonce"][0] for path, _ in r.hellos]
        assert len(set(nonces)) == len(nonces) == 3 and all(len(n) >= 16 for n in nonces)
        assert not any(TOKEN in path or TOKEN in str(host) for s in (r, noproof, wrong, elsewhere)
                       for path, host in s.hellos)
        assert not r.device_requests, "a probe asks for nothing else"
    assert discover.probe_hello("127.0.0.1", dead_port(), False, TOKEN) is None


def test_the_name_is_cleaned():
    with relay(name="  Tidy\x07 \n name " + "x" * 80) as r:
        got = discover.probe_hello("127.0.0.1", r.port, False, TOKEN)["name"]
        assert got.startswith("Tidy name x") and len(got) == discover.NAME_LENGTH
    with relay() as r:
        r.hello = '{"app": "soundripple", "kind": "relay", "name": 5}'
        assert discover.probe_hello("127.0.0.1", r.port, False, None) == {"name": "", "verified": False}


def test_probe_all_keeps_order_runs_side_by_side_and_skips_unacceptable():
    answers = {"10.0.0.1": {"v": 1}, "10.0.0.2": None, "10.0.0.3": {"v": 3}, "8.8.8.8": {"v": 8}}
    asked = []

    def probe(host, port, secure, token):
        asked.append(host)
        time.sleep(0.2)
        return answers[host]

    start = time.monotonic()
    got = discover.probe_all([(h, 1) for h in answers] * 2, False, TOKEN, probe)
    assert got == [("10.0.0.1", 1, {"v": 1}), ("10.0.0.3", 1, {"v": 3})]
    assert "8.8.8.8" not in asked, "a public address is never asked"
    assert time.monotonic() - start < 0.6, "probes run side by side"
    assert discover.probe_all([], False, None, probe) == []


# Where to look

def test_a_slow_name_lookup_gives_up():
    def slow(*args):
        time.sleep(1)
        return [(socket.AF_INET, 0, 0, "", ("100.64.0.9", 8765))]

    start = time.monotonic()
    assert discover.resolve_name("soundripple.", 8765, 0.1, slow) == []
    assert time.monotonic() - start < 0.5
    assert discover.resolve_name("soundripple.", 8765, 1, lambda *a: [(2, 1, 0, "", ("100.64.0.9", 8765))] * 2) == [
        "100.64.0.9"]

    def missing(*args):
        raise socket.gaierror("no such name")
    assert discover.resolve_name("soundripple.", 8765, 1, missing) == []


def status_json(*peers, suffix=None):
    data = {"BackendState": "Running", "Self": {"TailscaleIPs": ["100.64.0.1"], "Online": True},
            "Peer": {f"key{i}": p for i, p in enumerate(peers)}}
    if suffix:
        data["MagicDNSSuffix"] = suffix
    return json.dumps(data)


def test_tailscale_peers():
    run = lambda *c: status_json(
        {"HostName": "pc-one", "Online": True, "TailscaleIPs": ["100.64.0.2", "fd7a::2"]},
        {"HostName": "pc-two", "Online": False, "TailscaleIPs": ["100.64.0.3"]},
        {"HostName": "pc-three", "Online": True, "TailscaleIPs": ["100.64.0.4"]},
        {"HostName": "no-addresses", "Online": True})
    assert discover.tailscale_peers(discover.tailscale_status(run)) == ["100.64.0.2", "100.64.0.4"]
    for text in ("", "not json", "[]", '{"Peer": null}', '{"Peer": {"k": 5}}', '{"BackendState": "Stopped"}',
                 '{"Peer": {"k": {"Online": true, "TailscaleIPs": ["nope"]}}}'):
        assert discover.tailscale_peers(discover.tailscale_status(lambda *c: text)) == [], text
    asked = []
    discover.tailscale_status(lambda *c: asked.append(c) or "")
    assert asked == [("tailscale", "status", "--json")]


def test_the_well_known_name_is_fully_qualified():
    assert discover.well_known_names({}) == ["soundripple."]
    assert discover.well_known_names({"MagicDNSSuffix": "Tail-1.ts.net"}) == ["soundripple.", "soundripple.tail-1.ts.net."]
    assert discover.well_known_names({"CurrentTailnet": {"MagicDNSSuffix": "tail-1.ts.net."}})[1] == "soundripple.tail-1.ts.net."
    for bad in ("", "..", "a b", "x/y", 5, None, "-bad.net", "a" * 300):
        assert discover.well_known_names({"MagicDNSSuffix": bad}) == ["soundripple."], bad


def adapter(name, *ips, nice=None):
    return NS(name=name, nice_name=nice or name, ips=[NS(ip=ip, network_prefix=prefix) for ip, prefix in ips])


def test_vpn_subnets_are_small_private_and_not_ours():
    adapters = [
        adapter("wg0", ("10.8.0.2", 24)),                      # swept, own address left out
        adapter("{GUID}", ("172.20.1.9", 28), nice="ZeroTier One Virtual Port"),
        adapter("{GUID2}", ("10.9.0.2", 16), nice="NetBird"),  # bigger than a /24: not swept
        adapter("Tailscale", ("100.64.0.1", 32)),              # read from its client instead
        adapter("Cloudflare WARP", ("100.96.0.2", 24)),        # nothing to sweep
        adapter("Ethernet", ("192.168.1.5", 24)),              # the home network is not a VPN
        adapter("vEthernet (WSL)", ("172.30.0.1", 24)),        # a virtual machine
        adapter("tun9", ("8.8.8.8", 24)),                      # not a private range
        adapter("tun10", ("10.7.0.2", 24), ("fe80::1", 64)),   # IPv6 is not a string in ifaddr
    ]
    adapters[-1].ips[1].ip = ("fe80::1", 0, 0)
    hosts = discover.vpn_subnets(adapters)
    assert "10.8.0.2" not in hosts and "10.8.0.1" in hosts and "10.8.0.254" in hosts
    assert len([h for h in hosts if h.startswith("10.8.0.")]) == 253
    assert "172.20.1.1" in hosts and "172.20.1.9" not in hosts and "172.20.1.14" in hosts
    assert not any(h.startswith(("10.9.", "100.", "192.168.", "172.30.", "8.8.")) for h in hosts), hosts
    assert "10.7.0.1" in hosts
    assert discover.vpn_subnets([]) == []


# Putting it together

SAVED = ["ws://192.168.1.50:8765/?token=" + TOKEN]
NOTHING = dict(resolve=lambda *a: [], run=lambda *c: "", adapters=[], browse=lambda: [])


def fake_probe(answers):
    """answers: host -> {"name", "verified"} or None. Records what each probe was given."""
    asked = []

    def probe(host, port, secure, token):
        asked.append((host, port, secure, token))
        answer = answers.get(host)
        if answer and token is None:
            return {"name": answer["name"], "verified": False}
        return answer
    probe.asked = asked
    return probe


def ok(name="Test relay"):
    return {"name": name, "verified": True}


def test_without_a_saved_token_relays_are_listed_unverified_and_no_line_is_made():
    probe = fake_probe({"100.64.0.8": ok("Den")})
    kw = dict(NOTHING, resolve=lambda n, p: ["100.64.0.8"], probe=probe)
    assert discover.find([], **kw) == [{"host": "100.64.0.8", "port": 8765, "secure": False, "name": "Den",
                                        "verified": False}]
    assert discover.candidates([], **kw) == [] and discover.candidates(["ws://h:1/"], **kw) == []
    assert all(token is None for *_, token in probe.asked)


def test_only_a_relay_that_proved_the_token_gives_a_line():
    probe = fake_probe({"100.64.0.8": None, "100.64.0.9": ok()})  # the first said hello without a proof
    got = discover.candidates(SAVED, **dict(NOTHING, resolve=lambda n, p: ["100.64.0.8", "100.64.0.9"], probe=probe))
    assert got == [f"ws://100.64.0.9:8765/?token={TOKEN}"], got
    assert discover.candidates(SAVED, **dict(NOTHING, resolve=lambda n, p: ["100.64.0.8"], probe=probe)) == []


def test_sources_run_in_order_and_the_first_with_an_answer_wins():
    calls = []
    status = status_json({"Online": True, "TailscaleIPs": ["100.64.0.4"]}, suffix="tail-1.ts.net")

    def resolve(name, port):
        calls.append(name)
        return []

    def browse():
        calls.append("mdns")
        return [("192.168.1.9", 8800)]

    def run(*c):
        calls.append("tailscale")
        return status

    answers = {"100.64.0.4": ok("Far")}
    got = discover.find(SAVED, resolve=resolve, run=run, adapters=[adapter("wg0", ("10.8.0.2", 30))], browse=browse,
                        probe=fake_probe(answers))
    assert [r["host"] for r in got] == ["100.64.0.4"]
    assert calls == ["tailscale", "soundripple.", "soundripple.tail-1.ts.net.", "mdns"], calls
    # A name that answers stops everything after it.
    calls.clear()
    got = discover.find(SAVED, resolve=lambda n, p: ["100.64.0.4"], run=lambda *c: "",
                        browse=lambda: pytest.fail("no"), adapters=[], probe=fake_probe(answers))
    assert [r["host"] for r in got] == ["100.64.0.4"]


def test_the_home_announcement_gives_its_own_port_and_the_saved_scheme():
    probe = fake_probe({"192.168.1.9": ok("Hall")})
    got = discover.find(["wss://home:9443/?token=" + TOKEN], **dict(NOTHING, browse=lambda: [("192.168.1.9", 8800)],
                                                                      probe=probe))
    assert got == [{"host": "192.168.1.9", "port": 8800, "secure": True, "name": "Hall", "verified": True}]
    assert probe.asked == [("192.168.1.9", 8800, True, TOKEN)]


def test_a_vpn_subnet_is_the_last_resort_and_the_port_follows_the_saved_address():
    probe = fake_probe({"10.8.0.1": ok()})
    got = discover.candidates(["wss://home:9443/?token=" + TOKEN],
                              **dict(NOTHING, adapters=[adapter("wg0", ("10.8.0.2", 30))], probe=probe))
    assert got == [f"wss://10.8.0.1:9443/?token={TOKEN}"], got
    assert probe.asked == [("10.8.0.1", 9443, True, TOKEN)], probe.asked


def test_public_and_odd_addresses_are_never_asked():
    probe = fake_probe({"8.8.8.8": ok(), "127.0.0.1": ok(), "169.254.3.3": ok()})
    kw = dict(NOTHING, resolve=lambda n, p: ["8.8.8.8", "127.0.0.1"], browse=lambda: [("169.254.3.3", 8765)],
              probe=probe)
    assert discover.find(SAVED, **kw) == [] and probe.asked == []


def test_a_lookalike_never_gets_the_token_and_the_real_relay_does(monkeypatch):
    """The probes are real, against mock relays on 127.0.0.1 (the allowed check is lifted for that)."""
    for lookalike in ("noproof", "wrongproof", "otherhost", "old"):
        with relay(hello=lookalike) as fake:
            kw = dict(NOTHING, resolve=lambda n, p: ["127.0.0.1"], allowed=ANYWHERE)
            saved = [f"ws://203.0.113.9:{fake.port}/?token={TOKEN}"]
            assert discover.candidates(saved, **kw) == [], lookalike
            assert not any(TOKEN in path for path, _ in fake.hellos), "the token was sent to a lookalike"
    with relay() as real:
        saved = [f"ws://203.0.113.9:{real.port}/?token={TOKEN}"]
        kw = dict(NOTHING, resolve=lambda n, p: ["127.0.0.1"], allowed=ANYWHERE)
        assert discover.candidates(saved, **kw) == [f"ws://127.0.0.1:{real.port}/?token={TOKEN}"]
        assert not any(TOKEN in path for path, _ in real.hellos), "the token is never sent, only a proof of it"
        monkeypatch.setattr(discover, "RELAY_PORT", real.port)
        assert discover.find([], **kw)[0]["verified"] is False
