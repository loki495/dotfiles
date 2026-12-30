"""ai/hooks/stop-gate.sh: status line first, then the dibs block / [complete] lines, then a status-dependent claim check."""
import json
import os
from claude_agent_fixture import use_test_process_as_claude
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dibs_block_hook import STUB as DIBS_STUB  # noqa: E402

HOOK = Path(__file__).resolve().parents[1] / 'ai' / 'hooks' / 'stop-gate.sh'
BLOCK = Path(__file__).resolve().parents[1] / 'ai' / 'hooks' / 'dibs-block.py'
SAFE = 'Safe to archive this session.'
LEGACY_DONE = 'All planned work is done.'
SAME = 'Continue in this session: finishing the tests.'
OTHER = 'Continue in a different session: the infra half.'
ANDRES = 'Waiting on Andres: a decision.'
WORK = 'Waiting on other work: job 8.'


class StopGateTest(unittest.TestCase):
    def setUp(self):
        use_test_process_as_claude(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        (t / 'dibs-stub.py').write_text(DIBS_STUB)
        self.db = t / 'db.json'
        self.db.write_text(json.dumps({'log': [], 'claims': {}, 'issues': {
            '5': {'state': 'OPEN', 'body': 'Goal.', 'revision': 1}, '6': {'state': 'CLOSED', 'body': '', 'revision': 1}}}))
        self.repo = t / 'repo'
        self.repo.mkdir()
        git = ['git', '-C', str(self.repo), '-c', 'user.name=t', '-c', 'user.email=t@t']
        subprocess.run(git + ['init', '-q'], check=True)
        subprocess.run(git + ['commit', '-q', '--allow-empty', '-m', 'one'], check=True)
        self.sha = subprocess.run(git + ['rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
        # never the real Dibs: the dibs-block stop step run by the gate talks to this stub
        self.safe_env = {'DIBS_CLI': f'{sys.executable} {t / "dibs-stub.py"} {self.db}', 'DIBS_BLOCK_STATE_DIR': str(t / 'bstate'),
                         'DIBS_ATLAS_HINTS': str(t / 'hints.jsonl'), 'DIBS_ATLAS_SYNC': 'off', 'DIBS_AGENT_PID': str(os.getpid()),
                         'DIBS_SHOW_CMD': 'false', 'SESSIONEER_TASK': '',
                         'SESSIONEER_SELF': 'tester', 'STOP_GATE_FORMAT': 'log', 'SESSIONEER_SPAWNED_CMD': 'echo {"ok":false}'}

    def dbs(self):
        return json.loads(self.db.read_text())

    def calls(self, cmd):
        return [c for c in self.dbs()['log'] if c[0] == cmd]

    def run_hook(self, stub_body, session='sess-1', env=None, extra=None):
        extra = dict(extra or {})
        msg = extra.get('last_assistant_message')
        if isinstance(msg, str) and 'This session:' not in msg:
            msg = msg.replace('## Status\n', '## Status\nThis session: nothing left\n')
            if msg.startswith('Format: plain') and SAFE in msg:
                msg = msg.replace(SAFE, 'This session: nothing left\n' + SAFE)
            extra['last_assistant_message'] = msg
        stub = Path(self.tmp.name) / 'claims'
        stub.write_text('#!/usr/bin/env bash\n' + stub_body + '\n')
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
        return subprocess.run([str(HOOK)], input=json.dumps({'session_id': session, 'hook_event_name': 'Stop',
                                                              'cwd': str(self.repo), **(extra or {})}),
                              capture_output=True, text=True,
                              env={**os.environ, **self.safe_env, 'DIBS_CLAIMS_CMD': str(stub),
                                   'STOP_GATE_STATE_DIR': str(Path(self.tmp.name) / 'state'), **(env or {})})

    def claim_five_via_block(self):
        p = subprocess.run([sys.executable, str(BLOCK), 'stop'], text=True, capture_output=True, env={**os.environ, **self.safe_env},
                           input=json.dumps({'session_id': 'sess-1', 'cwd': str(self.repo),
                                             'last_assistant_message': '```dibs\nclaim 5\n```'}))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('5', self.dbs()['claims'])

    def dibs_claims_stub(self):
        """A claims answer read from the same fake Dibs the block step writes to."""
        return f'{sys.executable} {Path(self.tmp.name) / "dibs-stub.py"} {self.db} todo:agent:claims "$@"'

    def test_blocks_a_final_message_without_the_status_line_once_per_turn(self):
        out = json.loads(self.run_hook('echo "[]"', extra={'last_assistant_message': 'Done.'}).stdout)
        self.assertEqual(out['decision'], 'block')
        self.assertIn('Rule 1226', out['reason'])
        self.assertNotIn('only the missing status line', out['reason'])
        self.assertIn('complete reply', out['reason'])
        self.assertIn('## Status', out['reason'])
        self.assertIn('ask it with AskUserQuestion first', out['reason'])
        self.assertIn('handed this session', out['reason'])
        again = self.run_hook('echo "[]"', extra={'last_assistant_message': 'Done.', 'stop_hook_active': True})
        self.assertEqual(again.stdout.strip(), '')

    def test_allows_each_status_line(self):
        for line in ('Safe to archive this session.', 'Continue in this session: x.',
                     'Continue in a different session: y.', 'Waiting on Andres: a decision.', 'Waiting on Andres to run: x.',
                     'Waiting on Andres to review: x.', 'Waiting on Andres to decide: x.', 'Waiting on other work: job 8.'):
            proc = self.run_hook('echo "[]"', extra={'last_assistant_message': 'Report.\n' + line})
            self.assertEqual(proc.stdout.strip(), '', line)

    def status_run(self, msg, **extra):
        return self.run_hook('echo "[]"', extra={'last_assistant_message': msg, **extra})

    def test_phrase_in_last_three_nonempty_lines_passes_ignoring_trailing_blanks(self):
        ph = 'Waiting on Andres: a decision.'
        for msg in (ph, f'a\nb\n{ph}\n\n\n', f'a\n{ph}\nx\n\ny\n', f'a\n{ph}\nx\ny'):
            self.assertEqual(self.status_run(msg).stdout.strip(), '', repr(msg))

    def test_phrase_earlier_than_the_last_three_nonempty_lines_blocks_with_1226(self):
        ph = SAFE
        for msg in (f'{ph}\nb\nc\nd', f'{ph}\n\nb\n\nc\nd\n\n', f'I said "{ph}" earlier.\nb\nc\nd'):
            out = json.loads(self.status_run(msg).stdout)
            self.assertEqual(out['decision'], 'block', repr(msg))
            self.assertIn('1226', out['reason'])

    def test_misplaced_phrase_is_not_blocked_when_stop_hook_active(self):
        proc = self.status_run(f'{SAFE}\nb\nc\nd', stop_hook_active=True)
        self.assertEqual(proc.stdout.strip(), '')

    def test_absent_message_is_not_blocked(self):
        self.assertEqual(self.run_hook('echo "[]"').stdout.strip(), '')

    HELD = 'echo \'[{"issueId":7,"agentName":"claude:a:sess-1","paths":[]}]\''

    def test_allows_when_no_claim_is_held(self):
        proc = self.run_hook('echo "[]"')
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, ''))

    # --- strict order: status line, then dibs block / [complete], then the claim check ---

    def test_missing_status_gives_one_block_listing_every_problem_and_asking_for_the_full_reply(self):
        msg = f'Done.\n\n```dibs\nclaim 5\n```\n{'[complete 5 | sha=abc1234 | notes]'}'
        proc = self.run_hook(self.HELD, extra={'last_assistant_message': msg})
        self.assertEqual(proc.stdout.count('"decision"'), 1, proc.stdout)
        out = json.loads(proc.stdout)
        self.assertEqual(out['decision'], 'block')
        self.assertIn('Rule 1226', out['reason'])
        self.assertIn('task 7', out['reason'])
        self.assertIn('[complete', out['reason'])
        self.assertIn('dibs', out['reason'])
        self.assertIn('complete reply', out['reason'])
        self.assertIn('## Status', out['reason'])
        self.assertNotIn('only the missing status line', out['reason'])

    def test_missing_status_blocks_together_with_a_claim_held(self):
        proc = self.run_hook(self.HELD, extra={'last_assistant_message': 'Done.'})
        self.assertEqual(proc.stdout.count('"decision"'), 1, proc.stdout)
        out = json.loads(proc.stdout)
        self.assertIn('Rule 1226', out['reason'])
        self.assertIn('task 7', out['reason'])
        self.assertIn('complete reply', out['reason'])

    def test_with_status_present_the_dibs_block_is_applied_first(self):
        msg = f'Done.\n```dibs\nclaim 5\nnote 5: x\n```\n{SAFE}'
        self.run_hook('echo "[]"', extra={'last_assistant_message': msg})
        self.assertEqual(len(self.calls('claim')), 1)
        self.assertEqual(len(self.calls('comment')), 1)

    def test_complete_line_in_the_message_is_applied_by_the_gate(self):
        self.claim_five_via_block()
        msg = f'Report.\n[complete 5 | sha={self.sha[:9]} tests="none: no code" docs="none: no docs" | Fixed it]\n{SAFE}'
        proc = self.run_hook(self.dibs_claims_stub(), extra={'last_assistant_message': msg})
        out = json.loads(proc.stdout)
        self.assertNotIn('decision', out)
        self.assertIn('done 5: completed', out['systemMessage'])
        self.assertEqual(self.dbs()['issues']['5']['state'], 'CLOSED')

    def test_complete_line_refusal_blocks_once_and_not_when_stop_hook_active(self):
        self.claim_five_via_block()
        msg = f'Report.\n[complete 5 | sha=deadbeef1 | Fixed it]\n{SAFE}'
        out = json.loads(self.run_hook(self.dibs_claims_stub(), extra={'last_assistant_message': msg}).stdout)
        self.assertEqual(out['decision'], 'block')
        self.assertIn('does not exist', out['reason'])
        again = self.run_hook(self.dibs_claims_stub(), extra={'last_assistant_message': msg, 'stop_hook_active': True})
        self.assertNotIn('decision', json.loads(again.stdout) if again.stdout.strip() else {})

    def test_dibs_block_refusal_blocks_once(self):
        msg = f'Report.\n```dibs\nnote 5: not mine\n```\n{SAFE}'
        out = json.loads(self.run_hook('echo "[]"', extra={'last_assistant_message': msg}).stdout)
        self.assertEqual(out['decision'], 'block')
        self.assertIn('not claimed by this session', out['reason'])

    def test_status_cases_with_no_claim_all_allow(self):
        for line in (SAFE, SAME, OTHER, ANDRES, WORK):
            with self.subTest(line=line):
                self.assertEqual(self.status_run(f'Report.\n{line}').stdout.strip(), '')

    def held_run(self, line, **extra):
        return self.run_hook('case "$*" in *"--held-by=sess-1"*) echo \'[{"issueId":7}]\';; *) echo "[]";; esac',
                             extra={'last_assistant_message': f'Report.\n{line}', **extra})

    def test_continue_in_this_session_and_waiting_keep_the_claim_without_blocking(self):
        for line in (SAME, ANDRES, WORK):
            with self.subTest(line=line):
                proc = self.held_run(line)
                self.assertEqual(proc.returncode, 0)
                self.assertNotIn('decision', json.loads(proc.stdout) if proc.stdout.strip() else {})

    def test_those_statuses_renew_the_lease_of_claims_made_through_the_block(self):
        self.claim_five_via_block()
        before = len(self.calls('heartbeat'))
        for line in (SAME, ANDRES, WORK):
            proc = self.run_hook(self.dibs_claims_stub(), extra={'last_assistant_message': f'Report.\n{line}'})
            self.assertNotIn('decision', json.loads(proc.stdout) if proc.stdout.strip() else {})
        self.assertEqual(len(self.calls('heartbeat')) - before, 3)
        self.assertIn('5', self.dbs()['claims'])

    def test_successful_note_with_continue_renews_the_held_claim(self):
        self.claim_five_via_block()
        before = len(self.calls('heartbeat'))
        msg = f'```dibs\nnote 5: still working\n```\n{SAME}'
        proc = self.run_hook(self.dibs_claims_stub(), extra={'last_assistant_message': msg})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn('decision', json.loads(proc.stdout) if proc.stdout.strip() else {})
        self.assertEqual(len(self.calls('comment')), 1)
        self.assertIn('5', self.dbs()['claims'])
        self.assertEqual(len(self.calls('heartbeat')) - before, 1)

    def test_safe_with_a_claim_open_blocks_asking_for_complete_or_release(self):
        for line in (SAFE,):
            with self.subTest(line=line):
                out = json.loads(self.held_run(line).stdout)
                self.assertEqual(out['decision'], 'block')
                self.assertIn('task 7', out['reason'])
                self.assertIn('[complete', out['reason'])
                self.assertIn('todo_release', out['reason'])

    def test_different_session_with_a_claim_open_blocks_asking_for_a_handoff_and_release(self):
        out = json.loads(self.held_run(OTHER).stdout)
        self.assertEqual(out['decision'], 'block')
        self.assertIn('task 7', out['reason'])
        self.assertIn('handoff', out['reason'])
        self.assertIn('session-handoff', out['reason'])
        self.assertIn('todo_release', out['reason'])

    def test_different_session_asks_for_a_handoff_comment_on_the_main_claimed_task(self):
        reason = json.loads(self.held_run(OTHER).stdout)['reason']
        for part in ('task 7', 'comment', 'main', 'label', 'handoff', 'session-handoff', 'Andres', ' id', 'todo_release'):
            self.assertIn(part, reason)
        self.assertLess(reason.index('comment'), reason.index('todo_release'))
        self.assertNotIn('temporary', reason.lower())

    def spawned_run(self, line, sessions, claims='echo "[]"', **extra):
        reply = Path(self.tmp.name) / 'spawned.json'
        reply.write_text(json.dumps({'ok': True, 'sessions': sessions}))
        return self.run_hook(claims, env={'SESSIONEER_SPAWNED_CMD': f'cat {reply}'},
                             extra={'last_assistant_message': f'R.\n{line}', **extra})

    def test_completion_status_with_an_idle_spawn_blocks_naming_it(self):
        for line in (SAFE,):
            with self.subTest(line=line):
                out = json.loads(self.spawned_run(line, [{'name': 'kid', 'status': 'idle'}]).stdout)
                self.assertEqual(out['decision'], 'block')
                self.assertIn('kid', out['reason'])
                self.assertIn('--reap', out['reason'])

    def test_working_blocked_and_archived_spawns_do_not_block(self):
        kids = [{'name': 'w', 'status': 'working'}, {'name': 'b', 'status': 'blocked'},
                {'name': 'a', 'status': 'idle', 'archived': True}]
        self.assertEqual(self.spawned_run(SAFE, kids).stdout.strip(), '')

    def test_non_completion_statuses_ignore_idle_spawns(self):
        for line in (SAME, OTHER, ANDRES, WORK):
            with self.subTest(line=line):
                self.assertEqual(self.spawned_run(line, [{'name': 'kid', 'status': 'idle'}]).stdout.strip(), '')

    def test_claim_and_idle_spawn_give_one_combined_message(self):
        out = json.loads(self.spawned_run(SAFE, [{'name': 'kid', 'status': 'idle'}], claims='echo \'[{"issueId": 7}]\'').stdout)
        self.assertEqual(out['decision'], 'block')
        for word in ('task 7', 'kid', '[complete', '--reap'):
            self.assertIn(word, out['reason'])

    def test_refused_spawn_lookup_does_not_block(self):
        self.assertEqual(self.run_hook('echo "[]"', extra={'last_assistant_message': f'R.\n{SAFE}'}).stdout.strip(), '')

    def test_stop_hook_active_with_an_idle_spawn_allows_with_a_warning(self):
        out = json.loads(self.spawned_run(SAFE, [{'name': 'kid', 'status': 'idle'}], stop_hook_active=True).stdout)
        self.assertNotIn('decision', out)
        self.assertIn('kid', out['systemMessage'])

    def test_claim_check_passes_the_session_id(self):
        args = Path(self.tmp.name) / 'args'
        proc = self.run_hook(f'echo "$@" > {args}; echo "[]"', extra={'last_assistant_message': f'R.\n{SAFE}'})
        self.assertEqual(proc.returncode, 0)
        self.assertIn('--held-by=sess-1', args.read_text())

    def test_stop_hook_active_with_the_claim_still_open_allows_with_a_warning(self):
        for line in (SAFE, OTHER):
            with self.subTest(line=line):
                out = json.loads(self.held_run(line, stop_hook_active=True).stdout)
                self.assertNotIn('decision', out)
                self.assertTrue(out['systemMessage'])

    def test_it_blocks_every_turn_there_is_no_cap(self):
        for _ in range(4):
            self.assertEqual(json.loads(self.held_run(SAFE).stdout)['decision'], 'block')

    def test_the_old_cap_setting_has_no_effect(self):
        capped = self.run_hook(self.HELD, env={'STOP_GATE_CAP': '0'}, extra={'last_assistant_message': f'R.\n{SAFE}'})
        self.assertEqual(json.loads(capped.stdout)['decision'], 'block')
        self.assertNotIn('cap (', capped.stdout)

    def test_the_last_status_phrase_in_the_last_three_lines_decides(self):
        out = self.held_run(f'{SAFE}\n{SAME}')
        self.assertNotIn('decision', json.loads(out.stdout) if out.stdout.strip() else {})
        out = json.loads(self.held_run(f'{SAME}\n{SAFE}').stdout)
        self.assertEqual(out['decision'], 'block')
        out = json.loads(self.held_run(f'{ANDRES}\n{OTHER}').stdout)
        self.assertEqual(out['decision'], 'block')
        self.assertIn('handoff', out['reason'])

    def test_a_stale_counter_file_from_the_old_gate_is_ignored(self):
        state = Path(self.tmp.name) / 'state'
        state.mkdir()
        (state / 'sess-1').write_text('9')
        self.assertEqual(json.loads(self.held_run(SAFE).stdout)['decision'], 'block')

    def test_override_skips_the_gate(self):
        proc = self.run_hook(self.HELD, env={'DIBS_STOP_GATE': 'off'})
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, ''))

    def test_override_skips_the_status_and_claim_checks_but_still_applies_the_block(self):
        msg = 'Done.\n```dibs\nclaim 5\n```'
        proc = self.run_hook(self.HELD, env={'DIBS_STOP_GATE': 'off'}, extra={'last_assistant_message': msg})
        self.assertNotIn('decision', json.loads(proc.stdout) if proc.stdout.strip() else {})
        self.assertEqual(len(self.calls('claim')), 1)

    def test_allows_with_a_warning_when_dibs_is_unreachable(self):
        proc = self.run_hook('exit 1')
        self.assertEqual(proc.returncode, 0)
        out = json.loads(proc.stdout)
        self.assertNotIn('decision', out)
        self.assertIn('skipped', out['systemMessage'])

    def test_unreachable_dibs_with_a_closing_status_allows_with_a_warning(self):
        proc = self.run_hook('exit 1', extra={'last_assistant_message': f'R.\n{SAFE}'})
        self.assertEqual(proc.returncode, 0)
        out = json.loads(proc.stdout)
        self.assertNotIn('decision', out)
        self.assertIn('skipped', out['systemMessage'])

    def test_allows_with_a_warning_on_an_unreadable_answer(self):
        out = json.loads(self.run_hook('echo "not json"').stdout)
        self.assertNotIn('decision', out)
        self.assertIn('skipped', out['systemMessage'])


