#!/usr/bin/env python3
"""Classify one PreToolUse call for the PARK gate.

Reads the hook JSON on stdin and prints one line: {"decision":"allow"} or
{"decision":"deny","why":"..."}. Everything not recognised is denied, because the
gate only runs while the session must not start new work.
"""
import json
import os
import re
import shutil
import sys

READ_TOOLS = {'Read', 'Grep', 'Glob', 'LS', 'NotebookRead', 'AskUserQuestion', 'ToolSearch', 'TodoWrite'}
DIBS_DENIED = {'todo_claim', 'todo_scaffold_plan'}

# No option of these writes a file or runs a program, so any arguments are allowed.
UNRESTRICTED = {
    'ls', 'cat', 'head', 'tail', 'wc', 'grep', 'egrep', 'fgrep', 'stat', 'pwd', 'echo',
    'printf', 'true', 'false', ':', 'which', 'type', 'realpath', 'readlink', 'basename',
    'dirname', 'id', 'whoami', 'uname', 'du', 'df', 'cut', 'tr', 'diff', 'cmp', 'comm',
    'jq', 'column', 'nl', 'test', '[', 'tac', 'rev', 'od', 'hexdump', 'md5sum',
    'sha1sum', 'sha256sum', 'cksum',
}

SORT_SHORT = re.compile(r'^-[bdfghiMnrRsuVzcC]*([kt].*)?$')
SORT_LONG = {
    '--numeric-sort', '--reverse', '--unique', '--human-numeric-sort', '--version-sort',
    '--ignore-case', '--stable', '--general-numeric-sort', '--month-sort', '--random-sort',
    '--ignore-leading-blanks', '--dictionary-order', '--zero-terminated', '--check',
}
SORT_LONG_VALUE = {'--key', '--field-separator'}

DATE_FLAGS = {
    '-u', '--utc', '--universal', '-R', '--rfc-email', '-I', '-Idate', '-Ihours', '-Iminutes',
    '-Iseconds', '-Ins', '-Is', '--iso-8601', '--iso-8601=date', '--iso-8601=hours',
    '--iso-8601=minutes', '--iso-8601=seconds', '--iso-8601=ns', '--rfc-3339=date',
    '--rfc-3339=seconds', '--rfc-3339=ns',
}

GIT_READ = {
    'status', 'log', 'diff', 'show', 'rev-parse', 'ls-files', 'blame', 'describe', 'shortlog',
    'rev-list', 'ls-tree', 'cat-file', 'merge-base', 'show-ref', 'for-each-ref', 'name-rev',
    'count-objects',
}
GIT_GLOBAL_FLAGS = {'--no-pager', '--no-optional-locks', '-P'}
# Exact names only: GNU-style abbreviation means a prefix of --output or --ext-diff
# would act as that option, so nothing here may be a prefix of a dangerous name.
GIT_READ_LONG = {
    '--oneline', '--stat', '--shortstat', '--numstat', '--name-only', '--name-status', '--graph',
    '--decorate', '--all', '--cached', '--staged', '--short', '--branch', '--porcelain',
    '--no-color', '--abbrev-commit', '--patch', '--reverse', '--first-parent', '--merges',
    '--no-merges', '--follow', '--no-renames', '--word-diff', '--summary', '--raw',
    '--abbrev-ref', '--show-toplevel', '--git-dir', '--is-inside-work-tree', '--verify',
    '--quiet', '--symbolic-full-name', '--others', '--modified', '--deleted',
    '--exclude-standard', '--tags', '--always', '--dirty', '--long',
}
GIT_READ_LONG_VALUE = {
    '--format', '--pretty', '--date', '--since', '--until', '--after', '--before', '--author',
    '--committer', '--grep', '--max-count', '--skip', '--unified', '--diff-filter',
    '--untracked-files', '--color', '--abbrev',
}
GIT_READ_SHORT = re.compile(r'^-[abcdelmnopqrstuvwzMCRSUL]+\d*$')
GIT_CONFIG_FLAGS = {'--local', '--global', '--system', '--worktree', '--show-origin',
                    '--show-scope', '--name-only', '-z', '--null', '--includes', '--no-includes'}
GIT_BRANCH_FLAGS = {'-a', '-r', '-v', '-vv', '--all', '--remotes', '--verbose', '--show-current'}
GIT_BRANCH_VALUE_FLAGS = {'--contains', '--no-contains', '--merged', '--no-merged', '--points-at'}

