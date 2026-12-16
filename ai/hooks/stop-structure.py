#!/usr/bin/env python3
"""Check the section format of a final reply (rule 1226) for the stop gate.

stdin:  JSON {message, tracked, peer, asked_question, mode}
stdout: JSON {problems, notes, status, bypass, light}; exit 0 always, so unreadable input allows.

Structure issues are problems (mode block) or "would block" notes (mode log); mode off and untracked
sessions report none. Style findings are notes only.
"""
import json
import re
import sys

STATUS_RE = re.compile(r'^(Safe to archive this session\.|All planned work is done\.|'
                       r'(Continue in this session|Continue in a different session|Waiting on Andres|Waiting on other work): \S.*)$')
OPTIONAL = ['Unverified', 'Blocked by', 'Decisions for Andres', 'Waiting on', 'Links']
KNOWN = {'Result', 'Status', *OPTIONAL}
BYPASS_RE = re.compile(r'^Format: plain \((.+)\)\s*$')
BYPASS_MAX_LINES = 8
SIDE_RE = re.compile(r'^\[(complete|work)\b')
QUESTION_RE = re.compile(r'\?[\s*_`)"]*$')
HEADING_RE = re.compile(r'^## (\S.*?)\s*$')

FILLER_RE = re.compile(r"\b(please|simply|just|quickly|easy)\b|\blet['’]s\b", re.I)
PATH_RE = re.compile(r'(?<![\w/:.~])/[\w.-]+/[\w./-]+|(?<![\w~])~/\S')
UUID_RE = re.compile(r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b', re.I)
TASK_RE = re.compile(r'\b(task|plan|issue) #?\d{2,}\b', re.I)


def scan(message):
    """Lines as (text, fenced); fence marker lines count as fenced."""
    out, fenced = [], False
    for line in message.splitlines():
        if line.lstrip().startswith('```'):
            out.append((line, True))
            fenced = not fenced
        else:
            out.append((line, fenced))
    return out


def prose(lines):
    """Non-empty lines that are neither fenced nor a [complete ...] / [work ...] line."""
    return [t.strip() for t, f in lines if not f and t.strip() and not SIDE_RE.match(t.strip())]


def style_notes(lines):
    text = '\n'.join(t for t, f in lines if not f and not SIDE_RE.match(t.strip()))
    text = re.sub(r'\[[^\]]*\]\([^)]*\)', ' ', text)
    text = re.sub(r'`[^`\n]*`', ' ', text)
    notes = []
    if PATH_RE.search(text):
        notes.append('style: bare file path; link it as [label](/absolute/path) or use a code span')
    if UUID_RE.search(text):
        notes.append('style: bare session id; link it to its Sessioneer URL')
    if TASK_RE.search(text):
        notes.append('style: bare Dibs id; link it or use a descriptive title')
    if re.search(r'!(\s|$)', text):
        notes.append('style: exclamation mark')
    for word in sorted({m.group(0).lower() for m in FILLER_RE.finditer(text)}):
        notes.append(f"style: filler word '{word}'")
    return notes


def check_bypass(lines, asked_question):
    first = next((t.strip() for t, f in lines if t.strip()), '')
    if not first.startswith('Format: plain'):
        return None, None
    m = BYPASS_RE.match(first)
    reason = m.group(1) if m else ''
    why = []
    if not m:
        why.append('Format: plain needs a reason in parentheses')
    body = prose(lines)
    if sum(1 for t, f in lines if not f and t.strip() and not SIDE_RE.match(t.strip())) > BYPASS_MAX_LINES:
        why.append(f'Format: plain allows at most {BYPASS_MAX_LINES} lines')
    if any(re.match(r'^## (Decisions for Andres|Blocked by)\s*$', t) for t, f in lines if not f):
        why.append('Format: plain cannot carry a decision or blocker section')
    status = body[-1] if body and STATUS_RE.match(body[-1]) else None
    if status is None:
        why.append('Format: plain still needs the status phrase as its last line')
    elif status.startswith('Waiting on Andres:'):
        why.append('Format: plain cannot wait on Andres')
    if any(QUESTION_RE.search(t) for t in body[1:-1 if status else None]):
        why.append('Format: plain cannot contain a question')
    return {'accepted': not why, 'reason': reason}, (why, status)


def check_sections(lines, asked_question):
    problems = []
    heads = [(HEADING_RE.match(t).group(1), i) for i, (t, f) in enumerate(lines) if not f and HEADING_RE.match(t)]
    names = [n for n, _ in heads]
    if not heads or any(t.strip() for t, _ in lines[:heads[0][1]]):
        problems.append('content before the first heading; the reply must start with ## Result')
    if 'Result' not in names:
        problems.append('missing ## Result')
    elif names[0] != 'Result':
        problems.append('## Result must be the first heading')
    for n in dict.fromkeys(names):
        if n not in KNOWN:
            problems.append(f'unknown heading ## {n} (allowed: Result, {", ".join(OPTIONAL)}, Status)')
        if names.count(n) > 1:
            problems.append(f'duplicate heading ## {n}')
    seen = [OPTIONAL.index(n) for n in names if n in OPTIONAL]
    if seen != sorted(seen):
        problems.append('optional sections out of order (Unverified, Blocked by, Decisions for Andres, Waiting on, Links)')
    status = None
    for k, (n, i) in enumerate(heads):
        end = heads[k + 1][1] if k + 1 < len(heads) else len(lines)
        body = lines[i + 1:end]
        if n == 'Status':
            cand = prose(body)
            if len(cand) == 1 and STATUS_RE.match(cand[0]):
                status = cand[0]
            else:
                problems.append('## Status must hold exactly one status phrase and nothing else')
            if k + 1 < len(heads):
                problems.append('## Status must be the last section')
        elif n in KNOWN and not any(t.strip() for t, _ in body):
            problems.append(f'## {n} is empty; leave it out')
    if 'Status' not in names:
        problems.append('missing ## Status')
    if 'Decisions for Andres' in names and not asked_question:
        problems.append('## Decisions for Andres needs an AskUserQuestion call this turn')
    return problems, status, set(names) == {'Result', 'Status'} and not problems


def analyse(data):
    empty = {'problems': [], 'notes': [], 'status': None, 'bypass': None, 'light': False}
    message = data.get('message') if isinstance(data, dict) else None
    if not isinstance(message, str) or not message.strip():
        return empty
    lines = scan(message)
    asked = bool(data.get('asked_question'))
    bypass, verdict = check_bypass(lines, asked)
    if bypass is not None:
        problems = ['Rule 1226: ' + w for w in verdict[0]]
        status, light = (verdict[1] if bypass['accepted'] else None), False
    else:
        problems, status, light = check_sections(lines, asked)
        problems = ['Rule 1226: ' + p for p in problems]
    mode = data.get('mode') or 'log'
    if not data.get('tracked') or mode == 'off':
        return {**empty, 'status': status, 'bypass': bypass, 'light': light}
    notes = style_notes(lines)
    if mode == 'log':
        notes = [f'would block: {p}' for p in problems] + notes
        problems = []
    return {'problems': problems, 'notes': notes, 'status': status, 'bypass': bypass, 'light': light}


def main():
    try:
        data = json.loads(sys.stdin.read())
        result = analyse(data)
    except Exception:
        result = {'problems': [], 'notes': [], 'status': None, 'bypass': None, 'light': False}
    print(json.dumps(result))


if __name__ == '__main__':
    main()