def prompt(text='go', **extra):
    return {'type': 'user', 'message': {'content': text}, **extra}


def use(name, ident='t1', **args):
    return {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': ident, 'name': name, 'input': args}]}}


def result(ident='t1', content='ok', error=False):
    return {'type': 'user', 'message': {'content': [
        {'type': 'tool_result', 'tool_use_id': ident, 'content': content, 'is_error': error}]}}


def bash(command, **outcome):
    return [use('Bash', command=command), result(**outcome)]


ASKED = [use('AskUserQuestion', 'q1'), result('q1')]


class LaunchOfferTest(unittest.TestCase):
    """"Continue in a different session" needs a question this turn or a launch in this session."""

    setUp = StopGateTest.setUp
    run_hook = StopGateTest.run_hook

    def stop(self, entries, status=OTHER, claims='echo "[]"', env=None, **extra):
        path = Path(self.tmp.name) / 'transcript.jsonl'
        path.write_text(''.join(json.dumps(e, separators=(',', ':')) + '\n' for e in entries))
        proc = self.run_hook(claims, env={'DIBS_LESSON_PROMPT': 'off', **(env or {})},
                             extra={'last_assistant_message': 'Report.\n' + status, 'transcript_path': str(path), **extra})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout) if proc.stdout.strip() else {}

    def assert_blocked(self, entries, msg=None):
        out = self.stop(entries)
        self.assertEqual(out.get('decision'), 'block', msg)
        for part in ('AskUserQuestion', 'launch now', 'sessioneer --rotate'):
            self.assertIn(part, out['reason'])

    def test_blocks_a_plain_text_proposal(self):
        self.assert_blocked([prompt(), *bash('git status')])

    def test_allows_after_a_question_in_this_turn(self):
        self.assertEqual(self.stop([prompt(), *ASKED]), {})

    def test_hook_feedback_and_task_notifications_do_not_end_the_turn(self):
        noise = [prompt('Stop hook feedback: x', isMeta=True), prompt('<task-notification>', origin={'kind': 'task-notification'})]
        self.assertEqual(self.stop([prompt(), *ASKED, *noise]), {})

    def test_a_question_from_an_earlier_turn_or_a_subagent_does_not_count(self):
        self.assert_blocked([prompt(), *ASKED, prompt('next')])
        self.assert_blocked([prompt(), {**use('AskUserQuestion'), 'isSidechain': True}])

    def test_allows_after_a_launch_anywhere_in_the_session(self):
        for command in ('sessioneer --rotate --handoff 12', 'cd /x && sessioneer --rotate --plan 3 --tag "a,b"',
                        'sessioneer --workdir /x --set-name "[worker] y" "do; the thing"',
                        'X=1 timeout 60 sessioneer \\\n  --rotate --prompt "$(cat /x)"', 'sessioneer --usage\nsessioneer --rotate --plan 3',
                        "cat > f <<'EOF'\nit's the brief\nEOF\nsessioneer --workdir /x - < f",
                        'for s in 1 2; do sessioneer --workdir /x "go $s"; done',
                        'sessioneer --rotate --prompt "$(cat <<EOF\nit\'s \"quoted\"\nEOF\n)"'):
            with self.subTest(command=command):
                self.assertEqual(self.stop([prompt(), *bash(command), prompt('next')]), {})

    def test_allows_after_an_auto_continued_receiver(self):
        command = 'sessioneer --next --plan 3 --post --no-gates'
        self.assertEqual(self.stop([prompt(), *bash(command, content='auto-continued: kid')]), {})
        self.assert_blocked([prompt(), *bash(command, content='offer posted')])

    def test_things_that_are_not_a_launch_still_block(self):
        for command in ('sessioneer --rotate --plan 3 --dry-run', 'grep -n "sessioneer --rotate" README.md',
                        'sessioneer --send peer "run --rotate"', 'sessioneer --offer --plan 3', 'echo sessioneer --rotate',
                        "cat > job <<'EOF'\nsessioneer --workdir /x go\nEOF"):
            with self.subTest(command=command):
                self.assert_blocked([prompt(), *bash(command)])

    def test_a_failed_or_unanswered_launch_blocks(self):
        self.assert_blocked([prompt(), *bash('sessioneer --rotate --plan 3', error=True)])
        self.assert_blocked([prompt(), use('Bash', command='sessioneer --rotate --plan 3')])

    def test_unreadable_transcript_allows(self):
        extra = {'last_assistant_message': OTHER}
        for path in (self.tmp.name, str(Path(self.tmp.name) / 'absent'), None):
            with self.subTest(path=path):
                proc = self.run_hook('echo "[]"', env={'DIBS_LESSON_PROMPT': 'off'},
                                     extra={**extra, **({'transcript_path': path} if path else {})})
                self.assertEqual((proc.returncode, proc.stdout.strip()), (0, ''))
        junk = Path(self.tmp.name) / 'junk'
        junk.write_bytes(b'\xff not json\n[1]\n')
        proc = self.run_hook('echo "[]"', env={'DIBS_LESSON_PROMPT': 'off'}, extra={**extra, 'transcript_path': str(junk)})
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, ''))

    def test_stop_hook_active_does_not_block_again(self):
        self.assertEqual(self.stop([prompt()], stop_hook_active=True), {})

    def test_other_statuses_need_no_offer(self):
        for status in (SAFE, SAME, WORK):
            self.assertEqual(self.stop([prompt()], status=status), {}, status)
        self.assertEqual(self.stop([prompt(), *ASKED], status=ANDRES), {})

    def test_gate_off_needs_no_offer(self):
        self.assertEqual(self.stop([prompt()], env={'DIBS_STOP_GATE': 'off'}), {})

    def test_joins_the_claim_and_lesson_messages(self):
        out = self.stop([prompt(), use('Edit')], claims='echo \'[{"issueId":7}]\'', env={'DIBS_LESSON_PROMPT': ''})
        for part in ('task 7', 'handoff', 'AskUserQuestion whether to launch', 'Lesson check'):
            self.assertIn(part, out['reason'])
        out = self.stop([prompt(), use('Edit')], env={'DIBS_LESSON_PROMPT': ''}, session_id='sess-2')
        for part in ('AskUserQuestion whether to launch', 'Lesson check'):
            self.assertIn(part, out['reason'])

    def test_unreachable_dibs_still_asks_for_the_offer(self):
        out = self.stop([prompt()], claims='exit 1')
        self.assertEqual(out['decision'], 'block')
        self.assertIn('skipped', out['systemMessage'])


