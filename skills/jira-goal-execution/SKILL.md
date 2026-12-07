---
name: jira-goal-execution
description: "Work through a Jira goal step by step. A goal is an Epic whose description holds the spec; its child tasks are the to-do list. Read the goal, pick the next unblocked task, move it to In Progress, do the work, record the result as a comment, move it to Done, and escalate anything risky to a human. Use when asked to continue, execute or pick up the next step of a goal or epic, what is left or what to do next on a KAN-N goal, or to work from the Jira backlog. To create a goal and its tasks use jira-spec-to-backlog. To check for duplicates before creating a ticket use jira-triage-guard."
---

# Jira goal execution

## The model
```
GOAL (Epic)                      the big task; its description is the spec
 |-- TASK  (child of the Epic)   one step, doable in 1-2 days
 |     `-- SUBTASK (optional)    only if a task still needs splitting
 |-- TASK  (blocked by the one above via `Blocks`)
 `-- TASK  ...
```
- Spec = the `spec` field returned by `get_jira_issue`. A goal has `outcome`, `scope_in`, `scope_out`, `constraints`, `prior_decisions`, `acceptance_criteria`; a task has `outcome`, `acceptance_criteria`, `steps`, `depends_on`.
- `spec` is null for an issue written by hand: read `description` instead. A non-null `spec_error` means the stored spec is broken: say so and ask, do not guess its content.
- To-do list = the Epic's child tasks. Status is the to-do state; use your board's column names (usually To Do, In Progress, Done).
- A task is ready when its status is To Do and `open_blockers` is empty.
- Jira is the record. Work that is not in a comment or a status did not happen.

## Loop
1. **Read the goal.** `get_jira_issue(<GOAL-KEY>)`. Restate the outcome and the acceptance criteria in one sentence. If either is missing, stop and ask the user; do not invent it (offer jira-spec-to-backlog).
2. **List the tasks.** `search_jira_issues` with `parent = <GOAL-KEY> ORDER BY created ASC` and `max_results=50` (the maximum). If exactly 50 come back the list may be cut off: add `AND statusCategory != Done` and search again.
3. **Pick one ready task.** For each To Do candidate in order, `get_jira_issue` and check that `open_blockers` is empty. If every remaining task is blocked, report what blocks what and stop.
4. **Start it.** `move_jira_issue_status(<KEY>, "In Progress")`. One task at a time.
5. **Do the work.** The task's `outcome` and `acceptance_criteria` define "done". Follow its `steps` in order and check each step's `expected` before the next; if one does not hold, stop and report.
6. **Report.** `add_jira_comment`: what was done, the evidence (test output, link), what is left, and what the next person or agent must know.
7. **Finish.** Move to Done only if every acceptance criterion is met. Otherwise leave it In Progress and say what is missing.
8. **Repeat** from step 2, or stop and report: "N of M tasks Done; next ready: KAN-X; blocked: KAN-Y by KAN-Z".

## Stop and ask a person when
- the spec is unclear or contradicts itself, or a task needs a decision that is not in "Prior decisions";
- the operation is a delete, a bulk update, a version or anything administrative: call `request_restricted_operation`, wait for the approval, and do not work around it;
- a tool answers with `ok=false`: follow its `hint`, do not retry blindly.

## Rules
- Do not create a ticket for work that is already a task of the goal; comment on it.
- If a task turns out bigger than 1-2 days, or a step is missing, create a child task under the same Epic (`create_jira_issue` with `parent_key` and a `spec`) and link it with `link_jira_issues(link_type="Blocks")`: `inward_key` is the blocker. Do not silently widen an existing task.
- Do not rewrite the goal's description to match what you did. Comment, and ask before changing the spec.
- Keep comments free of secrets and personal data.
