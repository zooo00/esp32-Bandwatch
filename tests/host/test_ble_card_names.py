"""Offline tests: BLE names remembered from the card's /seen.csv device register (DEVELOPER.md 20) - the parser, the
load at start, the reload after a pull, and the rule that a name heard over the air always wins."""
import base64
import os
import shutil
import tempfile
import unittest

from _support import bh, make_bw, feed

HEADER = "# bandwatch seen v2: mac,type,label,first,last,sessions\n"


def row(mac, typ, label, first=1765000000, last=1765100000, count=3):
    """One fixed-width v2 row exactly as seen_row.h formats it (83 bytes with the newline)."""
    r = f"{mac},{typ:<3},{label[:32]:<32},{first:010d},{last:010d},{count:05d}\n"
    assert len(r) == 83, len(r)
    return r


REGISTER = (HEADER
            + row("00:1b:66:00:00:01", "ble", "Bose QC")
            + row("aa:bb:cc:00:00:02", "ble", "")                   # BLE, no name known at first sighting
            + row("11:22:33:44:55:66", "ap ", "HomeNet")            # a Wi-Fi AP: its SSID is not a BLE name
            + row("11:22:33:44:55:67", "sta", "")
            + row("A4:C1:38:00:00:03", "ble", "LYWSD03MMC")         # upper case on disk, lower case on the wire
            + "00:1b:66:00:00:09\n"                                 # a v1 bare-MAC row
            + "garbage,ble,x\n"
            + row("00:1b:66:00:00:04", "ble", "Ctrl.Name.here"))    # control chars already replaced by '.'


def ble_row(mac, name="", age=200, atype=0):
    return [mac, -60, -55, 5, age, atype, 0, name, 0, 127, 0, 0, 0, 0, 0]


class ParseSeenNamesTest(unittest.TestCase):
    def test_only_named_ble_rows(self):
        self.assertEqual(bh.parse_seen_names(REGISTER), {
            "00:1b:66:00:00:01": "Bose QC",
            "a4:c1:38:00:00:03": "LYWSD03MMC",
            "00:1b:66:00:00:04": "Ctrl.Name.here",
        })

    def test_hostile_and_torn_input(self):
        self.assertEqual(bh.parse_seen_names(""), {})
        self.assertEqual(bh.parse_seen_names(HEADER + row("00:1b:66:00:00:01", "ble", "ok")[:40]), {})   # torn row
        self.assertEqual(bh.parse_seen_names("zz:1b:66:00:00:01,ble,name,1,2,3\n"), {})
        # a control character that slipped past the device is neutralized, never passed through
        self.assertEqual(bh.parse_seen_names("00:1b:66:00:00:01,ble,a\x1bb,1,2,3\n"), {"00:1b:66:00:00:01": "a.b"})


class CardNamesTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="bw-names-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def write(self, name, text):
        with open(os.path.join(self.dir, name), "w") as f:
            f.write(text)

    def devs(self, bw):
        return {d["mac"]: d for d in bw.snapshot()["ble_devs"]}

    def test_loaded_at_start_and_applied(self):
        self.write("seen.csv", REGISTER)
        bw = make_bw(self.dir)
        snap = bw.snapshot()
        self.assertEqual(snap["card_names"]["n"], 3)
        self.assertEqual(snap["card_names"]["files"], ["seen.csv"])
        feed(bw, {"t": "b", "dev": [ble_row("00:1b:66:00:00:01"), ble_row("a4:c1:38:00:00:03"),
                                    ble_row("00:1b:66:00:00:05")]})
        d = self.devs(bw)
        self.assertEqual((d["00:1b:66:00:00:01"]["name"], d["00:1b:66:00:00:01"]["name_src"]), ("Bose QC", "card"))
        self.assertEqual(d["a4:c1:38:00:00:03"]["name"], "LYWSD03MMC")
        self.assertEqual((d["00:1b:66:00:00:05"]["name"], d["00:1b:66:00:00:05"]["name_src"]), ("", ""))

    def test_air_name_wins_and_sticks(self):
        self.write("seen.csv", REGISTER)
        bw = make_bw(self.dir)
        feed(bw, {"t": "b", "dev": [ble_row("00:1b:66:00:00:01", "Bose QC II")]})
        self.assertEqual(self.devs(bw)["00:1b:66:00:00:01"]["name_src"], "air")
        feed(bw, {"t": "b", "dev": [ble_row("00:1b:66:00:00:01", "")]})   # a later advert without the name
        d = self.devs(bw)["00:1b:66:00:00:01"]
        self.assertEqual((d["name"], d["name_src"]), ("Bose QC II", "air"))
        bw.load_card_names()                                              # a reload never overwrites it either
        self.assertEqual(self.devs(bw)["00:1b:66:00:00:01"]["name"], "Bose QC II")

    def test_newer_register_wins(self):
        self.write("seen.old.csv", HEADER + row("00:1b:66:00:00:01", "ble", "Old name")
                   + row("00:1b:66:00:00:07", "ble", "Only in old"))
        self.write("seen.csv", HEADER + row("00:1b:66:00:00:01", "ble", "New name"))
        bw = make_bw(self.dir)
        self.assertEqual(bw.card_names, {"00:1b:66:00:00:01": "New name", "00:1b:66:00:00:07": "Only in old"})
        self.assertEqual(bw.snapshot()["card_names"]["files"], ["seen.old.csv", "seen.csv"])

    def test_pull_reloads_and_names_existing_rows(self):
        bw = make_bw(self.dir)
        self.assertEqual(bw.snapshot()["card_names"]["n"], 0)
        feed(bw, {"t": "b", "dev": [ble_row("00:1b:66:00:00:01")]})
        self.assertEqual(self.devs(bw)["00:1b:66:00:00:01"]["name"], "")
        data = REGISTER.encode()
        feed(bw, {"t": "ack", "cmd": "sdread", "file": "/seen.csv", "bytes": len(data)})
        feed(bw, b"S %d " % len(data) + base64.b64encode(data))
        feed(bw, {"t": "ack", "cmd": "sdread_done", "sent": len(data)})
        self.assertTrue(bw.snapshot()["sd_read"]["done"])
        self.assertEqual(bw.snapshot()["card_names"]["n"], 3)
        d = self.devs(bw)["00:1b:66:00:00:01"]
        self.assertEqual((d["name"], d["name_src"]), ("Bose QC", "card"))

    def test_other_pull_does_not_reload(self):
        bw = make_bw(self.dir)
        self.write("seen.csv", REGISTER)   # appears behind the host's back: only a seen pull or a restart loads it
        data = b"epoch_ms,up_ms,kind,id,rssi,ch,radio,extra\n"
        feed(bw, {"t": "ack", "cmd": "sdread", "file": "/events.csv", "bytes": len(data)})
        feed(bw, b"S %d " % len(data) + base64.b64encode(data))
        feed(bw, {"t": "ack", "cmd": "sdread_done", "sent": len(data)})
        self.assertEqual(bw.snapshot()["card_names"]["n"], 0)


if __name__ == "__main__":
    unittest.main()
