"""Infrastructure tests: the stack synthesizes, passes cdk-nag, and keeps its buckets private."""

import functools
import json
from pathlib import Path

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Annotations, Match, Template
from cdk_nag import AwsSolutionsChecks

from infra.deploy_role import GITHUB_SUBJECT_PREFIX, DeployRoleStack
from infra.stack import IMAGE_DAYS, NewsStack
from infra.tags import APP_TAGS
from ingest.images import EXPIRY_DAYS

# The same feature flags as a real synth, so tests render the template the way a deploy does.
CDK_CONTEXT = {k: v for k, v in json.loads(Path("cdk.json").read_text())["context"].items() if k.startswith("@")}
CDK_CONTEXT["siteDir"] = "tests/fixtures/site"  # a stand-in app, so tests don't need a frontend build


ACCOUNT = "123456789012"  # the docs example account


@functools.cache
def _synthesized(account: str | None) -> tuple[NewsStack, Template]:
    """Synthesizing is the slow part of these tests, so build each variant once."""
    app = cdk.App(context=CDK_CONTEXT)
    stack = NewsStack(app, "News", env=cdk.Environment(account=account, region="us-east-2"))
    cdk.Aspects.of(app).add(AwsSolutionsChecks())
    return stack, Template.from_stack(stack)


@pytest.mark.parametrize("account", [ACCOUNT, None])  # None: CI synth without AWS credentials
def test_no_cdk_nag_findings(account: str | None) -> None:
    stack, _ = _synthesized(account)  # synthesizing runs the aspects
    annotations = Annotations.from_stack(stack)
    assert annotations.find_error("*", Match.string_like_regexp("AwsSolutions-.*")) == []
    assert annotations.find_warning("*", Match.string_like_regexp("AwsSolutions-.*")) == []


def test_buckets_are_private() -> None:
    template = _synthesized(ACCOUNT)[1]
    buckets = template.find_resources("AWS::S3::Bucket")
    assert len(buckets) == 2
    for bucket in buckets.values():
        assert bucket["Properties"]["PublicAccessBlockConfiguration"] == {
            "BlockPublicAcls": True,
            "BlockPublicPolicy": True,
            "IgnorePublicAcls": True,
            "RestrictPublicBuckets": True,
        }


def test_ingest_runs_on_a_schedule() -> None:
    template = _synthesized(ACCOUNT)[1]
    # every 15 minutes by day, every 30 overnight (06:00-11:59 UTC is midnight to 5:59 AM Chicago standard time)
    template.has_resource_properties("AWS::Events::Rule", {"ScheduleExpression": "cron(0/15 0-5,12-23 * * ? *)"})
    template.has_resource_properties("AWS::Events::Rule", {"ScheduleExpression": "cron(0/30 6-11 * * ? *)"})
    # quotes every 5 minutes while an exchange may be open (US from 4 AM Eastern), weekdays only, each slot by one rule only
    for hours in ("3-7", "8-21"):
        template.has_resource_properties(
            "AWS::Events::Rule", {"ScheduleExpression": f"cron(0/5 {hours} ? * MON-FRI *)", "Targets": Match.any_value()}
        )


def test_data_bucket_is_retained_and_site_bucket_is_not() -> None:
    template = _synthesized(ACCOUNT)[1]
    policies = {r["DeletionPolicy"] for r in template.find_resources("AWS::S3::Bucket").values()}
    assert policies == {"Retain", "Delete"}  # feed JSON survives a replace; the site bucket is rebuilt from the app


def test_data_is_cached_briefly_and_assets_are_immutable() -> None:
    template = _synthesized(ACCOUNT)[1]
    template.has_resource_properties(
        "AWS::CloudFront::CachePolicy",
        {"CachePolicyConfig": Match.object_like({"DefaultTTL": 120, "MaxTTL": 300})},
    )
    immutable = json.dumps(template.find_resources("AWS::CloudFront::ResponseHeadersPolicy"))
    assert "public, max-age=31536000, immutable" in immutable
    assert immutable.count('"no-cache"') == 1  # index.html and data revalidate, /assets/* does not


