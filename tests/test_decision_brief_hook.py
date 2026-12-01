"""ai/hooks/decision-brief.py: PreToolUse hook that checks AskUserQuestion calls for a decision brief.

Intent notes:
 - other tools and garbage stdin: exit 0, no stdout;
 - brief check: each question text needs Where:, Decide:, Why:, Reversible: (yes, low stakes | yes, high stakes |
   no) and No answer: (case-insensitive); each question needs an option label with (Recommended); every option
   description needs Next:. A miss is a deny whose reason lists exactly the missing parts;
 - fail open: two consecutive missing-parts denials per session (state in BRIEF_STATE_DIR) then the third call is
   allowed with a warning in additionalContext; a valid call resets the counter; sessions are independent;
 - reversible defaults: every question `Reversible: yes, low stakes` and none excluded: deny with a reason
   telling the agent not to ask, take the recommended option and add `Decided by default:`; mixed call: deny
   naming the eligible questions; a question mentioning push, force, delete, remove, rewrite, rebase, reset,
   send, email, SMS, charge, deploy, publish or production (word, case-insensitive) is excluded; the eligible
   deny never counts toward fail open;
 - a fully valid, non-eligible call is allowed silently.
BRIEF_STATE_DIR and HOME are temp dirs; nothing real is touched.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HOOK = Path(__file__).resolve().parents[1] / 'ai' / 'hooks' / 'decision-brief.py'


def question(where='the hooks', decide='which name to use', why='both work', rev='no', no_answer='keep the old name',
             extra='', header='Name', options=None, multi=False):
    text = (f'Where: {where}. Decide: {decide}. Why: {why}. Reversible: {rev}. No answer: {no_answer}. {extra}').strip()
    if options is None:
        options = [{'label': 'Alpha (Recommended)', 'description': 'Use alpha. Next: I rename the files.'},
                   {'label': 'Beta', 'description': 'Use beta. Next: I keep the files.'}]
    return {'question': text, 'header': header, 'options': options, 'multiSelect': multi}


def without(q, marker):
    q = dict(q)
    parts = [p for p in q['question'].split('. ') if not p.lower().startswith(marker.lower())]
    q['question'] = '. '.join(parts)
    return q


class DecisionBriefHookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        (t / 'home').mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('BRIEF_')}
        self.env.update({'HOME': str(t / 'home'), 'BRIEF_STATE_DIR': str(t / 'state')})

    def run_hook(self, payload=None, raw=None):
        data = raw if raw is not None else json.dumps(payload)
        return subprocess.run([sys.executable, str(HOOK)], input=data, capture_output=True, text=True, timeout=30, env=self.env)

    def ask(self, *questions, session='s1', tool='AskUserQuestion'):
        return self.run_hook({'hook_event_name': 'PreToolUse', 'session_id': session, 'tool_name': tool,
                              'tool_input': {'questions': list(questions)}})

    def assert_silent(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, '')

    def deny_reason(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        spec = json.loads(proc.stdout)['hookSpecificOutput']
        self.assertEqual(spec['hookEventName'], 'PreToolUse')
        self.assertEqual(spec['permissionDecision'], 'deny')
        return spec['permissionDecisionReason']

    def assert_allowed_with_warning(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        spec = json.loads(proc.stdout)['hookSpecificOutput']
        self.assertEqual(spec['hookEventName'], 'PreToolUse')
        self.assertNotEqual(spec.get('permissionDecision'), 'deny')
        self.assertTrue(spec['additionalContext'].strip())

    def test_hook_file_exists_and_is_executable(self):
        self.assertTrue(HOOK.is_file(), 'decision-brief.py is missing')
        self.assertTrue(os.access(HOOK, os.X_OK), 'decision-brief.py is not executable')
        self.assertIn('python3', HOOK.read_text().splitlines()[0])

    # --- allow paths ---
    def test_valid_non_eligible_call_is_allowed_silently(self):
        self.assert_silent(self.ask(question()))

    def test_valid_high_stakes_call_is_allowed(self):
        self.assert_silent(self.ask(question(rev='yes, high stakes')))

    def test_markers_are_case_insensitive(self):
        q = question()
        q['question'] = q['question'].replace('Where:', 'WHERE:').replace('Decide:', 'decide:').replace('No answer:', 'no ANSWER:')
        q['options'][1]['description'] = 'Use beta. NEXT: I keep the files.'
        q['options'][0]['label'] = 'Alpha (recommended)'
        self.assert_silent(self.ask(q))

    def test_multi_question_valid_call_is_allowed(self):
        self.assert_silent(self.ask(question(header='A'), question(header='B', rev='yes, high stakes')))

    def test_other_tools_are_ignored(self):
        for tool in ('Bash', 'Read', 'Edit', 'AskUserQuestionX'):
            with self.subTest(tool=tool):
                self.assert_silent(self.ask(tool=tool))

    def test_garbage_stdin_exits_zero_silently(self):
        for raw in ('', 'nope', '{', '[]', 'null', '\x00\xff'):
            with self.subTest(raw=raw):
                self.assert_silent(self.run_hook(raw=raw))

    def test_other_tool_with_bad_payload_exits_zero_silently(self):
        self.assert_silent(self.run_hook({'session_id': 's1', 'tool_name': 'Bash', 'tool_input': 'x'}))

    # --- missing parts ---
    def test_each_missing_marker_is_denied_and_named(self):
        for marker in ('Where:', 'Decide:', 'Why:', 'Reversible:', 'No answer:'):
            with self.subTest(marker=marker):
                reason = self.deny_reason(self.ask(without(question(), marker), session=f's-{marker}'))
                self.assertIn(marker.lower(), reason.lower())

    def test_reason_lists_only_what_is_missing(self):
        reason = self.deny_reason(self.ask(without(question(), 'Why:'))).lower()
        self.assertIn('why:', reason)
        for present in ('where:', 'decide:', 'no answer:', 'next:', '(recommended)'):
            self.assertNotIn(present, reason)

    def test_missing_several_parts_lists_all(self):
        reason = self.deny_reason(self.ask(without(without(question(), 'Where:'), 'Decide:'))).lower()
        self.assertIn('where:', reason)
        self.assertIn('decide:', reason)

    def test_invalid_reversible_value_is_denied(self):
        for value in ('maybe', 'yes', 'yes, medium stakes', ''):
            with self.subTest(value=value):
                reason = self.deny_reason(self.ask(question(rev=value), session=f's-{value}'))
                self.assertIn('reversible', reason.lower())

    def test_missing_recommended_option_is_denied(self):
        q = question(options=[{'label': 'Alpha', 'description': 'Next: a.'}, {'label': 'Beta', 'description': 'Next: b.'}])
        self.assertIn('(recommended)', self.deny_reason(self.ask(q)).lower())

    def test_recommended_is_checked_per_question(self):
        bad = question(header='B', options=[{'label': 'X', 'description': 'Next: x.'}, {'label': 'Y', 'description': 'Next: y.'}])
        self.assertIn('(recommended)', self.deny_reason(self.ask(question(header='A'), bad)).lower())

    def test_option_description_without_next_is_denied(self):
        q = question(options=[{'label': 'Alpha (Recommended)', 'description': 'Next: ok.'}, {'label': 'Beta', 'description': 'No follow up.'}])
        self.assertIn('next:', self.deny_reason(self.ask(q)).lower())

    def test_empty_description_is_denied(self):
        q = question(options=[{'label': 'Alpha (Recommended)', 'description': ''}, {'label': 'Beta', 'description': 'Next: b.'}])
        self.assertIn('next:', self.deny_reason(self.ask(q)).lower())

    def test_one_bad_question_among_good_denies_the_call(self):
        self.deny_reason(self.ask(question(header='A'), without(question(header='B'), 'Why:')))

    # --- fail open ---
    def test_third_missing_parts_call_is_allowed_with_warning(self):
        bad = without(question(), 'Why:')
        self.deny_reason(self.ask(bad))
        self.deny_reason(self.ask(bad))
        self.assert_allowed_with_warning(self.ask(bad))

    def test_valid_call_resets_the_counter(self):
        bad = without(question(), 'Why:')
        self.deny_reason(self.ask(bad))
        self.deny_reason(self.ask(bad))
        self.assert_silent(self.ask(question()))
        self.deny_reason(self.ask(bad))
        self.deny_reason(self.ask(bad))
        self.assert_allowed_with_warning(self.ask(bad))

    def test_counter_is_per_session(self):
        bad = without(question(), 'Why:')
        self.deny_reason(self.ask(bad, session='a'))
        self.deny_reason(self.ask(bad, session='a'))
        self.deny_reason(self.ask(bad, session='b'))
        self.deny_reason(self.ask(bad, session='b'))
        self.assert_allowed_with_warning(self.ask(bad, session='a'))

    def test_two_denials_alone_do_not_open(self):
        bad = without(question(), 'Where:')
        self.deny_reason(self.ask(bad))
        self.deny_reason(self.ask(bad))

    def test_state_is_written_under_brief_state_dir_only(self):
        self.deny_reason(self.ask(without(question(), 'Why:')))
        state = Path(self.env['BRIEF_STATE_DIR'])
        self.assertTrue(any(p.is_file() for p in state.rglob('*')))
        self.assertEqual(list(Path(self.env['HOME']).rglob('*')), [])

    # --- reversible defaults ---
    def test_all_eligible_call_is_denied_with_default_instruction(self):
        reason = self.deny_reason(self.ask(question(rev='yes, low stakes')))
        self.assertIn('Decided by default:', reason)
        self.assertIn('recommended', reason.lower())
        self.assertIn('not', reason.lower())

    def test_all_eligible_multi_question_is_denied(self):
        reason = self.deny_reason(self.ask(question(header='A', rev='yes, low stakes'), question(header='B', rev='yes, low stakes')))
        self.assertIn('Decided by default:', reason)

    def test_eligible_deny_never_opens_the_fail_open(self):
        q = question(rev='yes, low stakes')
        for _ in range(4):
            self.deny_reason(self.ask(q))

    def test_eligible_deny_does_not_reset_missing_parts_counter(self):
        bad = without(question(), 'Why:')
        self.deny_reason(self.ask(bad))
        self.deny_reason(self.ask(bad))
        self.deny_reason(self.ask(question(rev='yes, low stakes')))
        self.assert_allowed_with_warning(self.ask(bad))

    def test_excluded_words_make_a_question_ineligible(self):
        words = ['push', 'force', 'delete', 'remove', 'rewrite', 'rebase', 'reset', 'send', 'email', 'SMS', 'charge',
                 'deploy', 'publish', 'production']
        for word in words:
            with self.subTest(word=word):
                q = question(decide=f'whether to {word} it', rev='yes, low stakes')
                self.assert_silent(self.ask(q, session=f's-{word}'))

    def test_excluded_word_match_is_case_insensitive(self):
        self.assert_silent(self.ask(question(why='This touches PRODUCTION data', rev='yes, low stakes')))

    def test_excluded_word_in_option_text_only_does_not_exclude(self):
        q = question(rev='yes, low stakes', options=[{'label': 'Alpha (Recommended)', 'description': 'Delete it. Next: delete.'},
                                                     {'label': 'Beta', 'description': 'Next: keep.'}])
        self.assertIn('Decided by default:', self.deny_reason(self.ask(q)))

    def test_mixed_call_denies_and_names_the_eligible_question(self):
        eligible = question(header='EligibleOne', rev='yes, low stakes')
        kept = question(header='KeepAsking', decide='whether to deploy', rev='yes, low stakes')
        reason = self.deny_reason(self.ask(eligible, kept))
        self.assertIn('Decided by default:', reason)
        self.assertIn('EligibleOne', reason)

    def test_mixed_with_high_stakes_denies_for_the_eligible_one(self):
        reason = self.deny_reason(self.ask(question(header='EligibleOne', rev='yes, low stakes'),
                                           question(header='Risky', rev='yes, high stakes')))
        self.assertIn('EligibleOne', reason)

    def test_mixed_with_irreversible_denies_for_the_eligible_one(self):
        reason = self.deny_reason(self.ask(question(header='EligibleOne', rev='yes, low stakes'), question(header='Hard', rev='no')))
        self.assertIn('EligibleOne', reason)

    def test_no_eligible_questions_pass_even_with_several(self):
        self.assert_silent(self.ask(question(header='A', rev='no'), question(header='B', rev='yes, high stakes')))


if __name__ == '__main__':
    unittest.main()
