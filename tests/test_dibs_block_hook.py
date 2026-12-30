"""ai/hooks/dibs-block.py: ```dibs blocks applied at Stop, prompt-time claims, heartbeat; against a stub Dibs CLI."""
import json
import os
from claude_agent_fixture import use_test_process_as_claude
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HOOK = Path(__file__).resolve().parents[1] / 'ai' / 'hooks' / 'dibs-block.py'
GATE = Path(__file__).resolve().parents[1] / 'ai' / 'hooks' / 'stop-gate.sh'

# A stub of `php artisan todo:agent:*` over a JSON file: issues, claims and a call log.
STUB = r'''
import json, sys
db_path = sys.argv[1]; cmd = sys.argv[2].split(':')[-1]; args = sys.argv[3:]
db = json.load(open(db_path))
opt = {a.split('=', 1)[0].lstrip('-'): a.split('=', 1)[1] for a in args if a.startswith('--') and '=' in a}
pos = [a for a in args if not a.startswith('--')]
db['log'].append([cmd] + args)
def save(): json.dump(db, open(db_path, 'w'))
def fail(m): save(); print(m); sys.exit(1)
if cmd == 'show':
    i = db['issues'].get(pos[0]) or fail('Issue not found.')
    print(json.dumps(i))
elif cmd == 'claim':
    if pos[0] in db['claims']: fail('Task is already claimed by a live process.')
    db['claims'][pos[0]] = {'token': 'tok' + pos[0], 'agent': opt['agent']}
    print(json.dumps({'capability_token': 'tok' + pos[0]}))
elif cmd == 'claims':
    sess = opt['held-by']
    print(json.dumps([{'issueId': int(k)} for k, v in db['claims'].items() if v['agent'].endswith(':' + sess)]))
elif cmd == 'comment':
    cs = db.setdefault('comments', {})
    if 'comment-id' in opt:
        c = cs[opt['comment-id']]
        if int(opt['expected-revision']) != c['revision']:
            save(); print(json.dumps({'conflict': True})); sys.exit(0)
        c['body'] = opt['body']; c['revision'] += 1
        print(json.dumps({'id': int(opt['comment-id']), 'revision': c['revision']}))
    else:
        cid = str(len(cs) + 1); cs[cid] = {'issue': pos[0], 'body': opt['body'], 'revision': 1}
        print(json.dumps({'comment_id': int(cid), 'revision': 1}))
elif cmd == 'update':
    i = db['issues'][pos[0]]
    if int(opt['expected-revision']) != i['revision']:
        save(); print(json.dumps({'conflict': True})); sys.exit(0)
    i['body'] = opt['body']; i['revision'] += 1; print(json.dumps(i))
elif cmd == 'complete':
    c = db['claims'].get(pos[0])
    if not c or c['token'] != opt['token']: fail('No live claim for this task matches that capability token and process.')
    del db['claims'][pos[0]]; db['issues'][pos[0]]['state'] = 'CLOSED'; print(json.dumps({'ok': True}))
elif cmd == 'heartbeat':
    if pos[0] not in db['claims']: fail('No live claim.')
    print(json.dumps({'ok': True}))
save()
'''


