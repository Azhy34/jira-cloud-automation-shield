"""Business logic of get_jira_issue: fetch one issue and reduce it to what an agent needs."""

import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from client.jira_client import JiraCloudClient, adf_to_text

from .models import JiraIssueDetail, JiraIssueLink

ISSUE_DETAIL_FIELDS = "summary,status,issuetype,parent,description,resolution,labels,issuelinks"


def build_issue_detail(raw: Dict[str, Any], fallback_key: str) -> JiraIssueDetail:
    """Turns the raw REST payload of GET /rest/api/3/issue/{key} into a JiraIssueDetail."""
    fields = raw.get("fields") or {}
    links: List[JiraIssueLink] = []
    open_blockers: List[str] = []
    for item in fields.get("issuelinks") or []:
        link_type = item.get("type") or {}
        # Jira puts the other issue under "inwardIssue" when this issue is on the receiving end of the
        # inward wording ("is blocked by") and under "outwardIssue" for the outward one ("blocks").
        is_inward = bool(item.get("inwardIssue"))
        other = item.get("inwardIssue") or item.get("outwardIssue")
        if not other or "key" not in other:
            continue
        other_fields = other.get("fields") or {}
        status = other_fields.get("status") or {}
        link = JiraIssueLink(
            relation=link_type.get("inward" if is_inward else "outward", ""),
            link_type=link_type.get("name", ""),
            key=other["key"],
            summary=other_fields.get("summary"),
            status=status.get("name"),
            done=(status.get("statusCategory") or {}).get("key") == "done",
        )
        links.append(link)
        if is_inward and link.link_type == "Blocks" and not link.done:
            open_blockers.append(link.key)
    description = re.sub(r"\n{3,}", "\n\n", adf_to_text(fields.get("description"))).strip()
    return JiraIssueDetail(
        key=raw.get("key", fallback_key),
        summary=fields.get("summary", ""),
        status=(fields.get("status") or {}).get("name", ""),
        type=(fields.get("issuetype") or {}).get("name", ""),
        parent=(fields.get("parent") or {}).get("key"),
        resolution=(fields.get("resolution") or {}).get("name"),
        labels=list(fields.get("labels") or []),
        description=description,
        links=links,
        open_blockers=open_blockers,
    )


SpecReader = Callable[[str], Tuple[Optional[Dict[str, Any]], Optional[str]]]  # description -> (spec, why it is unreadable)


def read_issue(client: JiraCloudClient, issue_key: str, read_spec: Optional[SpecReader] = None) -> JiraIssueDetail:
    """`read_spec` is handed in by the server (features/task_spec), so this feature does not import another feature."""
    raw = client.get_json(
        f"/rest/api/3/issue/{issue_key}", "get_issue",
        resource_key=issue_key, params={"fields": ISSUE_DETAIL_FIELDS},
    )
    detail = build_issue_detail(raw, issue_key)
    if read_spec is not None:
        detail.spec, detail.spec_error = read_spec(detail.description)
    return detail
