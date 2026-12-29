"""Bounded macOS samples and in-place browser maintenance. No browser file writes."""
import json
import re
import shutil
import subprocess
from pathlib import Path

from release import APPS, require, write

MIB = 1024 ** 2
SAMPLE = 60


def command(*args, timeout=3):
    return subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=timeout).decode().strip()


def pressure():
    level = int(command('/usr/sbin/sysctl', '-n', 'kern.memorystatus_vm_pressure_level'))
    require(level in (1, 2, 4))
    return level


def free_percent(home):
    disk = shutil.disk_usage(home)
    return round(100 * disk.free / disk.total, 2)


def web_cache(home, profile):
    # Only measure this profile's HTTP cache. The browser owns all deletion.
    folder = home / 'Library/Caches/BitBrowser/BrowserCache' / profile / 'Default/Cache'
    if not folder.is_dir() or folder.resolve() != folder:
        return 0
    return int(command('/usr/bin/du', '-sk', folder, timeout=2).split()[0]) * 1024


def resident(home, active, lines):
    """RSS in MiB by process tree. Never read command arguments or count a child twice."""
    apps = {str(home/'Applications'/name/'Contents/MacOS'/exe): key
            for key, (name, _, exe) in APPS.items()}
    apps[str(home/'Applications/思余管家.app/Contents/MacOS/SiyuManager')] = 'manager'
    apps['/Applications/比特浏览器.app/Contents/MacOS/比特浏览器'] = 'bit'
    roots = {pid: n for n, pid in active.items() if pid > 1}
    procs = {}
    for line in lines:
        fields = line.split(None, 3)
        if len(fields) != 4:
            continue
        pid, parent, rss = map(int, fields[:3])
        procs[pid] = (parent, rss)
        if fields[3] in apps:
            roots.setdefault(pid, apps[fields[3]])
    sizes = {}
    for pid, (_, rss) in procs.items():
        seen = set()
        while pid > 1 and pid not in seen and pid in procs:
            if pid in roots:
                key = roots[pid]
                sizes[key] = sizes.get(key, 0) + rss
                break
            seen.add(pid)
            pid = procs[pid][0]
    return {key: round(size / 1024) for key, size in sizes.items()}


def growing(history, seq):
    last = history[-3:]
    if len(last) != 3 or not all(v['pressure'] in (2, 4) for v in last):
        return False
    a, b, c = last
    if not (0 < b['at']-a['at'] <= SAMPLE * 2 and 0 < c['at']-b['at'] <= SAMPLE * 2):
        return False
    same = c['owners'].get(seq)
    return (bool(same) and all(v['owners'].get(seq) == same and seq in v['rss'] for v in last)
            and a['rss'][seq] < b['rss'][seq] < c['rss'][seq])


class Resources:
    def __init__(self, home, path):
        self.home, self.path = home, path
        try:
            data = json.loads(path.read_bytes())
            require(data['schema'] == 1 and isinstance(data['samples'], list)
                    and isinstance(data['attempted'], dict))
            for row in data['samples'][-3:]:
                require(type(row['at']) is int and row['pressure'] in (1, 2, 4)
                        and isinstance(row['owners'], dict) and isinstance(row['rss'], dict))
        except (OSError, ValueError, KeyError, TypeError):
            data = dict(schema=1, samples=[], attempted={})
        self.data = data

    def sample(self, now, active, owners):
        history = self.data['samples']
        prior = history[-1] if history else {}
        if prior and 0 <= now - prior['at'] < SAMPLE:
            return False
        if prior and prior['at'] > now:
            history.clear()
        raw = command('/usr/sbin/sysctl', '-n', 'vm.swapusage')
        match = re.search(r'used\s*=\s*([\d.]+)([KMG])', raw)
        require(match is not None)
        swap = round(float(match[1]) * dict(K=1/1024, M=1, G=1024)[match[2]])
        rows = command('/bin/ps', '-axo', 'pid=,ppid=,rss=,comm=').splitlines()
        level, free = pressure(), free_percent(self.home)
        history.append(dict(at=now, pressure=level, swap=swap, free=free, owners=owners,
                            rss=resident(self.home, active, rows)))
        self.data['samples'] = history[-720:]
        # One attempt per pressure episode, including an unconfirmed reply.
        for action, recovered in [('memory', level == 1), ('cache', free >= 10)]:
            if recovered:
                self.data['attempted'].pop(action, None)
        write(self.path, self.data)
        return True

    def pick(self, eligible):
        history = self.data['samples']
        sample = history[-1]
        for action in ('memory', 'cache'):
            if action in self.data['attempted']:
                continue
            sizes = {}
            for seq, target in eligible.items():
                if action == 'memory' and growing(history, seq):
                    sizes[seq] = sample['rss'][seq]
                if action == 'cache' and sample['free'] < 10:
                    size = web_cache(self.home, target['profile'])
                    if size:
                        sizes[seq] = size
            if sizes:
                return action, max(sizes, key=sizes.get)
        return None

    def reserve(self, action, seq, now):
        require(action not in self.data['attempted'])
        self.data['attempted'][action] = dict(seq=seq, at=now)
        write(self.path, self.data)

    def needed(self, action):
        return pressure() in (2, 4) if action == 'memory' else free_percent(self.home) < 10

    def perform(self, action, profile, endpoint):
        before = web_cache(self.home, profile) if action == 'cache' else 0
        require(action == 'memory' or (action == 'cache' and before > 0))
        helper = Path(__file__).resolve().parents[1] / 'Helpers/BrowserCare'
        result = subprocess.check_output([helper], input=(action+'\n'+endpoint+'\n').encode(),
                                         timeout=5, stderr=subprocess.DEVNULL).decode().strip()
        if action == 'memory':
            a, b = result.split()
            return int(a), int(b)
        require(result == 'done')
        return before, web_cache(self.home, profile)


def page_endpoint(home, profile, pid, port, request):
    """Confirm the loopback listener is owned by this exact background profile."""
    require(re.fullmatch('[0-9a-f]{32}', profile) and 0 < int(port) < 65536)
    port = int(port)
    path = home/'Library/Application Support/BitBrowser/BrowserCache'/profile
    cmd = command('/bin/ps', '-p', str(pid), '-o', 'command=')
    require(re.search(r'--user-data-dir=' + re.escape(str(path)) + r'(\s|$)', cmd))
    owner = command('/usr/sbin/lsof', '-nP', '-a', '-p', str(pid), '-iTCP:'+str(port), '-sTCP:LISTEN', '-Fp')
    # macOS lsof emits an f record per descriptor even with -Fp.
    require([s for s in owner.splitlines() if s.startswith('p')] == ['p'+str(pid)])
    host = '127.0.0.1:' + str(port)
    pages = [x for x in request('http://'+host+'/json/list', timeout=2) if x['type'] == 'page']
    require(len(pages) == 1 and pages[0]['url'].startswith('https://www.douyin.com/'))
    endpoint = pages[0]['webSocketDebuggerUrl']
    require(re.fullmatch(re.escape('ws://'+host+'/devtools/page/')+'[a-fA-F0-9]{32}', endpoint))
    return endpoint
