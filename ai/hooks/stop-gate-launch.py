#!/usr/bin/env python3
"""Print "missing" when a Claude transcript shows no launch offer: no AskUserQuestion call in the current
turn and no successful sessioneer launch anywhere in the session. Print nothing otherwise, including when
the transcript cannot be read (the stop gate fails open).

With --asked, print "none" when the current turn called no AskUserQuestion (the launch check is skipped); print
nothing when it did or when the transcript cannot be read.

With --peer, print "peer" when the last user prompt of the transcript starts with "[sessioneer peer:".

With --checkpoint, print "missing" when the last successful history-making git call (commit, cherry-pick, revert,
am, merge, rebase; not with --abort, --quit, --dry-run, --help, --show-current-patch or --no-commit) has no Dibs
checkpoint after it: a successful todo_comment, todo_release, todo_complete or
todo_revise MCP or CLI call, or a ```dibs block with a note, append or done line in an assistant message. The final
message, which the transcript may not hold yet, is read from stdin.

Usage: stop-gate-launch.py [--asked|--peer|--checkpoint] TRANSCRIPT
"""
import json
import os
import re
import shlex
import sys

SEPARATORS = set(';&|()\n')
PREFIXES = {'env', 'timeout', 'rtk', 'nohup', 'command', 'exec', 'do', 'then', 'else', '{', '-i'}
HEREDOC = re.compile(r"(?<!<)<<(?!<)-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n.*?^[ \t]*\2[ \t]*$", re.S | re.M)


def commands(text):
    """The simple commands of a shell line as token lists; a quoted prompt stays one token."""
    text = HEREDOC.sub(r'\3', text.replace('\\\n', ' '))
    lex = shlex.shlex(text, posix=True, punctuation_chars=';&|()<>\n')
    lex.whitespace = ' \t\r'
    lex.whitespace_split = True
    words = []
    try:
        for token in lex:
            if set(token) <= SEPARATORS:
                yield words
                words = []
            else:
                words.append(token)
    except ValueError:
        pass
    yield words


def launch_kind(command):
    """'direct' for --rotate or a --workdir launch, 'auto' for --next (launches only if its output says so)."""
    kind = None
    if 'sessioneer' not in command:
        return kind
    for words in commands(command):
        while words and (words[0] in PREFIXES or re.match(r'\w+=|\d+[smh]?$', words[0])):
            words = words[1:]
        if not words or os.path.basename(words[0]) != 'sessioneer':
            continue
        flags = {w.split('=', 1)[0] for w in words[1:] if w.startswith('-')}
        if flags & {'--dry-run', '--help', '-h', '--send', '--offer'}:
            continue
        if flags & {'--rotate', '--workdir'} and '--next' not in flags:
            return 'direct'
        if '--next' in flags:
            kind = 'auto'
    return kind


def blocks(entry):
    content = (entry.get('message') or {}).get('content')
    if isinstance(content, str):
        return [{'type': 'text', 'text': content}]
    return [b for b in content or [] if isinstance(b, dict)]


def starts_turn(entry):
    if entry.get('type') != 'user' or entry.get('isMeta') or entry.get('isCompactSummary'):
        return False
    if (entry.get('origin') or {}).get('kind') == 'task-notification':
        return False
    parts = blocks(entry)
    return bool(parts) and not any(b.get('type') == 'tool_result' for b in parts)


def no_question_asked(lines):
    asked = False
    seen = False
    for line in lines:
        try:
            entry = json.loads(line)
            if entry.get('isSidechain') or entry.get('type') not in ('user', 'assistant'):
                continue
            seen = True
            if starts_turn(entry):
                asked = False
            if any(b.get('type') == 'tool_use' and b.get('name') == 'AskUserQuestion' for b in blocks(entry)):
                asked = True
        except (ValueError, AttributeError, TypeError):
            continue
    return seen and not asked


def peer_turn(lines):
    text = None
    for line in lines:
        try:
            entry = json.loads(line)
            if not entry.get('isSidechain') and starts_turn(entry):
                text = ''.join(b.get('text', '') for b in blocks(entry) if b.get('type') == 'text')
        except (ValueError, AttributeError, TypeError):
            continue
    return text is not None and text.lstrip().startswith('[sessioneer peer:')