def test_csp_allows_a_service_worker_but_no_inline_styles() -> None:
    template = _synthesized(ACCOUNT)[1]
    csp = json.dumps(template.find_resources("AWS::CloudFront::ResponseHeadersPolicy"))
    assert "worker-src 'self'" in csp
    assert "unsafe-inline" not in csp


def test_manifest_is_deployed_separately_with_its_content_type() -> None:
    template = _synthesized(ACCOUNT)[1]
    deployments = template.find_resources("Custom::CDKBucketDeployment")
    assert len(deployments) == 2
    site = next(v["Properties"] for k, v in deployments.items() if k.startswith("DeploySite"))
    manifest = next(v["Properties"] for k, v in deployments.items() if k.startswith("DeployManifest"))
    assert "manifest.webmanifest" in site["Exclude"]  # not uploaded (or pruned) by the site deployment
    assert "content-type" not in site.get("SystemMetadata", {})
    assert manifest["Include"] == ["manifest.webmanifest"]
    assert manifest["SystemMetadata"]["content-type"] == "application/manifest+json"
    assert manifest["Prune"] is False
    assert "DistributionId" not in site  # a single /* invalidation, from the manifest deployment
    assert "DistributionId" in manifest


def test_no_log_group_keeps_logs_longer_than_14_days() -> None:
    """Every log group the stack makes expires within two weeks, including the bucket-deployment helper's."""
    groups = _synthesized(ACCOUNT)[1].find_resources("AWS::Logs::LogGroup")
    assert groups
    for logical_id, res in groups.items():
        assert res["Properties"].get("RetentionInDays", 10**6) <= 14, f"{logical_id} keeps logs too long"
    resources = _synthesized(ACCOUNT)[1].to_json()["Resources"]
    # The auto-delete helper has no log-group option in CDK; its tiny group is limited by hand.
    for logical_id, res in resources.items():
        if res["Type"] == "AWS::Lambda::Function" and not logical_id.startswith("CustomS3AutoDeleteObjects"):
            group = res["Properties"].get("LoggingConfig", {}).get("LogGroup")
            assert group, f"{logical_id} has no explicit log group, so Lambda would make one that never expires"


def test_ingest_reads_only_the_location_parameter_and_logs_for_a_week() -> None:
    template = _synthesized(ACCOUNT)[1]
    template.has_resource_properties("AWS::Logs::LogGroup", {"RetentionInDays": 7})
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {"Environment": {"Variables": Match.object_like({"LOCATION_PARAM": "/news/location"})}},
    )
    policies = json.dumps(template.find_resources("AWS::IAM::Policy"))
    assert '"ssm:GetParameter"' in policies
    assert "parameter/news/location" in policies
    assert "ssm:*" not in policies


def _deploy_role_template() -> tuple[DeployRoleStack, Template]:
    app = cdk.App(context=CDK_CONTEXT)
    stack = DeployRoleStack(app, "NewsDeployRole", env=cdk.Environment(account=ACCOUNT, region="us-east-2"))
    cdk.Aspects.of(app).add(AwsSolutionsChecks())
    return stack, Template.from_stack(stack)


def test_deploy_role_passes_cdk_nag() -> None:
    stack, _ = _deploy_role_template()
    annotations = Annotations.from_stack(stack)
    assert annotations.find_error("*", Match.string_like_regexp("AwsSolutions-.*")) == []
    assert annotations.find_warning("*", Match.string_like_regexp("AwsSolutions-.*")) == []


def test_deploy_role_trusts_only_main_of_this_repo_and_only_assumes_bootstrap_roles() -> None:
    template = _deploy_role_template()[1]
    trust = json.dumps(template.find_resources("AWS::IAM::Role"))
    assert f"{GITHUB_SUBJECT_PREFIX}:ref:refs/heads/main" in trust
    template.has_resource_properties(
        "AWS::IAM::Role",
        {
            "AssumeRolePolicyDocument": Match.object_like(
                {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Condition": {
                                        "StringEquals": Match.object_like(
                                            {"token.actions.githubusercontent.com:aud": "sts.amazonaws.com"}
                                        )
                                    }
                                }
                            )
                        ]
                    )
                }
            )
        },
    )
    assert "*" not in json.dumps(template.find_resources("AWS::IAM::Policy"))  # no wildcards anywhere in the permissions
    template.has_resource_properties(
        "AWS::IAM::Policy",
        {
            "PolicyDocument": {
                "Statement": [
                    {
                        "Action": "sts:AssumeRole",
                        "Effect": "Allow",
                        "Resource": Match.array_with(
                            [Match.string_like_regexp(r"role/cdk-hnb659fds-deploy-role-123456789012-us-east-2$")]
                        ),
                    }
                ],
                "Version": "2012-10-17",
            }
        },
    )


