"""ai/hooks/rule-inject.py + ai/hooks/lessons.py: lessons from the Dibs cache ride along with the rules.

Every run uses a temp LESSON_CACHE, temp state dir and temp HOME; refresh is off unless a test turns it on
with a stub command. Nothing touches the real home or a real Dibs.
"""
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_rule_inject_hook import HOOK, HookBase, make_stub  # noqa: E402
from test_work_line_hook import WorkBase  # noqa: E402

LESSON_LINE = re.compile(r'^\[lesson (\d+)\] (.*)$', re.M)
LATE_PHRASE = 'arrived after the call ran'
CWD = '/home/andres/www/dotfiles'


def lesson(id, summary=None, triggers=('git commit',), group='dotfiles', area='Personal Projects', hits=1,
           last_seen='2026-11-01', **extra):
    return {'id': id, 'summary': summary if summary is not None else f'summary {id}', 'triggers': list(triggers),
            'group': group, 'area': area, 'hits': hits, 'last_seen': last_seen, **extra}


class LessonBase(HookBase):
    def setUp(self):
        super().setUp()
        self.cache = self.tmp / 'lessons.json'
        self.env.update({'LESSON_CACHE': str(self.cache), 'LESSON_REFRESH': 'off'})
        self.env.pop('LESSON_CAP', None)
        self.env.pop('LESSON_TTL', None)
        self.env.pop('LESSON_REFRESH_CMD', None)
        self.env.pop('LESSON_RETRY', None)

    def write_cache(self, lessons, generated=None):
        self.cache.write_text(json.dumps({'generated': time.time() if generated is None else generated,
                                          'lessons': lessons}))

    def ids(self, out):
        """Lesson ids in the order the hook printed them."""
        return [int(m.group(1)) for m in LESSON_LINE.finditer(out['additionalContext'])] if out else []


