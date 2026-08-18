# Golden Pattern: Secure Static Website (SAMPLE — replace with your real modules)

Org-approved pattern for public static content. CloudFront + private S3 with
Origin Access Control. Direct public buckets are prohibited (Encryption
Standard §4.3).

Mandatory conventions shown here apply to ALL generated code: KMS CMK
encryption, Block Public Access, TLS-only bucket policy, and the three
mandatory tags (owner, cost-center, data-classification).

```python
# CDK v2 (Python) — CPE golden pattern: static website
from aws_cdk import (
    Stack, RemovalPolicy, Tags,
    aws_s3 as s3, aws_kms as kms,
    aws_cloudfront as cloudfront,
    aws_cloudfront_origins as origins,
)
from constructs import Construct


class StaticSiteStack(Stack):
    def __init__(self, scope: Construct, cid: str, **kwargs) -> None:
        super().__init__(scope, cid, **kwargs)

        key = kms.Key(self, "SiteKey", enable_key_rotation=True)

        bucket = s3.Bucket(
            self, "SiteBucket",
            encryption=s3.BucketEncryption.KMS,
            encryption_key=key,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,                      # TLS-only bucket policy
            versioned=True,
            removal_policy=RemovalPolicy.RETAIN,
        )

        cloudfront.Distribution(
            self, "SiteCdn",
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(bucket),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
            ),
            minimum_protocol_version=cloudfront.SecurityPolicyProtocol.TLS_V1_2_2021,
        )

        # Mandatory org tags — REQUIRED on every stack
        Tags.of(self).add("owner", "TEAM-EMAIL-HERE")
        Tags.of(self).add("cost-center", "CC-0000")
        Tags.of(self).add("data-classification", "public")
```
