"""Task 4.3: post one plan summary comment per pull request, updated on each run.

Reads every <dir>/summary.md and <dir>/policy.md under --reports (one folder
per planned pipeline) and replaces the previous comment carrying MARKER.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

from managed_paths import record_only

MARKER = '<!-- deployment-review-plan -->'
RECORD_ONLY_NOTE = (
    'This pull request records a revert the control plane has already applied. '
    'Merging it changes no infrastructure: it brings the repository back in line with what is running '
    'and unlocks the pipeline. No Terraform plan is run; the revert report is in the pull request description.\n'
)


def body(reports, sha, branch=None):
    if record_only(branch):
        return f'{MARKER}\n## Revert record for `{sha[:12]}`\n\n{RECORD_ONLY_NOTE}'
    sections = []
    for folder in sorted(path for path in Path(reports).iterdir() if path.is_dir()) if Path(reports).exists() else []:
        parts = [(folder / name).read_text() for name in ('summary.md', 'policy.md') if (folder / name).exists()]
        sections.append('\n'.join(parts) if parts else f'### `{folder.name}`\n\nPlan did not finish; see the workflow log.\n')
    if not sections:
        sections = ['No pipeline Terraform changes in this pull request.\n']
    return (f'{MARKER}\n## Terraform plan for `{sha[:12]}`\n\n' + '\n'.join(sections) +
            '\nThe control plane applies only the merged files after platform-team approval of the final commit.\n')


def gh(*args, payload=None):
    return subprocess.run(['gh', 'api', *args] + (['--input', '-'] if payload is not None else []),
                          input=json.dumps(payload) if payload is not None else None,
                          check=True, capture_output=True, text=True).stdout


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--repo', required=True)
    parser.add_argument('--pr', required=True, type=int)
    parser.add_argument('--sha', required=True)
    parser.add_argument('--reports', required=True)
    parser.add_argument('--branch', default='', help='Head branch of the pull request')
    args = parser.parse_args(argv)
    text = body(args.reports, args.sha, args.branch)
    existing = gh('--paginate', f'repos/{args.repo}/issues/{args.pr}/comments', '--jq', f'.[] | select(.body | startswith("{MARKER}")) | .id')
    ids = [line for line in existing.split() if line]
    if ids:
        gh('-X', 'PATCH', f'repos/{args.repo}/issues/comments/{ids[-1]}', payload={'body': text})
    else:
        gh('-X', 'POST', f'repos/{args.repo}/issues/{args.pr}/comments', payload={'body': text})
    return 0


if __name__ == '__main__':
    sys.exit(main())
