"""Tests for infra/aws_readiness_check.py against moto (no real AWS calls)."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

moto = pytest.importorskip("moto")
boto3 = pytest.importorskip("boto3")

_path = Path(__file__).resolve().parents[1] / "infra" / "aws_readiness_check.py"
_spec = importlib.util.spec_from_file_location("aws_readiness_check", _path)
rc = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = rc                                # dataclasses look the module up while it loads
_spec.loader.exec_module(rc)

CFG = rc.load_config()
ACCOUNT = "123456789012"                                    # moto's default account


@pytest.fixture
def aws(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
                 "AWS_DEFAULT_REGION": "us-east-1"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with moto.mock_aws():
        yield


def status(checks, prefix):
    hits = [c for c in checks if c.name.startswith(prefix)]
    assert len(hits) == 1, (prefix, [c.name for c in checks])
    return hits[0].status


def test_config_names_every_resource():
    for k in ("s3_bronze_bucket", "ecr_repository", "rds_instance", "dynamodb_table", "ecs_cluster", "ecs_service",
              "secret_rds", "iam_roles", "github_oidc_provider", "log_group", "budget", "tag", "region"):
        assert CFG[k], k


def test_empty_account_reports_everything_missing(aws):
    checks, code = rc.run(cfg=CFG, local=False)
    assert code == 1
    assert status(checks, "Credentials") == "PRESENT" and status(checks, "Region") == "PRESENT"
    for prefix in ("S3 bucket", "ECR repository", "RDS instance", "DynamoDB table", "ECS cluster", "Secret",
                   "GitHub OIDC", "Log group", "Budget"):
        assert status(checks, prefix) == "MISSING", prefix
    assert status(checks, "ECS service") == "SKIPPED"
    assert all(c.status == "MISSING" for c in checks if c.name.startswith("IAM role"))
    assert status(checks, "Tagged") == "INFO"


def test_partly_set_up_account(aws):
    tags = [{"Key": "project", "Value": "race-strategy"}]
    boto3.client("ecr").create_repository(repositoryName=CFG["ecr_repository"], tags=tags)
    boto3.client("dynamodb").create_table(
        TableName=CFG["dynamodb_table"], BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "race_id", "KeyType": "HASH"}, {"AttributeName": "lap_number", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "race_id", "AttributeType": "S"},
                              {"AttributeName": "lap_number", "AttributeType": "N"}], Tags=tags)
    boto3.client("s3").create_bucket(Bucket=CFG["s3_bronze_bucket"].format(account_id=ACCOUNT))
    boto3.client("secretsmanager").create_secret(Name=CFG["secret_rds"], SecretString='{"password": "x"}')
    role = next(iter(CFG["iam_roles"].values()))
    boto3.client("iam").create_role(RoleName=role, AssumeRolePolicyDocument="{}")
    boto3.client("logs").create_log_group(logGroupName=CFG["log_group"])
    boto3.client("ecs").create_cluster(clusterName=CFG["ecs_cluster"])

    checks, code = rc.run(cfg=CFG, local=False)
    assert code == 1                                             # RDS, service, budget, other roles still missing
    for prefix in ("S3 bucket", "ECR repository", "DynamoDB table", "Secret", f"IAM role {role}", "Log group",
                   "ECS cluster"):
        assert status(checks, prefix) == "PRESENT", prefix
    assert status(checks, "ECS service") == "MISSING" and status(checks, "RDS instance") == "MISSING"
    ddb = next(c for c in checks if c.name.startswith("DynamoDB"))
    assert "PAY_PER_REQUEST" in ddb.detail and "race_id (HASH)" in ddb.detail
    secret = next(c for c in checks if c.name.startswith("Secret"))
    assert "x" not in secret.detail.replace("exists", "")       # never prints the secret value
    log = next(c for c in checks if c.name.startswith("Log group"))
    assert "never expires" in log.detail


def test_no_credentials_exits_2(monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(Path(__file__).with_name("no_such_credentials")))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(Path(__file__).with_name("no_such_config")))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    checks, code = rc.run(cfg=CFG, local=False)
    assert code == 2
    assert status(checks, "Credentials") == "MISSING" and status(checks, "AWS resources") == "SKIPPED"


def test_guard_blocks_writes(aws):
    session = boto3.Session()
    rc.guard_read_only(session)
    session.client("sts").get_caller_identity()                 # reads are fine
    with pytest.raises(rc.ReadOnlyViolation, match="CreateTable"):
        session.client("dynamodb").create_table(
            TableName="x", BillingMode="PAY_PER_REQUEST", KeySchema=[{"AttributeName": "a", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "a", "AttributeType": "S"}])
    with pytest.raises(rc.ReadOnlyViolation, match="GetSecretValue|PutObject"):
        session.client("s3").put_object(Bucket="b", Key="k", Body=b"")


def test_every_call_the_check_makes_is_read_only(aws):
    """Record every operation run() sends; all must be Describe/Get/List/Head."""
    seen = []
    real = rc.guard_read_only

    def recording_guard(session):
        session.events.register("before-call.*.*", lambda model, **_: seen.append(model.name))
        real(session)

    rc.guard_read_only = recording_guard
    try:
        rc.run(cfg=CFG, local=False)
    finally:
        rc.guard_read_only = real
    assert seen and all(op.startswith(rc.READ_ONLY_PREFIXES) for op in seen), sorted(set(seen))
    assert "GetSecretValue" not in seen


def test_local_checks(monkeypatch):
    monkeypatch.setattr(rc.shutil, "which", lambda name: None)
    checks = rc.check_local()
    assert [c.status for c in checks] == ["MISSING", "MISSING"]
    monkeypatch.setattr(rc.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(rc, "_run", lambda cmd: (0, "aws-cli/2.x") if "--version" in cmd else (1, "Cannot connect"))
    checks = rc.check_local()
    assert checks[0].status == "PRESENT" and checks[1].status == "MISSING"
    assert "engine is not running" in checks[1].detail


def test_render_summary():
    text = rc.render([rc.Check("local", "AWS CLI", "PRESENT", "v2"), rc.Check("storage", "RDS", "MISSING")])
    assert "Summary: present 1, missing 1" in text
