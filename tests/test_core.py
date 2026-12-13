import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import ctfmon_core as core  # noqa: E402

IP_ADDR_OUTPUT = """\
1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever preferred_lft forever
2: enp3s0    inet 192.168.1.50/24 brd 192.168.1.255 scope global dynamic enp3s0\\       valid_lft 1d
3: wlp2s0    inet 192.168.1.77/24 brd 192.168.1.255 scope global wlp2s0\\       valid_lft 1d
4: docker0    inet 172.17.0.1/16 brd 172.17.255.255 scope global docker0\\       valid_lft forever
5: wg0    inet 10.8.0.2/24 scope global wg0\\       valid_lft forever
6: tun1    inet 10.10.14.9/23 scope global tun1\\       valid_lft forever
7: tun0    inet 10.10.14.5/23 scope global tun0\\       valid_lft forever
8: eth1@if9    inet 10.0.3.4/24 scope global eth1\\       valid_lft forever
"""

ROUTE_OUTPUT = """\
default via 10.10.14.1 dev tun0
default via 192.168.1.1 dev wlp2s0 proto dhcp metric 600
default via 192.168.1.1 dev enp3s0 proto dhcp metric 100
"""


class ParseTests(unittest.TestCase):
    def test_parse_ip_addr(self):
        addrs = core.parse_ip_addr(IP_ADDR_OUTPUT)
        self.assertIn(("enp3s0", "192.168.1.50"), addrs)
        self.assertIn(("eth1", "10.0.3.4"), addrs)  # @ifN eki atılır
        self.assertEqual(len(addrs), 8)

    def test_parse_default_route_devs(self):
        self.assertEqual(core.parse_default_route_devs(ROUTE_OUTPUT), ["tun0", "wlp2s0", "enp3s0"])


class PickTests(unittest.TestCase):
    def setUp(self):
        self.addrs = core.parse_ip_addr(IP_ADDR_OUTPUT)

    def test_vpn_prefers_tun0(self):
        self.assertEqual(core.pick_vpn(self.addrs), "10.10.14.5")

    def test_vpn_falls_back_to_wireguard(self):
        addrs = [a for a in self.addrs if not a[0].startswith("tun")]
        self.assertEqual(core.pick_vpn(addrs), "10.8.0.2")

    def test_vpn_none(self):
        self.assertIsNone(core.pick_vpn([("eth0", "192.168.0.2")]))

    def test_vpn_preferred_interface(self):
        self.assertEqual(core.pick_vpn(self.addrs, "tun1"), "10.10.14.9")
        self.assertIsNone(core.pick_vpn(self.addrs, "tun9"))

    def test_local_uses_non_vpn_default_route(self):
        devs = core.parse_default_route_devs(ROUTE_OUTPUT)
        self.assertEqual(core.pick_local(self.addrs, devs), "192.168.1.77")

    def test_local_without_default_route_skips_virtual(self):
        addrs = [("lo", "127.0.0.1"), ("docker0", "172.17.0.1"), ("tun0", "10.10.14.5"), ("ens33", "192.168.56.3")]
        self.assertEqual(core.pick_local(addrs), "192.168.56.3")

    def test_local_preferred_interface(self):
        self.assertEqual(core.pick_local(self.addrs, (), "enp3s0"), "192.168.1.50")


class IPValidationTests(unittest.TestCase):
    def test_valid(self):
        for ip in ("10.10.11.202", "0.0.0.0", "255.255.255.255", "dead:beef::1"):
            self.assertTrue(core.is_valid_ip(ip), ip)

    def test_invalid(self):
        for ip in ("999.1.1.1", "10.10.11", "abc", "", '10.0.0.1"}', "10.0.0.1<b>"):
            self.assertFalse(core.is_valid_ip(ip), ip)

    def test_normalize(self):
        self.assertEqual(core.normalize_ip(" 10.10.11.202 "), "10.10.11.202")
        with self.assertRaises(ValueError):
            core.normalize_ip("999.1.1.1")


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_and_corrupt(self):
        self.assertEqual(core.load_config(self.path), {})
        self.path.write_text("{not json")
        self.assertEqual(core.load_config(self.path), {})
        self.path.write_text("[1, 2]")
        self.assertEqual(core.load_config(self.path), {})

    def test_set_target_keeps_other_keys(self):
        self.path.write_text(json.dumps({"vpn_interface": "tun1"}))
        core.set_target("10.10.11.202", path=self.path)
        data = json.loads(self.path.read_text())
        self.assertEqual(data["vpn_interface"], "tun1")
        self.assertEqual(data["target_ip"], "10.10.11.202")

    def test_set_target_rejects_invalid(self):
        with self.assertRaises(ValueError):
            core.set_target('1.2.3.4", "x": "y', path=self.path)
        self.assertFalse(self.path.exists())

    def test_get_target_ignores_garbage(self):
        self.assertEqual(core.get_target({"target_ip": "<script>"}), "")
        self.assertEqual(core.get_target({"target_ip": 5}), "")
        self.assertEqual(core.get_target({"target_ip": "10.0.0.1"}), "10.0.0.1")

    def test_clear_and_mtime(self):
        core.set_target("10.0.0.1", path=self.path)
        before = core.config_mtime(self.path)
        os.utime(self.path, ns=(0, 0))
        core.clear_target(self.path)
        self.assertNotEqual(core.config_mtime(self.path), before)
        self.assertEqual(core.get_target(core.load_config(self.path)), "")
        self.assertEqual(list(Path(self.tmp.name).glob("*.tmp")), [])


