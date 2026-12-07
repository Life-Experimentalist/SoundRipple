import types

import api
import discover

KEY = "d-0123456789ab." + "k" * 43


def adapter(name, ip):
    return types.SimpleNamespace(name=name, nice_name=name, ips=[types.SimpleNamespace(ip=ip, network_prefix=24)])


def test_attached_means_this_network_and_no_vpn():
    adapters = [adapter("Wi-Fi", "192.168.1.5"), adapter("wg0", "10.9.0.2")]
    assert discover.attached("192.168.1.20", adapters)
    assert not discover.attached("192.168.2.20", adapters)
    assert not discover.attached("10.9.0.1", adapters)


def test_joins_only_the_one_relay_that_offers_it():
    def run(answers):
        return discover.join_home("PC", browse=lambda: list(answers), near=lambda host: True,
                                  probe=lambda h, p, s, t: answers[(h, p)], ask=lambda h, p, n: KEY)

    yes = {"name": "Home", "verified": False, "join": True}
    joined = run({("192.168.1.9", 8765): yes})
    assert joined["line"] == f"ws://192.168.1.9:8765/?token={KEY}"
    assert run({("192.168.1.9", 8765): {"name": "Home", "verified": False}}) is None
    assert run({("192.168.1.9", 8765): yes, ("192.168.1.8", 8765): dict(yes, name="Other")}) is None
    assert run({("192.168.1.9", 8765): yes, ("192.168.1.8", 8765): yes}) is None  # copied name


def test_the_app_saves_the_joined_address_once(tmp_path):
    calls = []

    def joiner():
        calls.append(1)
        return {"host": "192.168.1.9", "name": "Home", "line": f"ws://192.168.1.9:8765/?token={KEY}"}

    app = api.Api(str(tmp_path / "settings.json"), finder=lambda saved: [], joiner=joiner,
                  local_engine=types.SimpleNamespace())
    assert app.find_nearby()["state"] == "joined"
    assert app.find_nearby() is None and len(calls) == 1