RTK_SUBCOMMANDS = {'git', 'ls', 'grep', 'diff', 'wc'}
SAFE_ENV = re.compile(r'^(NO_COLOR|CLICOLOR|CLICOLOR_FORCE|COLUMNS|LINES|TERM|TZ|LANG|LC_ALL|LC_[A-Z]+)$')
ASSIGN = re.compile(r'^([A-Za-z_][A-Za-z0-9_]*)(\+?)=')
DURATION = re.compile(r'^\d+(\.\d+)?[smhd]?$')
SED_SCRIPT = re.compile(r'^(\d+|\$)(,(\d+|\$))?p$')
KEY = re.compile(r'[0-9a-f]{64}')


class Deny(Exception):
    pass


def split_command(src):
    """Split a shell command into segments of (word, expanded) pairs, words after quote
    removal; deny anything the parser cannot prove harmless (substitution, heredocs,
    file-writing redirects). A word is expanded when the shell would rewrite it: an
    unquoted brace or glob character, or a `$` outside single quotes."""
    segments = []
    words = []
    buf = []
    started = False
    quoted = False
    expanded = False
    pending = None
    i = 0
    n = len(src)

    def flush_word():
        nonlocal buf, started, quoted, expanded, pending
        if not started:
            return
        word = ''.join(buf)
        was_expanded = expanded
        buf, started, quoted, expanded = [], False, False, False
        if pending is None:
            words.append((word, was_expanded))
            return
        kind, pending = pending, None
        if kind == 'in':
            return
        if kind == 'dup' and (word == '-' or word.isdigit()):
            return
        if word != '/dev/null':
            raise Deny('output redirect to ' + word)

    def end_segment():
        nonlocal words
        flush_word()
        if pending is not None:
            raise Deny('redirect without a target')
        if words:
            segments.append(words)
        words = []

    while i < n:
        c = src[i]
        nxt = src[i + 1] if i + 1 < n else ''
        if c == '\\':
            if nxt == '\n':
                i += 2
                continue
            if not nxt:
                raise Deny('trailing backslash')
            buf.append(nxt)
            started = quoted = True
            i += 2
        elif c == "'":
            end = src.find("'", i + 1)
            if end < 0:
                raise Deny('unterminated quote')
            buf.append(src[i + 1:end])
            started = quoted = True
            i = end + 1
        elif c == '"':
            i += 1
            started = quoted = True
            while True:
                if i >= n:
                    raise Deny('unterminated quote')
                d = src[i]
                if d == '"':
                    i += 1
                    break
                if d == '`' or (d == '$' and src[i + 1:i + 2] in ('(', '{', '[')):
                    raise Deny('command substitution')
                if d == '$':
                    expanded = True
                if d == '\\' and i + 1 < n:
                    if src[i + 1] in '"\\$`':
                        buf.append(src[i + 1])
                    elif src[i + 1] == '\n':
                        pass
                    else:
                        buf.append(d + src[i + 1])
                    i += 2
                    continue
                buf.append(d)
                i += 1
        elif c == '`':
            raise Deny('command substitution')
        elif c == '$':
            if nxt in ('(', '{', '[', "'", '"'):
                raise Deny('expansion')
            buf.append(c)
            started = expanded = True
            i += 1
        elif c in ' \t':
            flush_word()
            i += 1
        elif c == '#' and not started:
            while i < n and src[i] != '\n':
                i += 1
        elif c == '\n' or c == ';':
            end_segment()
            i += 1
        elif c == '|':
            end_segment()
            i += 2 if nxt in ('|', '&') else 1
        elif c == '&' and nxt == '>':
            flush_word()
            i += 2
            if src[i:i + 1] == '>':
                i += 1
            pending = 'file'
        elif c == '&':
            end_segment()
            i += 2 if nxt == '&' else 1
        elif c in '()':
            raise Deny('subshell or group')
        elif c == '>':
            if started and not quoted and ''.join(buf).isdigit():
                buf, started = [], False
            else:
                flush_word()
            i += 1
            kind = 'file'
            if src[i:i + 1] in ('>', '|'):
                i += 1
            elif src[i:i + 1] == '&':
                i += 1
                kind = 'dup'
            if src[i:i + 1] == '(':
                raise Deny('process substitution')
            pending = kind
        elif c == '<':
            if nxt in ('(', '<', '>'):
                raise Deny('heredoc or process substitution')
            if started and not quoted and ''.join(buf).isdigit():
                buf, started = [], False
            else:
                flush_word()
            i += 1
            kind = 'in'
            if src[i:i + 1] == '&':
                i += 1
                kind = 'dup'
            pending = kind
        else:
            if c in '{}*?[':
                expanded = True
            buf.append(c)
            started = True
            i += 1
    end_segment()
    return segments


