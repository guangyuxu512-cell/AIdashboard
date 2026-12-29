"""Mac Bit collector supervisor. Only locally enrolled profiles; no access to shop sessions."""
import hashlib
import json
import os
import plistlib
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

if __package__ is None and __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from resources import Resources, page_endpoint
from release import hardware, require, run, swap, ticket, tree, write

SIGNAL = 'siyu-update.json'
CHANNEL = 'collector'
AUTH = '抖音登录或验证待处理'
ORIGIN = 'https://center.mysiyuai.top/operations/api/v1'
KEY = Path(__file__).with_name('publisher.pem')


class Direct(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(url, *, body=None, headers=None, timeout=5):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), Direct())
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                 headers=headers or {'Content-Type': 'application/json'})
    with opener.open(req, timeout=timeout) as r:
        require(r.status == 200)
        return json.loads(r.read(1048576))


def bit(action, body):
    require(action in ('ports', 'open', 'close'))
    result = request('http://127.0.0.1:54345/browser/' + action, body=body, timeout=4 if action == 'ports' else 20)
    require(result['success'] is True)
    return result.get('data')


def profiles(config):
    rows = config['windows']
    require(config['schema'] == 1 and rows and config['device'] == hardware())
    for field in ('profile', 'window', 'seq'):
        require(len({x[field] for x in rows}) == len(rows))
    for row in rows:
        require(all(re.fullmatch('[0-9a-f]{32}', row[k]) for k in ('profile', 'window')))
        require(type(row['seq']) is int and row['seq'] > 0)
        require(isinstance(row.get('background', False), bool))
    return {str(r['seq']): r for r in rows}


def application(folder):
    obj = json.loads((folder / 'manifest.json').read_bytes())
    v = obj['version']
    require(re.fullmatch(r'\d+\.\d+\.\d+', v) and obj['manifest_version'] == 3)
    require(obj['background']['service_worker'] == 'background.js?v=' + v)
    require((folder / 'background.js').is_file())
    return v


def stopped(root):
    path = root / 'run-v1.json'
    if not path.exists():
        return False  # Existing enrolled windows start under supervision.
    data = json.loads(path.read_bytes())
    require(data['schema'] == 1 and type(data['stopped']) is bool)
    return data['stopped']


def consumers(folder, targets):
    # Only the profile's main process is supervised. Helpers/renderers can exit routinely.
    ports = bit('ports', {})
    require(isinstance(ports, dict))
    rows = run('/bin/ps', '-axo', 'pid=,command=').splitlines()
    # A process starting or closing can disagree with Bit's ports. Reserve just
    # that profile (pid 0), never open it twice or close an unverified process.
    found = {n: 0 for n, t in targets.items() if t['profile'] in ports}
    seen = set()
    for line in rows:
        if '--type=' in line or '--user-data-dir=' not in line:
            continue
        profile_dir = line.split('--user-data-dir=', 1)[1].split(' --', 1)[0]
        matches = [n for n, row in targets.items() if row['profile'] in profile_dir]
        loaded = '--load-extension=' in line and str(folder) in line.split('--load-extension=', 1)[1].split(' --', 1)[0]
        if loaded:
            require(len(matches) == 1)
        for seq in matches:
            verified = loaded and seq in found and seq not in seen
            found[seq] = int(line.split(None, 1)[0]) if verified else 0
            seen.add(seq)
    return found


def status(root, targets):
    key = root / 'monitor'
    require(key.resolve(strict=True) == key and key.stat().st_uid == os.getuid() and not key.stat().st_mode & 0o077)
    secret = key.read_text().strip()
    require(re.fullmatch(r'ops_[0-9a-f]{32}_[a-zA-Z0-9_-]{43}', secret))
    # Identify the native client at the gateway. The library default is rejected before auth.
    here = Path(__file__).resolve().parent
    bundle = here.parent if here.name == 'Resources' else here
    version = plistlib.loads((bundle / 'Info.plist').read_bytes())['CFBundleShortVersionString']
    headers = {'Authorization': 'Bearer ' + secret, 'Accept': 'application/json',
               'User-Agent': f'SiyuManager/{version} (macOS; collector monitor)'}
    items = request(ORIGIN + '/collection/windows', headers=headers)['items']
    rows = {}
    for seq, item in targets.items():
        match, = [r for r in items if r.get('browserId') == item['window']]
        rows[seq] = match
    return rows


