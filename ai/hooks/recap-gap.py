#!/usr/bin/env python3
"""UserPromptSubmit hook: after a long idle gap, asks the agent to open its reply with a 3-line recap.

State is one timestamp per session in RECAP_GAP_STATE_DIR (default ~/.local/state/recap-gap/).
The gap threshold is RECAP_GAP_MIN (env), else RECAP_GAP_MIN in session-flow/thresholds.conf, else 120 minutes.
RECAP_GAP_NOW (epoch seconds) replaces the clock for tests. Prompts starting (after whitespace) with `/`, `<` or
`[sessioneer peer:` neither count nor trigger. State writes are atomic; an empty state file acts as missing.
Always exits 0.
"""
import hashlib
import json
import os
import re
import sys
import tempfile
import time

DEFAULT_MIN = 120
SKIP_PREFIXES = ('[sessioneer peer:', '/', '<')
CONTEXT = ('The user returned after a long idle gap. Start your reply with a 3-line recap: '
           'goal, where we stopped, what is pending. Then answer the prompt.')
CONF = os.path.join(os.path.dirname(os.path.realpath(__file__)), '..', 'skills', 'session-flow', 'thresholds.conf')


def positive_int(value):
    try:
        number = int(str(value).strip())
    except ValueError:
        return None
    return number if number > 0 else None


def threshold_minutes():
    minutes = positive_int(os.environ.get('RECAP_GAP_MIN', ''))
    if minutes:
        return minutes
    try:
        with open(CONF, encoding='utf-8') as handle:
            match = re.search(r'^\s*RECAP_GAP_MIN=(\d+)', handle.read(), re.M)
        minutes = positive_int(match.group(1)) if match else None
    except OSError:
        minutes = None
    return minutes or DEFAULT_MIN


def now():
    try:
        return int(float(os.environ['RECAP_GAP_NOW']))
    except (KeyError, ValueError):
        return int(time.time())


def state_path(session):
    base = os.environ.get('RECAP_GAP_STATE_DIR') or os.path.join(os.path.expanduser('~'), '.local', 'state', 'recap-gap')
    return base, os.path.join(base, hashlib.sha1(session.encode('utf-8', 'replace')).hexdigest())


def read_last(path):
    try:
        with open(path, encoding='utf-8') as handle:
            return int(handle.read().strip())
    except (OSError, ValueError):
        return None


def write_last(base, path, stamp):
    temp = None
    try:
        os.makedirs(base, exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=base, prefix='.tmp-')
        with os.fdopen(handle, 'w', encoding='utf-8') as out:
            out.write(str(stamp))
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


def main():
    try:
        data = json.loads(sys.stdin.read())
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    session, prompt = data.get('session_id'), data.get('prompt')
    if not isinstance(session, str) or not session or not isinstance(prompt, str):
        return
    if prompt.lstrip().startswith(SKIP_PREFIXES):
        return
    base, path = state_path(session)
    current = now()
    last = read_last(path)
    write_last(base, path, current)
    if last is None or current - last < threshold_minutes() * 60:
        return
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': CONTEXT}}))


if __name__ == '__main__':
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
