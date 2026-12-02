# atg-ingestion-iac

Reviewed pipeline changes for the ingestion platform. The
ingestion control plane opens a pull request here for every deploy, redeploy,
destroy, rollback, batch DAG update, Dataflow scaling-ceiling change and
revert. The platform team reviews it, and the control plane applies only the
merged, approved files.

Seeded from `infra-repo-template/` in the platform repository; change the CI
there first and copy it here. The Terraform root module is not stored here: CI
checks out the platform repository at the commit the control plane was built
from, so plans use the same code as the deployment worker. The control plane
names that commit in a `Platform-Ref:` trailer on every commit it makes, and in
`deployment.json` for deploys.

## Layout written by the control plane

| Path | Contents |
|---|---|
| `envs/<project>/pipelines/<pipeline>/terraform.tfvars.json` | Reviewed Terraform values, without secret values |
| `envs/<project>/pipelines/<pipeline>/deployment.json` | Request summary and the pipeline's Terraform state location |
| `envs/<project>/pipelines/<pipeline>/scaling.json` | Reviewed Dataflow worker ceiling |
| `envs/<project>/dags/<dag_id>.py` | Reviewed batch DAG source |
| `envs/<project>/destroyed/<pipeline>/<change_request>.json` | Record of a destroy or rollback |

Do not edit these paths by hand. A pull request that touches them must contain
only commits from the control plane's GitHub App.

## CI checks (`.github/workflows/deployment-review.yml`)

| Task | Check | Script |
|---|---|---|
| 4.1 | Find the pipelines, DAGs and other files a PR changes | `ci/changed_pipelines.py` |
| 4.2 | `terraform validate` and `plan` per pipeline against its own state; `plan -destroy` when values are removed | `ci/plan_pipeline.py` |
| 4.3 | One PR comment with each plan's counts, replaced and destroyed resources, and plan hash | `ci/post_comment.py` |
| 4.4 | DAG files pass the platform generator's validation | `ci/check_files.py` |
| 4.5 | Allowed regions and machine types, Dataflow worker maximum, no public IPs, no owner/editor/admin or public IAM grants, no Pub/Sub subscription deletion or replacement without the `allow-subscription-replacement` label | `ci/policy_check.py`, `ci/policy.json` |
| 4.6 | Control-plane PRs come from control-plane branches, change only managed paths, and contain only the GitHub App's commits | `ci/check_authorship.py` |
| 4.7 | No secret-looking keys or Terraform `sensitive` variables in values; gitleaks over the PR's commits | `ci/check_files.py`, workflow |

Differences from the task list:

- DAG files are validated, not regenerated. Rendering needs live
  control-plane data and stamps the render time, so the control plane uploads
  the reviewed files themselves.
- Revert pull requests (`revert/` branches) are not planned. The control plane
  has already reverted the failed apply when it opens one; merging it changes
  no infrastructure and only unlocks the pipeline. CI still checks authorship,
  files and secrets, and the comment says no plan was run.
- The plan hash is informational. The control plane does not re-plan before
  apply; it re-renders values and refuses to apply if they differ from the
  merged files.
- Plans run with `-lock=false` (the CI identity cannot write) and with empty
  secret variables, so resources derived from secret values may show
  differences the worker's apply will not make.

## Setup

1. CODEOWNERS names `@atgeir-ingestion/platform`; that team needs write access to this repository.
2. Branch protection on the base branch: require pull requests, CODEOWNERS
   review, dismissal of stale approvals on new commits, the `review-checks`
   status check, and no bypass for administrators.
3. In the platform's control-plane Terraform, set `github_actions_plan_enabled = true`
   and the review variables, then apply.
4. Repository variables: `GCP_WORKLOAD_IDENTITY_PROVIDER` and
   `GCP_PLAN_SERVICE_ACCOUNT` (Terraform outputs), `PLATFORM_REPOSITORY`,
   `TERRAFORM_VERSION` (the backend image's Terraform, `1.9.8` today),
   `CONTROL_PLANE_BOTS` (the App's bot login, for example
   `my-ingestion-app[bot]`), `PATH_PREFIX` if not `envs`, `GITLEAKS_VERSION`.
   Secret: `PLATFORM_READ_TOKEN` if the platform repository is private.
5. `PLATFORM_REF` is optional: a fallback commit for pull requests whose
   control-plane commits carry no `Platform-Ref` trailer. The control plane
   omits the trailer when its image was built from uncommitted changes; build
   images from a pushed commit instead.
6. Pin every action in the workflow to a full commit SHA.

The platform commit must exist on GitHub: push it before deploying an image
built from it, or CI cannot check it out.

Edit `ci/policy.json` for your allowed regions, machine types and worker maximum.
