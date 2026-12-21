"""Contract tests for the PARK gate in the PreToolUse quota check.

Intent: at quota state PARK the hook denies tool calls that change anything, and
allows only what is needed to checkpoint, hand off and release. In every other
state, and whenever the state is unknown, it never denies. Andres lifts a park
with `quota-check.sh --lift-park <key>`.

Most classification tests prime a cached PARK marker, so no `--next` call is made;
the fresh-check and caching paths have their own groups.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from test_quota_check_hook import HOOK, QuotaCheckBase

SESSION = 'source'
KEY = hashlib.sha256(SESSION.encode()).hexdigest()
OTHER_KEY = hashlib.sha256(b'other').hexdigest()


class ParkBase(QuotaCheckBase):
    def setUp(self):
        super().setUp()
        self.base = self.root / 'runtime' / 'agent-quota-check'

    def prime(self, state='PARK', age=0, session=SESSION):
        self.base.mkdir(parents=True, exist_ok=True)
        self.base.chmod(0o700)
        key = hashlib.sha256(session.encode()).hexdigest()
        (self.base / key).write_text('%d %s\n' % (int(time.time()) - age, state))

    def prime_timestamp_only(self):
        self.base.mkdir(parents=True, exist_ok=True)
        self.base.chmod(0o700)
        (self.base / KEY).write_text('%d\n' % int(time.time()))

    def lift_file(self, key=KEY):
        return self.base / (key + '.lift')

    def make_lift(self, key=KEY):
        self.base.mkdir(parents=True, exist_ok=True)
        self.base.chmod(0o700)
        self.lift_file(key).write_text('')

    def decide_state(self, state, trigger='quota'):
        self.response.write_text(json.dumps({'ok': True, 'trigger': trigger, 'state': state}))

    def call(self, tool, session=SESSION, env=None, **tool_input):
        payload = {'session_id': session, 'hook_event_name': 'PreToolUse',
                   'tool_name': tool, 'tool_input': tool_input}
        return self.run_hook(payload, env=env)

    def bash(self, command, **kw):
        return self.call('Bash', command=command, **kw)

    def decision(self, proc):
        """'deny' when the hook denies the call, else None."""
        self.assertEqual(proc.returncode, 0, proc.stderr)
        if not proc.stdout.strip():
            return None
        out = json.loads(proc.stdout)
        return out.get('hookSpecificOutput', {}).get('permissionDecision')

    def assert_denied(self, proc, msg=None):
        self.assertEqual(self.decision(proc), 'deny', msg or proc.stdout)
        details = json.loads(proc.stdout)['hookSpecificOutput']
        self.assertEqual(details['hookEventName'], 'PreToolUse')
        self.assertIsInstance(details['permissionDecisionReason'], str)
        self.assertTrue(details['permissionDecisionReason'])

    def assert_not_denied(self, proc, msg=None):
        self.assertIsNone(self.decision(proc), msg or proc.stdout)

    def reason(self, proc):
        return json.loads(proc.stdout)['hookSpecificOutput']['permissionDecisionReason']

    def bash_many(self, commands, env=None):
        """Run many Bash calls against one cached PARK marker, in parallel (cached calls
        only read the marker, and parallel calls are part of the Contract)."""
        self.prime()
        with ThreadPoolExecutor(max_workers=8) as pool:
            return list(pool.map(lambda c: self.bash(c, env=env), commands))

    def check_allowed(self, commands, env=None):
        for command, proc in zip(commands, self.bash_many(commands, env=env)):
            with self.subTest(command=command):
                self.assert_not_denied(proc)
                self.assert_silent(proc)
        self.assertEqual(self.calls_made(), [])

    def check_denied(self, commands, env=None):
        for command, proc in zip(commands, self.bash_many(commands, env=env)):
            with self.subTest(command=command):
                self.assert_denied(proc)
        self.assertEqual(self.calls_made(), [])


class DenyNonBashToolsTest(ParkBase):
    """Intent: at a cached PARK, file edits, subagents, unknown tools, Dibs claims
    and non-Dibs MCP tools are denied; the Dibs tools used to checkpoint and
    release are allowed."""

    DENIED = ['Edit', 'Write', 'MultiEdit', 'NotebookEdit', 'Agent', 'Task',
              'FrobnicateTool', 'mcp__dibs__todo_claim', 'mcp__dibs__todo_scaffold_plan',
              'mcp__plugin_x__do', 'mcp__other__read_thing']
    ALLOWED = ['mcp__dibs__todo_comment', 'mcp__dibs__todo_release', 'mcp__dibs__todo_complete',
               'mcp__dibs__todo_create', 'mcp__dibs__todo_show']

    def test_denied_tools(self):
        for tool in self.DENIED:
            with self.subTest(tool=tool):
                self.prime()
                self.assert_denied(self.call(tool, file_path='/tmp/x', content='x'))

    def test_allowed_dibs_tools_print_nothing_on_a_cached_park(self):
        for tool in self.ALLOWED:
            with self.subTest(tool=tool):
                self.prime()
                self.assert_silent(self.call(tool, id=1))

    def test_a_cached_park_never_calls_sessioneer(self):
        self.prime()
        self.call('Edit', file_path='/tmp/x')
        self.call('mcp__dibs__todo_show', id=1)
        self.assertEqual(self.calls_made(), [])


class DenyMessageTest(ParkBase):
    """Intent: the deny reason tells the session what to do instead and gives the
    exact, working lift command, to be run only after Andres approves."""

    def test_message_content(self):
        self.prime()
        proc = self.call('Edit', file_path='/tmp/x')
        self.assert_denied(proc)
        reason = self.reason(proc)
        lowered = reason.lower()
        self.assertIn('PARK', reason)
        for word in ('allow', 'checkpoint', 'handoff', 'release', 'question'):
            self.assertIn(word, lowered)
        self.assertRegex(reason, r'\S*quota-check\.sh --lift-park ' + KEY + r'\b')
        self.assertRegex(lowered, r'approv')

    def test_the_lift_key_is_the_sha256_of_the_session_id(self):
        for session in ('abc-123', 'other', '../../escaped'):
            with self.subTest(session=session):
                self.prime(session=session)
                proc = self.call('Write', session=session, file_path='/tmp/x')
                self.assert_denied(proc)
                self.assertIn('--lift-park ' + hashlib.sha256(session.encode()).hexdigest(),
                              self.reason(proc))

    def test_the_command_in_the_message_works(self):
        self.prime()
        reason = self.reason(self.call('Edit', file_path='/tmp/x'))
        found = re.search(r'(\S*quota-check\.sh) --lift-park ([0-9a-f]{64})', reason)
        self.assertIsNotNone(found)
        proc = subprocess.run([found.group(1), '--lift-park', found.group(2)], input='',
                              text=True, capture_output=True, env=self.env, timeout=7)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(self.lift_file().exists())
        self.assert_not_denied(self.call('Edit', file_path='/tmp/x'))


class BashAllowlistTest(ParkBase):
    """Intent: at PARK a Bash command is allowed only when every segment is a known
    read-only command (or git add/commit, sessioneer, the lift command); anything
    else fails closed."""

    LIFT = '%s --lift-park %s' % (HOOK, 'a' * 64)

    ALLOWED = [
        # read-only commands
        'ls', 'ls -la /tmp', 'cat file.txt', 'head -n 5 f', 'tail -n 5 f', 'wc -l f',
        'grep -rn foo src', 'egrep foo f', 'fgrep foo f', 'stat f', 'pwd',
        'echo hi', 'printf "%s\\n" x', 'date', 'true', 'false', 'which git', 'type ls',
        'realpath .', 'readlink -f x', 'basename /a/b', 'dirname /a/b', 'id', 'whoami',
        'uname -a', 'du -sh .', 'df -h', 'cut -d: -f1 f', 'tr a b', 'diff a b',
        'cmp a b', 'comm a b', 'jq . f.json', 'column -t f', 'nl f', 'test -f x', '[ -f x ]',
        'sort f', 'sort -u f',
        "sed -n '1,5p' f", "sed -n '10,20p' file.txt",
        # git read-only
        'git status', 'git log --oneline -5', 'git diff', 'git diff HEAD~1', 'git show HEAD',
        'git rev-parse HEAD', 'git ls-files', 'git blame f', 'git describe --tags',
        'git shortlog -sn', 'git branch', 'git branch -a', 'git branch -r',
        'git branch --show-current', 'git remote', 'git remote -v', 'git remote get-url origin',
        'git worktree list', 'git stash list', 'git stash show', 'git config --get user.name',
        'git config --get-all remote.origin.url', 'git config --list', 'git config -l',
        'git reflog show', 'git -C /tmp/x status', 'git --no-pager log',
        # checkpoint writes
        'git add -A', 'git add f.txt', 'git commit -m "checkpoint"',
        # sessioneer by its bare name (paths: SessioneerPathTest)
        'sessioneer --next me', 'sessioneer --show x', 'sessioneer --usage',
        'sessioneer --launch-list',
        # redirects that write nothing
        'ls > /dev/null', 'ls 2>/dev/null', 'ls 2>&1', 'cat < input.txt',
        'git status 2>&1 | head',
        # chains of allowed segments and unwrapped prefixes
        'ls && pwd', 'ls || pwd', 'ls; pwd', 'ls | wc -l', 'ls & pwd', 'ls\npwd',
        'cd /tmp && ls', 'cd /tmp && git status | head', 'pushd /tmp && ls',
        'NO_COLOR=1 ls', 'NO_COLOR=1 TERM=dumb git status', 'TZ=UTC date',
        'LC_ALL=C sort a', 'LANG=C grep x f', 'COLUMNS=80 git log --oneline',
        'git log --oneline', 'git diff -- f', 'sort -u a',
        'rtk git status', 'rtk proxy ls',
        'timeout 5 ls', 'timeout 10s git status', 'rtk git log --oneline',
        # quote-aware splitting
        'git commit -m "a && b; c | d"', 'grep -E "a|b" f', "echo 'x > y'",
        'sed -n 1,5p f',
        # the lift command, exactly
        LIFT,
    ]

    DENIED = [
        # mutations and unknown commands
        'rm x', 'rm -rf /tmp/x', 'mv a b', 'cp a b', 'touch f', 'mkdir d', 'chmod +x f',
        'tee f', 'unknowncmd', 'ln -s a b', 'dd if=a of=b',
        # tests
        'pytest', 'pytest -q tests/test_x.py', 'python3 -m pytest', 'python3 x.py',
        'php tests/x.php', 'bash tests/run.sh', 'composer test', 'npm test', 'make',
        # chains hiding a denied segment
        'ls && rm x', 'ls; rm x', 'ls || rm x', 'ls | rm x', 'ls & rm x', 'ls\nrm x',
        'cd /tmp && rm x', 'pwd && ls && touch f', 'FOO=1 rm x', 'rtk rm x',
        'rtk proxy rm x', 'timeout 5 rm x', 'pushd /tmp && rm x', 'git status && git push',
        # substitution, heredocs, wrappers
        'echo $(date)', '$(rm x)', 'echo `date`', 'cat <(ls)', 'ls >(cat)',
        'cat <<EOF\nx\nEOF', 'cat <<EOF > f\nx\nEOF', 'eval ls', 'exec ls', 'bash -c "ls"',
        "sh -c 'ls'", 'sudo ls', 'xargs ls', 'env ls', 'env FOO=1 ls',
        # redirects that write a file
        'ls > out.txt', 'ls >out.txt', 'echo x >> log', 'ls &> f', 'ls 2> err.txt',
        'ls | tee f', 'ls | tee -a f', 'cat a > b',
        # option-level denials
        'sort -o out f', 'sort --output=out f', 'sort --output out f',
        'find . -delete', 'find . -exec rm {} \\;', 'find . -execdir rm {} \\;',
        'find . -ok rm {} \\;', 'find . -okdir rm {} \\;', 'find . -fprint f',
        'find . -fprint0 f', 'find . -fprintf f %p', 'find . -fls f',
        'sed -i s/a/b/ f', "sed -i 's/a/b/' f", "sed 's/a/b/' f", "sed -n 's/x/y/w out' f",
        "sed -n '1,5p' f > out", "sed -e 'w out' f", 'sed f',
        # git writes and look-alikes
        'git push', 'git push origin master', 'git merge x', 'git rebase main',
        'git reset --hard', 'git reset HEAD~1', 'git checkout x', 'git checkout -- f',
        'git stash', 'git stash push', 'git stash pop', 'git stash drop', 'git fetch',
        'git pull', 'git worktree add /tmp/x', 'git worktree remove x', 'git tag v1',
        'git branch -D x', 'git branch -d x', 'git branch newname', 'git branch -m a b',
        'git remote add x url', 'git remote remove x', 'git remote set-url origin x',
        'git config user.name x', 'git config --global user.name x', 'git config --unset a',
        'git -c k=v status', 'git -c core.pager=x log', 'git diff --output=x',
        'git log --output=x', 'git clean -fd', 'git rm f', 'git mv a b', 'git cherry-pick x',
        'git reflog expire --all', 'git gc',
        # tree and xxd that write a file
        'tree -o out.txt', 'tree --output=out.txt', 'tree -L 2 -o out.txt', 'xxd in.bin out.txt',
        # a lift command whose path is not the hook itself
        '/tmp/other/quota-check.sh --lift-park ' + 'a' * 64,
        './quota-check.sh --lift-park ' + 'a' * 64,
        'quota-check.sh --lift-park ' + 'a' * 64,
        # environment assignments are an allowlist; abbreviated options; stdout-as-input forms
        'PATH+=/tmp/sessioneer rm x', 'X+=1 ls', 'RIPGREP_CONFIG_PATH=/tmp/c rg x',
        'FOO=1 ls', 'FOO=1 BAR=2 git status', 'ls=1',
        'sort --out=f a', 'sort --compress-prog=sh a', 'sort --o=f a', 'git log --outp=x',
        'git diff --out=x', 'git diff --ext', 'git log --textc', 'git grep --open x',
        'date --se=1', 'file --comp x', 'rg --pr=cat x', 'tree --out=f',
        'xxd - out.txt', 'uniq - out.txt',
        # amendment 17: removed from the allowlist (B), sessioneer paths not on PATH (G),
        # `--text` is a prefix of the dangerous `--textconv` (F invariant)
        'rg foo', 'file f', 'hostname', 'find . -name "*.py"', 'find /tmp -type f -maxdepth 2',
        'xxd f', 'uniq f', 'tree', 'tree -L 2 src', 'xxd in.bin',
        'bin/sessioneer --show x', '/abs/bin/sessioneer --usage', './bin/sessioneer --launch-list',
        'git diff --text',
        # empty command
        '', '   ',
        # the lift command with a bad key or extra arguments
        '%s --lift-park abc' % HOOK, '%s --lift-park %s' % (HOOK, 'A' * 64),
        '%s --lift-park %s' % (HOOK, 'a' * 63), '%s --lift-park %s' % (HOOK, 'a' * 65),
        '%s --lift-park %s; rm x' % (HOOK, 'a' * 64), '%s --lift-park' % HOOK,
        'ai/hooks/quota-check.sh', 'ai/hooks/quota-check.sh --other',
    ]

    def test_allowed_commands_are_not_denied(self):
        for command in self.ALLOWED:
            with self.subTest(command=command):
                self.prime()
                proc = self.bash(command)
                self.assert_not_denied(proc)
                self.assert_silent(proc)

    def test_denied_commands_are_denied(self):
        for command in self.DENIED:
            with self.subTest(command=command):
                self.prime()
                self.assert_denied(self.bash(command))

    def test_a_symlink_to_the_hook_is_an_allowed_lift_path(self):
        link = self.root / 'quota-check.sh'
        link.symlink_to(HOOK.resolve())
        self.prime()
        self.assert_silent(self.bash('%s --lift-park %s' % (link, 'a' * 64)))

    def test_a_copy_of_the_hook_is_not_an_allowed_lift_path(self):
        copy = self.root / 'copy' / 'quota-check.sh'
        copy.parent.mkdir()
        shutil.copy(HOOK, copy)
        self.prime()
        self.assert_denied(self.bash('%s --lift-park %s' % (copy, 'a' * 64)))

    def test_a_bash_call_with_no_command_key_is_denied(self):
        self.prime()
        self.assert_denied(self.call('Bash'))

    def test_a_denied_bash_message_gives_the_lift_command(self):
        self.prime()
        proc = self.bash('rm x')
        self.assert_denied(proc)
        self.assertRegex(self.reason(proc), r'\S*quota-check\.sh --lift-park ' + KEY)

    def test_a_denied_command_is_not_executed_or_sessioneer_called(self):
        self.prime()
        self.bash('ls && rm x')
        self.assertEqual(self.calls_made(), [])


class InertOutsideParkTest(ParkBase):
    """Intent: the gate never denies unless the state is PARK, whatever the call."""

    CALLS = [('Edit', {'file_path': '/tmp/x'}), ('Write', {'file_path': '/tmp/x'}),
             ('Agent', {}), ('FrobnicateTool', {}), ('mcp__dibs__todo_claim', {'id': 1}),
             ('mcp__plugin_x__do', {}), ('Bash', {'command': 'rm -rf x'}),
             ('Bash', {'command': 'pytest'}), ('Bash', {'command': 'echo $(rm x)'}),
             ('Bash', {'command': 'ls > out.txt'})]

    def run_all(self, check=None):
        for tool, tool_input in self.CALLS:
            with self.subTest(tool=tool, input=tool_input):
                if check:
                    check()
                proc = self.call(tool, **tool_input)
                self.assert_not_denied(proc)

    def test_fresh_non_park_states_never_deny(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        for state in ('GO', 'WARM_TIGHT', 'CHECKPOINT', 'ROTATE', 'WAIT', 'DONE'):
            for trigger in ('quota', 'context'):
                with self.subTest(state=state, trigger=trigger):
                    self.decide_state(state, trigger)
                    self.run_all()

    def test_cached_non_park_states_never_deny_and_print_nothing(self):
        for state in ('GO', 'WARM_TIGHT', 'CHECKPOINT', 'ROTATE', 'UNKNOWN'):
            for tool, tool_input in self.CALLS:
                with self.subTest(state=state, tool=tool, input=tool_input):
                    self.prime(state)
                    self.assert_silent(self.call(tool, **tool_input))
        self.assertEqual(self.calls_made(), [])

    def test_failed_or_unparseable_checks_never_deny(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        for label, body, rc in (('garbage', 'invalid', '0'), ('empty object', '{}', '0'),
                                ('null', 'null', '0'), ('ok false', json.dumps(
                                    {'ok': False, 'state': 'PARK', 'trigger': 'quota'}), '0'),
                                ('exit 1', json.dumps(
                                    {'ok': True, 'state': 'PARK', 'trigger': 'quota'}), '1')):
            with self.subTest(case=label):
                self.response.write_text(body)
                self.env['TEST_RC'] = rc
                self.run_all()

    def test_a_timed_out_check_never_denies(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        self.env['TEST_SLEEP'] = '10'
        self.decide_state('PARK')
        self.assert_not_denied(self.call('Edit', file_path='/tmp/x'))

    def test_missing_tool_name_is_never_denied(self):
        # The pre-existing advisory tests send no tool_name and need the advisory unchanged.
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        self.decide_state('PARK')
        proc = self.run_hook()
        self.assert_not_denied(proc)
        self.assertIn('Quota flow state PARK',
                      json.loads(proc.stdout)['hookSpecificOutput']['additionalContext'])

    def test_a_marker_with_only_a_timestamp_reads_as_unknown(self):
        self.prime_timestamp_only()
        self.assert_silent(self.call('Edit', file_path='/tmp/x'))
        self.assertEqual(self.calls_made(), [])


class MarkerAndCacheTest(ParkBase):
    """Intent: the marker holds '<timestamp> <state>'; inside the interval the cached
    state decides without calling --next; a stale marker triggers a fresh check."""

    def read_marker(self, key=KEY):
        return (self.base / key).read_text()

    def test_marker_records_the_checked_state(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        for state in ('PARK', 'GO', 'ROTATE', 'WARM_TIGHT', 'CHECKPOINT'):
            with self.subTest(state=state):
                self.decide_state(state)
                before = int(time.time())
                self.call('Read', file_path='/tmp/x')
                stamp, recorded = self.read_marker().split()
                self.assertGreaterEqual(int(stamp), before - 1)
                self.assertEqual(recorded, state)

    def test_a_failed_check_records_unknown(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        for label, body, rc in (('garbage', 'invalid', '0'), ('exit 1', '{}', '1'),
                                ('ok false', json.dumps({'ok': False, 'state': 'PARK',
                                                         'trigger': 'quota'}), '0')):
            with self.subTest(case=label):
                self.response.write_text(body)
                self.env['TEST_RC'] = rc
                self.call('Edit', file_path='/tmp/x')
                self.assertRegex(self.read_marker(), r'^\d+ UNKNOWN\n?$')

    def test_inside_the_interval_the_cached_park_gates_without_a_new_check(self):
        self.decide_state('PARK')
        first = self.call('mcp__dibs__todo_show', id=1)
        self.assert_not_denied(first)
        self.decide_state('GO')
        for _ in range(3):
            self.assert_denied(self.call('Edit', file_path='/tmp/x'))
        self.assertEqual(self.calls_made(), [['--next', SESSION, '--json']])

    def test_a_stale_marker_is_rechecked_and_a_lifted_state_stops_the_denial(self):
        self.prime('PARK', age=100)
        self.decide_state('GO')
        self.assert_not_denied(self.call('Edit', file_path='/tmp/x'))
        self.assertEqual(self.calls_made(), [['--next', SESSION, '--json']])
        self.assertRegex(self.read_marker(), r'^\d+ GO\n?$')

    def test_a_stale_marker_that_rechecks_to_park_denies(self):
        self.prime('GO', age=100)
        self.decide_state('PARK')
        self.assert_denied(self.call('Edit', file_path='/tmp/x'))
        self.assertEqual(self.calls_made(), [['--next', SESSION, '--json']])

    def test_throttle_is_per_session(self):
        self.prime('PARK')
        self.decide_state('GO')
        self.assert_not_denied(self.call('Edit', session='other', file_path='/tmp/x'))
        self.assertEqual(self.calls_made(), [['--next', 'other', '--json']])
        self.assert_denied(self.call('Edit', file_path='/tmp/x'))

    def test_a_marker_write_leaves_no_temp_files_behind(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        self.decide_state('PARK')
        self.call('Edit', file_path='/tmp/x')
        self.assertEqual(sorted(p.name for p in self.base.iterdir()), [KEY])


class FreshParkOutputTest(ParkBase):
    """Intent: a fresh PARK check keeps the existing advisory for allowed calls and
    denies the rest; a cached PARK prints nothing for allowed calls."""

    def setUp(self):
        super().setUp()
        self.decide_state('PARK')

    def test_allowed_call_on_a_fresh_park_keeps_the_advisory(self):
        for tool, tool_input in (('Bash', {'command': 'git status'}),
                                 ('mcp__dibs__todo_comment', {'id': 1}),
                                 ('Bash', {'command': 'git commit -m x'})):
            with self.subTest(tool=tool, input=tool_input):
                self.base.joinpath(KEY).unlink(missing_ok=True)
                proc = self.call(tool, **tool_input)
                self.assert_not_denied(proc)
                details = json.loads(proc.stdout)['hookSpecificOutput']
                self.assertEqual(details['hookEventName'], 'PreToolUse')
                self.assertIn('Quota flow state PARK', details['additionalContext'])

    def test_denied_call_on_a_fresh_park_is_a_deny(self):
        for tool, tool_input in (('Edit', {'file_path': '/tmp/x'}), ('Bash', {'command': 'rm x'}),
                                 ('mcp__dibs__todo_claim', {'id': 1})):
            with self.subTest(tool=tool):
                self.base.joinpath(KEY).unlink(missing_ok=True)
                self.assert_denied(self.call(tool, **tool_input))
                self.assertEqual(self.calls_made()[-1], ['--next', SESSION, '--json'])

    def test_the_first_call_checks_and_the_second_is_cached_and_silent(self):
        first = self.call('mcp__dibs__todo_show', id=1)
        self.assertIn('Quota flow state PARK', first.stdout)
        self.assert_silent(self.call('mcp__dibs__todo_show', id=1))
        self.assertEqual(self.calls_made(), [['--next', SESSION, '--json']])


class AutoWakeAtParkTest(ParkBase):
    """Intent: a fresh quota PARK check still queues the reset wake when the call is
    denied, and says so in the deny reason when that fails; a cached deny calls nothing."""

    def setUp(self):
        super().setUp()
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        self.env['SESSIONEER_SELF'] = 'me'
        self.decide_state('PARK')

    def test_a_denied_fresh_park_still_asks_for_the_auto_wake(self):
        proc = self.call('Edit', file_path='/tmp/x')
        self.assert_denied(proc)
        self.assertEqual(self.calls_made(), [['--next', 'me', '--json'], ['--auto-wake', 'me', '--json']])
        self.assertNotIn('not scheduled', self.reason(proc).lower())

    def test_a_denied_bash_on_a_fresh_park_asks_for_the_auto_wake(self):
        self.assert_denied(self.bash('rm x'))
        self.assertEqual(self.calls_made()[-1], ['--auto-wake', 'me', '--json'])

    def test_a_failed_auto_wake_is_in_the_deny_reason(self):
        for label, body, rc in (('exit 1', json.dumps({'ok': True, 'state': 'scheduled'}), '1'),
                                ('ok false', json.dumps({'ok': False, 'message': 'atd is not running'}), '0')):
            with self.subTest(case=label):
                self.auto.write_text(body)
                self.env['TEST_AUTO_RC'] = rc
                proc = self.call('Edit', file_path='/tmp/x')
                self.assert_denied(proc)
                self.assertIn('Automatic reset wake not scheduled', self.reason(proc))
                if label == 'ok false':
                    self.assertIn('atd is not running', self.reason(proc))

    def test_a_cached_park_deny_makes_no_auto_wake_call(self):
        self.env['QUOTA_CHECK_SECONDS'] = '30'
        self.prime('PARK')
        self.assert_denied(self.call('Edit', file_path='/tmp/x'))
        self.assertEqual(self.calls_made(), [])


class NonQuotaParkTest(ParkBase):
    """Intent: a PARK reached by another trigger is recorded as OTHER, never gates and
    clears a lift."""

    def test_context_trigger_park_records_other_and_is_silent(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        self.decide_state('PARK', 'context')
        proc = self.call('Edit', file_path='/tmp/x')
        self.assert_silent(proc)
        self.assertRegex((self.base / KEY).read_text(), r'^\d+ OTHER\n?$')

    def test_context_trigger_park_deletes_the_lift(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        self.make_lift()
        self.decide_state('PARK', 'context')
        self.call('Read', file_path='/tmp/x')
        self.assertFalse(self.lift_file().exists())


class ConcurrencyLockTest(ParkBase):
    """Intent: a call that cannot take the check lock still gates from the cached
    state, and never runs its own check."""

    def hold_lock(self):
        self.base.mkdir(parents=True, exist_ok=True)
        self.base.chmod(0o700)
        (self.base / (KEY + '.lock')).mkdir()

    def test_locked_call_denies_from_the_cached_park(self):
        self.prime('PARK')
        self.hold_lock()
        self.assert_denied(self.call('Edit', file_path='/tmp/x'))
        self.assert_denied(self.bash('rm x'))
        self.assertEqual(self.calls_made(), [])

    def test_locked_call_allows_an_allowed_call_silently(self):
        self.prime('PARK')
        self.hold_lock()
        self.assert_silent(self.bash('git status'))

    def test_locked_call_with_a_cached_non_park_state_is_not_denied(self):
        self.prime('GO')
        self.hold_lock()
        self.assert_silent(self.call('Edit', file_path='/tmp/x'))

    def test_locked_call_with_an_expired_park_marker_still_gates_from_it(self):
        # The contract says "the cached state"; an expired marker is still the latest known state.
        self.prime('PARK', age=100)
        self.hold_lock()
        self.assert_denied(self.call('Edit', file_path='/tmp/x'))
        self.assertEqual(self.calls_made(), [])

    def test_locked_call_without_any_marker_is_not_denied(self):
        self.hold_lock()
        self.assert_not_denied(self.call('Edit', file_path='/tmp/x'))

    def test_the_lock_is_not_removed_by_the_call_that_did_not_take_it(self):
        self.prime('PARK')
        self.hold_lock()
        self.call('Edit', file_path='/tmp/x')
        self.assertTrue((self.base / (KEY + '.lock')).is_dir())


class LiftCommandTest(ParkBase):
    """Intent: `quota-check.sh --lift-park <key>` is how Andres lifts a park; it
    accepts only a 64-hex key and creates nothing otherwise."""

    def lift(self, *args):
        return subprocess.run([str(HOOK), '--lift-park', *args], input='', text=True,
                              capture_output=True, env=self.env, timeout=7)

    def test_a_valid_key_creates_the_lift_and_confirms_in_one_line(self):
        proc = self.lift(KEY)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(self.lift_file().is_file())
        self.assertEqual(len((proc.stdout).strip().splitlines()), 1)

    def test_lifting_twice_is_fine(self):
        self.assertEqual(self.lift(KEY).returncode, 0)
        self.assertEqual(self.lift(KEY).returncode, 0)
        self.assertTrue(self.lift_file().exists())

    def test_any_valid_key_is_accepted(self):
        self.assertEqual(self.lift(OTHER_KEY).returncode, 0)
        self.assertTrue(self.lift_file(OTHER_KEY).exists())

    def test_malformed_keys_fail_with_a_message_and_create_nothing(self):
        bad = ['', 'abc', 'A' * 64, 'g' * 64, 'a' * 63, 'a' * 65, '../' + 'a' * 61,
               'a' * 63 + '/', KEY + ' ' + KEY, ' ' + KEY, KEY + '\n', 'a' * 32 + '*' + 'a' * 31]
        for key in bad:
            with self.subTest(key=key):
                proc = self.lift(key)
                self.assertNotEqual(proc.returncode, 0)
                self.assertTrue((proc.stdout + proc.stderr).strip(), 'a message is printed')
                self.assertEqual(sorted(self.base.rglob('*.lift')) if self.base.exists() else [], [])
                self.assertFalse((self.root / 'escaped').exists())

    def test_a_missing_key_fails(self):
        proc = subprocess.run([str(HOOK), '--lift-park'], input='', text=True, capture_output=True,
                              env=self.env, timeout=7)
        self.assertNotEqual(proc.returncode, 0)
        self.assertTrue((proc.stdout + proc.stderr).strip())

    def test_extra_arguments_fail_and_create_nothing(self):
        proc = self.lift(KEY, 'extra')
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(self.lift_file().exists())

    def test_lifting_does_not_call_sessioneer(self):
        self.lift(KEY)
        self.assertEqual(self.calls_made(), [])


class LiftLifecycleTest(ParkBase):
    """Intent: with a lift present PARK allows everything; the first fresh check that
    is not PARK removes the lift; a failed check keeps it."""

    CALLS = [('Edit', {'file_path': '/tmp/x'}), ('Write', {'file_path': '/tmp/x'}),
             ('Agent', {}), ('FrobnicateTool', {}), ('mcp__dibs__todo_claim', {'id': 1}),
             ('mcp__plugin_x__do', {}), ('Bash', {'command': 'rm -rf x'}),
             ('Bash', {'command': 'pytest'}), ('Bash', {'command': 'echo $(rm x)'})]

    def test_a_lift_allows_every_call_at_a_cached_park(self):
        self.make_lift()
        for tool, tool_input in self.CALLS:
            with self.subTest(tool=tool, input=tool_input):
                self.prime('PARK')
                self.assert_not_denied(self.call(tool, **tool_input))

    def test_a_lift_allows_every_call_at_a_fresh_park(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        self.decide_state('PARK')
        self.make_lift()
        for tool, tool_input in self.CALLS:
            with self.subTest(tool=tool, input=tool_input):
                self.assert_not_denied(self.call(tool, **tool_input))
        self.assertTrue(self.lift_file().exists(), 'a park check keeps the lift')

    def test_a_lift_is_per_session(self):
        self.make_lift(OTHER_KEY)
        self.prime('PARK')
        self.assert_denied(self.call('Edit', file_path='/tmp/x'))

    def test_the_real_lift_command_ends_the_denial(self):
        self.prime('PARK')
        self.assert_denied(self.call('Edit', file_path='/tmp/x'))
        subprocess.run([str(HOOK), '--lift-park', KEY], input='', text=True,
                       capture_output=True, env=self.env, timeout=7, check=True)
        self.assert_not_denied(self.call('Edit', file_path='/tmp/x'))

    def test_a_fresh_non_park_check_deletes_the_lift(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        for state in ('GO', 'WARM_TIGHT', 'CHECKPOINT', 'ROTATE'):
            with self.subTest(state=state):
                self.make_lift()
                self.decide_state(state)
                self.call('Read', file_path='/tmp/x')
                self.assertFalse(self.lift_file().exists())

    def test_a_park_after_a_deleted_lift_denies_again(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        self.make_lift()
        self.decide_state('GO')
        self.call('Read', file_path='/tmp/x')
        self.decide_state('PARK')
        self.assert_denied(self.call('Edit', file_path='/tmp/x'))

    def test_a_fresh_failed_check_keeps_the_lift(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        for label, body, rc in (('garbage', 'invalid', '0'), ('exit 1', '{}', '1'),
                                ('ok false', json.dumps({'ok': False, 'state': 'GO',
                                                         'trigger': 'quota'}), '0')):
            with self.subTest(case=label):
                self.make_lift()
                self.response.write_text(body)
                self.env['TEST_RC'] = rc
                self.call('Read', file_path='/tmp/x')
                self.assertTrue(self.lift_file().exists())

    def test_another_sessions_non_park_check_keeps_this_lift(self):
        self.env['QUOTA_CHECK_SECONDS'] = '0'
        self.make_lift()
        self.decide_state('GO')
        self.call('Read', session='other', file_path='/tmp/x')
        self.assertTrue(self.lift_file().exists())


class GateUnusableTest(ParkBase):
    """Intent: if the classifier cannot run, the call is allowed and the session is
    told the park gate failed (the gate never blocks work by breaking)."""

    TOOLS = ['bash', 'env', 'jq', 'sha256sum', 'timeout', 'date', 'stat', 'mkdir', 'rmdir',
             'chmod', 'cat', 'dirname', 'readlink', 'rm', 'mv', 'ln', 'touch', 'mktemp', 'head',
             'tail', 'cut', 'tr', 'sed', 'grep', 'awk', 'basename', 'sleep', 'ls', 'wc', 'sort',
             'id', 'uname', 'realpath', 'true', 'false', 'test', '[', 'cp', 'tee', 'sync', 'dd']

    def restricted_env(self):
        tools = self.root / 'bin-nopython'
        tools.mkdir(exist_ok=True)
        for name in self.TOOLS:
            found = shutil.which(name)
            if found and not (tools / name).is_symlink():
                (tools / name).symlink_to(found)
        self.assertFalse((tools / 'python3').exists())
        env = dict(self.env)
        env['PATH'] = str(tools)
        return env

    def test_without_python_a_denied_call_is_allowed_with_a_failure_notice(self):
        for tool, tool_input in (('Edit', {'file_path': '/tmp/x'}), ('Bash', {'command': 'rm x'})):
            with self.subTest(tool=tool):
                self.prime('PARK')
                proc = self.call(tool, env=self.restricted_env(), **tool_input)
                self.assert_not_denied(proc)
                context = json.loads(proc.stdout)['hookSpecificOutput']['additionalContext'].lower()
                self.assertIn('park gate', context)
                self.assertRegex(context, r'fail|unavailable|unusable|could not')

    def test_without_python_a_non_park_state_is_still_silent(self):
        self.prime('GO')
        self.assert_silent(self.call('Edit', env=self.restricted_env(), file_path='/tmp/x'))


class UnrestrictedCommandsTest(ParkBase):
    """Intent (amendment 17 A, B): category A commands take any options and operands;
    rg, find, file, hostname, tree, xxd and uniq are no longer on the allowlist."""

    def test_category_a_commands_allow_any_options(self):
        self.check_allowed([
            ':', 'tac f', 'rev f', 'od -c f', 'od -An -tx1 f', 'hexdump -C f', 'md5sum f',
            'sha1sum f', 'sha256sum f', 'cksum f', 'md5sum -c sums', 'ls --color=always -R',
            'cat -A f', 'head -c 10 f', 'diff -u a b', 'jq -r .x f', 'stat -c %s f',
            'cut --output-delimiter=: -d, -f1 f', 'grep --include=x -rn foo .', 'nl -ba f',
            'column -s, -t f', 'printf "%s\\n" x', "printf '%d\\n' 5", 'echo -e "a\\tb"',
        ])

    def test_removed_commands_are_denied_with_any_arguments(self):
        self.check_denied([
            'rg foo', 'rg -n foo src', 'find .', 'find . -name x', 'file f', 'file -b f',
            'hostname', 'hostname -s', 'tree', 'tree -L 1', 'xxd f', 'xxd -l 16 f', 'uniq f',
            'uniq -c f', 'ls | uniq', 'ls && tree', 'NO_COLOR=1 rg foo', 'timeout 5 find .',
        ])


class PrintfTest(ParkBase):
    """Intent (amendment 17 A): printf is unrestricted except `-v`, which sets a shell
    variable such as PATH."""

    def test_printf_v_is_denied(self):
        self.check_denied(['printf -v PATH /tmp/x', 'printf -vPATH /tmp/x', 'printf -v X y',
                           'ls && printf -v PATH /tmp/x', 'rtk printf -v PATH /tmp/x'])

    def test_printf_without_v_is_allowed(self):
        self.check_allowed(['printf x', 'printf "%s\\n" a b', "printf '%05d' 3"])


class ExpansionTest(ParkBase):
    """Intent (amendment 17 C): an unquoted `{`/`}`, a `$` that is not single-quoted or
    backslash-escaped (also inside double quotes) and an unquoted glob are expansions.
    They are denied in the command word and in every word of sort, date, sed and git
    (add and commit included), and allowed for category A and sessioneer. Words are
    judged after quote removal, so quoting an option does not hide it."""

    def test_expansions_in_restricted_commands_are_denied(self):
        self.check_denied([
            # sort
            'sort $OUT a', 'sort "$OUT" a', 'sort ${OUT} a', 'sort "${OUT}" a', 'sort -{o,}f a',
            'sort {a,b}', 'sort x}', 'sort *.txt', 'sort a?', 'sort [ab]', "sort $'-o' out a",
            "sort $'\\x2do' out a", 'sort $"x" a',
            # date
            'date $X', 'date "+%s$X"', 'date +{a,b}', 'date +%s*', 'date -d "$WHEN"',
            # sed
            "sed -n '1,5p' $F", 'sed -n "1,${N}p" f', "sed -n '1,5p' *.txt", "sed -n '1,5p' f?",
            # git read subcommands and globals
            'git log $REF', 'git log "$REF"', 'git diff *.py', 'git show HEAD:{a,b}',
            'git log -- *.py', 'git -C $D status', 'git -C "$D" status', 'git log --format=[%h]',
            'git rev-parse --symbolic-full-name @{u}', 'git stash show -p stash@{0}',
            'git tag -l v*', 'git config --get "$K"', "git log $'--output=x'",
            # git add and commit
            'git add *.py', 'git add $F', 'git add "$F"', 'git add {a,b}', 'git add src/?.py',
            'git add [ab]', 'git commit -m "$MSG"', 'git commit -m "wip ${X}"', 'git commit -F $F',
            # unwrapped prefixes keep the rule
            'rtk sort $OUT a', 'timeout 5 git add *.py', 'NO_COLOR=1 date $X', 'cd /tmp && sort $X',
            # the command word
            '$CMD x', '"$CMD" x', '${CMD} x', '{ls,rm} x', 'l? x', '/bin/l* x', '$HOME/sessioneer --next',
            # substitution stays denied even where expansions are allowed
            'echo "${X:-$(rm x)}"', 'cat "$(ls)"',
            # ${...} is denied everywhere, category A and sessioneer included (${X:=v} assigns)
            'echo ${X}', 'echo "${X}"', 'echo ${X:=v}', 'ls ${D}', 'cat "${F:-f}"',
            'sessioneer --next ${SESSIONEER_SELF}', 'sessioneer --show "${X}"',
        ])

    def test_quoted_options_are_still_judged(self):
        self.check_denied([
            "sort '-o' out f", 'sort "-o" out f', "sort -'o' out f", 'sort \\-o out f',
            "sort --'output'=x a", "git log '--output=x'", 'git log --out""put=x',
            "date '-s' 2020-01-01", 'date -"s"2020-01-01', "git diff '--ext-diff'",
        ])

    def test_quoted_or_escaped_characters_are_not_expansions(self):
        self.check_allowed([
            "sort '$OUT' a", 'sort \\$OUT a', 'sort "{a}" f', 'sort "a*" f', "sort 'a?' f",
            "date '+%s'", 'date "+%Y %m"', "git commit -m 'x $y {z} *'",
            'git commit -m "fix {x} *"', 'git commit -m "cost \\$5"', 'git add "a b.txt"',
            "git log --format='%h $x'", "git rev-parse --symbolic-full-name '@{u}'",
            "git stash show -p 'stash@{0}'", "sed -n '1,5p' f", 'sed -n "1,5p" f',
            "git tag -l 'v*'",
        ])

    def test_expansions_are_allowed_for_category_a_and_sessioneer(self):
        self.check_allowed([
            'cat *.md', 'wc -l *', 'ls {a,b}', 'echo $HOME', 'echo "$SESSIONEER_SELF"',
            'grep -rn "$X" .', 'ls ?x', 'cat [ab].txt', 'head -n "$N" f',
            'sessioneer --auto-wake "$SESSIONEER_SELF"', 'sessioneer --next $SESSIONEER_SELF',
            'sessioneer --show {a,b}', 'sessioneer --show *',
        ])


class SortAllowlistTest(ParkBase):
    """Intent (amendment 17 D): sort accepts only the listed short letters, `k`/`t`
    with a value, the exact listed long names and operands; everything else is denied."""

    def test_allowed_sort_forms(self):
        self.check_allowed([
            'sort -rn -k2 f', 'sort -t: -k3n f', 'sort -k2,2n f', 'sort -nk2 f', 'sort -k 2 f',
            'sort -t , f', 'sort -t , -k 2 f', 'sort -bdfghiMnrRsuVz f', 'sort -c f', 'sort -C f',
            'sort -', 'sort - f', 'sort a b', 'sort --key=2 f', 'sort --key 2 f',
            'sort --field-separator=: f', 'sort --field-separator : f',
            'sort --numeric-sort --reverse --unique f',
            'sort --human-numeric-sort --version-sort --ignore-case --stable f',
            'sort --general-numeric-sort --month-sort --random-sort f',
            'sort --ignore-leading-blanks --dictionary-order --zero-terminated f', 'sort --check f',
            'ls | sort -u', 'LC_ALL=C sort -k1,1 f',
        ])

    def test_denied_sort_forms(self):
        self.check_denied([
            'sort -o out f', 'sort -oout f', 'sort -no out f', 'sort -ro out f', 'sort a -o out',
            'sort -T /tmp f', 'sort -T/tmp f', 'sort -S 1G f', 'sort -S1G f', 'sort -m a b',
            'sort -x a', 'sort --output=f a', 'sort --output f a', 'sort --out=f a', 'sort --o=f a',
            'sort --outp=f a', 'sort --compress-program=sh a', 'sort --compress-prog=sh a',
            'sort --compress=sh a', 'sort --parallel=2 a', 'sort --parallel 2 a',
            'sort --temporary-directory=/tmp a', 'sort --buffer-size=1G a', 'sort --files0-from=x',
            'sort --random-source=f a', 'sort --debug a', 'sort --merge a b', 'sort --num a',
            'sort --rev a', 'sort --uniq a', 'sort --frobnicate a',
            'sort -k', 'sort -t', 'sort -nk', 'sort f -k', 'sort f -t',
        ])


class DateAllowlistTest(ParkBase):
    """Intent (amendment 17 E): date accepts only the listed flags, `-d`/`-r` with a
    value, `--date=`/`--reference=` and `+FORMAT`; setting the clock in any spelling,
    abbreviations, clusters and bare operands are denied."""

    def test_allowed_date_forms(self):
        self.check_allowed([
            'date', 'date -u +%FT%TZ', 'date -Iseconds', 'date -u', 'date --utc', 'date --universal',
            'date -R', 'date --rfc-email', 'date -I', 'date -Idate', 'date -Ihours', 'date -Iminutes',
            'date -Ins', 'date -Is', 'date --iso-8601', 'date --iso-8601=date',
            'date --iso-8601=hours', 'date --iso-8601=minutes', 'date --iso-8601=seconds',
            'date --iso-8601=ns', 'date --rfc-3339=date', 'date --rfc-3339=seconds',
            'date --rfc-3339=ns', 'date -d yesterday', 'date -d@0', 'date -dyesterday',
            'date -d "2020-01-01" +%s', 'date -r f', 'date -rf', 'date --date=yesterday',
            'date --reference=f', 'date +%s', 'date "+%Y %m"', 'date -u -d @0 +%F', 'TZ=UTC date -R',
        ])

    def test_denied_date_forms(self):
        self.check_denied([
            'date -s 2020-01-01', 'date -s2020-01-01', 'date -us 2020-01-01', 'date -su 2020',
            'date --set=2020-01-01', 'date --set 2020-01-01', 'date --se=1', 'date --s=1',
            'date -u -s 2020', 'date -ud @0', 'date -uR', 'date 010112002020', 'date -I seconds',
            'date --uni', 'date --iso', 'date --utc=1', 'date --rfc-3339=foo', 'date --iso-8601=foo',
            'date -f f', 'date --file=f', 'date --debug', 'date -x',
            'date --date yesterday', 'date --reference f', 'date --rfc-3339',
        ])


GIT_DANGEROUS_LONG = ['--output', '--output-directory', '--ext-diff', '--textconv',
                      '--open-files-in-pager', '--exec-path']


class GitAllowlistTest(ParkBase):
    """Intent (amendment 17 F): git takes only the listed global flags and read
    subcommands; every word of a read subcommand (and of stash list/show, tag -l,
    worktree list) must be an operand, a word after `--`, `-NUM`, an allowed short
    cluster or an exact allowlisted long name; add and commit keep any arguments."""

    def test_allowed_git_forms(self):
        self.check_allowed([
            'git -C /x status -sb', 'git log --oneline -20', 'git log -n 5 --format=%h',
            'git diff --stat HEAD~1', 'git show HEAD:README.md', 'git add README.md',
            "git commit -m 'x'", 'git add .', 'git add -A', 'git add src/a.py src/b.py',
            'git commit -am "x"', 'git --no-pager log', 'git -P log', 'git --no-optional-locks status',
            'git -C /x --no-pager log -1', 'git --no-pager -C /x log',
            # read subcommands
            'git rev-list HEAD', 'git ls-tree HEAD', 'git cat-file -p HEAD', 'git cat-file -t HEAD',
            'git merge-base HEAD origin/master', 'git show-ref', 'git for-each-ref', 'git name-rev HEAD',
            'git count-objects -v', 'git ls-files', 'git blame f', 'git shortlog -sn', 'git describe',
            # short clusters, digits, -NUM, after --
            'git log -5', 'git log -n5', 'git diff -U3', 'git diff -M50', 'git log -p', 'git diff -w',
            'git log -- -weird-file', 'git diff -- --output=x', 'git log -- --ext-diff',
            # exact long names
            'git log --oneline --stat --shortstat --numstat --name-only --name-status',
            'git log --graph --decorate --all --abbrev-commit --patch --reverse --first-parent',
            'git log --merges --no-merges --follow --no-renames --word-diff --summary --raw',
            'git diff --cached', 'git diff --staged --no-color', 'git status --short --branch --porcelain',
            'git rev-parse --abbrev-ref HEAD', 'git rev-parse --show-toplevel', 'git rev-parse --git-dir',
            'git rev-parse --is-inside-work-tree', 'git rev-parse --verify --quiet HEAD',
            'git ls-files --others --modified --deleted --exclude-standard',
            'git describe --tags --always --dirty --long',
            # value options with =
            'git log --format=%H', 'git log --pretty=oneline', 'git log --date=short',
            'git log --since=2020-01-01 --until=now', 'git log --after=x --before=y',
            'git log --author=me --committer=me --grep=fix', 'git log --max-count=5 --skip=2',
            'git diff --unified=5', 'git diff --diff-filter=AM', 'git status --untracked-files=all',
            'git log --color=never', 'git log --abbrev=7',
            # stash, tag, worktree
            'git stash list', 'git stash list --stat', 'git stash show', 'git stash show -p',
            'git tag -l', 'git worktree list', 'git worktree list --porcelain',
            # branch/remote/config/reflog keep their allowlists
            'git branch -a', 'git remote -v', 'git config --get user.name', 'git reflog show',
        ])

    def test_denied_git_forms(self):
        self.check_denied([
            # dropped read subcommands
            'git grep foo', 'git whatchanged', 'git diff-tree HEAD', 'git diff-index HEAD',
            # global flags outside the list
            'git -c k=v status', 'git --git-dir=/x log', 'git --work-tree=/x status',
            'git --exec-path=/x log', 'git --exec-path /x log', 'git -p log', 'git --paginate log',
            'git --config-env=a=b log',
            # dangerous and unknown subcommand options
            'git log --ext-diff', 'git diff --ext-diff', 'git diff --textconv', 'git show --textconv HEAD',
            'git log --output=x', 'git log --outp=x', 'git diff --out=x', 'git log --output-directory=x',
            'git diff --output-indicator-new=x', 'git log --open-files-in-pager=x', 'git log --exec-path=x',
            'git diff -O/tmp/order', 'git diff -Ox', 'git log -O x', 'git log -pO x',
            'git log --frobnicate', 'git log --oneli', 'git log --form=%h', 'git diff --text',
            # stash list/show, tag -l, worktree list use the same allowlist
            'git stash show --ext-diff', 'git stash list -p --ext-diff', 'git stash show --output=x',
            'git stash show --textconv', 'git tag -l --ext-diff', 'git worktree list --output=x',
            # unwrapped prefixes keep the rule
            'NO_COLOR=1 git log --ext-diff', 'timeout 5 git log --output=x', 'rtk git diff --textconv',
        ])

    def test_branch_list_stays_read_only_with_later_options(self):
        self.check_denied([
            'git branch --list --no-list -D victim',
            'git branch --list --no-list --move victim renamed',
            'git branch --list --no-list newbranch',
            'git branch --list -D victim',
            'git branch --list --edit-description',
        ])

    def test_branch_list_allows_patterns_and_listing_flags(self):
        self.check_allowed([
            'git branch --list', "git branch --list 'feat*'", 'git branch --list -a',
            'git branch', 'git branch -a', 'git branch -r', 'git branch -v',
            'git branch -vv', 'git branch --show-current',
        ])

    def test_no_allowlisted_name_abbreviates_a_dangerous_option(self):
        # The allowlist has no fixed importable name, so the invariant is probed: every
        # prefix of a dangerous long option (bare and with =x) is denied after each
        # subcommand that takes the read-option allowlist.
        prefixes = sorted({opt[:n] for opt in GIT_DANGEROUS_LONG for n in range(3, len(opt) + 1)})
        commands = ['%s %s%s' % (sub, prefix, value)
                    for sub in ('git log', 'git diff', 'git show', 'git stash show')
                    for prefix in prefixes for value in ('', '=x')]
        self.check_denied(commands)


class SessioneerPathTest(ParkBase):
    """Intent (amendment 17 G): sessioneer is allowed by its bare name or by a path whose
    realpath equals the realpath of the sessioneer found on PATH; any other path
    ending in /sessioneer is denied."""

    def setUp(self):
        super().setUp()
        self.pathdir = self.root / 'pathbin'
        self.pathdir.mkdir()
        self.real = self.pathdir / 'sessioneer'
        self.real.write_text('#!/bin/sh\nexit 0\n')
        self.real.chmod(0o755)
        self.linkdir = self.root / 'links'
        self.linkdir.mkdir()
        self.link = self.linkdir / 'sessioneer'
        self.link.symlink_to(self.real)
        self.copy = self.root / 'copy' / 'sessioneer'
        self.copy.parent.mkdir()
        shutil.copy(self.real, self.copy)
        self.path_env = dict(self.env)
        self.path_env['PATH'] = '%s:%s' % (self.pathdir, self.env.get('PATH', ''))

    def test_bare_name_and_paths_resolving_to_the_path_sessioneer_are_allowed(self):
        self.check_allowed([
            'sessioneer --next me', '%s --next me' % self.real, '%s --show x' % self.link,
            '%s/../pathbin/sessioneer --usage' % self.pathdir,
            '%s --auto-wake "$SESSIONEER_SELF"' % self.real,
            'ls && %s --launch-list' % self.link,
        ], env=self.path_env)

    def test_other_paths_are_denied(self):
        self.check_denied([
            '/tmp/x/sessioneer --next', '%s --next me' % self.copy,
            '%s/missing/sessioneer --next' % self.root, 'bin/sessioneer --show x',
            './bin/sessioneer --launch-list', '/abs/bin/sessioneer --usage',
            '%s --next me' % self.bin, 'ls && /tmp/x/sessioneer --next',
        ], env=self.path_env)

    def test_a_path_sessioneer_that_is_a_symlink_allows_its_target(self):
        store = self.root / 'store'
        store.mkdir()
        target = store / 'sessioneer'
        target.write_text('#!/bin/sh\nexit 0\n')
        target.chmod(0o755)
        linked_path = self.root / 'linkedpath'
        linked_path.mkdir()
        (linked_path / 'sessioneer').symlink_to(target)
        env = dict(self.env)
        env['PATH'] = '%s:%s' % (linked_path, self.env.get('PATH', ''))
        self.check_allowed(['%s --next me' % target, '%s/sessioneer --next me' % linked_path,
                            'sessioneer --next me'], env=env)
        self.check_denied(['%s --next me' % self.real, '/tmp/x/sessioneer --next'], env=env)


    def bash_in(self, command, cwd, env):
        payload = {'session_id': SESSION, 'hook_event_name': 'PreToolUse', 'cwd': str(cwd),
                   'tool_name': 'Bash', 'tool_input': {'command': command}}
        return subprocess.run([str(HOOK)], input=json.dumps(payload), text=True,
                              capture_output=True, env=env, timeout=7, cwd=str(cwd))

    def test_a_relative_path_is_resolved_against_the_hook_cwd(self):
        self.prime()
        for command, cwd in (('./sessioneer --next me', self.pathdir),
                             ('pathbin/sessioneer --next me', self.root),
                             ('links/sessioneer --show x', self.root),
                             ('../pathbin/sessioneer --usage', self.linkdir)):
            with self.subTest(command=command, cwd=cwd):
                proc = self.bash_in(command, cwd, self.path_env)
                self.assert_not_denied(proc)
                self.assert_silent(proc)
        for command, cwd in (('./sessioneer --next me', self.copy.parent),
                             ('copy/sessioneer --next me', self.root),
                             ('./x/sessioneer --next me', self.root),
                             ('pathbin/sessioneer --next me', self.pathdir)):
            with self.subTest(command=command, cwd=cwd):
                self.assert_denied(self.bash_in(command, cwd, self.path_env))
        self.assertEqual(self.calls_made(), [])

    def test_with_no_sessioneer_on_path_only_the_bare_name_is_allowed(self):
        shadow_root = self.root / 'shadow'
        dirs = []
        for index, entry in enumerate(self.env.get('PATH', '').split(':')):
            directory = Path(entry)
            if not entry or not directory.is_dir():
                continue
            if not (directory / 'sessioneer').exists():
                dirs.append(entry)
                continue
            shadow = shadow_root / str(index)
            shadow.mkdir(parents=True)
            for item in directory.iterdir():
                if item.name != 'sessioneer':
                    (shadow / item.name).symlink_to(item)
            dirs.append(str(shadow))
        env = dict(self.env)
        env['PATH'] = ':'.join(dirs)
        self.assertIsNone(shutil.which('sessioneer', path=env['PATH']))
        self.check_allowed(['sessioneer --next me', 'sessioneer --usage'], env=env)
        self.check_denied(['%s --next me' % self.real, '%s --next me' % self.link,
                           '/tmp/x/sessioneer --next'], env=env)


class AmendmentEighteenTest(ParkBase):
    """Intent (amendment 18, runner round 4): `test`/`[` with -v or -R are denied; rtk
    unwraps only `proxy` and the git/ls/grep/diff/wc subcommands; git config accepts
    only its exact read shapes; a relative lift path resolves against the payload cwd
    and is denied after a cd/pushd; the Skill tool is denied and the message points to
    reading SKILL.md with Read."""

    LIFT_KEY = 'a' * 64
    REPO = HOOK.parents[2]

    def bash_at(self, command, payload_cwd=None, process_cwd=None):
        payload = {'session_id': SESSION, 'hook_event_name': 'PreToolUse',
                   'tool_name': 'Bash', 'tool_input': {'command': command}}
        if payload_cwd is not None:
            payload['cwd'] = str(payload_cwd)
        return subprocess.run([str(HOOK)], input=json.dumps(payload), text=True,
                              capture_output=True, env=self.env, timeout=7,
                              cwd=str(process_cwd) if process_cwd else None)

    def test_test_and_bracket_with_v_or_r_are_denied(self):
        self.check_denied(["test -v 'a[$(touch X)]'", "[ -v 'a[$(touch X)]' ]", 'test -R x',
                           '[ -R x ]', 'test -v x', '[ -v x ]', 'test -f x -o -v y',
                           'ls && test -R x'])
        self.check_allowed(['test -f x', '[ -d x ]', 'test -n "$X"', '[ -z x ]'])

    def test_rtk_unwraps_only_proxy_and_listed_subcommands(self):
        self.check_denied(['rtk test pytest -q', 'rtk test touch X', 'rtk run ls', 'rtk',
                           'rtk err ls', 'rtk git push', 'rtk proxy rm x', 'rtk cat f',
                           'rtk ls > out.txt', 'rtk grep x f | rtk test rm x'])
        self.check_allowed(['rtk proxy git status', 'rtk git status', 'rtk ls -la',
                            'rtk grep -rn foo .', 'rtk diff a b', 'rtk wc -l f'])

    def test_git_config_allows_only_exact_read_shapes(self):
        self.check_denied([
            'git config set user.name --get', 'git config set --global k --get-all',
            'git config set k -l', 'git config set k --list', 'git config set k --get-regexp',
            'git config user.name --get', 'git config --list k', 'git config unset k',
            'git config edit', 'git config k v', 'git config k', 'git config -l k',
            'git config --get', 'git config get', 'git config list k', 'git config --add k v',
            'git config --global user.name x --get',
        ])
        self.check_allowed([
            'git config --get user.name', 'git config --global --get-all k',
            "git config --get-regexp '^user'", 'git config --list', 'git config -l --show-origin',
            'git config get user.name', 'git config get --all k', 'git config list',
            'git config --get-regexp user x', 'git config --local --show-scope --list',
            'git config --get-all k -z', 'git config --name-only --list',
        ])

    def test_a_relative_lift_path_resolves_against_the_payload_cwd(self):
        self.prime()
        relative = 'ai/hooks/quota-check.sh --lift-park ' + self.LIFT_KEY
        for label, payload_cwd, process_cwd in (('payload cwd', self.REPO, self.root),
                                                ('process cwd fallback', None, self.REPO)):
            with self.subTest(case=label):
                proc = self.bash_at(relative, payload_cwd, process_cwd)
                self.assert_not_denied(proc)
                self.assert_silent(proc)
        self.assert_silent(self.bash('%s --lift-park %s' % (HOOK, self.LIFT_KEY)))
        for label, command, payload_cwd in (
                ('cd first', 'cd /x && ' + relative, self.REPO),
                ('cd to the repo first', 'cd %s && %s' % (self.REPO, relative), self.REPO),
                ('pushd first', 'pushd /x && ' + relative, self.REPO),
                ('payload cwd elsewhere', relative, self.root)):
            with self.subTest(case=label):
                self.assert_denied(self.bash_at(command, payload_cwd, self.REPO))
        self.assertEqual(self.calls_made(), [])

    def test_the_skill_tool_is_denied_and_the_message_points_to_read(self):
        self.prime()
        proc = self.call('Skill', skill='session-flow')
        self.assert_denied(proc)
        reason = self.reason(proc)
        self.assertIn('SKILL.md', reason)
        self.assertIn('Read', reason)


class RunnerThreeRegressionTest(ParkBase):
    """Intent (amendment 17 H): every command the third runner found wrongly allowed
    is denied, plus `printf -v`, a foreign sessioneer path and an abbreviated --output."""

    def test_runner_three_allows_are_denied(self):
        self.check_denied([
            'sort -{o,}f a', 'git log --{out,}put=x', 'rg --{pre,}=sh x', 'uniq -- -x out',
            'xxd -- -x out', 'tree -R -H . x', 'file -bC x', 'date -s2020-01-01',
            'date -us 2020-01-01', 'hostname -F/x', 'rg --hostname-bin=sh x',
            'git stash show --ext-diff', 'git stash list -p --ext-diff', 'sort $OUT a',
            'printf -v PATH /tmp/x', '/tmp/x/sessioneer --next', 'git log --outp=x',
        ])


class AmendmentSeventeenSamplesTest(ParkBase):
    """Intent (amendment 17): the allowed samples it names keep passing."""

    def test_named_samples_are_allowed(self):
        self.check_allowed([
            'ls -la', 'cat *.md', 'wc -l *', 'grep -rn foo .', 'echo "$SESSIONEER_SELF"',
            'sessioneer --auto-wake "$SESSIONEER_SELF"', 'sort -rn -k2 f', 'sort -t: -k3n f',
            'date -u +%FT%TZ', 'date -Iseconds', "sed -n '1,20p' f", 'git -C /x status -sb',
            'git log --oneline -20', 'git log -n 5 --format=%h', 'git diff --stat HEAD~1',
            'git show HEAD:README.md', 'git add README.md', "git commit -m 'x'",
        ])


class RegistrationTest(unittest.TestCase):
    def test_matcher_includes_notebookedit(self):
        settings = json.loads((HOOK.parents[2] / 'ai/settings.json').read_text())
        groups = [g for g in settings['hooks']['PreToolUse']
                  if any('quota-check.sh' in h.get('command', '') for h in g.get('hooks', []))]
        self.assertEqual(len(groups), 1)
        self.assertIsNotNone(re.fullmatch(groups[0]['matcher'], 'NotebookEdit'))


if __name__ == '__main__':
    unittest.main()
