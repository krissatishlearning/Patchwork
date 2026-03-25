"""
trust/scope_guard.py — PatchWork Scope Guard

Validates that files the LLM wants to change are within the allowed scope
defined in patchwork.yaml (in the target repo root) or config.yaml.

TWO sources of scope rules (repo-level takes priority):
  1. patchwork.yaml in the cloned repo root   ← team controls this
  2. config.yaml trust.scope section          ← PatchWork operator controls this

Rules:
  - allowed_paths: only files under these dirs are permitted
  - blocked_paths: files under these dirs are always rejected (wins over allowed)
  - max_files_changed: reject the whole batch if too many files
  - max_lines_changed: reject the whole batch if diff is too large

If no patchwork.yaml and no scope config exists, all files are allowed
(backwards compatible with existing behaviour).
"""

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

# Filename the target repo places in its root to control PatchWork's scope
REPO_CONFIG_FILE = "patchwork.yaml"


@dataclass
class ScopeResult:
    allowed: list[str]      = field(default_factory=list)   # files that passed
    blocked: list[str]      = field(default_factory=list)   # files that were rejected
    violation_reason: str   = ""                             # human-readable reason
    pr_size_violation: bool = False

    @property
    def has_violations(self) -> bool:
        return bool(self.blocked) or self.pr_size_violation

    @property
    def passed(self) -> bool:
        return bool(self.allowed) and not self.pr_size_violation


class ScopeGuard:
    """
    Instantiate once per orchestrator run. Call check() after every LLM fix.
    """

    def __init__(self, config: dict):
        scope_cfg = config.get("trust", {}).get("scope", {})
        self.default_allowed   = scope_cfg.get("allowed_paths", [])
        self.default_blocked   = scope_cfg.get("blocked_paths", [])
        self.max_files         = scope_cfg.get("max_files_changed", 0)    # 0 = no limit
        self.max_lines         = scope_cfg.get("max_lines_changed", 0)    # 0 = no limit
        log.info(
            "ScopeGuard initialised — max_files=%s  max_lines=%s  "
            "default_allowed=%s  default_blocked=%s",
            self.max_files or "unlimited", self.max_lines or "unlimited",
            self.default_allowed or "all", self.default_blocked or "none",
        )

    def check(
        self,
        changed_files: list[str],
        repo_path: Path,
        diff_lines: int = 0,
    ) -> ScopeResult:
        """
        Validate changed_files against scope rules.

        Args:
            changed_files: relative paths from repo root (as returned by LLM)
            repo_path:     path to the cloned repo (to look for patchwork.yaml)
            diff_lines:    total lines added+removed (0 = skip line check)

        Returns:
            ScopeResult with allowed/blocked split and any violation reason.
        """
        allowed_paths, blocked_paths, max_files, max_lines = self._load_rules(repo_path)

        result = ScopeResult()

        # ── PR size checks ────────────────────────────────────────────────────
        if max_files and len(changed_files) > max_files:
            result.pr_size_violation = True
            result.violation_reason = (
                f"PR size violation: LLM wants to change {len(changed_files)} files "
                f"but max_files_changed = {max_files}. "
                f"Files: {changed_files}"
            )
            log.warning(result.violation_reason)
            return result

        if max_lines and diff_lines and diff_lines > max_lines:
            result.pr_size_violation = True
            result.violation_reason = (
                f"PR size violation: diff is {diff_lines} lines "
                f"but max_lines_changed = {max_lines}."
            )
            log.warning(result.violation_reason)
            return result

        # ── Per-file path checks ──────────────────────────────────────────────
        for rel_path in changed_files:
            if self._is_blocked(rel_path, blocked_paths):
                log.warning("SCOPE BLOCKED: %s matches blocked_paths %s", rel_path, blocked_paths)
                result.blocked.append(rel_path)
            elif allowed_paths and not self._is_allowed(rel_path, allowed_paths):
                log.warning("SCOPE BLOCKED: %s not in allowed_paths %s", rel_path, allowed_paths)
                result.blocked.append(rel_path)
            else:
                result.allowed.append(rel_path)

        if result.blocked:
            result.violation_reason = (
                f"Scope violation: {len(result.blocked)} file(s) outside permitted paths were "
                f"rejected: {result.blocked}"
            )

        return result

    # ── Rule loading ──────────────────────────────────────────────────────────

    def _load_rules(self, repo_path: Path):
        """
        Load scope rules. patchwork.yaml in repo root takes priority over config.yaml defaults.
        """
        repo_config = repo_path / REPO_CONFIG_FILE
        if repo_config.exists():
            try:
                import yaml
                with open(repo_config) as f:
                    rc = yaml.safe_load(f) or {}
                allowed = rc.get("allowed_paths", self.default_allowed)
                blocked = rc.get("blocked_paths", self.default_blocked)
                max_f   = rc.get("max_files_changed", self.max_files)
                max_l   = rc.get("max_lines_changed", self.max_lines)
                log.info("Loaded scope rules from %s", repo_config)
                return allowed, blocked, max_f, max_l
            except Exception as e:
                log.warning("Could not parse %s: %s — using config defaults.", repo_config, e)

        return self.default_allowed, self.default_blocked, self.max_files, self.max_lines

    # ── Path matching ─────────────────────────────────────────────────────────

    @staticmethod
    def _is_blocked(rel_path: str, blocked_paths: list[str]) -> bool:
        p = Path(rel_path)
        return any(
            p == Path(b) or Path(b) in p.parents
            for b in blocked_paths
        )

    @staticmethod
    def _is_allowed(rel_path: str, allowed_paths: list[str]) -> bool:
        p = Path(rel_path)
        return any(
            p == Path(a) or Path(a) in p.parents
            for a in allowed_paths
        )
