"""Tasks 4.2 and 4.3: plan one pipeline against its own Terraform state.

Mirrors the deployment worker (platform: deployment_execution.TerraformExecution
and terraform_manager.write_runtime_tfvars): the platform's Terraform root is
copied to a scratch folder, sibling folders are linked, a GCS backend points at
the pipeline's state, and the worker's execution overrides are applied to the
committed values. Differences: the plan never takes the state lock
(-lock=false, the CI identity is read-only) and secret variables are empty.
A pipeline with no state yet (its first deploy) is planned against an empty
local state, because `terraform init` would otherwise create the remote state
object, which the read-only identity cannot do.

A destroy is planned the way the control plane destroys (platform:
pipeline_destruction_cloud): Pub/Sub transport and the IAM kept with it are
retained, only the remaining resources are targeted, and a state holding any
other resource type is reported, because the control plane stops for review.

Writes to --out: plan.json (terraform show -json), summary.md, result.json
(counts, delete/replace addresses, plan hash, retained addresses).
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# Same values the worker forces in an isolated execution.
EXECUTION_OVERRIDES = {
    'deploy_control_plane': False,
    'create_shared_network_resources': False,
    'manage_shared_target_iam': False,
    'grant_orchestrator_act_as_on_function_sas': False,
}
PATH_VALUES = ('source_zip_path', 'streaming_dataflow_flex_template_gcs_path')
GCS_BACKEND = 'terraform {\n  backend "gcs" {}\n}\n'
# Same exclusions as the worker; the provider lock file is kept so CI resolves the same providers.
IGNORED = shutil.ignore_patterns('.terraform', '*.tfstate*', '*.tfvars*', '*.tfplan', 'crash.log')
# Same sets as the platform's destroy (pipeline_destruction_cloud.DESTROYABLE_TYPES / RETAINED_TRANSPORT_TYPES).
DESTROYABLE_TYPES = frozenset({'google_cloud_scheduler_job', 'google_dataflow_flex_template_job', 'google_pubsub_topic',
                               'google_pubsub_subscription', 'google_pubsub_topic_iam_member',
                               'google_pubsub_subscription_iam_member'})
RETAINED_TRANSPORT_TYPES = frozenset({'google_pubsub_subscription', 'google_pubsub_topic'})


def read_values(repo, project, pipeline, mode, base_sha, prefix='envs'):
    """Committed values and deployment summary; destroy plans use the base commit's copy."""
    folder = f'{prefix}/{project}/pipelines/{pipeline}'

    def load(name):
        if mode == 'plan':
            path = Path(repo) / folder / name
            return json.loads(path.read_text()) if path.exists() else None
        shown = subprocess.run(['git', 'show', f'{base_sha}:{folder}/{name}'], cwd=repo, capture_output=True, text=True)
        return json.loads(shown.stdout) if shown.returncode == 0 else None

    values, deployment = load('terraform.tfvars.json'), load('deployment.json')
    if values is None:
        raise SystemExit(f'{folder}/terraform.tfvars.json is missing; nothing to plan.')
    state = (deployment or {}).get('terraform_state') or {}
    if not state.get('bucket') or not state.get('prefix') or '..' in state['prefix'].split('/'):
        raise SystemExit(f'{folder}/deployment.json has no terraform_state; resubmit the change from the control plane.')
    if values.get('project_id') != project or str(values.get('pipeline_id')) != pipeline:
        raise SystemExit(f'{folder}/terraform.tfvars.json belongs to a different project or pipeline.')
    return values, state


def worker_values(values, terraform_root):
    merged = dict(values, **EXECUTION_OVERRIDES)
    for key in PATH_VALUES:
        value = merged.get(key)
        if isinstance(value, str) and value and not value.startswith(('gs://', '/')):
            merged[key] = str((Path(terraform_root) / value).resolve())
    return merged


