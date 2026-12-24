#!/usr/bin/env python3
"""PreToolUse hook for AskUserQuestion: requires a decision brief and keeps low-stakes choices off the user.

A question needs Decide:, Context:, Why: and Risk: (low | high | irreversible, optionally followed by a short
note); If no answer: is optional. Each question needs a (Recommended) option and every option description needs
Next:. Markers must start a line. The older Where:, Reversible: (yes, low stakes | yes, high stakes | no) and
No answer: markers still count as Context:, Risk: and If no answer:. Brevity is enforced: a brief line over
BRIEF_LINE_MAX characters, an option description over BRIEF_OPTION_MAX, or a question over BRIEF_TOTAL_MAX denies
the call. Missing or long parts deny the call; after two consecutive such denials in a session the third call is allowed with a
warning. The count restarts when the last denial is over 30 minutes old (BRIEF_NOW, epoch seconds, replaces the
clock for tests). A missing or empty session_id is never counted and writes no state.
A call with a low-risk question (`Risk: low`, or the older `yes, low stakes` or `yes, low-stakes`) is denied with an instruction
to take the recommended option and note `Decided by default:`, unless a risky word stem (matched at a word start,
any suffix) appears in the question text or any option label or description; that deny never counts toward the
fail-open. The deny is skipped (the question is asked normally) in a session that opted in to being asked: one whose Sessioneer record
(`SESSIONEER_BIN` or `sessioneer`, `--show <session_id> --json`) carries the `ask me` tag (set with `sessioneer --tag-add 'ask me'`); a failed or unreadable
lookup counts as automated. BRIEF_ASK_ME=1 or 0 overrides the lookup for tests. State lives in BRIEF_STATE_DIR (default ~/.local/state/decision-brief/), written atomically.
Always exits 0.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time

# Each required part: its name, the accepted markers (current first), and where it is missing in the reply.
REQUIRED = (('Decide:', ('decide',)), ('Context:', ('context', 'where')), ('Why:', ('why',)))
RISK = re.compile(r'(?m)^\s*(?:risk:\s*(low|high|irreversible)|reversible:\s*(yes, low[ -]stakes|yes, high stakes|no))\b', re.I)
BRIEF_LINE = re.compile(r'(?mi)^\s*(decide|context|where|why|risk|reversible|if no answer|no answer):.*$')
LINE_MAX = int(os.environ.get('BRIEF_LINE_MAX') or 140)
OPTION_MAX = int(os.environ.get('BRIEF_OPTION_MAX') or 200)
TOTAL_MAX = int(os.environ.get('BRIEF_TOTAL_MAX') or 700)
RISKY = re.compile(r'\b(push|forc|delet|remov|rewrit|rebas|reset|send|sent|email|sms|charg|deploy|publish|production|prod\b|drop|'
                   r'truncat|wip|overwrit|destroy|kill|merg|migrat|purg|revok|credential|secret|token|password|dns|'
                   r'notif|post(?:s|ed|ing)?\b|upload|pay(?:s|ed|ing|ment|ments)?\b|release|archiv)', re.I)
FAIL_OPEN_AFTER = 2
DECAY_SECONDS = 30 * 60


def state_path(session):
    base = os.environ.get('BRIEF_STATE_DIR') or os.path.join(os.path.expanduser('~'), '.local', 'state', 'decision-brief')
    return base, os.path.join(base, hashlib.sha1(session.encode('utf-8', 'replace')).hexdigest())


def now():
    try:
        return int(float(os.environ['BRIEF_NOW']))
    except (KeyError, ValueError):
        return int(time.time())


def read_count(path):
    """Return the denial count, or 0 when missing, empty, corrupt or older than DECAY_SECONDS."""
    try:
        with open(path, encoding='utf-8') as handle:
            fields = handle.read().split()
        count, stamp = int(fields[0]), int(fields[1])
    except (OSError, ValueError, IndexError):
        return 0
    if now() - stamp > DECAY_SECONDS:
        return 0
    return max(0, count)


def write_count(base, path, count):
    temp = None
    try:
        os.makedirs(base, exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=base, prefix='.tmp-')
        with os.fdopen(handle, 'w', encoding='utf-8') as out:
            out.write(f'{count} {now()}')
        os.replace(temp, path)
        temp = None
    except OSError:
        pass
    finally:
        if temp:
            try:
                os.unlink(temp)
            except OSError:
                pass


def text_of(value):
    return value if isinstance(value, str) else ''


def missing_parts(question):
    text = text_of(question.get('question'))
    missing = [name for name, words in REQUIRED if not re.search(r'(?mi)^\s*(?:' + '|'.join(words) + r'):', text)]
    if not RISK.search(text):
        missing.append('Risk: (low | high | irreversible)')
    options = question.get('options')
    options = [o for o in options if isinstance(o, dict)] if isinstance(options, list) else []
    if not any('(recommended)' in text_of(o.get('label')).lower() for o in options):
        missing.append('an option labelled (Recommended)')
    if not options or any('next:' not in text_of(o.get('description')).lower() for o in options):
        missing.append('Next: in every option description')
    return missing


def too_long(question):
    """Brevity problems: a long brief line, a long option description, or a long question."""
    text = text_of(question.get('question'))
    problems = []
    for match in BRIEF_LINE.finditer(text):
        line = match.group(0).strip()
        if len(line) > LINE_MAX:
            problems.append(f'{line.split(":")[0]}: is {len(line)} characters, keep each line under {LINE_MAX}')
    if len(text) > TOTAL_MAX:
        problems.append(f'the question is {len(text)} characters, keep it under {TOTAL_MAX}')
    options = question.get('options')
    for option in options if isinstance(options, list) else []:
        description = text_of(option.get('description')) if isinstance(option, dict) else ''
        if len(description) > OPTION_MAX:
            problems.append(f'option "{text_of(option.get("label"))[:30]}" is {len(description)} characters, keep descriptions under {OPTION_MAX}')
    return problems


def eligible(question):
    text = text_of(question.get('question'))
    match = RISK.search(text)
    if not match or not (match.group(1) or match.group(2) or '').lower().startswith(('low', 'yes, low')):
        return False
    options = question.get('options')
    parts = [text]
    for option in options if isinstance(options, list) else []:
        if isinstance(option, dict):
            parts += [text_of(option.get('label')), text_of(option.get('description'))]
    return not RISKY.search('\n'.join(parts))


def asks_me(session):
    """True when Sessioneer tags this session `ask me` (Andres opted in to being asked); any failure means auto-answer."""
    forced = os.environ.get('BRIEF_ASK_ME')
    if forced in ('0', '1'):
        return forced == '1'
    if not isinstance(session, str) or not session:
        return False
    try:
        proc = subprocess.run([os.environ.get('SESSIONEER_BIN') or 'sessioneer', '--show', session, '--json'],
                              capture_output=True, text=True, timeout=2)
        record = json.loads(proc.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return False
    tags = record.get('tags') if isinstance(record, dict) and record.get('ok') is True else None
    return isinstance(tags, list) and 'ask me' in tags


def name_of(question, index):
    return text_of(question.get('header')) or text_of(question.get('question'))[:60] or f'question {index + 1}'


def emit(decision, **fields):
    spec = {'hookEventName': 'PreToolUse'}
    if decision:
        spec['permissionDecision'] = decision
    spec.update(fields)
    print(json.dumps({'hookSpecificOutput': spec}))


def main():
    try:
        data = json.loads(sys.stdin.read())
    except ValueError:
        return
    if not isinstance(data, dict) or data.get('tool_name') != 'AskUserQuestion':
        return
    tool_input = data.get('tool_input')
    questions = tool_input.get('questions') if isinstance(tool_input, dict) else None
    if not isinstance(questions, list):
        return
    questions = [q for q in questions if isinstance(q, dict)]
    session = data.get('session_id')
    tracked = isinstance(session, str) and bool(session)
    base, path = state_path(session) if tracked else (None, None)

    problems = []
    for index, question in enumerate(questions):
        missing = missing_parts(question)
        if missing:
            problems.append(f'{name_of(question, index)}: {"; ".join(missing)}')
        for long in too_long(question):
            problems.append(f'{name_of(question, index)}: {long}')
    count = read_count(path) if tracked else 0
    if problems:
        if tracked and count >= FAIL_OPEN_AFTER:
            write_count(base, path, 0)
            emit('', additionalContext='The decision brief check let this AskUserQuestion through after two denials. '
                 'It still had these problems: ' + ' | '.join(problems) + '. Write the brief the rule asks for next time.')
            return
        if tracked:
            write_count(base, path, count + 1)
        emit('deny', permissionDecisionReason='The question brief has problems. Fix them and ask again (rule 930: Decide, Context, Why, Risk, short lines). Problems: ' + ' | '.join(problems))
        return

    names = [name_of(q, i) for i, q in enumerate(questions) if eligible(q)]
    if names and asks_me(session):
        names = []
    if names:
        emit('deny', permissionDecisionReason=(
            'Do not ask the user about these low-risk questions: ' + ', '.join(names) + '. '
            'Take the recommended option for each, continue, and add a line `Decided by default:` to your reply '
            'naming the choice and why. Ask only the remaining questions, if any.'))
        return
    if tracked:
        write_count(base, path, 0)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
