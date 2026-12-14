"""Behavioral tests for the advisory orchestrator edit warning."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / 'ai/hooks/dibs-block.py'


class OrchestratorWarningTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.state = self.dir / 'state'
        self.cli = self.dir / 'dibs.py'
        self.cli.write_text('import json\nprint(json.dumps([{"issueId": 42}]))\n')
        self.role = self.dir / 'role.json'
        self.role.write_text(json.dumps({'ok': True, 'tags': ['orchestrator']}))
        self.lookup_log = self.dir / 'lookups'
        self.counter = self.dir / 'warnings.jsonl'
        self.sessioneer = self.dir / 'sessioneer'
        self.sessioneer.write_text('#!/usr/bin/env python3\n'
            'import os, pathlib, sys, time\n'
            'pathlib.Path(os.environ["LOOKUP_LOG"]).open("a").write("lookup\\n")\n'
            'time.sleep(float(os.environ.get("LOOKUP_SLEEP", "0")))\n'
            'print(pathlib.Path(os.environ["ROLE_FILE"]).read_text())\n'
            'sys.exit(int(os.environ.get("LOOKUP_EXIT", "0")))\n')
        self.sessioneer.chmod(0o700)
        self.env = {**os.environ, 'DIBS_CLI': f'{sys.executable} {self.cli}',
                    'DIBS_BLOCK_STATE_DIR': str(self.state), 'DIBS_WORK_WAIT_SECONDS': '0',
                    'DIBS_ORCHESTRATOR_WARN_LOG': str(self.counter),
                    'SESSIONEER_SELF': 'test', 'SESSIONEER_BIN': str(self.sessioneer),
                    'ROLE_FILE': str(self.role), 'LOOKUP_LOG': str(self.lookup_log)}
        self.env.pop('SESSIONEER_ROLE', None)
        self.env.pop('DIBS_BLOCK_DRY_RUN', None)

    def hook(self, mode, session='session', env=None, **data):
        payload = {'session_id': session, 'cwd': str(ROOT), **data}
        run = subprocess.run([sys.executable, str(HOOK), mode], input=json.dumps(payload),
                             capture_output=True, text=True, env={**self.env, **(env or {})}, timeout=8)
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout) if run.stdout.strip() else {}

    def guard(self, tool='Edit', path=None, session='session', env=None, **extra):
        inp = {'file_path': str(path or ROOT / 'ai/hooks/dibs-block.py')}
        if tool == 'NotebookEdit':
            inp = {'notebook_path': str(path or ROOT / 'notebook.ipynb')}
        if tool == 'Bash':
            inp = {'command': str(path)}
        return self.hook('guard', session=session, env=env, tool_name=tool, tool_input=inp, **extra)

    def warning(self, output):
        return output.get('hookSpecificOutput', {}).get('additionalContext', '')

    def assert_warning(self, output):
        text = self.warning(output).lower()
        self.assertIn('orchestrator', text)
        self.assertIn('[work none]', text)
        self.assertNotEqual(output.get('hookSpecificOutput', {}).get('permissionDecision'), 'deny')

    def test_warn_once_per_session_and_all_file_tools(self):
        for tool in ('Edit', 'Write', 'MultiEdit', 'NotebookEdit'):
            with self.subTest(tool=tool):
                session = f'file-{tool}'
                self.assert_warning(self.guard(tool, session=session, env={'SESSIONEER_ROLE': 'orchestrator'}))
                self.assertNotIn('orchestrator', self.warning(self.guard(tool, session=session,
                                 env={'SESSIONEER_ROLE': 'orchestrator'})).lower())

    def test_shell_mutations_warn_but_read_only_commands_do_not(self):
        for index, cmd in enumerate(('git add README.md', 'git commit -m x', 'touch ai/new.py',
                                     'printf x > ai/new.py')):
            with self.subTest(command=cmd):
                self.assert_warning(self.guard('Bash', cmd, session=f'bash-{index}',
                                               env={'SESSIONEER_ROLE': 'orchestrator'}))
        for index, cmd in enumerate(('git status', 'cat README.md', 'git diff')):
            with self.subTest(command=cmd):
                self.assertNotIn('orchestrator', self.warning(self.guard('Bash', cmd, session=f'read-{index}',
                                 env={'SESSIONEER_ROLE': 'orchestrator'})).lower())

    def test_shell_scratch_destinations_and_dry_run_are_exempt(self):
        commands = ('cp README.md /tmp/copied-readme', 'echo git add file', 'git add --dry-run README.md',
                    'git -C /tmp add file', 'cd /tmp && touch file')
        for index, cmd in enumerate(commands):
            with self.subTest(command=cmd):
                result = self.guard('Bash', cmd, session=f'scratch-{index}',
                                    env={'SESSIONEER_ROLE': 'orchestrator'})
                self.assertNotIn('orchestrator', self.warning(result).lower())

    def test_tracking_denial_does_not_consume_warning(self):
        self.cli.write_text('print("[]")\n')
        env = {'SESSIONEER_ROLE': 'orchestrator'}
        denied = self.guard(env=env)
        self.assertEqual(denied.get('hookSpecificOutput', {}).get('permissionDecision'), 'deny')
        self.cli.write_text('import json\nprint(json.dumps([{"issueId": 42}]))\n')
        self.assert_warning(self.guard(env=env))

    def test_exemptions_do_not_consume_warning(self):
        env = {'SESSIONEER_ROLE': 'orchestrator'}
        for path in ('/tmp/work.py', ROOT / 'PLAN.md'):
            self.assertNotIn('orchestrator', self.warning(self.guard(path=path, env=env)).lower())
        self.assertNotIn('orchestrator', self.warning(self.guard(env=env, agent_id='child')).lower())
        self.assertNotIn('orchestrator', self.warning(self.guard(env={**env, 'DIBS_BLOCK_DRY_RUN': '1'})).lower())
        self.assert_warning(self.guard(env=env))

    def test_counter_records_only_emitted_warnings(self):
        env = {'SESSIONEER_ROLE': 'orchestrator'}
        self.guard(env=env)
        self.guard(env=env)
        self.guard(session='second', env=env)
        entries = [json.loads(line) for line in self.counter.read_text().splitlines()]
        self.assertEqual([entry['session_id'] for entry in entries], ['session', 'second'])

    def test_work_none_exempt_until_next_prompt(self):
        self.state.mkdir()
        (self.state / 'session.json').write_text(json.dumps({'untracked': True}))
        env = {'SESSIONEER_ROLE': 'orchestrator'}
        self.assertNotIn('orchestrator', self.warning(self.guard(env=env)).lower())
        self.hook('prompt', env=env, prompt='Continue')
        self.assert_warning(self.guard(env=env))

    def test_role_lookup_is_cached_and_refreshed_each_prompt(self):
        self.role.write_text(json.dumps({'ok': True, 'tags': ['worker']}))
        self.hook('prompt', prompt='Continue')
        self.assertNotIn('orchestrator', self.warning(self.guard()).lower())
        self.guard()
        self.assertEqual(len(self.lookup_log.read_text().splitlines()), 1)
        self.role.write_text(json.dumps({'ok': True, 'tags': ['orchestrator']}))
        self.hook('prompt', prompt='Continue')
        self.assert_warning(self.guard())
        self.assertEqual(len(self.lookup_log.read_text().splitlines()), 2)

    def test_unknown_failed_and_slow_lookup_fail_open(self):
        for index, env in enumerate(({'SESSIONEER_ROLE': 'worker'}, {'LOOKUP_EXIT': '1'}, {'LOOKUP_SLEEP': '4'})):
            with self.subTest(env=env):
                start = time.monotonic()
                self.hook('prompt', session=f'unknown-{index}', env=env, prompt='Continue')
                output = self.guard(session=f'unknown-{index}', env=env)
                self.assertLess(time.monotonic() - start, 3.5)
                self.assertNotIn('orchestrator', self.warning(output).lower())
                self.assertNotEqual(output.get('hookSpecificOutput', {}).get('permissionDecision'), 'deny')


if __name__ == '__main__':
    unittest.main()
