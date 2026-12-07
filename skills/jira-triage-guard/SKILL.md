---
name: jira-triage-guard
description: "Check Jira for existing duplicates before creating a ticket: extract the key terms, run the duplicate pre-check, then comment on or link the existing issue, or create a new one. Use before creating any bug, task or story from a report, feedback or error, and whenever asked whether something is already in Jira. To plan a whole goal use jira-spec-to-backlog. To work through a goal use jira-goal-execution."
---

# Jira triage and duplicate guard

Prevents backlog pollution: look for an existing ticket before opening a new one.

## Workflow
```
incoming report -> 1. extract key terms -> 2. check_duplicate_issues -> 3. act on `recommendation`
```

### 1. Extract the key terms
- Drop filler words ("the", "error", "failed", "bug", "issue").
- Keep exact module names, endpoints and error codes (for example `410 Gone`, `NullPointerException`, `OAuth2`).
- Build a short summary from them.

### 2. Run the pre-check
`check_duplicate_issues(summary="<short summary>", project_key="<KEY>")` searches open and resolved issues created in the last 90 days and returns `data.recommendation` and `data.matches`.

### 3. Act on the recommendation
The server decides; do not recompute similarity yourself.
- `LINK_DUPLICATE`: a near-identical issue exists. Do not create a ticket. Add a comment to it with `add_jira_comment`, or link with `link_jira_issues`.
- `INVESTIGATE_SIMILAR`: related issues exist. Show them to the user. If a new ticket is still justified, create it, then link it to the closest match with `link_jira_issues(link_type="Relates")`.
- `CREATE_NEW`: nothing similar. Continue to step 4.
- `TRIAGE_UNAVAILABLE`: the search itself failed, so creation is blocked on purpose (fail-closed). Do not create the ticket and do not guess. Tell the user and retry later.

### 4. Create safely
1. `get_required_fields_meta(project_key, issue_type)` to see the required fields of that issue type.
2. `create_jira_issue(...)` with those fields. It repeats the duplicate check and refuses to create a likely duplicate, answering with the existing key in `hint`; follow that hint.

## Rules
- A tool answer with `ok=false` carries a `hint`: follow it, do not retry blindly.
- Keep summaries and comments free of secrets and personal data.
