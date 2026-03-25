"""
trust/ — PatchWork Trust Layer

Standalone components that provide safety, auditability, and control.
None of these modules import from agent/ — they are pure utilities.

Components:
    AuditLogger   — writes structured JSONL audit records
    ScopeGuard    — validates file paths against allowed/blocked rules
    DryRunGuard   — intercepts write operations in dry-run mode

Usage in orchestrator:
    from trust.audit      import AuditLogger, AuditEvent
    from trust.scope_guard import ScopeGuard
    from trust.dry_run    import DryRunGuard
"""
from trust.audit       import AuditLogger, AuditEvent
from trust.scope_guard import ScopeGuard
from trust.dry_run     import DryRunGuard

__all__ = ["AuditLogger", "AuditEvent", "ScopeGuard", "DryRunGuard"]
