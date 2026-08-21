# deny-unencrypted-storage

**What it denies:** Creating RDS instances without storage encryption,
creating unencrypted EBS volumes, and creating publicly accessible RDS
instances.

**What developers should do instead:** Always set `storage_encrypted=True`
(RDS) and `encrypted=True` (EBS) — use the org KMS CMK where one exists for
the account. Databases live in private subnets; access goes through SSM
Session Manager port forwarding, never a public endpoint.

**Applies to:** all OUs.