class LessonInjectTest(LessonBase):
    """Group: selection. Which lessons are eligible for an event and in what order."""

    def test_lessons_are_appended_to_the_rules_in_one_additional_context(self):
        self.write_cache([lesson(11, 'Run Pint before the commit')])
        out = self.bash('git commit -m x', cwd=CWD)
        ctx = out['additionalContext']
        self.assertIn('TEXT-732', ctx)
        self.assertIn('Lessons for this action:', ctx)
        self.assertIn('[lesson 11] Run Pint before the commit', ctx)
        self.assertLess(ctx.index('Rules for this action:'), ctx.index('Lessons for this action:'))
        self.assertNotIn('permissionDecision', out)

    def test_no_cache_entry_for_the_key_adds_no_lessons_section(self):
        self.write_cache([lesson(11, triggers=['test run'])])
        out = self.bash('git commit -m x', cwd=CWD)
        self.assertNotIn('Lessons for this action:', out['additionalContext'])
        self.assertIn('TEXT-732', out['additionalContext'])

    def test_hyphenated_keys_match_space_triggers(self):
        self.write_cache([lesson(1, triggers=['test file']), lesson(2, triggers=['git commit']),
                          lesson(3, triggers=['git-commit'])])
        out = self.run_hook(hook_event_name='PreToolUse', tool_name='Edit',
                            tool_input={'file_path': '/x/tests/FooTest.php'}, cwd=CWD)
        self.assertEqual(self.ids(out), [1])

    def test_a_lesson_with_several_triggers_is_eligible_for_each(self):
        self.write_cache([lesson(5, triggers=['git commit', 'git push'])])
        self.assertEqual(self.ids(self.bash('git commit -m x', cwd=CWD)), [5])
        self.assertEqual(self.ids(self.bash('git push', cwd=CWD, session_id='s2')), [5])

    def test_lessons_for_a_key_without_rules_are_delivered_without_the_late_notice(self):
        self.write_cache([lesson(7, triggers=['git add all'])])
        out = self.bash('git add -A', cwd=CWD)
        self.assertEqual(self.ids(out), [7])
        self.assertNotIn(LATE_PHRASE, out['additionalContext'])
        self.assertNotIn('Rules for this action:', out['additionalContext'])

    def test_late_notice_comes_from_rules_only(self):
        self.write_cache([lesson(7)])
        self.assertIn(LATE_PHRASE, self.bash('git commit -m x', cwd=CWD)['additionalContext'])
        self.write_cache([lesson(7), lesson(8)])
        out = self.bash('git commit -m again', cwd=CWD)  # rules already delivered, lesson 8 is new
        self.assertEqual(self.ids(out), [8])
        self.assertNotIn(LATE_PHRASE, out['additionalContext'])

    def test_draft_lessons_are_never_injected(self):
        self.write_cache([lesson(1, draft=True), lesson(2, draft=False), lesson(3)])
        self.assertEqual(sorted(self.ids(self.bash('git commit -m x', cwd=CWD))), [2, 3])

    def test_only_draft_lessons_leave_no_section(self):
        self.write_cache([lesson(1, draft=True)])
        self.assertNotIn('Lessons for this action:', self.bash('git commit -m x', cwd=CWD)['additionalContext'])

    def test_project_lessons_come_before_others_regardless_of_hits(self):
        self.write_cache([lesson(1, group='other', hits=99), lesson(2, group='dotfiles', hits=1),
                          lesson(3, group='elsewhere', hits=50), lesson(4, group='dotfiles', hits=2)])
        self.assertEqual(self.ids(self.bash('git commit -m x', cwd=CWD)), [4, 2, 1, 3])

    def test_project_match_normalizes_names_and_matches_any_cwd_component(self):
        self.write_cache([lesson(1, group='Other', hits=9), lesson(2, group='My Cool-Project', hits=1)])
        out = self.bash('git commit -m x', cwd='/home/andres/www/my_cool.project/app/Http')
        self.assertEqual(self.ids(out), [2, 1])

    def test_without_cwd_there_is_no_project_tier(self):
        self.write_cache([lesson(1, hits=1), lesson(2, hits=5)])
        self.assertEqual(self.ids(self.bash('git commit -m x')), [2, 1])

    def test_order_within_a_tier_is_hits_then_last_seen_then_id(self):
        self.write_cache([lesson(10, hits=1, last_seen='2026-11-09'),
                          lesson(11, hits=3, last_seen='2026-01-01'),
                          lesson(12, hits=3, last_seen='2026-02-01'),
                          lesson(14, hits=2, last_seen='2026-05-05'),
                          lesson(13, hits=2, last_seen='2026-05-05')])
        self.assertEqual(self.ids(self.bash('git commit -m x', cwd=CWD)), [12, 11, 13, 14, 10])

    def test_undated_lessons_rank_after_dated_ones_at_equal_hits(self):
        self.write_cache([lesson(1, hits=2, last_seen=''), lesson(2, hits=2, last_seen='2000-01-01'),
                          lesson(3, hits=3, last_seen=''), lesson(4, hits=2, last_seen='')])
        self.assertEqual(self.ids(self.bash('git commit -m x', cwd=CWD)), [3, 2, 1, 4])

    def test_default_cap_is_five(self):
        self.write_cache([lesson(i, hits=100 - i) for i in range(1, 9)])
        self.assertEqual(self.ids(self.bash('git commit -m x', cwd=CWD)), [1, 2, 3, 4, 5])

    def test_lesson_cap_env_overrides_the_cap(self):
        self.write_cache([lesson(i, hits=100 - i) for i in range(1, 9)])
        env = {**self.env, 'LESSON_CAP': '2'}
        self.assertEqual(self.ids(self.bash('git commit -m x', cwd=CWD, env=env)), [1, 2])

    def test_the_cap_applies_after_the_project_tier_ordering(self):
        self.write_cache([lesson(1, group='other', hits=99), lesson(2, hits=1), lesson(3, hits=2)])
        env = {**self.env, 'LESSON_CAP': '2'}
        self.assertEqual(self.ids(self.bash('git commit -m x', cwd=CWD, env=env)), [3, 2])

    def test_prompt_without_keys_gets_no_lessons(self):
        self.write_cache([lesson(1, triggers=['git commit', 'peer prompt'])])
        out = self.prompt('hello', cwd=CWD)
        self.assertNotIn('Lessons for this action', out['additionalContext'])
        self.assertNotIn('[lesson', out['additionalContext'])

    def test_prompt_with_keys_gets_lessons(self):
        self.write_cache([lesson(1, triggers=['peer prompt'])])
        out = self.prompt('[sessioneer peer: a · /x · master] hi', cwd=CWD)
        self.assertEqual(self.ids(out), [1])
        self.assertIn('TEXT-928', out['additionalContext'])

    def test_read_events_without_keys_stay_silent(self):
        self.write_cache([lesson(1)])
        self.assertIsNone(self.run_hook(hook_event_name='PreToolUse', tool_name='Read', tool_input={}, cwd=CWD))


class LessonFormatTest(LessonBase):
    """Group: rendering. One short line per lesson, bounded size."""

    def test_header_and_one_line_per_lesson(self):
        self.write_cache([lesson(1, hits=3, triggers=['git add all']), lesson(2, hits=2, triggers=['git add all'])])
        ctx = self.bash('git add -A', cwd=CWD)['additionalContext']
        tail = ctx[ctx.index('Lessons for this action:'):]
        self.assertEqual(tail.splitlines(), ['Lessons for this action:', '[lesson 1] summary 1', '[lesson 2] summary 2'])

    def test_newlines_in_a_summary_become_spaces(self):
        self.write_cache([lesson(1, 'first line\nsecond line\r\nthird')])
        ctx = self.bash('git commit -m x', cwd=CWD)['additionalContext']
        self.assertIn('[lesson 1] first line second line', ctx)
        self.assertEqual(len(LESSON_LINE.findall(ctx)), 1)
        self.assertNotIn('\nsecond line', ctx)

    def test_summary_is_cut_to_120_characters(self):
        self.write_cache([lesson(1, 'x' * 300), lesson(2, 'y' * 120, hits=0), lesson(3, 'z' * 119, hits=0)])
        ctx = self.bash('git commit -m x', cwd=CWD)['additionalContext']
        self.assertIn('[lesson 1] ' + 'x' * 120 + '\n', ctx + '\n')
        self.assertNotIn('x' * 121, ctx)
        self.assertIn('[lesson 2] ' + 'y' * 120, ctx)
        self.assertIn('[lesson 3] ' + 'z' * 119, ctx)

    def test_five_long_lessons_stay_under_1000_characters(self):
        self.write_cache([lesson(100 + i, 'w' * 300, triggers=['git add all'], hits=10 - i) for i in range(7)])
        ctx = self.bash('git add -A', cwd=CWD)['additionalContext']
        self.assertEqual(len(LESSON_LINE.findall(ctx)), 5)
        self.assertLess(len(ctx), 1000)


    def test_control_and_non_printable_characters_are_stripped(self):
        self.write_cache([lesson(1, 'a\x1b[31mb\x00c\u202ed caf\u00e9', triggers=['git add all'])])
        ctx = self.bash('git add -A', cwd=CWD)['additionalContext']
        for char in ('\x1b', '\x00', '\u202e'):
            self.assertNotIn(char, ctx)
        self.assertIn('[lesson 1] a[31mbcd caf\u00e9', ctx.splitlines())


