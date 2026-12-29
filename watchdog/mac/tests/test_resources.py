import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import resources as m


class Samples(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.path = self.home/'resources-v1.json'
        self.obj = m.Resources(self.home, self.path)
        self.targets = {'10': dict(profile='a'*32)}
        self.free = 75
        self.pressure = 1
        for name, options in [
            ('command', dict(return_value='used = 4814.75M')),
            ('pressure', dict(side_effect=lambda: self.pressure)),
            ('free_percent', dict(side_effect=lambda _: self.free)),
            ('resident', dict(side_effect=lambda *_: {'10':self.rss})),
        ]:
            p = patch.object(m, name, **options)
            p.start()
            self.addCleanup(p.stop)

    def take(self, at, rss, identity='original'):
        self.rss = rss
        if self.obj.sample(at, {'10':11}, {'10':identity}):
            return self.obj.pick(self.targets)

    def test_busy_memory_and_normal_pressure_dont_trigger_a_command(self):
        for i in range(3):
            self.assertIsNone(self.take(60*i+10, 900+i*50))
        self.assertEqual(m.Resources(self.home,self.path).data['samples'][-1]['swap'],4815)

    def test_recovery_requires_a_new_episode(self):
        self.pressure = 2
        self.assertIsNone(self.take(10,100))
        self.assertIsNone(self.take(35,700))
        self.assertIsNone(self.take(70,200))
        self.assertEqual(self.take(130,300), ('memory','10'))
        self.obj.reserve('memory','10',130)
        self.obj = m.Resources(self.home, self.path)
        self.assertIsNone(self.take(190,400))
        self.pressure = 1
        self.assertIsNone(self.take(250,500))
        self.pressure = 4
        self.assertIsNone(self.take(310,600))
        self.assertIsNone(self.take(370,700))
        self.assertEqual(self.take(430,800), ('memory','10'))

    def test_new_process_rebinding_and_gap_reset_growth(self):
        self.pressure = 2
        for i, at in enumerate([1,61,121,600,660,720]):
            self.assertIsNone(self.take(at,100+i,'a' if i<2 else 'b' if i<5 else 'c'))

    def test_cache_only_under_disk_pressure(self):
        with patch.object(m,'web_cache',return_value=1024) as size:
            self.assertIsNone(self.take(1,100))
            size.assert_not_called()
            self.free = 8
            self.assertEqual(self.take(61,100),('cache','10'))
            self.obj.reserve('cache','10',61)
            self.assertIsNone(self.take(121,100))
            self.free = 60
            self.assertIsNone(self.take(181,100))
            self.free = 5
            size.return_value = 0
            self.assertIsNone(self.take(241,100))

    def test_corrupt_sample_and_stale_clock_are_recoverable(self):
        self.path.write_text('invalid')
        self.obj = m.Resources(self.home, self.path)
        self.take(100,100)
        self.take(1,100)
        self.assertEqual(len(json.loads(self.path.read_bytes())['samples']),1)


class Trees(unittest.TestCase):
    def test_process_tree_does_not_count_a_window_under_host_too(self):
        lines=['100 1 1024 /Applications/比特浏览器.app/Contents/MacOS/比特浏览器',
               '101 100 2048 Browser','102 101 1024 Renderer','103 100 3072 Host Helper',
               '105 1 8000 Other','106 105 1024 Not Bit']
        self.assertEqual(m.resident(Path('/Mac'),{'10':101},lines),{'bit':4,'10':3})


class Endpoint(unittest.TestCase):
    def test_endpoint_cannot_follow_another_app_page_or_window(self):
        profile='a'*32
        home=Path('/Mac')
        command='--user-data-dir='+str(home/'Library/Application Support/BitBrowser/BrowserCache'/profile)
        page={'url':'https://www.douyin.com/', 'type':'page',
              'webSocketDebuggerUrl':'ws://127.0.0.1:5001/devtools/page/'+'B'*32}
        def resolve(cmd, owner, pages):
            with patch.object(m,'command',side_effect=[cmd,owner]):
                return m.page_endpoint(home,profile,64,'5001',lambda *a,**kw:pages)
        self.assertEqual(resolve(command,'p64\nf34',[page]), page['webSocketDebuggerUrl'])
        for case in [(command+'x','p64',[page]),(command,'p65',[page]),(command,'p64\np65',[page]),(command,'p64',[page,page]),
                     (command,'p64',[dict(page,url='https://another.example/')]),
                     (command,'p64',[dict(page,webSocketDebuggerUrl='ws://example.org/devtools/page/1')])]:
            with self.assertRaises(ValueError):
                resolve(*case)


if __name__ == '__main__':
    unittest.main()
