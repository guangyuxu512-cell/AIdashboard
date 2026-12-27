import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collector as c


class MonitorTests(unittest.TestCase):
    def test_agent_and_scope_for_installed_and_source_client(self):
        with tempfile.TemporaryDirectory() as f:
            root = Path(f).resolve()
            key = root / 'monitor'
            key.write_text('ops_' + 'a'*32 + '_' + 'b'*43)
            key.chmod(0o600)
            row = {'browserId': 'a'*32, 'online': True}
            targets = {'10': {'window': row['browserId']}}
            result = {'items': [row, {'browserId': 'b'*32}]}
            (root / 'Info.plist').write_bytes(c.plistlib.dumps({'CFBundleShortVersionString': '7.8.9'}))
            for path in (root / 'collector.py', root / 'Resources/collector.py'):
                with patch.object(c, '__file__', str(path)), patch.object(c, 'request', return_value=result) as send:
                    self.assertEqual(c.status(root, targets), {'10': row})
                    send.assert_called_once_with(c.ORIGIN + '/collection/windows', headers={
                        'User-Agent': 'SiyuManager/7.8.9 (macOS; collector monitor)',
                        'Authorization': 'Bearer ' + key.read_text(), 'Accept': 'application/json'})


class CollectorTests(unittest.TestCase):
    def setUp(self):
        loc = tempfile.TemporaryDirectory()
        self.addCleanup(loc.cleanup)
        root = self.root = Path(loc.name).resolve()
        self.live = root / "plugin"
        self.stage = root / "offer/extension"
        for folder, v in ((self.live, "0.4.8"), (self.stage, "0.4.9")):
            folder.mkdir(parents=True)
            c.write(folder/"manifest.json", dict(manifest_version=3, version=v, background=dict(service_worker="background.js?v="+v)))
            (folder/"background.js").write_text(v)
        targets = {"10": dict(seq=10, profile="1"*32, window="a"*32),
                   "46": dict(seq=46, profile="2"*32, window="b"*32)}
        self.prog = c.Collector(root, self.live, targets)
        self.req = dict(previous=c.tree(self.live), next=c.tree(self.stage), expires=self.prog.now+900)
        self.prog.state['verified'] = self.req['previous']
        self.active = {"10":100, "46":101}
        self.rows = {n:dict(online=True, hasActiveTask=False, state="ready", extensionVersion="0.4.8") for n in targets}
        for name, value in (("consumers",self.active), ("ticket", self.req), ("status",self.rows)):
            fake = patch.object(c, name, return_value=value)
            fake.start()
            self.addCleanup(fake.stop)
        def swap(a,b):
            tmp = self.root/"exchange"
            a.rename(tmp); b.rename(a); tmp.rename(b)
        mock = patch.object(c, 'swap', side_effect=swap)
        mock.start()
        self.addCleanup(mock.stop)

    def acknowledge(self, seq, version):
        ticket = json.loads((self.live/c.SIGNAL).read_bytes())['ticket']
        self.rows[seq].update(state='paused', updateTicket=ticket, extensionVersion=version)

    def test_busy_other_version_and_changed_pid(self):
        self.rows["46"]["hasActiveTask"]=True
        self.prog.cycle({})
        self.assertFalse(self.prog.journal.exists())
        self.rows["46"]["hasActiveTask"]=False
        self.prog.cycle({})
        self.acknowledge("10","0.4.8")
        self.acknowledge("46","0.4.7")
        self.prog.cycle({})
        self.assertEqual(c.application(self.live),"0.4.8")
        self.active["10"]=900
        self.prog.cycle({})
        self.assertTrue((self.root/"returned").exists())

    def exchange(self):
        self.prog.cycle({})
        for n in self.active:
            self.acknowledge(n,"0.4.8")
        self.prog.cycle({})
        self.assertEqual(c.application(self.live),"0.4.9")
        self.assertTrue((self.live/c.SIGNAL).exists())

    def test_after_swap_interruption_and_confirm(self):
        self.exchange()
        self.prog = c.Collector(self.root,self.live,self.prog.targets)
        self.acknowledge("10","0.4.9")
        self.prog.cycle({})
        self.assertFalse((self.root/"accepted").exists())
        self.acknowledge("46","0.4.9")
        self.prog.cycle({})
        self.assertTrue((self.root/"accepted").exists())
        self.assertEqual(self.prog.state['verified'], c.tree(self.live))
        self.assertFalse((self.live/c.SIGNAL).exists())

    def test_no_new_version_ack_rolls_back_only_when_idle(self):
        self.exchange()
        self.prog.now += 220
        self.prog.cycle({})
        self.acknowledge("10","0.4.9")
        self.acknowledge("46","0.4.8")
        self.rows["10"]["hasActiveTask"]=True
        self.prog.cycle({})
        self.assertEqual(c.application(self.live),"0.4.9")
        self.rows["10"]["hasActiveTask"]=False
        self.prog.cycle({})
        for n in self.active:
            self.acknowledge(n,"0.4.8")
        self.prog.cycle({})
        self.assertEqual(c.tree(self.live),self.req["previous"])
        self.assertTrue((self.root/"returned").exists())

    def test_tamper_and_downgrade(self):
        (self.stage/'background.js').write_text('changed')
        with self.assertRaises(ValueError):
            self.prog.cycle({})
        self.assertFalse((self.live/c.SIGNAL).exists())
        c.write(self.stage/'manifest.json',dict(manifest_version=3,version='0.4.6',background=dict(service_worker='background.js?v=0.4.6')))
        self.req.update(next=c.tree(self.stage))
        with self.assertRaises(ValueError):
            self.prog.cycle({})

    @patch.object(c, 'bit')
    def test_only_crash_restarts_once(self, bit):
        (self.root/'offer').rename(self.root/'saved')
        self.active.clear()
        self.prog.cycle({"10":0,"46":-999})
        self.prog.cycle({"10":-9})
        bit.assert_not_called()
        self.rows['10'].update(online=False)
        self.prog.cycle({})
        self.prog.cycle({})
        bit.assert_called_once_with('open',dict(id='1'*32,queue=True,newPageUrl='https://www.douyin.com/'))
        self.active["10"]=130
        self.prog.cycle({})
        self.assertFalse(self.prog.state['pending'])

    @patch.object(c,'hardware',return_value='local')
    def test_refuse_ambiguous_binding(self, _):
        config = dict(schema=1, device='local', windows=list(self.prog.targets.values()))
        self.assertEqual(c.profiles(config),self.prog.targets)
        config["windows"][0]["window"] = config["windows"][1]["window"]
        with self.assertRaises(ValueError):
            c.profiles(config)


if __name__ == "__main__":
    unittest.main()