class LessonTotalSizeTest(LessonBase):
    """Group: the 10000 character limit. Lessons that do not fit are left out and stay undelivered."""

    def setUp(self):
        super().setUp()
        self.env['LESSON_CAP'] = '30'

    def big_rule(self, rule_id, size):
        path = self.tmp / 'rules.md'
        path.write_text(path.read_text().replace(f'TEXT-{rule_id}\n', 'R' * size + '\n'))

    def assert_fits_and_marks_only_printed(self, first, again, size):
        ctx = first['additionalContext']
        printed = self.ids(first)
        self.assertLessEqual(len(ctx), 10000)
        self.assertIn('R' * size, ctx)
        self.assertTrue(0 < len(printed) < 30, printed)
        for _, text in LESSON_LINE.findall(ctx):
            self.assertEqual(text[:120], 'w' * 120)  # a lesson is dropped whole, not cut short
        state = (self.tmp / 'state' / 's1-main').read_text().split()
        self.assertEqual(sorted(int(x.split(':')[1]) for x in state if x.startswith('lesson:')), sorted(printed))
        second = again()
        rest = self.ids(second)
        self.assertEqual(sorted(printed + rest), list(range(1, 31)))

    def test_lessons_that_do_not_fit_beside_rules_are_dropped_and_not_marked(self):
        self.big_rule(732, 8000)
        self.write_cache([lesson(i, 'w' * 120, hits=100 - i) for i in range(1, 31)])
        first = self.bash('git commit -m x', cwd=CWD)
        self.assertIn('TEXT-737', first['additionalContext'])
        self.assertIn(LATE_PHRASE, first['additionalContext'])
        self.assert_fits_and_marks_only_printed(first, lambda: self.bash('git commit -m x', cwd=CWD), 8000)

    def test_prompt_with_reminder_and_large_rule_stays_within_the_limit(self):
        self.big_rule(928, 8500)
        self.write_cache([lesson(i, 'w' * 120, triggers=['peer prompt'], hits=100 - i) for i in range(1, 31)])
        text = '[sessioneer peer: a \u00b7 /x \u00b7 master] hi'
        first = self.prompt(text, cwd=CWD)
        self.assertIn('1226', first['additionalContext'])
        self.assert_fits_and_marks_only_printed(first, lambda: self.prompt(text, cwd=CWD), 8500)


class LessonDedupeTest(LessonBase):
    """Group: delivered state. A lesson goes out once per session and agent, and resets with the rules."""

    def test_second_call_in_a_session_does_not_repeat_a_lesson(self):
        self.write_cache([lesson(1)])
        self.assertEqual(self.ids(self.bash('git commit -m x', cwd=CWD)), [1])
        self.assertIsNone(self.bash('git commit -m again', cwd=CWD))

    def test_cap_leaves_lessons_for_the_next_call(self):
        self.write_cache([lesson(i, hits=100 - i) for i in range(1, 5)])
        env = {**self.env, 'LESSON_CAP': '2'}
        self.assertEqual(self.ids(self.bash('git commit -m x', cwd=CWD, env=env)), [1, 2])
        second = self.bash('git commit -m x', cwd=CWD, env=env)
        self.assertEqual(self.ids(second), [3, 4])
        self.assertNotIn('TEXT-732', second['additionalContext'])  # rules were delivered with the first call
        self.assertIsNone(self.bash('git commit -m x', cwd=CWD, env=env))

    def test_lessons_are_delivered_even_when_the_rules_already_were(self):
        self.assertIsNotNone(self.bash('git commit -m x', cwd=CWD))  # rules only, empty cache
        self.write_cache([lesson(1)])
        out = self.bash('git commit -m x', cwd=CWD)
        self.assertEqual(self.ids(out), [1])
        self.assertNotIn('TEXT-732', out['additionalContext'])

    def test_delivery_is_recorded_as_lesson_line_in_the_rules_state_file(self):
        self.write_cache([lesson(42)])
        self.bash('git commit -m x', cwd=CWD, session_id='sess9')
        lines = (self.tmp / 'state' / 'sess9-main').read_text().split()
        self.assertIn('lesson:42', lines)
        self.assertIn('732@1', lines)

    def test_a_lesson_for_another_trigger_is_not_marked_delivered(self):
        self.write_cache([lesson(42, triggers=['git push'])])
        self.bash('git commit -m x', cwd=CWD, session_id='sess9')
        state = (self.tmp / 'state' / 'sess9-main').read_text().split()
        self.assertNotIn('lesson:42', state)
        self.assertEqual(self.ids(self.bash('git push', cwd=CWD, session_id='sess9')), [42])

    def test_a_new_session_gets_the_lessons_again(self):
        self.write_cache([lesson(1)])
        self.bash('git commit -m x', cwd=CWD)
        self.assertEqual(self.ids(self.bash('git commit -m x', cwd=CWD, session_id='s2')), [1])

    def test_subagents_have_their_own_delivered_set(self):
        self.write_cache([lesson(1)])
        self.bash('git commit -m x', cwd=CWD)
        self.assertEqual(self.ids(self.bash('git commit -m x', cwd=CWD, agent_id='a1')), [1])
        self.assertIsNone(self.bash('git commit -m x', cwd=CWD, agent_id='a1'))

    def test_session_start_compact_clear_resume_reset_lessons(self):
        self.write_cache([lesson(1)])
        for source in ('compact', 'clear', 'resume'):
            self.assertEqual(self.ids(self.bash('git commit -m x', cwd=CWD)), [1], source)
            self.assertIsNone(self.bash('git commit -m x', cwd=CWD), source)
            self.run_hook(hook_event_name='SessionStart', source=source)
        self.assertEqual(self.ids(self.bash('git commit -m x', cwd=CWD)), [1])

    def test_session_start_startup_keeps_delivered_lessons(self):
        self.write_cache([lesson(1)])
        self.bash('git commit -m x', cwd=CWD)
        self.run_hook(hook_event_name='SessionStart', source='startup')
        self.assertIsNone(self.bash('git commit -m x', cwd=CWD))

    def test_a_revised_rule_resend_does_not_resend_a_delivered_lesson(self):
        self.write_cache([lesson(1)])
        self.bash('git commit -m x', cwd=CWD)
        (self.tmp / 'rules.md').write_text((self.tmp / 'rules.md').read_text().replace('732@1', '732@2'))
        out = self.bash('git commit -m x', cwd=CWD)
        self.assertIn('TEXT-732', out['additionalContext'])
        self.assertEqual(self.ids(out), [])


