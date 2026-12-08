"""Tests for infra/teardown.py against moto (no real AWS calls)."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

moto = pytest.importorskip("moto")
boto3 = pytest.importorskip("boto3")

_path = Path(__file__).resolve().parents[1] / "infra" / "teardown.py"
_spec = importlib.util.spec_from_file_location("teardown", _path)
td = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = td
_spec.loader.exec_module(td)

CFG = td.load_config() | {"account_id": "123456789012"}       # moto's default account
TRUST = json.dumps({"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole",
                                                            "Principal": {"Service": "ecs-tasks.amazonaws.com"}}]})


@pytest.fixture
def aws(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
                 "AWS_DEFAULT_REGION": "us-east-1"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with moto.mock_aws():
        s = boto3.Session(region_name="us-east-1")
        s3 = s.client("s3")
        s3.create_bucket(Bucket=CFG["s3_bronze_bucket"])
        s3.put_bucket_versioning(Bucket=CFG["s3_bronze_bucket"], VersioningConfiguration={"Status": "Enabled"})
        for i in range(3):
            s3.put_object(Bucket=CFG["s3_bronze_bucket"], Key="bronze/x.json", Body=str(i).encode())
        s.client("dynamodb").create_table(
            TableName=CFG["dynamodb_table"], BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "race_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "race_id", "AttributeType": "S"}])
        iam = s.client("iam")
        role = CFG["iam_roles"]["ECS task execution (pulls image, writes logs)"]
        iam.create_role(RoleName=role, AssumeRolePolicyDocument=TRUST)
        iam.put_role_policy(RoleName=role, PolicyName="inline", PolicyDocument=json.dumps(
            {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "s3:GetObject", "Resource": "*"}]}))
        arn = iam.create_policy(PolicyName="managed", PolicyDocument=json.dumps(
            {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "s3:ListBucket",
                                                     "Resource": "*"}]}))["Policy"]["Arn"]
        iam.attach_role_policy(RoleName=role, PolicyArn=arn)
        s.client("logs").create_log_group(logGroupName=CFG["log_group_pipeline"])
        s.client("ecr").create_repository(repositoryName=CFG["ecr_pipeline_repository"])
        ecs = s.client("ecs")
        ecs.create_cluster(clusterName=CFG["ecs_cluster"])
        ecs.register_task_definition(family=CFG["pipeline_task_family"], containerDefinitions=[
            {"name": "pipeline", "image": "x", "memory": 512}])
        s.client("events").put_rule(Name=CFG["schedule_rule"], ScheduleExpression="cron(0 14 ? * MON *)")
        s.client("events").put_targets(Rule=CFG["schedule_rule"], Targets=[
            {"Id": "pipeline", "Arn": "arn:aws:ecs:us-east-1:123456789012:cluster/race-strategy"}])
        vpc = s.client("ec2").describe_vpcs()["Vpcs"][0]["VpcId"]
        s.client("ec2").create_security_group(GroupName="race-strategy-pipeline", Description="d", VpcId=vpc)
        yield s


def by_status(results, status):
    return {r.resource for r in results if r.status == status}


def test_dry_run_changes_nothing(aws):
    results, code = td.teardown(aws, CFG, apply=False)
    assert code == 0
    planned = by_status(results, "WOULD_DELETE")
    for name in (f"S3 bucket {CFG['s3_bronze_bucket']}", f"DynamoDB table {CFG['dynamodb_table']}",
                 "IAM role race-strategy-task-execution", f"Log group {CFG['log_group_pipeline']}",
                 f"ECR repository {CFG['ecr_pipeline_repository']}", f"ECS cluster {CFG['ecs_cluster']}",
                 f"Task definitions {CFG['pipeline_task_family']}", "Security group race-strategy-pipeline",
                 f"EventBridge rule {CFG['schedule_rule']}"):
        assert name in planned, name
    assert not by_status(results, "DELETED")
    aws.client("s3").head_bucket(Bucket=CFG["s3_bronze_bucket"])
    aws.client("iam").get_role(RoleName="race-strategy-task-execution")


def test_apply_deletes_everything(aws):
    results, code = td.teardown(aws, CFG, apply=True)
    assert code == 0, [r for r in results if r.status == "FAILED"]
    assert not by_status(results, "WOULD_DELETE")
    assert CFG["s3_bronze_bucket"] not in [b["Name"] for b in aws.client("s3").list_buckets()["Buckets"]]
    assert aws.client("dynamodb").list_tables()["TableNames"] == []
    assert "race-strategy-task-execution" not in [r["RoleName"] for r in aws.client("iam").list_roles()["Roles"]]
    assert aws.client("ecr").describe_repositories()["repositories"] == []
    assert aws.client("events").list_rules()["Rules"] == []
    again, _ = td.teardown(aws, CFG, apply=False)
    assert not by_status(again, "WOULD_DELETE")


def test_refuses_other_account(aws):
    results, code = td.teardown(aws, CFG | {"account_id": "000000000000"}, apply=True)
    assert code == 2 and results[0].status == "FAILED"
    aws.client("s3").head_bucket(Bucket=CFG["s3_bronze_bucket"])
