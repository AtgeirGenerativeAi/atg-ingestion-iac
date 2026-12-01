"""Task 4.6: block edits to control-plane files during review.

A pull request that touches managed paths must come from a control-plane
branch, contain only managed paths, and consist only of commits authored by
the control plane's GitHub App. Any human commit fails the check, so a
reviewer sees a red check before the control plane rejects the merge (the
control plane independently refuses merged files that differ from what it
submitted).
"""
import argparse
import json
import subprocess
import sys

from managed_paths import BRANCH


def problems(*, managed, unmanaged, branch, commits, bots):
    if not managed:
        return []
    found = []
    if not BRANCH.match(branch or ''):
        found.append(f'Branch `{branch}` was not created by the control plane.')
    if unmanaged:
        found.append('Control-plane pull requests may not change other files: ' + ', '.join(f'`{path}`' for path in unmanaged))
    for commit in commits:
        login = ((commit.get('author') or {}).get('login') or '').lower()
        if login not in bots:
            name = ((commit.get('commit') or {}).get('author') or {}).get('name') or 'unknown'
            found.append(f"Commit `{commit['sha'][:12]}` by `{login or name}` was not made by the control plane.")
    return found


def pull_commits(repo, number):
    """All commits of the pull request, one JSON object per line from gh."""
    output = subprocess.run(['gh', 'api', '--paginate', f'repos/{repo}/pulls/{number}/commits', '--jq', '.[] | @json'],
                            check=True, capture_output=True, text=True).stdout
    return [json.loads(line) for line in output.splitlines() if line.strip()]


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--repo', required=True)
    parser.add_argument('--pr', required=True, type=int)
    parser.add_argument('--branch', required=True)
    parser.add_argument('--managed', required=True, choices=('true', 'false'))
    parser.add_argument('--unmanaged', default='[]')
    parser.add_argument('--bots', required=True, help='Comma-separated bot logins, e.g. my-app[bot]')
    args = parser.parse_args(argv)
    managed = args.managed == 'true'
    commits = pull_commits(args.repo, args.pr) if managed else []
    found = problems(managed=managed, unmanaged=json.loads(args.unmanaged), branch=args.branch, commits=commits,
                     bots={login.strip().lower() for login in args.bots.split(',') if login.strip()})
    for item in found:
        print(f'::error::{item}')
    print('Authorship: ' + ('passed' if not found else 'failed'))
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
