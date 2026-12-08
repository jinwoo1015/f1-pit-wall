"""Read-only AWS readiness check: what is already set up for the Race Strategy Analyzer, and what is missing.

Run this BEFORE creating anything in AWS. It only reads: every AWS API call goes through a guard that refuses any
operation that is not Describe*, Get*, List* or Head*, so it cannot create, change or delete a resource, and it never
reads secret values (only DescribeSecret).

It uses the same credentials and region as the AWS CLI (environment variables, ~/.aws/config profiles, SSO).

Checks
  local     AWS CLI installed, Docker installed and its engine running
  account   credentials work (sts get-caller-identity), region set
  resources S3 bronze bucket, ECR repository, RDS instance, DynamoDB table, ECS cluster + service, Secrets Manager
            secret, IAM roles, GitHub OIDC provider, CloudWatch log group, budget  (names: infra/aws_resources.json)
  inventory everything already tagged project=race-strategy (catches resources created under other names)

Status per check: PRESENT · MISSING · NO_ACCESS (your credentials may not look; the resource may exist) ·
ERROR · INFO · SKIPPED (an earlier check failed, e.g. no credentials).

Exit code: 0 = nothing missing, 1 = something missing or unreadable, 2 = no working credentials.

Usage (Pixi):
  pixi run -w envs python infra/aws_readiness_check.py
  pixi run -w envs python infra/aws_readiness_check.py --profile myprofile --region us-east-1 --json report.json
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

CONFIG_PATH = Path(__file__).with_name("aws_resources.json")
READ_ONLY_PREFIXES = ("Describe", "Get", "List", "Head")
NO_ACCESS_CODES = {"AccessDenied", "AccessDeniedException", "UnauthorizedOperation", "403",
                   "UnrecognizedClientException", "AuthorizationError"}


class ReadOnlyViolation(RuntimeError):
    pass


@dataclass
class Check:
    group: str
    name: str
    status: str
    detail: str = ""


def guard_read_only(session) -> None:
    """Refuse any AWS operation that is not a read (raised before the request is signed or sent)."""
    def before_call(model, **_):
        if not model.name.startswith(READ_ONLY_PREFIXES):
            raise ReadOnlyViolation(f"blocked non-read-only call {model.service_model.service_name}:{model.name}")
    session.events.register("before-call.*.*", before_call)


def load_config(path: Path = CONFIG_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------------------
# Local tools
# --------------------------------------------------------------------------------------
def _run(cmd: list[str]) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        return p.returncode, (p.stdout or p.stderr).strip().splitlines()[0] if (p.stdout or p.stderr).strip() else ""
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)


def check_local() -> list[Check]:
    out = []
    aws = shutil.which("aws")
    if aws:
        code, text = _run([aws, "--version"])
        out.append(Check("local", "AWS CLI", "PRESENT" if code == 0 else "ERROR", text))
    else:
        out.append(Check("local", "AWS CLI", "MISSING", "install AWS CLI v2 (needed for the deploy and teardown "
                                                        "scripts; this check itself uses boto3)"))
    docker = shutil.which("docker")
    if not docker:
        out.append(Check("local", "Docker", "MISSING", "install Docker Desktop (needed to build the app image)"))
    else:
        code, text = _run([docker, "info", "--format", "{{.ServerVersion}}"])
        ok = code == 0 and text and "error" not in text.lower()
        out.append(Check("local", "Docker engine", "PRESENT" if ok else "MISSING",
                         f"server {text}" if ok else "Docker installed but the engine is not running"))
    return out


# --------------------------------------------------------------------------------------
# AWS
# --------------------------------------------------------------------------------------
def _classify(exc: Exception, not_found: set[str]) -> tuple[str, str]:
    from botocore.exceptions import ClientError
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "")
        if code in not_found:
            return "MISSING", code
        if code in NO_ACCESS_CODES:
            return "NO_ACCESS", f"{code}: your credentials cannot read this"
        return "ERROR", code or str(exc)
    if isinstance(exc, ReadOnlyViolation):
        raise exc
    return "ERROR", f"{type(exc).__name__}: {exc}"


def _probe(group: str, name: str, fn, not_found: set[str]) -> Check:
    try:
        status, detail = fn()
        return Check(group, name, status, detail)
    except Exception as exc:  # noqa: BLE001  - every failure becomes a reported status
        status, detail = _classify(exc, not_found)
        return Check(group, name, status, detail)


def check_aws(session, cfg: dict) -> tuple[list[Check], bool]:
    """Returns (checks, credentials_ok)."""
    from botocore.exceptions import BotoCoreError, ClientError

    out: list[Check] = []
    try:
        ident = session.client("sts").get_caller_identity()
    except (BotoCoreError, ClientError) as exc:
        out.append(Check("account", "Credentials", "MISSING",
                         f"{type(exc).__name__}: run 'aws configure' or 'aws sso login' first"))
        return out, False
    account = ident["Account"]
    out.append(Check("account", "Credentials", "PRESENT", f"account {account}, {ident['Arn']}"))
    region = session.region_name
    out.append(Check("account", "Region", "PRESENT" if region else "MISSING",
                     region or "no region configured: pass --region or run 'aws configure set region ...'"))
    if not region:
        return out, True

    c = session.client
    tag = cfg["tag"]

    bucket = cfg["s3_bronze_bucket"].format(account_id=account)
    out.append(_probe("storage", f"S3 bucket {bucket}", lambda: (
        c("s3").head_bucket(Bucket=bucket) and ("PRESENT", "bronze raw-JSON store")), {"404", "NoSuchBucket"}))

    repo = cfg["ecr_repository"]
    def ecr():
        r = c("ecr").describe_repositories(repositoryNames=[repo])["repositories"][0]
        n = len(c("ecr").list_images(repositoryName=repo).get("imageIds", []))
        return "PRESENT", f"{r['repositoryUri']} ({n} image tags/digests)"
    out.append(_probe("compute", f"ECR repository {repo}", ecr, {"RepositoryNotFoundException"}))

    db = cfg["rds_instance"]
    def rds():
        i = c("rds").describe_db_instances(DBInstanceIdentifier=db)["DBInstances"][0]
        public = "PUBLIC" if i.get("PubliclyAccessible") else "private"
        return "PRESENT", f"{i['Engine']} {i.get('EngineVersion', '')}, {i['DBInstanceStatus']}, " \
                          f"{i['DBInstanceClass']}, {public}"
    out.append(_probe("storage", f"RDS instance {db}", rds, {"DBInstanceNotFound", "DBInstanceNotFoundFault"}))

    table = cfg["dynamodb_table"]
    def ddb():
        t = c("dynamodb").describe_table(TableName=table)["Table"]
        mode = t.get("BillingModeSummary", {}).get("BillingMode", "PROVISIONED")
        keys = ", ".join(f"{k['AttributeName']} ({k['KeyType']})" for k in t["KeySchema"])
        return "PRESENT", f"{t['TableStatus']}, {mode}, keys {keys}, ~{t.get('ItemCount', 0)} items"
    out.append(_probe("storage", f"DynamoDB table {table}", ddb, {"ResourceNotFoundException"}))

    cluster, service = cfg["ecs_cluster"], cfg["ecs_service"]
    def ecs_cluster():
        r = c("ecs").describe_clusters(clusters=[cluster])
        live = [x for x in r.get("clusters", []) if x.get("status") == "ACTIVE"]
        return ("PRESENT", f"ACTIVE, {live[0].get('runningTasksCount', 0)} running tasks") if live \
            else ("MISSING", "no ACTIVE cluster")
    cl = _probe("compute", f"ECS cluster {cluster}", ecs_cluster, {"ClusterNotFoundException"})
    out.append(cl)
    if cl.status == "PRESENT":
        def ecs_service():
            r = c("ecs").describe_services(cluster=cluster, services=[service])
            live = [x for x in r.get("services", []) if x.get("status") == "ACTIVE"]
            if not live:
                return "MISSING", "no ACTIVE service"
            s = live[0]
            return "PRESENT", f"{s.get('launchType', s.get('capacityProviderStrategy', ''))}, " \
                              f"running {s['runningCount']}/{s['desiredCount']}"
        out.append(_probe("compute", f"ECS service {service}", ecs_service, {"ServiceNotFoundException"}))
    else:
        out.append(Check("compute", f"ECS service {service}", "SKIPPED", "cluster not present"))

    secret = cfg["secret_rds"]
    out.append(_probe("security", f"Secret {secret}", lambda: (
        "PRESENT", "exists (value not read); rotation " +
        ("on" if c("secretsmanager").describe_secret(SecretId=secret).get("RotationEnabled") else "off")),
        {"ResourceNotFoundException"}))

    iam = c("iam")
    for purpose, role in cfg["iam_roles"].items():
        def get_role(role=role):
            r = iam.get_role(RoleName=role)["Role"]
            n = len(iam.list_attached_role_policies(RoleName=role)["AttachedPolicies"]) + \
                len(iam.list_role_policies(RoleName=role)["PolicyNames"])
            return "PRESENT", f"{purpose}; {n} policies; created {r['CreateDate']:%Y-%m-%d}"
        out.append(_probe("security", f"IAM role {role}", get_role, {"NoSuchEntity"}))

    oidc = cfg["github_oidc_provider"]
    def provider():
        arns = [p["Arn"] for p in iam.list_open_id_connect_providers()["OpenIDConnectProviderList"]]
        hit = [a for a in arns if a.endswith(oidc)]
        return ("PRESENT", hit[0]) if hit else ("MISSING", "needed for keyless GitHub Actions deploys")
    out.append(_probe("security", "GitHub OIDC provider", provider, set()))

    group = cfg["log_group"]
    def logs():
        r = c("logs").describe_log_groups(logGroupNamePrefix=group)["logGroups"]
        hit = [g for g in r if g["logGroupName"] == group]
        if not hit:
            return "MISSING", "app logs destination"
        days = hit[0].get("retentionInDays")
        return "PRESENT", f"retention {days} days" if days else "retention never expires (set one to cap cost)"
    out.append(_probe("observability", f"Log group {group}", logs, set()))

    budget = cfg["budget"]
    def budgets():
        b = session.client("budgets", region_name="us-east-1").describe_budget(
            AccountId=account, BudgetName=budget)["Budget"]
        amount = b["BudgetLimit"]
        return "PRESENT", f"{amount['Amount']} {amount['Unit']} per {b['TimeUnit'].lower()}"
    out.append(_probe("cost", f"Budget {budget}", budgets, {"NotFoundException"}))

    def inventory():
        arns, kwargs = [], {"TagFilters": [{"Key": tag["key"], "Values": [tag["value"]]}]}
        api = c("resourcegroupstaggingapi")
        while True:
            page = api.get_resources(**kwargs)
            arns += [m["ResourceARN"] for m in page["ResourceTagMappingList"]]
            if not page.get("PaginationToken"):
                break
            kwargs["PaginationToken"] = page["PaginationToken"]
        if not arns:
            return "INFO", f"nothing tagged {tag['key']}={tag['value']} in {region} yet"
        return "INFO", f"{len(arns)} tagged in {region}: " + ", ".join(a.split(":", 5)[-1] for a in arns[:12]) + \
            (" …" if len(arns) > 12 else "")
    out.append(_probe("inventory", f"Tagged {tag['key']}={tag['value']}", inventory, set()))
    return out, True


def run(profile: str | None = None, region: str | None = None, cfg: dict | None = None,
        local: bool = True) -> tuple[list[Check], int]:
    import boto3
    cfg = cfg or load_config()
    session = boto3.Session(profile_name=profile, region_name=region)
    if session.region_name is None:                       # nothing in args, env or profile: use the project default
        session = boto3.Session(profile_name=profile, region_name=cfg["region"])
    guard_read_only(session)
    checks = check_local() if local else []
    aws_checks, creds_ok = check_aws(session, cfg)
    checks += aws_checks
    if not creds_ok:
        return checks + [Check("resources", "AWS resources", "SKIPPED", "no working credentials")], 2
    bad = any(c.status in ("MISSING", "NO_ACCESS", "ERROR") for c in checks)
    return checks, 1 if bad else 0


def render(checks: list[Check]) -> str:
    w = max(len(c.name) for c in checks) + 2
    lines = [f"{'GROUP':<14}{'CHECK':<{w}}{'STATUS':<11}DETAIL", "-" * (25 + w + 40)]
    lines += [f"{c.group:<14}{c.name:<{w}}{c.status:<11}{c.detail}" for c in checks]
    counts = {s: sum(c.status == s for c in checks) for s in ("PRESENT", "MISSING", "NO_ACCESS", "ERROR", "SKIPPED")}
    lines += ["", "Summary: " + ", ".join(f"{k.lower()} {v}" for k, v in counts.items() if v)]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--profile", help="AWS CLI profile (default: environment / default profile)")
    ap.add_argument("--region", help=f"AWS region (default: CLI config, else {load_config()['region']})")
    ap.add_argument("--config", type=Path, default=CONFIG_PATH, help="expected resource names (JSON)")
    ap.add_argument("--json", type=Path, help="also write the results to this JSON file")
    a = ap.parse_args(argv)
    checks, code = run(a.profile, a.region, load_config(a.config))
    print(render(checks))
    if a.json:
        a.json.write_text(json.dumps([asdict(c) for c in checks], indent=2), encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