def state_exists(bucket, prefix):
    """True when the pipeline's default.tfstate exists; a read-only object lookup."""
    token = subprocess.run(['gcloud', 'auth', 'print-access-token'], capture_output=True, text=True)
    if token.returncode or not token.stdout.strip():
        raise SystemExit('Could not get a Google access token to look up the pipeline state: ' + token.stderr[-1000:])
    name = urllib.parse.quote(f"{prefix.rstrip('/')}/default.tfstate", safe='')
    request = urllib.request.Request(
        f'https://storage.googleapis.com/storage/v1/b/{urllib.parse.quote(bucket, safe="")}/o/{name}?fields=name',
        headers={'Authorization': 'Bearer ' + token.stdout.strip()})
    try:
        with urllib.request.urlopen(request, timeout=30):
            return True
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        raise SystemExit(f'Looking up gs://{bucket}/{prefix}/default.tfstate failed: HTTP {error.code}')


def prepare_workdir(platform_dir, scratch, remote_state=True):
    """Copy the Terraform root, link its siblings, add the GCS backend when the state exists."""
    platform_dir, scratch = Path(platform_dir), Path(scratch)
    work = scratch / 'terraform'
    shutil.copytree(platform_dir / 'terraform', work, ignore=IGNORED)
    for sibling in platform_dir.iterdir():
        if sibling.is_dir() and sibling.name not in ('terraform', '.git'):
            (scratch / sibling.name).symlink_to(sibling.resolve(), target_is_directory=True)
    if remote_state:
        (work / 'deployment_backend.tf').write_text(GCS_BACKEND)
    return work


def destroy_targets(plan):
    """Split a full destroy plan as the control plane does: (removed, retained, unreviewed) addresses."""
    deletes = [change for change in plan.get('resource_changes', [])
               if change.get('mode') != 'data' and change['change']['actions'] == ['delete']]
    unreviewed = sorted(change['address'] for change in deletes if change['type'] not in DESTROYABLE_TYPES)
    retained = sorted(change['address'] for change in deletes if change['type'] in RETAINED_TRANSPORT_TYPES)
    removed = []
    for change in deletes:
        if change['type'] not in DESTROYABLE_TYPES or change['type'] in RETAINED_TRANSPORT_TYPES:
            continue
        if retained and change['type'].endswith('_iam_member'):
            retained.append(change['address'])
        else:
            removed.append(change['address'])
    # The control plane removes nothing while any resource needs ownership review.
    return ([] if unreviewed else sorted(removed)), sorted(retained), unreviewed


def summarize(plan):
    counts, deletes, replaces = {'create': 0, 'update': 0, 'delete': 0, 'replace': 0}, [], []
    normalized = []
    for change in plan.get('resource_changes', []):
        actions = change['change']['actions']
        if change.get('mode') == 'data' or actions in (['no-op'], ['read']):
            continue
        normalized.append({'address': change['address'], 'actions': actions, 'after': change['change'].get('after')})
        if 'delete' in actions and 'create' in actions:
            counts['replace'] += 1
            replaces.append(change['address'])
        elif actions == ['delete']:
            counts['delete'] += 1
            deletes.append(change['address'])
        elif actions == ['create']:
            counts['create'] += 1
        elif actions == ['update']:
            counts['update'] += 1
    digest = hashlib.sha256(json.dumps(sorted(normalized, key=lambda item: item['address']), sort_keys=True,
                                       separators=(',', ':')).encode()).hexdigest()
    return {'counts': counts, 'deletes': sorted(deletes), 'replaces': sorted(replaces), 'plan_sha256': digest}


