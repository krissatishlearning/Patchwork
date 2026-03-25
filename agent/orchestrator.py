"""
AI Dev Agent - Main Orchestrator
Polls Jira for new tickets AND open PRs awaiting /ai-fix revisions.

Trust layer components (all in trust/):
  - AuditLogger  — every significant action is written to logs/audit.jsonl
  - ScopeGuard   — files outside allowed_paths / in blocked_paths are rejected
  - DryRunGuard  — when dry_run=true, LLM is called but nothing is written to GitHub/Jira
"""

import time
import logging
import traceback
from datetime import datetime
from pathlib import Path

from agent.jira_client     import JiraClient
from agent.github_client   import GitHubClient
from agent.claude_fixer    import ClaudeFixer
from agent.claude_reviser  import ClaudeReviser
from agent.pr_review_poller import PRReviewPoller
from agent.models          import AgentTicket, PRRevisionTask

from trust.audit       import AuditLogger, AuditEvent
from trust.scope_guard import ScopeGuard
from trust.dry_run     import DryRunGuard

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("logs/agent.log"),
    ],
)
log = logging.getLogger(__name__)

MAX_REVISION_ROUNDS = 3
MAX_CI_RETRIES      = 3
CI_TIMEOUT_SECONDS  = 600


class AgentOrchestrator:
    def __init__(self, config: dict):
        self.config    = config
        self.jira      = JiraClient(config["jira"])
        self.github    = GitHubClient(config["github"])
        self.fixer     = ClaudeFixer(config)
        self.reviser   = ClaudeReviser(config)
        self.pr_poller = PRReviewPoller(config, self.jira)

        # ── Trust layer ───────────────────────────────────────────────────────
        self.audit    = AuditLogger(config)
        self.scope    = ScopeGuard(config)
        self.dry_run  = DryRunGuard(config)

        self.poll_interval       = config.get("poll_interval_seconds", 180)
        self.max_revision_rounds = config.get("max_revision_rounds", MAX_REVISION_ROUNDS)

        ci_cfg = config.get("ci", {})
        self.ci_enabled              = ci_cfg.get("wait_for_checks", True)
        self.ci_timeout              = ci_cfg.get("timeout_seconds", CI_TIMEOUT_SECONDS)
        self.max_ci_retries          = ci_cfg.get("max_retries", MAX_CI_RETRIES)
        # Feature flag: set true if Jenkins uses the plain GitHub plugin (commit statuses)
        # rather than the GitHub Checks plugin. See github_client.py for full explanation.
        self.ci_legacy_commit_status = ci_cfg.get("use_legacy_commit_status", False)

        self.processed_tickets: set[str] = set()

    def run(self):
        log.info("🤖 PatchWork started. Polling every %ds...", self.poll_interval)
        while True:
            try:
                self._poll_and_process()
            except Exception as e:
                log.error("Unhandled error in poll loop: %s", e)
                traceback.print_exc()
            time.sleep(self.poll_interval)

    def _poll_and_process(self):
        # ── 1. New Jira tickets ────────────────────────────────────────────────
        log.info("🔍 Polling Jira for 'AI Ready to Work' tickets...")
        tickets = self.jira.get_ai_ready_tickets()
        log.info("Found %d new ticket(s).", len(tickets))

        for ticket in tickets:
            if ticket.key in self.processed_tickets:
                continue
            try:
                self._process_ticket(ticket)
                self.processed_tickets.add(ticket.key)
            except Exception as e:
                log.error("Failed to process ticket %s: %s", ticket.key, e)
                self.audit.log(AuditEvent.ERROR, ticket_key=ticket.key,
                               details={"error": str(e), "traceback": traceback.format_exc()},
                               outcome="failed")
                self.jira.add_comment(
                    ticket.key,
                    f"❌ AI Failed\n\n{{code}}{traceback.format_exc()}{{code}}"
                )
                if not self.dry_run.is_dry_run:
                    self.jira.transition_ticket(ticket.key, "Blocked")

        # ── 2. PRs awaiting /ai-fix revisions ─────────────────────────────────
        if not self.dry_run.is_dry_run:
            log.info("🔍 Polling open PRs for /ai-fix comments...")
            revision_tasks = self.pr_poller.get_revision_tasks()
            log.info("Found %d PR(s) needing revision.", len(revision_tasks))
            for task in revision_tasks:
                try:
                    self._process_revision(task)
                except Exception as e:
                    log.error("Failed to revise PR #%d: %s", task.pr_number, e)
                    self.audit.log(AuditEvent.ERROR, ticket_key=task.jira_ticket_key,
                                   details={"pr_number": task.pr_number, "error": str(e)},
                                   outcome="failed")
                    self.pr_poller.add_pr_comment(
                        task.pr_number,
                        f"❌ AI Agent error during revision:\n```\n{traceback.format_exc()}\n```"
                    )

            # ── 3. PRs exhausted revision rounds ──────────────────────────────
            for task in self.pr_poller.get_prs_needing_escalation():
                self._escalate_to_human(task)

            # ── 4. Ready for Review → Ready to Accept when PR is approved ──────
            self._check_pr_approvals_and_transition()

    # ── Initial ticket → PR flow ───────────────────────────────────────────────

    def _process_ticket(self, ticket: AgentTicket):
        log.info("=" * 60)
        log.info("Processing ticket: %s — %s", ticket.key, ticket.summary)

        # If there is no description, we cannot safely infer a repo or fix.
        if not (ticket.description or "").strip():
            log.warning("Ticket %s has no description; marking as Blocked.", ticket.key)
            self.jira.add_comment(
                ticket.key,
                "⚠️ AI Agent cannot work on this ticket because the Jira description "
                "does not contain any details or a Git repository URL.\n\n"
                "Please add a description including the target repository URL, then move "
                "the ticket back to 'AI Ready to Work'."
            )
            if not self.dry_run.is_dry_run:
                self.jira.transition_ticket(ticket.key, "Blocked")
            return

        # If we have a description but could not extract a repo URL, also block.
        if not (ticket.repo_url or "").strip():
            log.warning("Ticket %s description has no Git repo URL; marking as Blocked.", ticket.key)
            self.jira.add_comment(
                ticket.key,
                "⚠️ AI Agent cannot work on this ticket because the Jira description "
                "does not contain a valid Git repository URL.\n\n"
                "Please add the target repository URL (for example "
                "`https://github.com/your-org/your-repo.git`) to the description, then "
                "move the ticket back to 'AI Ready to Work'."
            )
            if not self.dry_run.is_dry_run:
                self.jira.transition_ticket(ticket.key, "Blocked")
            return

        self.audit.log(AuditEvent.TICKET_PICKED_UP, ticket_key=ticket.key,
                       details={"summary": ticket.summary, "labels": ticket.labels,
                                "priority": ticket.priority, "reporter": ticket.reporter})

        repo_url    = ticket.repo_url
        repo_path   = self.github.clone_or_pull(repo_url)
        # Branch naming: patchwork/{jira_story_id}_fix (e.g. patchwork/AVENGERS-5_fix)
        branch_name = f"patchwork/{ticket.key}_fix"

        if not self.dry_run.is_dry_run:
            self.github.create_branch(repo_path, branch_name)

        # ── LLM fix ───────────────────────────────────────────────────────────
        self.audit.log(AuditEvent.FIX_ATTEMPTED, ticket_key=ticket.key,
                       details={"repo_url": repo_url, "branch": branch_name})

        fix_result = self.fixer.analyze_and_fix(ticket, repo_path)

        if not fix_result.success:
            self.audit.log(AuditEvent.FIX_FAILED, ticket_key=ticket.key,
                           details={"error": fix_result.error}, outcome="failed")
            raise RuntimeError(f"LLM could not produce a fix: {fix_result.error}")

        self.audit.log(AuditEvent.FIX_SUCCEEDED, ticket_key=ticket.key,
                       details={"changed_files": fix_result.changed_files,
                                "explanation": fix_result.explanation},
                       outcome="success")

        # ── Scope guard ───────────────────────────────────────────────────────
        scope_result = self.scope.check(fix_result.changed_files, repo_path)

        if scope_result.has_violations:
            self.audit.log(AuditEvent.SCOPE_VIOLATION, ticket_key=ticket.key,
                           details={"blocked": scope_result.blocked,
                                    "allowed": scope_result.allowed,
                                    "reason": scope_result.violation_reason},
                           outcome="partial" if scope_result.allowed else "blocked")

            if scope_result.pr_size_violation:
                # Hard stop — too many files, abort entirely
                msg = (f"⛔ AI needs Human: {scope_result.violation_reason}\n\n"
                       f"Reduce `max_files_changed` in patchwork.yaml or simplify the ticket.")
                self.jira.add_comment(ticket.key, msg)
                if not self.dry_run.is_dry_run:
                    self.jira.transition_ticket(ticket.key, "Blocked")
                return

            if not scope_result.allowed:
                # All files blocked — nothing to commit
                msg = (f"⛔ AI needs Human: all changed files were outside allowed paths.\n\n"
                       f"Blocked: {scope_result.blocked}\n\n"
                       f"Update `allowed_paths` in patchwork.yaml to permit these files.")
                self.jira.add_comment(ticket.key, msg)
                if not self.dry_run.is_dry_run:
                    self.jira.transition_ticket(ticket.key, "Blocked")
                return

            # Some files allowed, some blocked — proceed with allowed subset only
            log.warning("Proceeding with %d allowed file(s); %d blocked.",
                        len(scope_result.allowed), len(scope_result.blocked))
            fix_result.changed_files = scope_result.allowed

        # ── Dry run: post plan to Jira and stop ───────────────────────────────
        if self.dry_run.is_dry_run:
            comment = self.dry_run.build_jira_comment(
                ticket.key, fix_result, scope_result, repo_url, branch_name
            )
            self.jira.add_comment(ticket.key, comment)
            self.audit.log(AuditEvent.DRY_RUN_PLAN, ticket_key=ticket.key,
                           details={"branch": branch_name,
                                    "changed_files": fix_result.changed_files,
                                    "explanation": fix_result.explanation,
                                    "blocked_files": scope_result.blocked if scope_result else []},
                           outcome="dry_run")
            log.info("DRY RUN complete for %s — no code written.", ticket.key)
            return

        # ── Commit, push, open PR ─────────────────────────────────────────────
        self.github.commit_changes(
            repo_path, branch_name,
            f"fix({ticket.key}): {ticket.summary}\n\nAI-generated fix.\nJira: {ticket.key}",
            fix_result.changed_files,
        )

        pr_url = self.github.push_and_create_pr(
            repo_path=repo_path,
            branch_name=branch_name,
            title=f"[{ticket.key}] {ticket.summary}",
            body=self._build_pr_body(ticket, fix_result),
            labels=["patchwork-ai"],
        )
        log.info("PR raised: %s", pr_url)

        self.audit.log(AuditEvent.PR_OPENED, ticket_key=ticket.key,
                       details={"pr_url": pr_url, "branch": branch_name,
                                "files": fix_result.changed_files},
                       outcome="success")

        # ── CI check loop ─────────────────────────────────────────────────────
        ci_passed = True
        if self.ci_enabled:
            ci_passed = self._ci_fix_loop(ticket, repo_path, branch_name, pr_url)

        # ── Update Jira ───────────────────────────────────────────────────────
        status_note = ("✅ All CI checks passed."
                       if ci_passed else
                       f"⚠️ CI checks did not pass after {self.max_ci_retries} attempt(s). "
                       "PR is open for human review.")
        self.jira.add_comment(
            ticket.key,
            f"✅ PatchWork raised a PR:\n{pr_url}\n\n"
            f"*Files changed:*\n" + "\n".join(f"- `{f}`" for f in fix_result.changed_files) +
            f"\n\n*Explanation:*\n{fix_result.explanation}\n\n{status_note}\n\n"
            "_Reviewers: use `/ai-fix` in a comment to request further changes._"
        )
        self.jira.transition_ticket(ticket.key, "Ready for Review")
        self.jira.set_field(ticket.key, "pr_url", pr_url)

        # User preference: once the PR is raised and Jira is updated, delete the
        # local clone to save space. If a /ai-fix review comment appears later,
        # the agent will clone the repo again for that revision round.
        try:
            self.github.cleanup_repo(repo_path)
        except Exception as e:
            log.warning("Failed to clean up local repo for %s: %s", ticket.key, e)

        log.info("✅ Done with %s.", ticket.key)

    # ── CI fix loop ───────────────────────────────────────────────────────────

    def _ci_fix_loop(self, ticket, repo_path, branch_name, pr_url) -> bool:
        # Derive repo owner/name from the PR URL so CI checks are scoped to the
        # correct repository (no global default repo).
        repo_full_name = self.github._repo_full_name_from_pr_url(pr_url)
        for attempt in range(1, self.max_ci_retries + 1):
            log.info("⏳ Waiting for CI (attempt %d/%d)...", attempt, self.max_ci_retries)
            passed, failure_log = self.github.wait_for_ci_checks(
                pr_url=pr_url,
                repo_full_name=repo_full_name,
                timeout=self.ci_timeout,
                use_legacy_commit_status=self.ci_legacy_commit_status,
            )

            self.audit.log(AuditEvent.CI_CHECK_RESULT, ticket_key=ticket.key,
                           details={"attempt": attempt, "passed": passed,
                                    "failure_preview": failure_log[:500] if failure_log else ""},
                           outcome="passed" if passed else "failed")

            if passed:
                return True

            if attempt == self.max_ci_retries:
                pr_number = self.github.get_pr_number(pr_url)
                self.pr_poller.add_pr_comment(
                    repo_full_name,
                    pr_number,
                    f"## ⚠️ CI Still Failing After {self.max_ci_retries} AI Fix Attempts\n\n"
                    f"```\n{failure_log[:2000]}\n```"
                )
                return False

            log.info("🔄 CI failed — asking LLM to fix (attempt %d)...", attempt + 1)
            self.audit.log(AuditEvent.CI_FIX_ATTEMPTED, ticket_key=ticket.key,
                           details={"attempt": attempt + 1})

            enriched = self._inject_ci_failure(ticket, failure_log, attempt)
            fix_result = self.fixer.analyze_and_fix(enriched, repo_path)
            if not fix_result.success:
                return False

            # Scope check on CI fix too
            scope_result = self.scope.check(fix_result.changed_files, repo_path)
            if scope_result.has_violations and not scope_result.allowed:
                log.warning("CI fix blocked by scope guard — aborting CI loop.")
                return False
            if scope_result.allowed:
                fix_result.changed_files = scope_result.allowed

            self.github.commit_changes(
                repo_path, branch_name,
                f"fix({ticket.key}): address CI failure (attempt {attempt})\n\n"
                f"{fix_result.explanation}",
                fix_result.changed_files,
            )
            self.github.push_branch(repo_path, branch_name)
            time.sleep(10)

        return False

    def _inject_ci_failure(self, ticket: AgentTicket, failure_log: str, attempt: int):
        from copy import copy
        enriched = copy(ticket)
        enriched.description = (
            f"{ticket.description}\n\n---\n\n"
            f"## ⚠️ CI FAILURE — Attempt {attempt}\n\n"
            f"Your previous fix was applied but CI failed. Fix the root cause.\n\n"
            f"```\n{failure_log[:4000]}\n```\n\n"
            f"Return only the files that need changing."
        )
        return enriched

    # ── /ai-fix revision flow ─────────────────────────────────────────────────

    def _process_revision(self, task: PRRevisionTask):
        log.info("=" * 60)
        log.info("Revising PR #%d (%s) — round %d/%d",
                 task.pr_number, task.jira_ticket_key,
                 task.revision_count + 1, self.max_revision_rounds)

        self.audit.log(AuditEvent.REVISION_REQUESTED, ticket_key=task.jira_ticket_key,
                       details={"pr_number": task.pr_number,
                                "round": task.revision_count + 1,
                                "comments": [c.body[:200] for c in task.comments]})

        self.pr_poller.mark_comments_addressed(
            task.repo_full_name,
            task.pr_number,
            [c.comment_id for c in task.comments],
        )
        self.jira.add_comment(task.jira_ticket_key,
            f"🔄 Addressing reviewer feedback on PR #{task.pr_number} "
            f"(round {task.revision_count + 1}/{self.max_revision_rounds})...")

        # Derive repo URL from the PR's repository (multi-repo support)
        repo_url = f"https://github.com/{task.repo_full_name}.git"
        repo_path = self.github.clone_or_pull(repo_url)
        self.github.checkout_existing_branch(repo_path, task.branch_name)

        self.audit.log(AuditEvent.REVISION_ATTEMPTED, ticket_key=task.jira_ticket_key,
                       details={"pr_number": task.pr_number, "round": task.revision_count + 1})

        fix_result = self.reviser.revise(task, repo_path)
        if not fix_result.success:
            raise RuntimeError(f"Revision failed: {fix_result.error}")

        # Scope check on revision too
        scope_result = self.scope.check(fix_result.changed_files, repo_path)
        if scope_result.has_violations:
            self.audit.log(AuditEvent.SCOPE_VIOLATION, ticket_key=task.jira_ticket_key,
                           details={"context": "revision", "blocked": scope_result.blocked},
                           outcome="partial")
        if scope_result.allowed:
            fix_result.changed_files = scope_result.allowed

        comment_summary = self._summarise_comments(task.comments)
        self.github.commit_changes(
            repo_path, task.branch_name,
            f"ai-revision({task.jira_ticket_key}): round {task.revision_count + 1}\n\n"
            f"{comment_summary}\n\nAI: {fix_result.explanation}",
            fix_result.changed_files,
        )
        self.github.push_branch(repo_path, task.branch_name)

        self.audit.log(AuditEvent.REVISION_SUCCEEDED, ticket_key=task.jira_ticket_key,
                       details={"pr_number": task.pr_number, "round": task.revision_count + 1,
                                "changed_files": fix_result.changed_files},
                       outcome="success")

        files_list = "\n".join(f"- `{f}`" for f in fix_result.changed_files)
        self.pr_poller.add_pr_comment(
            task.repo_full_name,
            task.pr_number,
            f"## 🤖 AI Revision — Round {task.revision_count + 1}/{self.max_revision_rounds}\n\n"
            f"**Feedback addressed:**\n{comment_summary}\n\n"
            f"**What changed:**\n{fix_result.explanation}\n\n"
            f"**Files updated:**\n{files_list}\n\n"
            f"_Use `/ai-fix` again if needed "
            f"({self.max_revision_rounds - task.revision_count - 1} round(s) remaining)._"
        )
        self.jira.add_comment(task.jira_ticket_key,
            f"✅ Revision round {task.revision_count + 1} complete.\n"
            f"Files: {', '.join(fix_result.changed_files)}")
        # Ticket stays in Ready for Review until PR is approved

        # After completing a revision round, delete the local clone so that
        # future /ai-fix rounds start from a fresh clone of the PR branch.
        try:
            self.github.cleanup_repo(repo_path)
        except Exception as e:
            log.warning("Failed to clean up local repo after revision for %s: %s",
                        task.jira_ticket_key, e)

    # ── Escalation ────────────────────────────────────────────────────────────

    def _escalate_to_human(self, task: PRRevisionTask):
        log.warning("⚠️  Escalating PR #%d after %d rounds.", task.pr_number, self.max_revision_rounds)
        comment_summary = self._summarise_comments(task.comments)
        explanation = (
            f"Exhausted {self.max_revision_rounds} revision rounds. "
            f"Outstanding feedback:\n\n{comment_summary}"
        )
        self.audit.log(AuditEvent.ESCALATED, ticket_key=task.jira_ticket_key,
                       details={"pr_number": task.pr_number,
                                "rounds_exhausted": self.max_revision_rounds,
                                "outstanding_feedback": comment_summary},
                       outcome="escalated")
        self.pr_poller.add_pr_label(task.repo_full_name, task.pr_number, "ai-needs-human")
        self.pr_poller.add_pr_comment(
            task.repo_full_name,
            task.pr_number,
            f"## ⚠️ Human Review Required\n\n"
            f"Made {self.max_revision_rounds} revision attempts but feedback remains unresolved:\n\n"
            f"{comment_summary}\n\n**A human developer needs to take over.**"
        )
        self.jira.add_comment(task.jira_ticket_key,
            f"AI needs Human\n\n{explanation}")
        self.jira.transition_ticket(task.jira_ticket_key, "Blocked")

    # ── Ready for Review → Ready to Accept (PR approved) ─────────────────────

    def _check_pr_approvals_and_transition(self):
        """Poll tickets in Ready for Review; if their PR is approved, transition to Ready to Accept."""
        from agent.jira_client import READY_TO_ACCEPT_STATUS
        pairs = self.jira.get_tickets_ready_for_review()
        for ticket_key, pr_url in pairs:
            try:
                if self.github.is_pr_approved(pr_url):
                    self.jira.transition_ticket(ticket_key, READY_TO_ACCEPT_STATUS)
                    self.jira.add_comment(
                        ticket_key,
                        "✅ PR has been approved. Status moved to Ready to Accept."
                    )
                    log.info("Transitioned %s → Ready to Accept (PR approved).", ticket_key)
            except Exception as e:
                log.warning("Could not check approval for %s (%s): %s", ticket_key, pr_url, e)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _build_pr_body(self, ticket: AgentTicket, fix_result) -> str:
        ci_note = (
            "\n> ⏳ **CI checks running.** PatchWork monitors results "
            "and will push fixes automatically if tests fail.\n"
            if self.ci_enabled else ""
        )
        dry_note = "\n> 🔍 **Note:** This PR was opened in live mode after dry-run review.\n" \
                   if not self.dry_run.is_dry_run else ""
        return (
            f"## 🤖 AI-Generated Fix\n\n"
            f"**Jira:** [{ticket.key}]({self.config['jira']['base_url']}/browse/{ticket.key})"
            f"  **Priority:** {ticket.priority}\n"
            f"{ci_note}{dry_note}\n---\n\n"
            f"### Problem\n{ticket.description}\n\n---\n\n"
            f"### Fix Applied\n{fix_result.explanation}\n\n"
            f"### Files Changed\n"
            + "\n".join(f"- `{f}`" for f in fix_result.changed_files) +
            f"\n\n---\n\n"
            f"### ⚠️ Review Checklist\n"
            f"- [ ] Logic is correct and doesn't introduce regressions\n"
            f"- [ ] Edge cases are handled\n"
            f"- [ ] CI checks pass\n"
            f"- [ ] No unintended side effects\n\n---\n\n"
            f"> 💡 Add `/ai-fix` to any comment to request changes "
            f"(up to {self.max_revision_rounds} rounds).\n\n"
            f"*Auto-generated by PatchWork — {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}*"
        )

    def _summarise_comments(self, comments) -> str:
        lines = []
        for c in comments:
            loc = (f"`{c.file_path}` line {c.line}" if c.file_path and c.line else
                   f"`{c.file_path}`" if c.file_path else "General comment")
            lines.append(f"- **@{c.author}** ({loc}): {c.body[:200]}")
        return "\n".join(lines)

    @staticmethod
    def _slugify(text: str) -> str:
        import re
        return re.sub(r"[^a-z0-9]+", "-", text.lower()[:40]).strip("-")
