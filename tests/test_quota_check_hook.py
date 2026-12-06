"""Isolated contract tests for the advisory PreToolUse quota check."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / 'ai/hooks/quota-check.sh'


class QuotaCheckTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.calls = self.root / 'calls'
        self.response = self.root / 'response'
        self.usage = self.root / 'usage'
        self.bin = self.root / 'sessioneer'
        self.bin.write_text('''#!/usr/bin/env python3
import json, os, sys, time
with open(os.environ['TEST_CALLS'], 'a') as f:
    f.write(json.dumps(sys.argv[1:]) + '\\n')
if os.environ.get('TEST_SLEEP'):
    time.sleep(int(os.environ['TEST_SLEEP']))
usage = sys.argv[1:] == ['--usage']
sys.stdout.write(open(os.environ['TEST_USAGE' if usage else 'TEST_RESPONSE']).read())
sys.exit(int(os.environ.get('TEST_USAGE_RC' if usage else 'TEST_RC', '0')))
''')
        self.bin.chmod(0o755)
        self.response.write_text(json.dumps({'ok': True, 'trigger': 'quota', 'state': 'ROTATE'}))
        self.usage.write_text('{}')
        self.thresholds = self.root / 'thresholds.conf'
        self.thresholds.write_text('QUOTA_CHECK_SECONDS=30\n')
        self.env = os.environ.copy()
        for key in ('SESSIONEER_SELF', 'QUOTA_CHECK_SECONDS', 'XDG_RUNTIME_DIR'):
            self.env.pop(key, None)
        self.env.update(HOME=str(self.root), XDG_RUNTIME_DIR=str(self.root / 'runtime'),
                        SESSIONEER_BIN=str(self.bin), SESSION_FLOW_THRESHOLDS=str(self.thresholds),
                        TEST_CALLS=str(self.calls), TEST_RESPONSE=str(self.response),
                        TEST_USAGE=str(self.usage))

    def run_hook(self, payload=None, env=None):
        if payload is None:
            payload = {'session_id': 'source', 'hook_event_name': 'PreToolUse'}
        raw = payload if isinstance(payload, str) else json.dumps(payload)
        return subprocess.run([str(HOOK)], input=raw, text=True, capture_output=True,
                              env=env or self.env, timeout=7)

    def calls_made(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def assert_silent(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, '')
        self.assertEqual(proc.stderr, '')

    def test_registration_targets_work_tools_in_pretooluse(self):
        settings = json.loads((ROOT / 'ai/settings.json').read_text())
        found = [(event, group, hook) for event, groups in settings['hooks'].items()
                 for group in groups for hook in group.get('hooks', [])
                 if 'quota-check.sh' in hook.get('command', '')]
        self.assertEqual(len(found), 1)
        event, group, hook = found[0]
        self.assertEqual(event, 'PreToolUse')
        matcher = group['matcher']
        for tool in ('Bash', 'Edit', 'Write', 'MultiEdit', 'Agent', 'mcp__dibs__todo_claim'):
            with self.subTest(tool=tool):
                self.assertIsNotNone(re.fullmatch(matcher, tool))
        for tool in ('Read', 'AskUserQuestion'):
            with self.subTest(tool=tool):
                self.assertIsNone(re.fullmatch(matcher, tool))
        self.assertEqual(hook['type'], 'command')

    def test_quota_states_produce_advisory_context(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        for state in ('WARM_TIGHT', 'CHECKPOINT', 'ROTATE', 'PARK'):
            with self.subTest(state=state):
                self.response.write_text(json.dumps({'ok': True, 'trigger': 'quota', 'state': state}))
                proc = self.run_hook()
                self.assertEqual(proc.returncode, 0, proc.stderr)
                output = json.loads(proc.stdout)
                details = output['hookSpecificOutput']
                self.assertEqual(details['hookEventName'], 'PreToolUse')
                self.assertNotIn('permissionDecision', details)
                context = details['additionalContext'].lower()
                for word in ('session-flow', 'quota', 'handoff', 'model', 'effort', 'checkpoint', 'claim'):
                    self.assertIn(word, context)
                self.assertRegex(context, r'(?i)park')
                self.assertNotIn('askuserquestion', context)
        self.assertEqual(self.calls_made(), [['--next', 'source', '--json']] * 4)

    def test_only_quota_triggered_action_states_are_reported(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        for state, trigger in [(s, 'quota') for s in ('GO', 'WAIT', 'DONE', 'UNKNOWN')] + [('ROTATE', 'context'), ('PARK', 'cache')]:
            with self.subTest(state=state, trigger=trigger):
                self.response.write_text(json.dumps({'ok': True, 'trigger': trigger, 'state': state}))
                self.assert_silent(self.run_hook())

    def combined_decision(self, state='ROTATE', trigger='context', source=None):
        self.response.write_text(json.dumps({'ok': True, 'state': state, 'trigger': trigger,
                                             'source': source or {'agent': 'claude', 'profile': 'personal'}}))

    def usage_data(self, session=10, week=10, profile='personal', ok=True):
        return {'agents': {'claude': {'profiles': {profile: {'ok': ok, 'quota': {
            'session': {'pct': session}, 'week_all': {'pct': week}}}}}}}

    def test_context_or_cold_cache_with_matching_high_quota_advises(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        for state in ('WARM_TIGHT', 'CHECKPOINT', 'ROTATE'):
            for trigger in ('context', 'cold_cache'):
                for session, week in ((93, 5), (5, 93)):
                    with self.subTest(state=state, trigger=trigger, session=session, week=week):
                        self.combined_decision(state, trigger)
                        self.usage.write_text(json.dumps(self.usage_data(session, week)))
                        proc = self.run_hook()
                        self.assertEqual(proc.returncode, 0, proc.stderr)
                        context = json.loads(proc.stdout)['hookSpecificOutput']['additionalContext'].lower()
                        for word in ('session-flow', 'quota', 'handoff', 'checkpoint', 'claim', 'park'):
                            self.assertIn(word, context)
                        self.assertNotIn('askuserquestion', context)
        self.assertEqual(self.calls_made(), [['--next', 'source', '--json'], ['--usage']] * 12)

    def test_unavailable_low_or_unrelated_quota_stays_silent(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        self.combined_decision()
        cases = [self.usage_data(79, 5), self.usage_data(93, 5, profile='other'),
                 self.usage_data(93, 5, ok=False), self.usage_data('93', None), {}, None]
        for usage in cases:
            with self.subTest(usage=usage):
                self.usage.write_text(json.dumps(usage))
                self.assert_silent(self.run_hook())
        self.usage.write_text('invalid')
        self.assert_silent(self.run_hook())
        self.usage.write_text(json.dumps(self.usage_data(93)))
        self.env['TEST_USAGE_RC'] = '1'
        self.assert_silent(self.run_hook())

    def test_missing_or_unmatched_source_cannot_use_other_account_quota(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        self.usage.write_text(json.dumps(self.usage_data(93)))
        for source in (None, {}, {'agent': 'claude'}, {'agent': 'other', 'profile': 'personal'},
                       {'agent': 'claude', 'profile': 'other'}):
            with self.subTest(source=source):
                self.response.write_text(json.dumps({'ok': True, 'state': 'ROTATE',
                                                     'trigger': 'context', 'source': source}))
                self.assert_silent(self.run_hook())

    def test_go_never_reads_usage_and_threshold_override_is_respected(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        self.usage.write_text(json.dumps(self.usage_data(85)))
        self.combined_decision('GO')
        self.assert_silent(self.run_hook())
        self.assertEqual(self.calls_made(), [['--next', 'source', '--json']])
        self.combined_decision()
        self.thresholds.write_text('QUOTA_CHECK_SECONDS=0\nQUOTA_GO_MAX=90\n')
        self.assert_silent(self.run_hook())
        self.thresholds.write_text('QUOTA_CHECK_SECONDS=0\nQUOTA_GO_MAX=85\n')
        proc = self.run_hook()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('quota', json.loads(proc.stdout)['hookSpecificOutput']['additionalContext'].lower())

    def test_failed_and_malformed_decisions_are_silent(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        for value in ('invalid', '{}', 'null', '[]', json.dumps({'ok': False, 'state': 'ROTATE', 'trigger': 'quota'}), json.dumps({'ok': 'true', 'state': 'ROTATE', 'trigger': 'quota'})):
            with self.subTest(value=value):
                self.response.write_text(value)
                self.assert_silent(self.run_hook())
        self.env['TEST_RC'] = '1'
        self.response.write_text(json.dumps({'ok': True, 'trigger': 'quota', 'state': 'ROTATE'}))
        self.assert_silent(self.run_hook())

    def test_missing_identity_and_invalid_input_are_silent(self):
        for payload in ('broken', {}, {'session_id': ''}, {'session_id': None}):
            with self.subTest(payload=payload):
                self.assert_silent(self.run_hook(payload))
        self.assertEqual(self.calls_made(), [])

    def test_sessioneer_self_overrides_input_id(self):
        self.env['SESSIONEER_SELF'] = 'different-source'
        self.run_hook()
        self.assertEqual(self.calls_made(), [['--next', 'different-source', '--json']])

    def test_throttle_is_per_source_and_configurable(self):
        self.run_hook()
        self.assert_silent(self.run_hook())
        self.run_hook({'session_id': 'other', 'hook_event_name': 'PreToolUse'})
        self.assertEqual(self.calls_made(), [['--next', 'source', '--json'], ['--next', 'other', '--json']])
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        self.run_hook()
        self.assertEqual(len(self.calls_made()), 3)

    def test_runtime_marker_uses_safe_session_key(self):
        session = '../../escaped'
        self.run_hook({'session_id': session, 'hook_event_name': 'PreToolUse'})
        self.assert_silent(self.run_hook({'session_id': session, 'hook_event_name': 'PreToolUse'}))
        self.assertEqual(self.calls_made(), [['--next', session, '--json']])
        self.assertFalse((self.root / 'escaped').exists())

    def test_invalid_throttle_has_no_diagnostics(self):
        self.env['QUOTA_CHECK_SECONDS'] = 'not-a-number'
        proc = self.run_hook()
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stderr, '')

    def test_hanging_sessioneer_times_out_without_blocking(self):
        self.env['TEST_SLEEP'] = '10'
        start = time.monotonic()
        self.assert_silent(self.run_hook())
        self.assertLess(time.monotonic() - start, 5)


if __name__ == '__main__':
    unittest.main()