def takes_value(args, i, what):
    # The option just read takes args[i] as its value.
    if i >= len(args):
        raise Deny(what + ' without a value')
    return i + 1


def check_git_read(sub, args):
    for word in args:
        if word == '--':
            return
        if not word.startswith('-') or re.fullmatch(r'-\d+', word) or GIT_READ_SHORT.match(word):
            continue
        name, eq, _ = word.partition('=')
        if (not eq and word in GIT_READ_LONG) or (eq and name in GIT_READ_LONG_VALUE):
            continue
        raise Deny('git ' + sub + ' option ' + word)


def check_git_config(words):
    # Exact read shapes only: `git config set KEY --get` writes, so the action must come first.
    if words in (['--list'], ['-l'], ['list']):
        return
    if words[:1] in (['--get'], ['--get-all'], ['--get-regexp']):
        operands = words[1:]
    elif words[:1] == ['get']:
        operands = words[2:] if words[1:2] in (['--all'], ['--regexp']) else words[1:]
    else:
        raise Deny('git config')
    if not 1 <= len(operands) <= 2 or any(w.startswith('-') for w in operands):
        raise Deny('git config')


def check_git(args):
    i = 0
    while i < len(args):
        if args[i] in GIT_GLOBAL_FLAGS:
            i += 1
        elif args[i] == '-C' and i + 1 < len(args):
            i += 2
        else:
            break
    args = args[i:]
    if not args:
        raise Deny('git without a subcommand')
    sub, rest = args[0], args[1:]
    if sub in GIT_READ:
        return check_git_read(sub, rest)
    if sub in ('add', 'commit'):
        return
    if sub == 'branch':
        j = 0
        listing = False
        while j < len(rest):
            word = rest[j]
            if word in GIT_BRANCH_FLAGS:
                j += 1
            elif word == '--list':
                listing = True
                j += 1
            elif word in GIT_BRANCH_VALUE_FLAGS and j + 1 < len(rest):
                j += 2
            elif listing and not word.startswith('-'):
                j += 1
            else:
                raise Deny('git branch ' + word)
        return
    if sub == 'remote':
        if rest in ([], ['-v']) or (len(rest) == 2 and rest[0] == 'get-url' and not rest[1].startswith('-')):
            return
        raise Deny('git remote')
    if sub == 'worktree':
        if rest[:1] == ['list']:
            return check_git_read('worktree list', rest[1:])
        raise Deny('git worktree')
    if sub == 'stash':
        if rest[:1] in (['list'], ['show']):
            return check_git_read('stash ' + rest[0], rest[1:])
        raise Deny('git stash')
    if sub == 'tag':
        if not rest:
            return
        if rest[0] in ('-l', '--list'):
            return check_git_read('tag', rest[1:])
        raise Deny('git tag')
    if sub == 'reflog':
        if not rest or rest == ['show']:
            return
        raise Deny('git reflog')
    if sub == 'config':
        return check_git_config([w for w in rest if w not in GIT_CONFIG_FLAGS])
    raise Deny('git ' + sub)


def check_sort(args):
    i = 0
    while i < len(args):
        word = args[i]
        i += 1
        if word == '-' or not word.startswith('-') or word in SORT_LONG:
            continue
        name, eq, _ = word.partition('=')
        if name in SORT_LONG_VALUE:
            if not eq:
                i = takes_value(args, i, 'sort ' + word)
            continue
        found = SORT_SHORT.match(word)
        if not found:
            raise Deny('sort option ' + word)
        if found.group(1) in ('k', 't'):
            i = takes_value(args, i, 'sort ' + word)


def check_date(args):
    i = 0
    while i < len(args):
        word = args[i]
        i += 1
        if word in DATE_FLAGS or word.startswith(('+', '--date=', '--reference=')):
            continue
        if word in ('-d', '-r'):
            i = takes_value(args, i, 'date ' + word)
        elif word[:2] not in ('-d', '-r'):
            raise Deny('date argument ' + word)


def check_sed(args):
    if len(args) < 2 or args[0] != '-n' or not SED_SCRIPT.match(args[1]):
        raise Deny('sed beyond a print range')
    if any(w.startswith('-') and w != '-' for w in args[2:]):
        raise Deny('sed option')


RESTRICTED = {'sort': check_sort, 'date': check_date, 'sed': check_sed, 'git': check_git}


def same_file(cmd, cwd, expected):
    # A relative path resolves against the session cwd; after a cd it is unknown (cwd None).
    if not expected or (cwd is None and not os.path.isabs(cmd)):
        return False
    return os.path.realpath(os.path.join(cwd or '/', cmd)) == os.path.realpath(expected)