def ready(row, version, nonce):
    return (row.get('hasActiveTask') is False and row.get('online') is True and row.get('state') == 'paused'
            and row.get('extensionVersion') == version and row.get('updateTicket') == nonce)


def hidden(pid):
    cmd = run('/bin/ps', '-p', str(pid), '-o', 'command=')
    return any(arg.split('=', 1)[0] == '--headless' for arg in cmd.split())


class Collector:
    def __init__(self, root, folder, targets, resources=None):
        self.resources = resources
        self.choices = {}
        self.root, self.folder, self.targets = root, folder, targets
        self.offer, self.journal = root / 'offer', root / 'transaction.json'
        self.stage = self.offer / 'extension'
        self.record = root / 'state.json'
        self.state = json.loads(self.record.read_bytes()) if self.record.exists() else dict(schema=1, events=[], pending={})
        require(self.state['schema'] == 1)
        self.now = int(time.time())
        self.manual = {}

    def poll(self, exited, selected):
        # A menu item can outlive its binding. Only pass an opaque handle to AppKit.
        self.focus = {}
        choices = {n: hashlib.sha256(f"{n}:{t['profile']}:{t['window']}".encode()).hexdigest()
                   for n, t in self.targets.items()}
        self.choices = choices
        self.manual = {n: selected[k] for n, k in choices.items() if k in selected}
        result = self.cycle(exited)
        return dict(result, checkingCare=bool(self.state.get('care')), choices=choices, focus=self.focus,
                    selected={choices[n]: pid for n, pid in self.manual.items()})

    def reconcile_selection(self, active, rows):
        # Keep a manual inspection visible for this process only. A real sign-in
        # prompt takes over so that its normal return to background still works.
        for seq, previous in list(self.manual.items()):
            pid = active.get(seq)
            if previous and pid != previous:
                del self.manual[seq]
                continue
            auth = rows[seq].get('reason') == AUTH
            if pid and not previous and not hidden(pid):
                self.focus[seq] = pid
                self.manual[seq] = pid
                self.event('manual', seq)
            if auth or seq in self.state.get('interactive', []):
                del self.manual[seq]

    def event(self, reason, seq=None, sizes=None):
        entry = dict(at=self.now, reason=reason, seq=seq)
        if sizes:
            entry.update(before=sizes[0], after=sizes[1])
        self.state['events'] = (self.state['events'] + [entry])[-500:]
        write(self.record, self.state)

    def mark(self, folder, tx, phase, version):
        marker = dict(schema=1, phase=phase, live=True, target=version, ticket=tx['ticket'],
                      until=tx['until'], windows=[self.targets[k]['window'] for k in tx['active']])
        write(folder / SIGNAL, marker)

    def finish(self, tx, ok):
        for folder in [self.folder, self.stage]:
            flag = folder / SIGNAL
            if flag.exists():
                require(json.loads(flag.read_bytes())['ticket'] == tx['ticket'])
                flag.unlink()
        self.state['verified'] = tree(self.folder)
        write(self.record, self.state)
        self.offer.rename(self.root / ('accepted' if ok else 'returned'))
        self.journal.unlink()
        self.event('updated' if ok else 'returned')
        return '已更新' if ok else '已退回'

    def upgrade(self, active, rows):
        if not self.offer.is_dir():
            if self.journal.exists():
                choice, = [n for n in ('accepted', 'returned') if (self.root / n).is_dir()]
                signed = ticket(self.root / choice, KEY, CHANNEL)
                require(tree(self.folder) == signed['next' if choice == 'accepted' else 'previous'])
                self.journal.unlink()
            return ''
        req = ticket(self.offer, KEY, CHANNEL)
        require(not any((self.root / n).exists() for n in ('accepted', 'returned')))
        if not self.journal.exists():
            require(req['expires'] > self.now and not (self.stage / SIGNAL).exists())
            require(tree(self.folder) == req['previous'] and tree(self.stage) == req['next'])
            before, target = application(self.folder), application(self.stage)
            require(tuple(map(int, before.split('.'))) < tuple(map(int, target.split('.'))))
            if not active or any(r.get('hasActiveTask') is not False or r.get('online') is not (n in active)
                                 for n, r in rows.items()):
                return '等待空闲'
            tx = dict(schema=1, active=active, before=before, target=target, ticket=secrets.token_hex(16),
                      until=self.now + 270, started=self.now, switched=False, next=req['next'])
            write(self.journal, tx)
            self.event('preparing')
        tx = json.loads(self.journal.read_bytes())
        require(tx['schema'] == 1 and tx['next'] == req['next'])
        live = tree(self.folder, SIGNAL)
        require(live in (req['previous'], req['next']))
        newer = live == req['next']
        require(tree(self.stage, SIGNAL) == req['previous' if newer else 'next'])
        # Recover the atomic exchange after a power loss, without guessing which tree is live.
        expired = self.now >= min(tx['until'] - 55, req['expires'])
        if not newer and tx.get('returning'):
            if all(ready(rows[n], tx['before'], tx['ticket']) for n in active):
                return self.finish(tx, False)
            return '回退待核验'
        if not newer:
            if expired or tx['active'] != active or tx['switched']:
                return self.finish(tx, False)
            self.mark(self.folder, tx, 'prepare', tx['target'])
            if any(not ready(rows[n], tx['before'], tx['ticket']) for n in active):
                return '等待空闲'
            if any(r['hasActiveTask'] is not False or r['online'] is not (n in active) for n, r in rows.items()):
                return '等待空闲'
            self.mark(self.stage, tx, 'activate', tx['target'])
            require(consumers(self.folder, self.targets) == active)
            swap(self.folder, self.stage)
            tx['switched'] = True
            write(self.journal, tx)
            return '正在更新'
        if not tx.get('returning') and active == tx['active'] and all(ready(rows[n], tx['target'], tx['ticket']) for n in active):
            return self.finish(tx, True)
        if expired or tx.get('returning') or active != tx['active']:
            # A lost browser cannot acknowledge activation with its original PID.
            # Require a fresh acknowledgement from every remaining consumer and
            # prove the missing profiles have gone offline before returning.
            if not tx.get('returning') or self.now >= tx['until']-40:
                tx.update(ticket=secrets.token_hex(16), until=self.now + 260, returning=True)
                write(self.journal, tx)
            self.mark(self.folder, tx, 'prepare', tx['before'])
            idle = all(r.get('hasActiveTask') is False and r.get('online') is (n in active) for n,r in rows.items())
            if (idle and active.keys() <= tx['active'].keys() and all(active.values()) and
                    all(any(ready(rows[n], v, tx['ticket']) for v in (tx['before'], tx['target'])) for n in active)):
                self.mark(self.stage, tx, 'activate', tx['before'])
                require(consumers(self.folder, self.targets) == active)
                swap(self.folder, self.stage)
                return '正在回退'
            return '等待安全回退'
        return '正在验证'

    def open_window(self, seq):
        args = ['--load-extension=' + str(self.folder)]
        if self.targets[seq].get('background') and seq not in self.state.get('interactive', []) and seq not in self.manual:
            args.append('--headless')
        bit('open', dict(id=self.targets[seq]['profile'], queue=True, loadExtensions=True,
                         newPageUrl='https://www.douyin.com/', args=args))

    def finish_view(self, change, reopen):
        flag = self.folder / SIGNAL
        if flag.exists():
            require(json.loads(flag.read_bytes())['ticket'] == change['ticket'])
            flag.unlink()
        seq = change['seq']
        if reopen:
            self.state['pending'][seq] = dict(tries=0, at=self.now, switching=True)
            visible = set(self.state.get('interactive', []))
            if change['view'] == 'interactive' and not change.get('manual'):
                visible.add(seq)
            else:
                visible.discard(seq)
            self.state['interactive'] = sorted(visible)
        del self.state['view']
        reason = 'opening' if change.get('manual') else change['view']
        self.event(reason if reopen else 'cancel', seq)

    def change_view(self, active, rows):
        # Reuse the per-window idle acknowledgement. Never close on a page guess alone.
        change = self.state.get('view')
        flag = self.folder / SIGNAL
        if not change:
            if self.offer.exists() or self.journal.exists() or flag.exists():
                return ''
            for seq, pid in active.items():
                r = rows[seq]
                if not pid or not self.targets[seq].get('background') or not r['online'] or r['hasActiveTask']:
                    continue
                version = application(self.folder)
                if r.get('extensionVersion') != version or tuple(map(int,version.split('.'))) < (0,4,9):
                    continue
                manual = seq in self.manual
                interactive = manual or (r['state'] == 'setup' and r.get('reason') == AUTH)
                if manual and (self.manual[seq] or r['state'] not in ('ready', 'setup', 'paused')):
                    continue
                if not interactive and r['state'] != 'ready':
                    continue
                if hidden(pid) != interactive:
                    continue
                require(tree(self.folder) == self.state['verified'])
                change = dict(seq=seq, pid=pid, view='interactive' if interactive else 'background',
                              ticket=secrets.token_hex(16), until=self.now + 120, version=version,
                              window=self.targets[seq]['window'], profile=self.targets[seq]['profile'])
                self.state['view'] = change
                self.event('waitIdle', seq)
                write(flag, dict(schema=1, phase='prepare', ticket=change['ticket'], until=change['until'],
                                 view=change['view'], windows=[change['window']]))
                return '等待窗口空闲'
            return ''
        seq = change['seq']
        target = self.targets.get(seq, {})
        if not target.get('background') or any(target.get(k)!=change[k] for k in ('window','profile')):
            self.finish_view(change, False)
            return ''
        if change.get('closing') and seq not in active:
            self.finish_view(change, True)
            return '等待原连接退出'
        if (stopped(self.root) or active.get(seq)!=change['pid'] or self.now >= change['until']-20 or not flag.is_file()
                or not rows[seq]['online'] or rows[seq]['hasActiveTask']):
            self.finish_view(change, False)
            return ''
        if change.get('closing') or not ready(rows[seq],change['version'],change['ticket']):
            return '等待窗口空闲'
        data = json.loads(flag.read_bytes())
        require(data['ticket']==change['ticket'] and data['windows']==[target['window']])
        wants_window = seq in self.manual or rows[seq].get('reason') == AUTH
        if wants_window != (change['view'] == 'interactive'):
            self.finish_view(change, False)
            return ''
        require(tree(self.folder,SIGNAL)==self.state['verified'])
        require(consumers(self.folder,self.targets).get(seq)==change['pid'])
        change.update(closing=True, manual=seq in self.manual)
        write(self.record,self.state)
        bit('close',dict(id=target['profile']))
        return '正在切换显示'

    def drain(self, active, rows, version, stop):
        # Existing plug-in fence: each window acknowledges only after its task
        # and any unconfirmed receipt have drained. Bit and other profiles stay up.
        flag = self.folder / SIGNAL
        tx = self.state.get('drain')
        if tx:
            if flag.exists():
                require(json.loads(flag.read_bytes())['ticket'] == tx['ticket'])
            if (not stop or not flag.exists() or self.now >= tx['until'] - 15 or
                    not active or any(self.targets.get(n) != target for n, target in tx['targets'].items())):
                if flag.exists():
                    flag.unlink()
                del self.state['drain']
                self.event('stopped' if stop and not active else 'cancel')
                return
            require(tree(self.folder, SIGNAL) == self.state['verified'])
            for seq, pid in active.items():
                if not pid or tx['active'].get(seq) != pid or seq in tx['closing']:
                    continue
                if not ready(rows[seq], version, tx['ticket']) or consumers(self.folder, self.targets).get(seq) != pid:
                    continue
                if not stopped(self.root) or time.time() >= tx['until'] - 10:
                    return
                tx['closing'].append(seq)
                self.event('closing', seq)
                bit('close', dict(id=self.targets[seq]['profile']))
        elif stop and active:
            require(not flag.exists() and tree(self.folder) == self.state['verified'])
            tx = dict(active=active.copy(), targets={n: row.copy() for n,row in self.targets.items()},
                      closing=[], ticket=secrets.token_hex(16), until=self.now + 90)
            self.state['drain'] = tx
            self.event('waitStop')
            write(flag, dict(schema=1, phase='prepare', view='stop', ticket=tx['ticket'], until=tx['until'],
                             windows=[self.targets[n]['window'] for n in active]))

    def sample(self, active):
        if not self.resources:
            return False
        owners = {n: self.choices[n]+':'+str(pid) for n, pid in active.items() if pid}
        try:
            return self.resources.sample(self.now, active, owners)
        except Exception:
            self.resource_fault()
            return False

    def resource_fault(self):
        if not any(x['reason'] == 'careFault' and self.now-300 < x['at'] <= self.now
                   for x in self.state['events'][-20:]):
            self.event('careFault')

    def maintain(self, active, rows, version, stop, sampled):
        """Maintenance is optional. A missing sample must never disable supervision."""
        tx = self.state.get('care')
        flag = self.folder / SIGNAL
        if tx:
            self.continue_care(tx, active, rows, version, stop, flag)
            return
        if not sampled:
            return
        if (stop or self.manual or self.state.get('view') or self.state.get('drain') or
                self.state.get('pending') or set(active) != set(self.targets) or
                self.offer.exists() or self.journal.exists() or flag.exists() or
                tuple(map(int, version.split('.'))) < (0, 4, 9)):
            return
        eligible = {n: self.targets[n] for n, pid in active.items()
                    if pid and self.targets[n].get('background') and n not in self.state.get('interactive', [])
                    and rows[n].get('online') is True and rows[n].get('hasActiveTask') is False
                    and rows[n].get('state') == 'ready' and not rows[n].get('reason')
                    and rows[n].get('extensionVersion') == version}
        selected = self.resources.pick(eligible)
        if not selected:
            return
        action, seq = selected
        if not hidden(active[seq]) or stopped(self.root) or tree(self.folder) != self.state['verified']:
            return
        target = eligible[seq]
        # Reuse the plugin's existing per-window receipt fence. Never pause peers.
        self.resources.reserve(action, seq, self.now)
        marker = dict(schema=1, phase='prepare', view='maintenance', ticket=secrets.token_hex(16),
                      windows=[target['window']], until=self.now+90)
        self.state['care'] = dict(action=action, seq=seq, owner=self.choices[seq]+':'+str(active[seq]), version=version, marker=marker)
        write(self.record, self.state)
        write(flag, marker)

    def continue_care(self, tx, active, rows, version, stop, flag):
        seq, marker = tx['seq'], tx['marker']
        observed = json.loads(flag.read_bytes()) if flag.exists() else {}
        if (observed != marker or marker['phase'] != 'prepare' or self.now >= marker['until'] or
                self.now < marker['until']-90):
            if observed.get('ticket') == marker['ticket'] and observed.get('view') == 'maintenance':
                flag.unlink()
            del self.state['care']
            if marker['phase'] == 'prepare':
                self.event('careUnknown' if tx.get('issued') else 'careSkipped', seq)
            else:
                write(self.record, self.state)
            return
        target, pid = self.targets.get(seq), active.get(seq)
        r = rows.get(seq, {})
        cancelled = (tx.get('issued') or not self.resources or stop or self.manual or not pid or not target or
                     not target.get('background') or self.choices[seq]+':'+str(pid) != tx['owner']
                     or self.offer.exists() or self.journal.exists() or version != tx['version']
                     or r.get('online') is not True or r.get('hasActiveTask') is not False
                     or r.get('state') not in ('ready', 'paused') or r.get('reason') == AUTH
                     or self.now >= marker['until']-15)
        if not cancelled and not ready(r, version, marker['ticket']):
            return
        reason, sizes = 'careUnknown' if tx.get('issued') else 'careSkipped', None
        try:
            if cancelled:
                return
            profile = target['profile']
            port = bit('ports', {})[profile]
            endpoint = page_endpoint(self.resources.home, profile, pid, port, request)
            latest = status(self.root, self.targets)[seq]
            config = json.loads((self.root/'bindings.json').read_bytes())
            if (not ready(latest, version, marker['ticket']) or latest.get('reason') == AUTH
                    or profiles(config).get(seq) != target or stopped(self.root)
                    or self.offer.exists() or self.journal.exists() or self.folder.name != config['directory']
                    or tree(self.folder, SIGNAL) != self.state['verified']
                    or consumers(self.folder, self.targets).get(seq) != pid or not hidden(pid)
                    or json.loads(flag.read_bytes()) != marker or not self.resources.needed(tx['action'])
                    or time.time() >= marker['until']-8):
                return
            # An interrupted or indeterminate command is never repeated.
            tx['issued'] = True
            write(self.record, self.state)
            reason = 'careUnknown'
            sizes = self.resources.perform(tx['action'], profile, endpoint)
            reason = tx['action']
        except (OSError, KeyError, ValueError, subprocess.SubprocessError):
            # Never retry a command with an unknown result.
            pass
        finally:
            if json.loads(flag.read_bytes()) == marker:
                marker.update(phase='activate', live=False)
                write(flag, marker)
            self.event(reason, seq, sizes)

    def cycle(self, exited):
        stop = stopped(self.root)
        version = application(self.folder)
        if stop:
            self.manual.clear()
        if self.state.get('stopped', False) != stop:
            self.state['stopped'] = stop
            self.state['pending'].clear()
            self.event('stop' if stop else 'resume')
        try:
            active = consumers(self.folder, self.targets)
        except urllib.error.URLError as exc:
            if not isinstance(exc.reason, ConnectionRefusedError):
                raise
            self.sample({})
            if not stop and not self.state.get('waitingBit'):
                self.state['waitingBit'] = True
                self.event('bitDown')
            return dict(pids={}, text='已停止自动拉起' if stop else '等待比特启动', version=version, needsBrowser=not stop)
        if self.state.pop('waitingBit', False):
            self.event('bitUp')
        pending = self.state['pending']
        for seq, code in exited.items():
            if seq not in self.targets or seq in active:
                continue
            if self.state.get('view',{}).get('seq')==seq and self.state['view'].get('closing'):
                continue
            if pending.get(seq,{}).get('switching'):
                continue
            self.event('quit' if code == 0 else 'unknown' if code == -999 else 'crash', seq)
        for seq in list(pending):
            if active.get(seq) or seq not in self.targets:
                del pending[seq]
                self.event('recovered' if seq in active else 'unbound', seq)
        sampled = self.sample(active) if not self.state.get('care') else False
        rows = status(self.root, self.targets)
        self.reconcile_selection(active, rows)
        try:
            self.maintain(active, rows, version, stop, sampled)
        except Exception:
            # A sample, local browser or disk can be unavailable. The idle ticket
            # expires in the plugin even if this process dies before releasing it.
            self.resource_fault()
        label = ''
        if self.state.get('care'):
            label = '正在核对空闲窗口'
        elif self.state.get('view') or (not stop and not self.state.get('drain')):
            label = self.change_view(active, rows)
        if not self.state.get('view') and not label and not self.state.get('drain') and (
                self.journal.exists() or (not stop and 0 not in active.values())):
            label = self.upgrade(active, rows)
        if not self.journal.exists() and not self.state.get('view') and not self.state.get('care') and (stop or self.state.get('drain')):
            self.drain(active, rows, version, stop)
        if stop:
            return dict(pids=active, text=label or ('等待采集安全退出' if active else '已停止采集'), version=version)
        # Reconcile every enrolled profile even after a clean exit, missed exit
        # event, or reboot. A stale heartbeat alone never triggers another open.
        for seq in self.targets.keys() - active.keys():
            r = rows[seq]
            if r['online'] is not False or self.journal.exists() or self.state.get('view'):
                continue
            why = pending.setdefault(seq, dict(at=self.now, tries=0))
            if why['at'] > self.now or seq in consumers(self.folder, self.targets):
                continue
            care = self.state.get('care')
            if care:
                if seq == care['seq'] or json.loads((self.folder/SIGNAL).read_bytes()) != care['marker']:
                    continue
            require(tree(self.folder, SIGNAL if care else None) == self.state['verified'])
            if stopped(self.root):
                break
            why.update(at=self.now + min(300, 30 * 2 ** min(why['tries'], 4)), tries=why['tries'] + 1)
            why.pop('switching', None)
            self.event('restart', seq)
            try:
                self.open_window(seq)
            except (OSError, ValueError):
                self.event('openFailed', seq)
                label = '窗口打开失败，自动复查'
        online = sum(bool(active[n]) and rows[n]['online'] and rows[n].get('extensionVersion') == version for n in active)
        waiting = [n for n, pid in self.manual.items() if not pid]
        if waiting and not label:
            label = f'等待 {waiting[0]} 号窗口空闲' if waiting[0] in active else f'正在打开 {waiting[0]} 号窗口'
        return dict(pids=active, text=label or ('恢复中' if pending else f'在线 {online}/{len(rows)}'), version=version)


def main():
    import fcntl
    os.umask(0o077)
    library = Path.home() / 'Library/Application Support'
    root = library / '思余管家/updates/collector'
    require(root.resolve(strict=True) == root)
    with (root / 'monitor.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = json.loads((root / 'bindings.json').read_bytes())
        targets = profiles(config)
        require(re.fullmatch('[0-9a-f-]{36}', config['directory']))
        folder = library / 'BitBrowser/BitExtensions' / config['directory']
        require(folder.resolve(strict=True) == folder)
        c = Collector(root, folder, targets, Resources(Path.home(), root / 'resources-v1.json'))
        if 'verified' not in c.state:
            require(tree(folder) == config['installed'])
            c.state['verified'] = config['installed']
            c.event('enrolled')
        selected = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
        print(json.dumps(c.poll(json.loads(sys.argv[1]), selected)))


if __name__ == '__main__':
    main()
