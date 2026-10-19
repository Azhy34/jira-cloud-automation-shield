---
name: jira-spec-to-backlog
description: "Decompose technical specifications, PRDs, and architecture documents into structured Jira backlogs. Creates a master Epic, decomposes atomic tasks with Definition of Done (DoD), establishes issueLink dependency graphs, attaches visual telemetry proofs, and manages boards via CLI."
---

# Jira Spec-to-Backlog Skill

## Overview
Automates the translation of unstructured requirements into production-grade Jira Software hierarchy:
`Master Epic` ➔ `Atomic Child Tasks / Stories` ➔ `Dependency Graph (Blocks / Relates)` ➔ `Telemetry Proofs & Attachments`.

## Core Decomposition Workflow

### 1. Identify Milestone Scope
- Group requirements into a single cohesive functional initiative.
- Formulate a clear Master Epic summary: `[<DOMAIN>-CORE] <Feature Title>`.

### 2. Create the Master Epic First
Create the organizing container in Jira:
```json
{
  "project_key": "KAN",
  "issue_type": "Epic",
  "summary": "[AUTH-CORE] Enterprise OAuth 2.0 Identity Gateway",
  "description": "Master Epic for SSO and token rotation architecture."
}
```

### 3. Decompose Atomic Tasks (3-7 items)
For each implementation slice:
1. Ensure the task is independently testable within 1-2 days.
2. Structure the description with mandatory **Acceptance Criteria (DoD)** checklist.
3. Link the child item to the Epic via `parent_key`.

### 4. Establish Horizontal Dependencies (`Issue Linking`)
Do not leave tasks floating as a flat list:
- Call `link_jira_issues(inward_key="TASK-A", outward_key="TASK-B", link_type="Blocks")` when Task B depends on Task A.
- Typical engineering pipeline:
  `Discovery / Specs` ➔ `Core Shields / Logic` ➔ `Integration & Server` ➔ `Testing & Inspector` ➔ `Public Release & Docs`
- Use `Relates` for contextual dependencies across domains.

### 5. Standardized Labels Taxonomy
Always assign clean, standardized labels across the epic for instant JQL filtering:
- Example: `labels = ["fastmcp", "google-ads", "distributed-tracing", "pydantic", "agentic-sdlc"]`
- Allows stakeholders and recruiters to filter the board in one click: `project = KAN AND labels = "distributed-tracing"`.

### 6. Visual Evidence & Proof Attachments (Good Board Etiquette)
Never close verification or release tasks without attaching tangible proof:
- **Telemetry Charts:** Attach distributed tracing waterfall diagrams (`.png`) or audit reports (`.pdf`) using `POST /rest/api/3/issue/{key}/attachments` with `X-Atlassian-Token: no-check`.
- **Release Banners:** Attach official cover graphics (`.jpg`) to the final release/announcement ticket.
- **Visual Icon:** Tickets with attachments display the paperclip icon (📎) and visual media previews on the Jira board.

### 7. Zero-Leak Sanitization Standard
Before posting comments, logs, or traces to public Jira boards:
- Strictly sanitize all personal and proprietary identifiers (`operator: "[REDACTED]"`, `gcp.project_id: "demo-prod"`, customer secrets).
- Security of credentials overrides all observability goals.

### 8. Interactive Kanban Board CLI (`jira_board_cli.py`)
Control the board directly from terminal/IDE without opening the browser:
```bash
# View live board columns (To Do, In Progress, Done):
python controller/jira_board_cli.py

# Move ticket with automatic transition resolution & audit comment:
python controller/jira_board_cli.py move KAN-37 "Done"
```

### 9. Review Definition of Done (DoD) Pattern
Every task created must contain:
```text
Deliverables:
• Implementation artifact or API endpoint

Acceptance Criteria (AC):
- [ ] Automated unit tests passing in CI
- [ ] Zero secret leaks in configuration / telemetry
- [ ] Latency SLA benchmark verified & attached
```