class LessonFailSilentTest(LessonBase):
    """Group: sad paths. A broken cache never blocks the hook or the rules."""

    def assert_rules_still_delivered(self, session):
        out = self.bash('git commit -m x', cwd=CWD, session_id=session)
        self.assertIn('TEXT-732', out['additionalContext'])
        self.assertNotIn('[lesson', out['additionalContext'])

    def test_missing_cache(self):
        self.assert_rules_still_delivered('a')

    def test_cache_that_is_not_json_or_not_an_object(self):
        for i, raw in enumerate(('', 'not json', '\x00\xff', '[]', '"x"', '42', 'null', '{"lessons": 5}',
                                 '{"lessons": null}', '{"generated": "now", "lessons": {"a": 1}}')):
            self.cache.write_text(raw)
            self.assert_rules_still_delivered(f's{i}')

    def test_unreadable_cache(self):
        self.cache.mkdir()  # a directory where the file should be
        self.assert_rules_still_delivered('a')

    def test_entries_with_wrong_types_or_missing_fields_are_skipped(self):
        bad = [None, 5, 'x', [], {}, {'id': 1}, {'summary': 'no id', 'triggers': ['git commit']},
               {'id': 'two', 'summary': 's', 'triggers': ['git commit']},
               {'id': 3, 'summary': None, 'triggers': ['git commit']},
               {'id': 4, 'summary': 's', 'triggers': 'git commit'},
               {'id': 5, 'summary': 's', 'triggers': [None, 7]},
               {'id': 6, 'summary': 's'}]
        self.write_cache(bad + [lesson(99, 'the good one')])
        out = self.bash('git commit -m x', cwd=CWD)
        self.assertIn('TEXT-732', out['additionalContext'])
        self.assertEqual(self.ids(out), [99])

    def test_entry_with_bad_hits_or_last_seen_does_not_hide_good_ones(self):
        self.write_cache([lesson(1, hits='many'), lesson(2, last_seen=None), lesson(3, hits=5)])
        out = self.bash('git commit -m x', cwd=CWD)
        self.assertIn(3, self.ids(out))
        self.assertEqual(self.ids(out)[0], 3)

    def test_bad_lesson_cap_falls_back_without_failing(self):
        self.write_cache([lesson(i, hits=100 - i) for i in range(1, 9)])
        for cap in ('abc', '', '-1'):
            out = self.bash('git commit -m x', cwd=CWD, env={**self.env, 'LESSON_CAP': cap}, session_id='c' + cap)
            self.assertIn('TEXT-732', out['additionalContext'])

    def test_a_fifo_at_the_cache_path_does_not_hang_the_hook(self):
        os.mkfifo(self.cache)
        event = {'session_id': 's1', 'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
                 'tool_input': {'command': 'git commit -m x'}, 'cwd': CWD}
        proc = subprocess.run([str(HOOK)], input=json.dumps(event), capture_output=True, text=True, env=self.env,
                              timeout=5)
        self.assertEqual((proc.returncode, proc.stderr), (0, ''))
        self.assertIn('TEXT-732', proc.stdout)

    def test_unwritable_cache_location_is_silent(self):
        env = {**self.env, 'LESSON_CACHE': str(self.tmp / 'no' / 'such' / 'dir' / 'x.json')}
        out = self.bash('git commit -m x', cwd=CWD, env=env)
        self.assertIn('TEXT-732', out['additionalContext'])