class LessonPromptTest(unittest.TestCase):
    """The once-per-session lesson check on a completion status."""

    setUp = StopGateTest.setUp
    run_hook = StopGateTest.run_hook
    WORKED = '{"type":"assistant","message":{"content":[{"type":"tool_use","id":"t1","name":"Edit","input":{}}]}}'
    HELD = 'echo \'[{"issueId":5}]\''

    def stop(self, status=SAFE, transcript=WORKED, claims='echo "[]"', env=None, **extra):
        path = Path(self.tmp.name) / 'transcript.jsonl'
        if transcript is not None:
            path.write_text(transcript + '\n')
        proc = self.run_hook(claims, env=env, extra={'last_assistant_message': 'Report.\n' + status,
                                                     'transcript_path': str(path), **extra})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout) if proc.stdout.strip() else {}

    def test_asks_once_per_session_on_a_completion_status(self):
        out = self.stop()
        self.assertEqual(out['decision'], 'block')
        for part in ('Lesson check', 'todo_search', 'labels lesson, draft', 'trigger <key>', 'status line'):
            self.assertIn(part, out['reason'])
        self.assertEqual(self.stop(), {})
        self.assertEqual(self.stop(SAFE), {})
        self.assertEqual(self.stop(session_id='sess-2')['decision'], 'block')

    def test_each_completion_status_asks_even_on_a_repeated_stop(self):
        for n, status in enumerate((SAFE, OTHER)):
            out = self.stop(status, stop_hook_active=True, session_id=f's{n}')
            self.assertIn('Lesson check', out.get('reason', ''), status)

    def test_waiting_statuses_do_not_ask_or_use_up_the_question(self):
        asked = self.WORKED + '\n' + json.dumps(use('AskUserQuestion', 'q1'))
        for status in (SAME, WORK):
            self.assertEqual(self.stop(status), {}, status)
        self.assertEqual(self.stop(ANDRES, transcript=asked), {})
        self.assertEqual(self.stop()['decision'], 'block')

    def test_work_signals(self):
        signals = ['"name":"Write"', '"name":"MultiEdit"', '"name":"NotebookEdit"', '"name":"mcp__dibs__todo_claim"',
                   '"name":"mcp__dibs__todo_complete"', '"is_error":true']
        for n, signal in enumerate(signals):
            self.assertIn('decision', self.stop(transcript='{%s}' % signal, session_id=f'sig{n}'), signal)

    def test_a_session_without_work_is_not_asked(self):
        quiet = ('{"name":"Read"}', '{"name":"mcp__dibs__todo_show","is_error":false}',
                 json.dumps({'text': 'the transcript says "name":"Edit" and "is_error":true'}))
        for transcript in quiet:
            self.assertEqual(self.stop(transcript=transcript), {}, transcript)

    def test_missing_transcript_is_not_asked(self):
        self.assertEqual(self.stop(transcript=None), {})
        proc = self.run_hook('echo "[]"', extra={'last_assistant_message': SAFE})
        self.assertEqual(proc.stdout.strip(), '')

    def test_switched_off(self):
        self.assertEqual(self.stop(env={'DIBS_LESSON_PROMPT': 'off'}), {})
        self.assertEqual(self.stop(env={'DIBS_STOP_GATE': 'off'}), {})

    def test_unwritable_state_dir_never_blocks(self):
        blocker = Path(self.tmp.name) / 'file'
        blocker.write_text('')
        self.assertEqual(self.stop(env={'STOP_GATE_STATE_DIR': str(blocker / 'state')}), {})

    def test_joins_the_claim_problem_in_one_message(self):
        out = self.stop(claims=self.HELD)
        self.assertIn('holds task 5', out['reason'])
        self.assertIn('Lesson check', out['reason'])
        again = self.stop(claims=self.HELD)
        self.assertIn('holds task 5', again['reason'])
        self.assertNotIn('Lesson check', again['reason'])

    def test_unreachable_dibs_does_not_ask(self):
        self.assertNotIn('decision', self.stop(claims='exit 1'))


