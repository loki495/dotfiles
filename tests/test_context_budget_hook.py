"""ai/hooks/context-budget.sh: `sessioneer --next` decides when it can, the thresholds file is the fallback."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / 'ai' / 'hooks' / 'context-budget.sh'
THRESHOLDS = ROOT / 'ai' / 'skills' / 'session-flow' / 'thresholds.conf'


def run_proc(tokens, idle_min=0, env=None, prompt='go on'):
    with tempfile.TemporaryDirectory() as tmp:
        ts = (datetime.now(timezone.utc) - timedelta(minutes=idle_min)).strftime('%Y-%m-%dT%H:%M:%S.000Z')
        transcript = Path(tmp) / 't.jsonl'
        transcript.write_text(json.dumps({'type': 'assistant', 'timestamp': ts,
                                          'message': {'usage': {'input_tokens': tokens}}}) + '\n')
        base = {k: v for k, v in os.environ.items() if k not in ('SESSIONEER_SELF', 'SESSIONEER_BIN')}
        base.update({'XDG_RUNTIME_DIR': tmp, 'SESSIONEER_BIN': '/nonexistent/sessioneer'})
        return subprocess.run([str(HOOK)], capture_output=True, text=True,
                              input=json.dumps({'prompt': prompt, 'transcript_path': str(transcript), 'session_id': 's'}),
                              env={**base, **(env or {})})


def run(tokens, idle_min=0, env=None, prompt='go on'):
    proc = run_proc(tokens, idle_min, env, prompt)
    return json.loads(proc.stdout) if proc.stdout.strip() else None


class ContextBudgetHookTest(unittest.TestCase):
    def test_thresholds_file_defines_every_number(self):
        text = THRESHOLDS.read_text()
        for name in ('CTX_GO_MAX', 'QUOTA_GO_MAX', 'CTX_ROTATE', 'QUOTA_PARK', 'QUOTA_CARRY', 'IDLE_MIN', 'IDLE_FLOOR'):
            self.assertRegex(text, rf'(?m)^{name}=\d+$')

    def test_under_the_rotate_threshold_is_silent(self):
        self.assertIsNone(run(90000))

    def test_over_the_rotate_threshold_from_the_file_warns_and_names_session_flow(self):
        context = run(260000)['hookSpecificOutput']['additionalContext']
        self.assertIn('session-flow', context)
        self.assertIn('AskUserQuestion', context)

    def test_a_threshold_file_override_changes_the_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / 't.conf'
            conf.write_text('CTX_ROTATE=50000\n')
            self.assertIn('hookSpecificOutput', run(60000, env={'SESSION_FLOW_THRESHOLDS': str(conf)}))

    def test_environment_override_wins_over_the_file(self):
        self.assertIsNone(run(260000, env={'CLAUDE_CTX_BUDGET': '400000'}))

    def test_idle_with_a_big_context_blocks_once(self):
        out = run(120000, idle_min=90)
        self.assertEqual(out['decision'], 'block')
        self.assertIn('session-flow', out['reason'])

    def test_slash_commands_pass_through(self):
        self.assertIsNone(run(300000, prompt='/rotate'))


class NextDecisionTest(unittest.TestCase):
    """Intent: the CLI's own decision wins; the thresholds arithmetic still covers a broken binary."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.args = self.tmp / 'args'
        self.bin = self.tmp / 'sessioneer'
        self.conf = self.tmp / 'thresholds.conf'

    def stub(self, out='', rc=0, sleep=0):
        body = ['#!/bin/sh', f'echo "$@" >> {self.args}']
        if sleep:
            # exec, so the timeout kills this very process and nothing keeps the pipe open
            body.append(f'exec sleep {sleep}')
        else:
            body += [f"printf '%s' {shlex.quote(out)}", f'exit {rc}']
        self.bin.write_text('\n'.join(body) + '\n')
        os.chmod(self.bin, 0o755)

    def env(self, **conf):
        self.conf.write_text(''.join(f'{k}={v}\n' for k, v in conf.items()))
        return {'SESSIONEER_BIN': str(self.bin), 'SESSION_FLOW_THRESHOLDS': str(self.conf)}

    def recorded(self):
        return self.args.read_text().split() if self.args.exists() else []

    def test_the_next_state_warns_even_when_the_file_would_stay_silent(self):
        self.stub(json.dumps({'ok': True, 'state': 'ROTATE', 'why': 'context at 260000 tokens',
                              'trigger': 'context'}))
        out = run(90000, env=self.env(CTX_ROTATE=500000))
        self.assertIsNotNone(out, 'a ROTATE decision must produce the over-budget advisory')
        self.assertIn('session-flow', out['hookSpecificOutput']['additionalContext'])
        self.assertIn('AskUserQuestion', out['hookSpecificOutput']['additionalContext'])

    def test_quota_states_advise_automatic_handoff_without_another_question(self):
        for state in ('WARM_TIGHT', 'CHECKPOINT', 'ROTATE', 'PARK'):
            with self.subTest(state=state):
                self.stub(json.dumps({'ok': True, 'state': state, 'trigger': 'quota',
                                      'why': 'quota pressure'}))
                out = run(90000, env=self.env(CTX_ROTATE=500000))
                details = out['hookSpecificOutput']
                self.assertEqual(details['hookEventName'], 'UserPromptSubmit')
                context = details['additionalContext']
                for word in ('session-flow', 'automatic', 'quota', 'handoff', 'checkpoint', 'claim', 'park'):
                    self.assertIn(word, context.lower())
                self.assertNotIn('AskUserQuestion', context)

    def test_non_quota_warm_tight_stays_silent(self):
        self.stub(json.dumps({'ok': True, 'state': 'WARM_TIGHT', 'trigger': 'context'}))
        self.assertIsNone(run(90000, env=self.env(CTX_ROTATE=50000)))

    def test_context_rotate_checks_for_masked_quota_before_asking(self):
        decision = json.dumps({'ok': True, 'state': 'ROTATE', 'trigger': 'context',
                               'source': {'agent': 'claude', 'profile': 'personal'}})
        self.stub(decision)
        context = run(90000, env=self.env(CTX_ROTATE=500000))['hookSpecificOutput']['additionalContext']
        for word in ('check live quota', 'automatic quota handoffs', 'if quota is tight', 'context-only'):
            self.assertIn(word, context.lower())
        self.assertIn('AskUserQuestion', context)

    def test_the_next_call_is_asked_for_the_decision(self):
        self.stub(json.dumps({'ok': True, 'state': 'ROTATE', 'why': 'context at 260000 tokens',
                              'trigger': 'context'}))
        run(90000, env=self.env(CTX_ROTATE=500000))
        self.assertIn('--next', self.recorded())

    def test_a_go_state_stays_silent_even_when_the_file_would_warn(self):
        self.stub(json.dumps({'ok': True, 'state': 'GO', 'why': 'context 90000, quota 12%',
                              'trigger': 'none'}))
        self.assertIsNone(run(90000, env=self.env(CTX_ROTATE=50000)))

    def test_a_hanging_binary_does_not_hold_the_prompt(self):
        self.stub(sleep=10)
        started = time.monotonic()
        proc = run_proc(90000, env=self.env(CTX_ROTATE=500000))
        elapsed = time.monotonic() - started
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('--next', self.recorded())
        self.assertLess(elapsed, 4, 'the --next call must carry a short timeout')


