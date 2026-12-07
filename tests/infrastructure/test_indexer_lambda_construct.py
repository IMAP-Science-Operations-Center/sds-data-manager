"""Test the indexer lambda."""

import pytest
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_rds as rds
from aws_cdk.assertions import Match, Template

from sds_data_manager.constructs.data_bucket_construct import DataBucketConstruct
from sds_data_manager.constructs.database_construct import SdpDatabase
from sds_data_manager.constructs.indexer_lambda_construct import (
    IDEXL0IndexerLambda,
    IndexerLambda,
    SPICEIndexerLambda,
)
from sds_data_manager.constructs.networking_construct import NetworkingConstruct

DATA_ACCESS_URL = "https://api.dev.imap-mission.com"


@pytest.fixture
def template(stack, env, code):
    """Indexer lambda setup."""
    data_bucket = DataBucketConstruct(stack, "indexer-data-bucket", env=env)
    networking_construct = NetworkingConstruct(stack, "Networking")
    rds_size = "SMALL"
    rds_class = "BURSTABLE3"
    rds_storage = 200
    database_construct = SdpDatabase(
        stack,
        "RDS",
        vpc=networking_construct.vpc,
        engine_version=rds.PostgresEngineVersion.VER_15_3,
        instance_size=ec2.InstanceSize[rds_size],
        instance_class=ec2.InstanceClass[rds_class],
        max_allocated_storage=rds_storage,
        username="imap",
        secret_name="sdp-database-creds-rds",  # noqa
        database_name="imapdb",
        code=code,
        layers=[],
    )
    # The indexers look up pointing times through the SDC API, so they run in
    # subnets with internet access, as the stack builder sets them up.
    egress_subnets = ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS)
    IndexerLambda(
        stack,
        "indexer-lambda",
        code=code,
        db_secret_name="test-secrets",  # noqa
        vpc=networking_construct.vpc,
        vpc_subnets=egress_subnets,
        rds_security_group=database_construct.rds_security_group,
        data_bucket=data_bucket.data_bucket,
        layers=[],
        data_access_url=DATA_ACCESS_URL,
    )
    IDEXL0IndexerLambda(
        stack,
        "idex-indexer-lambda",
        db_secret_name="test-secrets",  # noqa
        vpc=networking_construct.vpc,
        vpc_subnets=egress_subnets,
        rds_security_group=database_construct.rds_security_group,
        data_bucket=data_bucket.data_bucket,
        data_access_url=DATA_ACCESS_URL,
    )

    template = Template.from_stack(stack)
    return template


def test_indexer_role(template):
    """Ensure the template has appropriate IAM roles."""
    template.resource_count_is("AWS::IAM::Role", 6)
    # 4 for RDS stack + 1 for indexer lambda + 1 for idex indexer lambda
    template.resource_count_is("AWS::Lambda::Function", 5)


@pytest.mark.parametrize("function_name", ["file-indexer", "idex-l0-file-indexer"])
def test_indexers_use_their_environments_api(template, function_name):
    """Both indexers get the API URL that coverage lookups go to."""
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "FunctionName": function_name,
            "Environment": {
                "Variables": Match.object_like(
                    {"IMAP_DATA_ACCESS_URL": DATA_ACCESS_URL}
                )
            },
        },
    )


@pytest.fixture
def coverage_template(stack, env, code):
    """Build the SPICE indexer."""
    data_bucket = DataBucketConstruct(stack, "coverage-data-bucket", env=env)
    vpc = NetworkingConstruct(stack, "Networking").vpc
    rds_security_group = ec2.SecurityGroup(stack, "RdsSecurityGroup", vpc=vpc)
    SPICEIndexerLambda(
        stack,
        "spice-indexer-lambda",
        code=code,
        db_secret_name="test-secrets",  # noqa
        env=env,
        vpc=vpc,
        layers=[],
        rds_security_group=rds_security_group,
        data_bucket=data_bucket.data_bucket,
        data_access_url=DATA_ACCESS_URL,
    )
    return Template.from_stack(stack)


def test_spice_indexer_uses_its_environments_api(coverage_template):
    """The SPICE indexer gets the API URL that coverage lookups go to."""
    coverage_template.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "FunctionName": "spice-file-indexer",
            "Environment": {
                "Variables": Match.object_like(
                    {"IMAP_DATA_ACCESS_URL": DATA_ACCESS_URL}
                )
            },
        },
    )


def test_spice_indexer_has_time_to_fill_coverage(coverage_template):
    """The SPICE indexer can run for 15 minutes, to fill waiting coverage."""
    coverage_template.has_resource_properties(
        "AWS::Lambda::Function",
        {"FunctionName": "spice-file-indexer", "Timeout": 900},
    )
