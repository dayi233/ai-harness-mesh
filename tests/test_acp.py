import unittest
from unittest.mock import Mock

from mesh_acp import AcpSession


def options(model="m1", level="low"):
    rows = [{"type": "select", "category": "model", "id": "provider",
             "currentValue": model, "options": [{"group": "group1", "options": [
                 {"value": "m1", "name": "First"}, {"value": "m2", "name": "Second"}]}]}]
    if level:
        rows.append({"type": "select", "category": "thought_level", "id": "reason",
                     "currentValue": level, "options": [{"value": "low"}, {"value": "high"}]})
    return rows


def notification(sid, rows):
    return {"sessionId": sid, "update": {"sessionUpdate": "config_option_update", "configOptions": rows}}


class AcpTests(unittest.TestCase):
    def setUp(self):
        self.rpc = Mock()
        self.host = AcpSession(self.rpc, "s", options())
        self.change = {"field": "effort", "value": "high", "previous": self.host.sync()["current"]}

    def test_switch(self):
        self.rpc.return_value = {"configOptions": options(level="high")}
        result = self.host.sync(self.change)
        self.assertEqual(result["current"]["effort"], "high")
        self.rpc.assert_called_once_with("session/set_config_option", {
            "sessionId": "s", "configId": "reason", "value": "high"})
        self.rpc.return_value = {"configOptions": options("m2", None)}
        after = self.host.sync(dict(field="model", value="m2", previous=result["current"]))
        self.assertEqual(after["current"], {"model": "m2", "effort": ""})
        with self.assertRaises(ValueError):
            self.host.sync(dict(self.change, previous=after["current"]))

    def test_remote_update(self):
        self.assertFalse(self.host.notify(notification("other", options("m2"))))
        self.assertTrue(self.host.notify(notification("s", options("m2"))))
        with self.assertRaises(ValueError):
            self.host.sync(self.change)
        self.rpc.assert_not_called()

    def test_race(self):
        def callback(method, params):
            self.host.notify(notification("s", options("m2")))
            return {"configOptions": options(level="high")}
        self.rpc.side_effect = callback
        with self.assertRaises(ValueError):
            self.host.sync(self.change)
        self.assertEqual(self.host.sync()["current"]["model"], "m2")

    def test_failed_ack(self):
        self.rpc.return_value = {}
        with self.assertRaises(ValueError):
            self.host.sync(self.change)
        with self.assertRaises(ValueError):
            self.host.sync()
        self.host.notify(notification("s", options()))
        self.assertEqual(self.host.sync()["current"], self.change["previous"])
