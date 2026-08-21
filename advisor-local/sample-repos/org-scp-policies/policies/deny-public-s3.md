# deny-public-s3

**What it denies:** Making S3 buckets or objects public via ACLs, and turning
off S3 Block Public Access at the account or bucket level (only the
`CPE-BreakGlass` role may change Block Public Access).

**What developers should do instead:** Serve public content through CloudFront
with Origin Access Control in front of a private bucket. Public bucket
policies and public ACLs will fail with AccessDenied — this is intentional.

**Applies to:** all OUs except `Sandbox-Isolated`.