TAGGABLE = {
    "AWS::S3::Bucket",
    "AWS::Lambda::Function",
    "AWS::IAM::Role",
    "AWS::CloudFront::Distribution",
    "AWS::Logs::LogGroup",
    "AWS::Events::Rule",
    "AWS::IAM::OIDCProvider",
    "AWS::SSM::Parameter",
}
UNTAGGABLE_HELPER = "CustomS3AutoDeleteObjectsCustomResourceProvider"  # a raw CfnResource the Tags aspect does not reach


def test_app_tags_reach_every_taggable_resource() -> None:
    """The tags from infra.tags (which app.py applies) land on every taggable resource in both stacks."""
    app = cdk.App(context=CDK_CONTEXT)
    env = cdk.Environment(account=ACCOUNT, region="us-east-2")
    stacks = [NewsStack(app, "News", env=env), DeployRoleStack(app, "Role", env=env)]
    for key, value in APP_TAGS.items():
        cdk.Tags.of(app).add(key, value)
    for stack in stacks:
        for logical_id, res in Template.from_stack(stack).to_json()["Resources"].items():
            if logical_id.startswith(UNTAGGABLE_HELPER):
                continue
            has_tags_property = "Tags" in res.get("Properties", {})
            assert has_tags_property or res["Type"] not in TAGGABLE, f"{stack.stack_name}/{logical_id} is not tagged"
            if has_tags_property:
                tags = {t["Key"]: t["Value"] for t in res["Properties"]["Tags"]}
                assert APP_TAGS.items() <= tags.items(), f"{stack.stack_name}/{logical_id} lacks the app tags"


def test_a_failed_ingest_run_rings_the_shared_alert_topic_once_per_quarter_hour() -> None:
    template = _synthesized(ACCOUNT)[1]
    alarms = template.find_resources("AWS::CloudWatch::Alarm")
    assert len(alarms) == 1  # only the ingest alarm: each standard alarm past the 10 free ones costs money
    template.has_resource_properties(
        "AWS::CloudWatch::Alarm",
        {
            "MetricName": "Errors",
            "Namespace": "AWS/Lambda",
            "Statistic": "Sum",
            "Period": 900,
            "EvaluationPeriods": 1,
            "Threshold": 1,
            "ComparisonOperator": "GreaterThanOrEqualToThreshold",
            "TreatMissingData": "notBreaching",
            "AlarmActions": [f"arn:aws:sns:us-east-2:{ACCOUNT}:ComedTopic"],
            "OKActions": [f"arn:aws:sns:us-east-2:{ACCOUNT}:ComedTopic"],
            "Dimensions": [{"Name": "FunctionName", "Value": Match.any_value()}],
        },
    )
    assert ACCOUNT not in json.dumps(Path("infra/stack.py").read_text())  # the account comes from the environment


def test_a_failed_ingest_is_not_retried_by_lambda() -> None:
    template = _synthesized(ACCOUNT)[1]
    template.has_resource_properties("AWS::Lambda::EventInvokeConfig", {"MaximumRetryAttempts": 0})


