#!/usr/bin/env python3

import datetime as dt
import os
import shutil
import time

import aws_cdk
import cdk_monitoring_constructs
import requests
import yaml
from aws_cdk import (
    aws_apigateway as apig,
)
from aws_cdk import (
    aws_certificatemanager as acm,
)
from aws_cdk import (
    aws_cloudfront as cloudfront,
)
from aws_cdk import (
    aws_cloudfront_origins as cloudfront_origins,
)
from aws_cdk import (
    aws_cloudwatch as cloudwatch,
)
from aws_cdk import (
    aws_iam,
)
from aws_cdk import (
    aws_lambda as lambda_,
)
from aws_cdk import (
    aws_logs as logs,
)
from aws_cdk import (
    aws_s3 as s3,
)
from aws_cdk import (
    aws_s3_deployment as s3_deployment,
)
from aws_cdk import (
    aws_secretsmanager as secretsmanager,
)
from aws_cdk import (
    aws_sns as sns,
)
from jinja2 import Environment, FileSystemLoader, select_autoescape

invalidation_code = """
import os
import boto3

def invalidate_cloudfront_distribution(_, _2):
   client = boto3.client('cloudfront')

   response = client.create_invalidation(
       DistributionId=os.environ['DISTRIBUTION_ID'],
       InvalidationBatch={{
           'Paths': {{
               'Quantity': 1,
               'Items': ['/*']
           }},
           'CallerReference': "{t}"
       }}
   )

""".format(t=time.time())

S3_GENERATED_PREFIX = "generated/"

app = aws_cdk.App()


