"""ai/hooks/decision-brief.py: PreToolUse hook that checks AskUserQuestion calls for a decision brief.

Intent notes (the current format is Decide, Context, Why, Risk and an optional If no answer; the question()
helper below writes the older Where, Reversible and No answer markers, which still count; brief() writes the
current ones):
 - other tools and garbage stdin: exit 0, no stdout;
 - brief check: each question text needs Where:, Decide:, Why:, Reversible: (yes, low stakes | yes, high stakes |
   no) and No answer: (case-insensitive); each question needs an option label with (Recommended); every option
   description needs Next:. A miss is a deny whose reason lists exactly the missing parts;
 - fail open: two consecutive missing-parts denials per session (state in BRIEF_STATE_DIR) then the third call is
   allowed with a warning in additionalContext; a valid call resets the counter; sessions are independent;
 - reversible defaults: every question `Reversible: yes, low stakes` and none excluded: deny with a reason
   telling the agent not to ask, take the recommended option and add `Decided by default:`; mixed call: deny
   naming the eligible questions; a risky stem (push, forc, delet, remov, ... see RISKY below) at a word start
   with any suffix, in the question text or any option label or description (case-insensitive), excludes the
   question; the eligible deny never counts toward fail open;
 - `yes, low-stakes` (hyphen) is accepted like `yes, low stakes`;
 - fail-open counter decays: a missing-parts denial older than 30 minutes (BRIEF_NOW epoch override) restarts it;
 - a missing or empty session_id is never counted and never writes state; the denial still happens;
 - markers must start a line (after optional whitespace): `somewhere:` is not `Where:`;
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
    lines = [f'Where: {where}.', f'Decide: {decide}.', f'Why: {why}.', f'Reversible: {rev}.', f'No answer: {no_answer}.']
    if extra:
        lines.append(extra)
    text = '\n'.join(lines)
    if options is None:
        options = [{'label': 'Alpha (Recommended)', 'description': 'Use alpha. Next: I rename the files.'},
                   {'label': 'Beta', 'description': 'Use beta. Next: I keep the files.'}]
    return {'question': text, 'header': header, 'options': options, 'multiSelect': multi}


def without(q, marker):
    q = dict(q)
    parts = [p for p in q['question'].split('\n') if not p.lower().startswith(marker.lower())]
    q['question'] = '\n'.join(parts)
    return q


class DecisionBriefHookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        (t / 'home').mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('BRIEF_')}
        self.env['SESSIONEER_BIN'] = str(t / 'no-such-sessioneer')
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
        # The question() helper writes the older markers: Where: counts as Context:, Reversible: as Risk:.
        for marker, named in (('Where:', 'context:'), ('Decide:', 'decide:'), ('Why:', 'why:'), ('Reversible:', 'risk:')):
            with self.subTest(marker=marker):
                reason = self.deny_reason(self.ask(without(question(), marker), session=f's-{marker}'))
                self.assertIn(named, reason.lower())

    def test_if_no_answer_is_optional(self):
        self.assert_silent(self.ask(without(question(), 'No answer:')))

    def test_reason_lists_only_what_is_missing(self):
        reason = self.deny_reason(self.ask(without(question(), 'Why:'))).lower()
        self.assertIn('why:', reason)
        for present in ('context:', 'decide:', 'risk:', 'next:', '(recommended)'):
            self.assertNotIn(present, reason)

    def test_missing_several_parts_lists_all(self):
        reason = self.deny_reason(self.ask(without(without(question(), 'Where:'), 'Decide:'))).lower()
        self.assertIn('context:', reason)
        self.assertIn('decide:', reason)

    def test_invalid_reversible_value_is_denied(self):
        for value in ('maybe', 'yes', 'yes, medium stakes', ''):
            with self.subTest(value=value):
                reason = self.deny_reason(self.ask(question(rev=value), session=f's-{value}'))
                self.assertIn('risk:', reason.lower())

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

    def fake_sessioneer(self, reply):
        script = Path(self.tmp.name) / 'sessioneer'
        script.write_text('#!/bin/sh\ncat <<\'EOF\'\n' + reply + '\nEOF\n')
        script.chmod(0o755)
        self.env['SESSIONEER_BIN'] = str(script)

    def test_ask_me_tag_bypasses_the_low_risk_deny(self):
        self.fake_sessioneer('{"ok": true, "tags": ["project x", "ask me"]}')
        self.assert_silent(self.ask(question(rev='yes, low stakes')))

    def test_interactive_role_tag_alone_keeps_the_deny(self):
        self.fake_sessioneer('{"ok": true, "tags": ["interactive"]}')
        self.deny_reason(self.ask(question(rev='yes, low stakes')))

    def test_worker_tags_keep_the_low_risk_deny(self):
        self.fake_sessioneer('{"ok": true, "tags": ["worker"]}')
        self.assertIn('Decided by default:', self.deny_reason(self.ask(question(rev='yes, low stakes'))))

    def test_failed_or_garbage_lookup_counts_as_automated(self):
        self.fake_sessioneer('{"ok": false, "tags": ["ask me"]}')
        self.deny_reason(self.ask(question(rev='yes, low stakes')))
        self.fake_sessioneer('not json')
        self.deny_reason(self.ask(question(rev='yes, low stakes')))

    def test_env_override_forces_ask_me_and_auto_answer(self):
        self.env['BRIEF_ASK_ME'] = '1'
        self.assert_silent(self.ask(question(rev='yes, low stakes')))
        self.fake_sessioneer('{"ok": true, "tags": ["ask me"]}')
        self.env['BRIEF_ASK_ME'] = '0'
        self.deny_reason(self.ask(question(rev='yes, low stakes')))

    def test_ask_me_session_still_gets_brief_format_checks(self):
        self.fake_sessioneer('{"ok": true, "tags": ["ask me"]}')
        self.deny_reason(self.ask(without(question(rev='yes, low stakes'), 'Why:')))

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

    RISKY = ['push', 'forc', 'delet', 'remov', 'rewrit', 'rebas', 'reset', 'send', 'sent', 'email', 'sms', 'charg',
             'deploy', 'publish', 'prod', 'drop', 'truncat', 'wip', 'overwrit', 'destroy', 'kill', 'merg', 'migrat',
             'purg', 'revok', 'credential', 'secret', 'token', 'password', 'dns', 'notif', 'post', 'upload', 'pay',
             'release', 'archiv']

    def test_excluded_stems_make_a_question_ineligible(self):
        for word in self.RISKY:
            with self.subTest(word=word):
                q = question(decide=f'whether to {word} it', rev='yes, low stakes')
                self.assert_silent(self.ask(q, session=f's-{word}'))

    def test_excluded_stems_match_with_suffixes(self):
        for word in ('pushing', 'pushed', 'deletes', 'removed', 'sends', 'deployed', 'publishing', 'forced', 'emails',
                     'charged', 'migrations', 'production', 'archived', 'Secrets', 'DNS'):
            with self.subTest(word=word):
                q = question(decide=f'about {word} now', rev='yes, low stakes')
                self.assert_silent(self.ask(q, session=f's-{word}'))

    def test_excluded_word_match_is_case_insensitive(self):
        self.assert_silent(self.ask(question(why='This touches PRODUCTION data', rev='yes, low stakes')))

    def test_stem_matches_only_at_word_start(self):
        q = question(decide='whether to use the compost layout', rev='yes, low stakes')
        self.assertIn('Decided by default:', self.deny_reason(self.ask(q)))

    def test_excluded_word_in_option_description_excludes(self):
        q = question(rev='yes, low stakes', options=[{'label': 'Alpha (Recommended)', 'description': 'Delete it. Next: delete.'},
                                                     {'label': 'Beta', 'description': 'Next: keep.'}])
        self.assert_silent(self.ask(q))

    def test_excluded_word_in_option_label_excludes(self):
        q = question(rev='yes, low stakes', options=[{'label': 'Alpha (Recommended)', 'description': 'Next: a.'},
                                                     {'label': 'Force push', 'description': 'Next: b.'}])
        self.assert_silent(self.ask(q))

    def test_risky_option_does_not_hide_missing_parts(self):
        q = without(question(rev='yes, low stakes', options=[{'label': 'Alpha (Recommended)', 'description': 'Delete it. Next: x.'},
                                                              {'label': 'Beta', 'description': 'Next: y.'}]), 'Why:')
        self.assertIn('why:', self.deny_reason(self.ask(q)).lower())

    def test_hyphenated_low_stakes_is_accepted_as_eligible(self):
        self.assertIn('Decided by default:', self.deny_reason(self.ask(question(rev='yes, low-stakes'))))

    # --- fail-open decay ---
    def ask_at(self, now, *questions, session='s1'):
        self.env['BRIEF_NOW'] = str(now)
        return self.ask(*questions, session=session)

    def test_counter_restarts_after_thirty_minutes(self):
        bad = without(question(), 'Why:')
        t0 = 1_800_000_000
        self.deny_reason(self.ask_at(t0, bad))
        self.deny_reason(self.ask_at(t0 + 10, bad))
        self.deny_reason(self.ask_at(t0 + 31 * 60, bad))
        self.deny_reason(self.ask_at(t0 + 31 * 60 + 5, bad))
        self.assert_allowed_with_warning(self.ask_at(t0 + 31 * 60 + 10, bad))

    def test_third_denial_within_thirty_minutes_still_opens(self):
        bad = without(question(), 'Why:')
        t0 = 1_800_000_000
        self.deny_reason(self.ask_at(t0, bad))
        self.deny_reason(self.ask_at(t0 + 10 * 60, bad))
        self.assert_allowed_with_warning(self.ask_at(t0 + 25 * 60, bad))

    def test_stale_denials_never_open_when_spaced_out(self):
        bad = without(question(), 'Why:')
        t0 = 1_800_000_000
        for i in range(5):
            self.deny_reason(self.ask_at(t0 + i * 31 * 60, bad))

    def test_decay_is_measured_from_the_last_denial(self):
        bad = without(question(), 'Why:')
        t0 = 1_800_000_000
        self.deny_reason(self.ask_at(t0, bad))
        self.deny_reason(self.ask_at(t0 + 20 * 60, bad))
        self.assert_allowed_with_warning(self.ask_at(t0 + 45 * 60, bad))

    # --- missing session id ---
    def test_missing_or_empty_session_id_never_fails_open_and_writes_nothing(self):
        bad = without(question(), 'Why:')
        for sid in (None, ''):
            with self.subTest(session_id=sid):
                payload = {'hook_event_name': 'PreToolUse', 'tool_name': 'AskUserQuestion', 'tool_input': {'questions': [bad]}}
                if sid is not None:
                    payload['session_id'] = sid
                for _ in range(4):
                    self.assertIn('why:', self.deny_reason(self.run_hook(payload)).lower())
                state = Path(self.env['BRIEF_STATE_DIR'])
                self.assertEqual([p for p in state.rglob('*') if p.is_file()] if state.exists() else [], [])

    # --- marker position ---
    def test_marker_must_start_a_line(self):
        q = question()
        q['question'] = q['question'].replace('Where:', 'somewhere:')
        self.assertIn('context:', self.deny_reason(self.ask(q)).lower())

    def test_marker_mid_line_is_not_accepted(self):
        q = question()
        q['question'] = q['question'].replace('\nWhy:', ' Why:')
        self.assertIn('why:', self.deny_reason(self.ask(q)).lower())

    def test_indented_marker_is_accepted(self):
        q = question()
        q['question'] = '\n'.join('   ' + line for line in q['question'].split('\n'))
        self.assert_silent(self.ask(q))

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


def brief(context='Two test files differ.', decide='Apply the fixes now', why='They are small and green', risk='low',
          no_answer='I wait', header='Fixes', options=None, multi=False):
    """A question in the current format: Decide, Context, Why, Risk and an optional If no answer."""
    lines = [f'Decide: {decide}?', f'Context: {context}', f'Why: {why}.', f'Risk: {risk}']
    if no_answer:
        lines.append(f'If no answer: {no_answer}.')
    if options is None:
        options = [{'label': 'Apply (Recommended)', 'description': 'Next: I edit the files.'},
                   {'label': 'Skip', 'description': 'Next: I leave them.'}]
    return {'question': '\n'.join(lines), 'header': header, 'options': options, 'multiSelect': multi}


class CurrentFormatTest(unittest.TestCase):
    """Decide, Context, Why and Risk are required; If no answer is optional; lines stay short."""

    setUp = DecisionBriefHookTest.setUp
    run_hook = DecisionBriefHookTest.run_hook
    ask = DecisionBriefHookTest.ask
    assert_silent = DecisionBriefHookTest.assert_silent
    deny_reason = DecisionBriefHookTest.deny_reason

    def test_a_complete_brief_is_allowed(self):
        self.assert_silent(self.ask(brief(risk='high, touches the shared branch')))
        self.assert_silent(self.ask(brief(risk='irreversible')))

    def test_if_no_answer_may_be_left_out(self):
        self.assert_silent(self.ask(brief(risk='high', no_answer='')))

    def test_each_part_is_required_and_named(self):
        for marker, named in (('Decide:', 'decide:'), ('Context:', 'context:'), ('Why:', 'why:'), ('Risk:', 'risk:')):
            with self.subTest(marker=marker):
                reason = self.deny_reason(self.ask(without(brief(risk='high'), marker), session=f'n-{marker}'))
                self.assertIn(named, reason.lower())

    def test_risk_must_be_low_high_or_irreversible(self):
        for value in ('maybe', 'medium', 'yes', ''):
            with self.subTest(value=value):
                self.assertIn('risk:', self.deny_reason(self.ask(brief(risk=value), session=f'r-{value}')).lower())

    def test_low_risk_is_decided_by_default_and_other_risks_are_asked(self):
        self.assertIn('Decided by default:', self.deny_reason(self.ask(brief(risk='low'))))
        self.assertIn('Decided by default:', self.deny_reason(self.ask(brief(risk='Low, undo with git revert'))))
        for risk in ('high', 'irreversible'):
            self.assert_silent(self.ask(brief(risk=risk)))

    def test_a_risky_word_keeps_a_low_risk_question_asked(self):
        self.assert_silent(self.ask(brief(risk='low', decide='Push the branch')))

    def test_a_long_line_is_denied_and_named(self):
        reason = self.deny_reason(self.ask(brief(risk='high', why='x' * 200)))
        self.assertIn('why', reason.lower())
        self.assertIn('140', reason)

    def test_a_long_option_description_is_denied(self):
        options = [{'label': 'Apply (Recommended)', 'description': 'Next: ' + 'y' * 250}, {'label': 'Skip', 'description': 'Next: no.'}]
        self.assertIn('option', self.deny_reason(self.ask(brief(risk='high', options=options))).lower())

    def test_a_long_question_is_denied(self):
        q = brief(risk='high')
        q['question'] += '\n' + ('extra detail. ' * 60)
        self.assertIn('question is', self.deny_reason(self.ask(q)))

    def test_limits_can_be_changed_for_tests(self):
        self.env['BRIEF_LINE_MAX'] = '20'
        self.assertIn('20', self.deny_reason(self.ask(brief(risk='high'))))


if __name__ == '__main__':
    unittest.main()
