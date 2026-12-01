"""Task 4.1: work out what a pull request changes.

Prints GitHub Actions outputs:
  managed    true when the PR touches control-plane paths
  pipelines  JSON matrix of pipelines to plan: {project, pipeline, mode}
             mode "plan" (values present at head) or "destroy" (values removed)
  dags       JSON list of changed DAG files present at head
  unmanaged  JSON list of changed files outside the control-plane layout
  platform_ref         platform commit to plan and validate with
  platform_ref_source  "pull request" (Platform-Ref trailer on the control
                       plane's commit), "PLATFORM_REF variable", or empty

A change to scaling.json alone needs no plan: the ceiling is a control-plane
limit, not a Terraform value.
"""
import argparse
import json
import os
import re
import subprocess
import sys

from managed_paths import parse, under_prefix

COMMIT = re.compile(r'^[0-9a-f]{40}$')
RECORD = '\x1e'


def trailer_ref(base, head):
    """Platform-Ref from the newest commit in the PR that carries one."""
    output = subprocess.run(['git', 'log', f'--format={RECORD}%(trailers:key=Platform-Ref,valueonly,separator=%x2C)',
                             f'{base}..{head}'], check=True, capture_output=True, text=True).stdout
    for record in output.split(RECORD)[1:]:
        value = record.strip().split(',')[0].strip()
        if COMMIT.match(value):
            return value
    return None


def resolve_ref(from_pull_request, fallback):
    if from_pull_request:
        return from_pull_request, 'pull request'
    fallback = (fallback or '').strip()
    if COMMIT.match(fallback):
        return fallback, 'PLATFORM_REF variable'
    return '', ''


def changed(base, head):
    """[(status, path)] with renames split into a delete and an add."""
    output = subprocess.run(['git', 'diff', '--name-status', '--no-renames', f'{base}...{head}'],
                            check=True, capture_output=True, text=True).stdout
    rows = []
    for line in output.splitlines():
        status, path = line.split('\t', 1)
        rows.append((status[0], path))
    return rows


def summarize(rows):
    pipelines, dags, unmanaged, managed = {}, [], [], False
    for status, path in rows:
        item = parse(path)
        if item is None:
            if under_prefix(path):
                managed = True  # An unexpected file under the managed folder still needs bot authorship.
            unmanaged.append(path)
            continue
        managed = True
        if item.kind == 'dag':
            if status != 'D':
                dags.append(path)
        elif item.kind == 'pipeline' and item.file == 'terraform.tfvars.json':
            pipelines[(item.project, item.pipeline)] = 'destroy' if status == 'D' else 'plan'
        elif item.kind == 'pipeline' and item.file == 'deployment.json':
            pipelines.setdefault((item.project, item.pipeline), 'plan' if status != 'D' else 'destroy')
    matrix = [{'project': project, 'pipeline': pipeline, 'mode': mode} for (project, pipeline), mode in sorted(pipelines.items())]
    return {'managed': managed, 'pipelines': matrix, 'dags': sorted(dags), 'unmanaged': sorted(unmanaged)}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--base', required=True)
    parser.add_argument('--head', required=True)
    args = parser.parse_args(argv)
    result = summarize(changed(args.base, args.head))
    result['platform_ref'], result['platform_ref_source'] = resolve_ref(trailer_ref(args.base, args.head),
                                                                        os.getenv('PLATFORM_REF_FALLBACK'))
    for key, value in result.items():
        if isinstance(value, bool):
            value = str(value).lower()
        elif not isinstance(value, str):
            value = json.dumps(value)
        print(f'{key}={value}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
