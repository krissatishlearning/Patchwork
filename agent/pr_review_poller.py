"""
PR Review Poller
Scans open Patchwork PRs for review comments containing /ai-fix.
Only checks repos that appear in Jira tickets (Ready for Review) whose
description contains a Patchwork-managed repository URL, so we never
poll unrelated public repos.
"""

import logging
import re

from github import Github

from agent.models import PRRevisionTask, ReviewComment

log = logging.getLogger(__name__)

# Magic trigger keyword reviewers type to invoke the agent
AI_FIX_TRIGGER = "/ai-fix"

# Label applied to all PRs raised by this agent (set during PR creation)
AI_PR_LABEL = "patchwork-ai"

# Max revision rounds before escalating to human
MAX_REVISION_ROUNDS = 3

# GitHub review comment body the agent posts after addressing feedback
ADDRESSED_MARKER = "<!-- ai-agent-addressed -->"


def _repo_full_name_from_pr_url(pr_url: str) -> str:
    """Parse owner/repo from a GitHub PR URL. Returns "" if not parseable."""
    s = pr_url.rstrip("/").replace("https://github.com/", "").replace("http://github.com/", "")
    parts = s.split("/")
    if len(parts) >= 2:
        return f"{parts[0]}/{parts[1]}"
    return ""


def _repo_full_name_from_repo_url(repo_url: str) -> str:
    """
    Parse owner/repo from a GitHub repo URL (e.g. https://github.com/org/repo[.git]).
    Returns "" if not parseable.
    """
    if not repo_url:
        return ""
    url = repo_url.strip()
    url = url.replace(".git", "")
    url = url.replace("https://github.com/", "").replace("http://github.com/", "")
    parts = url.split("/")
    if len(parts) >= 2:
        return f"{parts[0]}/{parts[1]}"
    return ""


