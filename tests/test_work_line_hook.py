"""Work line protocol: dibs-block.py guard reads `[work ...]` lines from the transcript, claims, delivers rules by type,
denies changes without a claim, waits for the transcript. Only against a fake Dibs CLI, temp dirs and temp rule files."""
import importlib.util
import json
import os
from claude_agent_fixture import use_test_process_as_claude
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dibs_tracking_hook import STUB  # noqa: E402

HOOK = Path(__file__).resolve().parents[1] / 'ai/hooks/dibs-block.py'
LATE = 'This rule arrived after the call ran. Check that call and your earlier work in this session against it, and fix what it missed.'
TYPES = ('code', 'tests', 'docs', 'git', 'db', 'live-site', 'dibs', 'infra', 'research')
TYPE_KEYS = {'code': ['live-repo'], 'tests': ['test-file', 'test-run'], 'docs': ['md-edit', 'project-doc'],
             'git': ['git-commit', 'git-history', 'git-add-all', 'git-push'], 'db': ['db-cli'],
             'live-site': ['live-check', 'live-repo'],
             'dibs': ['dibs-create', 'dibs-revise', 'dibs-comment', 'dibs-claim', 'dibs-complete', 'dibs-release'],
             'infra': ['home-net', 'schedule', 'live-check'], 'research': []}
KEYS = sorted({k for v in TYPE_KEYS.values() for k in v})
KEY_ID = {k: 5000 + i for i, k in enumerate(KEYS)}
EXPORT = ''.join(f'## {i}@1 Rule: {k}\nTEXT-{k}\n' for k, i in KEY_ID.items())
NEW = '103'  # the fake CLI numbers new issues 100 + count of existing ones (5, 6, 7 are seeded)
OPEN = {'state': 'OPEN', 'body': '', 'revision': 1}
RETRY = 'Please retry the call.'
# Runs the hook below a short-lived process named `claude`, so the recorded agent pid is dead afterwards.
DEAD_AGENT = ('import ctypes, subprocess, sys\n'
              'ctypes.CDLL(None).prctl(15, b"claude", 0, 0, 0)\n'
              'p = subprocess.run(sys.argv[1:], input=sys.stdin.buffer.read(), capture_output=True)\n'
              'sys.stdout.buffer.write(p.stdout); sys.stderr.buffer.write(p.stderr); sys.exit(p.returncode)\n')


