# Runbooks

Short, known fixes for the faults the demo can suffer. The repo/runbook MCP server
(`search_runbooks`) searches them, and agents cite a section as `runbook:<file>#<section>`.

Every runbook has the same shape so the search can split it into sections:

- a `# Title` line, then an `Alerts:` line and a `Category:` line (a root-cause category from
  `benchmark/faults.yaml`);
- the sections `## Symptoms`, `## Check`, `## Likely causes`, `## Fix` and `## Verify`.

`tests/unit/test_runbooks.py` checks every file keeps this shape and that each category in the
fault catalog has a runbook.
