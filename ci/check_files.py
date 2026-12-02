"""Tasks 4.4 and 4.7 (values part): check the committed files themselves.

- JSON files parse, and their folder matches the project and pipeline inside.
- Values never contain secret values: keys that are Terraform `sensitive`
  variables in the platform's variables.tf, or look like secrets, are refused
  (Secret Manager references ending in _secret_id or _secret_ref are allowed).
- scaling.json holds a positive whole ceiling within the policy maximum.
- DAG files pass the platform generator's own validation
  (generate_dags._validate_generated_dag_source), the same check the
  generator runs before upload.

DAG files are not regenerated: rendering depends on live control-plane data
and render time, so the reviewed files are what the control plane uploads.
"""
import argparse
import json
import re
import sys
from pathlib import Path

from managed_paths import parse

SECRET_NAME = re.compile(r'password|secret|token|private_key|signing_key', re.IGNORECASE)
REFERENCE = ('_secret_id', '_secret_ref')


def sensitive_variables(platform):
    text = (Path(platform) / 'terraform' / 'variables.tf').read_text()
    blocks = re.findall(r'variable\s+"([^"]+)"\s*\{(.*?)\n\}', text, re.DOTALL)
    return {name for name, body in blocks if re.search(r'sensitive\s*=\s*true', body)}


def secret_keys(value, sensitive, path=''):
    found = []
    if isinstance(value, dict):
        for key, item in value.items():
            where = f'{path}.{key}' if path else key
            if key in sensitive or (SECRET_NAME.search(key) and not key.endswith(REFERENCE)):
                found.append(where)
            found += secret_keys(item, sensitive, where)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found += secret_keys(item, sensitive, f'{path}[{index}]')
    return found


def dag_validator(platform):
    sys.path.insert(0, str(Path(platform) / 'batch' / 'dag_generator'))
    from generate_dags import _validate_generated_dag_source  # noqa: E402 - path set above
    return _validate_generated_dag_source


def check_file(path, content, *, sensitive, policy, validate_dag, platform_ref=None):
    item = parse(path)
    if item is None:
        return []
    problems = []
    if item.kind == 'dag':
        try:
            validate_dag(content)
        except Exception as exc:  # The validator raises ValueError; anything else is also a failure.
            problems.append(f'`{path}`: {exc}')
        return problems
    try:
        data = json.loads(content)
    except ValueError as exc:
        return [f'`{path}` is not valid JSON: {exc}']
    for key in secret_keys(data, sensitive):
        problems.append(f'`{path}` contains the secret-looking key `{key}`; commit a Secret Manager reference instead.')
    if item.kind == 'pipeline' and item.file == 'terraform.tfvars.json':
        if data.get('project_id') != item.project or str(data.get('pipeline_id')) != item.pipeline:
            problems.append(f'`{path}` names a different project or pipeline than its folder.')
    if item.kind == 'pipeline' and item.file == 'deployment.json' and data.get('platform_ref') and data['platform_ref'] != platform_ref:
        problems.append(f"`{path}` was rendered by platform commit `{data['platform_ref']}`, but CI is using `{platform_ref}`.")
    if item.kind == 'pipeline' and item.file == 'scaling.json':
        ceiling = data.get('dataflow_max_workers_ceiling')
        if not isinstance(ceiling, int) or isinstance(ceiling, bool) or ceiling < 1:
            problems.append(f'`{path}`: dataflow_max_workers_ceiling must be a positive whole number.')
        elif ceiling > policy['max_dataflow_workers']:
            problems.append(f"`{path}`: ceiling {ceiling} is above the policy maximum of {policy['max_dataflow_workers']}.")
        if str(data.get('pipeline_id')) != item.pipeline:
            problems.append(f'`{path}` names a different pipeline than its folder.')
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--repo', default='.')
    parser.add_argument('--platform', required=True)
    parser.add_argument('--files', required=True, help='JSON list of changed paths present at head')
    parser.add_argument('--policy', default=str(Path(__file__).with_name('policy.json')))
    parser.add_argument('--platform-ref', help='Platform commit CI checked out')
    args = parser.parse_args(argv)
    paths = json.loads(args.files)
    sensitive, policy = sensitive_variables(args.platform), json.loads(Path(args.policy).read_text())
    validate_dag = dag_validator(args.platform) if any(path.endswith('.py') for path in paths) else None
    problems = []
    for path in paths:
        file = Path(args.repo) / path
        if file.exists():
            problems += check_file(path, file.read_text(encoding='utf-8'), sensitive=sensitive, policy=policy,
                                   validate_dag=validate_dag, platform_ref=args.platform_ref)
    for item in problems:
        print(f'::error::{item}')
    print('Files: ' + ('passed' if not problems else 'failed'))
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
