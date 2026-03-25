"""
trust/dry_run.py — PatchWork Dry Run Guard

When dry_run = true in config.yaml, the agent:
  1. Reads the Jira ticket                    ✓  (real)
  2. Clones the repo                          ✓  (real)
  3. Calls the LLM and computes the patch     ✓  (real — we want to see what it WOULD do)
  4. Does NOT commit or push                  ✗  (skipped)
  5. Does NOT open a GitHub PR                ✗  (skipped)
  6. Does NOT transition Jira status          ✗  (skipped)
  7. Posts a Jira comment describing the plan ✓  (real — so the team can review)
  8. Writes a full audit event                ✓  (real)

This lets a team build confidence in PatchWork before giving it write access.
They can run it for a week in dry-run mode, read the Jira comments, and judge
whether they'd have been happy with those PRs.
"""

import logging
from pathlib import Path

log = logging.getLogger(__name__)


class DryRunGuard:
    """
    Passed into the orchestrator. The orchestrator checks is_dry_run before
    every write operation and delegates the Jira comment to this class.
    """

    def __init__(self, config: dict):
        self.enabled = config.get("trust", {}).get("dry_run", False)
        if self.enabled:
            log.warning(
                "=" * 60 + "\n"
                "  DRY RUN MODE ENABLED\n"
                "  PatchWork will NOT commit, push, or open PRs.\n"
                "  It WILL call the LLM and post Jira comments.\n" +
                "=" * 60
            )

    @property
    def is_dry_run(self) -> bool:
        return self.enabled

    def build_jira_comment(
        self,
        ticket_key: str,
        fix_result,
        scope_result,
        repo_url: str,
        branch_name: str,
    ) -> str:
        """
        Build the Jira comment that describes what PatchWork WOULD have done.
        Posted even in dry-run mode so the team can review the plan.
        """
        files_section = "\n".join(f"  - `{f}`" for f in fix_result.changed_files)
        blocked_section = ""
        if scope_result and scope_result.blocked:
            blocked_section = (
                f"\n\n⚠️ *Scope guard blocked {len(scope_result.blocked)} file(s):*\n"
                + "\n".join(f"  - `{f}` (outside allowed paths)" for f in scope_result.blocked)
            )

        return (
            f"🔍 *DRY RUN — PatchWork analysis for {ticket_key}*\n\n"
            f"*What I would have done:*\n"
            f"1. Created branch `{branch_name}` from `{repo_url}`\n"
            f"2. Changed {len(fix_result.changed_files)} file(s):\n{files_section}\n"
            f"3. Opened a PR with the following explanation:\n\n"
            f"_{fix_result.explanation}_"
            f"{blocked_section}\n\n"
            f"*No code was committed or pushed. This is a dry run.*\n"
            f"Set `trust.dry_run: false` in config.yaml to enable real execution."
        )
