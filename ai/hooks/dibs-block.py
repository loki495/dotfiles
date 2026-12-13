#!/usr/bin/env python3
"""Dibs bookkeeping without tool calls.

  dibs-block.py stop       Stop (called from stop-gate.sh): apply the ```dibs block(s) in the final message.
  dibs-block.py prompt     UserPromptSubmit: claim tasks named as `dibs <id>` outside delivered or quoted text,
                           report the last block's results. A session launched with SESSIONEER_TASK=<N>
                           (`sessioneer --task N`) is bound instead: the first prompt that can claims N, text
                           claims are skipped, and the guard refuses work lines naming another task.
  dibs-block.py heartbeat  PreToolUse: renew the claims this session made, at most every DIBS_BLOCK_BEAT_SECONDS.
  dibs-block.py guard      PreToolUse: process work lines and require a claim for changes. A `none` line allows
                           changes with no task until the next prompt. With neither, two changes are denied and
                           later ones pass with one warning. It creates a task only for a `new` line. Subagents
                           and Dibs outages pass through.
  dibs-block.py checkpoint PreCompact/SessionEnd: renew leases and refresh the breadcrumb; never releases or completes.
  dibs-block.py recover    SessionStart: show cached dropped work and refresh it in the background.

Work line, on its own line outside code fences: [work <id|new|none> | <description> | <types>]

Block lines (indented lines continue the previous one):
  claim <id>
  note <id>: <text>                the session's one checkpoint comment on the task (added, then edited)
  append <id> ## <Section>         text on the following indented lines goes under that heading
  done <id> sha=<sha|"none: why"> [tests="<cmd>"|tests="none: why"] [docs=a.md,b.md|docs="none: why"] :: <summary>
  atlas <subsystem>: <change>      queued in DIBS_ATLAS_HINTS for the atlas refresh job

Every action is validated and applied once (re-sent blocks are skipped); refusals block the stop once so they
can be fixed, and everything is reported on the next prompt. DIBS_BLOCK_DRY_RUN=1 reports without writing.
"""
import contextlib
import ast
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

CLI = shlex.split(os.environ.get('DIBS_CLI', 'docker exec -u www-data dibs-app php artisan'))
DRY = os.environ.get('DIBS_BLOCK_DRY_RUN') == '1'
STATE_DIR = Path(os.environ.get('DIBS_BLOCK_STATE_DIR')
                 or Path(os.environ.get('XDG_RUNTIME_DIR') or Path.home() / '.cache') / 'dibs-block')
HINTS = Path(os.environ.get('DIBS_ATLAS_HINTS') or Path.home() / '.local/state/dibs-atlas-hints.jsonl')
BEAT_EVERY = int(os.environ.get('DIBS_BLOCK_BEAT_SECONDS', '900'))
BLOCK_RE = re.compile(r'^```dibs[ \t]*\n(.*?)^```[ \t]*$', re.M | re.S)
PROMPT_RE = re.compile(r'(?:^[ \t]*|\b(?:work[ \t]+on|continue|claim|take|resume|start|pick[ \t]+up|finish|handle|do)[ \t]+)'
                       r'dibs[ \t]+#?(\d+)\b', re.I | re.M)
SHA_RE = re.compile(r'^[0-9a-f]{7,40}$')
LEASE = '90'
MUTATING = {'Edit', 'Write', 'MultiEdit', 'NotebookEdit', 'Bash'}
FILE_CMDS = {'rm', 'mv', 'cp', 'touch', 'mkdir', 'rmdir', 'ln', 'tee', 'chmod', 'chown', 'truncate', 'install'}
GIT_MUT = {'commit', 'push', 'merge', 'reset', 'rebase', 'checkout', 'switch', 'add', 'rm', 'mv', 'clean', 'stash',
           'cherry-pick', 'pull', 'tag', 'apply', 'restore', 'revert', 'am', 'init', 'clone'}
COMPOSE_MUT = {'up', 'down', 'start', 'stop', 'restart', 'rm', 'build', 'run', 'create', 'kill'}
PKG_CMDS = {'npm', 'pnpm', 'yarn', 'pip', 'pip3', 'composer'}
PKG_MUT = {'install', 'i', 'add', 'remove', 'uninstall', 'update', 'require'}
WRAPPERS = {'sudo', 'env', 'command', 'nohup', 'time', 'nice'}


class Refused(Exception):
    pass


class WorkRefused(Refused):
    pass


def cli(cmd, *args):
    p = subprocess.run(CLI + [f'todo:agent:{cmd}', *args], capture_output=True, text=True, timeout=20)
    if p.returncode != 0:
        raise Refused((p.stdout.strip() or p.stderr.strip() or f'{cmd} failed')[-300:])
    return json.loads(p.stdout) if p.stdout.strip() else {}