def offer_missing(lines):
    asked = False
    launches = {}
    seen = False
    for line in lines:
        try:
            entry = json.loads(line)
            if entry.get('isSidechain') or entry.get('type') not in ('user', 'assistant'):
                continue
            seen = True
            if starts_turn(entry):
                asked = False
            for block in blocks(entry):
                if block.get('type') == 'tool_use':
                    if block.get('name') == 'AskUserQuestion':
                        asked = True
                    elif block.get('name') == 'Bash':
                        kind = launch_kind(str((block.get('input') or {}).get('command', '')))
                        if kind:
                            launches[block.get('id')] = kind
                elif block.get('type') == 'tool_result' and not block.get('is_error'):
                    kind = launches.get(block.get('tool_use_id'))
                    if kind == 'direct' or (kind == 'auto' and 'auto-continued:' in json.dumps(block.get('content'))):
                        return False
        except (ValueError, AttributeError, TypeError):
            continue
    return seen and not asked


GIT_COMMITTING = {'commit', 'cherry-pick', 'revert', 'am', 'merge', 'rebase'}
GIT_OPTS_WITH_VALUE = {'-C', '-c', '--git-dir', '--work-tree', '--namespace', '--config-env'}
GIT_NO_HISTORY = {'--abort', '--quit', '--dry-run', '--help', '--show-current-patch', '--no-commit'}
DIBS_CLI_WRITES = {'todo:comment', 'todo:release', 'todo:complete', 'todo:revise'}
DIBS_MCP_WRITE = re.compile(r'^mcp__.+__todo_(comment|release|complete|revise)$')
DIBS_BLOCK = re.compile(r'^```dibs[ \t]*\n(.*?)^```[ \t]*$', re.M | re.S)
DIBS_BLOCK_NOTE = re.compile(r'^[ \t]*(?:note[ \t]+\d+[ \t]*:|append[ \t]+\d+\b|done[ \t]+\d+\b)', re.M)


def git_commits(command):
    """True when a shell line runs a git subcommand that makes history; quoted, echoed or heredoc text is not run."""
    if 'git' not in command:
        return False
    for words in commands(command):
        while words and (words[0] in PREFIXES or re.match(r'\w+=|\d+[smh]?$', words[0])):
            words = words[1:]
        if not words or os.path.basename(words[0]) != 'git':
            continue
        rest = iter(words[1:])
        for word in rest:
            if word in GIT_OPTS_WITH_VALUE:
                next(rest, None)
            elif not word.startswith('-'):
                args = set(rest)
                if word in GIT_COMMITTING and not args & GIT_NO_HISTORY \
                        and not (word in ('cherry-pick', 'revert') and '-n' in args):
                    return True
                break
    return False


def dibs_cli_write(command):
    return 'todo:' in command and any(DIBS_CLI_WRITES & set(words) for words in commands(command))


def has_checkpoint_block(text):
    return any(DIBS_BLOCK_NOTE.search(body) for body in DIBS_BLOCK.findall(text or ''))


def checkpoint_missing(lines, final=''):
    pending = {}
    last_commit = last_checkpoint = -1
    position = 0
    for line in lines:
        try:
            entry = json.loads(line)
            if entry.get('isSidechain') or entry.get('type') not in ('user', 'assistant'):
                continue
            for block in blocks(entry):
                position += 1
                kind = block.get('type')
                if kind == 'text' and entry.get('type') == 'assistant' and has_checkpoint_block(block.get('text')):
                    last_checkpoint = position
                elif kind == 'tool_use':
                    name = block.get('name') or ''
                    command = str((block.get('input') or {}).get('command', '')) if name == 'Bash' else ''
                    if DIBS_MCP_WRITE.match(name) or (command and dibs_cli_write(command)):
                        pending[block.get('id')] = 'checkpoint'
                    elif command and git_commits(command):
                        pending[block.get('id')] = 'commit'
                elif kind == 'tool_result' and not block.get('is_error'):
                    done = pending.pop(block.get('tool_use_id'), None)
                    if done == 'commit':
                        last_commit = position
                    elif done == 'checkpoint':
                        last_checkpoint = position
        except (ValueError, AttributeError, TypeError):
            continue
    return last_commit >= 0 and last_checkpoint < last_commit and not has_checkpoint_block(final)


if __name__ == '__main__':
    try:
        args = [a for a in sys.argv[1:] if not a.startswith('--')]
        if sys.argv[1:2] == ['--checkpoint']:
            final = '' if sys.stdin.isatty() else sys.stdin.read()
            with open(args[0], encoding='utf-8', errors='replace') as transcript:
                if checkpoint_missing(transcript, final):
                    print('missing')
            sys.exit(0)
        check = {'--asked': no_question_asked, '--peer': peer_turn}.get(sys.argv[1] if len(sys.argv) > 2 else '', offer_missing)
        with open(args[0], encoding='utf-8', errors='replace') as transcript:
            if check(transcript):
                print({no_question_asked: 'none', peer_turn: 'peer'}.get(check, 'missing'))
    except (OSError, IndexError):
        pass
