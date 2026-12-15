"""ai/hooks/dibs-block.py with SESSIONEER_TASK=<N>: the session is bound to Dibs task N at its first prompt.

Exercised only against the stub Dibs CLI of test_dibs_block_hook (a JSON file), a temp git repo and a
transcript file for work lines. No real Dibs, database or notification is touched.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from claude_agent_fixture import use_test_process_as_claude
from test_dibs_block_hook import STUB

HOOK = Path(__file__).resolve().parents[1] / 'ai' / 'hooks' / 'dibs-block.py'


class BindTestCase(unittest.TestCase):
    def setUp(self):
        use_test_process_as_claude(self)
        self.tmp = tempfile.TemporaryDirectory(dir='/var/tmp')  # outside /tmp: /tmp edits are exempt
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / 'stub.py').write_text(STUB)
        self.stub = root / 'stub.py'
        self.db = root / 'db.json'
        self.db.write_text(json.dumps({'log': [], 'claims': {}, 'issues': {
            '5': {'state': 'OPEN', 'body': 'Goal.\n\n## Status\nwip', 'revision': 3},
            '6': {'state': 'CLOSED', 'body': '', 'revision': 1},
            '7': {'state': 'OPEN', 'body': '', 'revision': 1}}}))
        self.repo = root / 'repo'
        self.repo.mkdir()
        subprocess.run(['git', '-C', str(self.repo), 'init', '-q', '-b', 'bind-test'], check=True)
        (self.repo / 'changed.txt').write_text('work in progress')
        self.state = root / 'state'
        self.transcript = root / 'transcript.jsonl'
        (root / 'xdg').mkdir()
        (root / 'home').mkdir()
        (root / 'rules.md').write_text('')
        (root / 'trig.json').write_text('{}')
        env = {**os.environ, 'DIBS_CLI': f'{sys.executable} {self.stub} {self.db}',
               'DIBS_BLOCK_STATE_DIR': str(self.state), 'DIBS_ATLAS_HINTS': str(root / 'hints.jsonl'),
               'DIBS_ATLAS_SYNC': 'off', 'DIBS_AGENT_PID': str(os.getpid()), 'SESSIONEER_SELF': 'tester',
               'XDG_RUNTIME_DIR': str(root / 'xdg'), 'HOME': str(root / 'home'),
               'RULE_FILES': str(root / 'rules.md'), 'RULE_TRIGGERS': str(root / 'trig.json'),
               'RULE_STATE_DIR': str(root / 'rstate'), 'RULE_PRIVATE_KEYS': str(root / 'nokeys.json'),
               'LESSON_CACHE': str(root / 'lessons.json'), 'LESSON_REFRESH': 'off',
               'SESSIONEER_BIN': str(root / 'no-sessioneer')}
        env.pop('DIBS_BLOCK_DRY_RUN', None)
        env['SESSIONEER_TASK'] = '5'  # bound by default; tests of unbound sessions override it
        self.env = env

    # --- helpers ---

    def hook(self, mode, env=None, **data):
        """Run one hook mode; an env value of None removes that variable."""
        merged = {**self.env, **(env or {})}
        merged = {k: v for k, v in merged.items() if v is not None}
        payload = {'session_id': 'sess-1', 'cwd': str(self.repo), **data}
        p = subprocess.run([sys.executable, str(HOOK), mode], input=json.dumps(payload), capture_output=True,
                           text=True, env=merged)
        self.assertEqual(p.returncode, 0, p.stderr)
        try:
            return json.loads(p.stdout) if p.stdout.strip() else None
        except json.JSONDecodeError:
            self.fail(f'Non-JSON hook stdout: {p.stdout!r}')

    def dbs(self):
        return json.loads(self.db.read_text())

    def update_db(self, **changes):
        db = self.dbs(); db.update(changes); self.db.write_text(json.dumps(db))

    def calls(self, cmd):
        return [c for c in self.dbs()['log'] if c[0] == cmd]

    def claimed_ids(self):
        return [c[1] for c in self.calls('claim')]

    def heartbeat_ids(self):
        return {c[1] for c in self.calls('heartbeat')}

    def comment_issues(self):
        """Task ids of every comment call; an in-place edit (--comment-id=) is resolved through the stored comment."""
        comments = self.dbs().get('comments', {})
        ids = set()
        for call in self.calls('comment'):
            edit = next((a for a in call[1:] if a.startswith('--comment-id=')), None)
            ids.add(comments[edit.split('=', 1)[1]]['issue'] if edit else call[1])
        return ids

    def state_json(self, session='sess-1'):
        path = self.state / f'{session}.json'
        return json.loads(path.read_text()) if path.exists() else {}

    def bound_value(self, session='sess-1'):
        return self.state_json(session).get('bound')

    def assert_bound_to(self, task, session='sess-1'):
        self.assertIsNotNone(self.bound_value(session), 'state has no "bound" key')
        self.assertEqual(str(self.bound_value(session)), str(task))

    def context(self, out):
        self.assertIsNotNone(out, 'the prompt hook printed nothing')
        return out['hookSpecificOutput']['additionalContext']

    def text_of(self, out):
        """Every string the hook printed, for warnings that may sit in systemMessage or additionalContext."""
        return json.dumps(out or {}).lower()

    def assert_not_denied(self, out):
        if out:
            self.assertNotEqual(out.get('hookSpecificOutput', {}).get('permissionDecision'), 'deny', out)

    def assert_denied(self, out):
        self.assertIsNotNone(out, 'expected a denial, the guard printed nothing')
        self.assertEqual(out['hookSpecificOutput']['permissionDecision'], 'deny')

    def edit(self, **extra):
        return self.hook('guard', tool_name='Edit', tool_input={'file_path': str(self.repo / 'changed.txt')}, **extra)

    def declare(self, line, env=None):
        """An edit made in a turn that carries this work line."""
        entries = ({'type': 'text', 'text': line}, {'type': 'tool_use', 'id': 'toolu_1', 'name': 'Edit', 'input': {}})
        self.transcript.write_text(''.join(json.dumps({'type': 'assistant', 'message': {'content': [e]}}) + '\n'
                                           for e in entries))
        return self.edit(transcript_path=str(self.transcript), tool_use_id='toolu_1', env=env)

    def failing_cli(self):
        failing = Path(self.tmp.name) / 'fail.py'
        failing.write_text('import sys\nprint("boom")\nsys.exit(1)\n')
        return f'{sys.executable} {failing}'

    def bind(self, prompt='Fix the parser and run its focused tests'):
        out = self.hook('prompt', prompt=prompt)
        self.assert_bound_to(5)
        return out


class BindOnFirstPromptTest(BindTestCase):
    """Contract 1: the first prompt claims task N once, without any `dibs N` text, and says so."""

    def test_first_prompt_claims_the_bound_task_with_the_usual_agent_string(self):
        out = self.hook('prompt', prompt='Fix the parser and run its focused tests')
        self.assertEqual(self.claimed_ids(), ['5'])
        call = self.calls('claim')[0]
        self.assertIn('--agent=claude:tester:sess-1', call)
        self.assertIn(f'--pid={os.getpid()}', call)
        self.assertEqual(set(self.dbs()['claims']), {'5'})
        self.assertTrue(self.dbs()['claims']['5']['agent'].endswith(':sess-1'))
        ctx = self.context(out).lower()
        self.assertRegex(ctx, r'\b5\b')
        self.assertTrue('claimed' in ctx or 'bound' in ctx, ctx)

    def test_prompt_text_needs_no_dibs_reference(self):
        for prompt in ('hello', 'Please continue', 'x'):
            with self.subTest(prompt=prompt):
                db = self.dbs(); db.update(log=[], claims={}); self.db.write_text(json.dumps(db))
                self.hook('prompt', session_id=f'plain-{prompt}', prompt=prompt)
                self.assertEqual(self.claimed_ids(), ['5'])

    def test_claim_token_is_kept_so_heartbeat_renews_it(self):
        self.bind()
        self.hook('heartbeat', env={'DIBS_BLOCK_BEAT_SECONDS': '0'})
        beats = self.calls('heartbeat')
        self.assertEqual({b[1] for b in beats}, {'5'})
        self.assertIn('--token=tok5', beats[0])

    def test_checkpoint_touches_only_the_bound_task(self):
        self.bind()
        self.hook('checkpoint', hook_event_name='Stop')
        self.hook('checkpoint', hook_event_name='PreCompact')
        self.assertLessEqual(self.heartbeat_ids(), {'5'})
        self.assertLessEqual(self.comment_issues(), {'5'})
        self.assertEqual(self.claimed_ids(), ['5'])


class BindIsIdempotentTest(BindTestCase):
    """Contract 2: one claim per session, however many prompts, and 'bound' records N."""

    def test_state_records_the_bound_task(self):
        self.assertNotIn('bound', self.state_json())
        self.hook('prompt', prompt='first')
        self.assert_bound_to(5)

    def test_later_prompts_make_no_second_claim(self):
        self.hook('prompt', prompt='first')
        for prompt in ('second', 'third', 'and a fourth'):
            self.hook('prompt', prompt=prompt)
        self.assertEqual(self.claimed_ids(), ['5'])
        self.assert_bound_to(5)

    def test_rerun_with_same_session_state_makes_no_second_claim(self):
        self.hook('prompt', prompt='same prompt')
        self.hook('prompt', prompt='same prompt')
        self.assertEqual(len(self.calls('claim')), 1)

    def test_other_hook_modes_keep_the_bound_marker_and_claim_count(self):
        self.bind()
        self.hook('heartbeat', env={'DIBS_BLOCK_BEAT_SECONDS': '0'})
        self.hook('checkpoint', hook_event_name='Stop')
        self.hook('stop', last_assistant_message='plain reply')
        self.hook('prompt', prompt='after the others')
        self.assert_bound_to(5)
        self.assertEqual(self.claimed_ids(), ['5'])

    def test_each_session_binds_separately(self):
        self.hook('prompt', session_id='sess-a', prompt='hi')
        self.assert_bound_to(5, 'sess-a')
        self.update_db(claims={})  # the first claim ended
        self.hook('prompt', session_id='sess-b', prompt='hi')
        self.assert_bound_to(5, 'sess-b')
        self.assertEqual(self.claimed_ids(), ['5', '5'])
        agents = [next(a for a in c if a.startswith('--agent=')) for c in self.calls('claim')]
        self.assertEqual(agents, ['--agent=claude:tester:sess-a', '--agent=claude:tester:sess-b'])


class BoundSessionSkipsTextClaimsTest(BindTestCase):
    """Contract 3: in a bound session `work on dibs 7` is plain text; only N is held and renewed."""

    def test_dibs_reference_in_prompt_claims_nothing_more(self):
        self.bind()
        self.hook('prompt', prompt='work on dibs 7')
        self.assertEqual(self.claimed_ids(), ['5'])
        self.assertEqual(set(self.dbs()['claims']), {'5'})

    def test_dibs_reference_in_the_binding_prompt_itself_is_ignored(self):
        self.hook('prompt', prompt='work on dibs 7')
        self.assertEqual(self.claimed_ids(), ['5'])
        self.assertEqual(set(self.dbs()['claims']), {'5'})
        self.assert_bound_to(5)

    def test_renewals_renew_only_the_bound_task(self):
        self.bind()
        self.hook('prompt', prompt='work on dibs 7')
        self.hook('heartbeat', env={'DIBS_BLOCK_BEAT_SECONDS': '0'})
        self.hook('checkpoint', hook_event_name='Stop')
        self.assertEqual(self.heartbeat_ids(), {'5'})
        self.assertLessEqual(self.comment_issues(), {'5'})


class BoundGuardTest(BindTestCase):
    """Contract 4: a bound session counts as holding N; work lines naming another task are refused."""

    def test_mutations_without_a_work_line_are_allowed_for_the_bound_session(self):
        self.bind()
        cases = (('Edit', {'file_path': str(self.repo / 'changed.txt')}),
                 ('Write', {'file_path': str(self.repo / 'new.txt')}),
                 ('Bash', {'command': 'touch f'}))
        for tool, inp in cases:
            with self.subTest(tool=tool):
                out = self.hook('guard', tool_name=tool, tool_input=inp)
                self.assert_not_denied(out)
        self.assertEqual(self.claimed_ids(), ['5'])
        self.assertEqual(self.calls('create'), [])

    def test_unbound_control_session_is_still_denied(self):
        self.hook('prompt', prompt='fix the parser', env={'SESSIONEER_TASK': None})
        self.assert_denied(self.edit(env={'SESSIONEER_TASK': None}))

    def test_work_line_for_another_task_is_refused_with_a_warning_and_the_edit_goes_through(self):
        self.bind()
        out = self.declare('[work 7 | x | code]')
        self.assert_not_denied(out)
        self.assertNotIn('7', self.claimed_ids())
        self.assertEqual(self.claimed_ids(), ['5'])
        self.assertEqual(set(self.dbs()['claims']), {'5'})
        text = self.text_of(out)
        self.assertIn('bound', text)
        self.assertRegex(text, r'\b5\b')

    def test_work_new_is_refused_the_same_way(self):
        self.bind()
        issues_before = set(self.dbs()['issues'])
        out = self.declare('[work new | x | code]')
        self.assert_not_denied(out)
        self.assertEqual(self.calls('create'), [])
        self.assertEqual(set(self.dbs()['issues']), issues_before)
        self.assertEqual(self.claimed_ids(), ['5'])
        text = self.text_of(out)
        self.assertIn('bound', text)
        self.assertRegex(text, r'\b5\b')

    def test_work_line_for_the_bound_task_is_accepted_without_a_second_claim(self):
        self.bind()
        self.assert_not_denied(self.declare('[work 5 | x | code]'))
        self.assertEqual(self.claimed_ids(), ['5'])
        self.assertEqual(self.calls('create'), [])

    def test_work_none_stays_allowed(self):
        self.bind()
        self.assert_not_denied(self.declare('[work none | scratch | code]'))
        self.assertEqual(self.claimed_ids(), ['5'])
        self.assertEqual(self.calls('create'), [])

    def test_refused_work_line_does_not_change_what_is_held(self):
        self.bind()
        self.declare('[work 7 | x | code]')
        self.hook('heartbeat', env={'DIBS_BLOCK_BEAT_SECONDS': '0'})
        self.assertEqual(self.heartbeat_ids(), {'5'})
        self.assert_bound_to(5)


class RefusedBindTest(BindTestCase):
    """Contract 5: a live claim by someone else is reported once, with the takeover pointer, and retried later."""

    def hold_elsewhere(self):
        self.update_db(claims={'5': {'token': 'other', 'agent': 'claude:other:sess-9'}})

    def test_refusal_is_reported_with_the_takeover_path_and_does_not_bind(self):
        self.hold_elsewhere()
        out = self.hook('prompt', prompt='Fix the parser')
        ctx = self.context(out)
        self.assertRegex(ctx, r'\b5\b')
        self.assertIn('work-tracking.md', ctx)
        self.assertIn('previous claimant', ctx)
        self.assertNotIn('bound', self.state_json())
        self.assertEqual(set(self.dbs()['claims']), {'5'})
        self.assertEqual(self.dbs()['claims']['5']['agent'], 'claude:other:sess-9')

    def test_repeated_refusal_does_not_repeat_the_message(self):
        self.hold_elsewhere()
        self.hook('prompt', prompt='Fix the parser')
        for prompt in ('and again', 'a third time'):
            out = self.hook('prompt', prompt=prompt)
            text = self.text_of(out)
            self.assertNotIn('work-tracking.md', text)
            self.assertNotIn('previous claimant', text)
        self.assertNotIn('bound', self.state_json())

    def test_a_later_prompt_binds_once_the_claim_is_freed(self):
        self.hold_elsewhere()
        self.hook('prompt', prompt='Fix the parser')
        self.hook('prompt', prompt='still blocked')
        self.update_db(claims={})
        out = self.hook('prompt', prompt='now free')
        self.assert_bound_to(5)
        ctx = self.context(out).lower()
        self.assertRegex(ctx, r'\b5\b')
        self.assertTrue('claimed' in ctx or 'bound' in ctx, ctx)
        self.assertTrue(self.dbs()['claims']['5']['agent'].endswith(':sess-1'))
        self.assertNotIn('previous claimant', ctx)
        before = len(self.calls('claim'))
        self.hook('prompt', prompt='after binding')
        self.assertEqual(len(self.calls('claim')), before)

    def test_refused_session_never_claims_text_referenced_tasks_as_a_fallback_for_n(self):
        self.hold_elsewhere()
        self.hook('prompt', prompt='work on dibs 7')
        self.assertNotIn('7', self.claimed_ids())
        self.assertEqual(set(self.dbs()['claims']), {'5'})


class UnusableTaskTest(BindTestCase):
    """Contract 6: a closed or missing task is a refusal on the prompt, never a crash or a binding."""

    def test_closed_task_is_reported_and_not_bound(self):
        out = self.hook('prompt', prompt='Fix the parser', env={'SESSIONEER_TASK': '6'})
        ctx = self.context(out)
        self.assertRegex(ctx, r'\b6\b')
        self.assertNotIn('bound', self.state_json())
        self.assertNotIn('6', self.dbs()['claims'])

    def test_missing_task_is_reported_and_not_bound(self):
        out = self.hook('prompt', prompt='Fix the parser', env={'SESSIONEER_TASK': '99'})
        ctx = self.context(out)
        self.assertRegex(ctx, r'\b99\b')
        self.assertNotIn('bound', self.state_json())
        self.assertNotIn('99', self.dbs()['claims'])

    def test_unusable_task_leaves_the_session_working(self):
        for task in ('6', '99'):
            with self.subTest(task=task):
                env = {'SESSIONEER_TASK': task}
                self.hook('prompt', session_id=f'u{task}', prompt='first', env=env)
                self.hook('prompt', session_id=f'u{task}', prompt='second', env=env)
                self.hook('heartbeat', session_id=f'u{task}', env={**env, 'DIBS_BLOCK_BEAT_SECONDS': '0'})
                self.hook('checkpoint', session_id=f'u{task}', hook_event_name='Stop', env=env)
                self.assertNotIn('bound', self.state_json(f'u{task}'))


class DibsOutageTest(BindTestCase):
    """Contract 7: Dibs down means no crash, still unbound, and a later prompt binds."""

    def test_failing_cli_does_not_crash_or_bind_and_a_later_prompt_binds(self):
        out = self.hook('prompt', prompt='Fix the parser', env={'DIBS_CLI': self.failing_cli()})
        if out:
            self.assertIn('additionalContext', out['hookSpecificOutput'])
        self.assertNotIn('bound', self.state_json())
        self.assertEqual(self.dbs()['claims'], {})
        out = self.hook('prompt', prompt='Dibs is back')
        self.assert_bound_to(5)
        self.assertEqual(self.claimed_ids(), ['5'])
        ctx = self.context(out).lower()
        self.assertTrue('claimed' in ctx or 'bound' in ctx, ctx)

    def test_missing_cli_program_does_not_crash_or_bind_and_a_later_prompt_binds(self):
        self.hook('prompt', prompt='Fix the parser', env={'DIBS_CLI': '/nonexistent/dibs'})
        self.assertNotIn('bound', self.state_json())
        self.assertEqual(self.claimed_ids(), [])
        self.hook('prompt', prompt='Dibs is back')
        self.assert_bound_to(5)
        self.assertEqual(self.claimed_ids(), ['5'])

    def test_repeated_outage_prompts_keep_exiting_cleanly(self):
        env = {'DIBS_CLI': '/nonexistent/dibs'}
        for prompt in ('one', 'two', 'three'):
            self.hook('prompt', prompt=prompt, env=env)
        self.assertNotIn('bound', self.state_json())


class UnboundSessionTest(BindTestCase):
    """Contract 8: no or an invalid SESSIONEER_TASK leaves today's behaviour untouched."""

    INVALID = (None, '', 'abc', '0', '-3', '5x', ' ')

    def test_text_claim_still_works_and_nothing_is_bound(self):
        for index, value in enumerate(self.INVALID):
            with self.subTest(value=value):
                db = self.dbs(); db.update(log=[], claims={}); self.db.write_text(json.dumps(db))
                session = f'unbound-{index}'
                out = self.hook('prompt', session_id=session, prompt='work on dibs 5 please',
                                env={'SESSIONEER_TASK': value})
                self.assertIn('claimed 5', self.context(out))
                self.assertEqual(self.claimed_ids(), ['5'])
                self.assertIn('--agent=claude:tester:' + session, self.calls('claim')[0])
                self.assertNotIn('bound', self.state_json(session))

    def test_prompt_without_a_dibs_reference_claims_nothing(self):
        for index, value in enumerate(self.INVALID):
            with self.subTest(value=value):
                self.hook('prompt', session_id=f'plain-{index}', prompt='Fix the parser',
                          env={'SESSIONEER_TASK': value})
                self.assertNotIn('bound', self.state_json(f'plain-{index}'))
        self.assertEqual(self.calls('claim'), [])

    def test_guard_denies_an_undeclared_edit_as_before(self):
        for index, value in enumerate(self.INVALID):
            with self.subTest(value=value):
                session = f'guard-{index}'
                env = {'SESSIONEER_TASK': value}
                self.hook('prompt', session_id=session, prompt='Fix the parser', env=env)
                self.assert_denied(self.edit(session_id=session, env=env))

    def test_work_line_for_another_task_is_not_refused_when_unbound(self):
        env = {'SESSIONEER_TASK': None}
        self.hook('prompt', prompt='Fix the parser', env=env)
        out = self.declare('[work 7 | x | code]', env=env)
        self.assert_not_denied(out)
        self.assertNotIn('bound', self.text_of(out))
        self.assertNotIn('bound', self.state_json())


class DryRunTest(BindTestCase):
    """Contract 9: DIBS_BLOCK_DRY_RUN=1 makes no claim call."""

    def test_dry_run_prompt_makes_no_claim(self):
        self.hook('prompt', prompt='Fix the parser', env={'DIBS_BLOCK_DRY_RUN': '1'})
        self.assertEqual(self.calls('claim'), [])
        self.assertEqual(self.dbs()['claims'], {})

    def test_a_real_run_after_a_dry_run_still_binds(self):
        self.hook('prompt', prompt='Fix the parser', env={'DIBS_BLOCK_DRY_RUN': '1'})
        self.hook('prompt', prompt='for real now')
        self.assertEqual(self.claimed_ids(), ['5'])
        self.assert_bound_to(5)


if __name__ == '__main__':
    unittest.main()
