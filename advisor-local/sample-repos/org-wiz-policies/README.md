# org-wiz-policies (sample)

Wiz-style cloud security controls for the organisation, as structured YAML in
`controls/wiz-controls.yaml`. Each control has an `id` (cited by the
Architecture Advisor in designs and PRs), a `severity` (critical/high
violations block the advisor's publish step until auto-fixed), a `rule`, and
a `remediation`.

Consumed at runtime by the CPE Architecture Advisor via the GitHub MCP server.
Replace with exports from your real Wiz tenant when ready.
