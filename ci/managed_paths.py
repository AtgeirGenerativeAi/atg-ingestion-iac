"""Paths the control plane writes in the infra repository.

<prefix>/<project>/pipelines/<pipeline>/terraform.tfvars.json   reviewed Terraform values
<prefix>/<project>/pipelines/<pipeline>/deployment.json         request summary and state location
<prefix>/<project>/pipelines/<pipeline>/scaling.json            reviewed Dataflow worker ceiling
<prefix>/<project>/dags/<dag_id>.py                             reviewed batch DAG source
<prefix>/<project>/destroyed/<pipeline>/<change_request>.json   record of a destroy or rollback

Must match ui/backend/app/services/deployment_review.py and
deployment_batch_review.py in the platform repository.
"""
import os
import re
from dataclasses import dataclass
from typing import Optional

PREFIX = os.getenv('PATH_PREFIX', 'envs').strip('/')
SEGMENT = r'[A-Za-z0-9_.-]+'
PIPELINE_FILES = ('terraform.tfvars.json', 'deployment.json', 'scaling.json')
BRANCH = re.compile(r'^(deploy|redeploy|destroy|rollback|batch|scaling|revert)/')
# Revert pull requests record a revert the control plane has already applied;
# merging one applies nothing and only unlocks the pipeline, so CI does not plan it.
# The workflow's plan job repeats this prefix in its `if:`.
RECORD_ONLY = re.compile(r'^revert/')


def record_only(branch):
    return bool(RECORD_ONLY.match(branch or ''))


@dataclass(frozen=True)
class ManagedPath:
    kind: str  # pipeline | dag | destroyed
    project: str
    name: str  # pipeline id, dag id, or change request id
    file: str
    pipeline: Optional[str] = None


def parse(path, prefix=PREFIX):
    """Return the ManagedPath for a control-plane file, or None."""
    escaped = re.escape(prefix)
    match = re.fullmatch(rf'{escaped}/({SEGMENT})/pipelines/({SEGMENT})/({"|".join(map(re.escape, PIPELINE_FILES))})', path)
    if match:
        return ManagedPath('pipeline', match[1], match[2], match[3], pipeline=match[2])
    match = re.fullmatch(rf'{escaped}/({SEGMENT})/dags/({SEGMENT})\.py', path)
    if match:
        return ManagedPath('dag', match[1], match[2], path.rsplit('/', 1)[1])
    match = re.fullmatch(rf'{escaped}/({SEGMENT})/destroyed/({SEGMENT})/({SEGMENT})\.json', path)
    if match:
        return ManagedPath('destroyed', match[1], match[3], path.rsplit('/', 1)[1], pipeline=match[2])
    return None


def under_prefix(path, prefix=PREFIX):
    return path == prefix or path.startswith(prefix + '/')