class LessonRefreshBase(LessonBase):
    def setUp(self):
        super().setUp()
        self.marker = self.tmp / 'marker'
        self.stub = self.tmp / 'refresh-stub'
        make_stub(self.stub, counter=self.marker)
        self.env['LESSON_REFRESH'] = 'on'
        self.env['LESSON_REFRESH_CMD'] = str(self.stub)

    def runs(self, wait=3.0):
        deadline = time.time() + wait
        while time.time() < deadline:
            if self.marker.exists() and self.marker.read_text().strip():
                break
            time.sleep(0.05)
        return len(self.marker.read_text().split()) if self.marker.exists() else 0

    def assert_no_refresh(self):
        time.sleep(0.7)
        self.assertEqual(self.runs(wait=0), 0)


class LessonRefreshTest(LessonRefreshBase):
    """Group: background refresh. Stale or missing cache starts a detached refresh; the hook never waits."""

    def test_missing_cache_starts_a_refresh(self):
        self.bash('git commit -m x', cwd=CWD)
        self.assertEqual(self.runs(), 1)

    def test_stale_cache_starts_a_refresh_with_the_default_ttl(self):
        self.write_cache([lesson(1)], generated=time.time() - 7200)
        out = self.bash('git commit -m x', cwd=CWD)
        self.assertEqual(self.runs(), 1)
        self.assertEqual(self.ids(out), [1])  # the stale cache is still used for this call

    def test_fresh_cache_does_not_start_a_refresh(self):
        self.write_cache([lesson(1)], generated=time.time() - 60)
        self.bash('git commit -m x', cwd=CWD)
        self.assert_no_refresh()

    def test_lesson_ttl_env_sets_the_age_limit(self):
        env = {**self.env, 'LESSON_TTL': '30'}
        self.write_cache([lesson(1)], generated=time.time() - 10)
        self.bash('git commit -m x', cwd=CWD, env=env)
        self.assert_no_refresh()
        self.write_cache([lesson(1)], generated=time.time() - 120)
        self.bash('git commit -m x', cwd=CWD, env=env, session_id='s2')
        self.assertEqual(self.runs(), 1)

    def test_lesson_refresh_off_disables_it(self):
        env = {**self.env, 'LESSON_REFRESH': 'off'}
        self.bash('git commit -m x', cwd=CWD, env=env)
        self.assert_no_refresh()

    def test_cache_without_a_usable_generated_counts_as_stale(self):
        self.env['LESSON_RETRY'] = '0'
        for gen in ('x', None):
            self.cache.write_text(json.dumps({'generated': gen, 'lessons': [lesson(1)]}))
            self.marker.unlink(missing_ok=True)
            self.bash('git commit -m x', cwd=CWD, session_id=f'g{gen}')
            self.assertEqual(self.runs(), 1, gen)

    def test_the_hook_does_not_wait_for_a_slow_refresh(self):
        make_stub(self.stub, counter=self.marker)
        text = self.stub.read_text().replace("printf '%s' ''", 'sleep 3')
        self.stub.write_text(text)
        started = time.time()
        self.bash('git commit -m x', cwd=CWD)  # run_hook waits for the pipes: the child must be detached from them
        self.assertLess(time.time() - started, 1.0)
        self.assertEqual(self.runs(), 1)

    def test_refresh_command_is_shlex_split(self):
        args = self.tmp / 'args'
        make_stub(self.stub, counter=self.marker, args=args)
        self.env['LESSON_REFRESH_CMD'] = f"{self.stub} --flag 'two words'"
        self.bash('git commit -m x', cwd=CWD)
        self.assertEqual(self.runs(), 1)
        time.sleep(0.2)
        self.assertEqual(args.read_text().strip(), '--flag two words')

    def test_broken_refresh_command_is_silent(self):
        self.env['LESSON_REFRESH_CMD'] = str(self.tmp / 'does-not-exist')
        out = self.bash('git commit -m x', cwd=CWD)
        self.assertIn('TEXT-732', out['additionalContext'])
        self.env['LESSON_REFRESH_CMD'] = "unbalanced 'quote"
        out = self.bash('git commit -m x', cwd=CWD, session_id='s2')
        self.assertIn('TEXT-732', out['additionalContext'])

    def assert_stale(self, raw):
        self.cache.write_text(raw)
        out = self.bash('git commit -m x', cwd=CWD)
        self.assertIn('TEXT-732', out['additionalContext'])
        self.assertEqual(self.runs(), 1)

    def test_generated_in_the_future_counts_as_stale(self):
        self.assert_stale(json.dumps({'generated': time.time() + 86400, 'lessons': [lesson(1)]}))

    def test_generated_infinity_counts_as_stale(self):
        self.assert_stale('{"generated": Infinity, "lessons": []}')

    def test_huge_integer_generated_counts_as_stale(self):
        self.assert_stale(json.dumps({'generated': 10 ** 400, 'lessons': [lesson(1)]}))

    def test_deeply_nested_json_is_malformed_and_triggers_a_refresh(self):
        self.assert_stale('[' * 200000)


