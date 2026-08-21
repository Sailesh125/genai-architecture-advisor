# region-restriction

**What it denies:** Creating regional resources outside the approved regions
`ap-south-1` (primary) and `us-east-1` (DR + global-service dependencies).
Global services (IAM, CloudFront, Route 53, WAF) are exempt.

**What developers should do instead:** Deploy workloads to `ap-south-1` by
default. Multi-region designs use `us-east-1` as the second region. Any other
region requires a CPE exception.

**Applies to:** all OUs.
