"""Deterministic executables mirroring observed pinned native JSON shapes."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import subprocess
import uuid

p = Path(sys.argv[0]).parent
args = sys.argv[1:]
kind = Path(sys.argv[0]).name
if '--version' in args:
    print('orion-browser 0.1.0' if kind == 'browser' else 'agent-browser 0.45.0')
    raise SystemExit(0)

if kind == 'browser':
    command = args[1]
else:
    rest = list(args)
    while rest[0].startswith('--'):
        rest = rest[1:] if rest[0] == '--json' else rest[2:]
    command = rest[0]
    log = os.open(p / 'client-argv.jsonl', os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    os.write(log, (json.dumps(args) + '\n').encode())
    os.close(log)

fd = os.open(p / 'calls.jsonl', os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
os.write(fd, (json.dumps([kind, command]) + '\n').encode())
os.close(fd)
faults = json.loads((p / 'faults.json').read_text()) if (p / 'faults.json').exists() else {}
fault = faults.get(kind + ':' + command)
if fault == 'before':
    raise SystemExit(1)
# 0.45.0 hashes the launch-shaping settings (the cdp endpoint included) into
# lifecycle.effectiveLaunch.launchHash; a local self-launch hashes differently.
LEASE_HASH, LOCAL_HASH = 1311768467294899695, 8526465839113454081

state = p / 'fake-browser.json'
lease = json.loads(state.read_text()) if state.exists() else None
if kind == 'browser':
    code, data = 0, {}
    if command == 'status':
        if fault == 'replace_holder' and lease:
            lease['holder'] = 'replacement'
            state.write_text(json.dumps(lease))
        if fault == 'lose_claim' and not (p / 'claim-swapped').exists():
            selected = json.loads((p / 'selection.json').read_text())['pm']
            prefix = [selected['executable'], '--json', '--home', selected['home']]
            current = json.loads(subprocess.check_output([*prefix, 'show', selected['task_id']]))['data']
            subprocess.run([*prefix, 'release', selected['task_id'], '--holder', current['claim']['holder'],
                            '--generation', current['claim']['generation'], '--expect-revision', current['task']['revision']],
                           check=True, capture_output=True)
            subprocess.run([*prefix, 'claim', selected['task_id'], '--holder', 'replacement'], check=True, capture_output=True)
            (p / 'claim-swapped').touch(mode=0o600)
        code = 0 if lease else 6
        data = {'browser': 'contdemo', 'holder': lease['holder'] if lease else None,
                'expires_at': lease['expires_at'] if lease else None,
                'expired': False, 'state': 'healthy' if lease else 'down'}
    elif command == 'lease':
        lease = {'browser': 'contdemo', 'holder': args[args.index('--holder') + 1],
                 'session': uuid.uuid4().hex[:12],
                 'endpoint': 'ws://127.0.0.1:9001/devtools/browser/11111111-1111-4111-8111-111111111111',
                 'port': 9001, 'expires_at': (datetime.now(timezone.utc) + timedelta(minutes=3)).isoformat()}
        if fault == 'bad_time':
            lease['expires_at'] = 'unparseable'
        elif fault == 'short_lease':
            lease['expires_at'] = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
        state.write_text(json.dumps(lease))
        state.chmod(0o600)
        data = lease
    elif command == 'release':
        if not lease or lease['holder'] != args[args.index('--holder') + 1]:
            code, data = 4, {'browser': 'contdemo'}
        else:
            state.unlink()
            data = {'browser': 'contdemo', 'stop': 'clean'}
    else:
        raise SystemExit(2)
    result = {'ok': code == 0, 'code': {0: 'OK', 6: 'BROWSER_DOWN', 4: 'NOT_HOLDER'}[code],
              'exit': code, 'message': '', 'data': data}
else:
    code = 0
    if command == 'batch':
        result = [{'command': ['open', 'https://example.com/'], 'error': None,
                   'result': {'title': 'Example Domain', 'url': 'https://example.com/', 'targetId': 'target-1',
                              'lifecycle': {'launched': False, 'reused': True, 'effectiveLaunch': {'launchHash': LEASE_HASH}}},
                   'success': True},
                  {'command': ['get', 'title'], 'error': None,
                   'result': {'title': 'Example Domain', 'lifecycle': {'launched': False, 'reused': True, 'effectiveLaunch': {'launchHash': LEASE_HASH}}},
                   'success': True},
                  {'command': ['get', 'url'], 'error': None,
                   'result': {'url': 'https://example.com/', 'lifecycle': {'launched': False, 'reused': True, 'effectiveLaunch': {'launchHash': LEASE_HASH}}},
                   'success': True}]
    else:
        data = ({'launched': True, 'relaunchedBrowser': False, 'lifecycle': {'launched': True, 'reused': False, 'effectiveLaunch': {'launchHash': LEASE_HASH}}}
                if command == 'connect'
                else {'closed': True, 'restoreStatus': 'none', 'saveStatus': 'none',
                      'lifecycle': {'launched': False, 'reused': True, 'effectiveLaunch': {'launchHash': LEASE_HASH}}})
        result = {'success': True, 'data': data, 'error': None}
    if fault == 'cdp_reattach' and '--cdp' not in args:
        fault = 'self_launched'  # a respawned daemon without the endpoint launches locally
    if fault == 'foreign_hash':
        for item in result if isinstance(result, list) else [result]:
            (item.get('result') or item.get('data'))['lifecycle']['effectiveLaunch']['launchHash'] = LOCAL_HASH
    if fault in ('self_launched', 'cdp_reattach'):
        for item in result if isinstance(result, list) else [result]:
            lifecycle = (item.get('result') or item.get('data') or {}).get('lifecycle')
            if isinstance(lifecycle, dict):
                lifecycle['launched'], lifecycle['reused'] = True, False
                if fault == 'self_launched':
                    lifecycle['effectiveLaunch']['launchHash'] = LOCAL_HASH
    if fault == 'no_lifecycle':
        for item in result if isinstance(result, list) else [result]:
            (item.get('result') or item.get('data') or {}).pop('lifecycle', None)
    if fault == 'flows_hint':
        result[0]['result']['flows'] = [{'origin': 'https://example.com', 'name': 'saved-login'}]
    if fault == 'readonly_log':
        for directory in (p / 'receipts').iterdir():
            directory.chmod(0o500)
    if fault == 'fill_log':
        directory = next((p / 'receipts').iterdir())
        (directory / 'padding').write_bytes(b'x' * 1000000)
        (directory / 'padding').chmod(0o600)
if fault == 'after':
    raise SystemExit(1)
print(json.dumps(result))
raise SystemExit(code)
