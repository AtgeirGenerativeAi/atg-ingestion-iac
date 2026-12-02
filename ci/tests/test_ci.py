"""Tests for the infra-repository CI scripts. Run: python -m pytest ci/tests -q"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CI))

import changed_pipelines  # noqa: E402
import check_authorship  # noqa: E402
import check_files  # noqa: E402
import managed_paths  # noqa: E402
import plan_pipeline  # noqa: E402
import policy_check  # noqa: E402
import post_comment  # noqa: E402

POLICY = json.loads((CI / 'policy.json').read_text())
PIPELINE = '11111111-2222-3333-4444-555555555555'
BASE = f'envs/project/pipelines/{PIPELINE}'


def test_managed_paths():
    assert managed_paths.parse(f'{BASE}/terraform.tfvars.json').kind == 'pipeline'
    assert managed_paths.parse(f'{BASE}/scaling.json').file == 'scaling.json'
    dag = managed_paths.parse('envs/project/dags/orders_daily_001.py')
    assert (dag.kind, dag.name) == ('dag', 'orders_daily_001')
    destroyed = managed_paths.parse(f'envs/project/destroyed/{PIPELINE}/abc.json')
    assert (destroyed.kind, destroyed.pipeline) == ('destroyed', PIPELINE)
    for path in (f'{BASE}/notes.txt', 'envs/project/dags/sub/x.py', 'ci/policy.json', f'envs/../x/pipelines/{PIPELINE}/deployment.json'):
        assert managed_paths.parse(path) is None
    assert managed_paths.BRANCH.match('deploy/project/p/d') and not managed_paths.BRANCH.match('feature/x')


def test_changed_pipelines_summary():
    result = changed_pipelines.summarize([
        ('M', f'{BASE}/terraform.tfvars.json'), ('M', f'{BASE}/deployment.json'),
        ('D', 'envs/project/pipelines/gone/terraform.tfvars.json'), ('D', 'envs/project/pipelines/gone/deployment.json'),
        ('A', 'envs/project/pipelines/scaled/scaling.json'),
        ('A', 'envs/project/dags/new.py'), ('D', 'envs/project/dags/old.py'),
        ('M', 'README.md'), ('A', 'envs/project/stray.txt')])
    assert result['managed'] is True
    assert result['pipelines'] == [{'project': 'project', 'pipeline': PIPELINE, 'mode': 'plan'},
                                   {'project': 'project', 'pipeline': 'gone', 'mode': 'destroy'}]
    assert result['dags'] == ['envs/project/dags/new.py']
    assert result['unmanaged'] == ['README.md', 'envs/project/stray.txt']
    assert changed_pipelines.summarize([('M', 'README.md')])['managed'] is False


def test_authorship():
    bots = {'ingest-app[bot]'}
    ok = [{'sha': 'a' * 40, 'author': {'login': 'ingest-app[bot]'}}]
    assert check_authorship.problems(managed=True, unmanaged=[], branch='deploy/p/x/d', commits=ok, bots=bots) == []
    human = ok + [{'sha': 'b' * 40, 'author': {'login': 'alice'}, 'commit': {'author': {'name': 'Alice'}}}]
    found = check_authorship.problems(managed=True, unmanaged=['README.md'], branch='feature/x', commits=human, bots=bots)
    assert len(found) == 3 and any('alice' in item for item in found)
    assert check_authorship.problems(managed=False, unmanaged=['README.md'], branch='feature/x', commits=human, bots=bots) == []


def plan_with(*changes):
    return {'resource_changes': [dict(address=address, type=kind, mode='managed', change={'actions': actions, 'after': after})
                                 for address, kind, actions, after in changes]}


def test_policy_violations_and_label():
    plan = plan_with(
        ('google_dataflow_flex_template_job.job', 'google_dataflow_flex_template_job', ['create'],
         {'region': 'europe-west1', 'machine_type': 'n1-highmem-96', 'max_workers': 500, 'ip_configuration': 'WORKER_IP_PUBLIC'}),
        ('google_project_iam_member.owner', 'google_project_iam_member', ['create'], {'role': 'roles/owner', 'member': 'user:x@example.com'}),
        ('google_pubsub_topic_iam_member.public', 'google_pubsub_topic_iam_member', ['create'], {'role': 'roles/pubsub.viewer', 'member': 'allUsers'}),
        ('google_pubsub_subscription.relay', 'google_pubsub_subscription', ['delete', 'create'], {'name': 'relay'}),
        ('google_sql_database_instance.pg', 'google_sql_database_instance', ['update'], {'settings': [{'ip_configuration': [{'ipv4_enabled': True}]}]}),
        ('google_compute_instance.vm', 'google_compute_instance', ['create'], {'zone': 'asia-south1-a', 'network_interface': [{'access_config': [{}]}]}))
    found = policy_check.check(plan, POLICY)
    text = '\n'.join(found)
    for expected in ('europe-west1', 'n1-highmem-96', '500 Dataflow workers', 'public IPs', 'roles/owner', 'allUsers',
                     'would be replaced', 'public IPv4', 'external IP'):
        assert expected in text, expected
    assert not any('would be replaced' in item for item in policy_check.check(plan, POLICY, ['allow-subscription-replacement']))
    fine = plan_with(('google_dataflow_flex_template_job.job', 'google_dataflow_flex_template_job', ['update'],
                      {'region': 'asia-south1', 'machine_type': 'n1-standard-2', 'max_workers': 5}),
                     ('google_pubsub_subscription.relay', 'google_pubsub_subscription', ['no-op'], {}))
    assert policy_check.check(fine, POLICY) == []


def test_file_checks():
    sensitive = {'sql_user_password', 'jwt_secret'}
    def check(path, content, validate=lambda source: None):
        return check_files.check_file(path, content, sensitive=sensitive, policy=POLICY, validate_dag=validate)
    good = json.dumps({'project_id': 'project', 'pipeline_id': PIPELINE, 'sql_user_password_secret_id': 'ref', 'max_workers': 3})
    assert check(f'{BASE}/terraform.tfvars.json', good) == []
    bad = json.dumps({'project_id': 'other', 'pipeline_id': PIPELINE, 'jwt_secret': 'x', 'nested': {'aws_secret_access_key': 'y'}})
    found = '\n'.join(check(f'{BASE}/terraform.tfvars.json', bad))
    assert 'jwt_secret' in found and 'nested.aws_secret_access_key' in found and 'different project' in found
    assert 'not valid JSON' in check(f'{BASE}/deployment.json', '{')[0]
    assert check(f'{BASE}/scaling.json', json.dumps({'dataflow_max_workers_ceiling': 8, 'pipeline_id': PIPELINE})) == []
    assert 'positive whole' in check(f'{BASE}/scaling.json', json.dumps({'dataflow_max_workers_ceiling': True, 'pipeline_id': PIPELINE}))[0]
    assert 'policy maximum' in check(f'{BASE}/scaling.json', json.dumps({'dataflow_max_workers_ceiling': 999, 'pipeline_id': PIPELINE}))[0]
    def reject(source):
        raise ValueError('Generated DAG is not valid Python')
    assert 'not valid Python' in check('envs/project/dags/x.py', 'def (', reject)[0]
    assert check('README.md', 'anything') == []


def platform_root():
    """The platform repository this template lives in, when available."""
    root = Path(__file__).resolve().parents[3]
    return root if (root / 'terraform' / 'variables.tf').exists() and (root / 'batch' / 'dag_generator').exists() else None


@pytest.mark.skipif(platform_root() is None, reason='platform repository not available')
def test_platform_contract():
    sensitive = check_files.sensitive_variables(platform_root())
    assert {'sql_user_password', 'jwt_secret'} <= sensitive
    try:
        validate = check_files.dag_validator(platform_root())
    except ImportError as exc:
        pytest.skip(f'DAG generator dependencies are not installed: {exc}')
    with pytest.raises(ValueError):
        validate('def (')


def git(repo, *args):
    subprocess.run(['git', *args], cwd=repo, check=True, capture_output=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.com', GIT_COMMITTER_NAME='t',
                            GIT_COMMITTER_EMAIL='t@example.com'))
    return subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=repo, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / 'infra'
    folder = root / BASE
    folder.mkdir(parents=True)
    (folder / 'terraform.tfvars.json').write_text(json.dumps({'project_id': 'project', 'pipeline_id': PIPELINE, 'max_workers': 3,
                                                              'source_zip_path': 'build/fn.zip', 'deploy_control_plane': True}))
    (folder / 'deployment.json').write_text(json.dumps({'terraform_state': {'bucket': 'state', 'prefix': f'deployment-pipelines/project/{PIPELINE}'}}))
    git(root, 'init', '-q')
    git(root, 'add', '.')
    return root, git(root, 'commit', '-qm', 'base')


def test_read_values_for_plan_and_destroy(repo):
    root, base = repo
    values, state = plan_pipeline.read_values(root, 'project', PIPELINE, 'plan', base)
    assert values['max_workers'] == 3 and state['bucket'] == 'state'
    for name in ('terraform.tfvars.json', 'deployment.json'):
        (root / BASE / name).unlink()
    values, _ = plan_pipeline.read_values(root, 'project', PIPELINE, 'destroy', base)
    assert values['pipeline_id'] == PIPELINE
    with pytest.raises(SystemExit, match='missing'):
        plan_pipeline.read_values(root, 'project', PIPELINE, 'plan', base)
    (root / BASE / 'terraform.tfvars.json').write_text(json.dumps({'project_id': 'other', 'pipeline_id': PIPELINE}))
    (root / BASE / 'deployment.json').write_text(json.dumps({'terraform_state': {'bucket': 'b', 'prefix': 'p'}}))
    with pytest.raises(SystemExit, match='different project'):
        plan_pipeline.read_values(root, 'project', PIPELINE, 'plan', base)
    (root / BASE / 'deployment.json').write_text(json.dumps({'terraform_state': {'bucket': 'b', 'prefix': '../other'}}))
    with pytest.raises(SystemExit, match='no terraform_state'):
        plan_pipeline.read_values(root, 'project', PIPELINE, 'plan', base)


def test_worker_overrides_match_the_platform(tmp_path):
    merged = plan_pipeline.worker_values({'deploy_control_plane': True, 'source_zip_path': 'build/fn.zip',
                                          'streaming_dataflow_flex_template_gcs_path': 'gs://b/t.json'}, tmp_path)
    assert merged['deploy_control_plane'] is False and merged['manage_shared_target_iam'] is False
    assert merged['source_zip_path'] == str((tmp_path / 'build/fn.zip').resolve())
    assert merged['streaming_dataflow_flex_template_gcs_path'] == 'gs://b/t.json'
    root = platform_root()
    if root:
        manager = (root / 'ui/backend/app/services/terraform_manager.py').read_text()
        for key in plan_pipeline.EXECUTION_OVERRIDES:
            assert key in manager, f'{key} is no longer a worker override'


def test_plan_runs_the_worker_sequence_with_a_fake_terraform(repo, tmp_path, monkeypatch):
    root, base = repo
    platform = tmp_path / 'platform'
    (platform / 'terraform').mkdir(parents=True)
    (platform / 'terraform' / 'main.tf').write_text('# root module\n')
    (platform / 'terraform' / 'local.tfvars').write_text('secret = "x"\n')
    (platform / 'batch').mkdir()
    log = tmp_path / 'terraform.log'
    plan = plan_with(('google_cloud_scheduler_job.trigger', 'google_cloud_scheduler_job', ['delete', 'create'], {}),
                     ('google_pubsub_topic.relay', 'google_pubsub_topic', ['update'], {}),
                     ('data.google_project.p', 'google_project', ['read'], {}))
    (tmp_path / 'plan.json').write_text(json.dumps(plan))
    fake = tmp_path / 'bin' / 'terraform'
    fake.parent.mkdir()
    fake.write_text(f'''#!/usr/bin/env bash
echo "$PWD|$TF_WORKSPACE|$*" >> {log}
[ -f deployment_backend.tf ] || exit 3
[ -e ../batch ] || exit 4
[ -f local.tfvars ] && exit 5
if [ "$1" = show ]; then cat {tmp_path / 'plan.json'}; fi
''')
    fake.chmod(0o755)
    monkeypatch.setenv('PATH', f'{fake.parent}{os.pathsep}{os.environ["PATH"]}')
    monkeypatch.setattr(plan_pipeline, 'state_exists', lambda bucket, prefix: True)
    out = tmp_path / 'out'
    assert plan_pipeline.main(['--repo', str(root), '--platform', str(platform), '--project', 'project', '--pipeline', PIPELINE,
                               '--mode', 'plan', '--base-sha', base, '--out', str(out)]) == 0
    calls = [line.split('|') for line in log.read_text().splitlines()]
    assert [call[2].split()[0] for call in calls] == ['init', 'validate', 'plan', 'show']
    assert all(call[1] == 'default' for call in calls)
    assert f'-backend-config=prefix=deployment-pipelines/project/{PIPELINE}' in calls[0][2]
    assert '-lock=false' in calls[2][2] and '-destroy' not in calls[2][2]
    result = json.loads((out / 'result.json').read_text())
    assert result['counts'] == {'create': 0, 'update': 1, 'delete': 0, 'replace': 1}
    assert result['replaces'] == ['google_cloud_scheduler_job.trigger']
    assert result['plan_sha256'] == plan_pipeline.summarize(plan)['plan_sha256']
    assert 'Replaced' in (out / 'summary.md').read_text()
    assert result['new_state'] is False


def test_first_deploy_plans_against_an_empty_local_state(repo, tmp_path, monkeypatch):
    """A new pipeline has no remote state; init must not try to create it with the read-only identity."""
    root, base = repo
    platform = tmp_path / 'platform'
    (platform / 'terraform').mkdir(parents=True)
    (platform / 'terraform' / 'main.tf').write_text('# root module\n')
    log = tmp_path / 'terraform.log'
    (tmp_path / 'plan.json').write_text(json.dumps(plan_with(('google_pubsub_topic.relay', 'google_pubsub_topic', ['create'], {}))))
    fake = tmp_path / 'bin' / 'terraform'
    fake.parent.mkdir()
    fake.write_text(f'''#!/usr/bin/env bash
echo "$*" >> {log}
[ -f deployment_backend.tf ] && exit 3
if [ "$1" = show ]; then cat {tmp_path / 'plan.json'}; fi
''')
    fake.chmod(0o755)
    monkeypatch.setenv('PATH', f'{fake.parent}{os.pathsep}{os.environ["PATH"]}')
    looked_up = []
    monkeypatch.setattr(plan_pipeline, 'state_exists', lambda bucket, prefix: looked_up.append((bucket, prefix)) or False)
    out = tmp_path / 'out'
    assert plan_pipeline.main(['--repo', str(root), '--platform', str(platform), '--project', 'project', '--pipeline', PIPELINE,
                               '--mode', 'plan', '--base-sha', base, '--out', str(out)]) == 0
    assert looked_up and looked_up[0][1] == f'deployment-pipelines/project/{PIPELINE}'
    calls = log.read_text().splitlines()
    assert calls[0].split()[0] == 'init' and '-backend-config' not in calls[0]
    result = json.loads((out / 'result.json').read_text())
    assert result['new_state'] is True and result['counts']['create'] == 1
    assert 'empty state' in (out / 'summary.md').read_text()


def test_destroy_targets_keep_transport_like_the_control_plane():
    job = ('google_dataflow_flex_template_job.streaming_job[0]', 'google_dataflow_flex_template_job', ['delete'], None)
    sub = ('google_pubsub_subscription.native_source[0]', 'google_pubsub_subscription', ['delete'], None)
    iam = ('google_pubsub_subscription_iam_member.viewer[0]', 'google_pubsub_subscription_iam_member', ['delete'], None)
    assert plan_pipeline.destroy_targets(plan_with(job, sub, iam)) == (
        [job[0]], sorted([sub[0], iam[0]]), [])
    # Without retained transport, IAM members are removed with the rest.
    assert plan_pipeline.destroy_targets(plan_with(job, iam)) == (sorted([job[0], iam[0]]), [], [])
    # Any other resource type stops the control plane's destroy, so nothing is removed.
    bucket = ('google_storage_bucket.extra', 'google_storage_bucket', ['delete'], None)
    assert plan_pipeline.destroy_targets(plan_with(job, bucket)) == ([], [], [bucket[0]])


def test_destroy_plans_only_what_the_control_plane_removes(repo, tmp_path, monkeypatch):
    root, base = repo
    platform = tmp_path / 'platform'
    (platform / 'terraform').mkdir(parents=True)
    (platform / 'terraform' / 'main.tf').write_text('# root module\n')
    job = ('google_dataflow_flex_template_job.streaming_job[0]', 'google_dataflow_flex_template_job', ['delete'], None)
    sub = ('google_pubsub_subscription.native_source[0]', 'google_pubsub_subscription', ['delete'], None)
    (tmp_path / 'full.json').write_text(json.dumps(plan_with(job, sub)))
    (tmp_path / 'targeted.json').write_text(json.dumps(plan_with(job)))
    log = tmp_path / 'terraform.log'
    fake = tmp_path / 'bin' / 'terraform'
    fake.parent.mkdir()
    fake.write_text(f'''#!/usr/bin/env bash
echo "$*" >> {log}
if [ "$1" = plan ]; then case "$*" in *-target=*) echo targeted > {tmp_path / 'which'};; *) echo full > {tmp_path / 'which'};; esac; fi
if [ "$1" = show ]; then cat {tmp_path}/$(cat {tmp_path / 'which'}).json; fi
''')
    fake.chmod(0o755)
    monkeypatch.setenv('PATH', f'{fake.parent}{os.pathsep}{os.environ["PATH"]}')
    monkeypatch.setattr(plan_pipeline, 'state_exists', lambda bucket, prefix: True)
    out = tmp_path / 'out'
    assert plan_pipeline.main(['--repo', str(root), '--platform', str(platform), '--project', 'project', '--pipeline', PIPELINE,
                               '--mode', 'destroy', '--base-sha', base, '--out', str(out)]) == 0
    plans = [line for line in log.read_text().splitlines() if line.startswith('plan ')]
    assert len(plans) == 2 and '-destroy' in plans[0] and '-target=' not in plans[0]
    assert f'-target={job[0]}' in plans[1] and sub[0] not in plans[1]
    result = json.loads((out / 'result.json').read_text())
    assert result['deletes'] == [job[0]] and result['retained'] == [sub[0]] and result['counts']['delete'] == 1
    summary = (out / 'summary.md').read_text()
    assert 'Retained' in summary and sub[0] in summary
    # The policy check sees only the real deletions, so a kept subscription needs no label.
    assert policy_check.check(json.loads((out / 'plan.json').read_text()), POLICY) == []


def test_state_lookup_distinguishes_missing_from_errors(monkeypatch):
    import urllib.error
    monkeypatch.setattr(plan_pipeline.subprocess, 'run',
                        lambda *a, **k: plan_pipeline.subprocess.CompletedProcess(a, 0, 'token\n', ''))
    seen = []

    def respond(code):
        def urlopen(request, timeout):
            seen.append(request.full_url)
            if code == 200:
                class Ok:
                    def __enter__(self): return self
                    def __exit__(self, *exc): return False
                return Ok()
            raise urllib.error.HTTPError(request.full_url, code, 'x', {}, None)
        return urlopen

    monkeypatch.setattr(plan_pipeline.urllib.request, 'urlopen', respond(200))
    assert plan_pipeline.state_exists('bucket', 'deployment-pipelines/p/x') is True
    assert seen[0].endswith('/b/bucket/o/deployment-pipelines%2Fp%2Fx%2Fdefault.tfstate?fields=name')
    monkeypatch.setattr(plan_pipeline.urllib.request, 'urlopen', respond(404))
    assert plan_pipeline.state_exists('bucket', 'p') is False
    monkeypatch.setattr(plan_pipeline.urllib.request, 'urlopen', respond(403))
    with pytest.raises(SystemExit, match='HTTP 403'):
        plan_pipeline.state_exists('bucket', 'p')


def test_comment_body(tmp_path):
    folder = tmp_path / 'project__p'
    folder.mkdir()
    (folder / 'summary.md').write_text('### plan\n')
    (folder / 'policy.md').write_text('Policy: passed.\n')
    (tmp_path / 'project__broken').mkdir()
    text = post_comment.body(tmp_path, 'abcdef1234567890')
    assert text.startswith(post_comment.MARKER) and 'abcdef123456' in text and 'Policy: passed.' in text
    assert 'Plan did not finish' in text
    assert 'No pipeline Terraform changes' in post_comment.body(tmp_path / 'missing', 'abc')


def test_revert_pull_requests_are_records_not_plans(tmp_path):
    """A revert PR's merge applies nothing, so CI explains that instead of gating a destroy plan."""
    assert managed_paths.record_only('revert/project/p/deploy-1')
    for branch in ('deploy/project/p/d', 'destroy/project/p/c', 'rollback/project/p/c', 'feature/revert/x', '', None):
        assert not managed_paths.record_only(branch), branch
    text = post_comment.body(tmp_path / 'missing', 'abcdef1234567890', 'revert/project/p/deploy-1')
    assert text.startswith(post_comment.MARKER) and 'already applied' in text and 'No Terraform plan is run' in text
    workflow = (CI.parent / '.github' / 'workflows' / 'deployment-review.yml').read_text()
    assert "!startsWith(github.event.pull_request.head.ref, 'revert/')" in workflow
    assert '--branch "$HEAD_REF"' in workflow