RESET_PROMPT = 'The quota window has reset. Continue where you left off.'


class ResetPromptColdGuardTest(unittest.TestCase):
    """Intent: the wake job's own prompt is the one prompt the idle (cold-cache) block lets through, without
    spending the once-per-idle marker; every other cold prompt, near-misses included, is still blocked."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.runtime = self.tmp / 'runtime'
        self.runtime.mkdir()
        self.marker = self.runtime / 'claude-context-budget' / 's'
        self.args = self.tmp / 'args'
        self.bin = self.tmp / 'sessioneer'
        self.conf = self.tmp / 'thresholds.conf'
        self.conf.write_text('CTX_ROTATE=250000\n')
        self.stamp = (datetime.now(timezone.utc) - timedelta(minutes=90)).strftime('%Y-%m-%dT%H:%M:%S.000Z')

    def stub(self, out):
        self.bin.write_text(f'#!/bin/sh\necho "$@" >> {self.args}\nprintf \'%s\' {shlex.quote(out)}\n')
        os.chmod(self.bin, 0o755)

    def run_hook(self, prompt, tokens=120000):
        transcript = self.tmp / 't.jsonl'
        transcript.write_text(json.dumps({'type': 'assistant', 'timestamp': self.stamp,
                                          'message': {'usage': {'input_tokens': tokens}}}) + '\n')
        base = {k: v for k, v in os.environ.items() if k not in ('SESSIONEER_SELF', 'SESSIONEER_BIN')}
        base.update({'XDG_RUNTIME_DIR': str(self.runtime), 'SESSION_FLOW_THRESHOLDS': str(self.conf),
                     'SESSIONEER_BIN': str(self.bin) if self.bin.exists() else '/nonexistent/sessioneer'})
        proc = subprocess.run([str(HOOK)], capture_output=True, text=True, env=base,
                              input=json.dumps({'prompt': prompt, 'transcript_path': str(transcript), 'session_id': 's'}))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout) if proc.stdout.strip() else None

    def test_the_exact_reset_prompt_passes_the_cold_guard(self):
        out = self.run_hook(RESET_PROMPT)
        self.assertTrue(out is None or out.get('decision') != 'block', out)

    def test_surrounding_whitespace_is_trimmed(self):
        for prompt in (RESET_PROMPT + '\n', '  ' + RESET_PROMPT, '\t' + RESET_PROMPT + '  \n'):
            with self.subTest(prompt=prompt):
                self.marker.unlink(missing_ok=True)
                out = self.run_hook(prompt)
                self.assertTrue(out is None or out.get('decision') != 'block', out)

    def test_the_marker_is_left_untouched(self):
        self.run_hook(RESET_PROMPT)
        self.assertFalse(self.marker.exists(), 'a passed reset prompt must not write the marker')
        self.marker.parent.mkdir(parents=True, exist_ok=True)
        self.marker.write_text('earlier-stamp')
        self.run_hook(RESET_PROMPT)
        self.assertEqual(self.marker.read_text(), 'earlier-stamp')

    def test_a_cold_prompt_after_the_reset_prompt_is_still_blocked_once(self):
        self.run_hook(RESET_PROMPT)
        first = self.run_hook('go on')
        self.assertEqual(first['decision'], 'block')
        self.assertIn('session-flow', first['reason'])
        self.assertIsNone(self.run_hook('go on'), 'the normal once-per-idle marker still works')

    def test_the_rest_of_the_hook_still_runs_for_the_reset_prompt(self):
        self.stub(json.dumps({'ok': True, 'state': 'ROTATE', 'trigger': 'quota', 'why': 'quota pressure'}))
        out = self.run_hook(RESET_PROMPT)
        self.assertIn('--next', self.args.read_text().split())
        self.assertNotEqual(out.get('decision'), 'block')
        context = out['hookSpecificOutput']['additionalContext']
        self.assertIn('session-flow', context)
        self.assertIn('quota', context.lower())
        self.assertFalse(self.marker.exists())

    def test_the_budget_warning_still_runs_for_the_reset_prompt(self):
        out = self.run_hook(RESET_PROMPT, tokens=300000)
        self.assertNotEqual(out.get('decision'), 'block')
        self.assertIn('session-flow', out['hookSpecificOutput']['additionalContext'])
        self.assertIn('300k', out['systemMessage'])

    def test_any_other_cold_prompt_is_blocked(self):
        for prompt in ('go on', 'The quota window has reset. Continue where you left off',
                       'The quota window has reset. Continue where you left off!',
                       'the quota window has reset. continue where you left off.',
                       'The quota window has reset.  Continue where you left off.',
                       RESET_PROMPT + ' Also delete the build directory.',
                       'Please note: ' + RESET_PROMPT,
                       RESET_PROMPT + '\nSecond line.',
                       RESET_PROMPT.replace('reset', 'been reset'), ''):
            with self.subTest(prompt=prompt):
                self.marker.unlink(missing_ok=True)
                out = self.run_hook(prompt)
                self.assertIsNotNone(out)
                self.assertEqual(out['decision'], 'block')
                self.assertIn('session-flow', out['reason'])
                self.assertTrue(self.marker.exists(), 'a blocked prompt writes the marker as before')

    def test_a_warm_session_is_unaffected_by_the_reset_prompt(self):
        self.stamp = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z')
        self.assertIsNone(self.run_hook(RESET_PROMPT))


if __name__ == '__main__':
    unittest.main()