class PlainQuestionTest(unittest.TestCase):
    """A reply that waits on Andres or ends in a question needs an AskUserQuestion call in the same turn (rule 930)."""

    setUp = StopGateTest.setUp
    run_hook = StopGateTest.run_hook
    stop = LaunchOfferTest.stop

    def blocked(self, entries, message, **extra):
        out = self.stop(entries, status=message, **extra)
        return out.get('decision') == 'block' and 'AskUserQuestion' in out['reason'] and 'Rule 930' in out['reason']

    def test_blocks_waiting_on_andres_without_a_question(self):
        self.assertTrue(self.blocked([prompt(), *bash('git status')], ANDRES))

    def test_waiting_to_decide_needs_a_question_and_run_or_review_does_not(self):
        turn = [prompt(), *bash('git status')]
        self.assertTrue(self.blocked(turn, 'Waiting on Andres to decide: the name.'))
        self.assertFalse(self.blocked([prompt(), *ASKED], 'Waiting on Andres to decide: the name.'))
        for status in ('Waiting on Andres to run: the migration.', 'Waiting on Andres to review: the diff.'):
            self.assertNotIn('decision', self.stop(turn, status=status), status)

    def test_a_module_in_the_session_directory_is_never_imported(self):
        planted = Path(self.tmp.name) / 'planted'
        planted.mkdir()
        ran = Path(self.tmp.name) / 'ran'
        for name in ('re', 'json'):
            (planted / f'{name}.py').write_text(f'open({str(ran)!r}, "w").close()\n')
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(planted)
        out = self.structured_stop(f'## Result\nApply it?\n\n## Status\n{SAFE}')
        self.assertFalse(ran.exists(), 'the gate ran code from the directory it was started in')
        self.assertIn('AskUserQuestion', out.get('reason', ''))

    def test_headless_as_a_reason_not_to_ask_blocks_once_and_names_the_way_out(self):
        msg = f'## Result\nThis session is headless, so I could not ask.\n\n## Status\n{SAFE}'
        out = self.structured_stop(msg)
        self.assertEqual(out.get('decision'), 'block')
        self.assertIn('not a reason to skip asking', out['reason'])
        self.assertNotIn('decision', self.structured_stop(msg, asked=True))

    def test_blocks_a_closing_question_even_with_another_status(self):
        for status in (SAFE, SAME):
            self.assertTrue(self.blocked([prompt(), *bash('git status')], 'Should I apply the fixes?\n\n' + status), status)

    def test_blocks_a_question_wrapped_in_markdown(self):
        self.assertTrue(self.blocked([prompt(), *bash('git status')], '**Apply the fixes?**\n' + SAME))

    def test_allows_after_a_question_in_this_turn(self):
        for message in (ANDRES, 'Apply the fixes?\n' + SAME):
            self.assertFalse(self.blocked([prompt(), *ASKED], message), message)

    def test_a_question_asked_in_an_earlier_turn_does_not_count(self):
        self.assertTrue(self.blocked([prompt(), *ASKED, prompt(), *bash('git status')], ANDRES))

    def test_blocks_only_once_per_turn(self):
        self.assertFalse(self.blocked([prompt(), *bash('git status')], ANDRES, stop_hook_active=True))

    def test_statements_and_inner_question_marks_are_not_questions(self):
        for message in ('Done. The tests pass.\n' + SAME, 'Why is it slow? Because of the cache.\n' + SAME,
                        'Found "what?" in the log.\n' + SAME):
            self.assertFalse(self.blocked([prompt(), *bash('git status')], message), message)

    def structured_stop(self, message, asked=False):
        path = Path(self.tmp.name) / 'question-transcript.jsonl'
        entries = [prompt(), *(ASKED if asked else bash('git status'))]
        path.write_text(''.join(json.dumps(entry) + '\n' for entry in entries))
        proc = self.run_hook('echo "[]"', env={'STOP_GATE_FORMAT': 'block', 'DIBS_LESSON_PROMPT': 'off'},
                             extra={'last_assistant_message': message, 'transcript_path': str(path)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout) if proc.stdout.strip() else {}

    def test_inventory_like_result_questions_need_a_question_tool_call(self):
        for body in ('Plan 20: should I proceed?', 'Now: should I proceed?',
                     'This session: should I proceed?', 'Should I proceed?'):
            with self.subTest(body=body):
                msg = (f'## Result\n{body}\n\n## Status\nNow: waiting\n'
                       f'This session: nothing left\n{SAFE}')
                out = self.structured_stop(msg)
                self.assertEqual(out.get('decision'), 'block')
                self.assertIn('rule 930', out['reason'].lower())
                self.assertIn('AskUserQuestion', out['reason'])
                self.assertNotIn('decision', self.structured_stop(msg, asked=True))

    def test_trailing_inventory_is_not_a_result_question(self):
        msg = (f'## Result\nFinished.\n\n## Status\nNow: checking why?\n'
               f'This session: review (owner: Who?)\n{SAFE}')
        self.assertNotIn('decision', self.structured_stop(msg))

    def test_plain_bypass_does_not_ignore_inventory_like_body_questions(self):
        for body in ('Plan 20: should I proceed?', 'Now: should I proceed?',
                     'This session: should I proceed?', 'Should I proceed?'):
            with self.subTest(body=body):
                msg = f'Format: plain (short)\n{body}\nThis session: nothing left\n{SAFE}'
                out = self.structured_stop(msg, asked=True)
                self.assertEqual(out.get('decision'), 'block')
                self.assertIn('question', out['reason'].lower())

    def test_missing_or_unreadable_transcript_allows(self):
        proc = self.run_hook('echo "[]"', env={'DIBS_LESSON_PROMPT': 'off'}, extra={'last_assistant_message': ANDRES})
        self.assertEqual(proc.stdout.strip(), '')
        proc = self.run_hook('echo "[]"', env={'DIBS_LESSON_PROMPT': 'off'},
                             extra={'last_assistant_message': ANDRES, 'transcript_path': '/nonexistent/x.jsonl'})
        self.assertEqual(proc.stdout.strip(), '')


OK_FULL = f'## Result\nDone.\n\n## Status\n{SAFE}'
BAD_HEADING = f'## Result\nDone.\n\n## Summary\nExtra.\n\n## Status\n{SAFE}'
HELD7 = 'echo \'[{"issueId":7}]\''


class CombinedFormatTest(unittest.TestCase):
    """Structure check (STOP_GATE_FORMAT block|log|off) and the combined one-pass block with the full-reply instruction.

    Intent: every problem the gate finds is listed in ONE block, and the retry asks for the complete reply in the
    section format, never only the missing piece. Block is the default; log never blocks on structure alone; off ignores it.
    """

    setUp = StopGateTest.setUp
    run_hook = StopGateTest.run_hook
    dibs_claims_stub = StopGateTest.dibs_claims_stub

    def stop(self, msg, claims='echo "[]"', mode='block', entries=None, env=None, **extra):
        path = Path(self.tmp.name) / 'transcript.jsonl'
        path.write_text(''.join(json.dumps(e, separators=(',', ':')) + '\n' for e in (entries or [prompt()])))
        proc = self.run_hook(claims, env={'STOP_GATE_FORMAT': mode, 'DIBS_LESSON_PROMPT': 'off', **(env or {})},
                             extra={'last_assistant_message': msg, 'transcript_path': str(path), **extra})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLessEqual(proc.stdout.count('"decision"'), 1, proc.stdout)
        return json.loads(proc.stdout) if proc.stdout.strip() else {}

    def assert_full_reply_instruction(self, reason):
        for word in ('complete reply', '## Status'):
            self.assertIn(word, reason)
        self.assertNotIn('only the missing status line', reason)

    def assert_claim_line_conditional(self, reason):
        line = next(l for l in reason.splitlines() if 'task 7' in l)
        self.assertIn('Safe to archive', line)
        self.assertNotIn('All planned work is done', line)
        self.assertNotIn('repeating any dibs block', reason)
        self.assertIn('verbatim', reason)

    def bypass_log(self):
        path = Path(self.tmp.name) / 'state' / 'format-bypass.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    # --- modes ---

    def test_block_mode_blocks_a_structure_problem_with_the_full_reply_instruction(self):
        out = self.stop(BAD_HEADING)
        self.assertEqual(out['decision'], 'block')
        self.assertIn('unknown heading', out['reason'].lower())
        self.assert_full_reply_instruction(out['reason'])

    def test_block_mode_allows_the_full_and_light_forms(self):
        full = f'## Result\nDone.\n\n## Unverified\nNot run live.\n\n## Links\n[a](/x)\n\n## Status\n{SAFE}'
        for msg in (OK_FULL, full):
            self.assertEqual(self.stop(msg), {})

    def test_log_mode_never_blocks_on_structure_alone(self):
        for msg in (BAD_HEADING, f'Done, no sections.\n{SAFE}', f'## Status\n{SAFE}\n\n## Links\n[a](/x)'):
            self.assertEqual(self.stop(msg, mode='log'), {}, msg)

    def test_default_mode_is_block(self):
        self.assertEqual(self.stop(BAD_HEADING, mode='').get('decision'), 'block')

    def test_off_mode_ignores_structure(self):
        self.assertEqual(self.stop(BAD_HEADING, mode='off'), {})

    def test_gate_off_skips_everything_even_in_block_mode(self):
        self.assertEqual(self.stop(BAD_HEADING, claims=HELD7, env={'DIBS_STOP_GATE': 'off'}), {})

    def test_untracked_session_is_never_blocked_on_structure(self):
        self.assertEqual(self.stop(BAD_HEADING, env={'SESSIONEER_SELF': ''}), {})

    def test_stop_hook_active_limits_to_one_retry(self):
        out = self.stop(BAD_HEADING, stop_hook_active=True)
        self.assertNotIn('decision', out)
        self.assertIn('unknown heading', out['systemMessage'].lower())

    def test_decisions_section_blocks_without_a_question_and_allows_with_one(self):
        for mode in ('block', 'log'):
            for status in (ANDRES, SAME, SAFE):
                with self.subTest(mode=mode, status=status):
                    msg = f'## Result\nDone.\n\n## Decisions for Andres\nPick A.\n\n## Status\n{status}'
                    out = self.stop(msg, mode=mode)
                    self.assertEqual(out.get('decision'), 'block')
                    self.assertIn('AskUserQuestion', out['reason'])
                    self.assertEqual(self.stop(msg, mode=mode, entries=[prompt(), *ASKED]), {})

    # --- one block for several problems ---

    def test_missing_status_and_held_claims_give_exactly_one_block_listing_both(self):
        for mode in ('log', 'block'):
            with self.subTest(mode=mode):
                out = self.stop('## Result\nDone.', claims=HELD7, mode=mode)
                self.assertEqual(out['decision'], 'block')
                self.assertIn('1226', out['reason'])
                self.assertIn('task 7', out['reason'])
                self.assert_full_reply_instruction(out['reason'])
                self.assert_claim_line_conditional(out['reason'])

    def test_missing_status_asks_for_the_dibs_block_and_complete_lines_in_the_full_reply(self):
        msg = f'Done.\n```dibs\nclaim 5\n```\n[complete 5 | sha=abc1234 | notes]'
        out = self.stop(msg)
        self.assertEqual(out['decision'], 'block')
        for word in ('[complete', 'dibs'):
            self.assertIn(word, out['reason'])
        self.assert_full_reply_instruction(out['reason'])

    def test_structure_and_held_claims_give_one_block(self):
        out = self.stop(BAD_HEADING, claims=HELD7)
        self.assertEqual(out['decision'], 'block')
        self.assertIn('unknown heading', out['reason'].lower())
        self.assertIn('task 7', out['reason'])
        self.assertIn('[complete', out['reason'])
        self.assert_full_reply_instruction(out['reason'])

    def test_log_mode_with_held_claims_blocks_only_for_the_claim(self):
        out = self.stop(BAD_HEADING, claims=HELD7, mode='log')
        self.assertEqual(out['decision'], 'block')
        self.assertIn('task 7', out['reason'])
        self.assertNotIn('unknown heading', out['reason'].lower())

    def test_structure_plain_question_and_launch_offer_give_one_block(self):
        msg = f'## Result\nDone.\n\n## Summary\nShould I go on?\n\n## Status\n{OTHER}'
        out = self.stop(msg)
        self.assertEqual(out['decision'], 'block')
        for word in ('unknown heading', 'rule 930', 'sessioneer --rotate'):
            self.assertIn(word, out['reason'].lower())
        self.assert_full_reply_instruction(out['reason'])

    def test_structure_held_claim_and_idle_spawn_give_one_block(self):
        reply = Path(self.tmp.name) / 'spawned.json'
        reply.write_text(json.dumps({'ok': True, 'sessions': [{'name': 'kid', 'status': 'idle'}]}))
        out = self.stop(BAD_HEADING, claims=HELD7, env={'SESSIONEER_SPAWNED_CMD': f'cat {reply}'})
        self.assertEqual(out['decision'], 'block')
        for word in ('task 7', 'kid', '--reap'):
            self.assertIn(word, out['reason'])
        self.assertIn('unknown heading', out['reason'].lower())

    def test_structure_and_lesson_check_give_one_block(self):
        out = self.stop(BAD_HEADING, entries=[prompt(), use('Edit')], env={'DIBS_LESSON_PROMPT': ''})
        self.assertEqual(out['decision'], 'block')
        self.assertIn('unknown heading', out['reason'].lower())
        self.assertIn('Lesson check', out['reason'])
        self.assert_full_reply_instruction(out['reason'])

    def test_structure_and_dibs_block_refusal_give_one_block(self):
        msg = f'## Result\nDone.\n\n## Summary\nx\n\n## Status\n{SAFE}\n\n```dibs\nnote 5: not mine\n```'
        out = self.stop(msg)
        self.assertEqual(out['decision'], 'block')
        self.assertIn('not claimed by this session', out['reason'])
        self.assertIn('unknown heading', out['reason'].lower())

    # --- peer turns: the last user prompt in the transcript starts with "[sessioneer peer:" ---

    PEER = {'type': 'user', 'message': {'content': '[sessioneer peer: worker-3] status please'}}

    def test_peer_turn_needs_only_the_light_form(self):
        self.assertEqual(self.stop(OK_FULL, entries=[self.PEER]), {})

    # --- bypass ---

    def test_accepted_bypass_is_allowed_and_logged(self):
        msg = f'Format: plain (one line answer)\nYes.\n{SAFE}'
        for mode in ('block', 'log'):
            self.assertEqual(self.stop(msg, mode=mode), {})
        lines = self.bypass_log()
        self.assertEqual(len(lines), 2)
        for entry in lines:
            self.assertEqual(set(entry), {'time', 'session', 'lines', 'reason', 'accepted'})
            self.assertEqual((entry['session'], entry['reason'], entry['accepted']), ('sess-1', 'one line answer', True))
            self.assertEqual(entry['lines'], 4)

    def test_refused_bypass_blocks_in_block_mode_and_is_logged(self):
        long = 'Format: plain (big)\n' + '\n'.join(f'line {i}' for i in range(12)) + f'\n{SAFE}'
        out = self.stop(long)
        self.assertEqual(out['decision'], 'block')
        self.assert_full_reply_instruction(out['reason'])
        self.assertEqual([e['accepted'] for e in self.bypass_log()], [False])

    def test_refused_bypass_with_a_decision_is_logged_and_does_not_block_in_log_mode(self):
        msg = f'Format: plain (tiny)\n## Decisions for Andres\nPick A.\n{SAFE}'
        self.assertEqual(self.stop(msg, mode='log', entries=[prompt(), *ASKED]), {})
        self.assertEqual([e['accepted'] for e in self.bypass_log()], [False])

    def test_replies_without_a_bypass_write_no_log(self):
        self.stop(OK_FULL)
        self.stop(BAD_HEADING, mode='log')
        self.assertEqual(self.bypass_log(), [])
        self.assertFalse((Path(self.tmp.name) / 'state' / 'format-bypass.jsonl').exists())

    def test_the_log_goes_to_the_state_dir_variable_and_never_the_real_home(self):
        self.stop(f'Format: plain (x)\nYes.\n{SAFE}')
        self.assertTrue((Path(self.tmp.name) / 'state' / 'format-bypass.jsonl').exists())


COMMIT = 'git commit -m "Fix the parser"'
UNFINISHED = (SAME, OTHER, ANDRES, WORK)
HELD5 = 'echo \'[{"issueId":5}]\''
NO_CLAIM = 'echo "[]"'


class CommitCheckpointTest(unittest.TestCase):
    """An unfinished status after a commit needs a Dibs checkpoint or handoff positioned after that commit.

    Intent: work committed in a session that is not done must leave a record a cold session can continue from.
    Last commit = last successful Bash call running a history-making git subcommand (commit, cherry-pick,
    revert, am, merge, rebase), allowing git global options and env/timeout/cd prefixes; read-only git and
    "git commit" inside quotes, heredoc bodies or echo do not count. Checkpoint = a successful *__todo_comment,
    todo_release, todo_complete or todo_revise MCP call, a successful Bash Dibs CLI todo:comment/release/
    complete/revise, or a ```dibs block with a note/append/done line in an assistant message after the commit
    (the final message included). Aborts, dry runs, help, --show-current-patch, --no-commit and -n for
    cherry-pick/revert are not commits (`git commit -n` is). The check applies only while the session holds a
    Dibs claim (the gate's claims command); no claim, a failing or unreadable claims answer, done statuses,
    repeated stops, DIBS_STOP_GATE=off and unreadable transcripts are never blocked by it. The reason names the
    commit and asks for a checkpoint, mentioning a ```dibs block. Every other check is neutralized here (lesson
    off, a question asked at the end of the turn, format log); with a held claim on a different-session or done
    status the existing claim check still blocks, so there "allowed" means no commit-checkpoint reason.
    """

    setUp = StopGateTest.setUp
    run_hook = StopGateTest.run_hook
    dbs = StopGateTest.dbs
    claim_five_via_block = StopGateTest.claim_five_via_block

    def ident(self):
        self.n = getattr(self, 'n', 0) + 1
        return f'c{self.n}'

    def tool(self, name, error=False, content='ok', **args):
        i = self.ident()
        return [use(name, i, **args), result(i, content, error)]

    def sh(self, command, error=False, content='ok'):
        return self.tool('Bash', error=error, content=content, command=command)

    def commit(self, command=COMMIT, error=False):
        return self.sh(command, error=error, content='[master 1a2b3c4] Fix the parser\n 1 file changed, 2 insertions(+)')

    def mcp(self, name='mcp__dibs__todo_comment', error=False):
        return self.tool(name, error=error, issueId=5, body='Checkpoint: parser fixed, tests next.')

    @staticmethod
    def said(text):
        return {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': text}]}}

    def stop(self, entries, status=SAME, message=None, claims=HELD5, env=None, ask=True, **extra):
        self.claim_check_may_block = claims != NO_CLAIM and status in (OTHER, SAFE, SAFE) and not extra.get('stop_hook_active')
        path = Path(self.tmp.name) / 'transcript.jsonl'
        tail = self.tool('AskUserQuestion', questions=[]) if ask else []
        path.write_text(''.join(json.dumps(e, separators=(',', ':')) + '\n' for e in [*entries, *tail]))
        proc = self.run_hook(claims, env={'DIBS_LESSON_PROMPT': 'off', **(env or {})},
                             extra={'last_assistant_message': message or f'Report.\n{status}',
                                    'transcript_path': str(path), **extra})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLessEqual(proc.stdout.count('"decision"'), 1, proc.stdout)
        return json.loads(proc.stdout) if proc.stdout.strip() else {}

    def assert_checkpoint_block(self, out, msg=None):
        self.assertEqual(out.get('decision'), 'block', msg)
        reason = out['reason'].lower()
        self.assertIn('commit', reason, msg)
        self.assertTrue('checkpoint' in reason or 'handoff' in reason, msg)
        self.assertIn('dibs', reason, msg)
        self.assertIn('```dibs', out['reason'], msg)

    def assert_allowed(self, out, msg=None):
        if getattr(self, 'claim_check_may_block', False) and 'decision' in out:
            self.assertNotIn('commit', out['reason'].lower(), msg)
            self.assertNotIn('```dibs', out['reason'], msg)
        else:
            self.assertNotIn('decision', out, msg)

    # --- C1/C4: which statuses are checked ---

    def test_each_unfinished_status_after_an_uncheckpointed_commit_blocks(self):
        for status in UNFINISHED:
            with self.subTest(status=status):
                self.assert_checkpoint_block(self.stop([prompt(), *self.commit()], status=status), status)

    def test_safe_status_is_not_checked(self):
        for status in (SAFE,):
            with self.subTest(status=status):
                self.assert_allowed(self.stop([prompt(), *self.commit()], status=status), status)

    def test_no_commit_in_the_session_does_not_block(self):
        for status in UNFINISHED:
            with self.subTest(status=status):
                self.assert_allowed(self.stop([prompt(), *self.sh('git status'), *self.sh('pytest -q')], status=status))

    def test_a_commit_from_an_earlier_turn_still_counts(self):
        out = self.stop([prompt('first'), *self.commit(), self.said('Committed.'), prompt('second'), *self.sh('ls')])
        self.assert_checkpoint_block(out)

    # --- C2: what counts as the last commit ---

    def test_history_making_git_subcommands_count_as_a_commit(self):
        commands = (
            COMMIT, 'git commit -am "x"', 'git -C /tmp/repo commit -m x', 'git -c user.name=t -c user.email=t@t commit -m x',
            'git --no-pager -C /tmp/repo commit -m x', 'cd /tmp/repo && git commit -m x', 'env GIT_AUTHOR_NAME=t git commit -m x',
            'timeout 60 git commit -m x', 'git add -A && git commit -m x', 'git status; git commit -m x',
            'git commit -m "$(cat <<\'EOF\'\nFix the parser\n\nCo-Authored-By: x\nEOF\n)"',
            'git cherry-pick 1a2b3c4', 'git revert --no-edit HEAD', 'git am < fix.patch', 'git merge --ff-only feature',
            'git rebase origin/master', 'git rebase --continue', 'GIT_EDITOR=true git rebase --continue',
            'git -C /tmp/repo cherry-pick 1a2b3c4', 'git commit -n -m x', 'git commit -am x -n')
        for command in commands:
            with self.subTest(command=command):
                self.assert_checkpoint_block(self.stop([prompt(), *self.commit(command)]), command)

    def test_read_only_git_and_quoted_or_echoed_commits_do_not_count(self):
        commands = (
            'git log --oneline -5', 'git show HEAD', 'git log --grep commit', 'git log --grep "git commit"', 'git status',
            'git diff --cached', 'git help commit', 'echo git commit -m x', 'echo "git commit -m x"',
            'grep -n "git commit" README.md', 'sessioneer --send peer "run git commit now"',
            "cat > notes.txt <<'EOF'\ngit commit -m x\nEOF", "printf '%s\\n' 'git rebase --continue'")
        for command in commands:
            with self.subTest(command=command):
                self.assert_allowed(self.stop([prompt(), *self.sh(command)]), command)

    def test_aborts_dry_runs_help_and_no_commit_forms_do_not_count(self):
        commands = (
            'git merge --abort', 'git rebase --abort', 'git cherry-pick --abort', 'git revert --abort', 'git am --abort',
            'git rebase --quit', 'git cherry-pick --quit', 'git revert --quit', 'git am --quit', 'git -C /tmp/repo merge --abort',
            'git commit --dry-run -m x', 'git commit --help', 'git rebase --help', 'git am --show-current-patch',
            'git rebase --show-current-patch', 'git merge --no-commit feature', 'git cherry-pick --no-commit 1a2b3c4',
            'git revert --no-commit HEAD', 'git cherry-pick -n 1a2b3c4', 'git revert -n HEAD')
        for command in commands:
            with self.subTest(command=command):
                self.assert_allowed(self.stop([prompt(), *self.commit(command)]), command)

    def test_commit_then_checkpoint_then_merge_abort_is_allowed(self):
        cli = 'docker exec -u www-data dibs-app php artisan todo:comment 5 --body "Checkpoint"'
        for status in UNFINISHED:
            with self.subTest(status=status):
                entries = [prompt(), *self.commit(), *self.sh(cli), *self.sh('git merge --abort')]
                self.assert_allowed(self.stop(entries, status=status), status)

    def test_a_failed_commit_does_not_count(self):
        self.assert_allowed(self.stop([prompt(), *self.commit(error=True)]))

    def test_a_failed_commit_after_a_checkpoint_does_not_move_the_last_commit(self):
        self.assert_allowed(self.stop([prompt(), *self.commit(), *self.mcp(), *self.commit(error=True)]))

    def test_read_only_git_after_the_checkpoint_does_not_move_the_last_commit(self):
        self.assert_allowed(self.stop([prompt(), *self.commit(), *self.mcp(), *self.sh('git log -1'), *self.sh('git show HEAD')]))

    def test_a_second_commit_after_the_checkpoint_needs_a_new_one(self):
        self.assert_checkpoint_block(self.stop([prompt(), *self.commit(), *self.mcp(), *self.commit('git commit -m two')]))
        self.assert_allowed(self.stop([prompt(), *self.commit(), *self.mcp(), *self.commit('git commit -m two'), *self.mcp()]))

    # --- C3: what counts as a checkpoint or handoff after it ---

    def test_dibs_mcp_checkpoint_calls_after_the_commit_allow(self):
        for name in ('mcp__dibs__todo_comment', 'mcp__dibs__todo_release', 'mcp__dibs__todo_complete', 'mcp__dibs__todo_revise',
                     'mcp__dibs-local__todo_comment', 'mcp__plugin_dibs_dibs__todo_release'):
            for status in UNFINISHED:
                with self.subTest(name=name, status=status):
                    self.assert_allowed(self.stop([prompt(), *self.commit(), *self.mcp(name)], status=status), name)

    def test_a_failed_mcp_checkpoint_does_not_count(self):
        for name in ('mcp__dibs__todo_comment', 'mcp__dibs__todo_release', 'mcp__dibs__todo_complete', 'mcp__dibs__todo_revise'):
            with self.subTest(name=name):
                self.assert_checkpoint_block(self.stop([prompt(), *self.commit(), *self.mcp(name, error=True)]), name)

    def test_other_dibs_tools_are_not_a_checkpoint(self):
        for name in ('mcp__dibs__todo_show', 'mcp__dibs__todo_claim', 'mcp__dibs__todo_search', 'mcp__dibs__todo_status'):
            with self.subTest(name=name):
                self.assert_checkpoint_block(self.stop([prompt(), *self.commit(), *self.mcp(name)]), name)

    def test_dibs_cli_checkpoint_commands_after_the_commit_allow(self):
        for command in ('docker exec -u www-data dibs-app php artisan todo:comment 5 --body "Checkpoint"',
                        'docker exec -u www-data dibs-app php artisan todo:release 5',
                        'docker exec -u www-data dibs-app php artisan todo:complete 5 --sha 1a2b3c4',
                        'docker exec -u www-data dibs-app php artisan todo:revise 5 --body x'):
            with self.subTest(command=command):
                self.assert_allowed(self.stop([prompt(), *self.commit(), *self.sh(command)]), command)

    def test_failed_or_read_only_dibs_cli_commands_are_not_a_checkpoint(self):
        entries = (self.sh('docker exec -u www-data dibs-app php artisan todo:comment 5 --body x', error=True),
                   self.sh('docker exec -u www-data dibs-app php artisan todo:show 5'),
                   self.sh('docker exec -u www-data dibs-app php artisan todo:agent:claims --held-by=sess-1'))
        for after in entries:
            with self.subTest(command=after[0]['message']['content'][0]['input']['command']):
                self.assert_checkpoint_block(self.stop([prompt(), *self.commit(), *after]))

    def test_dibs_block_checkpoint_lines_in_a_later_assistant_message_allow(self):
        for block in ('note 5: parser fixed, tests next', 'append 5 ## Progress\n  parser fixed',
                      'done 5 sha=1a2b3c4 tests="none: docs only" :: fixed the parser'):
            with self.subTest(block=block):
                text = f'Checkpoint.\n```dibs\n{block}\n```\n'
                self.assert_allowed(self.stop([prompt(), *self.commit(), self.said(text), *self.sh('ls')]), block)

    def test_a_dibs_note_in_the_final_message_being_stopped_allows(self):
        self.claim_five_via_block()
        message = f'Report.\n```dibs\nnote 5: parser fixed in the commit, tests next\n```\n{SAME}'
        out = self.stop([prompt(), *self.commit()], message=message)
        self.assert_allowed(out)
        self.assertEqual(len([c for c in self.dbs()['log'] if c[0] == 'comment']), 1)

    def test_dibs_blocks_without_a_checkpoint_line_or_outside_an_assistant_message_do_not_count(self):
        cases = {'claim only': self.said('```dibs\nclaim 5\n```'),
                 'atlas only': self.said('```dibs\natlas stop gate: checkpoint check\n```'),
                 'note outside a fence': self.said('note 5: parser fixed'),
                 'other fence': self.said('```\nnote 5: parser fixed\n```'),
                 'user message': prompt('```dibs\nnote 5: parser fixed\n```')}
        for label, entry in cases.items():
            with self.subTest(case=label):
                self.assert_checkpoint_block(self.stop([prompt(), *self.commit(), entry, *self.sh('ls')]), label)

    def test_a_checkpoint_before_the_commit_does_not_count(self):
        befores = {'mcp': self.mcp(), 'cli': self.sh('docker exec -u www-data dibs-app php artisan todo:comment 5 --body x'),
                   'block': [self.said('```dibs\nnote 5: starting\n```')]}
        for label, before in befores.items():
            with self.subTest(case=label):
                self.assert_checkpoint_block(self.stop([prompt(), *before, *self.commit()]), label)

    # --- C5: repeats, switches, missing input, outages ---

    def test_a_repeated_stop_is_not_blocked(self):
        for status in UNFINISHED:
            with self.subTest(status=status):
                self.assert_allowed(self.stop([prompt(), *self.commit()], status=status, stop_hook_active=True))

    def test_gate_off_skips_the_check(self):
        for status in UNFINISHED:
            with self.subTest(status=status):
                self.assert_allowed(self.stop([prompt(), *self.commit()], status=status, env={'DIBS_STOP_GATE': 'off'}))

    def test_missing_or_unreadable_transcript_allows(self):
        for path in (self.tmp.name, str(Path(self.tmp.name) / 'absent.jsonl'), None):
            with self.subTest(path=path):
                proc = self.run_hook(HELD5, env={'DIBS_LESSON_PROMPT': 'off'},
                                     extra={'last_assistant_message': f'Report.\n{SAME}', **({'transcript_path': path} if path else {})})
                self.assertEqual((proc.returncode, proc.stdout.strip()), (0, ''))
        junk = Path(self.tmp.name) / 'junk.jsonl'
        junk.write_bytes(b'\xff not json\n[1]\n')
        proc = self.run_hook(HELD5, env={'DIBS_LESSON_PROMPT': 'off'},
                             extra={'last_assistant_message': f'Report.\n{SAME}', 'transcript_path': str(junk)})
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, ''))

    def test_no_claim_held_is_not_checked(self):
        for status in UNFINISHED:
            with self.subTest(status=status):
                self.assert_allowed(self.stop([prompt(), *self.commit()], status=status, claims=NO_CLAIM), status)

    def test_a_small_edit_commit_waiting_on_a_push_confirmation_is_allowed(self):
        out = self.stop([prompt('fix the typo'), *self.sh('git add README.md'), *self.commit('git commit -m "Fix typo"')],
                        message='Committed the typo fix.\nWaiting on Andres: confirm push.', claims=NO_CLAIM)
        self.assert_allowed(out)

    def test_a_failing_or_unreadable_claims_answer_skips_the_check(self):
        for claims in ('exit 1', 'echo "not json"'):
            for status in UNFINISHED:
                with self.subTest(claims=claims, status=status):
                    self.assert_allowed(self.stop([prompt(), *self.commit()], status=status, claims=claims), status)

    def test_the_claims_command_gets_this_session_id(self):
        args = Path(self.tmp.name) / 'claim-args'
        out = self.stop([prompt(), *self.commit()], claims=f'echo "$@" >> {args}; echo \'[{{"issueId":5}}]\'')
        self.assert_checkpoint_block(out)
        self.assertIn('--held-by=sess-1', args.read_text())

    def test_joins_a_held_claim_on_a_handoff_status_in_one_block(self):
        out = self.stop([prompt(), *self.commit()], status=OTHER, claims='echo \'[{"issueId":7}]\'')
        self.assert_checkpoint_block(out)
        self.assertIn('task 7', out['reason'])


