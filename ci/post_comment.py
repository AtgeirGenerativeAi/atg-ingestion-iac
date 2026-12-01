"""Task 4.3: post one plan summary comment per pull request, updated on each run.

Reads every <dir>/summary.md and <dir>/policy.md under --reports (one folder
per planned pipeline) and replaces the previous comment carrying MARKER.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

MARKER = '<!-- deployment-review-plan -->'


def body(reports, sha):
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
    args = parser.parse_args(argv)
    text = body(args.reports, args.sha)
    existing = gh('--paginate', f'repos/{args.repo}/issues/{args.pr}/comments', '--jq', f'.[] | select(.body | startswith("{MARKER}")) | .id')
    ids = [line for line in existing.split() if line]
    if ids:
        gh('-X', 'PATCH', f'repos/{args.repo}/issues/comments/{ids[-1]}', payload={'body': text})
    else:
        gh('-X', 'POST', f'repos/{args.repo}/issues/{args.pr}/comments', payload={'body': text})
    return 0


if __name__ == '__main__':
    sys.exit(main())
