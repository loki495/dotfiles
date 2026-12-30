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

STATUS_RE = re.compile(r'^(Safe to archive this session\.|'
                       r'(Continue in this session|Continue in a different session|Waiting on Andres(?: to (?:run|review|decide))?|Waiting on other work): \S.*)$')
OPTIONAL = ['Unverified', 'Blocked by', 'Decisions for Andres', 'Waiting on', 'Links']
KNOWN = {'Result', 'Status', *OPTIONAL}
BYPASS_RE = re.compile(r'^Format: plain \((.+)\)\s*$')
BYPASS_MAX_LINES = 8
SIDE_RE = re.compile(r'^\[(complete|work)\b')
# A sentence that names the runtime and says that is why nothing was asked.
RUNTIME_RE = re.compile(r'\b(headless(?:ly)?|non[- ]?interactive(?:ly)?|unattended)\b', re.I)
ASK = r'(?:ask(?:ing)?|prompt(?:ing)?|question(?:ing)?|confirm(?:ing)?)\b'
NO_ASK_RE = re.compile(r"(?:^|\b(?:I|we)\b[^.!?]{0,40}?)\b(?:can(?:no|['’])t|can not|could(?: not|n['’]t)|(?:was |am )?(?:unable|not able) to|did(?: not|n['’]t))\s(?:[^.!?]{0,30}\s)?" + ASK
                       + r"|\b(?:I|we)\b[^.!?]*\b(?:without|instead of) (?:asking|prompting|confirming)\b"
                       + r"|\b(?:no way|nobody|no one) to (?:answer\b|" + ASK + r")", re.I)
NO_ASK_PROBLEM = ('being headless or non-interactive is not a reason to skip asking: every session Sessioneer launches can ask '
                  'Andres with its question tool and block on the prompt, or hand the question to another session')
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


def no_ask_excuse(lines):
    text = ' '.join(t.strip() for t, f in lines if not f and not t.lstrip().startswith('>'))
    text = re.sub(r'`[^`]*`|"[^"]*"|“[^”]*”', ' ', text)
    return any(RUNTIME_RE.search(s) and NO_ASK_RE.search(s) for s in re.split(r'(?<=[.!?])\s+', text))


def inventory(body):
    problems, plans = [], []
    if body and body[-1] == 'All planned work is done.':
        problems.append('All planned work is done. is retired; use Safe to archive this session. and a Plan line')
    status = body[-1] if body and STATUS_RE.fullmatch(body[-1]) else None
    if not status:
        problems.append('status phrase must be the last line')
    items = body[:-1] if status or (body and body[-1] == 'All planned work is done.') else body
    if items and items[0].startswith('Now:'):
        if not re.fullmatch(r'Now: \S.*', items[0]):
            problems.append('Now: needs nonempty text')
        items = items[1:]
    if not items or not items[0].startswith('This session:'):
        problems.append('missing This session: inventory')
    else:
        value = items[0][len('This session:'):].strip()
        if value != 'nothing left' and (not value or any(not re.fullmatch(r'.*\S.* \(owner: [^()\s](?:[^()]|\([^()]*\))*\)', part.strip()) for part in value.split(';'))):
            problems.append('This session: needs nothing left or semicolon-separated leftovers each ending (owner: name)')
        items = items[1:]
    seen = set()
    for line in items:
        closed = re.fullmatch(r'Plan ([1-9]\d*): closed', line)
        opened = re.fullmatch(r'Plan ([1-9]\d*): (0|[1-9]\d*) open (step|steps):(?: (.*))?', line)
        if closed:
            plan = {'id': int(closed[1]), 'state': 'closed', 'count': 0, 'steps': []}
        elif opened:
            count = int(opened[2]); entries = re.split(r', (?=[1-9]\d* \((?:owner|NEXT): )', opened[4]) if opened[4] else []
            matches = [re.fullmatch(r'([1-9]\d*) \((?:owner|NEXT): \S(?:.*\S)?\)', e) for e in entries]
            steps = [int(m[1]) for m in matches if m]
            if len(steps) != len(entries) or len(steps) != count or len(set(steps)) != len(steps) or opened[3] != ('step' if count == 1 else 'steps'):
                problems.append('invalid Plan step count, ids or owners')
            plan = {'id': int(opened[1]), 'state': 'open', 'count': count, 'steps': steps}
        else:
            problems.append('invalid or misplaced status inventory line: ' + line)
            continue
        if plan['id'] in seen:
            problems.append('duplicate Plan id')
        seen.add(plan['id']); plans.append(plan)
    return problems, status, plans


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
    start = max((i for i, t in enumerate(body) if t.startswith('This session:')), default=len(body) - 1)
    if start > 0 and body[start].startswith('This session:') and body[start - 1].startswith('Now:'):
        start -= 1
    inv, status, plans = inventory(body[start:])
    why.extend(inv)
    if status and status.startswith('Waiting on Andres'):
        why.append('Format: plain cannot wait on Andres')
    if any(QUESTION_RE.search(t) for t in body[1:-1 if status else None]):
        why.append('Format: plain cannot contain a question')
    return {'accepted': not why, 'reason': reason}, (why, status, plans)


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
    plans = []
    for k, (n, i) in enumerate(heads):
        end = heads[k + 1][1] if k + 1 < len(heads) else len(lines)
        body = lines[i + 1:end]
        if n == 'Status':
            cand = prose(body)
            inv, status, plans = inventory(cand)
            problems.extend(inv)
            if k + 1 < len(heads):
                problems.append('## Status must be the last section')
        elif n in KNOWN and not any(t.strip() for t, _ in body):
            problems.append(f'## {n} is empty; leave it out')
    if 'Status' not in names:
        problems.append('missing ## Status')
    if 'Decisions for Andres' in names and not asked_question:
        problems.append('## Decisions for Andres needs an AskUserQuestion call this turn')
    return problems, status, set(names) == {'Result', 'Status'} and not problems, plans


def analyse(data):
    empty = {'problems': [], 'notes': [], 'status': None, 'bypass': None, 'light': False, 'plans': []}
    message = data.get('message') if isinstance(data, dict) else None
    if not isinstance(message, str) or not message.strip():
        return empty
    lines = scan(message)
    asked = bool(data.get('asked_question'))
    bypass, verdict = check_bypass(lines, asked)
    if bypass is not None:
        problems = ['Rule 1226: ' + w for w in verdict[0]]
        status, light, plans = verdict[1], False, verdict[2]
    else:
        problems, status, light, plans = check_sections(lines, asked)
        problems = ['Rule 1226: ' + p for p in problems]
    if not asked and no_ask_excuse(lines):
        problems.append('Rule 930: ' + NO_ASK_PROBLEM)
    mode = data.get('mode') or 'log'
    if not data.get('tracked') or mode == 'off':
        return {**empty, 'status': status, 'bypass': bypass, 'light': light, 'plans': plans}
    notes = style_notes(lines)
    if mode == 'log':
        notes = [f'would block: {p}' for p in problems] + notes
        problems = []
    return {'problems': problems, 'notes': notes, 'status': status, 'bypass': bypass, 'light': light, 'plans': plans}


def main():
    try:
        data = json.loads(sys.stdin.read())
        result = analyse(data)
    except Exception:
        result = {'problems': [], 'notes': [], 'status': None, 'bypass': None, 'light': False, 'plans': []}
    print(json.dumps(result))


if __name__ == '__main__':
    main()
