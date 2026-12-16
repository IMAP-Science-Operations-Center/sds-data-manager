"""Cron job to archive ialirt cdf."""

from aws_cdk import Duration, RemovalPolicy, aws_s3
from aws_cdk import aws_dynamodb as ddb
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from constructs import Construct


class IalirtArchiveConstruct(Construct):
    """Construct for ialirt archive."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        table: ddb.Table,
        ialirt_bucket: aws_s3.Bucket,
        function_name: str,
        dockerfile: str,
        prefix: str,
        schedule: events.Schedule,
        docker_path: str = "sds_data_manager/lambda_code",
        **kwargs,
    ) -> None:
        """Create ialirt cdf archive resources.

        Parameters
        ----------
        scope : Construct
            Parent construct.
        construct_id : str
            A unique string identifier for this construct.
        table : ddb.Table
            The DynamoDB table to archive.
        ialirt_bucket : aws_s3.Bucket
            The I-ALiRT bucket the CDFs are written to.
        function_name : str
            Name of the Lambda function.
        dockerfile : str
            Path to the Dockerfile, relative to docker_path.
        prefix : str
            S3 prefix the Lambda can read and write, e.g. "archive/".
        schedule : events.Schedule
            When to run the Lambda daily.
        docker_path : str
            Base directory for the Dockerfile.
        kwargs : dict
            Keyword arguments.

        """
        super().__init__(scope, construct_id, **kwargs)

        # Create Lambda Function
        ialirt_archive_lambda = self.create_archive_lambda(
            ialirt_bucket, table, function_name, dockerfile, prefix, docker_path
        )
        self.create_event_rule(ialirt_archive_lambda, schedule)

    def create_archive_lambda(
        self,
        ialirt_bucket: aws_s3.Bucket,
        table: ddb.Table,
        function_name: str,
        dockerfile: str,
        prefix: str,
        docker_path: str,
    ) -> lambda_.DockerImageFunction:
        """Create and return the Lambda function."""
        lambda_role = iam.Role(
            self,
            "IalirtArchiveConstructRole",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                ),
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "AmazonDynamoDBFullAccess"
                ),
            ],
        )

        # Lambda function
        ialirt_archive_lambda = lambda_.DockerImageFunction(
            self,
            id="IalirtArchiveLambda",
            code=lambda_.DockerImageCode.from_image_asset(
                docker_path,
                file=dockerfile,
            ),
            function_name=function_name,
            timeout=Duration.minutes(15),
            memory_size=2048,
            role=lambda_role,
            environment={
                "TABLE": table.table_name,
                "S3_BUCKET": ialirt_bucket.bucket_name,
            },
        )

        table.grant_read_data(ialirt_archive_lambda)
        # Read access lets the Lambda check for CDFs that already exist.
        ialirt_bucket.grant_read(ialirt_archive_lambda, f"{prefix}*")
        ialirt_bucket.grant_put(ialirt_archive_lambda, f"{prefix}*")

        # The resource is deleted when the stack is deleted.
        ialirt_archive_lambda.apply_removal_policy(RemovalPolicy.DESTROY)

        return ialirt_archive_lambda

    def create_event_rule(
        self,
        ialirt_archive_lambda: lambda_.DockerImageFunction,
        schedule: events.Schedule,
    ) -> None:
        """Create the event rule to trigger Lambda once per day."""
        rule = events.Rule(self, "IalirtDailyQueryRule", schedule=schedule)
        rule.add_target(targets.LambdaFunction(ialirt_archive_lambda))