class PlanValidationTest(unittest.TestCase):
    setUp = StopGateTest.setUp
    run_hook = StopGateTest.run_hook

    def stop(self, lines, records=None, task='21', mode='block', active=False, command=None, env=None):
        path = Path(self.tmp.name) / 'shows.json'
        path.write_text(json.dumps(records or {}))
        stub = Path(self.tmp.name) / 'show.py'
        stub.write_text('import json, sys\nrecords = json.load(open(sys.argv[1]))\n'
                        'print(json.dumps(records[sys.argv[2]]))\n')
        show = command or f'{sys.executable} {stub} {path}'
        msg = f'## Result\nDone.\n\n## Status\n{lines}\n{SAFE}'
        proc = self.run_hook('echo "[]"', env={'DIBS_SHOW_CMD': show, 'SESSIONEER_TASK': task,
                                              'STOP_GATE_FORMAT': mode, 'DIBS_LESSON_PROMPT': 'off', **(env or {})},
                             extra={'last_assistant_message': msg, 'stop_hook_active': active})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout) if proc.stdout.strip() else {}

    RECORDS = {
        '21': {'id': 21, 'state': 'OPEN', 'parentId': 20, 'parent': {'id': 20}, 'children': [], 'labels': []},
        '20': {'id': 20, 'state': 'OPEN', 'parentId': None, 'parent': None,
               'children': [{'id': 21, 'state': 'OPEN'}, {'id': 22, 'state': 'CLOSED'},
                            {'id': 23, 'state': 'OPEN'}], 'labels': ['plan']},
    }
    VALID = 'This session: nothing left\nPlan 20: 2 open steps: 21 (owner: Ana), 23 (NEXT: test)'

    def test_bound_parent_and_open_children_match(self):
        self.assertNotIn('decision', self.stop(self.VALID, self.RECORDS))

    def test_missing_wrong_and_stale_plan_blocks(self):
        for lines in ('This session: nothing left',
                      'This session: nothing left\nPlan 30: closed',
                      'This session: nothing left\nPlan 20: closed',
                      'This session: nothing left\nPlan 20: 1 open step: 21 (owner: Ana)',
                      'This session: nothing left\nPlan 20: 2 open steps: 21 (owner: Ana), 22 (owner: Bo)'):
            with self.subTest(lines=lines):
                self.assertEqual(self.stop(lines, self.RECORDS).get('decision'), 'block')

    def test_bound_plan_itself_requires_its_line(self):
        self.assertEqual(self.stop('This session: nothing left', self.RECORDS, task='20').get('decision'), 'block')
        self.assertNotIn('decision', self.stop(self.VALID, self.RECORDS, task='20'))

    def test_closed_bound_plan_with_children_still_requires_its_line(self):
        records = dict(self.RECORDS)
        records['20'] = {**records['20'], 'state': 'CLOSED',
                         'children': [{'id': 21, 'state': 'CLOSED'}]}
        self.assertEqual(self.stop('This session: nothing left', records, task='20').get('decision'), 'block')
        self.assertNotIn('decision', self.stop('This session: nothing left\nPlan 20: closed', records, task='20'))

    def test_mismatch_diagnostic_names_actual_open_children(self):
        lines = 'This session: nothing left\nPlan 20: 1 open step: 21 (owner: Ana)'
        reason = self.stop(lines, self.RECORDS)['reason']
        self.assertIn('23', reason)

    def test_withheld_dibs_record_warns_as_unavailable(self):
        records = {**self.RECORDS, '20': {'id': 20, 'withheld': True}}
        out = self.stop(self.VALID, records)
        self.assertNotIn('decision', out)
        self.assertTrue(out.get('systemMessage'))

    def test_unbound_task_needs_no_plan(self):
        records = {'21': {'id': 21, 'state': 'OPEN', 'parentId': None, 'parent': None,
                          'children': [], 'labels': []}}
        self.assertNotIn('decision', self.stop('This session: nothing left', records))

    def test_nested_bound_plan_requires_itself_and_its_open_parent(self):
        records = {
            '21': {'id': 21, 'state': 'OPEN', 'parentId': 20, 'parent': {'id': 20},
                   'children': [{'id': 22, 'state': 'OPEN'}], 'labels': ['plan']},
            '20': {'id': 20, 'state': 'OPEN', 'parentId': None, 'parent': None,
                   'children': [{'id': 21, 'state': 'OPEN'}], 'labels': ['plan']},
        }
        own = 'This session: nothing left\nPlan 21: 1 open step: 22 (NEXT: test)'
        self.assertEqual(self.stop(own, records).get('decision'), 'block')
        both = own + '\nPlan 20: 1 open step: 21 (owner: Ana)'
        self.assertNotIn('decision', self.stop(both, records))

    def test_open_parent_without_plan_label_still_requires_its_line(self):
        records = dict(self.RECORDS)
        records['20'] = {**records['20'], 'labels': []}
        self.assertEqual(self.stop('This session: nothing left', records).get('decision'), 'block')
        self.assertNotIn('decision', self.stop(self.VALID, records))

    def test_malformed_dibs_records_warn_without_treating_them_as_empty(self):
        for parent in ({**self.RECORDS['20'], 'id': 999},
                       {**self.RECORDS['20'], 'state': 'UNKNOWN'},
                       {**self.RECORDS['20'], 'children': 'bad'},
                       {**self.RECORDS['20'], 'children': [{'id': 21}]},
                       {**self.RECORDS['20'], 'children': [{'id': 21, 'state': 'UNKNOWN'}]}):
            with self.subTest(parent=parent):
                records = {**self.RECORDS, '20': parent}
                out = self.stop(self.VALID, records)
                self.assertNotIn('decision', out)
                self.assertTrue(out.get('systemMessage'))
                malformed = self.stop('This session: unowned', records)
                self.assertEqual(malformed.get('decision'), 'block')
                malformed_plan = self.stop('This session: nothing left\nPlan 20: 1 open step: 21', records)
                self.assertEqual(malformed_plan.get('decision'), 'block')

    def test_every_stop_rechecks_current_plan(self):
        self.assertNotIn('decision', self.stop(self.VALID, self.RECORDS))
        changed = dict(self.RECORDS)
        changed['20'] = {**changed['20'], 'children': [{'id': 21, 'state': 'CLOSED'},
                                                       {'id': 23, 'state': 'OPEN'}]}
        self.assertEqual(self.stop(self.VALID, changed).get('decision'), 'block')

    def test_legacy_status_is_rejected_with_migration_hint(self):
        msg = f'## Result\nDone.\n\n## Status\nThis session: nothing left\n{LEGACY_DONE}'
        proc = self.run_hook('echo "[]"', env={'STOP_GATE_FORMAT': 'block', 'DIBS_LESSON_PROMPT': 'off'},
                             extra={'last_assistant_message': msg})
        out = json.loads(proc.stdout)
        self.assertEqual(out.get('decision'), 'block')
        self.assertIn('safe to archive', out['reason'].lower())

    def test_dibs_failure_warns_but_structural_error_still_blocks(self):
        out = self.stop(self.VALID, command='false')
        self.assertNotIn('decision', out)
        self.assertTrue(out.get('systemMessage'))
        out = self.stop('This session: unowned', command='false')
        self.assertEqual(out.get('decision'), 'block')
        out = self.stop(self.VALID, command="echo invalid-json")
        self.assertNotIn('decision', out)
        self.assertTrue(out.get('systemMessage'))

    def test_repeated_stop_warns_and_log_off_untracked_do_not_block(self):
        missing = 'This session: nothing left'
        out = self.stop(missing, self.RECORDS, active=True)
        self.assertNotIn('decision', out)
        self.assertTrue(out.get('systemMessage'))
        for mode in ('log', 'off'):
            self.assertNotIn('decision', self.stop(missing, self.RECORDS, mode=mode))
        self.assertNotIn('decision', self.stop(missing, self.RECORDS, env={'SESSIONEER_SELF': ''}))


if __name__ == '__main__':
    unittest.main()
