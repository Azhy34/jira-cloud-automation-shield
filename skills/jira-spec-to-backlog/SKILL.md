---
name: jira-spec-to-backlog
description: "Turn a big task, specification, PRD or architecture document into a Jira goal: one Epic whose description is the spec, plus 3-7 atomic child tasks with acceptance criteria and Blocks/Relates links. Use when asked to plan, decompose or break down a spec or large task into Jira, or to create an epic with tasks. To work through an existing goal use jira-goal-execution. To check for duplicates before creating a ticket use jira-triage-guard."
---

# Jira spec to backlog

## The model
```
GOAL (Epic)                      the big task; its description is the spec
 |-- TASK  (child of the Epic)   one step, doable and checkable in 1-2 days
 |     `-- SUBTASK (optional)    only if a task still needs splitting
 |-- TASK  (blocked by the one above via `Blocks`)
 `-- TASK  ...
```
Jira is the specification and the to-do list: the Epic says what and why, the child tasks say what to do next.

## Workflow

### 1. Scope the goal
Group the requirements into one cohesive goal. Name it `[<DOMAIN>-CORE] <Feature title>`. If the outcome or the scope is unclear, ask the user before creating anything.

### 2. Create the goal (Epic) with its `spec`
`create_jira_issue` takes a structured `spec`; the server writes it into the description for people and for agents. It runs the duplicate check itself; if it answers that a similar goal exists, comment on that one instead (see jira-triage-guard).

Arguments for a goal:
```json
{
  "summary": "[PAY-CORE] Connect the payment provider",
  "issue_type": "Epic",
  "spec": {
    "level": "epic",
    "outcome": "The backend charges a test card through the provider and records the result",
    "scope_in": ["provider API client", "webhook receiver"],
    "scope_out": ["refunds"],
    "constraints": ["secrets only from the secret store"],
    "prior_decisions": ["REST API, not the SDK"],
    "acceptance_criteria": ["a test charge succeeds on staging", "a failed charge is logged with its reason"]
  }
}
```

### 3. Decompose into 3-7 atomic tasks
One `create_jira_issue` per task, with `issue_type="Task"`, `parent_key` = the goal key and a `spec` of level `task`:
```json
{
  "summary": "Write the provider API client",
  "issue_type": "Task",
  "parent_key": "KAN-1",
  "spec": {
    "level": "task",
    "outcome": "A tested client can create a charge and returns provider errors with their status",
    "acceptance_criteria": ["unit tests pass", "timeouts are set on every request"],
    "steps": [
      {"tool": "get_jira_issue", "purpose": "Read the goal and its constraints", "expected": "ok=true and a spec of level epic"},
      {"tool": "add_jira_comment", "purpose": "Record the result and the evidence", "expected": "ok=true"}
    ],
    "depends_on": []
  }
}
```
- The task can be done and checked on its own within 1-2 days. If a step is bigger, make it two tasks.
- `steps` name the Jira tools the work will call; the schema of `spec` lists every allowed tool. Writing code is not a step, it is what the outcome and the criteria describe. Steps are a plan, not a permission.
- Use level `subtask` (`issue_type="Subtask"`, `parent_key` = the task) only to split one task that is still too big, and only if the project has that issue type.
- Do not list the child tasks inside the goal: the Epic's children are the list.

### 4. Order the work with links
Do not leave the tasks as a flat list.
- `link_jira_issues(inward_key="KAN-A", outward_key="KAN-B", link_type="Blocks")` means KAN-A blocks KAN-B: A is the blocker and must be Done before B starts.
- Typical pipeline: specs -> core logic -> integration -> tests -> docs and release.
- Use `Relates` for context that is not an ordering.

### 5. Labels (optional)
`create_jira_issue` has no labels parameter; add them with `update_jira_issue(labels=[...])`. Keep a short lowercase set so one JQL query can filter the goal.

### 6. What good `acceptance_criteria` look like
Each one is checkable on its own: automated tests pass; no secrets in configuration, logs or comments; a measurable check relevant to this task, with its result recorded in a comment.

### 7. Hand over
Report the goal key, the task keys in order and what blocks what. Offer to start with jira-goal-execution.

## Rules
- Never put secrets, tokens or personal data into a description or comment.
- Creating, deleting or reconfiguring anything beyond issues, comments and links is not done here: use `request_restricted_operation`.
