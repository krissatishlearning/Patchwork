"""
Jira Client - Fetches tickets in 'AI Ready to Work' and manages status transitions.
Uses the Jira REST API v3.
"""

import logging
import re

import requests
from requests.auth import HTTPBasicAuth

from agent.models import AgentTicket

log = logging.getLogger(__name__)

# Status names used by PatchWork (configure these in your Jira workflow)
AI_READY_STATUS = "AI Ready to Work"
READY_FOR_REVIEW_STATUS = "Ready for Review"
READY_TO_ACCEPT_STATUS = "Ready to Accept"
BLOCKED_STATUS = "Blocked"

# Custom field IDs - update these to match your Jira instance
# Find them via: GET /rest/api/3/field
FIELD_REPO_URL = "customfield_10100"    # Custom field: "AI Repo URL"
FIELD_BASE_BRANCH = "customfield_10101" # Custom field: "AI Base Branch"
FIELD_PR_URL = "customfield_10102"      # Custom field: "AI PR URL"


class JiraClient:
    def __init__(self, config: dict):
        self.base_url = config["base_url"].rstrip("/")  # e.g. https://yourorg.atlassian.net
        self.project_key = config["project_key"]         # e.g. PROJ
        self.auth = HTTPBasicAuth(config["email"], config["api_token"])
        self.headers = {"Accept": "application/json", "Content-Type": "application/json"}

    def get_ai_ready_tickets(self) -> list[AgentTicket]:
        """
        Fetch tickets in status 'AI Ready to Work'. No labels or other gates required.
        Uses the newer /rest/api/3/search/jql POST API (old search API was removed).
        """
        jql = (
            f'project = "{self.project_key}" '
            f'AND status = "{AI_READY_STATUS}" '
            f'ORDER BY created ASC'
        )
        resp = self._search_issues(
            jql=jql,
            fields=[
                "summary", "description", "labels", "priority",
                "reporter", "assignee", "status",
                FIELD_REPO_URL, FIELD_BASE_BRANCH,
            ],
            max_results=10,
        )

        issues = resp.get("issues", [])
        log.info("Jira returned %d issue(s) in '%s'.", len(issues), AI_READY_STATUS)

        tickets = [self._parse_ticket(issue) for issue in issues]
        for t in tickets:
            log.info("Accepted ticket %s — %s", t.key, t.summary[:60])
        return tickets

    def get_tickets_ready_for_review(self) -> list[tuple[str, str]]:
        """
        Legacy helper: fetch tickets in 'Ready for Review' that have a PR URL set.
        Still used by the PR-approval path. Returns list of (ticket_key, pr_url).

        Note: On Jira instances without the PR URL custom field, this will
        simply return an empty list.
        """
        jql = (
            f'project = "{self.project_key}" '
            f'AND status = "{READY_FOR_REVIEW_STATUS}" '
            f'AND {FIELD_PR_URL} IS NOT EMPTY '
            f'ORDER BY updated ASC'
        )
        resp = self._search_issues(
            jql=jql,
            fields=[FIELD_PR_URL],
            max_results=50,
        )
        issues = resp.get("issues", [])
        result = []
        for issue in issues:
            key = issue["key"]
            pr_url = (issue.get("fields") or {}).get(FIELD_PR_URL)
            if pr_url:
                result.append((key, pr_url.strip()))
        return result

    def get_ready_for_review_tickets(self) -> list[AgentTicket]:
        """
        Fetch tickets in status 'Ready for Review' with no reliance on PR URL
        custom fields. Used by the PR review poller to discover which repos and
        Jira keys to consider for /ai-fix handling.
        """
        jql = (
            f'project = "{self.project_key}" '
            f'AND status = "{READY_FOR_REVIEW_STATUS}" '
            f'ORDER BY updated ASC'
        )
        resp = self._search_issues(
            jql=jql,
            fields=[
                "summary", "description", "labels", "priority",
                "reporter", "assignee", "status",
                FIELD_REPO_URL, FIELD_BASE_BRANCH,
            ],
            max_results=50,
        )

        issues = resp.get("issues", [])
        log.info("Jira returned %d issue(s) in '%s'.", len(issues), READY_FOR_REVIEW_STATUS)

        tickets = [self._parse_ticket(issue) for issue in issues]
        return tickets

    def add_comment(self, ticket_key: str, body: str):
        """Add a comment to a Jira ticket (Atlassian Document Format)."""
        url = f"{self.base_url}/rest/api/3/issue/{ticket_key}/comment"
        payload = {
            "body": {
                "type": "doc",
                "version": 1,
                "content": [
                    {
                        "type": "paragraph",
                        "content": [{"type": "text", "text": body}]
                    }
                ]
            }
        }
        self._post(url, payload)
        log.info("Added comment to %s.", ticket_key)

    def transition_ticket(self, ticket_key: str, target_status: str):
        """Transition a ticket to a new status by name."""
        transitions = self._get_transitions(ticket_key)
        transition_id = next(
            (t["id"] for t in transitions if t["name"].lower() == target_status.lower()),
            None
        )
        if not transition_id:
            available = [t["name"] for t in transitions]
            log.warning(
                "Transition '%s' not found for %s. Available: %s",
                target_status, ticket_key, available
            )
            return

        url = f"{self.base_url}/rest/api/3/issue/{ticket_key}/transitions"
        self._post(url, {"transition": {"id": transition_id}})
        log.info("Transitioned %s → '%s'.", ticket_key, target_status)

    def set_field(self, ticket_key: str, field_name: str, value: str):
        """Update a custom field on the ticket. Logs and returns on 400/404 (e.g. field missing in Jira)."""
        field_map = {"pr_url": FIELD_PR_URL}
        field_id = field_map.get(field_name)
        if not field_id:
            log.warning("Unknown field: %s", field_name)
            return
        url = f"{self.base_url}/rest/api/3/issue/{ticket_key}"
        try:
            self._put(url, {"fields": {field_id: value}})
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code in (400, 404):
                log.warning(
                    "Could not set %s on %s (status %s). "
                    "Ensure custom field %s exists in Jira. PR URL was added in comment.",
                    field_name, ticket_key, e.response.status_code, field_id,
                )
                return
            raise

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    def _parse_ticket(self, issue: dict) -> AgentTicket:
        fields = issue["fields"]
        description = self._extract_text(fields.get("description") or {})

        # Derive repo URL purely from the description text.
        # (We intentionally ignore any Jira custom repo field so that teams
        # only need to paste the repo URL into the story description.)
        repo_url = self._extract_repo_url_from_description(description)

        return AgentTicket(
            key=issue["key"],
            summary=fields.get("summary", ""),
            description=description,
            repo_url=repo_url or None,
            base_branch=fields.get(FIELD_BASE_BRANCH) or "main",
            labels=fields.get("labels", []),
            priority=(fields.get("priority") or {}).get("name", "Medium"),
            reporter=((fields.get("reporter") or {}).get("displayName", "")),
            assignee=((fields.get("assignee") or {}).get("displayName", "")),
        )

    def _extract_text(self, adf_node: dict, depth: int = 0) -> str:
        """Recursively extract plain text from Atlassian Document Format."""
        if not adf_node:
            return ""
        node_type = adf_node.get("type", "")
        parts = []
        if node_type == "text":
            parts.append(adf_node.get("text", ""))
        for child in adf_node.get("content", []):
            parts.append(self._extract_text(child, depth + 1))
        separator = "\n" if node_type in ("paragraph", "heading", "listItem", "bulletList", "orderedList") else ""
        return separator.join(p for p in parts if p)

    def _search_issues(self, jql: str, fields: list[str], max_results: int) -> dict:
        """
        Call the Jira Cloud search endpoint using the new POST /rest/api/3/search/jql API.
        The older GET /rest/api/3/search has been removed (returns HTTP 410).
        """
        url = f"{self.base_url}/rest/api/3/search/jql"
        payload = {
            "jql": jql,
            "maxResults": max_results,
            "fields": fields,
        }
        resp = requests.post(url, headers=self.headers, auth=self.auth, json=payload)
        resp.raise_for_status()
        return resp.json()

    def _extract_repo_url_from_description(self, description: str) -> str:
        """
        Extract Git repo URL from the plain-text description.

        Preferred format (explicit, avoids mangling with "Stack trace" etc.):
          Repository: [https://github.com/org/repo]
          Repository: [https://github.com/org/repo.git]
        We take the value inside the square brackets after "Repository:".

        Falls back to first HTTPS or SSH Git URL in the description if no
        Repository: [URL] line is found.
        """
        if not description:
            return ""

        # Explicit format: Repository: [URL] — take only the value in brackets
        repo_label_match = re.search(
            r"Repository:\s*\[([^\]]+)\]",
            description,
            re.IGNORECASE,
        )
        if repo_label_match:
            url = repo_label_match.group(1).strip()
            if url and (url.startswith("http") or url.startswith("git@")):
                return url

        # Fallback: first HTTPS Git URL
        https_match = re.search(r"https?://[^\s)\]]+(?:\.git)?", description)
        if https_match:
            return https_match.group(0).strip()

        # Fallback: first SSH Git URL
        ssh_match = re.search(r"git@[^:\s]+:[^\s]+\.git", description)
        if ssh_match:
            return ssh_match.group(0).strip()

        return ""

    def _get_transitions(self, ticket_key: str) -> list[dict]:
        url = f"{self.base_url}/rest/api/3/issue/{ticket_key}/transitions"
        return self._get(url).get("transitions", [])

    def _get(self, url: str, params: dict = None) -> dict:
        resp = requests.get(url, headers=self.headers, auth=self.auth, params=params)
        resp.raise_for_status()
        return resp.json()

    def _post(self, url: str, payload: dict) -> dict:
        resp = requests.post(url, headers=self.headers, auth=self.auth, json=payload)
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    def _put(self, url: str, payload: dict) -> dict:
        resp = requests.put(url, headers=self.headers, auth=self.auth, json=payload)
        resp.raise_for_status()
        return {}
