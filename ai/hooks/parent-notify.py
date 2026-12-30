#!/usr/bin/env python3
"""Stop / PermissionRequest hook: tells Sessioneer a child session ended its turn or is blocked.

Runs `sessioneer --child-report KIND --detail DETAIL`; the host forwards it to the parent session.
Never prints a decision and always exits 0.
"""
import json
import os
import re
import subprocess
import sys

STATUS = re.compile(r'Safe to archive this session\.|Continue in this session:|Continue in a different session:|Waiting on (Andres( to (run|review|decide))?|other work):|All planned work is done\.')


def clean(text):
    return text.replace('\r', ' ').replace('\n', ' ')[:300]


def status_line(message):
    if not isinstance(message, str):
        return ''
    lines = [line for line in message.splitlines() if line.strip()][-3:]
    for line in reversed(lines):
        if STATUS.search(line):
            return line.strip()
    return ''


def permission_detail(data):
    tool = data.get('tool_name')
    tool = tool if isinstance(tool, str) else ''
    tool_input = data.get('tool_input')
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    if tool == 'AskUserQuestion':
        questions = tool_input.get('questions')
        first = questions[0] if isinstance(questions, list) and questions else None
        question = first.get('question') if isinstance(first, dict) else None
        return question if isinstance(question, str) else tool
    command = tool_input.get('command')
    if isinstance(command, str) and command:
        return f'{tool} {command[:200]}'
    path = tool_input.get('file_path')
    if isinstance(path, str) and path:
        return f'{tool} {path}'
    return tool


def main():
    if not os.environ.get('SESSIONEER_SELF'):
        return
    try:
        data = json.loads(sys.stdin.read())
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    event = data.get('hook_event_name')
    if event == 'Stop':
        kind, detail = 'turn_end', status_line(data.get('last_assistant_message'))
    elif event == 'PermissionRequest':
        kind, detail = 'blocked', permission_detail(data)
    else:
        return
    cli = os.environ.get('SESSIONEER_BIN') or 'sessioneer'
    try:
        subprocess.run([cli, '--child-report', kind, '--detail', clean(detail)], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


if __name__ == '__main__':
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
