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
SAME_TIER_SENTENCE = ('Stay in the same model tier (model-routing.md) with its effort; never downgrade; '
                      'a higher tier, frontier or new work needs Andres.')


class QuotaCheckBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.calls = self.root / 'calls'
        self.response = self.root / 'response'
        self.usage = self.root / 'usage'
        self.auto = self.root / 'auto'
        self.bin = self.root / 'sessioneer'
        self.bin.write_text('''#!/usr/bin/env python3
import json, os, sys, time
with open(os.environ['TEST_CALLS'], 'a') as f:
    f.write(json.dumps(sys.argv[1:]) + '\\n')
if os.environ.get('TEST_SLEEP'):
    time.sleep(int(os.environ['TEST_SLEEP']))
if sys.argv[1:2] == ['--auto-wake']:
    if os.environ.get('TEST_AUTO_SLEEP'):
        time.sleep(int(os.environ['TEST_AUTO_SLEEP']))
    sys.stdout.write(open(os.environ['TEST_AUTO']).read())
    sys.exit(int(os.environ.get('TEST_AUTO_RC', '0')))
usage = sys.argv[1:] == ['--usage']
sys.stdout.write(open(os.environ['TEST_USAGE' if usage else 'TEST_RESPONSE']).read())
sys.exit(int(os.environ.get('TEST_USAGE_RC' if usage else 'TEST_RC', '0')))
''')
        self.bin.chmod(0o755)
        self.response.write_text(json.dumps({'ok': True, 'trigger': 'quota', 'state': 'ROTATE'}))
        self.usage.write_text('{}')
        self.auto.write_text(json.dumps({'ok': True, 'state': 'scheduled', 'job': 7, 'at': 1900000060}))
        self.thresholds = self.root / 'thresholds.conf'
        self.thresholds.write_text('QUOTA_CHECK_SECONDS=30\n')
        self.env = os.environ.copy()
        for key in ('SESSIONEER_SELF', 'QUOTA_CHECK_SECONDS', 'XDG_RUNTIME_DIR'):
            self.env.pop(key, None)
        self.env.update(HOME=str(self.root), XDG_RUNTIME_DIR=str(self.root / 'runtime'),
                        SESSIONEER_BIN=str(self.bin), SESSION_FLOW_THRESHOLDS=str(self.thresholds),
                        TEST_CALLS=str(self.calls), TEST_RESPONSE=str(self.response),
                        TEST_USAGE=str(self.usage), TEST_AUTO=str(self.auto))

    def run_hook(self, payload=None, env=None):
        if payload is None:
            payload = {'session_id': 'source', 'hook_event_name': 'PreToolUse'}
        raw = payload if isinstance(payload, str) else json.dumps(payload)
        return subprocess.run([str(HOOK)], input=raw, text=True, capture_output=True,
                              env=env or self.env, timeout=7, cwd=self.root)

    def calls_made(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def assert_silent(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, '')
        self.assertEqual(proc.stderr, '')

    def combined_decision(self, state='ROTATE', trigger='context', source=None):
        self.response.write_text(json.dumps({'ok': True, 'state': state, 'trigger': trigger,
                                             'source': source or {'agent': 'claude', 'profile': 'personal'}}))

    def usage_data(self, session=10, week=10, profile='personal', ok=True):
        return {'agents': {'claude': {'profiles': {profile: {'ok': ok, 'quota': {
            'session': {'pct': session}, 'week_all': {'pct': week}}}}}}}


class QuotaCheckTest(QuotaCheckBase):
    def test_registration_targets_work_tools_in_pretooluse(self):
        settings = json.loads((ROOT / 'ai/settings.json').read_text())
        found = [(event, group, hook) for event, groups in settings['hooks'].items()
                 for group in groups for hook in group.get('hooks', [])
                 if 'quota-check.sh' in hook.get('command', '')]
        self.assertEqual(len(found), 1)
        event, group, hook = found[0]
        self.assertEqual(event, 'PreToolUse')
        matcher = group['matcher']
        for tool in ('Bash', 'Edit', 'Write', 'MultiEdit', 'NotebookEdit', 'Agent',
                     'Task', 'Skill', 'mcp__dibs__todo_claim'):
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
                self.assertIn(SAME_TIER_SENTENCE, details['additionalContext'])
        self.assertEqual(self.calls_made(), [['--next', 'source', '--json']] * 4)

    def test_only_quota_triggered_action_states_are_reported(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        for state, trigger in [(s, 'quota') for s in ('GO', 'WAIT', 'DONE', 'UNKNOWN')] + [('ROTATE', 'context'), ('PARK', 'cache')]:
            with self.subTest(state=state, trigger=trigger):
                self.response.write_text(json.dumps({'ok': True, 'trigger': trigger, 'state': state}))
                self.assert_silent(self.run_hook())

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
        # The default decision is a quota-tight one, so the hook also asks for the automatic wake of that session.
        self.assertEqual(self.calls_made(), [['--next', 'different-source', '--json'],
                                             ['--auto-wake', 'different-source', '--json']])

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


class AutoWakeTest(QuotaCheckBase):
    """Intent: a quota-tight advisory also asks Sessioneer to queue the early reset wake, and says so when that
    fails; context and cold cache triggers never queue one; nothing here ever blocks the tool call."""

    TIGHT = ('WARM_TIGHT', 'CHECKPOINT', 'ROTATE', 'PARK')

    def setUp(self):
        super().setUp()
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        self.env['SESSIONEER_SELF'] = 'me'

    def decide(self, state='ROTATE', trigger='quota'):
        self.response.write_text(json.dumps({'ok': True, 'trigger': trigger, 'state': state}))

    def auto_calls(self):
        return [c for c in self.calls_made() if c[:1] == ['--auto-wake']]

    def context_of(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        details = json.loads(proc.stdout)['hookSpecificOutput']
        self.assertNotIn('permissionDecision', details)
        return details['additionalContext']

    def assert_never_blocks(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        output = json.loads(proc.stdout)
        self.assertNotIn('decision', output)
        self.assertNotIn('permissionDecision', output.get('hookSpecificOutput', {}))

    def baseline(self, state):
        """The advisory the hook gives when no auto wake is attempted (no SESSIONEER_SELF)."""
        env = dict(self.env)
        env.pop('SESSIONEER_SELF')
        return self.context_of(self.run_hook(env=env))

    def test_each_quota_tight_state_asks_for_the_auto_wake_of_this_session(self):
        for state in self.TIGHT:
            with self.subTest(state=state):
                self.calls.unlink(missing_ok=True)
                self.decide(state)
                self.run_hook()
                self.assertEqual(self.calls_made(), [['--next', 'me', '--json'], ['--auto-wake', 'me', '--json']])

    def test_the_auto_wake_target_is_sessioneer_self_not_the_payload_id(self):
        self.env['SESSIONEER_SELF'] = 'conv-or-name'
        self.run_hook({'session_id': 'payload-id', 'hook_event_name': 'PreToolUse'})
        self.assertEqual(self.auto_calls(), [['--auto-wake', 'conv-or-name', '--json']])

    def test_success_leaves_the_advisory_unchanged(self):
        for state in self.TIGHT:
            for reply in ({'ok': True, 'state': 'scheduled', 'job': 7, 'at': 1900000060},
                          {'ok': True, 'state': 'existing', 'job': 7, 'at': 1900000060},
                          {'ok': True, 'state': 'existing', 'manual': True, 'job': 7, 'at': 1900000060},
                          {'ok': True, 'state': 'moved', 'job': 8, 'at': 1900003660},
                          {'ok': True, 'state': 'none'}):
                with self.subTest(state=state, reply=reply):
                    self.decide(state)
                    self.auto.write_text(json.dumps(reply))
                    proc = self.run_hook()
                    self.assert_never_blocks(proc)
                    self.assertEqual(proc.stderr, '')
                    self.assertEqual(self.context_of(proc), self.baseline(state))
                    self.assertNotIn('not scheduled', self.context_of(proc).lower())

    def test_no_auto_wake_without_sessioneer_self(self):
        for value in (None, ''):
            with self.subTest(value=value):
                self.calls.unlink(missing_ok=True)
                env = dict(self.env)
                env.pop('SESSIONEER_SELF')
                if value is not None:
                    env['SESSIONEER_SELF'] = value
                proc = self.run_hook({'session_id': 'payload-id', 'hook_event_name': 'PreToolUse'}, env=env)
                self.context_of(proc)
                self.assertEqual(self.auto_calls(), [])

    def test_context_and_cold_cache_triggers_never_ask_for_an_auto_wake(self):
        self.usage.write_text(json.dumps(self.usage_data(93, 5)))
        for state in ('WARM_TIGHT', 'CHECKPOINT', 'ROTATE'):
            for trigger in ('context', 'cold_cache'):
                with self.subTest(state=state, trigger=trigger):
                    self.calls.unlink(missing_ok=True)
                    self.combined_decision(state, trigger)
                    proc = self.run_hook()
                    self.context_of(proc)
                    self.assertEqual(self.auto_calls(), [])

    def test_states_that_give_no_advisory_never_ask_for_an_auto_wake(self):
        for state, trigger in [(s, 'quota') for s in ('GO', 'WAIT', 'DONE', 'UNKNOWN')] + [('ROTATE', 'none')]:
            with self.subTest(state=state, trigger=trigger):
                self.calls.unlink(missing_ok=True)
                self.decide(state, trigger)
                self.assert_silent(self.run_hook())
                self.assertEqual(self.auto_calls(), [])
        self.calls.unlink(missing_ok=True)
        self.response.write_text(json.dumps({'ok': False, 'state': 'ROTATE', 'trigger': 'quota'}))
        self.assert_silent(self.run_hook())
        self.assertEqual(self.auto_calls(), [])

    def test_the_auto_wake_runs_inside_the_throttle(self):
        self.env['QUOTA_CHECK_SECONDS'] = '30'
        self.run_hook()
        self.assert_silent(self.run_hook())
        self.assertEqual(self.calls_made(), [['--next', 'me', '--json'], ['--auto-wake', 'me', '--json']])

    def test_a_refused_auto_wake_is_surfaced_with_its_message(self):
        for state in self.TIGHT:
            with self.subTest(state=state):
                self.decide(state)
                self.auto.write_text(json.dumps({'ok': False, 'message': 'atd is not running'}))
                proc = self.run_hook()
                self.assert_never_blocks(proc)
                self.assertEqual(proc.stderr, '')
                context = self.context_of(proc)
                lowered = context.lower()
                self.assertTrue(context.startswith(self.baseline(state)), 'the original advisory is kept in front')
                self.assertIn('automatic reset wake', lowered)
                self.assertIn('not scheduled', lowered)
                self.assertIn('atd is not running', context)
                self.assertIn('--schedule-reset', context)
                self.assertIn('before stopping', lowered)

    def test_a_failed_call_without_a_reply_is_surfaced_as_no_reply(self):
        cases = {
            'non-zero exit, empty output': ('', '1', None),
            'zero exit, empty output': ('', '0', None),
            'zero exit, not JSON': ('garbage', '0', None),
            'non-zero exit, not JSON': ('garbage', '2', None),
            'timeout': ('{}', '0', '10'),
        }
        for label, (body, rc, sleep) in cases.items():
            with self.subTest(case=label):
                self.decide('ROTATE')
                self.auto.write_text(body)
                self.env['TEST_AUTO_RC'] = rc
                if sleep:
                    self.env['TEST_AUTO_SLEEP'] = sleep
                else:
                    self.env.pop('TEST_AUTO_SLEEP', None)
                start = time.monotonic()
                proc = self.run_hook()
                self.assertLess(time.monotonic() - start, 6, 'a hanging auto wake call is cut off')
                self.assert_never_blocks(proc)
                self.assertEqual(proc.stderr, '')
                context = self.context_of(proc)
                lowered = context.lower()
                self.assertIn('automatic reset wake', lowered)
                self.assertIn('not scheduled', lowered)
                self.assertIn('no reply', lowered)
                self.assertIn('--schedule-reset', context)
        self.env.pop('TEST_AUTO_RC', None)
        self.env.pop('TEST_AUTO_SLEEP', None)

    def test_a_non_zero_exit_with_an_ok_true_reply_is_still_a_failure(self):
        self.decide('ROTATE')
        self.auto.write_text(json.dumps({'ok': True, 'state': 'scheduled', 'job': 7}))
        self.env['TEST_AUTO_RC'] = '1'
        context = self.context_of(self.run_hook())
        self.assertIn('not scheduled', context.lower())
        self.assertIn('--schedule-reset', context)

    def test_an_ok_false_reply_with_a_zero_exit_is_a_failure(self):
        self.decide('PARK')
        self.auto.write_text(json.dumps({'ok': False, 'message': 'The at queue could not be read'}))
        context = self.context_of(self.run_hook())
        self.assertIn('The at queue could not be read', context)
        self.assertIn('not scheduled', context.lower())


if __name__ == '__main__':
    unittest.main()
