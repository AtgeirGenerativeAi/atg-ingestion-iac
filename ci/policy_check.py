"""Task 4.5: policy checks on a pipeline plan.

Fails the check when a created or updated resource uses a region or machine
type outside policy.json, gives Dataflow more workers than the policy maximum,
exposes a public IP, grants an owner/editor/admin role or a public member, or
when a Pub/Sub subscription would be deleted or replaced without the
replacement label (unacknowledged messages would be lost).
"""
import argparse
import json
import re
import sys
from pathlib import Path

REGION = re.compile(r'^[a-z]+-[a-z]+\d+$')


def _walk(value, path=()):
    """Yield (key path, scalar) for every leaf of a resource's planned values."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _walk(item, path + (key,))
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item, path)
    else:
        yield path, value


def _forbidden_role(role, policy):
    if role in policy.get('allowed_admin_roles', []):
        return False
    return role in policy['forbidden_roles'] or any(role.endswith(suffix) for suffix in policy['forbidden_role_suffixes'])


def check(plan, policy, labels=()):
    violations = []
    for change in plan.get('resource_changes', []):
        if change.get('mode') == 'data':
            continue
        address, kind, actions = change['address'], change['type'], change['change']['actions']
        after = change['change'].get('after') or {}
        if kind == 'google_pubsub_subscription' and 'delete' in actions and policy['subscription_replacement_label'] not in labels:
            violations.append(f"`{address}` would be {'replaced' if 'create' in actions else 'deleted'}; unacknowledged messages "
                              f"would be lost. Add the `{policy['subscription_replacement_label']}` label after confirming the backlog is empty.")
        if 'create' not in actions and 'update' not in actions:
            continue
        for path, value in _walk(after):
            key = path[-1] if path else ''
            if key in ('region', 'location') and isinstance(value, str) and REGION.match(value) and value not in policy['allowed_regions']:
                violations.append(f'`{address}` uses region `{value}`, which is not allowed.')
            if key in ('machine_type', 'worker_machine_type') and isinstance(value, str) and value.rsplit('/', 1)[-1] not in policy['allowed_machine_types']:
                violations.append(f'`{address}` uses machine type `{value}`, which is not allowed.')
            if key in ('max_workers', 'max_num_workers') and isinstance(value, (int, float)) and value > policy['max_dataflow_workers']:
                violations.append(f"`{address}` allows {int(value)} Dataflow workers; the maximum is {policy['max_dataflow_workers']}.")
            if key == 'ip_configuration' and value == 'WORKER_IP_PUBLIC':
                violations.append(f'`{address}` gives Dataflow workers public IPs.')
            if key == 'ipv4_enabled' and value is True:
                violations.append(f'`{address}` enables a public IPv4 address.')
        if any(isinstance(item, dict) and item.get('access_config') for item in after.get('network_interface') or []):
            violations.append(f'`{address}` attaches an external IP to a VM.')
        if kind.endswith(('_iam_member', '_iam_binding')):
            role = after.get('role') or ''
            members = after.get('members') or ([after['member']] if after.get('member') else [])
            if _forbidden_role(role, policy):
                violations.append(f'`{address}` grants `{role}`, which pipelines may not grant.')
            for member in members:
                if member in policy['public_members']:
                    violations.append(f'`{address}` grants `{role}` to `{member}`.')
    return sorted(set(violations))


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--plan', required=True)
    parser.add_argument('--policy', default=str(Path(__file__).with_name('policy.json')))
    parser.add_argument('--labels', default='[]', help='JSON list of pull request labels')
    parser.add_argument('--out', help='Markdown report path')
    args = parser.parse_args(argv)
    violations = check(json.loads(Path(args.plan).read_text()), json.loads(Path(args.policy).read_text()), json.loads(args.labels))
    report = ('Policy: passed.\n' if not violations else 'Policy: **failed**\n\n' + '\n'.join(f'- {item}' for item in violations) + '\n')
    if args.out:
        Path(args.out).write_text(report)
    print(report)
    return 1 if violations else 0


if __name__ == '__main__':
    sys.exit(main())