class DibsBlockHookTest(unittest.TestCase):
    def setUp(self):
        use_test_process_as_claude(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        (t / 'stub.py').write_text(STUB)
        self.db = t / 'db.json'
        self.db.write_text(json.dumps({'log': [], 'claims': {}, 'issues': {
            '5': {'state': 'OPEN', 'body': 'Goal.\n\n## Decisions\n- old\n\n## Status\nwip', 'revision': 3},
            '6': {'state': 'CLOSED', 'body': '', 'revision': 1},
            '7': {'state': 'OPEN', 'body': '', 'revision': 1}}}))
        self.repo = t / 'repo'
        self.repo.mkdir()
        git = ['git', '-C', str(self.repo), '-c', 'user.name=t', '-c', 'user.email=t@t']
        subprocess.run(git + ['init', '-q'], check=True)
        subprocess.run(git + ['commit', '-q', '--allow-empty', '-m', 'one'], check=True)
        self.sha = subprocess.run(git + ['rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
        subprocess.run(git + ['checkout', '-q', '-b', 'side'], check=True)
        subprocess.run(git + ['commit', '-q', '--allow-empty', '-m', 'side'], check=True)
        self.side = subprocess.run(git + ['rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
        subprocess.run(git + ['checkout', '-q', '-'], check=True)
        self.env = {**os.environ, 'DIBS_CLI': f'{sys.executable} {t / "stub.py"} {self.db}',
                    'DIBS_BLOCK_STATE_DIR': str(t / 'state'), 'DIBS_ATLAS_HINTS': str(t / 'hints.jsonl'), 'DIBS_ATLAS_SYNC': 'off',
                    'DIBS_AGENT_PID': str(os.getpid()), 'SESSIONEER_SELF': 'tester'}

    def hook(self, mode, env=None, **data):
        payload = {'session_id': 'sess-1', 'cwd': str(self.repo), **data}
        p = subprocess.run([sys.executable, str(HOOK), mode], input=json.dumps(payload), capture_output=True,
                           text=True, env={**self.env, **(env or {})})
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout) if p.stdout.strip() else None

    def stop(self, block, **kw):
        return self.hook('stop', last_assistant_message=f'Done.\n\n```dibs\n{block}\n```\n', **kw)

    def dbs(self):
        return json.loads(self.db.read_text())

    def calls(self, cmd):
        return [c for c in self.dbs()['log'] if c[0] == cmd]

    def test_prompt_claims_named_task_and_reports_token(self):
        out = self.hook('prompt', prompt='work on dibs 5 please')
        self.assertIn('claimed 5', out['hookSpecificOutput']['additionalContext'])
        self.assertIn('--agent=claude:tester:sess-1', self.calls('claim')[0])
        self.assertIn(f'--pid={os.getpid()}', self.calls('claim')[0])

    def test_prompt_ignores_slash_command_and_plain_text(self):
        self.assertIsNone(self.hook('prompt', prompt='/dibs 3 bugs in the parser'))
        self.assertIsNone(self.hook('prompt', prompt='file it in dibs later'))
        self.assertEqual(self.calls('claim'), [])

    def test_delivered_peer_and_subagent_messages_never_claim_mentioned_tasks(self):
        prompts = (
            '[sessioneer peer: reviewer · /workspace · main] I am working on dibs 5; do not claim it.',
            '<task-notification><task-id>worker-5</task-id><summary>Review dibs 5</summary></task-notification>',
            '<teammate-message teammate_id="reviewer">Continue dibs 5 after review.</teammate-message>',
        )
        for index, prompt in enumerate(prompts):
            with self.subTest(prompt=prompt):
                db = self.dbs(); db.update(log=[], claims={}); self.db.write_text(json.dumps(db))
                self.hook('prompt', session_id=f'delivered-{index}', prompt=prompt)
                self.assertEqual(self.calls('claim'), [])
                self.assertEqual(self.calls('show'), [])
                self.assertEqual(self.dbs()['claims'], {})

    def test_quoted_peer_messages_never_claim_mentioned_tasks(self):
        prompts = (
            '> From reviewer: work on dibs 5 when ready.',
            'The worker reported:\n```text\nwork on dibs 5\n```',
            'The peer said "work on dibs 5"; this is a quotation.',
            "The peer said 'work on dibs 5'; this is a quotation.",
        )
        for index, prompt in enumerate(prompts):
            with self.subTest(prompt=prompt):
                db = self.dbs(); db.update(log=[], claims={}); self.db.write_text(json.dumps(db))
                self.hook('prompt', session_id=f'quoted-{index}', prompt=prompt)
                self.assertEqual(self.calls('claim'), [])
                self.assertEqual(self.calls('show'), [])
                self.assertEqual(self.dbs()['claims'], {})

    def test_direct_user_work_request_still_claims_after_delivered_message(self):
        self.hook('prompt', prompt='[sessioneer peer: reviewer] I hold dibs 5.')
        self.assertEqual(self.calls('claim'), [])
        out = self.hook('prompt', prompt='work on dibs 5')
        self.assertIn('claimed 5', out['hookSpecificOutput']['additionalContext'])
        self.assertEqual(len(self.calls('claim')), 1)

    def test_direct_request_after_quoted_peer_body_claims_only_the_direct_task(self):
        prompts = (
            '> [sessioneer peer: reviewer] work on dibs 5\nwork on dibs 7',
            'The peer said "[sessioneer peer: reviewer] work on dibs 5". Now work on dibs 7',
            'The peer said “work on dibs 5”. Now work on dibs 7',
            'The peer said ‘work on dibs 5’. Now work on dibs 7',
            'The peer said "\n[sessioneer peer: reviewer] work on dibs 5\n". Now work on dibs 7',
        )
        for index, prompt in enumerate(prompts):
            with self.subTest(prompt=prompt):
                db = self.dbs(); db.update(log=[], claims={}); self.db.write_text(json.dumps(db))
                out = self.hook('prompt', session_id=f'mixed-quote-{index}', prompt=prompt)
                self.assertEqual([call[1] for call in self.calls('claim')], ['7'])
                self.assertEqual([call[1] for call in self.calls('show')], ['7'])
                self.assertEqual(set(self.dbs()['claims']), {'7'})
                self.assertIn('claimed 7', out['hookSpecificOutput']['additionalContext'])

    def test_delivered_multiline_peer_body_and_typographic_quotes_never_claim(self):
        prompts = (
            '[sessioneer peer: reviewer] work on dibs 5\nwork on dibs 7',
            'The peer said “work on dibs 5”.',
            'The peer said ‘work on dibs 5’.',
            'The peer said "\nwork on dibs 5\n".',
        )
        for index, prompt in enumerate(prompts):
            with self.subTest(prompt=prompt):
                db = self.dbs(); db.update(log=[], claims={}); self.db.write_text(json.dumps(db))
                self.hook('prompt', session_id=f'quote-body-{index}', prompt=prompt)
                self.assertEqual(self.calls('claim'), [])
                self.assertEqual(self.calls('show'), [])
                self.assertEqual(self.dbs()['claims'], {})

    def test_claim_refuses_closed_task(self):
        out = self.stop('claim 6')
        self.assertEqual(out['decision'], 'block')
        self.assertIn('task 6 is not open', out['reason'])
        self.assertEqual(self.calls('claim'), [])

    def test_note_requires_a_held_claim(self):
        out = self.stop('note 5: progress')
        self.assertIn('not claimed by this session', out['reason'])
        self.assertEqual(self.calls('comment'), [])

    def test_note_and_append_after_claim(self):
        out = self.stop('claim 5\nnote 5: Pint clean\n  three tests added\nappend 5 ## Decisions\n  - new one')
        self.assertIn('note 5: checkpoint comment 1 added', out['systemMessage'])
        self.assertIn('--body=Pint clean\nthree tests added', self.calls('comment')[0])
        body = self.dbs()['issues']['5']['body']
        self.assertEqual(body, 'Goal.\n\n## Decisions\n- old\n- new one\n\n## Status\nwip')

    def test_later_notes_edit_the_one_checkpoint_comment(self):
        self.stop('claim 5\nnote 5: first')
        out = self.stop('note 5: second')
        self.assertIn('checkpoint comment 1 updated', out['systemMessage'])
        self.assertEqual(self.dbs()['comments'], {'1': {'issue': '5', 'body': 'second', 'revision': 2}})

    def test_checkpoint_edit_conflict_falls_back_to_a_new_comment(self):
        self.stop('claim 5\nnote 5: first')
        db = self.dbs()
        db['comments']['1']['revision'] = 9
        self.db.write_text(json.dumps(db))
        self.assertIn('checkpoint comment 2 added', self.stop('note 5: second')['systemMessage'])

    def test_append_creates_missing_section(self):
        self.stop('claim 5\nappend 5 ## Risks\n  - flaky CI')
        self.assertTrue(self.dbs()['issues']['5']['body'].endswith('## Status\nwip\n\n## Risks\n- flaky CI'))

    def test_resent_block_is_not_applied_twice(self):
        block = 'claim 5\nnote 5: once'
        self.stop(block)
        self.assertIsNone(self.stop(block))
        self.assertEqual(len(self.calls('comment')), 1)
        self.assertEqual(len(self.calls('claim')), 1)

    def test_done_completes_with_evidence(self):
        out = self.stop(f'claim 5\ndone 5 sha={self.sha[:9]} tests="pest --filter X" docs=README.md :: Fixed it')
        self.assertIn('done 5: completed', out['systemMessage'])
        call = self.calls('complete')[0]
        result = json.loads(next(a for a in call if a.startswith('--result='))[9:])
        self.assertEqual(result['commit'], self.sha[:9])
        self.assertEqual(result['tests'], {'command': 'pest --filter X', 'exit_code': 0})
        self.assertEqual(result['docs'], ['README.md'])
        self.assertIn('--token=tok5', call)
        self.assertEqual(self.dbs()['issues']['5']['state'], 'CLOSED')

    def test_done_refuses_unknown_or_off_branch_commit(self):
        self.stop('claim 5')
        self.assertIn('does not exist', self.stop('done 5 sha=deadbeef1 :: x')['reason'])
        self.assertIn('not on the current branch', self.stop(f'done 5 sha={self.side} :: x')['reason'])
        self.assertIn('needs sha=', self.stop('done 5 tests=x :: x')['reason'])
        self.assertIn('needs ":: <summary>"', self.stop(f'done 5 sha={self.sha}')['reason'])
        self.assertEqual(self.calls('complete'), [])

    def test_done_without_commit_needs_reason(self):
        out = self.stop('claim 5\ndone 5 sha="none: research only" tests="none: no code" docs="none: no docs" :: Findings filed')
        self.assertIn('done 5: completed', out['systemMessage'])

    def test_done_refuses_claim_made_outside_the_block(self):
        db = self.dbs()
        db['claims']['5'] = {'token': 'mcp', 'agent': 'claude:x:sess-1'}
        self.db.write_text(json.dumps(db))
        self.assertIn('claimed outside the block', self.stop(f'done 5 sha={self.sha} :: x')['reason'])
        self.assertIn('checkpoint comment 1 added', self.stop('note 5: allowed, held via MCP')['systemMessage'])

    def test_refusal_does_not_block_twice(self):
        out = self.stop('note 5: x', stop_hook_active=True)
        self.assertNotIn('decision', out)
        self.assertIn('refused', out['systemMessage'])

    def test_unknown_action_and_missing_id(self):
        self.assertIn('unknown action', self.stop('frobnicate 5')['reason'])
        self.assertIn('needs a task id', self.stop('note: x')['reason'])

    def test_results_reported_on_next_prompt_once(self):
        self.stop('claim 5')
        ctx = self.hook('prompt', prompt='next')['hookSpecificOutput']['additionalContext']
        self.assertIn('claimed 5', ctx)
        self.assertIsNone(self.hook('prompt', prompt='again'))

    def test_dry_run_writes_nothing(self):
        out = self.stop('claim 5\natlas orders: CSV export', env={'DIBS_BLOCK_DRY_RUN': '1'})
        self.assertIn('would claim', out['systemMessage'])
        self.assertEqual(self.calls('claim'), [])
        self.assertFalse(Path(self.env['DIBS_ATLAS_HINTS']).exists())

    def test_atlas_hint_is_queued(self):
        self.stop('atlas orders: added CSV export')
        hint = json.loads(Path(self.env['DIBS_ATLAS_HINTS']).read_text())
        self.assertEqual((hint['subsystem'], hint['change'], hint['head']), ('orders', 'added CSV export', self.sha))

    def test_no_block_writes_no_state(self):
        self.assertIsNone(self.hook('stop', last_assistant_message='plain reply'))
        self.assertFalse(Path(self.env['DIBS_BLOCK_STATE_DIR']).exists())

    def test_heartbeat_throttled_and_drops_dead_claims(self):
        self.stop('claim 5')
        self.hook('heartbeat', env={'DIBS_BLOCK_BEAT_SECONDS': '0'})
        self.hook('heartbeat', env={'DIBS_BLOCK_BEAT_SECONDS': '3600'})
        self.assertEqual(len(self.calls('heartbeat')), 1)
        db = self.dbs()
        del db['claims']['5']
        self.db.write_text(json.dumps(db))
        self.hook('heartbeat', env={'DIBS_BLOCK_BEAT_SECONDS': '0'})
        self.hook('heartbeat', env={'DIBS_BLOCK_BEAT_SECONDS': '0'})
        self.assertEqual(len(self.calls('heartbeat')), 2)

    def test_dibs_unreachable_reports_failure_without_crashing(self):
        out = self.stop('claim 5', env={'DIBS_CLI': '/nonexistent/cli'})
        self.assertIn('failed "claim 5"', out['reason'])

    def test_stop_gate_closes_claim_before_its_claim_check(self):
        msg = (f'## Result\nDone.\n\n## Status\nThis session: nothing left\nSafe to archive this session.\n\n'
               f'```dibs\nclaim 5\ndone 5 sha={self.sha} :: ok\n```')
        claims = f'{sys.executable} {Path(self.tmp.name) / "stub.py"} {self.db} todo:agent:claims'
        p = subprocess.run([str(GATE)], input=json.dumps({'session_id': 'sess-1', 'cwd': str(self.repo),
                           'last_assistant_message': msg}), capture_output=True, text=True,
                           env={**self.env, 'DIBS_CLAIMS_CMD': claims, 'STOP_GATE_STATE_DIR': str(Path(self.tmp.name) / 'g')})
        out = json.loads(p.stdout)
        self.assertNotIn('decision', out)
        self.assertIn('done 5: completed', out['systemMessage'])

    # --- [complete] line: same effect and validations as `done`, applied by the stop mode ---

    def msg(self, body, **kw):
        return self.hook('stop', last_assistant_message=body, **kw)

    def complete_line(self, task=5, evidence=None, notes='Fixed it'):
        evidence = evidence if evidence is not None else f'sha={self.sha[:9]} tests="pest --filter X" docs=README.md'
        return f'[complete {task} | {evidence} | {notes}]'

    def test_complete_line_completes_like_done(self):
        self.stop('claim 5')
        out = self.msg(f'All fixed.\n\n{self.complete_line()}\nAll planned work is done.')
        self.assertIn('done 5: completed', out['systemMessage'])
        call = self.calls('complete')[0]
        result = json.loads(next(a for a in call if a.startswith('--result='))[9:])
        self.assertEqual(result['commit'], self.sha[:9])
        self.assertEqual(result['tests'], {'command': 'pest --filter X', 'exit_code': 0})
        self.assertEqual(result['docs'], ['README.md'])
        self.assertIn('--token=tok5', call)
        self.assertEqual(self.dbs()['issues']['5']['state'], 'CLOSED')

    def test_complete_line_evidence_is_parsed_with_shlex(self):
        self.stop('claim 5')
        line = self.complete_line(evidence=f'sha={self.sha} tests="pest --filter \'A B\'" docs=a.md,b.md')
        self.msg(line)
        result = json.loads(next(a for a in self.calls('complete')[0] if a.startswith('--result='))[9:])
        self.assertEqual(result['tests']['command'], "pest --filter 'A B'")
        self.assertEqual(result['docs'], ['a.md', 'b.md'])

    def test_complete_line_with_none_reasons(self):
        self.stop('claim 5')
        line = self.complete_line(evidence='sha="none: research only" tests="none: no code" docs="none: no docs"', notes='Findings filed')
        self.assertIn('done 5: completed', self.msg(line)['systemMessage'])

    def test_complete_line_works_together_with_a_dibs_block_in_the_same_message(self):
        body = f'Done.\n\n```dibs\nclaim 5\nnote 5: wrapped up\n```\n{self.complete_line()}\nSafe to archive this session.'
        out = self.msg(body)
        self.assertIn('done 5: completed', out['systemMessage'])
        self.assertEqual(len(self.calls('comment')), 1)
        self.assertEqual(self.dbs()['issues']['5']['state'], 'CLOSED')

    def test_complete_line_for_a_task_this_session_does_not_hold_is_refused(self):
        out = self.msg(self.complete_line())
        self.assertEqual(out['decision'], 'block')
        self.assertIn('5', out['reason'])
        self.assertEqual(self.calls('complete'), [])

    def test_complete_line_refuses_bad_evidence_with_the_done_validations(self):
        self.stop('claim 5')
        cases = ((self.complete_line(evidence='sha=deadbeef1'), 'does not exist'),
                 (self.complete_line(evidence=f'sha={self.side}'), 'not on the current branch'),
                 (self.complete_line(evidence='tests=x'), 'sha='),
                 (self.complete_line(notes=''), 'summary'))
        for line, text in cases:
            with self.subTest(line=line):
                out = self.msg(line)
                self.assertEqual(out['decision'], 'block')
                self.assertIn(text, out['reason'])
        self.assertEqual(self.calls('complete'), [])
        self.assertEqual(self.dbs()['issues']['5']['state'], 'OPEN')

    def test_complete_line_refusal_blocks_once(self):
        self.stop('claim 5')
        out = self.msg(self.complete_line(evidence='sha=deadbeef1'), stop_hook_active=True)
        self.assertNotIn('decision', out)
        self.assertIn('refused', out['systemMessage'])

    def test_resent_complete_line_is_not_applied_twice(self):
        self.stop('claim 5')
        line = self.complete_line()
        self.msg(line)
        self.assertIsNone(self.msg(line))
        self.assertEqual(len(self.calls('complete')), 1)

    def test_complete_line_results_are_reported_on_the_next_prompt_once(self):
        self.stop('claim 5')
        self.msg(self.complete_line())
        ctx = self.hook('prompt', prompt='next')['hookSpecificOutput']['additionalContext']
        self.assertIn('done 5', ctx)
        self.assertIsNone(self.hook('prompt', prompt='again'))

    def test_fenced_inline_and_embedded_complete_lines_are_ignored(self):
        self.stop('claim 5')
        line = self.complete_line()
        for body in (f'```\n{line}\n```', f'Use `{line}` to finish.', f'Done: {line}', f'{line} and more', f'> {line}'):
            with self.subTest(body=body):
                self.assertIsNone(self.msg(body))
        self.assertEqual(self.calls('complete'), [])

    def test_malformed_complete_lines_never_crash(self):
        self.stop('claim 5')
        for body in ('[complete x | sha=1 | n]', '[complete 5 | sha=1]', '[complete 5 | sha="unterminated | n]', '[complete | a | b]'):
            with self.subTest(body=body):
                self.msg(body)
        self.assertEqual(self.calls('complete'), [])

    def test_complete_line_in_dry_run_writes_nothing(self):
        self.stop('claim 5')
        out = self.msg(self.complete_line(), env={'DIBS_BLOCK_DRY_RUN': '1'})
        self.assertIn('would', out['systemMessage'])
        self.assertEqual(self.calls('complete'), [])

    # --- the stop mode renews this session's claims even when the message has no actions ---

    def test_plain_stop_heartbeats_each_claim_this_session_made(self):
        self.stop('claim 5')
        before = len(self.calls('heartbeat'))
        self.assertIsNone(self.msg('Plain reply, nothing to apply.'))
        self.assertEqual(len(self.calls('heartbeat')), before + 1)
        self.assertEqual(self.calls('heartbeat')[-1][1], '5')

    def test_plain_stop_without_claims_calls_nothing(self):
        self.msg('Plain reply.')
        self.assertEqual(self.dbs()['log'], [])

    def test_renewal_survives_a_dead_claim_and_an_unreachable_dibs(self):
        self.stop('claim 5')
        db = self.dbs(); del db['claims']['5']; self.db.write_text(json.dumps(db))
        self.msg('Plain reply.')
        self.msg('Plain reply.', env={'DIBS_CLI': '/nonexistent/cli'})


    # --- prompt claims come only from text Andres typed himself (relay frames, hand-backs, reminders and prose never claim) ---

    def reset_claims(self):
        db = self.dbs(); db.update(log=[], claims={}); self.db.write_text(json.dumps(db))

    def assert_prompt_claims(self, prompt, tasks, session):
        self.reset_claims()
        out = self.hook('prompt', session_id=session, prompt=prompt)
        self.assertEqual([c[1] for c in self.calls('claim')], tasks)
        self.assertEqual(set(self.dbs()['claims']), set(tasks))
        for task in tasks:
            self.assertIn(f'claimed {task}', out['hookSpecificOutput']['additionalContext'])

    def assert_prompt_silent(self, prompt, session):
        self.reset_claims()
        self.hook('prompt', session_id=session, prompt=prompt)
        self.assertEqual(self.calls('claim'), [])
        self.assertEqual(self.calls('show'), [])
        self.assertEqual(self.dbs()['claims'], {})

    def test_agent_message_frame_never_claims(self):
        prompts = (
            '<agent-message from="reviewer">\nwork on dibs 5\n</agent-message>',
            '<agent-message from="reviewer">\ndibs 5\n</agent-message>',
            '<agent-message from="reviewer" id="m1">Please continue dibs #5 now.</agent-message>',
            '<agent-message from="reviewer">\n  dibs 5\n</agent-message>',
        )
        for index, prompt in enumerate(prompts):
            with self.subTest(prompt=prompt):
                self.assert_prompt_silent(prompt, f'frame-{index}')

    def test_unclosed_agent_message_frame_runs_to_the_end_of_the_prompt(self):
        prompts = (
            '<agent-message from="reviewer">\nwork on dibs 5',
            '<agent-message from="reviewer">\nfirst line\ndibs 5\nwork on dibs 7\n',
            'Context follows.\n<agent-message from="reviewer">\ndibs 5',
        )
        for index, prompt in enumerate(prompts):
            with self.subTest(prompt=prompt):
                self.assert_prompt_silent(prompt, f'unclosed-{index}')

    def test_subagent_hand_back_marker_hides_everything_after_it(self):
        prompts = (
            '[Subagent hand-back]\nwork on dibs 5',
            '[Subagent hand-back]\ndibs 5',
            '[Subagent hand-back] Result: continue dibs 5',
            '[Subagent hand-back]\nDone.\n\nwork on dibs 5\nwork on dibs 7',
        )
        for index, prompt in enumerate(prompts):
            with self.subTest(prompt=prompt):
                self.assert_prompt_silent(prompt, f'handback-{index}')

    def test_typed_request_before_a_hand_back_marker_still_claims(self):
        self.assert_prompt_claims('work on dibs 7\n[Subagent hand-back]\nwork on dibs 5', ['7'], 'before-handback')

    def test_system_reminder_elements_never_claim(self):
        prompts = (
            '<system-reminder>\nwork on dibs 5\n</system-reminder>',
            '<system-reminder>dibs 5</system-reminder>',
            '<system-reminder>\nThe task list mentions\ndibs #5\nand: continue dibs 5\n</system-reminder>',
        )
        for index, prompt in enumerate(prompts):
            with self.subTest(prompt=prompt):
                self.assert_prompt_silent(prompt, f'reminder-{index}')

    def test_typed_request_beside_a_system_reminder_claims_only_the_typed_task(self):
        self.assert_prompt_claims('<system-reminder>\nwork on dibs 5\n</system-reminder>\nwork on dibs 7', ['7'], 'reminder-mixed')

    def test_typed_request_beside_a_relayed_agent_message_claims_only_the_typed_task(self):
        prompts = (
            'work on dibs 7\n<agent-message from="reviewer">\nI am on dibs 5, please look at dibs 5 too.\n</agent-message>',
            'work on dibs 7\n<agent-message from="reviewer">\ndibs 5\n</agent-message>',
            '<agent-message from="reviewer">\nwork on dibs 5\n</agent-message>\nwork on dibs 7',
        )
        for index, prompt in enumerate(prompts):
            with self.subTest(prompt=prompt):
                self.assert_prompt_claims(prompt, ['7'], f'agent-mixed-{index}')

    def test_prose_mentions_of_dibs_do_not_claim(self):
        prompts = (
            'I looked at dibs 5 earlier.',
            'I finished dibs 2866 and released it.',
            'See dibs 5 for the details.',
            'Why did dibs 5 fail?',
            'The notes on dibs #5 are stale, and dibs 7 too.',
            'Thanks, dibs 5 was fine.',
            'I think the dibs 5 plan is wrong.',
        )
        for index, prompt in enumerate(prompts):
            with self.subTest(prompt=prompt):
                self.assert_prompt_silent(prompt, f'prose-{index}')

    def test_dibs_at_the_start_of_a_line_claims_with_or_without_hash(self):
        cases = (
            ('dibs 5', ['5']),
            ('dibs #5', ['5']),
            ('   dibs 5', ['5']),
            ('\tdibs #7', ['7']),
            ('Some intro.\ndibs 5', ['5']),
            ('Some intro.\n  dibs #7\nmore text', ['7']),
        )
        for index, (prompt, tasks) in enumerate(cases):
            with self.subTest(prompt=prompt):
                self.assert_prompt_claims(prompt, tasks, f'linestart-{index}')

    def test_dibs_after_a_claim_verb_claims(self):
        prompts = (
            'work on dibs 5 please',
            'please continue dibs 5',
            'continue dibs 5',
            'continue dibs #5',
            'claim dibs 5',
            'take dibs 5',
            'resume dibs 5',
            'start dibs 5',
            'pick up dibs 5',
            'finish dibs 5',
            'handle dibs 5',
            'do dibs 5',
        )
        for index, prompt in enumerate(prompts):
            with self.subTest(prompt=prompt):
                self.assert_prompt_claims(prompt, ['5'], f'verb-{index}')

    def test_claim_verb_request_after_quoted_peer_body_claims_only_that_task(self):
        self.assert_prompt_claims('> From reviewer: work on dibs 5\nNow work on dibs 7', ['7'], 'verb-after-quote')

    def test_slash_dibs_command_with_a_number_claims_nothing(self):
        self.assert_prompt_silent('/dibs 3 bugs in the parser', 'slash-dibs')


    def test_claim_verbs_match_whole_words_without_regard_to_case(self):
        for index, prompt in enumerate(('Continue dibs 5', 'Work on dibs 5', 'PICK UP dibs 5', 'Please Resume dibs #5')):
            with self.subTest(prompt=prompt):
                self.assert_prompt_claims(prompt, ['5'], f'verb-case-{index}')
        for index, prompt in enumerate(('I finished dibs 5.', 'He started dibs 5 yesterday', 'We handled dibs 5', 'Redo dibs 5')):
            with self.subTest(prompt=prompt):
                self.assert_prompt_silent(prompt, f'verb-word-{index}')

    def test_hand_back_marker_in_the_middle_of_a_line_hides_the_rest_of_the_line_and_all_later_text(self):
        self.assert_prompt_claims('work on dibs 7 [Subagent hand-back] work on dibs 5\nwork on dibs 5\ndibs 5', ['7'], 'midline-handback')


if __name__ == '__main__':
    unittest.main()
