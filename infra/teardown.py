"""Tear down every AWS resource of the Race Strategy Analyzer: the cleanup command to run when the project is retired.

Dry run by default: it lists what exists and would be deleted, and changes nothing. Pass --yes to delete.
It refuses to run unless the credentials belong to the account in infra/aws_resources.json (account_id), so a
default profile pointing at another account cannot be torn down by mistake.

Order matters, so dependants go first:
  weekly EventBridge schedule -> ECS service and running tasks -> task definitions -> ECS cluster -> ECR repositories -> CloudWatch alarms ->
  log groups (with their metric filters) -> DynamoDB table -> RDS instance (no final snapshot) ->
  security groups (pipeline, app, and the RDS instance's own) -> S3 bucket (every object version) ->
  IAM roles (policies detached first) -> GitHub OIDC provider

Each step reports DELETED, WOULD_DELETE (dry run), ABSENT (already gone) or FAILED (with the AWS error); a failed
step does not stop the later ones. The AWS Budget is left in place: it costs nothing and keeps watching the bill.

Exit code: 0 = done (or dry run), 1 = at least one step failed, 2 = wrong account or no credentials.

Usage (Pixi):
  pixi run -w envs python infra/teardown.py --profile race-strategy           # dry run
  pixi run -w envs python infra/teardown.py --profile race-strategy --yes     # delete everything
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

CONFIG_PATH = Path(__file__).with_name("aws_resources.json")


@dataclass
class Result:
    resource: str
    status: str
    detail: str = ""


def load_config(path: Path = CONFIG_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class Teardown:
    def __init__(self, session, cfg: dict, apply: bool):
        self.s, self.cfg, self.apply = session, cfg, apply
        self.results: list[Result] = []
        self.rds_security_groups: list[str] = []

    def c(self, service: str):
        return self.s.client(service)

    def step(self, resource: str, find: Callable[[], str | None], delete: Callable[[], None]) -> None:
        """find() returns a short description if the resource exists, else None."""
        from botocore.exceptions import ClientError, WaiterError
        try:
            found = find()
            if found is None:
                self.results.append(Result(resource, "ABSENT"))
                return
            if not self.apply:
                self.results.append(Result(resource, "WOULD_DELETE", found))
                return
            delete()
            self.results.append(Result(resource, "DELETED", found))
        except (ClientError, WaiterError) as exc:
            self.results.append(Result(resource, "FAILED", str(exc).splitlines()[0][:300]))

    # ---- schedule ----------------------------------------------------------------------------------------------
    def schedule_rule(self) -> None:
        events, rule = self.c("events"), self.cfg["schedule_rule"]

        def find():
            try:
                r = events.describe_rule(Name=rule)
            except events.exceptions.ResourceNotFoundException:
                return None
            return r.get("ScheduleExpression", rule)

        def delete():
            ids = [x["Id"] for x in events.list_targets_by_rule(Rule=rule)["Targets"]]
            if ids:
                events.remove_targets(Rule=rule, Ids=ids)
            events.delete_rule(Name=rule)
        self.step(f"EventBridge rule {rule}", find, delete)

    # ---- ECS ---------------------------------------------------------------------------------------------------
    def ecs_service(self) -> None:
        ecs, cluster, service = self.c("ecs"), self.cfg["ecs_cluster"], self.cfg["ecs_service"]

        def find():
            try:
                svc = ecs.describe_services(cluster=cluster, services=[service])["services"]
            except ecs.exceptions.ClusterNotFoundException:
                return None
            active = [x for x in svc if x["status"] != "INACTIVE"]
            return f"{cluster}/{service}, running {active[0]['runningCount']}" if active else None

        def delete():
            ecs.update_service(cluster=cluster, service=service, desiredCount=0)
            ecs.delete_service(cluster=cluster, service=service, force=True)
            ecs.get_waiter("services_inactive").wait(cluster=cluster, services=[service])
        self.step(f"ECS service {service}", find, delete)

    def ecs_tasks(self) -> None:
        ecs, cluster = self.c("ecs"), self.cfg["ecs_cluster"]

        def running():
            try:
                return ecs.list_tasks(cluster=cluster, desiredStatus="RUNNING")["taskArns"]
            except ecs.exceptions.ClusterNotFoundException:
                return []

        def delete():
            arns = running()
            for arn in arns:
                ecs.stop_task(cluster=cluster, task=arn, reason="teardown")
            ecs.get_waiter("tasks_stopped").wait(cluster=cluster, tasks=arns)
        self.step(f"ECS tasks in {cluster}", lambda: f"{len(running())} running" if running() else None, delete)

    def task_definitions(self) -> None:
        ecs = self.c("ecs")
        for family in (self.cfg["app_task_family"], self.cfg["pipeline_task_family"]):
            def arns(family=family):
                pages = ecs.get_paginator("list_task_definitions").paginate(familyPrefix=family, status="ACTIVE")
                return [a for p in pages for a in p["taskDefinitionArns"] if a.split("/")[-1].split(":")[0] == family]

            def delete(arns=arns):
                for arn in arns():
                    ecs.deregister_task_definition(taskDefinition=arn)
            self.step(f"Task definitions {family}", lambda arns=arns: f"{len(arns())} revisions" if arns() else None,
                      delete)

    def ecs_cluster(self) -> None:
        ecs, cluster = self.c("ecs"), self.cfg["ecs_cluster"]

        def find():
            cl = [x for x in ecs.describe_clusters(clusters=[cluster])["clusters"] if x["status"] == "ACTIVE"]
            return cluster if cl else None
        self.step(f"ECS cluster {cluster}", find, lambda: ecs.delete_cluster(cluster=cluster))

    # ---- ECR, CloudWatch ---------------------------------------------------------------------------------------
    def ecr_repositories(self) -> None:
        ecr = self.c("ecr")
        for repo in (self.cfg["ecr_repository"], self.cfg["ecr_pipeline_repository"]):
            def find(repo=repo):
                try:
                    ecr.describe_repositories(repositoryNames=[repo])
                except ecr.exceptions.RepositoryNotFoundException:
                    return None
                n = len(ecr.list_images(repositoryName=repo)["imageIds"])
                return f"{n} images"
            self.step(f"ECR repository {repo}", find,
                      lambda repo=repo: ecr.delete_repository(repositoryName=repo, force=True))

    def alarms(self) -> None:
        cw, prefix = self.c("cloudwatch"), self.cfg["alarm_prefix"]

        def names():
            return [a["AlarmName"] for a in cw.describe_alarms(AlarmNamePrefix=prefix)["MetricAlarms"]]
        self.step(f"CloudWatch alarms {prefix}*", lambda: ", ".join(names()) or None,
                  lambda: cw.delete_alarms(AlarmNames=names()))

    def log_groups(self) -> None:
        logs = self.c("logs")
        for group in (self.cfg["log_group"], self.cfg["log_group_pipeline"]):
            def find(group=group):
                hits = logs.describe_log_groups(logGroupNamePrefix=group)["logGroups"]
                return group if any(g["logGroupName"] == group for g in hits) else None
            self.step(f"Log group {group}", find, lambda group=group: logs.delete_log_group(logGroupName=group))

    # ---- data stores -------------------------------------------------------------------------------------------
    def dynamodb_table(self) -> None:
        ddb, table = self.c("dynamodb"), self.cfg["dynamodb_table"]

        def find():
            try:
                t = ddb.describe_table(TableName=table)["Table"]
            except ddb.exceptions.ResourceNotFoundException:
                return None
            return f"{t.get('ItemCount', 0)} items"

        def delete():
            ddb.delete_table(TableName=table)
            ddb.get_waiter("table_not_exists").wait(TableName=table)
        self.step(f"DynamoDB table {table}", find, delete)

    def rds_instance(self) -> None:
        rds, db = self.c("rds"), self.cfg["rds_instance"]

        def find():
            try:
                inst = rds.describe_db_instances(DBInstanceIdentifier=db)["DBInstances"][0]
            except rds.exceptions.DBInstanceNotFoundFault:
                return None
            self.rds_security_groups = [g["VpcSecurityGroupId"] for g in inst.get("VpcSecurityGroups", [])]
            return f"{inst['Engine']} {inst['EngineVersion']} {inst['DBInstanceClass']}, {inst['DBInstanceStatus']}"

        def delete():
            rds.delete_db_instance(DBInstanceIdentifier=db, SkipFinalSnapshot=True, DeleteAutomatedBackups=True)
            rds.get_waiter("db_instance_deleted").wait(DBInstanceIdentifier=db,
                                                       WaiterConfig={"Delay": 30, "MaxAttempts": 60})
        self.step(f"RDS instance {db}", find, delete)

    def security_groups(self) -> None:
        ec2 = self.c("ec2")
        by_name = ec2.describe_security_groups(
            Filters=[{"Name": "group-name", "Values": self.cfg["security_groups"]}])["SecurityGroups"]
        groups = {g["GroupId"]: g["GroupName"] for g in by_name}
        if self.rds_security_groups:
            for g in ec2.describe_security_groups(GroupIds=self.rds_security_groups)["SecurityGroups"]:
                if g["GroupName"] != "default":                   # the VPC default group cannot be deleted
                    groups[g["GroupId"]] = g["GroupName"]
        if not groups:
            self.results.append(Result("Security groups", "ABSENT"))
        for gid, name in groups.items():
            self.step(f"Security group {name}", lambda gid=gid: gid,
                      lambda gid=gid: ec2.delete_security_group(GroupId=gid))

    def s3_bucket(self) -> None:
        s3, bucket = self.c("s3"), self.cfg["s3_bronze_bucket"].format(account_id=self.cfg["account_id"])

        def find():
            from botocore.exceptions import ClientError
            try:
                s3.head_bucket(Bucket=bucket)
            except ClientError as exc:
                if exc.response["Error"]["Code"] in ("404", "NoSuchBucket"):
                    return None
                raise
            n = sum(p.get("KeyCount", 0) for p in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket))
            return f"{n} objects"

        def delete():
            for page in s3.get_paginator("list_object_versions").paginate(Bucket=bucket):
                keys = [{"Key": v["Key"], "VersionId": v["VersionId"]}
                        for v in page.get("Versions", []) + page.get("DeleteMarkers", [])]
                for i in range(0, len(keys), 1000):
                    s3.delete_objects(Bucket=bucket, Delete={"Objects": keys[i:i + 1000], "Quiet": True})
            s3.delete_bucket(Bucket=bucket)
        self.step(f"S3 bucket {bucket}", find, delete)

    # ---- IAM ---------------------------------------------------------------------------------------------------
    def iam_roles(self) -> None:
        iam = self.c("iam")
        for role in self.cfg["iam_roles"].values():
            def find(role=role):
                try:
                    iam.get_role(RoleName=role)
                except iam.exceptions.NoSuchEntityException:
                    return None
                return role

            def delete(role=role):
                for p in iam.list_attached_role_policies(RoleName=role)["AttachedPolicies"]:
                    iam.detach_role_policy(RoleName=role, PolicyArn=p["PolicyArn"])
                for name in iam.list_role_policies(RoleName=role)["PolicyNames"]:
                    iam.delete_role_policy(RoleName=role, PolicyName=name)
                for prof in iam.list_instance_profiles_for_role(RoleName=role)["InstanceProfiles"]:
                    iam.remove_role_from_instance_profile(InstanceProfileName=prof["InstanceProfileName"],
                                                          RoleName=role)
                iam.delete_role(RoleName=role)
            self.step(f"IAM role {role}", find, delete)

    def oidc_provider(self) -> None:
        iam, host = self.c("iam"), self.cfg["github_oidc_provider"]

        def arn():
            hits = [p["Arn"] for p in iam.list_open_id_connect_providers()["OpenIDConnectProviderList"]
                    if p["Arn"].endswith("/" + host)]
            return hits[0] if hits else None
        self.step(f"OIDC provider {host}", arn, lambda: iam.delete_open_id_connect_provider(OpenIDConnectProviderArn=arn()))

    def run(self) -> list[Result]:
        for step in (self.schedule_rule, self.ecs_service, self.ecs_tasks, self.task_definitions, self.ecs_cluster,
                     self.ecr_repositories, self.alarms, self.log_groups, self.dynamodb_table, self.rds_instance,
                     self.security_groups, self.s3_bucket, self.iam_roles, self.oidc_provider):
            step()
        return self.results


def teardown(session, cfg: dict, apply: bool) -> tuple[list[Result], int]:
    account = session.client("sts").get_caller_identity()["Account"]
    if account != cfg["account_id"]:
        return [Result("Account", "FAILED", f"credentials are for {account}, project account is {cfg['account_id']}")], 2
    results = Teardown(session, cfg, apply).run()
    return results, 1 if any(r.status == "FAILED" for r in results) else 0


def render(results: list[Result], apply: bool) -> str:
    w = max(len(r.resource) for r in results) + 2
    lines = [("DELETING" if apply else "DRY RUN: nothing is deleted; pass --yes to delete"), "",
             f"{'RESOURCE':<{w}}{'STATUS':<14}DETAIL", "-" * (w + 60)]
    lines += [f"{r.resource:<{w}}{r.status:<14}{r.detail}" for r in results]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--profile", help="AWS CLI profile for the project account")
    ap.add_argument("--config", type=Path, default=CONFIG_PATH)
    ap.add_argument("--yes", action="store_true", help="really delete (default is a dry run)")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    session = boto3.Session(profile_name=a.profile, region_name=cfg["region"])
    try:
        results, code = teardown(session, cfg, a.yes)
    except (BotoCoreError, ClientError) as exc:
        print(f"no working credentials: {exc}")
        return 2
    print(render(results, a.yes))
    return code


if __name__ == "__main__":
    sys.exit(main())