def test_ingest_can_read_back_only_the_feed_the_watchlist_and_the_private_files() -> None:
    template = _synthesized(ACCOUNT)[1]
    statements = [
        stmt
        for policy in template.find_resources("AWS::IAM::Policy").values()
        for stmt in policy["Properties"]["PolicyDocument"]["Statement"]
        if stmt["Action"] == "s3:GetObject" and "IngestServiceRole" in json.dumps(policy["Properties"]["Roles"])
    ]
    assert len(statements) == 1 or len({json.dumps(x, sort_keys=True) for x in statements}) == len(statements)
    keys = sorted(
        r["Fn::Join"][1][-1]
        for stmt in statements
        for r in (stmt["Resource"] if isinstance(stmt["Resource"], list) else [stmt["Resource"]])
    )
    # bucket ARN + exact keys; the wildcards are the private earnings, push-state and quotes files, whose names are hashes of a
    # secret unknown at deploy time, and the public story pictures (img/*, read back to classify them). onthisday.json must be
    # here: without it every run was denied and the file never rebuilt.
    assert keys == [
        "/data/earn-*",
        "/data/feed.json",
        "/data/img/*",
        "/data/kernel.json",
        "/data/onthisday.json",
        "/data/push-*",
        "/data/schedule.json",
        "/data/scores.json",
        "/data/watch-*",
        "/data/weather.json",
        "/private/watchlist.json",
    ]


def test_ingest_can_read_exactly_the_location_and_the_finnhub_parameters() -> None:
    template = _synthesized(ACCOUNT)[1]
    ssm = [
        stmt
        for policy in template.find_resources("AWS::IAM::Policy").values()
        for stmt in policy["Properties"]["PolicyDocument"]["Statement"]
        if stmt["Action"] == "ssm:GetParameter" and "finnhub" in json.dumps(stmt["Resource"])
    ]
    assert len(ssm) == 1  # one statement, one action, no wildcard in the parameter name
    assert "*" not in json.dumps(ssm[0]["Resource"]).replace("parameter/portfolio-tracker/finnhub-api-key", "")
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {"Environment": {"Variables": Match.object_like({"FINNHUB_PARAM": "/portfolio-tracker/finnhub-api-key"})}},
    )


def test_ingest_reads_the_local_feeds_parameter_named_by_an_env_var_and_only_that_one() -> None:
    template = _synthesized(ACCOUNT)[1]
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {"Environment": {"Variables": Match.object_like({"LOCAL_FEEDS_PARAM": "/news/local-feeds"})}},
    )
    arns = [
        arn
        for policy in template.find_resources("AWS::IAM::Policy").values()
        for stmt in policy["Properties"]["PolicyDocument"]["Statement"]
        if stmt["Action"] == "ssm:GetParameter"  # CDK merges statements, so only the one action and exact ARNs are checked
        for arn in (stmt["Resource"] if isinstance(stmt["Resource"], list) else [stmt["Resource"]])
        if isinstance(arn, str) and "local-feeds" in arn
    ]
    assert len(arns) == 1 and arns[0].endswith(":parameter/news/local-feeds")  # the exact name: no wildcard
    assert '"ssm:*"' not in json.dumps(template.find_resources("AWS::IAM::Policy"))


def test_ingest_can_read_exactly_the_two_push_parameters_with_no_wildcard() -> None:
    template = _synthesized(ACCOUNT)[1]
    resources = sorted(
        arn.split(":parameter")[1]
        for policy in template.find_resources("AWS::IAM::Policy").values()
        for stmt in policy["Properties"]["PolicyDocument"]["Statement"]
        if stmt["Action"] == "ssm:GetParameter"
        for arn in (stmt["Resource"] if isinstance(stmt["Resource"], list) else [stmt["Resource"]])
        if isinstance(arn, str)
    )
    # statements are merged by CDK, so this is every parameter any function can read: location (both), the optional local feeds
    # (the ingest only), the two push ones, Finnhub
    assert resources == sorted(
        [
            "/news/local-feeds",
            "/news/location",
            "/news/location",
            "/news/push/registration",
            "/news/push/vapid-private-key",
            "/portfolio-tracker/finnhub-api-key",
        ]
    )
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "Environment": {
                "Variables": Match.object_like(
                    {"PUSH_KEY_PARAM": "/news/push/vapid-private-key", "PUSH_REG_PARAM": "/news/push/registration"}
                )
            }
        },
    )