class SettingsTests(unittest.TestCase):
    def test_parse(self):
        self.assertIs(core.parse_setting("click_through", "on"), True)
        self.assertIs(core.parse_setting("ping", "false"), False)
        self.assertEqual(core.parse_setting("font_size", "18"), 18)
        self.assertEqual(core.parse_setting("monitor", "1"), 1)
        self.assertEqual(core.parse_setting("monitor", "primary"), "primary")
        self.assertEqual(core.parse_setting("position", "bottom-right"), "bottom-right")
        for key, bad in (("font_size", "4"), ("font_size", "x"), ("position", "middle"),
                         ("ping", "maybe"), ("monitor", "-1"), ("nope", "1")):
            with self.assertRaises(ValueError, msg=(key, bad)):
                core.parse_setting(key, bad)

    def test_get_setting_falls_back_on_garbage(self):
        cfg = {"font_size": "huge", "position": 5, "margin": True, "ping": False}
        self.assertEqual(core.get_setting(cfg, "font_size"), 14)
        self.assertEqual(core.get_setting(cfg, "position"), "top-center")
        self.assertEqual(core.get_setting(cfg, "margin"), 5)
        self.assertIs(core.get_setting(cfg, "ping"), False)
        self.assertEqual(core.get_setting({}, "background"), "none")


class HostnameTests(unittest.TestCase):
    def test_valid(self):
        for name in ("box.htb", "dc01.sequel.htb", "localhost", "_ldap.box.htb", "a-b.c"):
            self.assertTrue(core.is_valid_hostname(name), name)

    def test_invalid(self):
        for name in ("", "-box.htb", "box..htb", "10.10.11.1", "1.2.3", "box htb", "a;b", "x" * 64 + ".htb"):
            self.assertFalse(core.is_valid_hostname(name), name)

    def test_normalize(self):
        self.assertEqual(core.normalize_hostname(" Box.HTB. "), "box.htb")


class TargetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_names_and_history(self):
        core.set_target("10.10.11.1", ["box.htb"], self.path)
        core.add_target_names(["dev.box.htb", "box.htb"], self.path)
        cfg = core.load_config(self.path)
        self.assertEqual(core.get_target_names(cfg), ["box.htb", "dev.box.htb"])
        core.set_target("10.10.11.2", None, self.path)
        cfg = core.load_config(self.path)
        self.assertEqual(core.get_target_names(cfg), [])
        # geçmişten eski hedefe dönünce hostname'ler geri gelir
        ip, names = core.set_target("10.10.11.1", None, self.path)
        self.assertEqual(names, ["box.htb", "dev.box.htb"])
        history = core.get_history(core.load_config(self.path))
        self.assertEqual([e["ip"] for e in history], ["10.10.11.1", "10.10.11.2"])

    def test_history_limit(self):
        for i in range(8):
            core.set_target(f"10.0.0.{i}", None, self.path)
        history = core.get_history(core.load_config(self.path))
        self.assertEqual(len(history), core.HISTORY_SIZE)
        self.assertEqual(history[0]["ip"], "10.0.0.7")

    def test_add_names_requires_target(self):
        with self.assertRaises(ValueError):
            core.add_target_names(["box.htb"], self.path)

    def test_invalid_name_rejected(self):
        with self.assertRaises(ValueError):
            core.set_target("10.0.0.1", ["bad name"], self.path)

    def test_label(self):
        self.assertEqual(core.target_label("10.0.0.1", ["box.htb"]), "box.htb (10.0.0.1)")
        self.assertEqual(core.target_label("10.0.0.1", []), "10.0.0.1")
        self.assertEqual(core.target_label("", []), "")


class HostsTests(unittest.TestCase):
    BASE = "127.0.0.1\tlocalhost\n10.0.0.9 other.htb\n"

    def test_add_replace_remove(self):
        first = core.render_hosts(self.BASE, "10.10.11.1", ["box.htb", "dev.box.htb"])
        self.assertTrue(first.endswith("10.10.11.1\tbox.htb dev.box.htb\t# ctfmon\n"))
        second = core.render_hosts(first, "10.10.11.2", ["new.htb"])
        self.assertNotIn("box.htb", second)
        self.assertEqual(second.count("# ctfmon"), 1)
        self.assertEqual(core.render_hosts(second), self.BASE)

    def test_untouched_lines_preserved(self):
        content = "# comment\n127.0.0.1 localhost\n\n::1 ip6-localhost\n"
        out = core.render_hosts(content, "10.0.0.1", ["a.htb"])
        self.assertTrue(out.startswith(content.rstrip("\n")))

    def test_conflicts(self):
        content = self.BASE + "10.0.0.5 box.htb # eski\n10.0.0.1 box.htb\t# ctfmon\n"
        self.assertEqual(core.hosts_conflicts(content, ["box.htb"]), ["10.0.0.5 box.htb # eski"])


class ReachabilityTests(unittest.TestCase):
    def test_tcp_probe_open_and_refused(self):
        import socket
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen()
        try:
            self.assertTrue(core.tcp_probe("127.0.0.1", (server.getsockname()[1],)))
        finally:
            server.close()

    def test_invalid_ip(self):
        self.assertFalse(core.check_reachable("not-an-ip"))


if __name__ == "__main__":
    unittest.main()
