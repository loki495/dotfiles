"""ai/hooks/parent-notify.py: reports a child's Stop / PermissionRequest to Sessioneer through `sessioneer --child-report`.

Intent notes:
 - silent no-op (exit 0, no stdout, no CLI call) without SESSIONEER_SELF, on bad input and for other events;
 - Stop: detail is the last status line among the last 3 non-empty lines, else empty; reported even when
   stop_hook_active is true; kind turn_end;
 - PermissionRequest: kind blocked; detail per tool (AskUserQuestion question, Bash command, file path, bare name);
 - detail cut to 300 characters, newlines become spaces; the CLI is run as an argument list (no shell);
 - the CLI failing, missing or hanging past 5 s never changes the exit code or stdout.
Never calls the real sessioneer: a stub on PATH (or SESSIONEER_BIN) records its argv.
Assumption (not stated by the Contract): the argv is exactly [--child-report, KIND, --detail, DETAIL]; the 200
character command cut and the 300 character detail cut both count characters, and the tool name plus space come
before the command, so a long Bash detail is `Bash ` + 200 characters.
"""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import unittest

HOOK = Path(__file__).resolve().parents[1] / 'ai' / 'hooks' / 'parent-notify.py'
LINES = ['Safe to archive this session.', 'Continue in this session: finishing the tests.',
         'Continue in a different session: the infra half.', 'Waiting on Andres: a decision.',
         'Waiting on Andres to run: x.', 'Waiting on Andres to review: x.', 'Waiting on Andres to decide: x.',
         'Waiting on other work: job 8.', 'All planned work is done.']

STUB = '''#!/usr/bin/env python3
import json, os, sys, time
with open(os.environ['STUB_LOG'], 'a') as f:
    f.write(json.dumps(sys.argv[1:]) + '\\n')
if os.environ.get('STUB_SLEEP'):
    time.sleep(float(os.environ['STUB_SLEEP']))
sys.exit(int(os.environ.get('STUB_EXIT', '0')))
'''


class ParentNotifyHookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        (t / 'bin').mkdir()
        stub = t / 'bin' / 'sessioneer'
        stub.write_text(STUB)
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
        self.stub = stub
        self.log = t / 'calls.log'
        self.env = {k: v for k, v in os.environ.items() if k not in ('SESSIONEER_SELF', 'SESSIONEER_BIN')}
        self.env.update({'PATH': f'{t / "bin"}:{os.environ["PATH"]}', 'STUB_LOG': str(self.log), 'SESSIONEER_SELF': 'cc-kid',
                         'HOME': str(t / 'home')})

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def run_hook(self, payload, env=None, raw=None, timeout=30):
        data = raw if raw is not None else json.dumps(payload)
        return subprocess.run([sys.executable, str(HOOK)], input=data, capture_output=True, text=True, timeout=timeout,
                              env={**self.env, **(env or {})})

    def stop(self, message, **extra):
        return self.run_hook({'hook_event_name': 'Stop', 'session_id': 's1', 'last_assistant_message': message, **extra})

    def perm(self, tool, tool_input, **env):
        return self.run_hook({'hook_event_name': 'PermissionRequest', 'session_id': 's1', 'tool_name': tool, 'tool_input': tool_input},
                             env=env or None)

    def assert_silent(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, '')

    def test_hook_file_exists_and_is_executable(self):
        self.assertTrue(HOOK.is_file(), 'parent-notify.py is missing')
        self.assertTrue(os.access(HOOK, os.X_OK), 'parent-notify.py is not executable')
        self.assertTrue(HOOK.read_text().startswith('#!'), 'parent-notify.py has no shebang')
        self.assertIn('python3', HOOK.read_text().splitlines()[0])

    # --- Stop ---
    def test_stop_reports_turn_end_with_the_status_line(self):
        for line in LINES:
            self.log.unlink(missing_ok=True)
            p = self.stop(f'All done with the work.\n\n{line}\n')
            self.assert_silent(p)
            self.assertEqual(self.calls(), [['--child-report', 'turn_end', '--detail', line]], line)

    def test_stop_strips_the_status_line(self):
        p = self.stop('text\n   Waiting on Andres: which branch?   \n')
        self.assert_silent(p)
        self.assertEqual(self.calls(), [['--child-report', 'turn_end', '--detail', 'Waiting on Andres: which branch?']])

    def test_stop_without_a_status_line_reports_an_empty_detail(self):
        p = self.stop('I did the thing.\nIt works.')
        self.assert_silent(p)
        self.assertEqual(self.calls(), [['--child-report', 'turn_end', '--detail', '']])

    def test_stop_with_empty_or_missing_message_reports_an_empty_detail(self):
        for payload in ({'hook_event_name': 'Stop'}, {'hook_event_name': 'Stop', 'last_assistant_message': ''},
                        {'hook_event_name': 'Stop', 'last_assistant_message': None}):
            self.log.unlink(missing_ok=True)
            self.assert_silent(self.run_hook(payload))
            self.assertEqual(self.calls(), [['--child-report', 'turn_end', '--detail', '']], payload)

    def test_the_last_matching_line_among_the_last_three_wins(self):
        p = self.stop('Waiting on Andres: first\nAll planned work is done.\nthanks')
        self.assert_silent(p)
        self.assertEqual(self.calls(), [['--child-report', 'turn_end', '--detail', 'All planned work is done.']])

    def test_a_status_line_outside_the_last_three_non_empty_lines_is_ignored(self):
        p = self.stop('Safe to archive this session.\na\nb\nc')
        self.assert_silent(p)
        self.assertEqual(self.calls(), [['--child-report', 'turn_end', '--detail', '']])

    def test_blank_lines_do_not_count_toward_the_last_three(self):
        p = self.stop('Safe to archive this session.\n\n\nb\n\n\nc\n\n')
        self.assert_silent(p)
        self.assertEqual(self.calls(), [['--child-report', 'turn_end', '--detail', 'Safe to archive this session.']])

    def test_a_phrase_inside_a_longer_line_counts_and_the_whole_line_is_the_detail(self):
        p = self.stop('Final: Continue in this session: more tests, then review.')
        self.assert_silent(p)
        self.assertEqual(self.calls(), [['--child-report', 'turn_end', '--detail', 'Final: Continue in this session: more tests, then review.']])

    def test_stop_reports_even_when_stop_hook_active(self):
        p = self.stop('All planned work is done.', stop_hook_active=True)
        self.assert_silent(p)
        self.assertEqual(self.calls(), [['--child-report', 'turn_end', '--detail', 'All planned work is done.']])

    def test_stop_detail_is_cut_to_300_characters_and_newlines_become_spaces(self):
        line = 'Waiting on Andres: ' + 'x' * 500
        p = self.stop(line)
        self.assert_silent(p)
        detail = self.calls()[0][3]
        self.assertEqual(len(detail), 300)
        self.assertEqual(detail, line[:300])

    def test_stop_detail_boundary_300_kept_whole_301_cut(self):
        prefix = 'Waiting on Andres: '
        exact = prefix + 'x' * (300 - len(prefix))
        self.assertEqual(len(exact), 300)
        self.assert_silent(self.stop(exact))
        self.assertEqual(self.calls()[0][3], exact)
        over = prefix + 'x' * (301 - len(prefix))
        self.assertEqual(len(over), 301)
        self.assert_silent(self.stop(over))
        self.assertEqual(len(self.calls()[1][3]), 300)
        self.assertEqual(self.calls()[1][3], over[:300])

    def test_no_newline_survives_in_any_detail(self):
        p = self.perm('Bash', {'command': 'echo a\necho b\r\necho c'})
        self.assert_silent(p)
        detail = self.calls()[0][3]
        self.assertNotIn('\n', detail)
        self.assertTrue(detail.startswith('Bash echo a echo b'), detail)

    # --- PermissionRequest ---
    def test_permission_ask_user_question_uses_the_first_question(self):
        p = self.perm('AskUserQuestion', {'questions': [{'question': 'Which branch?', 'options': []}, {'question': 'second'}]})
        self.assert_silent(p)
        self.assertEqual(self.calls(), [['--child-report', 'blocked', '--detail', 'Which branch?']])

    def test_permission_ask_user_question_without_questions_is_just_blocked(self):
        for tool_input in ({}, {'questions': []}, {'questions': [{}]}):
            self.log.unlink(missing_ok=True)
            p = self.perm('AskUserQuestion', tool_input)
            self.assert_silent(p)
            self.assertEqual(len(self.calls()), 1, tool_input)
            self.assertEqual(self.calls()[0][:3], ['--child-report', 'blocked', '--detail'])

    def test_permission_bash_uses_name_and_command(self):
        p = self.perm('Bash', {'command': 'git push origin master', 'description': 'push'})
        self.assert_silent(p)
        self.assertEqual(self.calls(), [['--child-report', 'blocked', '--detail', 'Bash git push origin master']])

    def test_permission_command_is_cut_to_200_characters(self):
        p = self.perm('Bash', {'command': 'a' * 400})
        self.assert_silent(p)
        self.assertEqual(self.calls(), [['--child-report', 'blocked', '--detail', 'Bash ' + 'a' * 200]])

    def test_permission_file_tool_uses_the_file_path(self):
        p = self.perm('Edit', {'file_path': '/home/x/www/app.php', 'old_string': 'a', 'new_string': 'b'})
        self.assert_silent(p)
        self.assertEqual(self.calls(), [['--child-report', 'blocked', '--detail', 'Edit /home/x/www/app.php']])

    def test_permission_command_wins_over_file_path(self):
        p = self.perm('Weird', {'command': 'run it', 'file_path': '/tmp/x'})
        self.assert_silent(p)
        self.assertEqual(self.calls()[0][3], 'Weird run it')

    def test_permission_with_neither_is_the_bare_tool_name(self):
        p = self.perm('WebFetch', {'url': 'https://example.com'})
        self.assert_silent(p)
        self.assertEqual(self.calls(), [['--child-report', 'blocked', '--detail', 'WebFetch']])

    def test_permission_detail_is_cut_to_300_characters(self):
        p = self.perm('Edit', {'file_path': '/' + 'p' * 600})
        self.assert_silent(p)
        self.assertEqual(len(self.calls()[0][3]), 300)
        p = self.perm('AskUserQuestion', {'questions': [{'question': 'q' * 900}]})
        self.assertEqual(len(self.calls()[1][3]), 300)

    def test_permission_arguments_are_not_interpreted_by_a_shell(self):
        nasty = "$(touch HOOKED); `touch HOOKED2` ; 'quote' \"dq\" | cat > HOOKED3"
        marker = Path(self.tmp.name)
        p = self.perm('Bash', {'command': nasty})
        self.assert_silent(p)
        self.assertEqual(self.calls(), [['--child-report', 'blocked', '--detail', 'Bash ' + nasty]])
        for name in ('HOOKED', 'HOOKED2', 'HOOKED3'):
            self.assertFalse((marker / name).exists() or (Path.cwd() / name).exists(), name)

    def test_a_detail_starting_with_dashes_is_one_argument(self):
        p = self.perm('AskUserQuestion', {'questions': [{'question': '--kill everything'}]})
        self.assert_silent(p)
        self.assertEqual(self.calls(), [['--child-report', 'blocked', '--detail', '--kill everything']])

    # --- no-ops ---
    def test_no_op_without_sessioneer_self(self):
        for env in ({'SESSIONEER_SELF': ''},):
            self.assert_silent(self.run_hook({'hook_event_name': 'Stop', 'last_assistant_message': 'All planned work is done.'}, env=env))
        env = {k: v for k, v in self.env.items() if k != 'SESSIONEER_SELF'}
        p = subprocess.run([sys.executable, str(HOOK)], input=json.dumps({'hook_event_name': 'Stop', 'last_assistant_message': 'x'}),
                           capture_output=True, text=True, env=env)
        self.assert_silent(p)
        p = subprocess.run([sys.executable, str(HOOK)], input=json.dumps({'hook_event_name': 'PermissionRequest', 'tool_name': 'Bash', 'tool_input': {'command': 'ls'}}),
                           capture_output=True, text=True, env=env)
        self.assert_silent(p)
        self.assertEqual(self.calls(), [])

    def test_no_op_on_bad_input(self):
        for raw in ('', 'not json', '{', '[]', '"Stop"', 'null', '123', '{"hook_event_name": 5}', '\xff\xfe'):
            p = self.run_hook(None, raw=raw)
            self.assert_silent(p)
        self.assertEqual(self.calls(), [])

    def test_wrong_field_types_do_not_crash_or_report_garbage(self):
        for payload in ({'hook_event_name': 'Stop', 'last_assistant_message': 12},
                        {'hook_event_name': 'Stop', 'last_assistant_message': ['Safe to archive this session.']},
                        {'hook_event_name': 'PermissionRequest', 'tool_name': 'Bash', 'tool_input': 'ls'},
                        {'hook_event_name': 'PermissionRequest', 'tool_name': 'Bash', 'tool_input': {'command': ['ls']}},
                        {'hook_event_name': 'PermissionRequest', 'tool_name': 'AskUserQuestion', 'tool_input': {'questions': 'q'}},
                        {'hook_event_name': 'PermissionRequest', 'tool_input': {}}):
            p = self.run_hook(payload)
            self.assert_silent(p)

    def test_other_events_are_no_ops(self):
        for event in ('PreToolUse', 'PostToolUse', 'UserPromptSubmit', 'SessionStart', 'SubagentStop', 'Notification', 'stop', ''):
            self.assert_silent(self.run_hook({'hook_event_name': event, 'last_assistant_message': 'All planned work is done.',
                                              'tool_name': 'Bash', 'tool_input': {'command': 'ls'}}))
        self.assert_silent(self.run_hook({'last_assistant_message': 'All planned work is done.'}))
        self.assertEqual(self.calls(), [])

    # --- CLI trouble ---
    def test_cli_failure_is_silent_and_exits_zero(self):
        p = self.run_hook({'hook_event_name': 'Stop', 'last_assistant_message': 'All planned work is done.'}, env={'STUB_EXIT': '1'})
        self.assert_silent(p)
        self.assertEqual(len(self.calls()), 1)

    def test_missing_cli_is_silent(self):
        env = {'PATH': '/nonexistent-dir', 'SESSIONEER_BIN': ''}
        p = subprocess.run([sys.executable, str(HOOK)], input=json.dumps({'hook_event_name': 'Stop', 'last_assistant_message': 'x'}),
                           capture_output=True, text=True, env={**self.env, **env})
        self.assert_silent(p)
        p = self.run_hook({'hook_event_name': 'Stop', 'last_assistant_message': 'x'}, env={'SESSIONEER_BIN': '/nonexistent/sessioneer'})
        self.assert_silent(p)

    def test_slow_cli_is_cut_after_five_seconds(self):
        start = time.time()
        p = self.run_hook({'hook_event_name': 'Stop', 'last_assistant_message': 'All planned work is done.'}, env={'STUB_SLEEP': '30'}, timeout=20)
        elapsed = time.time() - start
        self.assert_silent(p)
        self.assertGreaterEqual(elapsed, 4.5, 'the hook should wait for the CLI up to 5 s')
        self.assertLess(elapsed, 12, 'the hook must not wait longer than about 5 s')

    def test_sessioneer_bin_overrides_path(self):
        other = Path(self.tmp.name) / 'other-sessioneer'
        other.write_text(STUB.replace("os.environ['STUB_LOG']", "os.environ['STUB_LOG2']"))
        other.chmod(other.stat().st_mode | stat.S_IEXEC)
        log2 = Path(self.tmp.name) / 'calls2.log'
        p = self.run_hook({'hook_event_name': 'Stop', 'last_assistant_message': 'All planned work is done.'},
                          env={'SESSIONEER_BIN': str(other), 'STUB_LOG2': str(log2)})
        self.assert_silent(p)
        self.assertEqual(self.calls(), [])
        self.assertEqual(json.loads(log2.read_text().splitlines()[0]), ['--child-report', 'turn_end', '--detail', 'All planned work is done.'])

    def test_the_hook_never_prints_a_decision_even_for_blocking_inputs(self):
        for payload in ({'hook_event_name': 'Stop', 'stop_hook_active': True, 'last_assistant_message': 'Waiting on Andres: x'},
                        {'hook_event_name': 'PermissionRequest', 'tool_name': 'Bash', 'tool_input': {'command': 'rm -rf /'}}):
            p = self.run_hook(payload)
            self.assertEqual((p.returncode, p.stdout), (0, ''))


if __name__ == '__main__':
    unittest.main()
