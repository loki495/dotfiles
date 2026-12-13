"""Recovery contract against a fake Dibs CLI and disposable Git repositories."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

HOOK = Path(__file__).resolve().parents[1] / 'ai/hooks/dibs-block.py'
STUB = '''\
import json, os, sys, time
with open(os.environ['RECOVER_LOG'], 'a') as f:
    f.write(json.dumps(sys.argv[1:]) + '\\n')
if os.environ.get('RECOVER_DELAY'):
    time.sleep(float(os.environ['RECOVER_DELAY']))
if os.environ.get('RECOVER_FAIL'):
    sys.exit(1)
print(open(os.environ['RECOVER_DATA']).read())
'''


class RecoverContractTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / 'state'
        self.state.mkdir()
        self.stub = self.root / 'stub.py'
        self.stub.write_text(STUB)
        self.data = self.root / 'dropped.json'
        self.log = self.root / 'calls.jsonl'
        self.data.write_text('[]')
        self.remote = self.root / 'remote.git'
        subprocess.run(['git', 'init', '-q', '--bare', str(self.remote)], check=True)
        self.repo = self.root / 'other-project'
        subprocess.run(['git', 'clone', '-q', str(self.remote), str(self.repo)], check=True, capture_output=True)
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.com')
        (self.repo / 'tracked').write_text('initial\n')
        self.git('add', 'tracked')
        self.git('commit', '-qm', 'initial')
        self.git('push', '-qu', 'origin', 'HEAD')
        self.cwd = self.root / 'different-project'
        self.cwd.mkdir()
        self.env = {**os.environ, 'DIBS_BLOCK_STATE_DIR': str(self.state),
                    'DIBS_CLI': f'{sys.executable} {self.stub}', 'RECOVER_DATA': str(self.data),
                    'RECOVER_LOG': str(self.log)}

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.repo), *args], check=True, capture_output=True, text=True)

    def hook(self, **extra_env):
        p = subprocess.run([sys.executable, str(HOOK), 'recover'],
                           input=json.dumps({'session_id': 'new', 'cwd': str(self.cwd)}),
                           env={**self.env, **extra_env}, text=True, capture_output=True, timeout=3)
        self.assertEqual(p.returncode, 0, p.stderr)
        if not p.stdout.strip():
            return ''
        result = json.loads(p.stdout)
        return result.get('hookSpecificOutput', {}).get('additionalContext', result.get('systemMessage', ''))

    def wait_for(self, needle, **env):
        deadline = time.monotonic() + 5
        result = ''
        while time.monotonic() < deadline:
            result = self.hook(**env)
            if needle.lower() in result.lower():
                return result
            time.sleep(.1)
        self.fail(f'No {needle!r} in recovery output: {result!r}')

    def breadcrumb(self, name, cwd, timestamp=None, prompt='PRIVATE RAW PROMPT'):
        (self.state / f'{name}.json').write_text(json.dumps({'claims': {}, 'breadcrumb': {
            'pid': 99999999, 'cwd': str(cwd), 'branch': 'old', 'prompt': prompt,
            'ts': int(time.time()) if timestamp is None else timestamp}}))

    def test_global_dropped_claim_has_git_facts_and_last_seen(self):
        self.git('commit', '--allow-empty', '-qm', 'unpushed')
        (self.repo / 'tracked').write_text('dirty\n')
        (self.repo / 'untracked').write_text('new\n')
        self.data.write_text(json.dumps([{'issueId': 481, 'title': 'Abandoned work', 'how': 'lapsed',
            'agentName': 'test', 'lastSeenAt': '2020-01-02T03:04:05Z',
            'endedAt': '2020-01-02T04:04:05Z', 'paths': [str(self.repo / 'tracked')]}]))
        out = self.wait_for('481')
        self.assertIn(str(self.repo), out)
        self.assertRegex(out.lower(), r'(dirty.{0,20}2|2.{0,20}dirty)')
        self.assertIn('1 unpushed commits', out.lower())
        self.assertRegex(out, r'2020|\b(?:day|week|month|year|hour)s?\b')
        self.assertIn('last seen', out.lower())
        self.assertNotIn('checkpoint', out.lower())
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertTrue(any(any(a.startswith('--limit=') for a in call) for call in calls))
        self.assertFalse(any(any(a.startswith('--path=') for a in call) for call in calls))
        self.assertTrue(all(call[0] == 'todo:agent:dropped' for call in calls))

    def test_breadcrumb_filters_clean_sessions_and_never_exposes_prompt(self):
        clean = self.root / 'clean'
        subprocess.run(['git', 'clone', '-q', str(self.remote), str(clean)], check=True, capture_output=True)
        self.breadcrumb('clean-session', clean)
        self.breadcrumb('dirty-session', self.repo)
        (self.repo / 'untracked').write_text('dirty')
        out = self.wait_for('dirty-session')
        self.assertNotIn('clean-session', out)
        self.assertNotIn('PRIVATE RAW PROMPT', out)
        self.assertIn(str(self.repo), out)
        self.assertRegex(out.lower(), r'dirty')

    def test_old_breadcrumb_is_pruned(self):
        self.breadcrumb('ancient', self.repo, timestamp=1)
        (self.repo / 'untracked').write_text('dirty')
        self.breadcrumb('recent', self.repo)
        out = self.wait_for('recent')
        self.assertNotIn('ancient', out)
        state = self.state / 'ancient.json'
        self.assertTrue(not state.exists() or 'breadcrumb' not in json.loads(state.read_text()))

    def test_live_and_claimed_sessions_are_not_listed(self):
        (self.repo / 'untracked').write_text('dirty')
        self.breadcrumb('dead', self.repo)
        self.breadcrumb('live', self.repo)
        live = self.state / 'live.json'
        state = json.loads(live.read_text())
        state['breadcrumb']['pid'] = os.getpid()
        live.write_text(json.dumps(state))
        self.breadcrumb('claimed', self.repo)
        claimed = self.state / 'claimed.json'
        state = json.loads(claimed.read_text())
        state['claims'] = {'5': 'token'}
        claimed.write_text(json.dumps(state))
        out = self.wait_for('session dead:')
        self.assertNotIn('session live:', out)
        self.assertNotIn('session claimed:', out)

    def test_failed_dibs_fails_open_with_one_line(self):
        self.hook(RECOVER_FAIL='1')
        deadline = time.monotonic() + 5
        cache = self.state / 'recover.msg'
        while not cache.exists() and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertTrue(cache.exists())
        out = self.hook(RECOVER_FAIL='1')
        self.assertEqual(out, 'dropped list unavailable')
        self.assertEqual(len(out.splitlines()), 1)

    def test_outage_preserves_local_dirty_breadcrumb(self):
        self.breadcrumb('dirty-session', self.repo)
        (self.repo / 'tracked').write_text('dirty\n')
        out = self.wait_for('dirty-session', RECOVER_FAIL='1')
        self.assertIn('dropped list unavailable', out.lower())
        self.assertIn(str(self.repo), out)
        self.assertIn('1 dirty', out.lower())
        self.assertNotIn('PRIVATE RAW PROMPT', out)

    def test_nonexistent_claimed_path_uses_existing_parent_worktree(self):
        (self.repo / 'tracked').write_text('dirty\n')
        self.data.write_text(json.dumps([{'issueId': 490, 'paths': [str(self.repo / 'gone' / 'file.txt')]}]))
        out = self.wait_for('490')
        self.assertIn('1 dirty', out.lower())
        self.assertIn(str(self.repo), out)
        self.assertNotIn('git unavailable', out.lower())

    def test_git_facts_never_execute_worktree_fsmonitor(self):
        marker = self.root / 'fsmonitor-executed'
        hook = self.root / 'fsmonitor-hook'
        hook.write_text('#!/bin/sh\ntouch "' + str(marker) + '"\nexit 0\n')
        hook.chmod(0o755)
        self.git('config', 'core.fsmonitor', str(hook))
        self.data.write_text(json.dumps([{'issueId': 491, 'paths': [str(self.repo)]}]))
        out = self.wait_for('491')
        self.assertIn(str(self.repo), out)
        self.assertFalse(marker.exists(), 'recovery ran repository-controlled fsmonitor')

    def test_slow_dibs_does_not_delay_start_and_cached_result_avoids_second_call(self):
        self.data.write_text(json.dumps([{'issueId': 987, 'title': 'slow', 'how': 'lapsed',
                                         'lastSeenAt': '2020-01-02T03:04:05Z',
                                         'endedAt': '2020-01-02T04:04:05Z', 'paths': [str(self.repo)]}]))
        started = time.monotonic()
        self.hook(RECOVER_DELAY='1.5')
        self.assertLess(time.monotonic() - started, 1.0)
        self.wait_for('987', RECOVER_DELAY='1.5')
        before = len(self.log.read_text().splitlines())
        self.assertIn('987', self.hook(RECOVER_DELAY='1.5'))
        self.assertEqual(len(self.log.read_text().splitlines()), before)


if __name__ == '__main__':
    unittest.main()