def summary_markdown(project, pipeline, mode, result):
    counts = result['counts']
    lines = [f"### `{project}` / `{pipeline}` ({mode})", '',
             f"{counts['create']} to create, {counts['update']} to update, {counts['replace']} to replace, {counts['delete']} to destroy.",
             f"Plan hash: `{result['plan_sha256']}`"]
    if result.get('new_state'):
        lines += ['', 'No Terraform state exists for this pipeline yet; planned against an empty state.']
    for title, items in (('Replaced', result['replaces']), ('Destroyed', result['deletes']),
                         ('Retained (Pub/Sub transport is kept so unread messages are not lost)', result.get('retained'))):
        if items:
            lines += ['', f'{title}:'] + [f'- `{address}`' for address in items]
    if result.get('unreviewed'):
        lines += ['', 'The control plane will not destroy this pipeline: its state holds resources that need ownership review:']
        lines += [f'- `{address}`' for address in result['unreviewed']]
    return '\n'.join(lines) + '\n'


def run(args, cwd, env):
    completed = subprocess.run(['terraform', *args], cwd=cwd, env=env, capture_output=True, text=True)
    if completed.returncode:
        sys.stderr.write(completed.stdout[-4000:] + completed.stderr[-4000:])
        raise SystemExit(f'terraform {args[0]} failed')
    return completed.stdout


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--repo', default='.')
    parser.add_argument('--platform', required=True, help='Platform repository checkout at the released commit')
    parser.add_argument('--project', required=True)
    parser.add_argument('--pipeline', required=True)
    parser.add_argument('--mode', choices=('plan', 'destroy'), required=True)
    parser.add_argument('--base-sha', required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args(argv)
    values, state = read_values(args.repo, args.project, args.pipeline, args.mode, args.base_sha,
                                os.getenv('PATH_PREFIX', 'envs').strip('/'))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    remote_state = state_exists(state['bucket'], state['prefix'])
    with tempfile.TemporaryDirectory(prefix='pipeline-plan-') as scratch:
        work = prepare_workdir(args.platform, scratch, remote_state)
        var_file = work / 'pipeline.tfvars.json'
        var_file.write_text(json.dumps(worker_values(values, Path(args.platform) / 'terraform'), indent=2, sort_keys=True))
        env = {key: value for key, value in os.environ.items() if not key.startswith('TF_CLI_ARGS') and key not in ('TF_WORKSPACE', 'TF_DATA_DIR')}
        env.update(TF_IN_AUTOMATION='1', TF_WORKSPACE='default', TF_DATA_DIR=str(Path(scratch) / 'tfdata'))
        backend = (['-backend-config=bucket=' + state['bucket'], '-backend-config=prefix=' + state['prefix']]
                   if remote_state else [])
        run(['init', '-input=false', '-no-color', *backend], work, env)
        run(['validate', '-no-color'], work, env)
        plan_args = ['plan', '-input=false', '-no-color', '-lock=false', '-var-file=' + str(var_file), '-out=ci.tfplan']
        retained, unreviewed = [], []
        if args.mode == 'destroy':
            run([*plan_args, '-destroy'], work, env)
            removed, retained, unreviewed = destroy_targets(json.loads(run(['show', '-json', 'ci.tfplan'], work, env)))
            plan = {'resource_changes': []}
            if removed:
                run([*plan_args, '-destroy', *[f'-target={address}' for address in removed]], work, env)
                plan = json.loads(run(['show', '-json', 'ci.tfplan'], work, env))
                touched = {change['address'] for change in plan.get('resource_changes', [])
                           if change.get('mode') != 'data' and change['change']['actions'] not in (['no-op'], ['read'])}
                if touched - set(removed):
                    raise SystemExit('The destroy plan touches retained resources: ' + ', '.join(sorted(touched - set(removed))))
        else:
            run(plan_args, work, env)
            plan = json.loads(run(['show', '-json', 'ci.tfplan'], work, env))
    (out / 'plan.json').write_text(json.dumps(plan))
    result = dict(summarize(plan), project=args.project, pipeline=args.pipeline, mode=args.mode,
                  new_state=not remote_state, retained=retained, unreviewed=unreviewed)
    (out / 'result.json').write_text(json.dumps(result, indent=2))
    (out / 'summary.md').write_text(summary_markdown(args.project, args.pipeline, args.mode, result))
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    sys.exit(main())