class LessonBackoffTest(LessonRefreshBase):
    """Group: refresh backoff. At most one refresh per LESSON_RETRY seconds, tracked by <cache>.refresh."""

    def setUp(self):
        super().setUp()
        self.retry_marker = Path(str(self.cache) + '.refresh')
        self.calls = 0

    def call(self, env=None):
        self.calls += 1
        out = self.bash('git commit -m x', cwd=CWD, session_id=f'b{self.calls}', env=env or self.env)
        self.assertIn('TEXT-732', out['additionalContext'])

    def assert_runs(self, count):
        deadline = time.time() + 3
        while time.time() < deadline and self.runs(wait=0) < count:
            time.sleep(0.05)
        time.sleep(0.7)  # an extra spawn would show up by now
        self.assertEqual(self.runs(wait=0), count)

    def age_marker(self, seconds):
        stamp = time.time() - seconds
        os.utime(self.retry_marker, (stamp, stamp))

    def test_missing_cache_starts_only_one_refresh_and_writes_the_marker(self):
        self.call()
        self.call()
        self.assert_runs(1)
        self.assertTrue(self.retry_marker.is_file())

    def test_stale_cache_starts_only_one_refresh(self):
        self.write_cache([lesson(1)], generated=time.time() - 7200)
        self.call()
        self.call()
        self.assert_runs(1)

    def test_default_retry_is_300_seconds(self):
        self.call()
        self.assert_runs(1)
        self.age_marker(200)
        self.call()
        self.assert_runs(1)
        self.age_marker(400)
        self.call()
        self.assert_runs(2)
        self.call()  # the new attempt renewed the marker
        self.assert_runs(2)

    def test_lesson_retry_env_sets_the_interval(self):
        env = {**self.env, 'LESSON_RETRY': '30'}
        self.call(env)
        self.assert_runs(1)
        self.age_marker(10)
        self.call(env)
        self.assert_runs(1)
        self.age_marker(60)
        self.call(env)
        self.assert_runs(2)

    def test_lesson_retry_zero_disables_the_backoff(self):
        env = {**self.env, 'LESSON_RETRY': '0'}
        self.call(env)
        self.assert_runs(1)
        self.call(env)
        self.assert_runs(2)

    def test_no_refresh_when_the_marker_cannot_be_written(self):
        (self.tmp / 'afile').write_text('')
        for retry in ('300', '0'):
            self.call({**self.env, 'LESSON_CACHE': str(self.tmp / 'afile' / 'lessons.json'), 'LESSON_RETRY': retry})
        self.assert_runs(0)

class LessonsForTypesTest(LessonBase):
    """Group: rule_inject.lessons_for_types, lessons picked by work-line type for the guard."""

    def setUp(self):
        super().setUp()
        spec = importlib.util.spec_from_file_location('rule_inject_under_test', HOOK)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def call(self, types, session='s1', agent=None, cwd=CWD, parts=(), env=None):
        with mock.patch.dict(os.environ, env or self.env, clear=True):
            return self.module.lessons_for_types(types, session, agent, cwd, list(parts))

    def state_ids(self, name='s1-main'):
        path = self.tmp / 'state' / name
        words = path.read_text().split() if path.is_file() else []
        return sorted(int(w.split(':')[1]) for w in words if w.startswith('lesson:'))

    @staticmethod
    def printed(result):
        return [int(m.group(1)) for m in LESSON_LINE.finditer('\n'.join(result))]

    def test_returns_one_string_with_header_and_ranked_formatted_lines(self):
        self.write_cache([lesson(1, 'x' * 300, triggers=['code'], group='other', hits=9),
                          lesson(2, 'two\nlines\x1b', triggers=['code'], hits=1),
                          lesson(3, triggers=['code'], hits=2), lesson(4, triggers=['code'], draft=True)])
        self.assertEqual(self.call(['code']), ['Lessons for this action:\n[lesson 3] summary 3\n'
                                              '[lesson 2] two lines\n[lesson 1] ' + 'x' * 120])

    def test_nothing_matching_returns_an_empty_list(self):
        self.assertEqual(self.call(['code']), [])  # no cache
        self.write_cache([lesson(1, triggers=['docs'])])
        for types in (['code'], [], ['research']):
            self.assertEqual(self.call(types), [], types)
        self.assertEqual(self.state_ids(), [])

    def test_hyphenated_types_match_space_triggers(self):
        self.write_cache([lesson(1, triggers=['live site']), lesson(2, triggers=['live-site']),
                          lesson(3, triggers=['live repo'])])
        self.assertEqual(self.printed(self.call(['live-site'])), [1])

    def test_a_type_does_not_expand_to_its_rule_keys(self):
        self.write_cache([lesson(1, triggers=['git commit']), lesson(2, triggers=['git'])])
        self.assertEqual(self.printed(self.call(['git'])), [2])
        self.assertEqual(self.state_ids(), [2])

    def test_several_types_make_one_string_without_duplicates(self):
        self.write_cache([lesson(1, triggers=['code', 'tests'], hits=3), lesson(2, triggers=['tests'], hits=2),
                          lesson(3, triggers=['code'], hits=1)])
        result = self.call(['code', 'tests'])
        self.assertEqual(len(result), 1)
        self.assertEqual(self.printed(result), [1, 2, 3])

    def test_cap_and_dedupe_across_calls(self):
        self.write_cache([lesson(i, triggers=['code'], hits=10 - i) for i in range(1, 4)])
        env = {**self.env, 'LESSON_CAP': '2'}
        self.assertEqual(self.printed(self.call(['code'], env=env)), [1, 2])
        self.assertEqual(self.state_ids(), [1, 2])
        self.assertEqual(self.printed(self.call(['code'], env=env)), [3])
        self.assertEqual(self.call(['code'], env=env), [])

    def test_delivered_set_is_per_session_and_agent(self):
        self.write_cache([lesson(1, triggers=['code'])])
        self.call(['code'])
        self.assertEqual(self.printed(self.call(['code'], agent='a1')), [1])
        self.assertEqual(self.printed(self.call(['code'], session='s2')), [1])
        self.assertEqual(self.state_ids('s1-a1'), [1])

    def test_delivered_set_is_shared_with_the_hook_both_ways(self):
        self.write_cache([lesson(1, triggers=['git', 'git commit'])])
        self.call(['git'])
        self.assertNotIn('[lesson', self.bash('git commit -m x', cwd=CWD)['additionalContext'])
        self.bash('git commit -m x', cwd=CWD, session_id='s2')
        self.assertEqual(self.call(['git'], session='s2'), [])

    def test_stays_within_the_limit_with_parts_and_marks_only_what_fits(self):
        self.write_cache([lesson(i, 'w' * 120, triggers=['code'], hits=100 - i) for i in range(1, 31)])
        env = {**self.env, 'LESSON_CAP': '30'}
        parts = ['p' * 5000, 'q' * 4000]
        result = self.call(['code'], parts=parts, env=env)
        self.assertEqual(len(result), 1)
        self.assertLessEqual(len('\n\n'.join(parts + result)), 10000)
        printed = self.printed(result)
        self.assertTrue(0 < len(printed) < 30, printed)
        self.assertEqual(self.state_ids(), sorted(printed))

    def test_no_room_returns_nothing_and_marks_nothing(self):
        self.write_cache([lesson(1, 'w' * 120, triggers=['code'])])
        for size in (9990, 10000, 20000):
            self.assertEqual(self.call(['code'], parts=['p' * size]), [], size)
        self.assertEqual(self.state_ids(), [])

    def test_never_raises(self):
        self.cache.write_text('[' * 200000)
        self.assertEqual(self.call(['code']), [])
        self.write_cache([lesson(1, triggers=['code'])])
        self.assertEqual(self.printed(self.call(['code'], cwd=None)), [1])
        self.assertIsInstance(self.call([None, 5], session='s2'), list)
        (self.tmp / 'afile').write_text('')
        env = {**self.env, 'RULE_STATE_DIR': str(self.tmp / 'afile')}
        self.assertIsInstance(self.call(['code'], session='s3', env=env), list)


