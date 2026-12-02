"""ai/hooks/recap-gap.py: UserPromptSubmit hook that asks for a 3-line recap after a long idle gap.

Intent notes:
 - file: exists, executable, python3 shebang;
 - first prompt of a session: silent, but the timestamp is stored (state dir RECAP_GAP_STATE_DIR, default
   $HOME/.local/state/recap-gap/);
 - gap >= minutes (RECAP_GAP_MIN env, else RECAP_GAP_MIN in thresholds.conf, else 120): one JSON object with
   hookSpecificOutput.additionalContext asking for a 3-line recap (goal, where we stopped, what is pending);
   gap below it: silent; the boundary is inclusive;
 - every counted prompt updates the timestamp (so a prompt right after a recap is silent);
 - prompts starting `[sessioneer peer:` or `<task-notification>` neither trigger nor update the timestamp,
   and as a session's first prompt they do not create state;
 - prompts starting (after whitespace) with `/` or `<` also neither count nor trigger;
 - state writes are atomic (no leftover temp files); an empty existing state file acts like a missing timestamp;
 - sessions are independent; garbage or incomplete stdin exits 0 silently.
RECAP_GAP_NOW (epoch seconds) replaces the clock so no test sleeps. HOME is a temp dir; no real state is touched.
Assumptions not stated by the Contract: see the report (unset RECAP_GAP_MIN with the conf file as source is
checked against the conf in the repo, defaulting to 120 when the key is absent).
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / 'ai' / 'hooks' / 'recap-gap.py'
CONF = ROOT / 'ai' / 'skills' / 'session-flow' / 'thresholds.conf'
T0 = 1_800_000_000
MIN = 60


class RecapGapHookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        self.state = t / 'state'
        self.home = t / 'home'
        self.home.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('RECAP_GAP_')}
        self.env.update({'HOME': str(self.home), 'RECAP_GAP_STATE_DIR': str(self.state), 'RECAP_GAP_MIN': '120'})

    def run_hook(self, payload=None, now=T0, env=None, raw=None):
        data = raw if raw is not None else json.dumps(payload)
        e = {**self.env, **(env or {})}
        if now is not None:
            e['RECAP_GAP_NOW'] = str(now)
        return subprocess.run([sys.executable, str(HOOK)], input=data, capture_output=True, text=True, timeout=30, env=e)

    def prompt(self, text='hello', now=T0, session='s1', env=None):
        return self.run_hook({'hook_event_name': 'UserPromptSubmit', 'session_id': session, 'prompt': text}, now=now, env=env)

    def assert_silent(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, '')

    def assert_recap(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        spec = out['hookSpecificOutput']
        self.assertEqual(spec['hookEventName'], 'UserPromptSubmit')
        text = spec['additionalContext'].lower()
        self.assertIn('recap', text)
        self.assertIn('3', text)
        for part in ('goal', 'stopped', 'pending'):
            self.assertIn(part, text)

    def state_files(self):
        return [p for p in self.state.rglob('*') if p.is_file()] if self.state.exists() else []

    def test_hook_file_exists_and_is_executable(self):
        self.assertTrue(HOOK.is_file(), 'recap-gap.py is missing')
        self.assertTrue(os.access(HOOK, os.X_OK), 'recap-gap.py is not executable')
        self.assertIn('python3', HOOK.read_text().splitlines()[0])

    # --- happy paths ---
    def test_first_prompt_is_silent_and_stores_a_timestamp(self):
        self.assert_silent(self.prompt())
        self.assertEqual(len(self.state_files()), 1)

    def test_gap_above_minimum_injects_recap(self):
        self.prompt(now=T0)
        self.assert_recap(self.prompt(now=T0 + 121 * MIN))

    def test_gap_exactly_minimum_injects_recap(self):
        self.prompt(now=T0)
        self.assert_recap(self.prompt(now=T0 + 120 * MIN))

    def test_gap_one_second_below_minimum_is_silent(self):
        self.prompt(now=T0)
        self.assert_silent(self.prompt(now=T0 + 120 * MIN - 1))

    def test_short_gap_is_silent(self):
        self.prompt(now=T0)
        self.assert_silent(self.prompt(now=T0 + 5 * MIN))

    def test_counted_prompt_updates_timestamp(self):
        self.prompt(now=T0)
        self.assert_recap(self.prompt(now=T0 + 200 * MIN))
        self.assert_silent(self.prompt(now=T0 + 201 * MIN))

    def test_short_gap_prompts_slide_the_window(self):
        for i in range(0, 6):
            self.assert_silent(self.prompt(now=T0 + i * 100 * MIN))

    def test_env_minimum_override(self):
        self.prompt(now=T0, env={'RECAP_GAP_MIN': '10'})
        self.assert_silent(self.prompt(now=T0 + 9 * MIN, env={'RECAP_GAP_MIN': '10'}))
        self.assert_recap(self.prompt(now=T0 + 19 * MIN, env={'RECAP_GAP_MIN': '10'}))

    def test_minimum_default_comes_from_conf_or_120(self):
        m = re.search(r'^\s*RECAP_GAP_MIN=(\d+)', CONF.read_text(), re.M)
        minutes = int(m.group(1)) if m else 120
        env = {k: v for k, v in self.env.items() if k != 'RECAP_GAP_MIN'}
        self.env = env
        self.prompt(now=T0)
        self.assert_silent(self.prompt(now=T0 + (minutes - 1) * MIN))
        self.prompt(now=T0 + 10_000_000)
        self.assert_recap(self.prompt(now=T0 + 10_000_000 + minutes * MIN))

    def test_default_state_dir_is_under_home(self):
        env = {k: v for k, v in self.env.items() if k != 'RECAP_GAP_STATE_DIR'}
        self.env = env
        self.assert_silent(self.prompt())
        d = self.home / '.local' / 'state' / 'recap-gap'
        self.assertTrue(d.is_dir())
        self.assertTrue(any(p.is_file() for p in d.rglob('*')))

    def test_sessions_are_independent(self):
        self.prompt(session='a', now=T0)
        self.assert_silent(self.prompt(session='b', now=T0 + 500 * MIN))
        self.assert_recap(self.prompt(session='a', now=T0 + 500 * MIN))

    def test_state_dir_is_created_when_missing(self):
        self.assertFalse(self.state.exists())
        self.prompt()
        self.assertTrue(self.state.is_dir())

    # --- non-counted prompts ---
    def test_peer_message_does_not_trigger_or_update(self):
        self.prompt(now=T0)
        self.assert_silent(self.prompt('[sessioneer peer: cc-x] hi', now=T0 + 300 * MIN))
        self.assert_recap(self.prompt('real prompt', now=T0 + 301 * MIN))

    def test_task_notification_does_not_trigger_or_update(self):
        self.prompt(now=T0)
        self.assert_silent(self.prompt('<task-notification>done</task-notification>', now=T0 + 300 * MIN))
        self.assert_recap(self.prompt('real prompt', now=T0 + 301 * MIN))

    def test_peer_prompt_does_not_refresh_a_recent_timestamp(self):
        self.prompt(now=T0)
        self.prompt('[sessioneer peer: cc-x] ping', now=T0 + 119 * MIN)
        self.assert_recap(self.prompt('real prompt', now=T0 + 121 * MIN))

    def test_peer_prompt_as_first_prompt_creates_no_state(self):
        self.assert_silent(self.prompt('[sessioneer peer: cc-x] hi', now=T0))
        self.assertEqual(self.state_files(), [])
        self.assert_silent(self.prompt('real prompt', now=T0 + 500 * MIN))

    def test_task_notification_as_first_prompt_creates_no_state(self):
        self.assert_silent(self.prompt('<task-notification>x', now=T0))
        self.assertEqual(self.state_files(), [])

    def test_slash_and_angle_prompts_do_not_trigger_or_update(self):
        for text in ('/clear', '  /model opus', '<local-command-stdout>x', '\n <foo>'):
            with self.subTest(text=text):
                self.setUp()
                self.prompt(now=T0)
                self.assert_silent(self.prompt(text, now=T0 + 300 * MIN))
                self.assert_recap(self.prompt('real prompt', now=T0 + 301 * MIN))

    def test_slash_prompt_as_first_prompt_creates_no_state(self):
        self.assert_silent(self.prompt('/help', now=T0))
        self.assert_silent(self.prompt(' <x>', now=T0))
        self.assertEqual(self.state_files(), [])

    def test_slash_in_the_middle_still_counts(self):
        self.prompt(now=T0)
        self.assert_recap(self.prompt('run /clear then <x>', now=T0 + 300 * MIN))

    # --- atomic state ---
    def test_no_temp_files_left_after_runs(self):
        for i in range(4):
            self.prompt(now=T0 + i * MIN)
        self.prompt(now=T0 + 500 * MIN)
        self.assertEqual(len(self.state_files()), 1)
        self.assertEqual(len(list(self.state.iterdir())), 1)

    def test_empty_state_file_acts_like_missing_timestamp(self):
        self.prompt(now=T0)
        for p in self.state_files():
            p.write_text('')
        self.assert_silent(self.prompt(now=T0 + 500 * MIN))
        self.assertEqual(len(self.state_files()), 1)
        self.assert_recap(self.prompt(now=T0 + 700 * MIN))

    def test_marker_in_the_middle_still_counts(self):
        self.prompt(now=T0)
        self.assert_recap(self.prompt('please explain [sessioneer peer: x] and <task-notification>', now=T0 + 300 * MIN))

    # --- sad paths ---
    def test_garbage_stdin_exits_zero_silently(self):
        for raw in ('', 'not json', '{', '[]', 'null', '"x"', '\x00\xff'):
            with self.subTest(raw=raw):
                self.assert_silent(self.run_hook(raw=raw))

    def test_missing_fields_exit_zero_silently(self):
        for payload in ({}, {'session_id': 's1'}, {'prompt': 'hi'}, {'session_id': 5, 'prompt': 'hi'},
                        {'session_id': 's1', 'prompt': None}):
            with self.subTest(payload=payload):
                self.assert_silent(self.run_hook(payload))

    def test_corrupt_state_file_exits_zero(self):
        self.prompt(now=T0)
        for p in self.state_files():
            p.write_text('garbage')
        proc = self.prompt(now=T0 + 500 * MIN)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(proc.stdout.strip()[:1], ('', '{'))

    def test_unwritable_state_dir_exits_zero(self):
        blocker = Path(self.tmp.name) / 'blocker'
        blocker.write_text('a file, not a dir')
        proc = self.prompt(env={'RECAP_GAP_STATE_DIR': str(blocker / 'sub')})
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_invalid_env_minimum_exits_zero(self):
        self.prompt(now=T0)
        proc = self.prompt(now=T0 + 500 * MIN, env={'RECAP_GAP_MIN': 'abc'})
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_clock_going_backwards_is_silent(self):
        self.prompt(now=T0 + 1000 * MIN)
        self.assert_silent(self.prompt(now=T0))

    def test_output_is_one_json_object(self):
        self.prompt(now=T0)
        proc = self.prompt(now=T0 + 500 * MIN)
        self.assertEqual(len(proc.stdout.strip().splitlines()), 1)
        json.loads(proc.stdout)


if __name__ == '__main__':
    unittest.main()