class PRReviewPoller:
    def __init__(self, config: dict, jira_client=None):
        self.gh = Github(config["github"]["token"])
        self.max_rounds = config.get("max_revision_rounds", MAX_REVISION_ROUNDS)
        self.jira = jira_client  # Source of "which repos / Jira keys to consider"
        # Cached on each poll: Jira keys currently in Ready for Review
        self._ready_review_keys: set[str] = set()

    def _repos_with_patchwork_prs(self) -> set[str]:
        """
        Repos to check for /ai-fix: those that appear on Jira tickets currently
        in "Ready for Review", using the repository URL in the ticket description.
        Also caches the set of Jira keys in Ready for Review so we only touch
        PRs that correspond to those tickets.
        """
        self._ready_review_keys = set()
        repos: set[str] = set()
        if not self.jira:
            return repos
        try:
            tickets = self.jira.get_ready_for_review_tickets()
        except Exception as e:
            log.warning("Could not get tickets ready for review from Jira: %s", e)
            return repos

        for t in tickets:
            log.info(
                "Ready for Review ticket: key=%s repo_url=%s",
                t.key,
                t.repo_url,
            )
            self._ready_review_keys.add(t.key)
            repo = _repo_full_name_from_repo_url(t.repo_url or "")
            if repo:
                repos.add(repo)
        if repos:
            log.debug(
                "Repos with Patchwork PRs (from Jira Ready for Review tickets): %s",
                sorted(repos),
            )
        return repos

    def get_revision_tasks(self) -> list[PRRevisionTask]:
        """
        Find open Patchwork PRs that have unaddressed /ai-fix comments.
        Only looks at repos that have a PR linked from a Jira ticket (Ready for Review).
        """
        tasks: list[PRRevisionTask] = []
        repos = self._repos_with_patchwork_prs()
        if not repos:
            log.info(
                "Revision poll: no repos inferred from Ready for Review tickets "
                "(0 repos, %d Ready-for-Review keys). Skipping.",
                len(self._ready_review_keys),
            )
            return tasks

        for repo_full_name in repos:
            try:
                gh_repo = self.gh.get_repo(repo_full_name)
                open_prs = gh_repo.get_pulls(state="open", sort="updated", direction="desc")
            except Exception as e:
                log.warning("Could not list PRs for %s: %s", repo_full_name, e)
                continue

            log.info(
                "Revision poll: repo %s has %d open PR(s); Ready-for-Review keys=%s",
                repo_full_name,
                open_prs.totalCount,
                sorted(self._ready_review_keys),
            )

            for pr in open_prs:
                label_names = [l.name for l in pr.labels]
                if AI_PR_LABEL not in label_names:
                    log.info(
                        "Skipping PR %s#%d — label %s not present (labels=%s).",
                        repo_full_name,
                        pr.number,
                        AI_PR_LABEL,
                        label_names,
                    )
                    continue

                log.info(
                    "Checking PR %s#%d (branch=%s, labels=%s) for /ai-fix comments...",
                    repo_full_name,
                    pr.number,
                    pr.head.ref,
                    label_names,
                )

                # Prefer Jira key from branch name (patchwork/{KEY}_fix), fall back to PR body.
                jira_key = self._jira_key_for_pr(pr)
                if not jira_key or jira_key not in self._ready_review_keys:
                    log.info(
                        "Skipping PR %s#%d — derived jira_key=%r not in Ready-for-Review keys %s.",
                        repo_full_name,
                        pr.number,
                        jira_key,
                        sorted(self._ready_review_keys),
                    )
                    continue

                revision_count = self._count_revision_commits(pr)
                if revision_count >= self.max_rounds:
                    log.info(
                        "PR %s#%d has hit max revision rounds (%d). Skipping — needs human.",
                        repo_full_name, pr.number, self.max_rounds,
                    )
                    continue

                unaddressed = self._collect_unaddressed_comments(pr)
                if not unaddressed:
                    log.info(
                        "PR %s#%d has no unaddressed /ai-fix comments. Skipping.",
                        repo_full_name,
                        pr.number,
                    )
                    continue

                log.info(
                    "PR %s#%d has %d unaddressed /ai-fix comment(s). Revision #%d.",
                    repo_full_name, pr.number, len(unaddressed), revision_count + 1,
                )

                tasks.append(PRRevisionTask(
                    pr_number=pr.number,
                    pr_url=pr.html_url,
                    branch_name=pr.head.ref,
                    repo_full_name=repo_full_name,
                    jira_ticket_key=jira_key,
                    revision_count=revision_count,
                    comments=unaddressed,
                ))

        return tasks

    def get_prs_needing_escalation(self) -> list[PRRevisionTask]:
        """
        Find Patchwork PRs that have hit max revision rounds and still have /ai-fix comments.
        Only checks repos from Jira (Ready for Review with PR URL).
        """
        tasks: list[PRRevisionTask] = []
        repos = self._repos_with_patchwork_prs()
        if not repos:
            log.info(
                "Escalation poll: no repos inferred from Ready for Review tickets "
                "(0 repos, %d Ready-for-Review keys). Skipping.",
                len(self._ready_review_keys),
            )
            return tasks

        for repo_full_name in repos:
            try:
                gh_repo = self.gh.get_repo(repo_full_name)
                open_prs = gh_repo.get_pulls(state="open", sort="updated", direction="desc")
            except Exception as e:
                log.warning("Could not list PRs for %s: %s", repo_full_name, e)
                continue

            for pr in open_prs:
                label_names = [l.name for l in pr.labels]
                if AI_PR_LABEL not in label_names:
                    continue
                if "ai-needs-human" in label_names:
                    continue  # Already escalated

                jira_key = self._jira_key_for_pr(pr)
                if not jira_key or jira_key not in self._ready_review_keys:
                    continue

                revision_count = self._count_revision_commits(pr)
                if revision_count < self.max_rounds:
                    continue

                unaddressed = self._collect_unaddressed_comments(pr)
                if not unaddressed:
                    continue

                tasks.append(PRRevisionTask(
                    pr_number=pr.number,
                    pr_url=pr.html_url,
                    branch_name=pr.head.ref,
                    repo_full_name=repo_full_name,
                    jira_ticket_key=jira_key,
                    revision_count=revision_count,
                    comments=unaddressed,
                ))

        return tasks

    def mark_comments_addressed(self, repo_full_name: str, pr_number: int, comment_ids: list[int]):
        """
        Reply to each addressed comment with a hidden marker so we don't reprocess it.
        """
        repo = self.gh.get_repo(repo_full_name)
        pr = repo.get_pull(pr_number)

        for comment_id in comment_ids:
            try:
                # Reply to the inline review comment
                review_comment = repo.get_pull_request_review_comment(comment_id)
                pr.create_review_comment_reply(
                    comment_id,
                    f"🤖 AI Agent is working on this feedback... {ADDRESSED_MARKER}"
                )
            except Exception:
                # Fall back to a general PR comment if reply fails
                try:
                    pr.create_issue_comment(
                        f"🤖 Addressing feedback from comment #{comment_id} {ADDRESSED_MARKER}"
                    )
                except Exception as e:
                    log.warning("Could not mark comment %d as addressed: %s", comment_id, e)

    def add_pr_comment(self, repo_full_name: str, pr_number: int, body: str):
        """Post a general comment on the PR."""
        repo = self.gh.get_repo(repo_full_name)
        pr = repo.get_pull(pr_number)
        pr.create_issue_comment(body)

    def add_pr_label(self, repo_full_name: str, pr_number: int, label: str):
        """Add a label to the PR (creates it if it doesn't exist)."""
        repo = self.gh.get_repo(repo_full_name)
        pr = repo.get_pull(pr_number)
        try:
            repo.get_label(label)
        except Exception:
            repo.create_label(label, color="e4e669")
        pr.add_to_labels(label)

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    def _collect_unaddressed_comments(self, pr) -> list[ReviewComment]:
        """Return /ai-fix comments that haven't been replied to with our marker."""
        unaddressed = []

        # 1. Inline review comments (on specific lines)
        for comment in pr.get_review_comments():
            log.info(
                "Inline review comment #%d by %s: %r (path=%s line=%s)",
                comment.id,
                getattr(comment.user, "login", "?"),
                comment.body,
                getattr(comment, "path", None),
                getattr(comment, "original_line", None),
            )
            if AI_FIX_TRIGGER.lower() not in comment.body.lower():
                continue
            if self._is_already_addressed(pr, comment.id):
                continue
            unaddressed.append(ReviewComment(
                comment_id=comment.id,
                body=comment.body,
                author=comment.user.login,
                file_path=comment.path,
                line=comment.original_line,
                created_at=str(comment.created_at),
            ))

        # 2. General PR issue comments
        for comment in pr.get_issue_comments():
            log.info(
                "Issue comment #%d by %s: %r",
                comment.id,
                getattr(comment.user, "login", "?"),
                comment.body,
            )
            if AI_FIX_TRIGGER.lower() not in comment.body.lower():
                continue
            if ADDRESSED_MARKER in comment.body:
                continue  # This is one of our own reply markers
            if self._is_already_addressed_issue(pr, comment.id):
                continue
            unaddressed.append(ReviewComment(
                comment_id=comment.id,
                body=comment.body,
                author=comment.user.login,
                file_path=None,
                line=None,
                created_at=str(comment.created_at),
            ))

        # 3. Review summary comments (PR reviews, not tied to a specific line)
        try:
            for review in pr.get_reviews():
                body = review.body or ""
                log.info(
                    "Review #%d by %s (state=%s): %r",
                    review.id,
                    getattr(review.user, "login", "?"),
                    getattr(review, "state", None),
                    body,
                )
                if AI_FIX_TRIGGER.lower() not in body.lower():
                    continue
                if self._is_already_addressed_review(pr, review.id):
                    continue
                unaddressed.append(ReviewComment(
                    comment_id=review.id,
                    body=body,
                    author=review.user.login,
                    file_path=None,
                    line=None,
                    created_at=str(getattr(review, "submitted_at", "")),
                ))
        except Exception as e:
            log.warning("Could not list reviews for PR #%d: %s", pr.number, e)

        return unaddressed

    def _is_already_addressed(self, pr, comment_id: int) -> bool:
        """Check if the agent already replied to this inline review comment."""
        try:
            # Look for our marker in any reply to this comment thread
            for c in pr.get_review_comments():
                if ADDRESSED_MARKER in c.body and c.in_reply_to_id == comment_id:
                    return True
        except Exception:
            pass
        return False

    def _is_already_addressed_issue(self, pr, comment_id: int) -> bool:
        """Check if we already posted an addressed marker after this issue comment."""
        found_trigger = False
        for c in pr.get_issue_comments():
            if c.id == comment_id:
                found_trigger = True
                continue
            if found_trigger and ADDRESSED_MARKER in c.body:
                return True
        return False

    def _is_already_addressed_review(self, pr, review_id: int) -> bool:
        """
        Check if we already posted an addressed marker for this review summary.
        We look for an issue comment containing both the marker and '#<review_id>'.
        """
        needle = f"#{review_id}"
        for c in pr.get_issue_comments():
            if ADDRESSED_MARKER in c.body and needle in c.body:
                return True
        return False

    def _count_revision_commits(self, pr) -> int:
        """Count commits with our revision marker in the message."""
        count = 0
        for commit in pr.get_commits():
            if "ai-revision" in (commit.commit.message or "").lower():
                count += 1
        return count

    def _jira_key_for_pr(self, pr) -> str:
        """
        Derive Jira key for a PR.
        Prefer branch naming convention patchwork/{KEY}_fix, fall back to PR body.
        """
        branch = pr.head.ref or ""
        m = re.match(r"patchwork/([A-Z]+-\d+)_fix$", branch)
        if m:
            return m.group(1)
        return self._extract_jira_key(pr.body or "")

    def _extract_jira_key(self, pr_body: str) -> str:
        """Extract Jira ticket key from the PR body e.g. PROJ-123."""
        # Matches our marker: **Jira Ticket:** [PROJ-123](...)
        match = re.search(r'\[([A-Z]+-\d+)\]', pr_body)
        if match:
            return match.group(1)
        # Fallback: bare key anywhere in body
        match = re.search(r'\b([A-Z]+-\d+)\b', pr_body)
        return match.group(1) if match else ""