def test_headers_policy_has_permissions_policy_and_no_remote_images() -> None:
    template = _synthesized(ACCOUNT)[1]
    for policy in template.find_resources("AWS::CloudFront::ResponseHeadersPolicy").values():
        config = policy["Properties"]["ResponseHeadersPolicyConfig"]
        assert "img-src 'self';" in config["SecurityHeadersConfig"]["ContentSecurityPolicy"]["ContentSecurityPolicy"]
        names = {h["Header"] for h in config["CustomHeadersConfig"]["Items"]}
        assert {"Permissions-Policy", "Cross-Origin-Opener-Policy"} <= names


def test_story_pictures_expire_and_are_cached_long() -> None:
    assert EXPIRY_DAYS == IMAGE_DAYS  # the ingest names a picture only while it is safely younger than the bucket keeps it
    template = _synthesized(ACCOUNT)[1]
    template.has_resource_properties(
        "AWS::S3::Bucket",
        {
            "LifecycleConfiguration": {
                "Rules": [Match.object_like({"Prefix": "data/img/", "ExpirationInDays": EXPIRY_DAYS, "Status": "Enabled"})]
            }
        },
    )
    template.has_resource_properties(
        "AWS::CloudFront::Distribution",
        {
            "DistributionConfig": Match.object_like(
                {"CacheBehaviors": Match.array_with([Match.object_like({"PathPattern": "/data/img/*"})])}
            )
        },
    )
    csp = json.dumps(template.find_resources("AWS::CloudFront::ResponseHeadersPolicy"))
    assert "img-src 'self';" in csp  # pictures are our own copies; no publisher host is ever allowed


def test_watchlist_endpoint_is_behind_cloudfront_and_cannot_be_cached() -> None:
    template = _synthesized(ACCOUNT)[1]
    template.has_resource_properties("AWS::Lambda::Url", {"AuthType": "NONE"})  # the secret key is the credential
    template.has_resource_properties("AWS::Lambda::Function", {"ReservedConcurrentExecutions": 1})
    behaviors = next(iter(template.find_resources("AWS::CloudFront::Distribution").values()))["Properties"]["DistributionConfig"]
    api = next(b for b in behaviors["CacheBehaviors"] if b["PathPattern"] == "/api/*")
    assert api["ViewerProtocolPolicy"] == "https-only" and "POST" in api["AllowedMethods"]
    policies = json.dumps(template.find_resources("AWS::IAM::Policy"))
    assert "private/watchlist.json" in policies and "lambda:InvokeFunction" in policies


def test_both_functions_may_list_the_data_bucket_so_a_missing_watchlist_is_not_access_denied() -> None:
    template = _synthesized(ACCOUNT)[1]
    policies = json.dumps(template.find_resources("AWS::IAM::Policy"))
    assert policies.count('"s3:ListBucket"') == 2


def _statements(template: Template, role_prefix: str) -> list[dict]:
    out: list[dict] = []
    for res in template.find_resources("AWS::IAM::Policy").values():
        if role_prefix in json.dumps(res["Properties"]["Roles"]):
            out += res["Properties"]["PolicyDocument"]["Statement"]
    return out


def test_ingest_runs_one_at_a_time_and_drops_an_async_event_that_waited_a_minute() -> None:
    template = _synthesized(ACCOUNT)[1]
    ingest = next(r for n, r in template.find_resources("AWS::Lambda::Function").items() if n.startswith("Ingest"))
    assert ingest["Properties"]["ReservedConcurrentExecutions"] == 1
    template.has_resource_properties(
        "AWS::Lambda::EventInvokeConfig", {"MaximumEventAgeInSeconds": 60, "MaximumRetryAttempts": 0}
    )


def test_the_endpoint_may_read_only_the_feed_and_touch_only_the_counter() -> None:
    template = _synthesized(ACCOUNT)[1]
    statements = _statements(template, "WatchlistApi")
    reads = [s for s in statements if s["Action"] == "s3:GetObject"]
    writes = [s for s in statements if s["Action"] == "s3:PutObject"]
    assert any(len(s["Resource"]) == 2 if isinstance(s["Resource"], list) else False for s in reads)
    flat = json.dumps(reads + writes)
    assert "/data/feed.json" in flat and "/data/fetch-*" in flat
    assert "/data/*" not in flat.replace("/data/fetch-*", "")  # no broad data/ access
    assert sum("/data/fetch-*" in json.dumps(s["Resource"]) for s in writes) == 1
