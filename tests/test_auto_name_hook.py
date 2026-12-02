"""Auto session name: dibs-block.py renames the Sessioneer session "<project> · <goal>" after a work line.
Only against a fake Dibs CLI and a fake sessioneer binary that logs its calls; temp dirs only."""
import json
import os
import stat
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_work_line_hook import WorkBase  # noqa: E402

FAKE = '''#!{py}
import json, os, sys
d = {dir!r}
args = sys.argv[1:]
open(d + "/calls.jsonl", "a").write(json.dumps(args) + "\\n")
if "--show" in args:
    if os.path.exists(d + "/show-fail"):
        sys.exit(3)
    if os.path.exists(d + "/show-raw"):
        print(open(d + "/show-raw").read()); sys.exit(0)
    print(json.dumps({{"custom_title": open(d + "/title").read() if os.path.exists(d + "/title") else ""}}))
elif "--set-name" in args:
    if os.path.exists(d + "/set-fail"):
        sys.exit(4)
    open(d + "/title", "w").write(args[args.index("--set-name") + 1])
'''


class AutoNameBase(WorkBase):
    def setUp(self):
        super().setUp()
        self.fake = self.root / 'fake'
        self.fake.mkdir()
        binary = self.root / 'sessioneer'
        binary.write_text(FAKE.format(py=sys.executable, dir=str(self.fake)))
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
        self.names = self.root / 'names'
        self.env.update({'SESSIONEER_BIN': str(binary), 'AUTO_NAME_STATE_DIR': str(self.names)})

    def sessioneer_calls(self, flag=None):
        path = self.fake / 'calls.jsonl'
        calls = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [c for c in calls if flag is None or flag in c]

    def renames(self):
        return [c[c.index('--set-name') + 1] for c in self.sessioneer_calls('--set-name')]

    def set_title(self, title):
        (self.fake / 'title').write_text(title)

    def work(self, line, **kw):
        return self.read(self.say(line, **kw))


class AutoNameTest(AutoNameBase):
    # intent: contract "id line renames": the project is the repo dir name, the goal the work line description.
    def test_id_line_renames(self):
        self.work('[work 5 | Fix the parser | code]')
        self.assertEqual(self.renames(), ['repo · Fix the parser'])
        call = self.sessioneer_calls('--set-name')[0]
        self.assertEqual(call[:2], ['--session', 'tester'])

    def test_rename_asks_for_json_show_of_same_session(self):
        self.work('[work 5 | Fix the parser | code]')
        show = self.sessioneer_calls('--show')[0]
        self.assertIn('--json', show)
        self.assertIn('tester', show)

    # intent: `new` renames too, from the line's description.
    def test_new_line_renames(self):
        self.work('[work new | Rework the importer | code+tests]')
        self.assertEqual(self.renames(), ['repo · Rework the importer'])

    # intent: `none` is a small edit; rename only while the name is still auto-generated (empty custom_title).
    def test_none_line_renames_with_empty_custom_title(self):
        self.work('[work none | Small edit | research]')
        self.assertEqual(self.renames(), ['repo · Small edit'])

    def test_none_line_keeps_a_custom_title(self):
        self.set_title('Andres picked this')
        self.work('[work none | Small edit | research]')
        self.assertEqual(self.renames(), [])

    def test_none_line_with_own_earlier_name_is_not_renamed(self):
        self.work('[work 5 | First goal | code]')
        self.assertEqual(self.renames(), ['repo · First goal'])
        self.work('[work none | Other small edit | research]', append=True)
        self.assertEqual(self.renames(), ['repo · First goal'])

    # intent: a name set by Andres or a launcher is never touched, worker titles included.
    def test_hand_set_name_preserved(self):
        self.set_title('My own name')
        self.work('[work 5 | Fix the parser | code]')
        self.assertEqual(self.renames(), [])
        self.assertEqual((self.fake / 'title').read_text(), 'My own name')

    def test_worker_title_preserved(self):
        self.set_title('[worker] build the thing')
        self.work('[work 5 | Fix the parser | code]')
        self.assertEqual(self.renames(), [])

    # intent: the hook's own earlier name (stored in the state file) is replaced by a new goal.
    def test_own_earlier_name_replaced_by_new_goal(self):
        self.work('[work 5 | First goal | code]')
        self.work('[work 7 | Second goal | code]', append=True)
        self.assertEqual(self.renames(), ['repo · First goal', 'repo · Second goal'])
        self.assertEqual((self.fake / 'title').read_text(), 'repo · Second goal')

    def test_stored_name_is_per_session(self):
        self.work('[work 5 | First goal | code]')
        files = [p for p in self.names.rglob('*') if p.is_file()]
        self.assertEqual(len(files), 1)
        self.assertIn('repo · First goal', files[0].read_text())

    def test_state_file_survives_a_fresh_hook_process(self):
        self.work('[work 5 | First goal | code]')
        self.work("[work 7 | Second goal | code]", append=True)
        self.assertEqual(self.renames()[-1], 'repo · Second goal')

    # intent: do not call --set-name again when the name is unchanged.
    def test_unchanged_goal_not_renamed_again(self):
        self.work('[work 5 | Same goal | code]')
        self.work('[work 5 | Same goal | code]', append=True)
        self.assertEqual(self.renames(), ['repo · Same goal'])

    # intent: goal is cut at about 50 characters on a word boundary, no newline in the name.
    def test_long_goal_truncated_at_word_boundary(self):
        goal = 'Rework the importer so that it streams large files without loading them into memory at once'
        self.work(f'[work 5 | {goal} | code]')
        (name,) = self.renames()
        self.assertTrue(name.startswith('repo · Rework the importer'))
        shown = name.removeprefix('repo · ')
        self.assertLessEqual(len(shown), 55)
        self.assertGreaterEqual(len(shown), 30)
        self.assertTrue(goal.startswith(shown.rstrip('.… ')))
        self.assertTrue(goal[len(shown.rstrip('.… ')):].startswith(' '), name)
        self.assertNotIn('\n', name)

    def test_short_goal_not_truncated(self):
        self.work('[work 5 | Exactly fine | code]')
        self.assertEqual(self.renames(), ['repo · Exactly fine'])

    def test_project_is_the_common_dir_repo_name_from_a_worktree(self):
        import subprocess
        git = ['git', '-C', str(self.repo), '-c', 'user.name=t', '-c', 'user.email=t@t']
        subprocess.run(git + ['commit', '-q', '--allow-empty', '-m', 'one'], check=True)
        wt = self.root / 'some-other-dir'
        subprocess.run(git + ['worktree', 'add', '-q', '-b', 'side', str(wt)], check=True)
        (wt / 'changed.txt').write_text('x')
        tid = self.say('[work 5 | Fix the parser | code]')
        self.read(tid, cwd=str(wt))
        self.assertEqual(self.renames(), ['repo · Fix the parser'])

    # intent: no SESSIONEER_SELF, no sessioneer call at all.
    def test_no_sessioneer_self_skips_everything(self):
        env = {k: v for k, v in self.env.items() if k != 'SESSIONEER_SELF'}
        self.env = env
        self.work('[work 5 | Fix the parser | code]')
        self.assertEqual(self.sessioneer_calls(), [])

    def test_empty_sessioneer_self_skips_everything(self):
        self.env['SESSIONEER_SELF'] = ''
        self.work('[work 5 | Fix the parser | code]')
        self.assertEqual(self.sessioneer_calls(), [])


