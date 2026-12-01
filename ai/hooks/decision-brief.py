#!/usr/bin/env python3
"""PreToolUse hook for AskUserQuestion: requires a decision brief and keeps low-stakes choices off the user.

A question needs Where:, Decide:, Why:, Reversible: (yes, low stakes | yes, high stakes | no) and No answer:;
each question needs a (Recommended) option and every option description needs Next:.
Missing parts deny the call; after two consecutive such denials in a session the third call is allowed with a
warning. A call with a reversible low-stakes question (no risky word) is denied with an instruction to take the
recommended option and note `Decided by default:`; that deny never counts toward the fail-open.
State lives in BRIEF_STATE_DIR (default ~/.local/state/decision-brief/). Always exits 0.
"""
import hashlib
import json
import os
import re
import sys

MARKERS = ('Where:', 'Decide:', 'Why:', 'No answer:')
REVERSIBLE = re.compile(r'reversible:\s*(yes, low stakes|yes, high stakes|no)\b', re.I)
RISKY = re.compile(r'\b(push|force|delete|remove|rewrite|rebase|reset|send|email|sms|charge|deploy|publish|production)\b', re.I)
FAIL_OPEN_AFTER = 2


def state_path(session):
    base = os.environ.get('BRIEF_STATE_DIR') or os.path.join(os.path.expanduser('~'), '.local', 'state', 'decision-brief')
    return base, os.path.join(base, hashlib.sha1(session.encode('utf-8', 'replace')).hexdigest())


def read_count(path):
    try:
        with open(path, encoding='utf-8') as handle:
            return max(0, int(handle.read().strip()))
    except (OSError, ValueError):
        return 0


def write_count(base, path, count):
    try:
        os.makedirs(base, exist_ok=True)
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write(str(count))
    except OSError:
        pass


def text_of(value):
    return value if isinstance(value, str) else ''


def missing_parts(question):
    text = text_of(question.get('question'))
    lowered = text.lower()
    missing = [marker for marker in MARKERS if marker.lower() not in lowered]
    if not REVERSIBLE.search(text):
        missing.append('Reversible: (yes, low stakes | yes, high stakes | no)')
    options = question.get('options')
    options = [o for o in options if isinstance(o, dict)] if isinstance(options, list) else []
    if not any('(recommended)' in text_of(o.get('label')).lower() for o in options):
        missing.append('an option labelled (Recommended)')
    if not options or any('next:' not in text_of(o.get('description')).lower() for o in options):
        missing.append('Next: in every option description')
    return missing


def eligible(question):
    text = text_of(question.get('question'))
    match = REVERSIBLE.search(text)
    return bool(match) and match.group(1).lower() == 'yes, low stakes' and not RISKY.search(text)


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
    base, path = state_path(session if isinstance(session, str) and session else 'unknown')

    problems = []
    for index, question in enumerate(questions):
        missing = missing_parts(question)
        if missing:
            problems.append(f'{name_of(question, index)}: {"; ".join(missing)}')
    count = read_count(path)
    if problems:
        if count >= FAIL_OPEN_AFTER:
            write_count(base, path, 0)
            emit('', additionalContext='The decision brief check let this AskUserQuestion through after two denials. '
                 'It still lacked: ' + ' | '.join(problems) + '. Write the full brief next time.')
            return
        write_count(base, path, count + 1)
        emit('deny', permissionDecisionReason='The question lacks brief parts. Add and ask again. Missing: ' + ' | '.join(problems))
        return

    names = [name_of(q, i) for i, q in enumerate(questions) if eligible(q)]
    if names:
        emit('deny', permissionDecisionReason=(
            'Do not ask the user about these reversible, low-stakes questions: ' + ', '.join(names) + '. '
            'Take the recommended option for each, continue, and add a line `Decided by default:` to your reply '
            'naming the choice and why. Ask only the remaining questions, if any.'))
        return
    write_count(base, path, 0)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
