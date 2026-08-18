# Data Encryption Standard (SAMPLE — replace with your real policy)

Section 4.1 — Encryption at rest. All data stores (S3, EBS, RDS, DynamoDB,
EFS, Redshift) MUST use encryption at rest with AWS KMS customer-managed keys
(CMKs). AWS-managed keys are permitted only for non-production sandboxes.

Section 4.2 — Encryption in transit. All service-to-service and client-facing
traffic MUST use TLS 1.2 or higher. Plain HTTP listeners are prohibited,
including on internal load balancers.

Section 4.3 — Public data stores. S3 buckets MUST have Block Public Access
enabled at the account level. Public content is served exclusively via
CloudFront with Origin Access Control. Direct public bucket policies are
prohibited and blocked by SCP.

Section 4.4 — Databases. RDS and Aurora instances MUST NOT be publicly
accessible. Access is via private subnets only; developer access goes through
SSM Session Manager port forwarding, never public endpoints or bastion hosts
with open SSH.
