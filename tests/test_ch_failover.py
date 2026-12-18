"""One ClickHouse at several addresses (a data source's LAN / VPN addresses): engine/ch.py Failover and the data
sources' address rules (engine/datasources.py)."""
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("ENGINE_DATA_DIR", tempfile.mkdtemp())

from engine import ch, datasources   # noqa: E402

LAN, VPN, TS = "http://192.168.10.12:8123", "http://10.8.0.12:8123", "http://100.64.0.3:8123"


class Net:
    """Which addresses answer; every request recorded."""

    def __init__(self, up):
        self.up, self.calls = set(up), []

    def patch(self, fo):
        for c in fo.clients:
            c._request = (lambda url: lambda sql, params=None, body=None, timeout=None: self.req(url, sql, timeout))(c.url)

    def req(self, url, sql, timeout):
        self.calls.append((url, sql, timeout))
        if url not in self.up:
            raise ch.CHError("Connection error: [Errno 111] Connection refused")
        if "serverUUID" in sql:
            return (SERVERS.get(url, "uuid-home") + "\n").encode()
        return b'{"data": [{"v": 1}]}'


SERVERS = {}   # url -> serverUUID() (default: the same server)


def make(up, urls=(LAN, VPN, TS), on_switch=None):
    fo = ch.Failover(list(urls), "u", "p", labels=["LAN", "VPN", "TS"][:len(urls)], on_switch=on_switch)
    net = Net(up)
    net.patch(fo)
    return fo, net


class TestFailover(unittest.TestCase):
    def test_first_that_answers_with_short_probes(self):
        sw = []
        fo, net = make({VPN}, on_switch=lambda a, b, why: sw.append((a, b, why)))
        self.assertEqual(fo.query("SELECT 1 AS v"), [{"v": 1}])
        self.assertEqual(fo.url, VPN)
        self.assertEqual(net.calls[0], (LAN, "SELECT 1", ch.Failover.PROBE))   # a short probe, not a query's timeout
        self.assertEqual(sw, [(0, 1, "the first that answers")])
        n = len(net.calls)
        fo.query("SELECT 2")
        self.assertEqual([c[0] for c in net.calls[n:]], [VPN])               # kept while it answers

    def test_moves_when_the_one_in_use_stops(self):
        fo, net = make({LAN, VPN})
        fo.query("SELECT 1")
        self.assertEqual(fo.url, LAN)
        net.up = {VPN}                                                         # left home: the VPN
        fo.query("SELECT 2")
        self.assertEqual(fo.url, VPN)

    def test_back_to_the_preferred(self):
        fo, net = make({VPN})
        fo.query("SELECT 1")
        net.up = {LAN, VPN}
        fo.query("SELECT 2")
        self.assertEqual(fo.url, VPN)                                          # not every request
        fo._checked -= ch.Failover.REPREFER + 1
        fo.query("SELECT 3")
        self.assertEqual(fo.url, LAN)

    def test_none_answers(self):
        fo, net = make(set())
        with self.assertRaises(ch.CHError) as e:
            fo.query("SELECT 1")
        self.assertIn("Connection error", str(e.exception))

    def test_sql_errors_do_not_move(self):
        fo, net = make({LAN, VPN})
        fo.query("SELECT 1")
        fo.clients[0]._request = mock.Mock(side_effect=ch.CHError("Code: 60. Table x does not exist"))
        with self.assertRaises(ch.CHError):
            fo.query("SELECT * FROM x")
        self.assertEqual(fo.url, LAN)


class TestOneServer(unittest.TestCase):
    def tearDown(self):
        SERVERS.clear()

    def test_another_server_is_not_used(self):
        SERVERS[VPN] = "uuid-other"                      # the VPN address reaches another ClickHouse
        fo, net = make({VPN, TS})
        fo.server = "uuid-home"
        fo.query("SELECT 1")
        self.assertEqual(fo.url, TS)                      # skipped VPN: another server's data would mix in

    def test_save_and_test_refuse_mixed_servers(self):
        reach = [{"url": LAN, "label": "LAN", "ok": True, "server": "a"}, {"url": VPN, "label": "VPN", "ok": True, "server": "b"},
                 {"url": TS, "label": "", "ok": False, "error": "x"}]
        with self.assertRaises(ValueError) as e:
            datasources._one_server(reach)
        self.assertIn("VPN (10.8.0.12:8123) is another ClickHouse server than LAN (192.168.10.12:8123)", str(e.exception))
        reach[1]["server"] = "a"
        self.assertEqual(datasources._one_server(reach), "a")


class TestAddresses(unittest.TestCase):
    def test_normalized_and_limited(self):
        a = datasources._addresses_in({"addresses": [{"url": "192.168.10.12", "label": "LAN"}, {"url": "http://192.168.10.12:8123/"},
                                                     {"url": "10.8.0.12", "label": "VPN"}, {"url": ""}]})
        self.assertEqual(a, [{"url": LAN, "label": "LAN"}, {"url": VPN, "label": "VPN"}])
        self.assertEqual(datasources._addresses_in({"url": "10.8.0.12"}), [{"url": VPN, "label": ""}])
        with self.assertRaises(ValueError):
            datasources._addresses_in({"addresses": [{"url": f"10.0.0.{k}"} for k in range(5)]})
        self.assertEqual(datasources.addresses({"url": LAN}), [{"url": LAN, "label": ""}])   # an older source

    def test_stored_password_goes_to_no_new_address(self):
        prev = mock.Mock(id="s1", cfg={"url": LAN, "addresses": [{"url": LAN}, {"url": VPN}], "user": "u", "password": "secret"})
        with mock.patch.object(datasources, "sources", lambda enabled_only=True: [prev]):
            self.assertEqual(datasources._password({"id": "s1", "user": "u"}, [VPN, LAN]), "secret")       # reordered
            self.assertEqual(datasources._password({"id": "s1", "user": "u"}, [LAN]), "secret")            # one removed
            with self.assertRaises(ValueError) as e:                                                         # a new one: asked again
                datasources._password({"id": "s1", "user": "u"}, [LAN, TS])
            self.assertIn("Type the password again", str(e.exception))
            self.assertEqual(datasources._password({"id": "s1", "user": "u", "password": "typed"}, [LAN, TS]), "typed")
            self.assertEqual(datasources._password({"id": "s1", "user": "other"}, [LAN]), "")


if __name__ == "__main__":
    unittest.main()
