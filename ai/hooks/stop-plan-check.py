#!/usr/bin/env python3
"""Compare declared plans with Dibs; unavailable data is advisory."""
import json
import os
import shlex
import subprocess
import sys


def check(data):
    problems, notes, cache = [], [], {}

    def fetch(id):
        if id in cache:
            return cache[id]
        try:
            cmd = shlex.split(os.environ.get('DIBS_SHOW_CMD') or 'docker exec -u www-data dibs-app php artisan todo:agent:show')
            result = subprocess.run(cmd + [str(id)], capture_output=True, text=True, timeout=8, check=True)
            item = json.loads(result.stdout)
            integer = lambda v: type(v) is int and v > 0
            if (not isinstance(item, dict) or item.get('withheld') is True or item.get('id') != id or item.get('state') not in ('OPEN', 'CLOSED')
                or not isinstance(item.get('labels'), list) or not all(isinstance(x, str) for x in item['labels'])
                or 'parentId' not in item or (item['parentId'] is not None and not integer(item['parentId']))
                or 'parent' not in item or (item['parent'] is not None and (not isinstance(item['parent'], dict) or not integer(item['parent'].get('id'))))
                or not isinstance(item.get('children'), list)
                or any(not isinstance(c, dict) or not integer(c.get('id')) or c.get('state') not in ('OPEN', 'CLOSED') for c in item['children'])
                or len({c['id'] for c in item['children']}) != len(item['children'])
                or (item['parentId'] is None) != (item['parent'] is None)
                or (item['parent'] is not None and item['parent']['id'] != item['parentId'])):
                raise ValueError('malformed record')
            cache[id] = item
        except (OSError, ValueError, TypeError, subprocess.SubprocessError):
            notes.append(f'Dibs plan check unavailable for {id}; data missing or unreadable.')
            cache[id] = None
        return cache[id]

    plans = data.get('plans', [])
    for plan in plans:
        item = fetch(plan['id'])
        if item is None:
            continue
        if item['state'].lower() != plan['state']:
            problems.append(f"Plan {plan['id']} state is {item['state'].lower()} in Dibs.")
        ids = {c['id'] for c in item['children'] if c['state'] == 'OPEN'}
        if plan['count'] != len(ids) or set(plan['steps']) != ids:
            problems.append(f"Plan {plan['id']} has {len(ids)} open steps in Dibs: {', '.join(map(str, sorted(ids))) or 'none'}.")
    task = data.get('task')
    if type(task) is int and task > 0:
        item = fetch(task)
        if item:
            required = []
            if 'plan' in item['labels'] and item['children']:
                required.append(task)
            if item['parentId']:
                parent = fetch(item['parentId'])
                if parent and parent['state'] == 'OPEN' and 'plan' in parent['labels']:
                    required.append(parent['id'])
            for id in required:
                if not any(p['id'] == id for p in plans):
                    problems.append(f'Plan {id} must be listed for the bound task.')
    return {'problems': problems, 'notes': notes}


try:
    print(json.dumps(check(json.load(sys.stdin))))
except Exception:
    print(json.dumps({'problems': [], 'notes': ['Dibs plan check unavailable; input was unreadable.']}))
