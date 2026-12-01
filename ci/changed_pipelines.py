"""Task 4.1: work out what a pull request changes.

Prints GitHub Actions outputs:
  managed    true when the PR touches control-plane paths
  pipelines  JSON matrix of pipelines to plan: {project, pipeline, mode}
             mode "plan" (values present at head) or "destroy" (values removed)
  dags       JSON list of changed DAG files present at head
  unmanaged  JSON list of changed files outside the control-plane layout

A change to scaling.json alone needs no plan: the ceiling is a control-plane
limit, not a Terraform value.
"""
import argparse
import json
import subprocess
import sys

from managed_paths import parse, under_prefix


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
    for key, value in result.items():
        print(f'{key}={json.dumps(value) if not isinstance(value, bool) else str(value).lower()}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