def check_command(words, cwd):
    texts = [text for text, _ in words]
    cmd, args = texts[0], texts[1:]
    if '=' in cmd:
        raise Deny('command word contains =')
    if words[0][1] and cmd != '[':
        raise Deny('command word is not literal')
    if '/' in cmd:
        base = os.path.basename(cmd)
        if base == 'sessioneer' and same_file(cmd, cwd, shutil.which('sessioneer')):
            return
        if (base == 'quota-check.sh' and len(args) == 2 and args[0] == '--lift-park' and KEY.fullmatch(args[1])
                and same_file(cmd, cwd, os.path.join(os.path.dirname(__file__), 'quota-check.sh'))):
            return
        raise Deny('command ' + cmd)
    if cmd == 'sessioneer':
        return
    if cmd == 'printf' and args and (args[0].startswith('-v') or words[1][1]):
        # -v sets a shell variable such as PATH; an expanded first word could become -v.
        raise Deny('printf -v')
    if cmd in ('test', '[') and any(text in ('-v', '-R') or (was_expanded and '-' in text)
                                    for text, was_expanded in words[1:]):
        # -v and -R evaluate an array subscript, which can run a command substitution;
        # a brace expansion such as {-v,} produces -v.
        raise Deny(cmd + ' -v or -R')
    if cmd in UNRESTRICTED:
        return
    if cmd == 'command' and args[:1] in (['-v'], ['-V']):
        return
    if cmd in RESTRICTED:
        if any(was_expanded for _, was_expanded in words):
            raise Deny(cmd + ' with a shell expansion')
        return RESTRICTED[cmd](args)
    raise Deny('command ' + cmd)


def check_segment(words, cwd):
    texts = [text for text, _ in words]
    i = 0
    while i < len(texts):
        word = texts[i]
        found = ASSIGN.match(word)
        if found:
            if found.group(2) or not SAFE_ENV.match(found.group(1)):
                raise Deny('environment assignment ' + found.group(1))
            i += 1
        elif word in ('cd', 'pushd', 'popd'):
            return
        elif word == 'rtk':
            if texts[i + 1:i + 2] == ['proxy']:
                i += 2
            elif texts[i + 1:i + 2] and texts[i + 1] in RTK_SUBCOMMANDS:
                i += 1
            else:
                raise Deny('rtk subcommand')
        elif word == 'timeout':
            i += 1
            while i < len(texts) and texts[i].startswith('-'):
                opt = texts[i]
                if opt in ('-k', '-s', '--kill-after', '--signal'):
                    i += 2
                elif re.match(r'^(--kill-after=|--signal=|-[ks].)', opt) or opt in (
                        '--foreground', '--preserve-status', '-v', '--verbose'):
                    i += 1
                else:
                    raise Deny('timeout option ' + opt)
            if i >= len(texts) or not DURATION.match(texts[i]):
                raise Deny('timeout without a duration')
            i += 1
        else:
            break
    if i >= len(texts):
        raise Deny('empty command')
    check_command(words[i:], cwd)


def check_bash(command, cwd):
    if not isinstance(command, str) or not command.strip():
        raise Deny('empty command')
    segments = split_command(command)
    if not segments:
        raise Deny('empty command')
    for words in segments:
        check_segment(words, cwd)
        if any(text in ('cd', 'pushd', 'popd') for text, _ in words):
            # Later relative paths no longer resolve against the hook's cwd.
            cwd = None


def check_tool(name, tool_input, cwd):
    if name in READ_TOOLS:
        return
    if name == 'Skill':
        raise Deny("a skill can start a subagent; read the skill's SKILL.md with Read instead")
    if name == 'Bash':
        command = tool_input.get('command') if isinstance(tool_input, dict) else None
        return check_bash(command, cwd)
    if name.startswith('mcp__dibs__'):
        if name[len('mcp__dibs__'):] in DIBS_DENIED:
            raise Deny('Dibs claims are blocked')
        return
    raise Deny('tool ' + name + ' changes or starts work')


def main():
    payload = json.load(sys.stdin)
    name = payload.get('tool_name')
    cwd = payload.get('cwd')
    if not isinstance(cwd, str) or not cwd:
        cwd = os.getcwd()
    if not isinstance(name, str) or not name:
        verdict = {'decision': 'allow'}
    else:
        try:
            check_tool(name, payload.get('tool_input'), cwd)
            verdict = {'decision': 'allow'}
        except Deny as why:
            verdict = {'decision': 'deny', 'why': str(why)}
    print(json.dumps(verdict))


if __name__ == '__main__':
    main()