def text_entry(*texts):
    return {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': t} for t in texts]}}


def tool_entry(tid, name='Bash', inp=None):
    return {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': tid, 'name': name, 'input': inp or {}}]}}


class WorkBase(unittest.TestCase):
    def setUp(self):
        use_test_process_as_claude(self)
        self.tmp = tempfile.TemporaryDirectory(dir='/var/tmp')  # outside /tmp: /tmp edits are exempt
        self.addCleanup(self.tmp.cleanup)
        self.root = root = Path(self.tmp.name)
        self.repo = root / 'repo'
        self.repo.mkdir()
        subprocess.run(['git', '-C', str(self.repo), 'init', '-q', '-b', 'work-test'], check=True)
        (self.repo / 'changed.txt').write_text('wip')
        stub = root / 'stub.py'
        stub.write_text(STUB)
        self.db = root / 'db.json'
        self.db.write_text(json.dumps({'log': [], 'claims': {}, 'dropped': [], 'comments': {}, 'keys': {},
                                       'issues': {'5': {**OPEN, 'id': 5}, '7': {**OPEN, 'id': 7},
                                                  '6': {'id': 6, 'state': 'CLOSED', 'body': '', 'revision': 1}}}))
        (root / 'rules.md').write_text(EXPORT)
        (root / 'trig.json').write_text(json.dumps({k: [i] for k, i in KEY_ID.items()}))
        (root / 'xdg').mkdir()
        (root / 'home').mkdir()
        self.state = root / 'state'
        self.transcript = root / 'transcript.jsonl'
        self.transcript.write_text('')
        self.env = {**os.environ, 'DIBS_CLI': f'{sys.executable} {stub} {self.db}', 'DIBS_BLOCK_STATE_DIR': str(self.state),
                    'DIBS_AGENT_PID': str(os.getpid()), 'DIBS_ATLAS_SYNC': 'off', 'SESSIONEER_SELF': 'tester',
                    'XDG_RUNTIME_DIR': str(root / 'xdg'), 'HOME': str(root / 'home'),
                    'RULE_FILES': str(root / 'rules.md'), 'RULE_TRIGGERS': str(root / 'trig.json'),
                    'RULE_STATE_DIR': str(root / 'rstate'), 'RULE_PRIVATE_KEYS': str(root / 'nokeys.json'),
                    'SESSIONEER_BIN': str(root / 'no-sessioneer'), 'DIBS_WORK_WAIT_SECONDS': '0.3',
                    'LESSON_CACHE': str(root / 'lessons.json'), 'LESSON_REFRESH': 'off'}
        self.n = 0

    def dbs(self):
        return json.loads(self.db.read_text())

    def update_db(self, **changes):
        db = self.dbs(); db.update(changes); self.db.write_text(json.dumps(db))

    def calls(self, command):
        return [c for c in self.dbs()['log'] if c[0] == command]

    def wait_for_recovery(self):
        deadline = time.monotonic() + 5
        while not (self.state / 'recover.msg').exists() and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertTrue((self.state / 'recover.msg').exists(), 'recovery worker did not finish')

    def write_transcript(self, *entries, append=False):
        with open(self.transcript, 'a' if append else 'w') as f:
            for e in entries:
                f.write(json.dumps(e) + '\n')

    def say(self, *texts, append=False):
        """One assistant turn: the texts, then a tool_use. Returns the tool_use id to pass to the guard."""
        self.n += 1
        tid = f'toolu_{self.n}'
        self.write_transcript(text_entry(*texts), tool_entry(tid), append=append)
        return tid

    def payload(self, tool, inp, tid, **extra):
        return {'session_id': 'sess-1', 'cwd': str(self.repo), 'transcript_path': str(self.transcript),
                'tool_name': tool, 'tool_input': inp, 'tool_use_id': tid, **extra}

    def run_guard(self, tool, inp, tid='toolu_1', env=None, **extra):
        p = subprocess.run([sys.executable, str(HOOK), 'guard'], input=json.dumps(self.payload(tool, inp, tid, **extra)),
                           text=True, capture_output=True, env={**self.env, **(env or {})})
        self.assertEqual(p.returncode, 0, p.stderr)
        try:
            return json.loads(p.stdout) if p.stdout.strip() else None
        except json.JSONDecodeError:
            self.fail(f'Non-JSON hook stdout: {p.stdout!r}')

    def hook(self, mode, env=None, **data):
        p = subprocess.run([sys.executable, str(HOOK), mode], input=json.dumps({'session_id': 'sess-1', 'cwd': str(self.repo), **data}),
                           text=True, capture_output=True, env={**self.env, **(env or {})})
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout) if p.stdout.strip() else None

    def read(self, tid='toolu_1', **kw):
        return self.run_guard('Read', {'file_path': str(self.repo / 'changed.txt')}, tid, **kw)

    def touch(self, tid='toolu_1', **kw):
        return self.run_guard('Bash', {'command': 'touch f'}, tid, **kw)

    def edit(self, tid='toolu_1', **kw):
        return self.run_guard('Edit', {'file_path': str(self.repo / 'changed.txt')}, tid, **kw)

    def ev(self, out):
        return out.get('hookSpecificOutput', {})

    def assert_denied(self, out):
        self.assertIsNotNone(out)
        self.assertEqual(self.ev(out)['permissionDecision'], 'deny')
        return self.ev(out)['permissionDecisionReason']

    def assert_not_denied(self, out):
        if out:
            self.assertNotEqual(self.ev(out).get('permissionDecision'), 'deny')

    def assert_nothing_happened(self):
        self.assertEqual(self.calls('claim'), [])
        self.assertEqual(self.calls('create'), [])
        self.assertEqual(self.dbs()['claims'], {})

    def assert_made_from_line(self, description):
        create = ' '.join(self.calls('create')[0])
        self.assertIn(description, create)
        self.assertNotIn('Auto-tracked', create)

    def held(self):
        return set(self.dbs()['claims'])

    def assert_untouched(self):
        """No task created, claimed, commented on or completed."""
        for command in ('create', 'claim', 'comment', 'complete'):
            self.assertEqual(self.calls(command), [], command)

    def assert_undeclared_denial(self, out):
        """Denied because nothing declares the work, not because rules are being shown."""
        reason = self.assert_denied(out)
        self.assertRegex(reason, r'\[work[^\]\n]*\bnone\b')
        self.assertNotIn(RETRY, reason)
        return reason

    def assert_untracked_allow(self, out):
        """Allowed with the notice that changes need no task until the next prompt."""
        self.assertIsNotNone(out)
        event = self.ev(out)
        self.assertEqual((event['hookEventName'], event['permissionDecision']), ('PreToolUse', 'allow'))
        context = event['additionalContext']
        self.assertIn('next prompt', context.lower())
        self.assertIn('task', context.lower())
        self.assertNotIn('Capability token', context)
        return context

    def assert_third_change_allowed(self, out):
        self.assertIsNotNone(out)
        event = self.ev(out)
        self.assertEqual((event['hookEventName'], event['permissionDecision']), ('PreToolUse', 'allow'))
        self.assertIn('Dibs', out['systemMessage'])
        self.assertTrue(event['additionalContext'].strip())
        self.assertNotIn('Capability token', event['additionalContext'])

    def undeclared_change(self, tid, **kw):
        """Two denials, then the third change is let through."""
        self.assert_undeclared_denial(self.touch(tid, **kw))
        self.assert_undeclared_denial(self.touch(tid, **kw))
        out = self.touch(tid, **kw)
        self.assert_third_change_allowed(out)
        return out

    def use_transcript(self, name):
        self.transcript = self.root / f'{name}.jsonl'
        self.transcript.write_text('')


class ReviewRegressionTest(WorkBase):
    def test_same_call_rule_injection_cannot_bypass_first_mutation_hold(self):
        ids = [740, 741, 742]
        (self.root / 'rules.md').write_text(''.join(f'## {i}@1 Rule: test\nTEXT-{i}\n' for i in ids))
        (self.root / 'trig.json').write_text(json.dumps({'test-file': ids, 'test-run': ids}))
        tid = self.say('[work 5 | tests | tests]')
        inp = {'command': 'pytest; touch f'}
        event = {**self.payload('Bash', inp, tid), 'hook_event_name': 'PreToolUse'}
        rule_hook = HOOK.parent / 'rule-inject.py'
        proc = subprocess.run([sys.executable, str(rule_hook)], input=json.dumps(event),
                              text=True, capture_output=True, env=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('TEXT-740', proc.stdout)
        reason = self.assert_denied(self.run_guard('Bash', inp, tid))
        for rule_id in ids:
            self.assertIn(f'TEXT-{rule_id}', reason)
        self.assertIn('retry', reason.lower())
        self.assertNotIn(LATE, reason)
        self.assertEqual(self.held(), {'5'})

    def test_refused_work_line_does_not_starve_corrected_line(self):
        tid = self.say('[work 6 | closed | research]')
        self.assert_not_denied(self.read(tid))
        self.assertEqual(self.held(), set())
        tid = self.say('[work 5 | corrected | research]', append=True)
        self.assert_not_denied(self.touch(tid))
        self.assertEqual(self.held(), {'5'})

    def test_four_backtick_fence_with_inner_triples_never_claims(self):
        tid = self.say('````markdown\n```text\n[work 5 | example only | research]\n```\n````')
        self.assertIsNone(self.read(tid))
        self.assert_nothing_happened()

    def test_delayed_unclaimed_read_without_work_is_silent_and_makes_no_cli_calls(self):
        tid = 'toolu_delayed'
        timer = threading.Timer(0.1, lambda: self.write_transcript(text_entry('Ordinary read.'), tool_entry(tid)))
        timer.start()
        self.addCleanup(timer.join)
        self.assertIsNone(self.read(tid))
        self.assertEqual(self.dbs()['log'], [])


class ExternalMcpClaimRegressionTest(WorkBase):
    # Intent: a claim capability returned to this assistant proves ownership even with a legacy label;
    # shared process identity and untrusted or unsuccessful tool results do not.
    def seed_external(self, token='external-token', pid=None):
        claims = {'5': {'token': token, 'agent': 'parser worker', 'pid': os.getpid() if pid is None else pid}}
        self.update_db(claims=claims)
        return claims

    def claim_entries(self, token='external-token', request_id='claim-5', response_id=None,
                      is_error=False, batch=False, content_blocks=True):
        arguments = {'agentName': 'parser worker', 'issueIds' if batch else 'issueId': [5] if batch else 5}
        request = tool_entry(request_id, 'mcp__dibs__todo_claim', arguments)
        result = {'issueId': 5, 'capabilityToken': token, 'claimId': 51, 'isVerifiedLive': True}
        if batch:
            result = {'items': [{'index': 0, **result}], 'succeeded': 1, 'failed': 0}
        content = json.dumps(result)
        if content_blocks:
            content = [{'type': 'text', 'text': content}]
        response = {'type': 'user', 'message': {'role': 'user', 'content': [
            {'type': 'tool_result', 'tool_use_id': response_id or request_id,
             'content': content, 'is_error': is_error}]}}
        return request, response

    def assert_external_not_adopted(self):
        self.assertEqual(self.calls('claim'), [])
        self.assertEqual(self.calls('create'), [])
        if (self.state / 'sess-1.json').exists():
            self.assertNotIn('5', json.loads((self.state / 'sess-1.json').read_text()).get('claims', {}))

    def test_native_successful_claim_with_legacy_label_allows_changes_without_a_work_line(self):
        claims = self.seed_external()
        self.write_transcript(*self.claim_entries(), tool_entry('toolu_edit'))
        self.assert_not_denied(self.touch('toolu_edit'))
        self.assertEqual(self.dbs()['claims'], claims)
        self.assert_external_not_adopted()
        heartbeat = self.calls('heartbeat')
        self.assertTrue(heartbeat)
        self.assertIn('--token=external-token', heartbeat[0])
        self.assertIn(f'--pid={os.getpid()}', heartbeat[0])

    def test_native_batch_claim_result_with_plain_content_allows_changes(self):
        self.seed_external()
        self.write_transcript(*self.claim_entries(batch=True, content_blocks=False), tool_entry('toolu_edit'))
        self.assert_not_denied(self.edit('toolu_edit'))
        self.assert_external_not_adopted()

    def test_work_line_for_native_external_claim_delivers_rules_holds_once_and_never_reclaims(self):
        claims = self.seed_external()
        self.write_transcript(*self.claim_entries(), text_entry('[work 5 | Verify parser | tests]'), tool_entry('toolu_edit'))
        reason = self.assert_denied(self.touch('toolu_edit'))
        self.assertIn('TEXT-test-file', reason)
        self.assertIn('TEXT-test-run', reason)
        self.assertIn(RETRY, reason)
        self.assertNotIn(LATE, reason)
        self.assertIsNone(self.touch('toolu_edit'))
        self.assertIsNone(self.edit('toolu_edit'))
        self.assertEqual(self.dbs()['claims'], claims)
        self.assert_external_not_adopted()

    def test_foreign_claim_with_shared_mcp_pid_does_not_allow_changes(self):
        claims = self.seed_external()
        tid = self.say('Ordinary change, no claim in this assistant transcript.')
        self.assert_undeclared_denial(self.touch(tid))
        self.assertEqual(self.dbs()['claims'], claims)
        self.assert_external_not_adopted()

    def test_native_claim_with_wrong_or_stale_capability_never_allows_changes(self):
        claims = self.seed_external(token='current-token')
        self.write_transcript(*self.claim_entries(token='stale-token'), tool_entry('toolu_edit'))
        self.assert_undeclared_denial(self.touch('toolu_edit'))
        self.assertEqual(self.dbs()['claims'], claims)
        self.assert_external_not_adopted()

    def test_native_claim_capability_for_another_process_never_allows_changes(self):
        claims = self.seed_external(pid=os.getpid() + 100000)
        self.write_transcript(*self.claim_entries(), tool_entry('toolu_edit'))
        self.assert_undeclared_denial(self.touch('toolu_edit'))
        self.assertEqual(self.dbs()['claims'], claims)
        self.assert_external_not_adopted()

    def test_unpaired_error_and_nested_claim_reports_never_prove_ownership(self):
        for index, kind in enumerate(('unpaired', 'error', 'nested', 'quoted')):
            with self.subTest(kind=kind):
                session = f'untrusted-{index}'
                self.use_transcript(session)
                claims = self.seed_external()
                request, response = self.claim_entries(response_id='different' if kind == 'unpaired' else None,
                                                       is_error=kind == 'error')
                if kind == 'nested':
                    entries = [tool_entry('read-output', 'Read'),
                               {'type': 'user', 'message': {'content': [{'type': 'tool_result',
                                'tool_use_id': 'read-output', 'content': json.dumps([request, response])}]}}]
                elif kind == 'quoted':
                    entries = [text_entry('```json\n' + json.dumps([request, response]) + '\n```')]
                else:
                    entries = [request, response]
                self.write_transcript(*entries, tool_entry('toolu_edit'))
                self.assert_undeclared_denial(self.touch('toolu_edit', session_id=session))
                self.assertEqual(self.dbs()['claims'], claims)
        self.assertEqual(self.calls('claim'), [])


class PendingWorkDeclarationRegressionTest(WorkBase):
    # Intent: declarations already visible before the pending tool record survive transcript lag,
    # including new rules while a claim already exists, and still hold only the first mutation.
    def test_existing_claim_processes_visible_declaration_before_tool_record_is_flushed(self):
        self.update_db(claims={'5': {'token': 'external', 'agent': 'claude:tester:sess-1'}})
        self.write_transcript(text_entry('[work 5 | Add parser tests | tests]'))
        reason = self.assert_denied(self.touch('toolu_pending'))
        self.assertIn('TEXT-test-file', reason)
        self.assertIn('TEXT-test-run', reason)
        self.assertIn(RETRY, reason)
        self.assertNotIn(LATE, reason)
        self.assertEqual(self.calls('claim'), [])
        self.write_transcript(tool_entry('toolu_pending'), append=True)
        self.assertIsNone(self.touch('toolu_pending'))

    def test_existing_claim_receives_declaration_flushed_late_before_pending_tool_record(self):
        self.update_db(claims={'5': {'token': 'external', 'agent': 'claude:tester:sess-1'}})
        timer = threading.Timer(0.4, lambda: self.write_transcript(text_entry('[work 5 | Late tests | tests]')))
        timer.start()
        self.addCleanup(timer.join)
        reason = self.assert_denied(self.touch('toolu_late_pending', env={'DIBS_WORK_WAIT_SECONDS': '1.5'}))
        self.assertIn('TEXT-test-file', reason)
        self.assertIn(RETRY, reason)
        self.assertEqual(self.calls('claim'), [])
        self.write_transcript(tool_entry('toolu_late_pending'), append=True)
        self.assertIsNone(self.touch('toolu_late_pending'))


class WorkLineClaimTest(WorkBase):
    # intent: contract 1, id and new lines are processed by the guard in the same hook call, once, in order.
    def test_id_line_on_a_read_claims_allows_and_delivers_rules_with_late_notice(self):
        tid = self.say('Starting.', '[work 5 | Fix the parser | code]')
        out = self.read(tid)
        event = self.ev(out)
        self.assertEqual((event['hookEventName'], event['permissionDecision']), ('PreToolUse', 'allow'))
        ctx = event['additionalContext']
        self.assertIn('5', ctx)
        self.assertIn('TEXT-live-repo', ctx)
        self.assertTrue(ctx.endswith(LATE))
        self.assertEqual(self.held(), {'5'})
        claim = self.calls('claim')
        self.assertEqual(len(claim), 1)
        self.assertIn('--path=' + str(self.repo), claim[0])
        self.assertIn('--agent=claude:tester:sess-1', claim[0])
        self.assertEqual(self.calls('create'), [])
        crumb = json.loads((self.state / 'sess-1.json').read_text())['breadcrumb']
        self.assertEqual((crumb['cwd'], crumb['branch'], crumb['pid']), (str(self.repo), 'work-test', os.getpid()))

    def test_new_line_creates_a_temporary_task_titled_with_the_description_and_claims_it(self):
        tid = self.say('[work new | Rework the importer | code+tests]')
        out = self.read(tid)
        self.assertIn(NEW, self.ev(out)['additionalContext'])
        token = json.loads((self.state / 'sess-1.json').read_text())['claims'][str(NEW)]
        self.assertIn('Capability token for MCP calls on this claim', self.ev(out)['additionalContext'])
        self.assertIn(token, self.ev(out)['additionalContext'])
        create = self.calls('create')
        self.assertEqual(len(create), 1)
        self.assertIn('--temporary', create[0])
        joined = ' '.join(create[0])
        self.assertIn('Rework the importer', joined)
        self.assertNotIn('Auto-tracked', joined)
        self.assertIn(str(self.repo), joined)
        self.assertIn('code+tests', joined)
        self.assertTrue(any(a.startswith('--idempotency-key=') for a in create[0]))
        self.assertTrue(self.dbs()['issues'][NEW]['temporary'])
        self.assertEqual(self.held(), {NEW})
        self.assertIn('--path=' + str(self.repo), self.calls('claim')[0])

    def test_combined_types_deliver_the_union_of_rules_once(self):
        tid = self.say('[work 5 | Mixed | code+tests+live-site]')
        ctx = self.ev(self.read(tid))['additionalContext']
        for key in ('live-repo', 'test-file', 'test-run', 'live-check'):
            self.assertEqual(ctx.count(f'TEXT-{key}'), 1, key)
        self.assertNotIn('TEXT-db-cli', ctx)

    def test_every_valid_type_is_accepted(self):
        for index, kind in enumerate(TYPES):
            with self.subTest(kind=kind):
                self.say(f'[work new | Task {index} | {kind}]', append=index > 0)
                self.read(f'toolu_{index + 1}')
                self.assertEqual(len(self.calls('create')), index + 1)

    def test_line_with_trailing_whitespace_in_the_middle_of_prose_fires(self):
        tid = self.say('Some intro.\n\n[work 5 | Fix it | code]   \n\nMore prose.')
        self.read(tid)
        self.assertEqual(self.held(), {'5'})

    def test_line_in_an_earlier_text_block_of_the_same_turn_fires(self):
        self.write_transcript(text_entry('thinking out loud'), text_entry('[work 5 | Fix | code]'), tool_entry('toolu_9'))
        self.read('toolu_9')
        self.assertEqual(self.held(), {'5'})

    def test_closed_or_unknown_task_is_refused_without_crashing(self):
        for task in ('6', '999'):
            with self.subTest(task=task):
                tid = self.say(f'[work {task} | Nope | code]')
                self.assert_not_denied(self.read(tid))
                self.assertEqual(self.dbs()['claims'], {})

    def test_already_held_task_is_not_claimed_twice(self):
        self.update_db(claims={'5': {'token': 'tok5', 'agent': 'claude:tester:sess-1'}})
        tid = self.say('[work 5 | Again | code]')
        self.assert_not_denied(self.read(tid))
        self.assertEqual(self.calls('claim'), [])

    def test_lines_are_processed_in_transcript_order(self):
        tid = self.say('[work 5 | First | docs]', '[work new | Second | research]')
        self.read(tid)
        names = [c[0] for c in self.dbs()['log'] if c[0] in ('claim', 'create')]
        self.assertEqual(names, ['claim', 'create', 'claim'])
        self.assertEqual(self.held(), {'5', NEW})

    def test_a_line_is_never_processed_twice_and_new_lines_are_picked_up(self):
        tid = self.say('[work new | Once | research]')
        self.read(tid)
        self.read(tid)
        self.edit(tid)
        self.assertEqual((len(self.calls('create')), len(self.calls('claim'))), (1, 1))
        tid2 = self.say('[work 5 | Later | research]', append=True)
        self.read(tid2)
        self.assertEqual(self.held(), {NEW, '5'})
        self.assertEqual(len(self.calls('claim')), 2)

    def test_replay_after_state_loss_does_not_create_a_second_task(self):
        tid = self.say('[work new | Replayed | research]')
        self.read(tid)
        self.update_db(claims={})
        for f in self.state.glob('*.json'):
            f.unlink()
        self.read(tid)
        self.assertEqual(len(self.dbs()['issues']) - 3, 1)
        keys = [next(a for a in c if a.startswith('--idempotency-key=')) for c in self.calls('create')]
        self.assertEqual(len(set(keys)), 1)

    def test_lost_create_response_for_a_new_line_retries_the_same_key_without_duplicate(self):
        self.update_db(lose_create_response_once=True)
        tid = self.say('[work new | Lost reply | research]')
        self.assert_not_denied(self.touch(tid))
        self.assertEqual(self.held(), set())
        self.assert_not_denied(self.touch(tid))
        keys = [next(a for a in c if a.startswith('--idempotency-key=')) for c in self.calls('create')]
        self.assertEqual((len(keys), len(set(keys))), (2, 1))
        self.assertEqual(len(self.dbs()['issues']) - 3, 1)
        self.assertEqual(self.held(), {NEW})

    def test_two_new_lines_get_different_idempotency_keys(self):
        tid = self.say('[work new | One | research]', '[work new | Two | research]')
        self.read(tid)
        self.assertEqual(len(self.calls('create')), 2)
        keys = [next(a for a in c if a.startswith('--idempotency-key=')) for c in self.calls('create')]
        self.assertEqual(len(set(keys)), 2)

    def test_dry_run_does_nothing(self):
        tid = self.say('[work new | Dry | code]')
        self.assertIsNone(self.touch(tid, env={'DIBS_BLOCK_DRY_RUN': '1'}))
        self.assertEqual(self.dbs()['log'], [])


class WorkLineParsingTest(WorkBase):
    # intent: contract 1, only a bare line in an assistant text block outside code fences fires; reads then stay silent.
    def silent(self, *texts, entries=None):
        if entries is not None:
            self.write_transcript(*entries, tool_entry('toolu_1'))
        else:
            self.say(*texts)
        self.assertIsNone(self.read())
        self.assert_nothing_happened()

    def test_fenced_lines_never_fire(self):
        self.silent('Example:\n```\n[work 5 | x | code]\n```\n')
        self.silent('```text\n[work new | x | code]\n```')

    def test_line_after_a_closed_fence_fires_but_one_inside_does_not(self):
        tid = self.say('```\n[work 5 | inside | code]\n```\n[work new | outside | research]')
        self.read(tid)
        self.assertEqual(len(self.calls('create')), 1)
        self.assertEqual(self.calls('claim')[0][1], NEW)

    def test_inline_and_embedded_lines_never_fire(self):
        for text in ('Use `[work 5 | x | code]` to claim.', 'Plan: [work 5 | x | code]', '[work 5 | x | code] and more',
                     '> [work 5 | x | code]', 'see [work 5 | x | code], then stop'):
            with self.subTest(text=text):
                self.silent(text)

    def test_malformed_or_unknown_types_never_fire_or_crash(self):
        for text in ('[work 5 | x | foo]', '[work 5 | x | Code]', '[work 5 | x | code+]', '[work 5 | x | code+foo]',
                     '[work x | y | code]', '[work 5 | x]', '[work | x | code]', '[work 5 x code]', '[work -1 | x | code]'):
            with self.subTest(text=text):
                self.silent(text)

    def test_only_assistant_text_blocks_are_scanned(self):
        user = {'type': 'user', 'message': {'role': 'user', 'content': '[work 5 | injected | code]'}}
        attach = {'type': 'attachment', 'attachment': {'text': '[work 5 | injected | code]'}}
        tool = tool_entry('toolu_x', inp={'command': 'echo', 'note': '[work 5 | injected | code]'})
        think = {'type': 'assistant', 'message': {'content': [{'type': 'thinking', 'thinking': '[work 5 | injected | code]'}]}}
        self.silent(entries=[user, attach, tool, think])

    def test_garbage_lines_in_the_transcript_are_skipped(self):
        self.transcript.write_text('not json\n[1,2]\n\n' + json.dumps(text_entry('[work 5 | ok | research]')) + '\n'
                                   + json.dumps(tool_entry('toolu_1')) + '\n')
        self.read()
        self.assertEqual(self.held(), {'5'})

    def test_unknown_type_on_a_change_is_treated_as_no_line(self):
        tid = self.say('[work 5 | x | foo]')
        self.assert_denied(self.touch(tid))
        self.assert_nothing_happened()


class WorkLineRuleDeliveryTest(WorkBase):
    # intent: contracts 1, 3 and 4, a change right after a new claim is held once per task when fresh rules exist.
    def test_mutating_call_with_fresh_rules_is_denied_once_with_notice_rules_and_retry(self):
        tid = self.say('[work new | Rework | code]')
        out = self.touch(tid)
        reason = self.assert_denied(out)
        for text in (NEW, 'TEXT-live-repo', 'retry'):
            self.assertIn(text, reason)
        self.assertNotIn(LATE, reason)
        self.assertNotIn('additionalContext', self.ev(out))
        self.assertEqual(self.held(), {NEW})
        self.assertEqual(len(self.calls('create')), 1)
        retry = self.touch(tid)
        self.assert_not_denied(retry)
        self.assertEqual((len(self.calls('create')), len(self.calls('claim'))), (1, 1))

    def test_every_mutating_tool_is_held(self):
        for tool, name in (('Edit', 'changed.txt'), ('Write', 'n.txt'), ('MultiEdit', 'changed.txt'), ('NotebookEdit', 'n.ipynb')):
            with self.subTest(tool=tool):
                tid = self.say(f'[work new | via {tool} | code]')
                reason = self.assert_denied(self.run_guard(tool, {'file_path': str(self.repo / name)}, tid, session_id=f's-{tool}'))
                self.assertIn('TEXT-live-repo', reason)

    def test_hold_happens_once_per_task_but_again_for_a_new_task(self):
        tid = self.say('[work 5 | One | code]')
        self.assert_denied(self.touch(tid))
        tid2 = self.say('[work 5 | Same task, other type | tests]', append=True)
        self.assert_not_denied(self.touch(tid2))
        tid3 = self.say('[work 7 | Other task | docs]', append=True)
        reason = self.assert_denied(self.touch(tid3))
        self.assertIn('TEXT-md-edit', reason)
        self.assertIn('7', reason)

    def test_rules_already_delivered_mean_no_hold(self):
        tid = self.say('[work 5 | Read first | code]')
        self.assertIn('TEXT-live-repo', self.ev(self.read(tid))['additionalContext'])
        tid2 = self.say('[work 7 | Now change | code]', append=True)
        out = self.touch(tid2)
        self.assert_not_denied(out)
        self.assertEqual(self.held(), {'5', '7'})
        self.assertIn('7', self.ev(out)['additionalContext'])
        self.assertNotIn('TEXT-live-repo', self.ev(out)['additionalContext'])

    def test_type_without_rules_is_allowed_with_the_claim_notice_and_no_late_notice(self):
        tid = self.say('[work new | Look around | research]')
        out = self.touch(tid)
        self.assert_not_denied(out)
        ctx = self.ev(out)['additionalContext']
        self.assertIn(NEW, ctx)
        self.assertNotIn(LATE, ctx)
        self.assert_made_from_line('Look around')
        self.assertNotIn('TEXT-', ctx)

    def test_each_type_delivers_exactly_its_keys(self):
        for kind in TYPES:
            with self.subTest(kind=kind):
                tid = self.say(f'[work new | t {kind} | {kind}]')
                out = self.read(tid, session_id=f'ty-{kind}')
                ctx = self.ev(out)['additionalContext']
                self.assertEqual({k for k in KEYS if f'TEXT-{k}' in ctx}, set(TYPE_KEYS[kind]))

    def test_read_only_bash_with_a_line_is_allowed_with_context(self):
        tid = self.say('[work 5 | Inspect | git]')
        out = self.run_guard('Bash', {'command': 'git status'}, tid)
        self.assertEqual(self.ev(out).get('permissionDecision'), 'allow')
        self.assertIn('TEXT-git-commit', self.ev(out)['additionalContext'])

    def test_mcp_tool_with_a_line_is_allowed(self):
        tid = self.say('[work 5 | Ask dibs | dibs]')
        out = self.run_guard('mcp__dibs__todo_show', {'ids': [5]}, tid)
        self.assertEqual(self.ev(out).get('permissionDecision'), 'allow')

    def test_scratch_path_edit_is_not_held(self):
        tid = self.say('[work 5 | Scratch | code]')
        out = self.run_guard('Write', {'file_path': '/tmp/scratch-xyz.txt'}, tid)
        self.assert_not_denied(out)

    def test_rule_delivery_is_shared_with_rule_inject(self):
        tid = self.say('[work 5 | Commit | git]')
        self.read(tid)
        # the guard marked them delivered, so rule-inject has nothing left to send for a commit
        rule_inject = Path(HOOK).with_name('rule-inject.py')
        p = subprocess.run([str(rule_inject)], text=True, capture_output=True, env=self.env,
                           input=json.dumps({'session_id': 'sess-1', 'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
                                             'tool_input': {'command': 'git commit -m x'}}))
        self.assertEqual(p.stdout.strip(), '')


class WorkLineWaitTest(WorkBase):
    # intent: contract 0, wait for the tool_use_id to land in the transcript, only without a claim, bounded by the cap.
    def popen(self, tool, inp, tid, env=None):
        return subprocess.Popen([sys.executable, str(HOOK), 'guard'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env={**self.env, **(env or {})})

    def finish(self, proc, tool, inp, tid):
        out, err = proc.communicate(json.dumps(self.payload(tool, inp, tid)), timeout=20)
        self.assertEqual(proc.returncode, 0, err)
        return json.loads(out) if out.strip() else None

    def test_waits_for_a_late_transcript_and_then_sees_the_line(self):
        entries = [text_entry('[work new | Late | research]'), tool_entry('toolu_late')]

        def writer():
            time.sleep(0.4)
            self.transcript.write_text(''.join(json.dumps(e) + '\n' for e in entries))
        thread = threading.Thread(target=writer)
        env = {'DIBS_WORK_WAIT_SECONDS': '3'}
        start = time.time()
        proc = self.popen('Bash', {'command': 'touch f'}, 'toolu_late', env)
        thread.start()
        out = self.finish(proc, 'Bash', {'command': 'touch f'}, 'toolu_late')
        thread.join()
        self.assertLess(time.time() - start, 2.8)
        self.assert_not_denied(out)
        self.assertEqual(self.held(), {NEW})
        self.assert_made_from_line('Late')

    def test_a_transcript_that_already_has_the_entries_does_not_wait(self):
        tid = self.say('[work new | Ready | research]')
        start = time.time()
        self.touch(tid, env={'DIBS_WORK_WAIT_SECONDS': '10'})
        self.assertLess(time.time() - start, 4)
        self.assertEqual(self.held(), {NEW})
        self.assert_made_from_line('Ready')

    def test_a_held_claim_skips_the_wait(self):
        self.update_db(claims={'5': {'token': 'tok5', 'agent': 'claude:tester:sess-1'}})
        self.write_transcript(text_entry('nothing'))
        start = time.time()
        self.assertIsNone(self.touch('toolu_never', env={'DIBS_WORK_WAIT_SECONDS': '10'}))
        self.assertLess(time.time() - start, 4)

    def test_without_the_entry_it_waits_the_cap_then_scans_what_is_there(self):
        self.write_transcript(text_entry('[work new | Present | research]'), tool_entry('toolu_other'))
        start = time.time()
        self.touch('toolu_missing', env={'DIBS_WORK_WAIT_SECONDS': '0.6'})
        elapsed = time.time() - start
        self.assertGreaterEqual(elapsed, 0.55)
        self.assertLess(elapsed, 5)
        self.assertEqual(self.held(), {NEW})
        self.assert_made_from_line('Present')

    def test_missing_tool_use_id_scans_after_the_cap(self):
        self.write_transcript(text_entry('[work new | NoId | research]'), tool_entry('toolu_other'))
        p = subprocess.run([sys.executable, str(HOOK), 'guard'], text=True, capture_output=True, env=self.env,
                           input=json.dumps({'session_id': 'sess-1', 'cwd': str(self.repo), 'transcript_path': str(self.transcript),
                                             'tool_name': 'Bash', 'tool_input': {'command': 'touch f'}}))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.held(), {NEW})
        self.assert_made_from_line('NoId')

    def test_missing_unreadable_or_directory_transcript_means_no_line(self):
        for path in (None, str(self.root / 'nope.jsonl'), str(self.root)):
            with self.subTest(path=path):
                data = self.payload('Bash', {'command': 'touch f'}, 'toolu_1', session_id=f'tr-{path}')
                data.pop('transcript_path')
                if path:
                    data['transcript_path'] = path
                p = subprocess.run([sys.executable, str(HOOK), 'guard'], text=True, capture_output=True, env=self.env,
                                   input=json.dumps(data))
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(json.loads(p.stdout)['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assert_nothing_happened()


class DenyWithoutClaimTest(WorkBase):
    # intent: contract 2, changes without a claim or work line are denied with an actionable reason, reads never.
    def silent_transcript(self):
        return self.say('Just thinking.')

    def test_change_is_denied_with_the_line_to_output_and_the_types(self):
        reason = self.assert_denied(self.touch(self.silent_transcript()))
        self.assertIn('[work', reason)
        self.assertIn('own line', reason)
        self.assertIn('code fence', reason)
        for kind in TYPES:
            self.assertIn(kind, reason)
        self.assert_nothing_happened()

    def test_both_denials_name_none_and_say_which_declaration_to_choose(self):
        tid = self.silent_transcript()
        for attempt in (1, 2):
            with self.subTest(attempt=attempt):
                reason = self.assert_undeclared_denial(self.touch(tid))
                self.assertRegex(reason, r'\[work[^\]\n]*\bnew\b')
                for word in ('reuse', 'claimed', 'related', 'small', 'significant'):
                    self.assertIn(word, reason.lower())
                for kind in TYPES:
                    self.assertIn(kind, reason)
        self.assert_untouched()

    def test_every_edit_tool_is_denied_without_a_claim(self):
        tid = self.silent_transcript()
        for tool in ('Edit', 'Write', 'MultiEdit', 'NotebookEdit'):
            with self.subTest(tool=tool):
                self.assert_denied(self.run_guard(tool, {'file_path': str(self.repo / 'changed.txt')}, tid,
                                                  session_id=f's-{tool}'))

    def test_reads_and_searches_are_never_denied_even_after_denials(self):
        tid = self.silent_transcript()
        self.assert_denied(self.touch(tid))
        self.assert_denied(self.touch(tid))
        for tool, inp in (('Read', {'file_path': str(self.repo / 'changed.txt')}), ('Grep', {'pattern': 'x'}),
                          ('Glob', {'pattern': '*'}), ('WebSearch', {'query': 'x'}), ('WebFetch', {'url': 'https://example.test/'}),
                          ('Bash', {'command': 'git status'}), ('Bash', {'command': 'ls -la | wc -l'}),
                          ('Bash', {'command': 'rg "x;y" src'}), ('mcp__dibs__todo_list', {}),
                          ('mcp__playwright__browser_snapshot', {}), ('Task', {'prompt': 'x'}), ('TodoWrite', {'todos': []})):
            with self.subTest(tool=tool, inp=inp):
                self.assertIsNone(self.run_guard(tool, inp, tid))
        self.assert_nothing_happened()

    def test_reads_do_not_count_toward_the_two_denials(self):
        tid = self.silent_transcript()
        self.assert_denied(self.touch(tid))
        for _ in range(3):
            self.read(tid)
        self.assert_denied(self.touch(tid))
        self.assertEqual(self.calls('create'), [])

    def test_third_change_is_allowed_with_a_visible_warning_and_creates_nothing(self):
        self.hook('prompt', prompt='Repair the importer')
        tid = self.silent_transcript()
        self.undeclared_change(tid)
        self.assert_untouched()
        self.assertEqual(self.held(), set())

    def test_later_changes_before_the_next_prompt_pass_silently_and_create_nothing(self):
        tid = self.silent_transcript()
        self.undeclared_change(tid)
        for tool, inp in (('Edit', {'file_path': str(self.repo / 'changed.txt')}), ('Write', {'file_path': str(self.repo / 'n')}),
                          ('MultiEdit', {'file_path': str(self.repo / 'changed.txt')}),
                          ('NotebookEdit', {'notebook_path': str(self.repo / 'n.ipynb')}),
                          ('Bash', {'command': "git commit -m 'x'"}), ('Bash', {'command': 'rm f'})) * 2:
            with self.subTest(tool=tool, inp=inp):
                self.assertIsNone(self.run_guard(tool, inp, tid))
        self.assert_untouched()

    def test_the_old_tracking_settings_create_nothing(self):
        env = {'DIBS_TRACK_AREA': '1', 'DIBS_TRACK_PARENT': '5', 'DIBS_TRACK_GROUP': '2'}
        tid = self.silent_transcript()
        self.undeclared_change(tid, env=env)
        self.assertIsNone(self.touch(tid, env=env))
        self.assert_untouched()
        self.assertNotIn('DIBS_TRACK', HOOK.read_text())

    def test_state_left_by_the_old_auto_task_never_creates_or_claims(self):
        self.state.mkdir()
        old = {'goal': 'Old goal', 'key': 'abc', 'seq': 0}
        (self.state / 'sess-1.json').write_text(json.dumps(
            {'claims': {}, 'auto': {**old, 'id': '5'}, 'pending_create': {**old, 'cwd': str(self.repo)}}))
        tid = self.silent_transcript()
        self.undeclared_change(tid)
        self.assertIsNone(self.touch(tid))
        self.assert_untouched()

    def test_concurrent_undeclared_changes_get_exactly_two_denials_and_one_warning(self):
        tid = self.silent_transcript()
        with ThreadPoolExecutor(max_workers=5) as pool:
            outputs = list(pool.map(lambda _: self.touch(tid), range(5)))
        denied = [o for o in outputs if o and self.ev(o).get('permissionDecision') == 'deny']
        warned = [o for o in outputs if o and 'systemMessage' in o]
        self.assertEqual((len(denied), len(warned), outputs.count(None)), (2, 1, 2), outputs)
        self.assert_untouched()

    def test_a_claim_resets_the_denial_counter(self):
        tid = self.silent_transcript()
        self.assert_denied(self.touch(tid))
        tid2 = self.say('[work 5 | Claim now | research]', append=True)
        self.assert_not_denied(self.touch(tid2))
        self.update_db(claims={})
        self.undeclared_change(tid2)
        self.assertEqual(self.calls('create'), [])
        self.assertEqual(len(self.calls('claim')), 1)

    def test_a_held_claim_resets_the_denial_counter(self):
        tid = self.silent_transcript()
        self.assert_denied(self.touch(tid))
        self.assert_denied(self.touch(tid))
        self.update_db(claims={'5': {'token': 'external', 'agent': 'claude:tester:sess-1'}})
        self.assertIsNone(self.touch(tid))
        self.update_db(claims={})
        self.undeclared_change(tid)
        self.assert_untouched()

    def test_a_claim_after_the_third_change_makes_later_unclaimed_changes_denied_again(self):
        tid = self.silent_transcript()
        self.undeclared_change(tid)
        tid2 = self.say('[work 5 | Declare late | research]', append=True)
        self.assert_not_denied(self.touch(tid2))
        self.assertEqual(self.held(), {'5'})
        self.update_db(claims={})
        self.undeclared_change(tid2)

    def test_a_refused_claim_line_does_not_reset_the_denial_counter(self):
        self.assert_denied(self.touch(self.silent_transcript()))
        tid = self.say('[work 6 | closed | research]', append=True)
        self.assert_denied(self.touch(tid))
        self.assert_third_change_allowed(self.touch(tid))
        self.assert_nothing_happened()

    def test_denial_counters_are_per_session(self):
        tid = self.silent_transcript()
        self.assert_denied(self.touch(tid))
        self.assert_denied(self.touch(tid))
        self.assert_denied(self.touch(tid, session_id='sess-2'))

    def test_candidate_task_ids_from_the_prompt_are_named(self):
        for index, prompt in enumerate(('continue dibs 1577 please', 'resume task 1578', 'finish plan 1579', 'look at #1580')):
            with self.subTest(prompt=prompt):
                session = f'cand-{index}'
                self.hook('prompt', session_id=session, prompt=prompt)
                reason = self.assert_denied(self.touch(self.silent_transcript(), session_id=session))
                self.assertIn(str(1577 + index), reason)

    def test_no_candidates_are_named_for_a_prompt_without_ids(self):
        self.hook('prompt', prompt='Repair the importer 2024')
        reason = self.assert_denied(self.touch(self.silent_transcript()))
        self.assertNotIn('task 2024', reason)

    def test_subagent_calls_are_exempt(self):
        self.assertIsNone(self.touch(self.silent_transcript(), agent_id='agent-7'))
        self.assertEqual(self.dbs()['log'], [])

    def test_scratch_paths_are_exempt(self):
        tid = self.silent_transcript()
        xdg = self.env['XDG_RUNTIME_DIR']
        for tool, inp in (('Write', {'file_path': '/tmp/a.txt'}), ('Edit', {'file_path': xdg + '/x'}),
                          ('Bash', {'command': 'echo x > /dev/null'}), ('Bash', {'command': 'rm -rf /tmp/dir/y'})):
            with self.subTest(tool=tool, inp=inp):
                self.assertIsNone(self.run_guard(tool, inp, tid))

    def test_existing_live_claim_allows_changes_silently(self):
        self.update_db(claims={'5': {'token': 'external', 'agent': 'claude:tester:sess-1'}})
        self.assertIsNone(self.touch(self.silent_transcript()))
        self.assertIsNone(self.edit(self.silent_transcript()))
        self.assertEqual(self.calls('create'), [])

    def test_dibs_down_allows_with_a_warning_and_keeps_the_breadcrumb(self):
        failing = self.root / 'fail.py'
        failing.write_text('import sys\nprint("boom")\nsys.exit(1)\n')
        self.hook('prompt', prompt='Offline work')
        for cli in (f'{sys.executable} {failing}', '/nonexistent/dibs'):
            with self.subTest(cli=cli):
                out = self.touch(self.silent_transcript(), env={'DIBS_CLI': cli})
                self.assertIsNotNone(out)
                self.assertNotEqual(self.ev(out).get('permissionDecision'), 'deny')
                self.assertIn('Dibs', out['systemMessage'])
        self.assertEqual(json.loads((self.state / 'sess-1.json').read_text())['breadcrumb']['prompt'], 'Offline work')

    def test_missing_session_id_and_unusable_state_dir_allow(self):
        tid = self.silent_transcript()
        self.assert_not_denied(self.touch(tid, session_id=''))
        blocker = self.root / 'a-file'
        blocker.write_text('x')
        self.assert_not_denied(self.touch(tid, env={'DIBS_BLOCK_STATE_DIR': str(blocker)}))

    def test_unreadable_claims_answer_allows(self):
        self.update_db(unreadable=True)
        self.assert_not_denied(self.touch(self.silent_transcript()))

    def test_dry_run_never_denies(self):
        self.assertIsNone(self.touch(self.silent_transcript(), env={'DIBS_BLOCK_DRY_RUN': '1'}))

    def test_invalid_json_payload_is_not_denied(self):
        p = subprocess.run([sys.executable, str(HOOK), 'guard'], input='{nope', text=True, capture_output=True, env=self.env)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn('"deny"', p.stdout)


class NoneLineTest(WorkBase):
    # intent: contracts 2 and 3, `none` declares work that needs no task: rules and lessons are delivered, nothing is
    # written to Dibs, and changes pass until the next prompt. Only fresh rules on a change hold the call, once.
    def none(self, types='research', description='Small edit', **kw):
        return self.say(f'[work none | {description} | {types}]', **kw)

    def test_change_without_rules_is_allowed_with_the_notice_and_touches_nothing(self):
        context = self.assert_untracked_allow(self.touch(self.none()))
        self.assertNotIn('TEXT-', context)
        self.assertNotIn(LATE, context)
        self.assert_untouched()
        self.assertEqual(self.held(), set())

    def test_read_delivers_the_rules_of_its_types_and_the_next_change_is_silent(self):
        tid = self.none('code+tests')
        context = self.assert_untracked_allow(self.read(tid))
        self.assertEqual({k for k in KEYS if f'TEXT-{k}' in context}, {'live-repo', 'test-file', 'test-run'})
        self.assertTrue(context.endswith(LATE))
        self.assertIsNone(self.touch(tid))
        self.assert_untouched()

    def test_each_type_delivers_exactly_its_keys(self):
        for kind in TYPES:
            with self.subTest(kind=kind):
                context = self.assert_untracked_allow(self.read(self.none(kind), session_id=f'none-{kind}'))
                self.assertEqual({k for k in KEYS if f'TEXT-{k}' in context}, set(TYPE_KEYS[kind]))
        self.assert_untouched()

    def test_change_with_fresh_rules_is_denied_once_with_notice_rules_and_retry(self):
        tid = self.none('code')
        out = self.touch(tid)
        reason = self.assert_denied(out)
        for text in ('TEXT-live-repo', RETRY):
            self.assertIn(text, reason)
        self.assertIn('next prompt', reason.lower())
        self.assertNotIn(LATE, reason)
        self.assertNotIn('additionalContext', self.ev(out))
        self.assert_untouched()
        self.assertIsNone(self.touch(tid))
        self.assertIsNone(self.edit(tid))
        self.assert_untouched()

    def test_every_mutating_tool_is_held_for_fresh_rules_and_passes_on_retry(self):
        for tool, name in (('Edit', 'changed.txt'), ('Write', 'n.txt'), ('MultiEdit', 'changed.txt'), ('NotebookEdit', 'n.ipynb')):
            with self.subTest(tool=tool):
                tid = self.none('code')
                inp = {'file_path': str(self.repo / name)}
                reason = self.assert_denied(self.run_guard(tool, inp, tid, session_id=f's-{tool}'))
                self.assertIn('TEXT-live-repo', reason)
                self.assertIsNone(self.run_guard(tool, inp, tid, session_id=f's-{tool}'))
        self.assert_untouched()

    def test_change_with_already_delivered_rules_is_allowed_with_the_notice(self):
        self.read(self.say('[work 5 | Read first | code]'))
        self.update_db(claims={})
        context = self.assert_untracked_allow(self.touch(self.none('code', append=True)))
        self.assertNotIn('TEXT-', context)
        self.assertNotIn(LATE, context)
        self.assertEqual((len(self.calls('claim')), self.calls('create')), (1, []))

    def test_a_second_none_line_holds_only_for_rules_not_yet_delivered(self):
        tid = self.none('code')
        self.assert_denied(self.touch(tid))
        self.assertIsNone(self.touch(tid))
        tid = self.none('tests', append=True)
        reason = self.assert_denied(self.touch(tid))
        self.assertIn('TEXT-test-file', reason)
        self.assertNotIn('TEXT-live-repo', reason)
        self.assertIsNone(self.touch(tid))
        context = self.assert_untracked_allow(self.touch(self.none('code+tests', append=True)))
        self.assertNotIn('TEXT-', context)
        self.assert_untouched()

    def test_changes_while_untracked_pass_silently_for_every_tool(self):
        self.assert_untracked_allow(self.touch(self.none()))
        tid = self.say('No new declaration.', append=True)
        for tool, inp in (('Edit', {'file_path': str(self.repo / 'changed.txt')}), ('Write', {'file_path': str(self.repo / 'n')}),
                          ('MultiEdit', {'file_path': str(self.repo / 'changed.txt')}),
                          ('NotebookEdit', {'notebook_path': str(self.repo / 'n.ipynb')}),
                          ('Bash', {'command': "git commit -m 'x'"}), ('Bash', {'command': 'rm f'})) * 2:
            with self.subTest(tool=tool, inp=inp):
                self.assertIsNone(self.run_guard(tool, inp, tid))
        self.assert_untouched()
        self.assertEqual(self.held(), set())

    def test_no_other_hook_mode_ends_the_state_or_writes_a_checkpoint(self):
        tid = self.none()
        self.assert_untracked_allow(self.touch(tid))
        self.hook('heartbeat', env={'DIBS_BLOCK_BEAT_SECONDS': '0'})
        for event in ('PreCompact', 'SessionEnd'):
            self.hook('checkpoint', hook_event_name=event)
        self.hook('stop', last_assistant_message='Plain reply.\nContinue in this session: more.')
        self.hook('recover', hook_event_name='SessionStart')
        self.wait_for_recovery()
        self.assertIsNone(self.touch(tid))
        self.assert_untouched()

    def test_untracked_is_per_session(self):
        self.assert_untracked_allow(self.touch(self.none()))
        self.use_transcript('other')
        self.assert_undeclared_denial(self.touch(self.say('Just thinking.'), session_id='sess-2'))

    def test_a_none_line_after_one_or_two_denials_is_accepted(self):
        for denials in (1, 2):
            with self.subTest(denials=denials):
                session = f'late-{denials}'
                self.use_transcript(session)
                tid = self.say('Just thinking.')
                for _ in range(denials):
                    self.assert_undeclared_denial(self.touch(tid, session_id=session))
                tid = self.none(append=True)
                self.assert_untracked_allow(self.touch(tid, session_id=session))
                self.assertIsNone(self.touch(tid, session_id=session))
        self.assert_untouched()

    def test_a_held_claim_is_left_alone(self):
        claims = {'5': {'token': 'external', 'agent': 'claude:tester:sess-1'}}
        self.update_db(claims=claims)
        self.assert_untracked_allow(self.touch(self.none()))
        self.assert_untouched()
        self.assertEqual(self.dbs()['claims'], claims)

    def test_id_and_new_lines_still_claim_while_untracked(self):
        self.assert_untracked_allow(self.touch(self.none()))
        out = self.touch(self.say('[work 5 | Now tracked | research]', append=True))
        self.assertIn('tok5', self.ev(out)['additionalContext'])
        self.assertEqual(self.held(), {'5'})
        self.touch(self.say('[work new | And more | research]', append=True))
        self.assertEqual(len(self.calls('create')), 1)
        self.assertEqual(len(self.held()), 2)

    def test_none_and_id_lines_in_one_turn_claim_only_the_id(self):
        lines = ('[work none | Small | research]', '[work 5 | Tracked | research]')
        for index, texts in enumerate((lines, lines[::-1])):
            with self.subTest(first=texts[0]):
                session = f'both-{index}'
                self.use_transcript(session)
                self.update_db(claims={})
                self.assert_not_denied(self.touch(self.say(*texts), session_id=session))
                self.assertEqual(self.held(), {'5'})
        self.assertEqual(self.calls('create'), [])

    def test_concurrent_changes_with_one_fresh_line_are_held_exactly_once(self):
        tid = self.none('code')
        with ThreadPoolExecutor(max_workers=4) as pool:
            outputs = list(pool.map(lambda _: self.touch(tid), range(4)))
        denied = [o for o in outputs if o and self.ev(o).get('permissionDecision') == 'deny']
        self.assertEqual((len(denied), outputs.count(None)), (1, 3), outputs)
        self.assertIn(RETRY, self.ev(denied[0])['permissionDecisionReason'])
        self.assert_untouched()

    def test_scratch_edit_and_mcp_call_with_a_line_are_not_held(self):
        for index, (tool, inp) in enumerate((('Write', {'file_path': '/tmp/scratch-xyz.txt'}),
                                             ('mcp__dibs__todo_show', {'ids': [5]}))):
            with self.subTest(tool=tool):
                session = f'free-{index}'
                tid = self.none('code')
                self.assert_untracked_allow(self.run_guard(tool, inp, tid, session_id=session))
                self.assertIsNone(self.touch(tid, session_id=session))
        self.assert_untouched()

    def test_rules_sent_for_a_none_line_are_not_sent_again_by_rule_inject(self):
        self.assert_untracked_allow(self.read(self.none('git')))
        p = subprocess.run([str(HOOK.with_name('rule-inject.py'))], text=True, capture_output=True, env=self.env,
                           input=json.dumps({'session_id': 'sess-1', 'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
                                             'tool_input': {'command': 'git commit -m x'}}))
        self.assertEqual(p.stdout.strip(), '')

    def test_a_late_transcript_with_a_none_line_is_waited_for(self):
        entries = [text_entry('[work none | Late | research]'), tool_entry('toolu_late')]
        timer = threading.Timer(0.4, lambda: self.write_transcript(*entries))
        timer.start()
        self.addCleanup(timer.join)
        self.assert_untracked_allow(self.touch('toolu_late', env={'DIBS_WORK_WAIT_SECONDS': '1.5'}))
        self.assert_untouched()


class NoneLineParsingTest(WorkBase):
    # intent: contract 1, a `none` line follows the same placement, fence and type rules as the other work lines.
    def test_fenced_inline_quoted_or_malformed_none_lines_never_fire(self):
        line = '[work none | x | research]'
        texts = (f'```\n{line}\n```', f'~~~text\n{line}\n~~~', f'````markdown\n```text\n{line}\n```\n````',
                 f'Use `{line}` first.', f'Plan: {line}', f'{line} and more', f'> {line}', '[work none | x | foo]',
                 '[work none | x | Research]', '[work none | x | research+]', '[work none | x | research+foo]',
                 '[work none | x]', '[work none x research]', '[work None | x | research]', '[work nothing | x | research]')
        for index, text in enumerate(texts):
            with self.subTest(text=text):
                self.use_transcript(f'bad-{index}')
                self.assert_undeclared_denial(self.touch(self.say(text), session_id=f'bad-{index}'))
        self.assert_untouched()

    def test_none_line_outside_assistant_text_never_fires(self):
        line = '[work none | injected | research]'
        user = {'type': 'user', 'message': {'role': 'user', 'content': line}}
        think = {'type': 'assistant', 'message': {'content': [{'type': 'thinking', 'thinking': line}]}}
        self.write_transcript(user, think, tool_entry('toolu_x', inp={'command': line}), tool_entry('toolu_1'))
        self.assert_undeclared_denial(self.touch())
        self.assert_untouched()

    def test_bare_line_among_prose_earlier_blocks_or_after_a_fence_fires(self):
        line = '[work none | Fine | research]'
        cases = ([text_entry(f'Intro.\n\n{line}   \n\nMore.')], [text_entry(line), text_entry('thinking out loud')],
                 [text_entry(f'```\ncode\n```\n{line}')])
        for index, entries in enumerate(cases):
            with self.subTest(case=index):
                self.use_transcript(f'ok-{index}')
                self.write_transcript(*entries, tool_entry('toolu_1'))
                self.assert_untracked_allow(self.touch(session_id=f'ok-{index}'))
        self.assert_untouched()


class PromptEndsNoneTest(WorkBase):
    # intent: contract 4, every prompt call ends the untracked state and resets the denial count; processed lines stay used.
    def declare(self, types='research', **kw):
        tid = self.say(f'[work none | Small edit | {types}]', **kw)
        self.assert_not_denied(self.read(tid))
        self.assertIsNone(self.touch(tid))
        return tid

    def test_next_change_after_a_prompt_is_denied_twice_then_allowed(self):
        tid = self.declare()
        self.hook('prompt', prompt='Next thing')
        self.undeclared_change(tid)
        self.assertIsNone(self.touch(tid))
        self.assert_untouched()

    def test_repeated_or_empty_prompts_also_end_the_state(self):
        for index, prompt in enumerate(('go', '', None)):
            with self.subTest(prompt=prompt):
                session = f'again-{index}'
                self.use_transcript(session)
                self.hook('prompt', session_id=session, prompt='go')
                tid = self.say('[work none | Small | research]')
                self.assert_untracked_allow(self.touch(tid, session_id=session))
                data = {} if prompt is None else {'prompt': prompt}
                self.hook('prompt', session_id=session, **data)
                self.assert_undeclared_denial(self.touch(tid, session_id=session))

    def test_a_processed_none_line_never_applies_again(self):
        tid = self.declare('code')
        self.hook('prompt', prompt='Next thing')
        self.assertIsNone(self.read(tid))
        self.assert_undeclared_denial(self.edit(tid))
        self.assert_undeclared_denial(self.touch(tid))

    def test_a_new_none_line_after_a_prompt_applies_without_resending_rules(self):
        self.declare('code')
        self.hook('prompt', prompt='Next thing')
        tid = self.say('[work none | Another | code]', append=True)
        context = self.assert_untracked_allow(self.touch(tid))
        self.assertNotIn('TEXT-', context)
        self.assertIsNone(self.touch(tid))
        self.assert_untouched()

    def prompt_with_transcript(self, session='sess-1', prompt='Next thing'):
        self.hook('prompt', session_id=session, prompt=prompt, transcript_path=str(self.transcript))

    def test_an_unprocessed_none_line_written_before_a_prompt_never_applies(self):
        cases = {'first': (None, 'Next thing'), 'same-text': ('Next thing', 'Next thing'), 'empty': ('Earlier', ''),
                 'after-processed': ('Earlier', 'Next thing')}
        for session, (earlier, prompt) in cases.items():
            with self.subTest(session):
                self.use_transcript(session)
                if earlier:
                    self.prompt_with_transcript(session, earlier)
                if session == 'after-processed':
                    self.assert_untracked_allow(self.touch(self.say('[work none | Used | research]'), session_id=session))
                self.say('[work none | Never processed | research]', append=True)
                self.prompt_with_transcript(session, prompt)
                tid = self.say('Just working.', append=True)
                self.assertIsNone(self.read(tid, session_id=session))
                self.assert_undeclared_denial(self.touch(tid, session_id=session))
        self.assert_untouched()

    def test_a_none_line_written_after_a_prompt_applies(self):
        for session, before in (('empty', None), ('stale', '[work none | Never processed | research]')):
            with self.subTest(session):
                self.use_transcript(session)
                if before:
                    self.say(before)
                self.prompt_with_transcript(session)
                tid = self.say('[work none | Fresh | research]', append=True)
                self.assert_untracked_allow(self.touch(tid, session_id=session))
                self.assertIsNone(self.touch(tid, session_id=session))
        self.assert_untouched()

    def test_a_prompt_resets_the_denial_count(self):
        tid = self.say('Just thinking.')
        self.assert_undeclared_denial(self.touch(tid))
        self.assert_undeclared_denial(self.touch(tid))
        self.hook('prompt', prompt='Next thing')
        self.undeclared_change(tid)

    def test_a_prompt_after_the_allowed_third_change_denies_again(self):
        tid = self.say('Just thinking.')
        for prompt in ('First', 'Second', 'Second'):
            with self.subTest(prompt=prompt):
                self.hook('prompt', prompt=prompt)
                self.undeclared_change(tid)
                self.assertIsNone(self.touch(tid))
        self.assert_untouched()

    def test_another_sessions_prompt_changes_nothing(self):
        tid = self.declare()
        self.hook('prompt', session_id='sess-2', prompt='Elsewhere')
        self.assertIsNone(self.touch(tid))


class NoneLinePassThroughTest(WorkBase):
    # intent: contract 8, subagents, dry run, Dibs outages and bad input behave as before when a `none` line is present.
    def test_subagent_call_is_ignored_and_does_not_untrack_the_session(self):
        tid = self.say('[work none | Sub | research]')
        self.assertIsNone(self.touch(tid, agent_id='agent-7'))
        self.assertEqual(self.dbs()['log'], [])
        self.use_transcript('main')
        self.assert_undeclared_denial(self.touch(self.say('Just thinking.')))

    def test_dry_run_is_silent_and_does_not_untrack_the_session(self):
        tid = self.say('[work none | Dry | code]')
        self.assertIsNone(self.touch(tid, env={'DIBS_BLOCK_DRY_RUN': '1'}))
        self.assertEqual(self.dbs()['log'], [])
        self.use_transcript('real')
        self.assert_undeclared_denial(self.touch(self.say('Just thinking.')))

    def test_dibs_outage_missing_session_and_unusable_state_do_not_deny(self):
        blocker = self.root / 'a-file'
        blocker.write_text('x')
        tid = self.say('[work none | Offline | research]')
        self.assert_not_denied(self.touch(tid, env={'DIBS_CLI': '/nonexistent/dibs'}, session_id='offline'))
        self.assert_not_denied(self.touch(tid, session_id=''))
        self.assert_not_denied(self.touch(tid, env={'DIBS_BLOCK_STATE_DIR': str(blocker)}))
        self.assert_untouched()


class RecoverUntrackedTest(WorkBase):
    # intent: contract 7, recover reports dead sessions that changed things without declaring them, never `none` work.
    # Each negative case has a `loud` control session so an empty recover answer cannot pass it.
    def start(self, session, text='Just thinking.'):
        self.use_transcript(session)
        return self.say(text)

    def dead(self, session, tid, env=None):
        """A change made by an agent process that is gone when recover runs."""
        p = subprocess.run([sys.executable, '-c', DEAD_AGENT, sys.executable, str(HOOK), 'guard'], text=True,
                           input=json.dumps(self.payload('Bash', {'command': 'touch f'}, tid, session_id=session)),
                           capture_output=True, env={**self.env, **(env or {})})
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout) if p.stdout.strip() else None

    def undeclared(self, session, tid):
        self.assert_undeclared_denial(self.dead(session, tid))
        self.assert_undeclared_denial(self.dead(session, tid))
        self.assert_third_change_allowed(self.dead(session, tid))

    def declare(self, session, types='research'):
        tid = self.say('[work none | Small edit | %s]' % types, append=True)
        self.assert_untracked_allow(self.dead(session, tid))
        self.assertIsNone(self.dead(session, tid))
        return tid

    def listed(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            out = self.hook('recover', session_id='fresh', hook_event_name='SessionStart')
            context = out['hookSpecificOutput']['additionalContext'] if out else ''
            if 'session loud:' in context:
                return context
            time.sleep(.1)
        return context

    def assert_only_loud_listed(self):
        self.undeclared('loud', self.start('loud'))
        context = self.listed()
        self.assertIn('session loud:', context)
        self.assertNotIn('quiet', context)

    def test_undeclared_changes_after_two_denials_are_listed(self):
        self.hook('prompt', session_id='loud', prompt='Half done refactor')
        self.undeclared('loud', self.start('loud'))
        context = self.listed()
        for text in ('session loud:', str(self.repo), 'work-test'):
            self.assertIn(text, context)
        self.assertNotIn('Half done refactor', context)
        self.assert_untouched()

    def test_changes_under_none_are_not_listed(self):
        self.start('quiet')
        self.declare('quiet')
        self.assert_only_loud_listed()

    def test_denials_before_the_none_line_do_not_list_the_session(self):
        for denials in (1, 2):
            tid = self.start(f'quiet-{denials}')
            for _ in range(denials):
                self.assert_undeclared_denial(self.dead(f'quiet-{denials}', tid))
            self.declare(f'quiet-{denials}')
        self.assert_only_loud_listed()

    def test_a_none_line_held_for_rules_then_retried_is_not_listed(self):
        self.start('quiet')
        tid = self.say('[work none | Small edit | code]', append=True)
        self.assert_denied(self.dead('quiet', tid))
        self.assertIsNone(self.dead('quiet', tid))
        self.assert_only_loud_listed()

    def test_a_later_none_line_does_not_hide_undeclared_changes(self):
        self.undeclared('loud', self.start('loud'))
        self.declare('loud')
        self.assertIn('session loud:', self.listed())

    def test_a_prompt_and_a_none_line_do_not_hide_undeclared_changes(self):
        self.undeclared('loud', self.start('loud'))
        self.hook('prompt', session_id='loud', prompt='Next thing')
        self.declare('loud')
        self.hook('prompt', session_id='loud', prompt='And another')
        self.declare('loud')
        self.assertIn('session loud:', self.listed())

    def test_undeclared_changes_after_a_none_period_are_listed(self):
        self.start('loud')
        tid = self.declare('loud')
        self.hook('prompt', session_id='loud', prompt='Next thing')
        self.undeclared('loud', tid)
        self.assertIn('session loud:', self.listed())

    def test_a_change_let_through_during_an_outage_is_not_hidden_by_a_none_line(self):
        tid = self.start('loud')
        self.assert_not_denied(self.dead('loud', tid, env={'DIBS_CLI': '/nonexistent/dibs'}))
        self.declare('loud')
        self.assertIn('session loud:', self.listed())


class TemporaryTaskSurvivalTest(WorkBase):
    # intent: contract 7, a `new` task outlives a dead session and is findable by path; nothing closes it.
    def test_new_task_stays_open_and_is_listed_by_recover_with_its_path(self):
        tid = self.say('[work new | Half done | research]')
        self.touch(tid)
        self.assertIn('--path=' + str(self.repo), self.calls('claim')[0])
        self.update_db(dropped=[{'issueId': int(NEW), 'title': 'Half done'}])
        deadline = time.monotonic() + 5
        context = ''
        while time.monotonic() < deadline:
            out = self.hook('recover', hook_event_name='SessionStart')
            context = out['hookSpecificOutput']['additionalContext'] if out else ''
            if NEW in context:
                break
            time.sleep(.1)
        self.assertIn(NEW, context)
        self.assertFalse(any(arg.startswith('--path=') for arg in self.calls('dropped')[0]))
        self.assertEqual(self.dbs()['issues'][NEW]['state'], 'OPEN')
        self.assertTrue(self.dbs()['issues'][NEW]['temporary'])

    def test_no_hook_mode_completes_a_task_without_a_done_or_complete_line(self):
        tid = self.say('[work new | Keep me | research]')
        self.touch(tid)
        self.hook('prompt', prompt='next')
        self.hook('heartbeat', env={'DIBS_BLOCK_BEAT_SECONDS': '0'})
        for event in ('PreCompact', 'SessionEnd', 'Stop'):
            self.hook('checkpoint', hook_event_name=event)
        self.hook('stop', last_assistant_message='Plain reply.\nContinue in this session: more.')
        self.hook('recover', hook_event_name='SessionStart')
        self.wait_for_recovery()
        self.assertEqual(self.calls('complete'), [])
        self.assert_made_from_line('Keep me')
        self.assertEqual(self.dbs()['issues'][NEW]['state'], 'OPEN')


class WorkLineRelayTest(WorkBase):
    # intent: a work line only counts when the assistant wrote it as its own declaration; one quoted, relayed from an
    # agent-message frame or sitting after a subagent hand-back is someone else's text and creates no claim.
    def test_work_lines_in_quotes_frames_and_hand_backs_never_claim(self):
        texts = (
            '> [work 5 | Quoted | code]',
            'The peer wrote:\n> [work 5 | Quoted | code]\n> more quoted text',
            '  > [work 5 | Indented quote | code]',
            '<agent-message from="reviewer">\n[work 5 | Relayed | code]\n</agent-message>',
            'Relayed:\n<agent-message from="reviewer" id="m1">\n[work new | Relayed | code]\n</agent-message>\nThanks.',
            '[Subagent hand-back]\n[work 5 | Handed back | code]',
            'The worker finished.\n\n[Subagent hand-back]\nSummary follows.\n[work new | Handed back | research]',
        )
        for index, text in enumerate(texts):
            with self.subTest(text=text):
                self.use_transcript(f'relay-{index}')
                self.n = 0
                tid = self.say(text)
                self.assertIsNone(self.read(tid))
                self.assert_nothing_happened()

    def test_normal_work_line_beside_a_quoted_or_relayed_one_claims_only_the_normal_one(self):
        texts = (
            '> [work 5 | Quoted | code]\n[work 7 | Mine | code]',
            '<agent-message from="reviewer">\n[work 5 | Relayed | code]\n</agent-message>\n[work 7 | Mine | code]',
            '[work 7 | Mine | code]\n> [work 5 | Quoted | code]',
        )
        for index, text in enumerate(texts):
            with self.subTest(text=text):
                self.use_transcript(f'beside-{index}')
                self.update_db(log=[], claims={})
                for f in self.state.glob('*.json'):
                    f.unlink()
                tid = self.say(text)
                self.read(tid)
                self.assertEqual([c[1] for c in self.calls('claim')], ['7'])
                self.assertEqual(self.held(), {'7'})

    def test_normal_work_line_on_its_own_line_still_claims(self):
        tid = self.say('Starting now.\n\n[work 5 | Fix the parser | code]\n\nMore text.')
        self.read(tid)
        self.assertEqual(self.held(), {'5'})
        self.assertEqual(len(self.calls('claim')), 1)

    def test_work_line_before_a_hand_back_marker_still_claims(self):
        tid = self.say('[work 5 | Mine | code]\n[Subagent hand-back]\n[work 7 | Theirs | code]')
        self.read(tid)
        self.assertEqual(self.held(), {'5'})

    def test_unclosed_agent_message_frame_hides_work_lines_to_the_end_of_the_entry(self):
        texts = (
            '<agent-message from="reviewer">\n[work 5 | Relayed | code]',
            'Intro.\n<agent-message from="reviewer">\nrelayed text\n[work new | Relayed | code]\nmore\n',
        )
        for index, text in enumerate(texts):
            with self.subTest(text=text):
                self.use_transcript(f'unclosed-{index}')
                self.n = 0
                tid = self.say(text)
                self.assertIsNone(self.read(tid))
                self.assert_nothing_happened()

    def test_work_line_after_a_multiline_frame_or_quote_is_claimed_where_raw_line_counts_differ(self):
        # intent: stripped relay spans keep their newlines, so a work line after them is still found and honoured.
        texts = (
            'Before.\n<agent-message from="reviewer">\nline a\nline b\nline c\n</agent-message>\n[work 5 | d | code]',
            '<agent-message from="reviewer">\na\nb\n</agent-message>\n> quoted one\n> quoted two\n[work 5 | d | code]',
            '> quoted one\n> quoted two\n> quoted three\n[work 5 | d | code]',
            'The peer said:\n> [work 7 | Quoted | code]\n> more\n\n[work 5 | d | code]',
        )
        for index, text in enumerate(texts):
            with self.subTest(text=text):
                self.use_transcript(f'rawline-{index}')
                self.update_db(log=[], claims={})
                for f in self.state.glob('*.json'):
                    f.unlink()
                self.n = 0
                tid = self.say(text)
                self.read(tid)
                self.assertEqual([c[1] for c in self.calls('claim')], ['5'])
                self.assertEqual(self.held(), {'5'})

    def test_work_none_after_a_multiline_frame_in_the_prompt_is_still_honoured(self):
        # intent: the prompt's line count is raw, so a declaration written after the prompt is not skipped as old.
        prompt = ('Please check the docs.\n<agent-message from="reviewer">\nline a\nline b\nline c\nline d\n</agent-message>\n'
                  '> quoted\n> quoted\nThanks.')
        self.write_transcript({'type': 'user', 'message': {'role': 'user', 'content': prompt}})
        self.hook('prompt', prompt=prompt, transcript_path=str(self.transcript))
        tid = self.say('Looking.', '[work none | x | research]', append=True)
        self.assert_untracked_allow(self.touch(tid, transcript_path=str(self.transcript)))
        self.assert_nothing_happened()

    def test_work_none_after_a_plain_prompt_is_honoured_as_the_baseline(self):
        prompt = 'Please check the docs.\nThanks.'
        self.write_transcript({'type': 'user', 'message': {'role': 'user', 'content': prompt}})
        self.hook('prompt', prompt=prompt, transcript_path=str(self.transcript))
        tid = self.say('Looking.', '[work none | x | research]', append=True)
        self.assert_untracked_allow(self.touch(tid))
        self.assert_nothing_happened()

    # intent: work_lines() indexes are 1-based raw line numbers counted cumulatively over all entries, because prompt mode
    # stores prompt_line from raw line counts; stripped relay spans keep their newlines.
    def work_lines(self, *entries):
        spec = importlib.util.spec_from_file_location('dibs_block', HOOK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.work_lines(list(entries))

    def test_work_line_index_equals_the_raw_line_number(self):
        line = '[work 5 | d | code]'
        cases = (
            ('multi-line closed frame before the line', ['Before.\n<agent-message from="reviewer">\na\nb\n</agent-message>\n' + line], 6),
            ('quote before the line', ['> quoted one\n> quoted two\n' + line], 3),
            ('hand-back marker at the end of an earlier entry', ['intro\n[Subagent hand-back]', 'x\n' + line], 4),
            ('hand-back marker without a trailing newline', ['a\n[Subagent hand-back]\nb', line], 4),
            ('plain entries', ['one\ntwo', 'three\n' + line], 4),
        )
        for name, entries, expected in cases:
            with self.subTest(case=name):
                self.assertEqual(self.work_lines(*entries), [(expected, '5', 'd', 'code')])
