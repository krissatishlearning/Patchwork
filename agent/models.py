"""
Shared data models for the AI Dev Agent.
"""
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class AgentTicket:
    """Represents a Jira ticket ready for AI processing."""
    key: str                          # e.g. "PROJ-123"
    summary: str                      # Ticket title
    description: str                  # Full description with context + fix instructions
    repo_url: Optional[str] = None    # Git repo URL (if specified in ticket)
    base_branch: str = "main"         # Branch to branch off from
    labels: list = field(default_factory=list)
    priority: str = "Medium"
    reporter: str = ""
    assignee: str = ""


@dataclass
class FixResult:
    """Result of Claude's analysis and fix attempt."""
    success: bool
    changed_files: list[str] = field(default_factory=list)
    explanation: str = ""
    error: str = ""
    diff: str = ""


@dataclass
class ReviewComment:
    """A single PR review comment that triggered /ai-fix."""
    comment_id: int
    body: str                   # Full comment text (includes /ai-fix and reviewer feedback)
    author: str
    file_path: Optional[str]    # Specific file the comment is on (None = PR-level comment)
    line: Optional[int]         # Line number in the file (None if not a line comment)
    created_at: str


@dataclass
class PRRevisionTask:
    """Represents an open AI-raised PR that needs a revision pass."""
    pr_number: int
    pr_url: str
    branch_name: str
    repo_full_name: str         # e.g. "myorg/myrepo"
    jira_ticket_key: str
    revision_count: int         # How many AI revision rounds have happened
    comments: list[ReviewComment] = field(default_factory=list)  # Unaddressed /ai-fix comments