class WorkLineLessonTest(WorkBase):
    """Group: dibs-block.py guard appends lessons for a claimed work line's types; lessons never cause a deny."""

    def setUp(self):
        super().setUp()
        self.cache = self.root / 'lessons.json'
        self.env.update({'LESSON_CACHE': str(self.cache), 'LESSON_REFRESH': 'off'})
        for name in ('LESSON_CAP', 'LESSON_TTL', 'LESSON_RETRY', 'LESSON_REFRESH_CMD'):
            self.env.pop(name, None)

    def write_cache(self, *lessons):
        self.cache.write_text(json.dumps({'generated': time.time(), 'lessons': list(lessons)}))

    def context(self, out):
        self.assert_not_denied(out)
        return self.ev(out)['additionalContext']

    def test_allowed_call_gets_rules_and_lessons_in_additional_context(self):
        self.write_cache(lesson(1, triggers=['code'], group='other', hits=9), lesson(2, triggers=['code'], group='repo'))
        ctx = self.context(self.read(self.say('[work 5 | Fix | code]')))
        self.assertIn('TEXT-live-repo', ctx)
        self.assertIn('Lessons for this action:\n[lesson 2] summary 2\n[lesson 1] summary 1', ctx)

    def test_deny_to_show_rules_carries_lessons_once(self):
        self.write_cache(lesson(1, triggers=['code']))
        tid = self.say('[work 5 | Change | code]')
        out = self.touch(tid)
        reason = self.assert_denied(out)
        self.assertIn('TEXT-live-repo', reason)
        self.assertIn('[lesson 1] summary 1', reason)
        self.assertNotIn('additionalContext', self.ev(out))
        retry = self.touch(tid)
        self.assert_not_denied(retry)
        self.assertNotIn('[lesson 1]', json.dumps(retry))

    def test_lessons_alone_do_not_deny_a_mutating_call(self):
        self.write_cache(lesson(1, triggers=['research']))
        ctx = self.context(self.touch(self.say('[work 5 | Look | research]')))
        self.assertIn('[lesson 1] summary 1', ctx)
        self.assertNotIn(LATE_PHRASE, ctx)
        self.assertEqual(self.held(), {'5'})

    def test_new_lessons_with_already_delivered_rules_do_not_deny(self):
        self.context(self.read(self.say('[work 5 | First | code]')))
        self.write_cache(lesson(1, triggers=['code']))
        ctx = self.context(self.touch(self.say('[work 7 | Second | code]', append=True)))
        self.assertIn('[lesson 1] summary 1', ctx)
        self.assertNotIn('TEXT-live-repo', ctx)
        self.assertNotIn(LATE_PHRASE, ctx)

    def test_a_lessons_only_delivery_does_not_use_up_the_rules_hold(self):
        self.write_cache(lesson(1, triggers=['research']))
        self.assertIn('[lesson 1]', self.context(self.touch(self.say('[work 5 | Look | research]'))))
        reason = self.assert_denied(self.touch(self.say('[work 5 | Now change | code]', append=True)))
        self.assertIn('TEXT-live-repo', reason)

    def test_types_pick_their_own_lessons_only(self):
        self.write_cache(lesson(1, triggers=['git commit']), lesson(2, triggers=['git']),
                         lesson(3, triggers=['live site']), lesson(4, triggers=['docs']))
        ctx = self.context(self.read(self.say('[work 5 | Mixed | git+live-site]')))
        self.assertEqual(sorted(int(m.group(1)) for m in LESSON_LINE.finditer(ctx)), [2, 3])

    def test_a_lesson_matching_two_work_lines_is_sent_once(self):
        self.write_cache(lesson(1, triggers=['code', 'docs']))
        ctx = self.context(self.read(self.say('[work 5 | One | code]', '[work 7 | Two | docs]')))
        self.assertEqual(ctx.count('[lesson 1]'), 1)

    def test_dedupe_is_shared_with_rule_inject(self):
        self.write_cache(lesson(1, triggers=['git', 'git commit']))
        self.assertIn('[lesson 1]', self.context(self.read(self.say('[work 5 | Commit | git]'))))
        proc = subprocess.run([str(HOOK)], text=True, capture_output=True, env=self.env,
                              input=json.dumps({'session_id': 'sess-1', 'hook_event_name': 'PreToolUse',
                                                'tool_name': 'Bash', 'tool_input': {'command': 'git commit -m x'}}))
        self.assertEqual(proc.stdout.strip(), '')

    def test_output_with_large_rules_and_two_lines_stays_within_the_limit(self):
        rules = self.root / 'rules.md'
        text = rules.read_text()
        for key in ('live-repo', 'md-edit'):
            text = text.replace(f'TEXT-{key}\n', f'TEXT-{key} ' + 'R' * 3800 + '\n')
        rules.write_text(text)
        self.write_cache(*[lesson(i, 'w' * 120, triggers=['code' if i <= 20 else 'docs']) for i in range(1, 41)])
        self.env['LESSON_CAP'] = '30'
        ctx = self.context(self.read(self.say('[work 5 | One | code]', '[work 7 | Two | docs]')))
        self.assertIn('[lesson ', ctx)
        self.assertLessEqual(len(ctx), 10000)

    def test_refused_work_line_delivers_no_lessons_and_marks_none(self):
        self.write_cache(lesson(1, triggers=['research']))
        out = self.read(self.say('[work 6 | closed | research]'))
        self.assertNotIn('[lesson', json.dumps(out))
        ctx = self.context(self.read(self.say('[work 5 | open | research]', append=True)))
        self.assertIn('[lesson 1]', ctx)

    # `none` lines (contract 2): lessons travel with the notice and rules; lessons alone never hold a call.
    def test_none_line_gets_rules_lessons_and_the_notice_without_a_claim(self):
        self.write_cache(lesson(1, triggers=['code']))
        ctx = self.context(self.read(self.say('[work none | Small | code]')))
        for text in ('TEXT-live-repo', '[lesson 1] summary 1'):
            self.assertIn(text, ctx)
        self.assertIn('next prompt', ctx.lower())
        self.assert_untouched()

    def test_none_line_deny_to_show_rules_carries_lessons_once(self):
        self.write_cache(lesson(1, triggers=['code']))
        tid = self.say('[work none | Small | code]')
        reason = self.assert_denied(self.touch(tid))
        for text in ('TEXT-live-repo', '[lesson 1] summary 1', 'Please retry the call.'):
            self.assertIn(text, reason)
        self.assertIsNone(self.touch(tid))
        self.assert_untouched()

    def test_none_line_with_lessons_only_does_not_deny(self):
        self.write_cache(lesson(1, triggers=['research']))
        ctx = self.context(self.touch(self.say('[work none | Look | research]')))
        self.assertIn('[lesson 1] summary 1', ctx)
        self.assertNotIn(LATE_PHRASE, ctx)
        self.assert_untouched()

    def test_none_line_types_pick_their_own_lessons_only(self):
        self.write_cache(lesson(1, triggers=['git commit']), lesson(2, triggers=['git']),
                         lesson(3, triggers=['live site']), lesson(4, triggers=['docs']))
        ctx = self.context(self.read(self.say('[work none | Mixed | git+live-site]')))
        self.assertEqual(sorted(int(m.group(1)) for m in LESSON_LINE.finditer(ctx)), [2, 3])

    def test_broken_cache_leaves_the_guard_unchanged(self):
        self.cache.write_text('not json')
        reason = self.assert_denied(self.touch(self.say('[work 5 | Change | code]')))
        self.assertIn('TEXT-live-repo', reason)
        self.assertNotIn('[lesson', reason)
        self.assertEqual(self.held(), {'5'})


if __name__ == '__main__':
    unittest.main()
