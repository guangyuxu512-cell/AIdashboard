import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collector as c


class MonitorTests(unittest.TestCase):
    def test_inconsistent_process_and_port_reserve_only_their_own_profiles(self):
        targets = {n: dict(profile=p*32) for n,p in zip(('10','46','53'), 'abc')}
        commands = ('100 browser --user-data-dir=/data/' + 'a'*32 + ' --load-extension=/test plugin\n'
                    '102 browser --user-data-dir=/data/' + 'c'*32 + ' --load-extension=/test plugin')
        with patch.object(c,'bit',return_value={'a'*32:1, 'b'*32:2}), patch.object(c,'run',return_value=commands):
            self.assertEqual(c.consumers('/test plugin', targets),{'10':100,'46':0,'53':0})
        with patch.object(c,'bit',return_value={}), patch.object(c,'run',return_value=commands.split(' --load-extension')[0]):
            self.assertEqual(c.consumers('/test plugin', targets),{'10':0})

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

    @patch.object(c, 'bit')
    def test_browser_gone_during_plugin_activation(self, bit):
        self.exchange()
        self.active.clear()
        self.prog = c.Collector(self.root,self.live,self.prog.targets)
        self.prog.now += 220
        self.prog.cycle({})
        self.assertEqual(c.application(self.live),'0.4.9')  # old heartbeat is still online
        for row in self.rows.values(): row.update(online=False)
        self.rows['10']['hasActiveTask'] = True
        self.prog.cycle({})
        self.assertEqual(c.application(self.live),'0.4.9')
        self.rows['10']['hasActiveTask'] = False
        self.prog.cycle({})
        self.prog.cycle({})
        self.assertEqual(c.tree(self.live),self.req['previous'])
        self.assertFalse(self.prog.journal.exists())
        self.assertEqual(bit.call_count,2)
        self.assertEqual({call.args[1]['id'] for call in bit.call_args_list},{'1'*32,'2'*32})

    @patch.object(c, 'bit')
    def test_lost_window_in_activation_does_not_swap_under_a_busy_peer(self,bit):
        self.exchange()
        self.active.pop('10')
        self.rows['10'].update(online=False)
        self.prog.cycle({})
        self.assertEqual(c.application(self.live),'0.4.9')
        self.acknowledge('46','0.4.9')
        self.rows['46']['hasActiveTask'] = True
        self.prog.cycle({})
        self.assertEqual(c.application(self.live),'0.4.9')
        self.rows['46']['hasActiveTask'] = False
        self.acknowledge('46','0.3.0')
        self.prog.cycle({})
        self.assertEqual(c.application(self.live),'0.4.9')
        self.acknowledge('46','0.4.9')
        self.prog.cycle({})
        self.assertEqual(c.application(self.live),'0.4.8')
        self.acknowledge('46','0.4.8')
        self.prog.cycle({})
        self.assertEqual(bit.call_count,1)
        self.assertEqual(bit.call_args.args[1]['id'],'1'*32)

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
    def test_wait_for_old_heartbeat_and_restart_once(self, bit):
        (self.root/'offer').rename(self.root/'saved')
        self.active.clear()
        self.prog.cycle({"10":0,"46":-999})
        self.prog.cycle({"10":-9})
        bit.assert_not_called()
        self.rows['10'].update(online=False)
        self.prog.cycle({})
        self.prog.cycle({})
        bit.assert_called_once_with('open',dict(id='1'*32,queue=True,newPageUrl='https://www.douyin.com/',
                                               loadExtensions=True,args=['--load-extension='+str(self.live)]))
        self.active["10"]=130
        self.prog.cycle({})
        self.assertFalse(self.prog.state['pending'])

    def allow_background(self):
        (self.root/'offer').rename(self.root/'backup')
        self.prog.targets['46']['background'] = True
        v = '0.4.9'
        self.rows['46']['extensionVersion'] = v
        c.write(self.live/'manifest.json',dict(manifest_version=3,version=v,background=dict(service_worker='background.js?v='+v)))
        self.prog.state['verified'] = c.tree(self.live)

    def three_windows(self):
        self.allow_background()
        self.prog.targets['10']['background'] = True
        self.prog.targets['53'] = dict(seq=53,profile='3'*32,window='c'*32,background=True)
        self.active['53'] = 102
        self.rows['10']['extensionVersion'] = '0.4.9'
        self.rows['53'] = self.rows['10'].copy()
        c.write(self.prog.record, self.prog.state)

    def begin_maintenance(self, action='memory'):
        self.three_windows()
        self.rows['46']['hasActiveTask'] = True
        self.rows['53'].update(state='setup', reason='waiting')
        self.obj = self.prog.resources = Mock()
        self.obj.sample.return_value = True
        self.obj.pick.return_value = action,'10'
        self.obj.perform.return_value = 2048,1024
        self.obj.needed.return_value = True
        self.obj.home = self.root
        self.active_cmd = self.enter('bit', {'1'*32:'4040'})
        self.enter('profiles', self.prog.targets)
        self.enter('hidden', True)
        self.enter('page_endpoint','ws://127.0.0.1:4040/devtools/page/'+'f'*32)
        c.write(self.root/'bindings.json',dict(directory=self.live.name))
        self.prog.poll({}, {})
        self.obj.pick.assert_called_once_with({'10':self.prog.targets['10']})
        marker=json.loads((self.live/c.SIGNAL).read_bytes())
        self.assertEqual(marker['windows'],['a'*32])
        self.assertEqual(marker['view'],'maintenance')
        self.obj.sample.return_value = False
        self.acknowledge('10','0.4.9')

    def enter(self,name,value):
        patched=patch.object(c,name,return_value=value)
        self.addCleanup(patched.stop)
        return patched.start()

    def test_only_acknowledged_idle_profile_maintained_then_explicitly_released(self):
        self.begin_maintenance()
        self.prog.poll({}, {})
        self.obj.perform.assert_called_once()
        self.assertEqual(self.obj.perform.call_args.args[:2], ('memory','1'*32))
        self.assertFalse(json.loads((self.live/c.SIGNAL).read_bytes())['live'])
        self.assertEqual(self.prog.state['events'][-1]['after'],1024)
        self.prog.poll({}, {})
        self.assertFalse((self.live/c.SIGNAL).exists())
        self.assertEqual([x.args[0] for x in self.active_cmd.call_args_list], ['ports'])

    def test_receipt_pending_or_inflight_skips_maintenance(self):
        self.begin_maintenance()
        self.rows['10']['updateTicket']='b'*32
        self.prog.poll({}, {})
        self.rows['10']['hasActiveTask']=True
        self.prog.poll({}, {})
        self.obj.perform.assert_not_called()
        self.assertFalse(json.loads((self.live/c.SIGNAL).read_bytes())['live'])

    def test_login_challenge_wins_while_confirming(self):
        self.begin_maintenance('cache')
        later=dict(self.rows, **{'10':dict(self.rows['10'], reason=c.AUTH)})
        with patch.object(c,'status',side_effect=[self.rows,later]):
            self.prog.poll({}, {})
        self.obj.perform.assert_not_called()
        self.assertEqual(self.prog.state['events'][-1]['reason'],'careSkipped')

    def test_expired_marker_does_not_block_update_or_close(self):
        self.begin_maintenance()
        self.prog.now += 91
        self.prog.poll({}, {})
        self.obj.perform.assert_not_called()
        self.assertFalse((self.live/c.SIGNAL).exists())
        self.assertNotIn('care',self.prog.state)

    def test_restart_after_issue_is_not_a_replay(self):
        self.begin_maintenance()
        self.prog.state['care']['issued']=True
        c.write(self.prog.record,self.prog.state)
        fresh=c.Collector(self.root,self.live,self.prog.targets,self.obj)
        fresh.poll({}, {})
        self.obj.perform.assert_not_called()
        self.assertEqual(fresh.state['events'][-1]['reason'],'careUnknown')

    def test_release_on_error_no_restart_or_double_release(self):
        self.begin_maintenance('cache')
        self.obj.perform.side_effect=TimeoutError()
        self.prog.poll({}, {})
        self.prog.poll({}, {})
        self.obj.perform.assert_called_once()
        self.assertFalse((self.live/c.SIGNAL).exists())
        self.assertIn('careUnknown',[x['reason'] for x in self.prog.state['events']])
        self.assertEqual(self.active,{'10':100,'46':101,'53':102})

    def test_last_moment_process_change(self):
        self.begin_maintenance()
        with patch.object(c,'consumers',side_effect=[self.active, dict(self.active, **{'10':800})]):
            self.prog.poll({}, {})
        self.obj.perform.assert_not_called()

    def test_stop_and_menu_take_priority(self):
        self.begin_maintenance()
        self.prog.poll({}, {self.prog.choices['10']:0})
        self.obj.perform.assert_not_called()
        self.assertFalse(json.loads((self.live/c.SIGNAL).read_bytes())['live'])

    def test_pressure_has_already_recovered(self):
        self.begin_maintenance()
        self.obj.needed.return_value=False
        self.prog.poll({}, {})
        self.obj.perform.assert_not_called()

    def test_invalid_sample_never_disables_supervision(self):
        self.three_windows()
        self.prog.resources=Mock()
        self.prog.resources.sample.side_effect=OSError()
        self.active.pop('10')
        self.rows['10']['online']=False
        with patch.object(c,'hidden',return_value=True),patch.object(c,'bit') as api:
            self.prog.poll({}, {})
            self.assertEqual(api.call_args.args[0],'open')
            self.assertEqual(api.call_args.args[1]['id'],'1'*32)

    def switch(self, pause):
        c.write(self.root/'run-v1.json', dict(schema=1, stopped=pause))
        self.prog = c.Collector(self.root,self.live,self.prog.targets)

    @patch.object(c,'bit')
    def test_normal_unknown_and_missing_at_launch_recover_once(self, bit):
        self.three_windows()
        self.active.clear()
        for r in self.rows.values():
            r.update(online=False)
        self.rows['53']['hasActiveTask'] = True  # Only the original profile can return the old receipt.
        self.prog.cycle({'10':0,'46':-999})
        self.prog = c.Collector(self.root,self.live,self.prog.targets)
        self.prog.cycle({})
        self.assertEqual(bit.call_count,3)
        self.assertEqual({call.args[1]['id'] for call in bit.call_args_list},{i*32 for i in '123'})
        for call in bit.call_args_list:
            self.assertEqual(call.args[0],'open')
            self.assertIn('--headless',call.args[1]['args'])

    @patch.object(c,'bit')
    def test_host_down_does_not_override_stop_or_retry_a_timeout(self,bit):
        self.three_windows()
        with patch.object(c,'consumers',side_effect=c.urllib.error.URLError(ConnectionRefusedError())):
            self.assertTrue(self.prog.cycle({})['needsBrowser'])
            self.switch(True)
            self.assertFalse(self.prog.cycle({})['needsBrowser'])
            self.switch(False)
            self.assertTrue(self.prog.cycle({})['needsBrowser'])
        with patch.object(c,'consumers',side_effect=c.urllib.error.URLError(TimeoutError())):
            with self.assertRaises(c.urllib.error.URLError):
                self.prog.cycle({})
        bit.assert_not_called()

    @patch.object(c,'bit')
    def test_stop_acknowledges_each_idle_window_before_close(self,bit):
        self.three_windows()
        self.switch(True)
        self.rows['46']['hasActiveTask'] = True
        self.prog.cycle({})
        marker=json.loads((self.live/c.SIGNAL).read_bytes())
        self.assertEqual(marker['view'],'stop')
        self.assertCountEqual(marker['windows'],[i*32 for i in 'abc'])
        for seq in self.active:
            self.acknowledge(seq,'0.4.9')
        self.rows['53']['updateTicket'] = '0'*32
        self.prog.cycle({})
        self.prog = c.Collector(self.root,self.live,self.prog.targets)
        self.prog.cycle({})
        bit.assert_called_once_with('close',dict(id='1'*32))
        self.active.pop('10')
        self.rows['46']['hasActiveTask'] = False
        self.acknowledge('53','0.4.9')
        self.prog.cycle({'10':0})
        self.assertEqual(bit.call_count,3)
        self.active.clear()
        for r in self.rows.values(): r.update(online=False)
        self.prog.cycle({})
        self.prog.cycle({'10':-9})
        self.assertFalse((self.live/c.SIGNAL).exists())
        self.assertEqual(bit.call_count,3)
        self.switch(False)
        self.prog.cycle({})
        self.assertEqual(bit.call_count,6)

    @patch.object(c,'hidden',return_value=True)
    @patch.object(c,'bit')
    def test_cancel_stop_and_late_ack(self,bit,_):
        self.three_windows()
        self.switch(True)
        self.prog.cycle({})
        self.acknowledge('10','0.4.9')
        self.switch(False)
        self.prog.cycle({})
        self.assertFalse((self.live/c.SIGNAL).exists())
        self.switch(True)
        self.prog.cycle({})
        self.prog.cycle({})
        self.active['10'] += 1
        self.acknowledge('10','0.4.9')
        self.prog.cycle({})
        bit.assert_not_called()

    @patch.object(c,'bit')
    def test_open_timeout_does_not_block_others_or_replay(self,bit):
        self.three_windows()
        self.active.clear()
        for row in self.rows.values(): row.update(online=False)
        bit.side_effect=[TimeoutError(),None,None]
        self.prog.cycle({})
        self.assertEqual(bit.call_count,3)
        self.assertIn('openFailed',[event['reason'] for event in self.prog.state['events']])
        self.active.update({'10':0,'46':0,'53':0})
        self.prog.now += 60
        self.prog.cycle({})
        self.assertEqual(bit.call_count,3)

    @patch.object(c,'bit')
    def test_open_is_cancelled_if_profile_appears_or_policy_changes(self,bit):
        self.allow_background()
        self.active.clear()
        for row in self.rows.values(): row.update(online=False)
        with patch.object(c,'consumers',side_effect=[{}, {'10':12,'46':15},{'10':12,'46':15}]):
            self.prog.cycle({})
        with patch.object(c,'stopped',side_effect=[False, True]):
            self.prog.cycle({})
        bit.assert_not_called()

    @patch.object(c, 'hidden', return_value=False)
    @patch.object(c, 'bit')
    def test_hide_and_reveal_with_receipt_and_restart(self, bit, hidden):
        self.allow_background()
        self.rows['46']['hasActiveTask'] = True
        self.prog.cycle({})
        self.assertFalse((self.live/c.SIGNAL).exists())
        self.rows['46']['hasActiveTask'] = False
        for visible in (False,True):
            hidden.return_value = visible
            r = self.rows['46']
            r.update(online=True,state='setup' if visible else 'ready',reason=c.AUTH if visible else '')
            self.prog.cycle({})
            self.assertEqual(json.loads((self.live/c.SIGNAL).read_bytes())['windows'],['b'*32])
            self.prog.cycle({})
            bit.assert_not_called()
            self.acknowledge('46','0.4.9')
            self.prog.cycle({})
            bit.assert_called_once_with('close',dict(id='2'*32))
            self.active.pop('46')
            self.prog = c.Collector(self.root,self.live,self.prog.targets)
            self.prog.cycle({'46':0})
            self.assertFalse((self.live/c.SIGNAL).exists())
            self.assertEqual(bit.call_count,1)
            r.update(online=False)
            self.prog.cycle({})
            self.prog.cycle({})
            self.assertEqual(bit.call_count,2)
            op,opt = bit.call_args.args
            self.assertEqual(op,'open')
            self.assertEqual(opt['id'],'2'*32)
            self.assertEqual('--headless' in opt['args'],not visible)
            self.assertIn('--load-extension='+str(self.live),opt['args'])
            self.active['46']=200
            self.prog.cycle({})
            bit.reset_mock()
        self.active.pop('46')
        self.prog.cycle({'46':0})
        self.assertIn('46',self.prog.state['pending'])
        self.assertEqual(bit.call_count,1)
        self.assertNotIn('--headless', bit.call_args.args[1]['args'])

    @patch.object(c,'hidden',return_value=False)
    @patch.object(c,'bit')
    def test_stale_or_busy_cannot_close(self, bit, _):
        self.allow_background()
        r = self.rows['46']
        for reason in ('busy','rebound','pid','session','expired'):
            r.update(online=True,hasActiveTask=False,state='ready',reason='')
            self.prog.cycle({})
            self.acknowledge('46','0.4.9')
            if reason=='busy':r['hasActiveTask']=True
            if reason=='rebound':self.prog.targets['46']['window']='c'*32
            if reason=='pid':self.active['46']+=1
            if reason=='session':r['reason']=c.AUTH
            if reason=='expired':self.prog.now+=125
            self.prog.cycle({})
            self.assertNotIn('view',self.prog.state)
            self.assertFalse((self.live/c.SIGNAL).exists())
            self.prog.targets['46']['window']='b'*32
        bit.assert_not_called()

    def menu(self, selected=None):
        # AppKit launches one child per heartbeat. No shared Python object between polls.
        self.prog = c.Collector(self.root, self.live, self.prog.targets)
        return self.prog.poll({}, selected or {})

    @patch.object(c,'hidden',return_value=True)
    @patch.object(c,'bit')
    def test_manual_open_one_busy_window_and_return_after_user_close(self, bit, hidden):
        self.three_windows()
        choices = self.menu()['choices']
        self.assertCountEqual(choices, ['10','46','53'])
        key = choices['46']
        click = {key:0}
        self.rows['46']['hasActiveTask'] = True
        self.assertEqual(self.menu(click)['selected'], click)
        self.assertFalse((self.live/c.SIGNAL).exists())
        self.rows['46']['hasActiveTask'] = False
        self.menu(click)
        marker = json.loads((self.live/c.SIGNAL).read_bytes())
        self.assertEqual(marker['windows'], ['b'*32])
        self.acknowledge('46','0.4.9')
        self.rows['46']['updateTicket'] = '0'*32
        self.menu(click)
        bit.assert_not_called()
        self.acknowledge('46','0.4.9')
        self.menu(click)
        self.menu(click)
        bit.assert_called_once_with('close',dict(id='2'*32))
        del self.active['46']
        self.menu(click)
        self.assertEqual(bit.call_count, 1)  # No open over a live old connection.
        self.rows['46'].update(online=False)
        self.menu(click)
        self.menu(click)
        self.assertEqual(bit.call_count,2)
        self.assertEqual(bit.call_args.args[1]['id'],'2'*32)
        self.assertNotIn('--headless',bit.call_args.args[1]['args'])
        self.rows['46'].update(state='ready', online=True)
        self.active['46'] = 210
        hidden.side_effect = lambda pid: pid != 210
        shown = self.menu(click)
        self.assertEqual(shown['focus'],{'46':210})
        self.assertEqual(shown['selected'],{key:210})
        self.assertFalse(self.menu(shown['selected'])['focus'])
        self.assertEqual(self.menu(click)['focus'],{'46':210})
        self.assertFalse((self.live/c.SIGNAL).exists())
        del self.active['46']
        self.rows['46'].update(online=False)
        self.assertFalse(self.menu(shown['selected'])['selected'])
        self.assertEqual(bit.call_count,3)
        self.assertIn('--headless',bit.call_args.args[1]['args'])

    @patch.object(c,'hidden',return_value=True)
    @patch.object(c,'bit')
    def test_manual_open_rebind_stop_and_crash_do_not_replay(self, bit, _):
        self.three_windows()
        key = self.menu()['choices']['10']
        self.menu({key:0})
        self.acknowledge('10','0.4.9')
        self.menu()  # Manager restarted; no surviving click.
        self.assertFalse((self.live/c.SIGNAL).exists())
        self.prog.targets['10']['profile'] = '7'*32
        self.assertFalse(self.menu({key:0})['selected'])
        self.assertFalse((self.live/c.SIGNAL).exists())
        key = self.menu()['choices']['10']
        self.menu({key:0})
        self.switch(True)
        self.assertFalse(self.menu({key:0})['selected'])
        bit.assert_not_called()

    @patch.object(c,'hidden',side_effect=lambda pid: pid != 100)
    @patch.object(c,'bit')
    def test_manual_open_never_hides_a_challenge_and_releases_after_login(self, bit, _):
        self.three_windows()
        self.rows['10'].update(state='busy')
        key = self.menu()['choices']['10']
        shown = self.menu({key:0})
        self.assertEqual(shown['focus'],{'10':100})
        self.rows['10'].update(state='setup',reason=c.AUTH)
        self.assertFalse(self.menu(shown['selected'])['selected'])
        self.assertFalse((self.live/c.SIGNAL).exists())
        self.rows['10'].update(state='ready',reason='')
        self.menu()
        self.assertEqual(json.loads((self.live/c.SIGNAL).read_bytes())['view'],'background')
        self.acknowledge('10','0.4.9')
        self.menu()
        bit.assert_called_once_with('close',dict(id='1'*32))

    @patch.object(c,'hidden',return_value=True)
    @patch.object(c,'bit')
    def test_concurrent_clicks_follow_their_own_bindings_and_do_not_block_an_idle_peer(self, bit, hidden):
        self.three_windows()
        choices = self.menu()['choices']
        clicks = {choices['10']:0, choices['53']:0}
        self.rows['10']['hasActiveTask'] = True
        self.menu(clicks)
        marker = json.loads((self.live/c.SIGNAL).read_bytes())
        self.assertEqual(marker['windows'],['c'*32])
        self.acknowledge('53','0.4.9')
        self.menu(clicks)
        bit.assert_called_once_with('close',dict(id='3'*32))
        self.active.pop('53')
        self.rows['53']['online'] = False
        self.menu(clicks)
        self.assertEqual(bit.call_args.args[1]['id'],'3'*32)
        self.assertNotIn('--headless',bit.call_args.args[1]['args'])
        self.active['53'] = 311
        hidden.side_effect = lambda pid: pid != 311
        self.rows['53'].update(online=True,state='ready')
        shown = self.menu(clicks)
        self.assertEqual(shown['focus'],{'53':311})
        self.assertEqual(shown['selected'],{choices['10']:0,choices['53']:311})
        self.rows['10']['hasActiveTask'] = False
        self.menu(shown['selected'])
        self.assertEqual(json.loads((self.live/c.SIGNAL).read_bytes())['windows'],['a'*32])
        self.assertEqual(bit.call_count,2)

    @patch.object(c,'hidden',return_value=True)
    @patch.object(c,'bit')
    def test_missing_window_and_two_requests_do_not_overwrite_an_update_or_each_other(self, bit, _):
        self.three_windows()
        choices = self.menu()['choices']
        keys = {choices['53']:0,choices['10']:0}
        with patch.object(c,'consumers',side_effect=c.urllib.error.URLError(ConnectionRefusedError())):
            self.assertEqual(self.menu(keys)['selected'],keys)
        self.active.pop('53')
        self.rows['53'].update(online=False)
        (self.root/'backup').rename(self.root/'offer')
        self.req.update(previous=self.prog.state['verified'])
        c.write(self.stage/'manifest.json',dict(manifest_version=3,version='0.5.0',
                                               background=dict(service_worker='background.js?v=0.5.0')))
        self.req.update(next=c.tree(self.stage))
        self.assertEqual(self.menu(keys)['selected'],keys)
        self.assertNotIn('view',self.prog.state)
        self.assertEqual(json.loads((self.live/c.SIGNAL).read_bytes())['target'],'0.5.0')
        bit.assert_not_called()

    @patch.object(c,'hardware',return_value='local')
    def test_refuse_ambiguous_binding(self, _):
        config = dict(schema=1, device='local', windows=list(self.prog.targets.values()))
        self.assertEqual(c.profiles(config),self.prog.targets)
        config["windows"][0]["window"] = config["windows"][1]["window"]
        with self.assertRaises(ValueError):
            c.profiles(config)


if __name__ == "__main__":
    unittest.main()
