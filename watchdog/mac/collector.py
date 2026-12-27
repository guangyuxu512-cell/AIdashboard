"""Mac Bit collector supervisor. Only locally enrolled profiles; no access to shop sessions."""
import json
import os
import plistlib
import re
import secrets
import sys
import time
import urllib.request
from pathlib import Path

if __package__ is None and __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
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


def consumers(folder, targets):
    # Only the profile's main process is supervised. Helpers/renderers can exit routinely.
    ports = bit('ports', {})
    require(isinstance(ports, dict))
    rows = run('/bin/ps', '-axo', 'pid=,command=').splitlines()
    found = {}
    for line in rows:
        if '--type=' in line or '--load-extension=' not in line or str(folder) not in line:
            continue
        if '--user-data-dir=' not in line:
            continue
        matches = [n for n, row in targets.items() if row['profile'] in line.split('--user-data-dir=', 1)[1].split(' --', 1)[0]]
        require(len(matches) == 1 and matches[0] not in found)
        found[matches[0]] = int(line.split(None, 1)[0])
    require(set(found) == {n for n, t in targets.items() if t['profile'] in ports})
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
    def __init__(self, root, folder, targets):
        self.root, self.folder, self.targets = root, folder, targets
        self.offer, self.journal = root / 'offer', root / 'transaction.json'
        self.stage = self.offer / 'extension'
        self.record = root / 'state.json'
        self.state = json.loads(self.record.read_bytes()) if self.record.exists() else dict(schema=1, events=[], pending={})
        require(self.state['schema'] == 1)
        self.now = int(time.time())

    def event(self, reason, seq=None):
        self.state['events'] = (self.state['events'] + [dict(at=self.now, reason=reason, seq=seq)])[-500:]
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
        if expired or tx.get('returning'):
            # No forced restart. Roll back only under a verified, fresh idle barrier.
            if not tx.get('returning') or self.now >= tx['until']-40:
                tx.update(ticket=secrets.token_hex(16), until=self.now + 260, returning=True)
                write(self.journal, tx)
            self.mark(self.folder, tx, 'prepare', tx['before'])
            if active == tx['active'] and all(ready(rows[n], rows[n].get('extensionVersion'), tx['ticket']) for n in active):
                self.mark(self.stage, tx, 'activate', tx['before'])
                require(consumers(self.folder, self.targets) == active)
                swap(self.folder, self.stage)
                return '正在回退'
            return '等待安全回退'
        return '正在验证'

    def open_window(self, seq):
        args = ['--load-extension=' + str(self.folder)]
        if self.targets[seq].get('background') and seq not in self.state.get('interactive', []):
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
            if change['view'] == 'interactive':
                visible.add(seq)
            else:
                visible.discard(seq)
            self.state['interactive'] = sorted(visible)
        del self.state['view']
        self.event(change['view'] if reopen else 'cancel', seq)

    def change_view(self, active, rows):
        # Reuse the per-window idle acknowledgement. Never close on a page guess alone.
        change = self.state.get('view')
        flag = self.folder / SIGNAL
        if not change:
            if self.offer.exists() or self.journal.exists() or flag.exists():
                return ''
            for seq, pid in active.items():
                r = rows[seq]
                if not self.targets[seq].get('background') or not r['online'] or r['hasActiveTask']:
                    continue
                version = application(self.folder)
                if r.get('extensionVersion') != version or tuple(map(int,version.split('.'))) < (0,4,9):
                    continue
                interactive = r['state'] == 'setup' and r.get('reason') == AUTH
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
        if (active.get(seq)!=change['pid'] or self.now >= change['until']-20 or not flag.is_file()
                or not rows[seq]['online'] or rows[seq]['hasActiveTask']):
            self.finish_view(change, False)
            return ''
        if change.get('closing') or not ready(rows[seq],change['version'],change['ticket']):
            return '等待窗口空闲'
        data = json.loads(flag.read_bytes())
        require(data['ticket']==change['ticket'] and data['windows']==[target['window']])
        if (rows[seq].get('reason')==AUTH) != (change['view']=='interactive'):
            self.finish_view(change, False)
            return ''
        require(tree(self.folder,SIGNAL)==self.state['verified'])
        require(consumers(self.folder,self.targets).get(seq)==change['pid'])
        change['closing'] = True
        write(self.record,self.state)
        bit('close',dict(id=target['profile']))
        return '正在切换显示'

    def cycle(self, exited):
        active = consumers(self.folder, self.targets)
        pending = self.state['pending']
        for seq, code in exited.items():
            if seq not in self.targets or seq in active:
                continue
            if self.state.get('view',{}).get('seq')==seq and self.state['view'].get('closing'):
                continue
            if pending.get(seq,{}).get('switching'):
                continue
            if code not in (0, -999):
                if seq not in pending:
                    pending[seq] = dict(at=self.now, tries=0)
            else:
                pending.pop(seq, None)
            self.event('quit' if code == 0 else 'unknown' if code == -999 else 'crash', seq)
        for seq in list(pending):
            if seq in active or seq not in self.targets:
                del pending[seq]
                self.event('recovered' if seq in active else 'unbound', seq)
        rows = status(self.root, self.targets)
        label = self.change_view(active, rows)
        if not self.state.get('view') and not label:
            label = self.upgrade(active, rows)
        for seq, why in pending.items():
            r = rows[seq]
            # A stale or conflicting process must never be opened on a second computer.
            if r['online'] is not False or why['at'] > self.now or self.journal.exists():
                continue
            if seq in consumers(self.folder, self.targets):
                continue
            if self.state.get('view'):
                continue
            require(tree(self.folder) == self.state['verified'])
            why.update(at=self.now + min(300, 30 * 2 ** min(why['tries'], 4)), tries=why['tries'] + 1)
            why.pop('switching', None)
            self.event('restart', seq)
            self.open_window(seq)
        version = application(self.folder)
        online = sum(rows[n]['online'] and rows[n].get('extensionVersion') == version for n in active)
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
        c = Collector(root, folder, targets)
        if 'verified' not in c.state:
            require(tree(folder) == config['installed'])
            c.state['verified'] = config['installed']
            c.event('enrolled')
        print(json.dumps(c.cycle(json.loads(sys.argv[1]))))


if __name__ == '__main__':
    main()
