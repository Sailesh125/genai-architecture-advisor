// AgentCore Policy (Cedar) — deterministic authorization for the advisor's
// GitHub tool calls, enforced at the AgentCore Gateway boundary.
// Docs: https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy-getting-started.html
//
// Applies when MCP traffic is routed through an AgentCore Gateway with a
// Policy Engine attached in ENFORCE mode (default-deny: anything not
// permitted below is blocked — including every delete_* / merge_* tool,
// no matter what the model tries).
//
// Replace <GATEWAY_ARN> with your Gateway ARN after it is created
// (two-phase: deploy gateway first, then attach policies).

// Read-only access to policy and target repositories.
permit(principal,
  action == AgentCore::Action::"GitHubTarget___get_file_contents",
  resource == AgentCore::Gateway::"<GATEWAY_ARN>");

// Branch creation — only advisor/* branches.
permit(principal,
  action == AgentCore::Action::"GitHubTarget___create_branch",
  resource == AgentCore::Gateway::"<GATEWAY_ARN>")
when { context.input.branch like "advisor/*" };

// File pushes — only to advisor/* branches or the main branch of a
// freshly created advisor-* repo.
permit(principal,
  action == AgentCore::Action::"GitHubTarget___push_files",
  resource == AgentCore::Gateway::"<GATEWAY_ARN>")
when {
  context.input.branch like "advisor/*" ||
  context.input.repo like "advisor-*"
};

// Pull requests — never merging, only opening.
permit(principal,
  action == AgentCore::Action::"GitHubTarget___create_pull_request",
  resource == AgentCore::Gateway::"<GATEWAY_ARN>");

// New repositories — only private, only advisor-* names.
permit(principal,
  action == AgentCore::Action::"GitHubTarget___create_repository",
  resource == AgentCore::Gateway::"<GATEWAY_ARN>")
when {
  context.input.name like "advisor-*" &&
  context.input.private == true
};

// AWS Knowledge MCP — read-only documentation search/read.
permit(principal,
  action == AgentCore::Action::"AwsKnowledgeTarget___search_documentation",
  resource == AgentCore::Gateway::"<GATEWAY_ARN>");
permit(principal,
  action == AgentCore::Action::"AwsKnowledgeTarget___read_documentation",
  resource == AgentCore::Gateway::"<GATEWAY_ARN>");

// Explicit forbid (belt-and-braces on top of default-deny): destructive ops.
forbid(principal,
  action in [
    AgentCore::Action::"GitHubTarget___delete_file",
    AgentCore::Action::"GitHubTarget___delete_repository",
    AgentCore::Action::"GitHubTarget___merge_pull_request"
  ],
  resource == AgentCore::Gateway::"<GATEWAY_ARN>");
