"""
trust/audit.py — PatchWork Audit Logger

A completely standalone component. Nothing in the agent imports from here
except the orchestrator. The logger knows nothing about the agent internals —
it only receives structured events and writes them to a JSONL file.

Log format: one JSON object per line (JSONL).
Each line is a self-contained audit record that can be:
  - Ingested into Splunk / Datadog / CloudWatch as-is
  - Read with: cat logs/audit.jsonl | python -m json.tool
  - Queried with: jq 'select(.event_type=="PR_OPENED")' logs/audit.jsonl

To swap the sink later (e.g. write to a database or ship to a cloud service),
subclass AuditLogger and override _write_event(). Nothing else needs to change.
"""

import json
import logging
import os
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


class AuditEvent(str, Enum):
    """All possible audit event types. Extend here when adding new agent capabilities."""
    TICKET_PICKED_UP    = "TICKET_PICKED_UP"     # Agent accepted a ticket after double-wall check
    DRY_RUN_PLAN        = "DRY_RUN_PLAN"         # Dry run: what would have happened
    SCOPE_VIOLATION     = "SCOPE_VIOLATION"       # File rejected by scope guard
    PR_SIZE_VIOLATION   = "PR_SIZE_VIOLATION"     # Too many files or lines changed
    FIX_ATTEMPTED       = "FIX_ATTEMPTED"         # LLM called for initial fix
    FIX_SUCCEEDED       = "FIX_SUCCEEDED"         # Patch applied successfully
    FIX_FAILED          = "FIX_FAILED"            # LLM returned no usable fix
    CI_CHECK_RESULT     = "CI_CHECK_RESULT"       # CI passed or failed
    CI_FIX_ATTEMPTED    = "CI_FIX_ATTEMPTED"      # LLM called to fix a CI failure
    PR_OPENED           = "PR_OPENED"             # PR raised on GitHub
    REVISION_REQUESTED  = "REVISION_REQUESTED"    # /ai-fix triggered by reviewer
    REVISION_ATTEMPTED  = "REVISION_ATTEMPTED"    # LLM called for revision
    REVISION_SUCCEEDED  = "REVISION_SUCCEEDED"    # Revision committed and pushed
    ESCALATED           = "ESCALATED"             # Handed off to human
    ERROR               = "ERROR"                 # Unhandled exception


class AuditLogger:
    """
    Writes structured JSONL audit records to logs/audit.jsonl.

    Usage:
        audit = AuditLogger(config)
        audit.log(AuditEvent.TICKET_PICKED_UP, ticket_key="PROJ-42",
                  details={"summary": "Fix NPE in UserService", "labels": ["PatchWork","AI"]})

    Each record written to disk:
        {
          "ts":         "2026-03-11T14:22:01.234Z",
          "event_type": "TICKET_PICKED_UP",
          "ticket_key": "PROJ-42",
          "run_id":     "pw-20260311-142201",
          "dry_run":    false,
          "details":    { ... }
        }
    """

    def __init__(self, config: dict):
        audit_cfg  = config.get("trust", {}).get("audit", {})
        log_dir    = Path(audit_cfg.get("log_dir", "logs"))
        log_dir.mkdir(parents=True, exist_ok=True)

        self.log_path  = log_dir / audit_cfg.get("log_file", "audit.jsonl")
        self.dry_run   = config.get("trust", {}).get("dry_run", False)
        self.run_id    = self._make_run_id()
        self.enabled   = audit_cfg.get("enabled", True)

        if self.enabled:
            log.info("AuditLogger initialised → %s  (run_id=%s)", self.log_path, self.run_id)
        else:
            log.info("AuditLogger DISABLED via config.")

    # ── Public API ────────────────────────────────────────────────────────────

    def log(
        self,
        event_type: AuditEvent,
        ticket_key: str = "",
        details: dict[str, Any] = None,
        outcome: str = "",
    ):
        """Write one audit record. Safe to call from anywhere — never raises."""
        if not self.enabled:
            return
        try:
            record = {
                "ts":         datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "event_type": event_type.value,
                "ticket_key": ticket_key,
                "run_id":     self.run_id,
                "dry_run":    self.dry_run,
                "outcome":    outcome,
                "details":    details or {},
            }
            self._write_event(record)
            log.debug("AUDIT %s  ticket=%s  outcome=%s", event_type.value, ticket_key, outcome)
        except Exception as e:
            # Audit failures must never crash the agent
            log.warning("AuditLogger write failed (non-fatal): %s", e)

    # ── Override this method to ship events elsewhere ─────────────────────────

    def _write_event(self, record: dict):
        """Append one JSON record to the JSONL file."""
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, default=str) + "\n")

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _make_run_id() -> str:
        return "pw-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
