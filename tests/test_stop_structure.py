"""ai/hooks/stop-structure.py: checks the section format of a final reply (Result ... Status) and reports style notes.

Intent per group:
- Forms: the closed heading set, order and status phrases decide the blocking problems.
- Fences: dibs blocks, [complete] and [work] lines after Status, and `##` inside code fences, are not structure.
- Bypass: `Format: plain (<reason>)` is allowed only for short replies with no decision, blocker or question.
- Modes and scope: untracked sessions and mode off report nothing; log turns problems into notes.
- Style notes: path, id and wording issues are only ever notes, never problems.
Pure stdin/stdout helper: no files, no network, no real state.
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

HELPER = Path(__file__).resolve().parents[1] / 'ai' / 'hooks' / 'stop-structure.py'
SAFE = 'Safe to archive this session.'
DONE = 'All planned work is done.'
STATUSES = (SAFE, 'Continue in this session: finishing the tests.', 'Continue in a different session: the infra half.',
            'Waiting on Andres: a decision.', 'Waiting on Andres to run: the migration.', 'Waiting on Andres to review: the diff.',
            'Waiting on Andres to decide: the name.', 'Waiting on other work: job 8.')

LIGHT = f'## Result\nThe fix is in.\n\n## Status\n{SAFE}'
FULL = ('## Result\nThe fix is in.\n\n## Unverified\nNot run against the live site.\n\n'
        f'## Links\n[the file](/home/x/a.py)\n\n## Status\n{SAFE}')


def run(message, tracked=True, peer=False, asked_question=False, mode='block', stdin=None, raw=False):
    if isinstance(message, str) and not raw:
        message = message.replace('## Status\n', '## Status\nThis session: nothing left\n')
        if message.startswith('Format: plain') and SAFE in message:
            message = message.replace(SAFE, 'This session: nothing left\n' + SAFE)
    payload = stdin if stdin is not None else json.dumps({'message': message, 'tracked': tracked, 'peer': peer,
                                                          'asked_question': asked_question, 'mode': mode})
    proc = subprocess.run([sys.executable, str(HELPER)], input=payload, capture_output=True, text=True)
    return proc


def check(message, **kw):
    proc = run(message, **kw)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise AssertionError(f'helper failed: rc={proc.returncode} out={proc.stdout!r} err={proc.stderr[-300:]!r}')
    return json.loads(proc.stdout)


def joined(items):
    return ' | '.join(items).lower()


class FormTest(unittest.TestCase):
    def test_output_shape_and_exit_code(self):
        proc = run(FULL)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(set(out), {'problems', 'notes', 'status', 'bypass', 'light', 'plans'})
        self.assertIsInstance(out['problems'], list)
        self.assertIsInstance(out['notes'], list)

    def test_full_form_is_valid_and_not_light(self):
        out = check(FULL)
        self.assertEqual(out['problems'], [])
        self.assertFalse(out['light'])
        self.assertEqual(out['status'], SAFE)
        self.assertIsNone(out['bypass'])

    def test_light_form_is_valid_and_reported_light(self):
        out = check(LIGHT)
        self.assertEqual(out['problems'], [])
        self.assertTrue(out['light'])

    def test_every_optional_section_is_accepted_when_non_empty(self):
        for name in ('Unverified', 'Blocked by', 'Waiting on', 'Links'):
            with self.subTest(name=name):
                out = check(f'## Result\nDone.\n\n## {name}\nSomething real.\n\n## Status\n{SAFE}')
                self.assertEqual(out['problems'], [])
                self.assertFalse(out['light'])

    def test_decisions_section_with_a_question_asked_is_valid(self):
        msg = f'## Result\nDone.\n\n## Decisions for Andres\nPick A or B.\n\n## Status\nWaiting on Andres: pick A or B.'
        self.assertEqual(check(msg, asked_question=True)['problems'], [])

    def test_status_phrases_are_accepted_and_reported(self):
        for status in STATUSES:
            with self.subTest(status=status):
                out = check(f'## Result\nDone.\n\n## Status\n{status}', asked_question=True)
                self.assertEqual(out['problems'], [])
                self.assertEqual(out['status'], status)

    def test_status_body_must_be_exactly_one_phrase(self):
        for body in ('All good.', f'{SAFE} Thanks for waiting.', f'{SAFE}\nAnd more text.', 'Continue in this session:',
                     'Safe to archive this session', ''):
            with self.subTest(body=body):
                out = check(f'## Result\nDone.\n\n## Status\n{body}')
                self.assertTrue(out['problems'], body)
                self.assertIsNone(out['status'])

    def test_unknown_heading_is_a_problem(self):
        out = check(f'## Result\nDone.\n\n## Summary\nMore.\n\n## Status\n{SAFE}')
        self.assertEqual(len(out['problems']), 1)
        self.assertIn('unknown heading', joined(out['problems']))

    def test_each_unknown_heading_is_reported(self):
        out = check(f'## Result\nDone.\n\n## Summary\nMore.\n\n## Notes\nx\n\n## Status\n{SAFE}')
        self.assertEqual(len(out['problems']), 2)

    def test_other_heading_levels_are_not_part_of_the_set(self):
        out = check(f'## Result\nDone.\n\n### Detail\nMore.\n\n## Status\n{SAFE}')
        self.assertEqual(out['problems'], [])

    def test_result_not_first_heading_is_a_problem(self):
        msg = f'## Unverified\nNot run.\n\n## Result\nDone.\n\n## Status\n{SAFE}'
        out = check(msg)
        self.assertTrue(out['problems'])
        self.assertIn('result', joined(out['problems']))

    def test_content_before_result_is_a_problem(self):
        out = check(f'Quick note first.\n\n## Result\nDone.\n\n## Status\n{SAFE}')
        self.assertTrue(out['problems'])

    def test_missing_result_is_a_problem(self):
        out = check(f'## Unverified\nNot run.\n\n## Status\n{SAFE}')
        self.assertTrue(out['problems'])
        self.assertIn('result', joined(out['problems']))

    def test_missing_status_is_a_problem(self):
        out = check('## Result\nDone.\n\n## Links\n[a](/x)')
        self.assertTrue(out['problems'])
        self.assertIn('status', joined(out['problems']))
        self.assertIsNone(out['status'])

    def test_status_not_last_section_is_a_problem(self):
        out = check(f'## Result\nDone.\n\n## Status\n{SAFE}\n\n## Links\n[a](/x)')
        self.assertTrue(out['problems'])
        self.assertIn('status', joined(out['problems']))

    def test_empty_optional_section_is_a_problem(self):
        out = check(f'## Result\nDone.\n\n## Unverified\n\n## Status\n{SAFE}')
        self.assertTrue(out['problems'])

    def test_empty_message_gives_no_decision_to_block(self):
        proc = run('')
        self.assertEqual(proc.returncode, 0)


class NoAskExcuseTest(unittest.TestCase):
    EXCUSES = ("This session is headless, so I couldn't ask which branch to use.",
               'I cannot ask Andres because this is a non-interactive session.',
               'Running non-interactively, I picked the default without asking.',
               'There is no one to answer in an unattended run.',
               'I did not\nconfirm the name: headless mode.')
    FINE = ('The headless browser test passes.', 'The headless launch did not start. I asked for the branch name.',
            'Headless sessions can ask Andres and block on a prompt.', "I couldn't ask the API for more rows.",
            '> This session is headless, so I could not ask.', 'The gate rejects "headless, so I could not ask" now.',
            'The gate rejects `headless, cannot ask` now.',
            'The headless worker finished without asking any questions.',
            'I fixed the installer so non-interactive runs no longer fail without a prompt.',
            'The unattended job did not answer the health check.',
            'The gate blocks a reply saying it could not ask because it is headless.')

    def reply(self, text):
        return f'## Result\n{text}\n\n## Status\n{SAFE}'

    def test_the_runtime_as_a_reason_not_to_ask_is_a_problem(self):
        for text in self.EXCUSES:
            with self.subTest(text=text):
                self.assertIn('not a reason to skip asking', joined(check(self.reply(text))['problems']))

    def test_it_also_applies_to_a_plain_reply(self):
        out = check(f'Format: plain (short)\n{self.EXCUSES[0]}\n{SAFE}')
        self.assertIn('not a reason to skip asking', joined(out['problems']))

    def test_other_uses_of_the_words_are_fine(self):
        for text in self.FINE:
            with self.subTest(text=text):
                self.assertEqual(check(self.reply(text))['problems'], [])

    def test_a_next_text_may_hold_a_comma(self):
        out = check(f'## Result\nDone.\n\n## Status\nPlan 5: 2 open steps: 6 (NEXT: Andres reviews, then merges), 7 (owner: Ana)\nSafe to archive this session.')
        self.assertEqual(out['problems'], [])
        self.assertEqual(out['plans'][0]['steps'], [6, 7])

    def test_an_owner_may_hold_parentheses(self):
        out = check('Format: plain (short)\nDone.\nThis session: docs (owner: Andres (push))\nSafe to archive this session.', raw=True)
        self.assertEqual(out['problems'], [])

    def test_plain_prose_may_start_with_plan_or_now(self):
        for first in ('Plan file updated.', 'Now: the file is updated.'):
            with self.subTest(first=first):
                out = check(f'Format: plain (short)\n{first}\nDone.\nThis session: nothing left\nSafe to archive this session.', raw=True)
                self.assertEqual(out['problems'], [])

    def test_a_turn_that_asked_and_an_untracked_session_are_not_checked(self):
        self.assertEqual(check(self.reply(self.EXCUSES[0]), asked_question=True)['problems'], [])
        self.assertEqual(check(self.reply(self.EXCUSES[0]), tracked=False)['problems'], [])


class FenceTest(unittest.TestCase):
    def test_fenced_dibs_block_after_status_is_ignored(self):
        msg = f'## Result\nDone.\n\n## Status\n{SAFE}\n\n```dibs\nnote 5: finished\n```'
        out = check(msg)
        self.assertEqual(out['problems'], [])
        self.assertEqual(out['status'], SAFE)

    def test_complete_and_work_lines_after_status_are_ignored(self):
        msg = f'## Result\nDone.\n\n## Status\n{SAFE}\n[complete 5 | sha=abc1234 | notes]\n[work 5 | next]'
        self.assertEqual(check(msg)['problems'], [])

    def test_hash_lines_inside_a_code_fence_are_not_headings(self):
        msg = f'## Result\nExample:\n\n```md\n## Summary\n## Status\nnot real\n```\n\n## Status\n{SAFE}'
        out = check(msg)
        self.assertEqual(out['problems'], [])
        self.assertEqual(out['status'], SAFE)

    def test_hash_lines_inside_a_dibs_block_before_status_are_not_headings(self):
        msg = f'## Result\nDone.\n\n```dibs\nnote 5: ## Extra\n```\n\n## Status\n{SAFE}'
        self.assertEqual(check(msg)['problems'], [])


class BypassTest(unittest.TestCase):
    OK = f'Format: plain (one word answer)\nYes.\n{SAFE}'

    def test_short_bypass_is_accepted_and_reason_recorded(self):
        out = check(self.OK)
        self.assertEqual(out['problems'], [])
        self.assertEqual(out['bypass'], {'accepted': True, 'reason': 'one word answer'})
        self.assertEqual(out['status'], SAFE)

    def test_eight_non_empty_lines_is_still_accepted_and_nine_is_refused(self):
        body = lambda n: 'Format: plain (short)\n' + '\n'.join(f'line {i}' for i in range(n - 3)) + f'\n{SAFE}'
        accepted = check(body(8))
        self.assertTrue(accepted['bypass']['accepted'])
        self.assertEqual(accepted['problems'], [])
        refused = check(body(9))
        self.assertFalse(refused['bypass']['accepted'])
        self.assertTrue(refused['problems'])

    def test_blank_lines_do_not_count_toward_the_limit(self):
        body = 'Format: plain (short)\n\n' + '\n\n'.join(f'line {i}' for i in range(5)) + f'\n\n{SAFE}'
        self.assertTrue(check(body)['bypass']['accepted'])

    def test_bypass_with_a_decisions_section_is_refused(self):
        msg = f'Format: plain (tiny)\n## Decisions for Andres\nPick A.\n{SAFE}'
        out = check(msg, asked_question=True)
        self.assertFalse(out['bypass']['accepted'])
        self.assertTrue(out['problems'])

    def test_bypass_with_a_blocked_by_section_is_refused(self):
        msg = f'Format: plain (tiny)\n## Blocked by\nThe API.\n{SAFE}'
        out = check(msg)
        self.assertFalse(out['bypass']['accepted'])
        self.assertTrue(out['problems'])

    def test_bypass_waiting_on_andres_is_refused(self):
        out = check('Format: plain (tiny)\nNeed a choice.\nWaiting on Andres: a choice.', asked_question=True)
        self.assertFalse(out['bypass']['accepted'])
        self.assertTrue(out['problems'])

    def test_bypass_with_a_question_line_is_refused(self):
        out = check(f'Format: plain (tiny)\nShould I go on?\n{SAFE}')
        self.assertFalse(out['bypass']['accepted'])
        self.assertTrue(out['problems'])

    def test_bypass_still_needs_the_status_phrase_last(self):
        for msg in ('Format: plain (tiny)\nYes.', f'Format: plain (tiny)\n{SAFE}\nExtra line after.'):
            with self.subTest(msg=msg):
                out = check(msg)
                self.assertTrue(out['problems'])

    def test_bypass_marker_must_be_the_first_non_empty_line(self):
        out = check(f'Yes.\nFormat: plain (late)\n{SAFE}')
        self.assertFalse(out['bypass'] and out['bypass']['accepted'])
        self.assertTrue(out['problems'])

    def test_bypass_without_a_reason_is_not_accepted(self):
        out = check(f'Format: plain\nYes.\n{SAFE}')
        self.assertFalse(out['bypass'] and out['bypass']['accepted'])
        self.assertTrue(out['problems'])


class ScopeAndModeTest(unittest.TestCase):
    BAD = f'## Result\nDone.\n\n## Summary\nUnknown.\n\n## Status\n{SAFE}'

    def test_peer_turn_with_the_light_form_has_no_problems(self):
        out = check(LIGHT, peer=True)
        self.assertEqual(out['problems'], [])
        self.assertTrue(out['light'])

    def test_untracked_session_never_has_problems(self):
        for msg in (self.BAD, 'no structure at all', '', f'Format: plain (x)\n{"x" * 5}\n' + '\n'.join('y' * 3 for _ in range(20))):
            with self.subTest(msg=msg[:20]):
                self.assertEqual(check(msg, tracked=False)['problems'], [])

    def test_mode_off_has_no_problems_and_no_notes(self):
        out = check(self.BAD + '\nPlease see /home/andres/x just now!', mode='off')
        self.assertEqual(out['problems'], [])
        self.assertEqual(out['notes'], [])

    def test_mode_log_moves_structure_issues_to_notes(self):
        out = check(self.BAD, mode='log')
        self.assertEqual(out['problems'], [])
        self.assertTrue(out['notes'])
        self.assertIn('would block', joined(out['notes']))
        self.assertIn('unknown heading', joined(out['notes']))

    def test_mode_block_keeps_them_as_problems(self):
        out = check(self.BAD, mode='block')
        self.assertTrue(out['problems'])
        self.assertNotIn('would block', joined(out['notes']))

    def test_decisions_section_without_a_question_call_is_a_problem(self):
        msg = f'## Result\nDone.\n\n## Decisions for Andres\nPick A.\n\n## Status\nWaiting on Andres: pick A.'
        out = check(msg, asked_question=False)
        self.assertTrue(out['problems'])
        self.assertIn('askuserquestion', joined(out['problems']))
        self.assertEqual(check(msg, asked_question=True)['problems'], [])

    def test_decisions_section_in_an_untracked_session_is_not_checked(self):
        msg = f'## Result\nDone.\n\n## Decisions for Andres\nPick A.\n\n## Status\nWaiting on Andres: pick A.'
        self.assertEqual(check(msg, tracked=False, asked_question=False)['problems'], [])

    def test_decisions_problem_is_a_note_in_log_mode(self):
        msg = f'## Result\nDone.\n\n## Decisions for Andres\nPick A.\n\n## Status\nWaiting on Andres: pick A.'
        out = check(msg, asked_question=False, mode='log')
        self.assertEqual(out['problems'], [])
        self.assertTrue(out['notes'])

    def test_unreadable_input_allows(self):
        for payload in ('', 'not json', '[1, 2]', '{}', '{"message": null}', '\xff\xfe'):
            with self.subTest(payload=payload):
                proc = run(None, stdin=payload)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                if proc.stdout.strip():
                    self.assertEqual(json.loads(proc.stdout)['problems'], [])


class StyleNoteTest(unittest.TestCase):
    """Style findings are notes only; the structure around them stays valid."""

    def with_line(self, line, **kw):
        return check(f'## Result\n{line}\n\n## Status\n{SAFE}', **kw)

    def assert_note_only(self, line, needle=None):
        for mode in ('block', 'log'):
            out = self.with_line(line, mode=mode)
            self.assertEqual(out['problems'], [], (line, mode))
            self.assertTrue(out['notes'], (line, mode))
            if needle:
                self.assertIn(needle, joined(out['notes']), line)

    def assert_clean(self, line):
        out = self.with_line(line)
        self.assertEqual((out['problems'], out['notes']), ([], []), line)

    def test_bare_absolute_path_is_a_note(self):
        self.assert_note_only('I edited /home/andres/dotfiles/ai/hooks/stop-gate.sh today.')

    def test_bare_home_path_is_a_note(self):
        self.assert_note_only('The config lives in ~/dotfiles/ai/RULES.md now.')

    def test_path_in_a_code_span_or_link_is_clean(self):
        self.assert_clean('I edited `/home/andres/dotfiles/a.sh` and `~/x/y`.')
        self.assert_clean('I edited [a.sh](/home/andres/dotfiles/a.sh).')

    def test_path_in_a_fenced_block_is_clean(self):
        self.assert_clean('Output:\n\n```\n/home/andres/dotfiles/a.sh\n```')

    def test_bare_uuid_is_a_note(self):
        self.assert_note_only('Session 123e4567-e89b-12d3-a456-426614174000 finished.')

    def test_bare_task_id_is_a_note(self):
        self.assert_note_only('I closed task 2962 after the run.')

    def test_linked_task_or_uuid_is_clean(self):
        self.assert_clean('I closed [task 2962](https://dibs.example/2962) after the run.')
        self.assert_clean('Session [123e4567-e89b-12d3-a456-426614174000](https://s.example/123e4567-e89b-12d3-a456-426614174000) finished.')

    def test_exclamation_mark_is_a_note(self):
        self.assert_note_only('It works!')

    def test_filler_words_are_notes(self):
        for word in ('please', 'simply', 'just', 'quickly'):
            with self.subTest(word=word):
                self.assert_note_only(f'You need to {word} run the tests.', word)

    def test_lets_is_a_note(self):
        self.assert_note_only("Let's run the tests next.")

    def test_capitalised_filler_is_a_note(self):
        self.assert_note_only('Please run the tests next.')

    def test_words_inside_other_words_are_clean(self):
        self.assert_clean('The justice module and the simplest path stay unchanged.')

    def test_filler_word_in_a_code_span_is_clean(self):
        self.assert_clean('The flag is `--just` and nothing else changed.')

    def test_notes_do_not_break_the_status_or_light_flag(self):
        out = self.with_line('It works! See /home/andres/x just now.')
        self.assertEqual(out['status'], SAFE)
        self.assertTrue(out['light'])


class ClosingInventoryTest(unittest.TestCase):
    def reply(self, lines, status=SAFE):
        return check(f'## Result\nDone.\n\n## Status\n{lines}\n{status}', raw=True)

    def test_inventory_and_plan_parse(self):
        out = self.reply('Now: finishing review\nThis session: documentation (owner: Ana); tests (owner: Bo)\n'
                         'Plan 20: 2 open steps: 21 (owner: Ana), 22 (NEXT: review)\nPlan 30: closed')
        self.assertEqual(out['problems'], [])
        self.assertEqual(out['plans'], [
            {'id': 20, 'state': 'open', 'count': 2, 'steps': [21, 22]},
            {'id': 30, 'state': 'closed', 'count': 0, 'steps': []},
        ])

    def test_no_plans_and_other_status_remain_valid(self):
        out = self.reply('This session: nothing left', 'Waiting on Andres: a decision.')
        self.assertEqual(out['problems'], [])
        self.assertEqual(out['plans'], [])

    def test_invalid_inventories_and_plan_lines_block(self):
        for lines in ('', 'Now: x', 'This session: ', 'This session: tests',
                      'This session: tests (owner: )', 'This session: docs (owner: 3141), push (urgent)', 'This session: tests (owner: Ana); docs',
                      'This session: nothing left\nThis session: nothing left',
                      'Now: \nThis session: nothing left',
                      'Now: x\nNow: y\nThis session: nothing left',
                      'This session: nothing left\nNow: x',
                      'Plan 20: closed\nThis session: nothing left',
                      'This session: nothing left\nPlan 20: closed\nPlan 20: closed',
                      'This session: nothing left\nPlan 20: 2 open steps: 21 (owner: Ana)',
                      'This session: nothing left\nPlan 20: 1 open step: 21 (owner: )',
                      'This session: nothing left\nPlan 20: 2 open steps: 21 (owner: Ana), 21 (NEXT: do it)',
                      'This session: nothing left\nPlan 20: 1 open step: 21 (NEXT: )',
                      'This session: nothing left\nPlan 20: 2 open steps: 21 (owner: Ana), 22',
                      'This session: nothing left\nPlan 7: 0 open steps: garbage',
                      'This session: nothing left\nPlan 20: open',
                      'This session: nothing left\nPlan x: closed'):
            with self.subTest(lines=lines):
                self.assertTrue(self.reply(lines)['problems'], lines)

    def test_legacy_completion_has_migration_hint(self):
        out = self.reply('This session: nothing left', DONE)
        self.assertTrue(out['problems'])
        self.assertIn('safe to archive', joined(out['problems']))

    def test_plain_bypass_requires_inventory_and_counts_it(self):
        missing = check(f'Format: plain (short)\nYes.\n{SAFE}', raw=True)
        self.assertTrue(missing['problems'])
        for count, valid in ((8, True), (9, False)):
            msg = 'Format: plain (short)\n' + '\n'.join('x' for _ in range(count - 3))
            msg += f'\nThis session: nothing left\n{SAFE}'
            out = check(msg, raw=True)
            self.assertEqual(not bool(out['problems']), valid)


if __name__ == '__main__':
    unittest.main()
