# org-scp-policies (sample)

Service Control Policies for the organisation, one policy per pair of files
under `policies/`: the raw SCP JSON and a same-named `.md` plain-English
explanation (the explanation is what AI tooling and humans read first).

Consumed at runtime by the CPE Architecture Advisor via the GitHub MCP server.

| Policy | Effect |
|---|---|
| `deny-public-s3` | No public ACLs; Block Public Access cannot be disabled |
| `deny-unencrypted-storage` | RDS/EBS must be encrypted; RDS never public |
| `region-restriction` | Workloads only in ap-south-1 and us-east-1 |
