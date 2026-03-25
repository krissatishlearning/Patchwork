"""
GitHub Client - Clones repos, creates branches, commits, and raises PRs.
Uses subprocess-based git commands for local operations and PyGitHub for the API.
"""

import os
import logging
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote

from github import Github, GithubException

log = logging.getLogger(__name__)


class GitHubClient:
    def __init__(self, config: dict):
        self.token = config["token"]
        self.workspace = Path(config.get("workspace_dir", "/tmp/ai-agent-repos"))
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.gh = Github(self.token)

    def clone_or_pull(self, repo_url: str) -> Path:
        """Clone the repo if not present locally, or pull latest changes."""
        repo_name = repo_url.rstrip("/").split("/")[-1].replace(".git", "")
        repo_path = self.workspace / repo_name

        # Inject token into HTTPS URL for auth
        authed_url = self._inject_token(repo_url)

        if repo_path.exists():
            log.info("Repo already cloned. Pulling latest from origin...")
            try:
                self._run_git(["git", "fetch", "origin"], repo_path)
                # Determine default branch
                default_branch = self._get_default_branch(repo_path)
                self._run_git(["git", "checkout", default_branch], repo_path)
                self._run_git(["git", "pull", "origin", default_branch], repo_path)
            except RuntimeError as e:
                msg = str(e).lower()
                # If working tree/index is in a conflicted state, drop the local clone
                # so the next step can start from a clean clone.
                if (
                    "needs merge" in msg
                    or "resolve your current index first" in msg
                    or "unmerged" in msg
                ):
                    log.warning(
                        "Local repo %s is in a conflicted state while checking out/pulling "
                        "default branch. Deleting local clone and recloning from remote.",
                        repo_path,
                    )
                    self.cleanup_repo(repo_path)
                    log.info("Cloning repo fresh after conflict: %s", repo_url)
                    self._run_git(["git", "clone", authed_url, str(repo_path)], self.workspace)
                else:
                    raise
        else:
            log.info("Cloning repo: %s", repo_url)
            self._run_git(["git", "clone", authed_url, str(repo_path)], self.workspace)

        return repo_path

    def create_branch(self, repo_path: Path, branch_name: str, base_branch: str = None):
        """
        Create and checkout a branch from the base branch.
        If the branch already exists (locally or on origin), check it out and pull instead.
        """
        if base_branch is None:
            base_branch = self._get_default_branch(repo_path)

        # Check if branch already exists (from a previous run or existing PR)
        if self._branch_exists(repo_path, branch_name):
            log.info("Branch %s already exists — checking out and pulling.", branch_name)
            self.checkout_existing_branch(repo_path, branch_name)
            return

        # Ensure we start from latest base
        self._run_git(["git", "checkout", base_branch], repo_path)
        self._run_git(["git", "pull", "origin", base_branch], repo_path)

        # Create new branch
        self._run_git(["git", "checkout", "-b", branch_name], repo_path)
        log.info("Checked out new branch: %s", branch_name)

    def _branch_exists(self, repo_path: Path, branch_name: str) -> bool:
        """True if branch exists locally or on origin."""
        try:
            self._run_git(["git", "rev-parse", "--verify", branch_name], repo_path)
            return True
        except RuntimeError:
            pass
        try:
            self._run_git(["git", "rev-parse", "--verify", f"origin/{branch_name}"], repo_path)
            return True
        except RuntimeError:
            pass
        return False

    def commit_changes(self, repo_path: Path, branch_name: str, commit_message: str, changed_files: list[str]):
        """Stage and commit the changed files. If nothing is staged (e.g. only some files in list were modified),
        stage all remaining modified tracked files so the commit succeeds."""
        for file_path in changed_files:
            self._run_git(["git", "add", file_path], repo_path)

        # If nothing staged (e.g. those files already committed or only other files modified), stage all modified
        try:
            self._run_git(["git", "diff", "--cached", "--quiet"], repo_path)
            # Exit 0 = no staged changes; stage any other modified files
            self._run_git(["git", "add", "-u"], repo_path)
        except RuntimeError:
            pass  # Exit non-zero = we have staged changes; proceed to commit

        self._run_git(["git", "config", "user.email", "ai-agent@yourorg.com"], repo_path)
        self._run_git(["git", "config", "user.name", "AI Dev Agent"], repo_path)

        try:
            self._run_git(["git", "commit", "-m", commit_message], repo_path)
        except RuntimeError as e:
            err = str(e).lower()
            if ("nothing added" in err or "no changes" in err or
                    "nothing to commit" in err or "working tree clean" in err):
                log.warning("No changes to commit (working tree clean or fix already committed).")
                return
            raise
        log.info("Committed on branch %s", branch_name)

    def push_and_create_pr(
        self,
        repo_path: Path,
        branch_name: str,
        title: str,
        body: str,
        base_branch: str = None,
        labels: list[str] = None,
    ) -> str:
        """Push branch to origin and open a PR via GitHub API."""
        self.push_branch(repo_path, branch_name)

        # Create PR via GitHub API
        remote_url = self._get_remote_url(repo_path)
        repo_full_name = self._resolve_repo_full_name(remote_url)
        gh_repo = self.gh.get_repo(repo_full_name)

        if base_branch is None:
            base_branch = gh_repo.default_branch

        try:
            pr = gh_repo.create_pull(
                title=title,
                body=body,
                head=branch_name,
                base=base_branch,
                draft=False,
            )
            log.info("PR created: #%d - %s", pr.number, pr.html_url)

            # Apply labels (create them if they don't exist)
            for label_name in (labels or []):
                try:
                    gh_repo.get_label(label_name)
                except Exception:
                    gh_repo.create_label(label_name, color="0075ca")
                pr.add_to_labels(label_name)

            return pr.html_url
        except GithubException as e:
            # PR already exists for this branch (e.g. re-run after branch existed)
            err_text = str(e).lower()
            if getattr(e, "data", None):
                err_text += " " + str(e.data).lower()
            if e.status == 422 and "already exists" in err_text:
                for head in (branch_name, f"{repo_full_name.split('/')[0]}:{branch_name}"):
                    existing = list(gh_repo.get_pulls(state="open", head=head))
                    if existing:
                        pr_url = existing[0].html_url
                        log.info("PR already exists for branch %s — using %s", branch_name, pr_url)
                        return pr_url
            log.error("Failed to create PR: %s", e)
            raise

    def push_branch(self, repo_path: Path, branch_name: str):
        """Push a branch to origin."""
        remote_url = self._get_remote_url(repo_path)
        authed_url = self._inject_token(remote_url)
        self._run_git(["git", "push", authed_url, f"{branch_name}:{branch_name}"], repo_path)
        log.info("Pushed branch: %s", branch_name)

    def checkout_existing_branch(self, repo_path: Path, branch_name: str):
        """
        Checkout an existing branch (local or remote). Pull latest from our branch if on origin,
        then always merge the repo's default branch (e.g. main) so we have the latest changes.
        """
        self._run_git(["git", "fetch", "origin"], repo_path)
        try:
            self._run_git(["git", "checkout", branch_name], repo_path)
        except RuntimeError:
            # Branch not yet tracked locally — fetch and track it
            self._run_git(["git", "fetch", "origin", branch_name], repo_path)
            self._run_git(["git", "checkout", "-b", branch_name, f"origin/{branch_name}"], repo_path)
        # Pull our branch from origin only if it exists there (local-only branch has no remote ref)
        try:
            self._run_git(["git", "pull", "origin", branch_name], repo_path)
        except RuntimeError as e:
            if "couldn't find remote ref" in str(e).lower() or "unknown revision" in str(e).lower():
                log.debug("Branch %s has no remote ref yet — staying on local branch.", branch_name)
            else:
                raise
        # Always merge latest from default branch (main) so we're up to date with the repo
        default_branch = self._get_default_branch(repo_path)
        try:
            self._run_git(["git", "merge", f"origin/{default_branch}", "--no-edit"], repo_path)
            log.info("Merged latest from origin/%s into %s.", default_branch, branch_name)
        except RuntimeError as e:
            msg = str(e).lower()
            if "already up to date" in msg:
                log.debug("Branch %s already up to date with origin/%s.", branch_name, default_branch)
            elif "merge conflict" in msg or "automatic merge failed" in msg or "conflict (content)" in msg:
                # User preference: if we hit a local conflict while updating the branch,
                # drop the local clone so the next run starts from a clean state cloned from Git.
                log.warning(
                    "Merge conflict while merging origin/%s into %s. "
                    "Deleting local clone at %s so next run reclones from remote.",
                    default_branch,
                    branch_name,
                    repo_path,
                )
                try:
                    import shutil

                    shutil.rmtree(repo_path, ignore_errors=True)
                except Exception as cleanup_err:
                    log.error("Failed to delete local repo at %s: %s", repo_path, cleanup_err)
                raise
            else:
                raise
        log.info("Checked out branch: %s", branch_name)

    def cleanup_repo(self, repo_path: Path):
        """Remove the local clone to save space. Safe to call even if path is missing."""
        try:
            if repo_path.exists():
                shutil.rmtree(repo_path, ignore_errors=True)
                log.info("Deleted local clone at %s", repo_path)
        except Exception as e:
            log.warning("Failed to delete local clone at %s: %s", repo_path, e)

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    def _run_git(self, cmd: list[str], cwd: Path) -> str:
        """Run a git command and return stdout."""
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"  # Never prompt for credentials
        result = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            env=env,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"Git command failed: {' '.join(cmd)}\n"
                f"stdout: {result.stdout}\nstderr: {result.stderr}"
            )
        return result.stdout.strip()

    def _inject_token(self, url: str) -> str:
        """Inject GitHub token into HTTPS URL. Token is URL-encoded so colons/special chars don't break parsing.
        Strips any existing credentials (e.g. from a prior clone) so we never double-inject."""
        if not url.startswith("https://") or not self.token:
            return url
        # Remove existing credentials so clone URL with token doesn't get token added again on push
        if "@" in url[8:]:  # after "https://"
            idx = url.index("@", 8)
            url = "https://" + url[idx + 1:]
        encoded = quote(self.token, safe="")
        return url.replace("https://", f"https://x-access-token:{encoded}@", 1)

    def _get_default_branch(self, repo_path: Path) -> str:
        try:
            result = self._run_git(
                ["git", "symbolic-ref", "refs/remotes/origin/HEAD", "--short"],
                repo_path
            )
            return result.replace("origin/", "")
        except Exception:
            return "main"

    def _get_remote_url(self, repo_path: Path) -> str:
        return self._run_git(["git", "remote", "get-url", "origin"], repo_path)

    def _resolve_repo_full_name(self, remote_url: str) -> str:
        """Extract 'owner/repo' from a GitHub remote URL."""
        url = remote_url.replace(".git", "")
        if "github.com/" in url:
            parts = url.split("github.com/")[-1].split("/")
            return f"{parts[0]}/{parts[1]}"
        raise ValueError(f"Could not parse GitHub repo from remote URL: {remote_url!r}")

    def get_pr_number(self, pr_url: str) -> int:
        """Extract PR number from a GitHub PR URL."""
        return int(pr_url.rstrip("/").split("/")[-1])

    def _repo_full_name_from_pr_url(self, pr_url: str) -> str:
        """Parse owner/repo from a GitHub PR URL (e.g. https://github.com/org/repo/pull/123)."""
        parts = pr_url.rstrip("/").replace("https://github.com/", "").replace("http://github.com/", "").split("/")
        if len(parts) >= 2:
            return f"{parts[0]}/{parts[1]}"
        raise ValueError(f"Could not parse repo name from PR URL: {pr_url!r}")

    def is_pr_approved(self, pr_url: str, repo_full_name: str = None) -> bool:
        """
        Return True if the PR has at least one APPROVED review.
        Used to transition Jira from 'Ready for Review' to 'Ready to Accept'.
        """
        repo_full_name = repo_full_name or self._repo_full_name_from_pr_url(pr_url)
        pr_number = self.get_pr_number(pr_url)
        gh_repo = self.gh.get_repo(repo_full_name)
        pr = gh_repo.get_pull(pr_number)
        reviews = list(pr.get_reviews())
        # Consider approved if any review has state APPROVED
        for r in reviews:
            if getattr(r, "state", None) == "APPROVED":
                log.info("PR #%d has approval from %s.", pr_number, getattr(r.user, "login", "?"))
                return True
        return False

    def wait_for_ci_checks(
        self,
        pr_url: str,
        repo_full_name: str = None,
        timeout: int = 600,
        poll_interval: int = 15,
        use_legacy_commit_status: bool = False,
    ) -> tuple[bool, str]:
        """
        Poll CI results for a PR until all checks complete or timeout.

        TWO MODES — controlled by the feature flag `use_legacy_commit_status`:

        Mode A — GitHub Check Runs (default, use_legacy_commit_status=False):
            Works with: GitHub Actions, CircleCI, Jenkins with GitHub Checks plugin.
            Jenkins setup: install "GitHub Checks" plugin, enable "Publish checks"
            in your Jenkinsfile. PatchWork reads results via get_check_runs() API.

        Mode B — Legacy Commit Status (use_legacy_commit_status=True):
            Works with: older Jenkins using the plain GitHub plugin (no Checks plugin),
            or any CI that calls the GitHub Statuses API (/statuses endpoint) directly.
            Enable this flag if your Jenkins posts "Build Status" as a commit status
            rather than a check run — you'll see it as a coloured dot on the commit
            in GitHub, not as a named check in the PR checks panel.

        Config (config.yaml):
            ci:
              use_legacy_commit_status: false   # default — GitHub Check Runs
              # use_legacy_commit_status: true  # enable for legacy Jenkins

        Returns:
            (passed: bool, log_summary: str)
        """
        import time

        # If no repo_full_name is provided, derive it from the PR URL.
        repo_full_name = repo_full_name or self._repo_full_name_from_pr_url(pr_url)
        gh_repo   = self.gh.get_repo(repo_full_name)
        pr_number = self.get_pr_number(pr_url)
        pr        = gh_repo.get_pull(pr_number)
        head_sha  = pr.head.sha

        mode_label = "legacy commit status" if use_legacy_commit_status else "GitHub check runs"
        log.info(
            "Waiting for CI on PR #%d (SHA %s, mode=%s, timeout=%ds)...",
            pr_number, head_sha[:8], mode_label, timeout,
        )

        deadline = time.time() + timeout
        while time.time() < deadline:

            if use_legacy_commit_status:
                passed, summary = self._poll_commit_status(gh_repo, head_sha, pr_number)
            else:
                passed, summary = self._poll_check_runs(gh_repo, head_sha, pr_number)

            # None means "still pending — keep waiting"
            if passed is not None:
                return passed, summary

            log.debug("CI still running, polling again in %ds...", poll_interval)
            time.sleep(poll_interval)

        log.warning("CI timeout reached for PR #%d after %ds.", pr_number, timeout)
        return False, f"CI checks timed out after {timeout}s — unable to confirm test results."

    # ── Mode A: GitHub Check Runs ─────────────────────────────────────────────

    def _poll_check_runs(
        self, gh_repo, head_sha: str, pr_number: int
    ) -> tuple[bool | None, str]:
        """
        Poll GitHub Check Runs API.
        Returns (None, "") while checks are still running.
        Returns (True, "") on all-pass, (False, summary) on any failure.
        """
        runs = list(gh_repo.get_commit(head_sha).get_check_runs())

        if not runs:
            log.debug("No check runs registered yet for SHA %s.", head_sha[:8])
            return None, ""

        all_done = all(r.status == "completed" for r in runs)
        if not all_done:
            pending = sum(1 for r in runs if r.status != "completed")
            log.debug("%d check run(s) still pending on PR #%d.", pending, pr_number)
            return None, ""

        failed = [r for r in runs if r.conclusion not in ("success", "skipped", "neutral")]
        if not failed:
            log.info("✅ All check runs passed for PR #%d.", pr_number)
            return True, ""

        log.warning("❌ %d check run(s) failed for PR #%d.", len(failed), pr_number)
        return False, self._summarise_failed_checks(failed, gh_repo, head_sha)

    # ── Mode B: Legacy Commit Status ──────────────────────────────────────────

    def _poll_commit_status(
        self, gh_repo, head_sha: str, pr_number: int
    ) -> tuple[bool | None, str]:
        """
        Poll the legacy GitHub Commit Statuses API (get_combined_status).
        Used when Jenkins reports build results via the plain GitHub plugin
        rather than the GitHub Checks plugin.

        Combined state values:
            "success"  → all statuses green
            "failure"  → one or more failed
            "error"    → CI system error
            "pending"  → still running
        Returns (None, "") while pending.
        """
        combined = gh_repo.get_commit(head_sha).get_combined_status()
        state    = combined.state   # "success" | "failure" | "error" | "pending"
        statuses = list(combined.statuses)

        log.debug(
            "Commit status for PR #%d: %s (%d context(s))",
            pr_number, state, len(statuses),
        )

        if state == "pending" or not statuses:
            return None, ""

        if state == "success":
            log.info("✅ All commit statuses passed for PR #%d.", pr_number)
            return True, ""

        # failure or error
        failed = [s for s in statuses if s.state in ("failure", "error")]
        summary_lines = [
            f"CI FAILURES via commit status ({len(failed)} context(s) failed on {head_sha[:8]}):\n"
        ]
        for s in failed:
            summary_lines.append(f"### {s.context}  [state: {s.state}]")
            summary_lines.append(f"  Description: {s.description or 'none'}")
            summary_lines.append(f"  Details: {s.target_url or 'no URL provided'}")
            summary_lines.append("")

        summary = "\n".join(summary_lines)
        log.warning("❌ Commit status failure for PR #%d:\n%s", pr_number, summary[:500])
        return False, summary

    def _summarise_failed_checks(self, failed_runs, gh_repo, head_sha: str) -> str:
        """Build a concise failure summary to feed back to the LLM."""
        lines = [f"CI FAILURES ({len(failed_runs)} check(s) failed on {head_sha[:8]}):\n"]
        for run in failed_runs:
            lines.append(f"### {run.name}  [conclusion: {run.conclusion}]")
            # Fetch the annotations (test failure details) if available
            try:
                annotations = list(run.get_annotations())
                if annotations:
                    for ann in annotations[:20]:   # cap at 20 lines to stay within context
                        lines.append(
                            f"  {ann.path}:{ann.start_line} [{ann.annotation_level}] {ann.message}"
                        )
                else:
                    lines.append(f"  No annotations available. Check: {run.html_url}")
            except Exception:
                lines.append(f"  Could not fetch annotations. Check: {run.html_url}")
            lines.append("")

        return "\n".join(lines)