class AutoNameFailureTest(AutoNameBase):
    # intent: every failure is silent; the work line is still processed (claim made, no deny).
    def assert_claimed(self, out):
        self.assertEqual(self.calls('claim')[0][1], '5')
        if out:
            self.assertNotEqual(self.ev(out).get('permissionDecision'), 'deny')

    def test_missing_cli(self):
        self.env['SESSIONEER_BIN'] = str(self.root / 'does-not-exist')
        self.assert_claimed(self.work('[work 5 | Fix the parser | code]'))

    def test_show_nonzero_exit(self):
        (self.fake / 'show-fail').write_text('')
        self.assert_claimed(self.work('[work 5 | Fix the parser | code]'))
        self.assertEqual(self.renames(), [])

    def test_show_bad_json(self):
        (self.fake / 'show-raw').write_text('not json {')
        self.assert_claimed(self.work('[work 5 | Fix the parser | code]'))
        self.assertEqual(self.renames(), [])

    def test_show_json_without_custom_title_counts_as_empty(self):
        (self.fake / 'show-raw').write_text('{"other": 1}')
        self.work('[work 5 | Fix the parser | code]')
        self.assertEqual(self.renames(), ['repo · Fix the parser'])

    def test_set_name_nonzero_exit(self):
        (self.fake / 'set-fail').write_text('')
        self.assert_claimed(self.work('[work 5 | Fix the parser | code]'))

    def test_failed_rename_stores_nothing_so_it_is_retried(self):
        (self.fake / 'set-fail').write_text('')
        self.work('[work 5 | Fix the parser | code]')
        (self.fake / 'set-fail').unlink()
        self.work('[work 5 | Fix the parser | code]', append=True)
        self.assertEqual(self.renames(), ['repo · Fix the parser', 'repo · Fix the parser'])
        self.assertEqual((self.fake / 'title').read_text(), 'repo · Fix the parser')

    def test_hanging_cli_times_out_without_blocking(self):
        slow = self.root / 'slow'
        slow.write_text(f'#!{sys.executable}\nimport time\ntime.sleep(60)\n')
        slow.chmod(0o755)
        self.env['SESSIONEER_BIN'] = str(slow)
        import time
        start = time.monotonic()
        self.assert_claimed(self.work('[work 5 | Fix the parser | code]'))
        self.assertLess(time.monotonic() - start, 20)

    def test_unwritable_state_dir_is_silent(self):
        blocker = self.root / 'blocker'
        blocker.write_text('a file, not a dir')
        self.env['AUTO_NAME_STATE_DIR'] = str(blocker / 'sub')
        self.assert_claimed(self.work('[work 5 | Fix the parser | code]'))


if __name__ == '__main__':
    unittest.main()