class BGToolsStack(aws_cdk.Stack):
    def __init__(self, scope, id_, **kwargs):
        with open("config.yaml") as f:
            self.config = yaml.safe_load(f)

        # protect production stacks from accidental deletion
        kwargs["termination_protection"] = self.config.get("TERMINATION_PROTECTION")

        assert "CERTIFICATE_ARN" in self.config, (
            "Need CERTIFICATE_ARN specified in config.json"
        )

        self.stage = self.config["STAGE"]
        self.stackname = f"{id_}-{self.stage}"
        self.domain = self.config["DOMAIN"]

        super().__init__(scope, self.stackname, **kwargs)

        aws_cdk.Tags.of(self).add("id", id_)
        aws_cdk.Tags.of(self).add("stackname", self.stackname)

        alarm_topic = sns.Topic.from_topic_arn(
            self,
            "AlarmTopic",
            self.format_arn(service="sns", resource="Default_CloudWatch_Alarms_Topic"),
        )
        monitoring_facade = cdk_monitoring_constructs.MonitoringFacade(
            self,
            "BGToolsMonitoringFacade",
            alarm_factory_defaults=cdk_monitoring_constructs.AlarmFactoryDefaults(
                actions_enabled=True,
                alarm_name_prefix=self.stackname,
                action=cdk_monitoring_constructs.SnsAlarmActionStrategy(
                    on_alarm_topic=alarm_topic, on_ok_topic=alarm_topic
                ),
            ),
            dashboard_factory=cdk_monitoring_constructs.DefaultDashboardFactory(
                self,
                "DashboardFactory",
                dashboard_name_prefix=f"{self.stackname}-dashboard",
            ),
        )

        self.lambda_dir = "assets/lambda"
        os.makedirs(
            os.path.join(self.lambda_dir, "templates", "generated"), exist_ok=True
        )

        local_fonts = self.config.get(
            "FONT_DIR",
        )
        if local_fonts:
            print(f"Copying local fonts in {local_fonts} to lambda directory")
            shutil.copytree(
                local_fonts,
                os.path.join(self.lambda_dir, "local_fonts"),
                dirs_exist_ok=True,
            )

        # ask for release notes rendered (and sanitized) as HTML by github
        headers = {"Accept": "application/vnd.github.html+json"}
        # Anonymous requests from shared CI runners are often rate limited
        if token := os.environ.get("GH_TOKEN"):
            headers["Authorization"] = f"Bearer {token}"
        r = requests.get(
            "https://api.github.com/repos/sumpfork/dominiontabs/releases",
            headers=headers,
        )
        r.raise_for_status()
        changelog = r.json()
        changelog = [
            {
                "url": ch["html_url"],
                "date": dt.datetime.strptime(
                    ch["published_at"][:10], "%Y-%m-%d"
                ).date(),
                "name": ch["name"],
                "tag": ch["tag_name"],
                "description": ch["body_html"],
            }
            for ch in changelog
        ]

        env = Environment(
            loader=FileSystemLoader("templates"), autoescape=select_autoescape(["html"])
        )
        t = env.get_template("changelog.html.j2")
        generated_template_path = os.path.join(
            self.lambda_dir, "templates", "generated"
        )
        shutil.rmtree(generated_template_path)
        os.mkdir(generated_template_path)

        with open(
            os.path.join(generated_template_path, "changelog.html"),
            "w",
        ) as f:
            f.write(t.render(changelog=changelog))

        static_website_bucket = s3.Bucket(
            self,
            "Dominion Divider Generator Site",
            removal_policy=aws_cdk.RemovalPolicy.DESTROY,
            auto_delete_objects=True,
            lifecycle_rules=[
                s3.LifecycleRule(
                    expiration=aws_cdk.Duration.days(1), prefix=S3_GENERATED_PREFIX
                )
            ],
        )
        monitoring_facade.monitor_s3_bucket(bucket=static_website_bucket)

        cf_static_dist = cloudfront.Distribution(
            self,
            "StaticCloudfrontDist",
            default_behavior=cloudfront.BehaviorOptions(
                origin=cloudfront_origins.S3BucketOrigin.with_origin_access_control(
                    static_website_bucket
                )
            ),
        )
        monitoring_facade.monitor_cloud_front_distribution(distribution=cf_static_dist)

        s3_deployment.BucketDeployment(
            self,
            "Static Files Deployment",
            sources=[s3_deployment.Source.asset("./static")],
            destination_bucket=static_website_bucket,
            destination_key_prefix="static",
            distribution=cf_static_dist,
            distribution_paths=["/*"],
        )

        ca_token = self.config.get("CA_TOKEN")
        is_prod = self.stage == "prod"
        max_concurrency = self.config.get(
            "LAMBDA_MAX_CONCURRENCY", 50 if is_prod else 20
        )

        secret_key = secretsmanager.Secret(
            self,
            "FlaskSecretKey",
            description=f"Signs the session cookies of {self.domain}",
            generate_secret_string=secretsmanager.SecretStringGenerator(
                password_length=64, exclude_punctuation=True
            ),
        )

        flask_app = lambda_.DockerImageFunction(
            self,
            "DominionDividersDockerFlaskApp",
            code=lambda_.DockerImageCode.from_image_asset(
                "assets/lambda",
                build_args={"CA_TOKEN": ca_token} if ca_token else None,
                platform=aws_cdk.aws_ecr_assets.Platform.LINUX_ARM64,
            ),
            environment={
                "STATIC_WEB_URL": f"https://{cf_static_dist.domain_name}",
                # Only a reference in the template, CloudFormation fills in the value
                "FLASK_SECRET_KEY": secret_key.secret_value.unsafe_unwrap(),
                "GA_CONFIG": self.config.get("GA_CONFIG", ""),
                "LOG_LEVEL": self.config.get("LOG_LEVEL", "INFO"),
                "FONT_DIR": self.config.get("FONT_DIR", ""),
                "OUTPUT_BUCKET": static_website_bucket.bucket_name,
                "OUTPUT_PREFIX": S3_GENERATED_PREFIX,
                "OUTPUT_URL_PREFIX": f"{static_website_bucket.s3_url_for_object('generated/')}",
            },
            timeout=aws_cdk.Duration.seconds(60),
            architecture=lambda_.Architecture.ARM_64,
            memory_size=self.config.get("LAMBDA_MEMORY_SIZE", 4096),
            # Bounds the lambda bill if the site is flooded with requests
            reserved_concurrent_executions=max_concurrency,
            log_group=logs.LogGroup(
                self,
                "FlaskAppLogs",
                retention=logs.RetentionDays.ONE_MONTH,
                removal_policy=aws_cdk.RemovalPolicy.DESTROY,
            ),
        )
        static_website_bucket.grant_put(flask_app, f"{S3_GENERATED_PREFIX}*")
        # Flask turns exceptions into 500 responses, so lambda errors stay at zero
        # and failures are alarmed on at the API gateway instead
        monitoring_facade.monitor_lambda_function(
            lambda_function=flask_app,
            add_concurrent_executions_count_alarm={
                "Warning": cdk_monitoring_constructs.RunningTaskCountThreshold(
                    max_running_tasks=int(max_concurrency * 0.8),
                    period=aws_cdk.Duration.minutes(5),
                    evaluation_periods=1,
                    datapoints_to_alarm=1,
                    treat_missing_data_override=cloudwatch.TreatMissingData.NOT_BREACHING,
                )
            },
        )

        api = apig.LambdaRestApi(
            self,
            "bgtools-api",
            handler=flask_app,
            binary_media_types=["*/*"],
            min_compression_size=aws_cdk.Size.bytes(10e4),
            deploy_options={
                "method_options": {
                    "/*/*": apig.MethodDeploymentOptions(
                        throttling_rate_limit=10, throttling_burst_limit=20
                    )
                },
                "stage_name": self.stage,
            },
        )
        monitoring_facade.monitor_api_gateway(
            api=api,
            api_stage=self.stage,
            add5_xx_fault_count_alarm={
                "Critical": cdk_monitoring_constructs.ErrorCountThreshold(
                    max_error_count=4,
                    period=aws_cdk.Duration.minutes(15),
                    evaluation_periods=1,
                    datapoints_to_alarm=1,
                )
            },
            # Bots alone keep prod busy, so hours without any request mean that it
            # is unreachable. Staging can be legitimately idle.
            add_low_tps_alarm={
                "Critical": cdk_monitoring_constructs.LowTpsThreshold(
                    min_tps=0.5 / 3600,
                    period=aws_cdk.Duration.hours(1),
                    evaluation_periods=3,
                    datapoints_to_alarm=3,
                    treat_missing_data_override=cloudwatch.TreatMissingData.BREACHING,
                )
            }
            if is_prod
            else None,
        )

        cloudfront_distribution = cloudfront.Distribution(
            self,
            "BGToolsCloudfrontDist",
            default_behavior=cloudfront.BehaviorOptions(
                origin=cloudfront_origins.HttpOrigin(
                    aws_cdk.Fn.select(2, aws_cdk.Fn.split("/", api.url)),
                    origin_path=aws_cdk.Fn.join(
                        "", ["/", aws_cdk.Fn.select(3, aws_cdk.Fn.split("/", api.url))]
                    ),
                ),
                origin_request_policy=cloudfront.OriginRequestPolicy(
                    self,
                    f"OriginRequestPolicy-{self.stackname}",
                    cookie_behavior=cloudfront.OriginRequestCookieBehavior.all(),
                ),
                allowed_methods=cloudfront.AllowedMethods.ALLOW_ALL,
            ),
            domain_names=[self.domain],
            certificate=acm.Certificate.from_certificate_arn(
                self,
                "cert",
                self.config["CERTIFICATE_ARN"],
            ),
        )
        monitoring_facade.monitor_cloud_front_distribution(
            distribution=cloudfront_distribution
        )
        invalidation_trigger = aws_cdk.triggers.TriggerFunction(
            self,
            "InvalidationTrigger",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="index.invalidate_cloudfront_distribution",
            code=lambda_.InlineCode(invalidation_code),
            environment={"DISTRIBUTION_ID": cloudfront_distribution.distribution_id},
            timeout=aws_cdk.Duration.seconds(30),
            architecture=lambda_.Architecture.ARM_64,
        )
        invalidation_trigger.execute_after(cloudfront_distribution)
        invalidation_trigger.role.add_to_policy(
            aws_iam.PolicyStatement(
                resources=[
                    self.format_arn(
                        service="cloudfront",
                        resource="distribution",
                        region="",
                        resource_name=cloudfront_distribution.distribution_id,
                    ),
                ],
                actions=[
                    "cloudfront:CreateInvalidation",
                ],
            )
        )


BGToolsStack(
    app,
    "bgtools",
    env={
        "account": os.environ["CDK_DEFAULT_ACCOUNT"],
        "region": os.environ["CDK_DEFAULT_REGION"],
    },
)
app.synth()