def agent_pid():
    spec = importlib.util.spec_from_file_location('agent_pid', Path(__file__).resolve().parent.parent / 'scripts/agent-pid.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return str(module.agent_pid(os.getppid()))


class Session:
    def __init__(self, data):
        self.id = data.get('session_id') or ''
        self.cwd = data.get('cwd') or os.getcwd()
        self.path = STATE_DIR / (re.sub(r'[^A-Za-z0-9_-]', '_', self.id) + '.json')
        try:
            self.state = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.state = {}
        self.state.setdefault('claims', {})
        self.state.setdefault('applied', [])
        self.state.setdefault('report', [])
        self.state.setdefault('crumbs', {})
        self.warns = []
        task = os.environ.get('SESSIONEER_TASK', '')
        self.task = str(int(task)) if task.isascii() and task.isdigit() and int(task) > 0 else None

    def save(self):
        old = os.umask(0o077)
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix('.tmp')
            tmp.write_text(json.dumps(self.state))
            os.replace(tmp, self.path)
        finally:
            os.umask(old)

    @property
    def agent(self):
        return f"claude:{os.environ.get('SESSIONEER_SELF') or 'claude'}:{self.id}"

    def held(self):
        return {str(c['issueId']) for c in cli('claims', f'--held-by={self.id}')}

    def git(self, *args):
        return subprocess.run(['git', '-C', self.cwd, *args], capture_output=True, text=True, timeout=10)

    # actions -------------------------------------------------------------
    def claim(self, issue):
        if issue in self.state['claims']:
            return f'claim {issue}: already held by this session'
        if cli('show', issue).get('state') != 'OPEN':
            raise Refused(f'task {issue} is not open')
        if DRY:
            return f'claim {issue}: would claim (dry run)'
        r = cli('claim', issue, f'--agent={self.agent}', f'--pid={agent_pid()}', f'--minutes={LEASE}', f'--path={self.cwd}')
        self.state['claims'][issue] = r['capability_token']
        return f'claimed {issue} (capability token {r["capability_token"]}, for MCP calls on this claim)'

    def bind(self):
        """Claim the launch task once; return a report line, or None when there is nothing new to say."""
        if not self.task or DRY or self.state.get('bound') == self.task:
            return None
        try:
            msg = self.claim(self.task)
        except Refused as e:
            try:
                self.held()
            except (Refused, OSError, ValueError, subprocess.TimeoutExpired):
                return None
            text = f'task {self.task} is not bound to this session: {e}'
            if 'claimed' in str(e):
                text += (". Read the previous claimant's comments first and follow the takeover path in work-tracking.md "
                         "(orchestrator-worker skill, 'Intent, scope, claims and recovery') before taking over.")
            if self.state.get('bind_refused') == text:
                return None
            self.state['bind_refused'] = text
            return text
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
            return None
        self.state['bound'] = self.task
        self.state.pop('bind_refused', None)
        key = hashlib.sha256(f'{self.id}\nbind\n{self.task}'.encode()).hexdigest()[:24]
        try:
            self.register(self.task, self.state.get('intent') or '(no prompt recorded)', key)
        except (Refused, OSError, ValueError, KeyError, subprocess.TimeoutExpired):
            pass  # beat() registers a missing breadcrumb on the next renewal
        return f'bound to task {self.task}: {msg}'

    def require_held(self, issue):
        if issue not in self.state['claims'] and issue not in self.held():
            raise Refused(f'task {issue} is not claimed by this session (claim it first)')

    def note(self, issue, text):
        self.require_held(issue)
        if not text.strip():
            raise Refused('empty note')
        if DRY:
            return f'note {issue}: would update the checkpoint (dry run)'
        return self.put(issue, text.strip(), f'dibs-block:{self.key}')

    def crumb(self, issue, progress):
        a = self.state['crumbs'][issue]
        try:
            branch = self.git('branch', '--show-current').stdout.strip()
            status = [x[:200] for x in self.git('status', '--short').stdout.splitlines()[:20]]
        except (OSError, subprocess.TimeoutExpired):
            branch, status = '', []
        return '\n'.join([
            'Auto checkpoint, refreshed by the dibs-block hook.',
            f'Goal: {a["goal"]}', f'Session: {self.id}', f'Workdir: {self.cwd}', f'Branch: {branch or "unknown"}',
            f'Updated: {datetime.now(timezone.utc).isoformat(timespec="seconds")}',
            'Git status (bounded):', *(status or ['(clean or unavailable)']),
            *([f'Latest prompt: {self.state["intent"]}'] if self.state.get('intent') not in (None, a['goal']) else []),
            f'Progress: {progress or "none recorded yet"}',
            'Next step: review this task, place it under the correct project or parent, then continue the goal.'])

    def put(self, issue, progress, key):
        notes = self.state.setdefault('notes', {})
        prev = notes.get(issue)
        text = self.crumb(issue, progress) if issue in self.state['crumbs'] else progress
        if prev:
            r = cli('comment', f'--comment-id={prev["id"]}', f'--expected-revision={prev["revision"]}', f'--body={text}')
            if not r.get('conflict'):
                notes[issue] = {'id': prev['id'], 'revision': r.get('revision', prev['revision'] + 1), 'text': progress}
                return f'note {issue}: checkpoint comment {prev["id"]} updated'
        r = cli('comment', issue, f'--body={text}', f'--idempotency-key={key}')
        notes[issue] = {'id': r['comment_id'], 'revision': r.get('revision', 1), 'text': progress}
        return f'note {issue}: checkpoint comment {r["comment_id"]} added'

    def beat(self, refresh=True, only=None):
        for issue, token in list(self.state['claims'].items()):
            if only is not None and issue not in only:
                continue
            try:
                cli('heartbeat', issue, f'--pid={agent_pid()}', f'--token={token}', f'--minutes={LEASE}')
            except Refused:
                self.state['claims'].pop(issue)
            except (OSError, subprocess.TimeoutExpired) as e:
                self.warns.append(f'lease renewal for {issue} failed ({type(e).__name__})')
        if not refresh:
            return
        try:
            held = self.held()
            self.ensure(held)
            for issue, c in self.state['crumbs'].items():
                if issue in held:
                    self.put(issue, self.state.get('notes', {}).get(issue, {}).get('text', ''), f'dibs-crumb:{c["key"]}')
        except (Refused, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
            self.warns.append(f'breadcrumb refresh failed ({type(e).__name__}: {str(e)[:100]}); Dibs may be offline')

    def ensure(self, held):
        for issue in sorted(held - set(self.state['crumbs'])):
            goal = self.state.get('intent') or '(no prompt recorded)'
            key = hashlib.sha256(f'{self.id}\next\n{issue}'.encode()).hexdigest()[:24]
            try:
                self.register(issue, goal, key)
            except (Refused, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
                self.state['crumbs'].pop(issue, None)
                self.warns.append(f'breadcrumb for held task {issue} failed ({type(e).__name__}: {str(e)[:100]})')

    def register(self, issue, goal, key):
        self.state['crumbs'][issue] = {'goal': goal, 'key': key}
        self.save()
        self.put(issue, '', f'dibs-crumb:{key}')
        self.save()

    def leave_breadcrumb(self):
        """Saved before Dibs is contacted, so `recover` can report a session that dies without a task."""
        if self.state.get('untracked'):
            return
        self.state.setdefault('breadcrumb', {'prompt': self.state.get('intent') or '(no prompt recorded)', 'cwd': self.cwd,
            'branch': self.git('branch', '--show-current').stdout.strip(), 'ts': int(time.time()), 'pid': int(agent_pid())})
        self.save()

    def untrack(self):
        self.state['untracked'] = True
        # `undeclared` marks a change that already went through; a later `none` line must not hide it.
        if not self.state.get('breadcrumb', {}).get('undeclared'):
            self.state.pop('breadcrumb', None)

    def append(self, issue, section, text):
        self.require_held(issue)
        if not text.strip():
            raise Refused('nothing to append')
        for _ in range(2):
            cur = cli('show', issue)
            body = append_to_section(cur.get('body') or '', section, text.strip())
            if DRY:
                return f'append {issue}: would add under "## {section}" (dry run)'
            try:
                if not cli('update', issue, f'--expected-revision={cur["revision"]}', f'--body={body}').get('conflict'):
                    return f'append {issue}: added under "## {section}"'
            except Refused as e:
                if 'conflict' not in str(e).lower():
                    raise
        raise Refused(f'task {issue} kept changing; append not applied')

    def done(self, issue, args, summary):
        self.require_held(issue)
        token = self.state['claims'].get(issue)
        if not token:
            raise Refused(f'task {issue} was claimed outside the block; close it with todo_complete')
        if not summary.strip():
            raise Refused('done needs a summary after "::"')
        sha = args.get('sha', '')
        result = {'done_when_held': True}
        if SHA_RE.match(sha):
            if self.git('cat-file', '-e', f'{sha}^{{commit}}').returncode != 0:
                raise Refused(f'commit {sha} does not exist in {self.cwd}')
            if self.git('merge-base', '--is-ancestor', sha, 'HEAD').returncode != 0:
                raise Refused(f'commit {sha} is not on the current branch')
            result['commit'] = sha
        elif sha.startswith('none:') and len(sha) > 6:
            result['commit'] = sha
        else:
            raise Refused('done needs sha=<commit> or sha="none: <reason>"')
        if 'tests' in args:
            t = args['tests']
            result['tests'] = t if t.startswith('none:') else {'command': t, 'exit_code': 0}
        if 'docs' in args:
            d = args['docs']
            result['docs'] = d if d.startswith('none:') else [x for x in d.split(',') if x]
        if DRY:
            return f'done {issue}: would complete (dry run)'
        cli('complete', issue, f'--pid={agent_pid()}', f'--token={token}', f'--summary={summary.strip()}',
            f'--result={json.dumps(result)}')
        self.state['claims'].pop(issue, None)
        return f'done {issue}: completed'

    def atlas(self, subsystem, text):
        if not subsystem or not text.strip():
            raise Refused('atlas needs "<subsystem>: <change>"')
        root = self.git('rev-parse', '--show-toplevel').stdout.strip() or self.cwd
        head = self.git('rev-parse', 'HEAD').stdout.strip()
        if DRY:
            return f'atlas {subsystem}: would queue hint (dry run)'
        HINTS.parent.mkdir(parents=True, exist_ok=True)
        with HINTS.open('a') as f:
            f.write(json.dumps({'ts': int(time.time()), 'session': self.id, 'repo': root, 'head': head,
                                'subsystem': subsystem, 'change': text.strip()}) + '\n')
        if os.environ.get('DIBS_ATLAS_SYNC') != 'off':
            subprocess.Popen([sys.executable, str(Path(__file__).resolve().parents[1] / 'scripts' / 'atlas-refresh.py'), 'sync-hints'],
                             start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return f'atlas {subsystem}: hint queued'

    def run(self, action):
        self.key = hashlib.sha256(f'{self.id}\n{action}'.encode()).hexdigest()[:24]
        if self.key in self.state['applied']:
            return None, None
        try:
            msg = dispatch(self, action)
        except Refused as e:
            return None, f'refused "{action.splitlines()[0][:80]}": {e}'
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
            return None, f'failed "{action.splitlines()[0][:80]}": {type(e).__name__}: {e}'
        if not DRY:
            self.state['applied'] = (self.state['applied'] + [self.key])[-500:]
        return msg, None


def append_to_section(body, section, text):
    lines = body.split('\n')
    head = f'## {section}'.strip()
    for i, line in enumerate(lines):
        if line.strip() == head:
            end = next((j for j in range(i + 1, len(lines)) if re.match(r'#{1,2} ', lines[j])), len(lines))
            while end > i + 1 and not lines[end - 1].strip():
                end -= 1
            return '\n'.join(lines[:end] + [text] + lines[end:]).rstrip('\n')
    return (body.rstrip('\n') + f'\n\n{head}\n{text}').lstrip('\n')


def fence_step(line, fence):
    """Track CommonMark-style backtick and tilde fences, including their length."""
    if fence:
        char, size = fence
        if re.fullmatch(r' {0,3}' + re.escape(char) + '{' + str(size) + r',}[ \t]*', line):
            return None
        return fence
    m = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', line)
    if m and (m[1][0] != '`' or '`' not in m[2]):
        return (m[1][0], len(m[1]))
    return None


def actions(message):
    out, fence, dibs = [], None, False
    for line in (message or '').splitlines():
        old = fence
        fence = fence_step(line, fence)
        if old is None and fence is not None:
            dibs = bool(re.fullmatch(r' {0,3}`{3,}dibs[ \t]*', line))
            continue
        if old is not None and fence is None:
            dibs = False
            continue
        if dibs:
            if line.startswith((' ', '\t')) and out:
                out[-1] += '\n' + line.strip()
            elif line.strip():
                out.append(line.strip())
        elif fence is None:
            m = re.fullmatch(r'\[complete (\d+) \| (.*?) \| (.*)\]\s*', line)
            if m:
                out.append(f'done {m[1]} {m[2]} :: {m[3]}')
    return out


def dispatch(s, action):
    first, _, rest = action.partition('\n')
    m = re.match(r'(claim|note|append|done|atlas)\b\s*(.*)$', first)
    if not m:
        raise Refused('unknown action (use claim, note, append, done or atlas)')
    verb, tail = m.groups()
    if verb == 'atlas':
        sub, _, text = tail.partition(':')
        return s.atlas(sub.strip(), (text + '\n' + rest).strip())
    im = re.match(r'#?(\d+)\b\s*(.*)$', tail)
    if not im:
        raise Refused(f'{verb} needs a task id')
    issue, tail = im.groups()
    if verb == 'claim':
        return s.claim(issue)
    if verb == 'note':
        return s.note(issue, (tail.lstrip(':').strip() + '\n' + rest).strip())
    if verb == 'append':
        sm = re.match(r'##\s+(.+)$', tail)
        if not sm:
            raise Refused('append needs "## <Section>"')
        return s.append(issue, sm.group(1).strip(), rest)
    head, sep, summary = tail.partition('::')
    if not sep:
        raise Refused('done needs ":: <summary>"')
    try:
        args = dict(kv.split('=', 1) for kv in shlex.split(head) if '=' in kv)
    except ValueError as e:
        raise Refused(f'unreadable arguments: {e}')
    return s.done(issue, args, (summary + '\n' + rest).strip())


def scratch(path):
    """True for targets that are not project state: /dev/null, /tmp and the runtime dir."""
    roots = ['/tmp'] + ([os.environ['XDG_RUNTIME_DIR'].rstrip('/')] if os.environ.get('XDG_RUNTIME_DIR') else [])
    return path == '/dev/null' or path.startswith('$XDG_RUNTIME_DIR') or any(path == r or path.startswith(r + '/') for r in roots)


def segment_mutates(t):
    while t and (t[0] in WRAPPERS or re.match(r'\w+=', t[0])):
        t = t[1:]
    if not t:
        return False
    c, args = os.path.basename(t[0]), t[1:]
    paths = [a for a in args if not a.startswith('-')]
    if c in FILE_CMDS:
        return not all(scratch(a) for a in paths)
    if c == 'sed':
        return any(a == '--in-place' or a.startswith('--in-place=') or re.match(r'-[a-zA-Z]*i', a) for a in args)
    if c == 'git':
        rest, i = [], 0
        while i < len(args):
            if args[i] in ('-C', '-c'):
                i += 1
            elif not args[i].startswith('-'):
                rest.append(args[i])
            i += 1
        sub = rest[0] if rest else ''
        if sub == 'branch':
            return bool(set(args[args.index('branch') + 1:]) - {'-a', '-r', '-v', '--show-current', '--list'}) if 'branch' in args else False
        if sub == 'worktree':
            return rest[1:2] != ['list']
        return sub in GIT_MUT
    if c in ('docker', 'docker-compose'):
        return bool(COMPOSE_MUT & set(paths)) and (c == 'docker-compose' or 'compose' in paths)
    if c in PKG_CMDS:
        return bool(PKG_MUT & set(paths))
    if c == 'curl':
        for i, a in enumerate(args):
            if a in ('-d', '-F', '-T') or a.startswith(('--data', '--form', '--upload-file')):
                return True
            if a == '-X' and i + 1 < len(args) and args[i + 1].upper() in ('POST', 'PUT', 'DELETE', 'PATCH'):
                return True
            if re.match(r'-X(POST|PUT|DELETE|PATCH)$', a, re.I):
                return True
    return False


REDIRECT = re.compile(r'(?<![-=>])(?:\d*|&)>>?(?!=)\s*(\S+)')
HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)\s*(?:'([^']+)'|\"([^\"]+)\"|\\?(\w+))")


QUOTED_NOT_DELIMITER = re.compile(r"""(?<!<<)(?<!<<-)(?<!<< )(?<!<<- )("[^"]*"|'[^']*')""")


def strip_heredocs(cmd):
    """Drop heredoc bodies: they are data (code, text), so a > inside one is not a redirect."""
    out, pending = [], []
    for line in cmd.split('\n'):
        if pending:
            word, dash = pending[0]
            if (line.lstrip('\t') if dash else line) == word:
                pending.pop(0)
            continue
        out.append(line)
        masked = QUOTED_NOT_DELIMITER.sub('Q', line)
        pending += [(m.group(2) or m.group(3) or m.group(4), bool(m.group(1))) for m in HEREDOC.finditer(masked)]
    return '\n'.join(out)


def bash_mutates(cmd):
    """Denylist of real mutations, tested on the command with heredoc bodies and quoted strings removed."""
    s = re.sub(r"\"[^\"]*\"|'[^']*'", 'Q', strip_heredocs(cmd))
    for m in REDIRECT.finditer(s):
        if not m.group(1).startswith('&') and not scratch(m.group(1)):
            return True
    s = REDIRECT.sub(' ', s)
    return any(segment_mutates(seg.split()) for seg in re.split(r'&&|\|\||[;|\n()`{}]', s))


@contextlib.contextmanager
def locked(sid):
    old = os.umask(0o077)
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        f = open(STATE_DIR / (re.sub(r'[^A-Za-z0-9_-]', '_', sid) + '.lock'), 'a')
    finally:
        os.umask(old)
    with f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def warn(s):
    if s.warns:
        print(json.dumps({'systemMessage': 'Dibs tracking: ' + '; '.join(s.warns)}))


def emit(event, **fields):
    print(json.dumps({'hookSpecificOutput': {'hookEventName': event, **fields}}))


def transcript_lines(data, wait):
    path, tid = data.get('transcript_path'), data.get('tool_use_id')
    if not path:
        return []
    deadline = time.monotonic() + (min(max(float(os.environ.get('DIBS_WORK_WAIT_SECONDS', '1.5')), 0), 1.5) if wait else 0)
    while True:
        try:
            rows = Path(path).read_text().splitlines()
        except OSError:
            return []
        entries = []
        found = False
        for row in rows:
            try:
                obj = json.loads(row)
                if not isinstance(obj, dict) or obj.get('type') != 'assistant':
                    continue
                content = obj.get('message', {}).get('content', [])
                if not isinstance(content, list):
                    continue
                found |= any(isinstance(c, dict) and c.get('type') == 'tool_use' and c.get('id') == tid and tid for c in content)
                entries.extend(c.get('text', '') for c in content if isinstance(c, dict) and c.get('type') == 'text')
            except (ValueError, AttributeError, TypeError):
                continue
        if found or time.monotonic() >= deadline:
            return entries
        time.sleep(min(0.05, max(0, deadline - time.monotonic())))


def external_claims(data):
    """Verify capabilities returned to this assistant by its own successful claim calls."""
    try:
        rows = Path(data['transcript_path']).read_text().splitlines()
    except (KeyError, OSError, TypeError):
        return set()
    pending, candidates = {}, {}
    for row in rows:
        try:
            obj = json.loads(row)
            content = obj.get('message', {}).get('content', [])
            if not isinstance(content, list):
                continue
            if obj.get('type') == 'assistant':
                for part in content:
                    if not isinstance(part, dict) or part.get('type') != 'tool_use':
                        continue
                    if part.get('id') == data.get('tool_use_id'):
                        return verify_external(candidates)
                    if part.get('name') != 'mcp__dibs__todo_claim':
                        continue
                    args = part.get('input')
                    if not isinstance(args, dict):
                        continue
                    ids = args.get('issueIds', [args.get('issueId')])
                    if isinstance(ids, list) and part.get('id'):
                        pending[part['id']] = {str(i) for i in ids if isinstance(i, (int, str)) and not isinstance(i, bool) and str(i).isdigit()}
            elif obj.get('type') == 'user':
                for part in content:
                    if not isinstance(part, dict) or part.get('type') != 'tool_result':
                        continue
                    ids = pending.pop(part.get('tool_use_id'), set())
                    if not ids or part.get('is_error'):
                        continue
                    result = part.get('content')
                    if isinstance(result, list):
                        result = '\n'.join(p.get('text', '') for p in result if isinstance(p, dict) and p.get('type') == 'text')
                    result = json.loads(result) if isinstance(result, str) else result
                    if (not isinstance(result, dict) or result.get('isError') or result.get('is_error')
                            or result.get('error') or result.get('success') is False):
                        continue
                    items = result.get('items', [result])
                    if not isinstance(items, list):
                        continue
                    for item in items:
                        if (not isinstance(item, dict) or item.get('isError') or item.get('is_error')
                                or item.get('error') or item.get('success') is False):
                            continue
                        issue, token = str(item.get('issueId', '')), item.get('capabilityToken')
                        if issue in ids and isinstance(token, str) and token:
                            candidates[issue] = token
        except (ValueError, AttributeError, TypeError):
            continue
    return verify_external(candidates)


def verify_external(candidates):
    held = set()
    for issue, token in candidates.items():
        try:
            cli('heartbeat', issue, f'--pid={agent_pid()}', f'--token={token}', f'--minutes={LEASE}')
        except (Refused, OSError, ValueError, subprocess.TimeoutExpired):
            continue
        held.add(issue)
    return held


def strip_relayed(text, tags=('agent-message',)):
    """Blank relayed text but keep its line breaks, so line indexes match the raw text."""
    def blank(m):
        return re.sub(r'[^\r\n]+', ' ', m[0])
    for tag in tags:
        text = re.sub(rf'<{tag}\b[^>]*>.*?</{tag}\s*>|<{tag}\b[^>]*>.*$', blank, text, flags=re.I | re.S)
    return re.sub(r'\[Subagent hand-back\].*$', blank, text, flags=re.I | re.S)


def prompt_ids(prompt):
    lines, fence = [], None
    prompt = strip_relayed(prompt, ('agent-message', 'system-reminder'))
    for line in prompt.splitlines():
        old = fence
        fence = fence_step(line, fence)
        if old is not None or fence is not None or re.match(r'^\s*>', line):
            continue
        lines.append(line)
    prompt = '\n'.join(lines)
    prompt = re.sub(r'`+[^`]*`+|"[^"]*"|(?<!\w)\'[^\']*\'(?!\w)|“[^”]*”|‘[^’]*’', '', prompt)
    prompt = re.sub(r'<(task-notification|teammate-message)\b[^>]*>.*?</\1\s*>', '', prompt, flags=re.I | re.S)
    prompt = re.sub(r'<(?:task-notification|teammate-message)\b[^>]*>.*$', '', prompt, flags=re.I | re.S)
    prompt = re.sub(r'\[sessioneer peer:[^\]]*\].*$', '', prompt, flags=re.I | re.S)
    return list(dict.fromkeys(PROMPT_RE.findall(prompt)))


def work_lines(entries):
    fence, result, index = None, [], 0
    for entry in entries:
        for line in strip_relayed(entry).splitlines():
            index += 1
            old = fence
            fence = fence_step(line, fence)
            if old is not None or fence is not None or re.match(r'^\s*>', line):
                continue
            m = re.fullmatch(r'\[work (\d+|new|none) \| (.+) \| ([a-z-]+(?:\+[a-z-]+)*)\]\s*', line)
            if m and all(t in RULES.TYPE_KEYS for t in m[3].split('+')):
                result.append((index, *m.groups()))
    return result


spec = importlib.util.spec_from_file_location('rule_inject', Path(__file__).with_name('rule-inject.py'))
RULES = importlib.util.module_from_spec(spec)
spec.loader.exec_module(RULES)


def repo_name(directory):
    try:
        p = subprocess.run(['git', '-C', directory, 'rev-parse', '--path-format=absolute', '--git-common-dir'],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ''
    common = p.stdout.strip().rstrip('/')
    if p.returncode != 0 or not common:
        return ''
    if common.endswith('/.git'):
        return os.path.basename(os.path.dirname(common))
    return os.path.basename(common).removesuffix('.git')


def short_goal(goal, limit=50):
    goal = ' '.join(goal.split())
    if len(goal) <= limit:
        return goal
    cut = goal[:limit + 1]
    head = cut[:cut.rfind(' ')] if ' ' in cut else goal[:limit]
    return head.rstrip(' ,;:-') or goal[:limit]


def auto_name(goal, issue, cwd):
    """Rename the Sessioneer session after a work line; never blocks, silent on any failure."""
    me = os.environ.get('SESSIONEER_SELF')
    if not me:
        return
    try:
        binary = os.environ.get('SESSIONEER_BIN') or 'sessioneer'
        state_dir = Path(os.environ.get('AUTO_NAME_STATE_DIR') or Path.home() / '.local/state/auto-name')
        state = state_dir / re.sub(r'[^A-Za-z0-9_.-]', '_', me)
        try:
            stored = state.read_text()
        except OSError:
            stored = ''
        shown = subprocess.run([binary, '--show', me, '--json'], capture_output=True, text=True, timeout=5)
        if shown.returncode != 0:
            return
        title = json.loads(shown.stdout).get('custom_title') or ''
        if not isinstance(title, str) or (title and (issue == 'none' or title != stored)):
            return
        name = f'{repo_name(cwd) or "session"} · {short_goal(goal)}'
        if name == title:
            return
        done = subprocess.run([binary, '--session', me, '--set-name', name], capture_output=True, text=True, timeout=5)
        if done.returncode != 0:
            return
        state_dir.mkdir(parents=True, exist_ok=True)
        state.write_text(name)
    except Exception:
        return


def process_work_claim(s, held, index, issue, description, types):
    if issue == 'new':
        key = hashlib.sha256(f'{s.id}\nwork\n{index}'.encode()).hexdigest()[:24]
        r = cli('create', description, '--temporary', f'--idempotency-key=dibs-work:{key}',
                f'--body=Goal: {description}\nWorkdir: {s.cwd}\nType: {types}')
        issue = str(r['id'])
    if issue not in held:
        s.state['claims'].pop(issue, None)
        try:
            s.claim(issue)
        except Refused as e:
            raise WorkRefused(str(e)) from e
        held.add(issue)
        key = hashlib.sha256(f'{s.id}\nwork\n{index}'.encode()).hexdigest()[:24]
        s.register(issue, description, key)
    return issue


def refresh_role(s):
    """Refresh on each prompt; failed or unreadable lookups do not imply a role."""
    role = os.environ.get('SESSIONEER_ROLE')
    if role is None:
        role = ''
        target = os.environ.get('SESSIONEER_SELF')
        if target:
            try:
                p = subprocess.run([os.environ.get('SESSIONEER_BIN') or 'sessioneer', '--show', target, '--json'],
                                   capture_output=True, text=True, timeout=2)
                record = json.loads(p.stdout)
                if p.returncode == 0 and isinstance(record, dict) and record.get('ok') is True:
                    tags = record.get('tags')
                    if isinstance(tags, list) and 'orchestrator' in tags:
                        role = 'orchestrator'
            except (OSError, subprocess.SubprocessError, ValueError):
                pass
    s.state['orchestrator_role'] = role.strip().lower()


def repo_code_path(path, cwd):
    if not path or scratch(path):
        return False
    target = Path(path).expanduser()
    if not target.is_absolute():
        target = Path(cwd) / target
    target = target.resolve()
    if scratch(str(target)) or any(part.lower() in ('dibs', 'plans', 'sessions', '.git') for part in target.parts):
        return False
    if target.name.lower() in ('plan.md', 'session.md'):
        return False
    parent = target if target.is_dir() else target.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    try:
        p = subprocess.run(['git', '-C', str(parent), 'rev-parse', '--show-toplevel'],
                           capture_output=True, text=True, timeout=2)
        return p.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def orchestrator_mutation(data):
    tool, inp = data.get('tool_name'), data.get('tool_input') or {}
    cwd = data.get('cwd') or os.getcwd()
    if tool in ('Edit', 'Write', 'MultiEdit', 'NotebookEdit'):
        return repo_code_path(inp.get('file_path') or inp.get('notebook_path') or '', cwd)
    if tool != 'Bash':
        return False
    cmd = strip_heredocs(inp.get('command') or '')
    for segment in re.split(r'&&|\|\||[;\n]', cmd):
        try:
            words = shlex.split(segment, comments=True)
        except ValueError:
            continue
        if not words:
            continue
        if words[0] == 'cd' and len(words) > 1:
            cwd = str((Path(cwd) / words[1]).resolve())
            continue
        while words and (words[0] in WRAPPERS or re.match(r'^\w+=', words[0])):
            words.pop(0)
        if not words:
            continue
        command, args = os.path.basename(words[0]), words[1:]
        if command == 'git':
            git_cwd = cwd
            while args and args[0] in ('-C', '-c') and len(args) > 1:
                if args[0] == '-C':
                    git_cwd = str((Path(git_cwd) / args[1]).resolve())
                args = args[2:]
            if args and args[0] in ('add', 'commit') and not ({'--dry-run', '-n'} & set(args[1:])):
                if repo_code_path(git_cwd, git_cwd):
                    return True
            continue
        paths = [m.group(1).strip("'\"") for m in REDIRECT.finditer(segment)]
        operands = [a for a in args if not a.startswith('-')]
        if command in ('cp', 'mv', 'ln', 'install'):
            paths += operands[-1:]
        elif command in ('rm', 'touch', 'mkdir', 'rmdir', 'tee', 'chmod', 'chown', 'truncate'):
            paths += operands
        elif command == 'sed' and any(a == '--in-place' or a.startswith('--in-place=') or
                                      re.match(r'-[a-zA-Z]*i', a) for a in args):
            paths += operands[1:]
        elif command in ('python', 'python3') and '-c' in args:
            try:
                tree = ast.parse(args[args.index('-c') + 1])
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Call) or not node.args:
                        continue
                    func = node.func
                    if isinstance(func, ast.Name) and func.id == 'open' and len(node.args) > 1:
                        mode = node.args[1]
                        path = node.args[0]
                        if (isinstance(mode, ast.Constant) and isinstance(mode.value, str) and
                                any(c in mode.value for c in 'wax+') and isinstance(path, ast.Constant) and
                                isinstance(path.value, str)):
                            paths.append(path.value)
            except (SyntaxError, IndexError, ValueError):
                pass
        if any(repo_code_path(p, cwd) for p in paths):
            return True
    return False


def guard(data):
    # Preserve the existing claim guard's decision and add context to its single JSON response.
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        claim_guard(data)
    raw = output.getvalue().strip()
    if DRY or data.get('agent_id') or not data.get('session_id'):
        if raw:
            print(raw)
        return
    try:
        with locked(data['session_id']):
            s = Session(data)
            role = os.environ.get('SESSIONEER_ROLE', s.state.get('orchestrator_role', '')).strip().lower()
            response = json.loads(raw) if raw else {}
            denied = response.get('hookSpecificOutput', {}).get('permissionDecision') == 'deny'
            if (role == 'orchestrator' and not s.state.get('untracked') and
                    not denied and not s.state.get('orchestrator_warned') and orchestrator_mutation(data)):
                message = 'The orchestrator launches an implementer; use [work none] for a small edit.'
                s.state['orchestrator_warned'] = True
                s.save()
                try:
                    log = Path(os.environ.get('DIBS_ORCHESTRATOR_WARN_LOG') or
                               Path.home() / '.local/state/dibs-block/orchestrator-warnings.jsonl')
                    log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                    with os.fdopen(fd, 'a') as f:
                        f.write(json.dumps({'session_id': s.id, 'time': int(time.time())}) + '\n')
                except OSError:
                    pass
                reply = response
                hook = reply.setdefault('hookSpecificOutput', {'hookEventName': 'PreToolUse'})
                hook['additionalContext'] = '\n\n'.join(filter(None, (hook.get('additionalContext'), message)))
                raw = json.dumps(reply)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        pass
    if raw:
        print(raw)


def claim_guard(data):
    tool, inp = data.get('tool_name'), data.get('tool_input') or {}
    if DRY or data.get('agent_id'):
        return
    mutation = tool in MUTATING and (bash_mutates(inp.get('command') or '') if tool == 'Bash' else
                                     not scratch(str(inp.get('file_path') or inp.get('notebook_path') or '')))
    if not data.get('session_id'):
        if mutation:
            print(json.dumps({'systemMessage': 'Dibs tracking: no session id; change goes ahead untracked'}))
        return
    try:
        with locked(data['session_id']):
            s = Session(data)
            try:
                untracked = s.state.get('untracked')
                # Check live claims before waiting; an externally held claim is not in local state.
                held_before = None
                if mutation and not untracked:
                    s.leave_breadcrumb()
                    held_before = s.held()
                entries = transcript_lines(data, True if mutation else not bool(s.state['claims']))
                lines = [x for x in work_lines(entries) if x[0] > s.state.get('work_index', 0)
                         and (x[1] != 'none' or x[0] > s.state.get('prompt_line', 0))]
                if not lines and (untracked or not mutation):
                    return
                s.leave_breadcrumb()
                held = held_before if held_before is not None else s.held()
                held.update(external_claims(data))
                notices, rule_texts, hold, line_types = [], [], False, []
                named = None
                for index, issue, description, types in lines:
                    if issue == 'none':
                        s.untrack()
                        notices.append('No Dibs task for this work: changes are allowed with no task until the next prompt.')
                    elif s.task and not (issue.isdigit() and str(int(issue)) == s.task):
                        s.state['work_index'] = index
                        s.save()
                        s.warns.append(f'work line refused: this session is bound to task {s.task}; [work {issue}] is not '
                                       'allowed (use [work none] for scratch work)')
                        continue
                    else:
                        try:
                            issue = process_work_claim(s, held, index, issue, description, types)
                        except WorkRefused as e:
                            # A healthy claims response distinguishes a semantic refusal from an outage.
                            s.held()
                            s.state['work_index'] = index
                            s.save()
                            s.warns.append(f'work line refused: {e}')
                            continue
                        token = s.state['claims'].get(issue)
                        notices.append(f'Dibs task {issue} claimed for this session.' +
                                       (f' Capability token for MCP calls on this claim (todo_complete, todo_release, todo_comment): {token}' if token else ''))
                        s.state['denials'] = 0
                    named = (issue, description)
                    line_types.extend(types.split('+'))
                    rules = RULES.rules_for_types(types.split('+'), s.id, data.get('agent_id'), data.get('tool_use_id'))
                    if rules:
                        rule_texts.extend(rules)
                        if mutation and issue not in s.state.setdefault('work_held', []):
                            if issue != 'none':
                                s.state['work_held'].append(issue)
                            hold = True
                    s.state['work_index'] = index
                    s.save()
                if named:
                    auto_name(named[1], named[0], s.cwd)
                lessons = RULES.lessons_for_types(
                    line_types, s.id, data.get('agent_id'), s.cwd,
                    notices + rule_texts + ['; '.join(s.warns), RULES.LATE]) if line_types else []
                if held:
                    s.state['denials'] = 0
                if hold:
                    s.save()
                    emit('PreToolUse', permissionDecision='deny', permissionDecisionReason='\n\n'.join(notices + rule_texts + lessons) + '\nPlease retry the call.')
                    return
                if notices:
                    context = '\n\n'.join(notices + rule_texts + lessons +
                                          (['; '.join(s.warns)] if s.warns else []) +
                                          ([RULES.LATE] if rule_texts else []))
                    s.save()
                    emit('PreToolUse', permissionDecision='allow', additionalContext=context)
                    return
                if held:
                    s.state.pop('breadcrumb', None)
                if held or s.state.get('untracked') or not mutation:
                    warn(s)
                    s.save()
                    return
                denials = s.state.get('denials', 0)
                if denials < 2:
                    s.state['denials'] = denials + 1
                    s.save()
                    ids = re.findall(r'(?i)(?:\b(?:dibs|task|plan)\s+#?|#)(\d+)', s.state.get('intent', ''))
                    reason = ('Output [work <id, new or none> | <description> | <type>] on its own line outside code fences before '
                              'related changes. Reuse a claimed or related task id first; use none for small edits, and new only '
                              'for a significant job with no related record. Types: ' + ', '.join(RULES.TYPE_KEYS))
                    if ids:
                        reason += '. Candidates: ' + ', '.join('task ' + i for i in ids)
                    emit('PreToolUse', permissionDecision='deny', permissionDecisionReason=reason)
                    return
                s.state['breadcrumb']['undeclared'] = True
                s.state['denials'] = 3
                s.save()
                if denials == 2:
                    print(json.dumps({'systemMessage': 'Dibs tracking: change allowed with no task or work line after two denials.',
                                      'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'allow',
                                          'additionalContext': 'No Dibs task was created or claimed. Further changes before the next prompt '
                                                               'pass without a warning; output a work line to declare the work.'}}))
            except (Refused, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as e:
                if mutation and 'breadcrumb' in s.state:
                    s.state['breadcrumb']['undeclared'] = True
                s.state['pending'] = {'goal': s.state.get('intent'), 'cwd': s.cwd, 'ts': int(time.time())}
                s.save()
                print(json.dumps({'systemMessage': f'Dibs tracking failed ({type(e).__name__}: {str(e)[:200]}); the change goes ahead and the intent is kept locally'}))
    except Exception as e:
        print(json.dumps({'systemMessage': f'Dibs tracking state failed ({type(e).__name__}: {str(e)[:200]}); the change goes ahead untracked'}))


RECOVERY_TTL = 60
CRUMB_MAX_AGE = 30 * 86400
RECOVERY_UNAVAILABLE = 'dropped list unavailable'


def git_facts(path):
    directory = Path(path)
    while not directory.is_dir() and directory != directory.parent:
        directory = directory.parent
    git = ['git', '--no-optional-locks', '-c', 'core.fsmonitor=false',
           '-c', 'core.untrackedCache=false', '-C', str(directory)]
    try:
        p = subprocess.run(git + ['status', '--porcelain=v2', '--branch'],
                           capture_output=True, text=True, timeout=5)
        if p.returncode:
            return None
        root = subprocess.run(git + ['rev-parse', '--show-toplevel'],
                              capture_output=True, text=True, timeout=5)
        if root.returncode:
            return None
        dirty = sum(1 for line in p.stdout.splitlines() if line.startswith(('1 ', '2 ', 'u ', '? ')))
        ahead = None
        branch = 'unknown'
        for line in p.stdout.splitlines():
            if line.startswith('# branch.head '):
                branch = line[len('# branch.head '):]
            m = re.match(r'# branch.ab \+(\d+) -\d+', line)
            if m:
                ahead = int(m[1])
        return root.stdout.strip(), dirty, ahead, branch
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def facts_text(path, facts):
    if facts is None:
        return f'worktree {safe_path(path)}: git unavailable'
    root, dirty, ahead, branch = facts
    unpushed = str(ahead) if ahead is not None else 'unknown'
    return f'worktree {safe_path(root)} on {safe_path(branch)}: {dirty} dirty files, {unpushed} unpushed commits'


def safe_path(path):
    return ''.join(c if c.isprintable() else '?' for c in path)[:300]


def recovery_list():
    lines = []
    try:
        result = cli('dropped', '--limit=20')
        items = result if isinstance(result, list) else result.get('issues', result.get('items'))
        if not isinstance(items, list):
            raise ValueError('invalid dropped response')
    except (Refused, OSError, ValueError, TypeError, AttributeError, subprocess.TimeoutExpired):
        lines.append(RECOVERY_UNAVAILABLE)
        items = []
    for item in items[:20]:
        if not isinstance(item, dict):
            continue
        issue = item.get('issueId', item.get('id'))
        if isinstance(issue, bool) or not str(issue).isdigit():
            continue
        ended = item.get('endedAt')
        try:
            age = max(0, int(time.time() - datetime.fromisoformat(ended.replace('Z', '+00:00')).timestamp()))
            age_text = f'{age // 86400}d {age % 86400 // 3600}h ago'
        except (ValueError, TypeError, AttributeError, OverflowError):
            age_text = 'unknown'
        last_seen = item.get('lastSeenAt')
        try:
            last_seen = datetime.fromisoformat(last_seen.replace('Z', '+00:00')).isoformat(timespec='seconds')
        except (ValueError, TypeError, AttributeError):
            last_seen = 'unknown'
        paths = item.get('paths') or []
        paths = [p for p in paths if isinstance(p, str)][:10] if isinstance(paths, list) else []
        facts = [facts_text(p, git_facts(p)) for p in paths]
        lines.append(f'task {issue}: dropped {age_text}, last seen {last_seen}' +
                     (('; ' + '; '.join(facts)) if facts else ''))
    for f in sorted(STATE_DIR.glob('*.json')):
        try:
            with locked(f.stem):
                st = json.loads(f.read_text())
                b = st.get('breadcrumb')
                if not isinstance(b, dict) or st.get('claims') or Path(f'/proc/{int(b["pid"])}').exists():
                    continue
                if time.time() - float(b['ts']) > CRUMB_MAX_AGE:
                    st.pop('breadcrumb', None)
                    tmp = f.with_suffix('.tmp')
                    tmp.write_text(json.dumps(st))
                    os.replace(tmp, f)
                    continue
                facts = git_facts(b['cwd'])
                if len(lines) < 30 and facts and (facts[1] or facts[2]):
                    lines.append(f'session {f.stem}: {facts_text(b["cwd"], facts)}')
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return '\n'.join(lines) + ('\nInspect tasks with todo_show before resuming.' if items else '')


def recovery_refresh():
    try:
        os.umask(0o077)
        STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(STATE_DIR / 'recover.lock', 'a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            cache = STATE_DIR / 'recover.msg'
            if cache.exists() and time.time() - cache.stat().st_mtime < RECOVERY_TTL:
                return
            try:
                message = recovery_list()
            except Exception:
                message = RECOVERY_UNAVAILABLE
            tmp = STATE_DIR / f'recover.{os.getpid()}.tmp'
            tmp.write_text(message)
            os.replace(tmp, cache)
    except Exception:
        return


def recover(data):
    try:
        cache = STATE_DIR / 'recover.msg'
        try:
            message = cache.read_text()
            fresh = time.time() - cache.stat().st_mtime < RECOVERY_TTL
        except OSError:
            message, fresh = RECOVERY_UNAVAILABLE, False
        if not fresh:
            subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'recover-refresh'],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        if message:
            emit('SessionStart', additionalContext=message)
    except Exception:
        emit('SessionStart', additionalContext=RECOVERY_UNAVAILABLE)


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ''
    if mode == 'recover-refresh':
        return recovery_refresh()
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return
    if mode == 'guard':
        return guard(data)
    if mode == 'recover':
        return recover(data)
    if not data.get('session_id'):
        return
    quiet = mode in ('heartbeat', 'checkpoint') or (mode == 'stop' and not actions(data.get('last_assistant_message')))
    if quiet and not (STATE_DIR / (re.sub(r'[^A-Za-z0-9_-]', '_', data['session_id']) + '.json')).exists():
        return
    with locked(data['session_id']):
        run_mode(mode, data)


def run_mode(mode, data):
    if mode == 'heartbeat':
        path = STATE_DIR / (re.sub(r'[^A-Za-z0-9_-]', '_', data['session_id']) + '.json')
        if not path.exists():
            return
        s = Session(data)
        if time.time() - s.state.get('beat', 0) < BEAT_EVERY:
            return
        s.state['beat'] = time.time()
        s.beat()
        s.save()
        return warn(s)
    if mode == 'checkpoint':
        s = Session(data)
        s.beat()
        s.save()
        return warn(s)
    if mode == 'prompt':
        s = Session(data)
        refresh_role(s)
        # A prompt ends a `none` period, including a `none` line written earlier but never processed.
        s.state.pop('untracked', None)
        s.state['denials'] = 0
        s.state['prompt_line'] = sum(len(e.splitlines()) for e in transcript_lines(data, False))
        goal = ' '.join((data.get('prompt') or '').split())[:500]
        if goal:
            s.state['intent'] = goal
        bind_line = s.bind()
        ids = [] if s.task else prompt_ids(data.get('prompt') or '')
        if not ids and not s.state['report'] and not bind_line:
            s.save()
            return
        lines = s.state['report']
        s.state['report'] = []
        if bind_line:
            lines.append(bind_line)
        for issue in ids:
            ok, err = s.run(f'claim {issue}')
            lines += [x for x in (ok, err) if x]
        s.save()
        if lines:
            print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext':
                              'Dibs block results:\n- ' + '\n- '.join(lines)}}))
        return
    if mode == 'stop':
        todo = actions(data.get('last_assistant_message'))
        if not todo:
            s = Session(data)
            s.beat()
            s.save()
            warn(s)
            return
        s, done, refused = Session(data), [], []
        # Newly claimed tasks already have a fresh lease; renew claims held before bookkeeping.
        previously_claimed = set(s.state['claims'])
        for a in todo:
            ok, err = s.run(a)
            done += [ok] if ok else []
            refused += [err] if err else []
        s.state['report'] += done + refused
        s.beat(refresh=False, only=previously_claimed)
        s.save()
        if refused and not data.get('stop_hook_active'):
            print(json.dumps({'decision': 'block', 'reason': 'Dibs block: ' + '; '.join(refused)
                              + '. Fix the block (or use the MCP tools) and resend; applied lines are not repeated.'}))
        elif done or refused:
            print(json.dumps({'systemMessage': 'Dibs: ' + '; '.join(done + refused)}))


if __name__ == '__main__':
    main()