def test_platform_ref_comes_from_the_newest_trailer(tmp_path):
    root = tmp_path / 'refs'
    root.mkdir()
    git(root, 'init', '-q')
    (root / 'a').write_text('a')
    git(root, 'add', '.')
    base = git(root, 'commit', '-qm', 'base')
    old, new = 'a' * 40, 'b' * 40
    for name, message in (('b', f'deploy: p\n\nPlatform-Ref: {old}\n'), ('c', f'deploy: p\n\nPlatform-Ref: {new}\n'), ('d', 'human edit')):
        (root / name).write_text(name)
        git(root, 'add', '.')
        head = git(root, 'commit', '-qm', message)
    cwd = os.getcwd()
    os.chdir(root)
    try:
        assert changed_pipelines.trailer_ref(base, head) == new
        assert changed_pipelines.trailer_ref(head, head) is None
    finally:
        os.chdir(cwd)
    assert changed_pipelines.resolve_ref(new, old) == (new, 'pull request')
    assert changed_pipelines.resolve_ref(None, old) == (old, 'PLATFORM_REF variable')
    assert changed_pipelines.resolve_ref(None, 'main') == ('', '')


def test_deployment_json_must_match_the_platform_commit():
    path = f'{BASE}/deployment.json'
    content = json.dumps({'platform_ref': 'a' * 40, 'terraform_state': {'bucket': 'b', 'prefix': 'p'}})
    args = dict(sensitive=set(), policy=POLICY, validate_dag=None)
    assert check_files.check_file(path, content, platform_ref='a' * 40, **args) == []
    assert 'rendered by platform commit' in check_files.check_file(path, content, platform_ref='b' * 40, **args)[0]
