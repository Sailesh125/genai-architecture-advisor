# Advisor architecture (mermaid)

GitHub renders this natively. The richer, themed version is
[`architecture.html`](architecture.html).

```mermaid
flowchart TB
  subgraph IN["Input (any one)"]
    T["1 Text request"]
    D["2 Diagram image<br/>base64 or s3://"]
    R["3 Existing repo URL"]
  end

  T --> A["Analysis<br/><i>one shape, any input</i>"]
  D -->|Claude vision| A
  R -->|GitHub MCP read| A

  subgraph CTL["Controls — fetched every run"]
    S["SCP policies<br/>org-scp-policies"]
    W["Wiz controls<br/>org-wiz-policies"]
    WA["Well-Architected<br/>AWS Knowledge MCP"]
  end
  S --> C["Controls block<br/>compressed + prompt-cached"]
  W --> C
  WA --> C

  A --> DES["design<br/>create or update"]
  C -.->|reaches every stage| DES
  DES --> GEN["generate CDK<br/>+ syntax gate"]
  GEN --> CHK["check vs. all controls"]
  CHK -->|critical/high| FIX["fix once"]
  FIX --> CHK
  CHK -->|clean| PUB["publish via GitHub MCP"]

  PUB -->|no repo given| NEW["New private repo<br/>advisor-&lt;slug&gt;"]
  PUB -->|repo given| PR["Change PR<br/>advisor/* branch"]

  subgraph X["Every model + tool call passes through"]
    G["Guardrail<br/>PII, prompt-attack"]
    TK["Tokenomics<br/>budget, routing, caching"]
    RS["Resilience<br/>transient-only retry"]
    OB["Observability<br/>spans, EMF metrics, logs"]
  end
```
