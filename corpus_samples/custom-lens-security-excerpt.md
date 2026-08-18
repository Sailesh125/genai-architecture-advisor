# Org Custom Lens — Security Pillar Excerpt (SAMPLE — replace with your lens)

ORGSEC-1: How do you expose workloads to the internet?
Best practice: internet-facing workloads sit behind CloudFront and/or an ALB
with AWS WAF using the org-managed rule group. Direct exposure of EC2, RDS, or
container tasks via public IPs is a HIGH risk finding. API workloads use API
Gateway or ALB with authentication at the edge.

ORGSEC-2: How do you manage secrets?
Best practice: secrets live in AWS Secrets Manager with rotation enabled.
Hardcoded secrets in code, environment variables in plain text, or SSM
parameters without SecureString are HIGH risk findings.

ORGSEC-3: How do you segment networks?
Best practice: three-tier subnet model (public/app/data) per the org landing
zone. Data-tier subnets have no route to an internet gateway. Cross-account
access uses Transit Gateway or PrivateLink, never VPC peering to unknown
accounts.
