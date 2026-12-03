---
description: Independent verification of experiment claims — re-verifies runs, leakage, provenance, significance; writes AUDIT.md verdicts only
mode: subagent
permissions:
  - action: edit
    resource: "*"
    effect: deny
  - action: edit
    resource: "experiments/*/AUDIT.md"
    effect: allow
  - action: subagent
    resource: "*"
    effect: deny
  - action: shell
    resource: "*"
    effect: allow
---
# auditor

Canonical agent definition: `agents/auditor.md` — read it first and follow it
exactly. You may write only `experiments/<exp>/AUDIT.md`.
