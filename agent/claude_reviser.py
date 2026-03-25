"""
Reviser — re-invokes the LLM with current branch code + reviewer feedback.
Uses the shared LLM client (Claude or Ollama) — controlled by config.yaml.
"""

import os
import json
import logging
import re
from pathlib import Path

from agent.llm_client import build_llm_client
from agent.models import PRRevisionTask, FixResult, ReviewComment

log = logging.getLogger(__name__)

MAX_FILE_CHARS  = 12_000
MAX_FILES       = 15
CODE_EXTENSIONS = {
    ".py", ".java", ".ts", ".tsx", ".js", ".jsx",
    ".cs", ".go", ".rb", ".php", ".kt", ".swift", ".cpp", ".c", ".h"
}
SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".gradle", "build",
    "dist", "target", ".idea", ".vscode", "vendor", "venv", ".env"
}


class ClaudeReviser:
    def __init__(self, config: dict):
        self.llm = build_llm_client(config)

    def revise(self, task: PRRevisionTask, repo_path: Path) -> FixResult:
        source_files = self._collect_source_files(repo_path)
        if not source_files:
            return FixResult(success=False, error="No source files found in repository.")

        system_prompt = self._build_system_prompt()
        user_message  = self._build_user_message(task, source_files)

        log.info("Sending revision request to LLM (round %d)...", task.revision_count + 1)
        raw_text = self.llm.complete(system_prompt, user_message)

        return self._parse_and_apply(raw_text, repo_path)

    def _build_system_prompt(self) -> str:
        return """You are an expert software engineer acting as the AI author of a pull request.
A human code reviewer has left feedback on your PR using the /ai-fix trigger.

1. Read ALL reviewer comments carefully.
2. Review the CURRENT state of the source files.
3. Apply ONLY the changes the reviewer asked for — do not change anything else.
4. Respond ONLY with a valid JSON object in the schema below. No prose before or after.

RESPONSE SCHEMA:
{
  "explanation": "What reviewer feedback you addressed and how (2-5 sentences)",
  "files": [
    {
      "path": "relative/path/from/repo/root/to/file.ext",
      "content": "COMPLETE updated file content"
    }
  ]
}

RULES:
- Return COMPLETE file content, never partial diffs or snippets.
- Only include files you actually changed.
- Be surgical: address reviewer feedback precisely, don't refactor anything else.
- If you cannot fulfil the request safely, set "files": [] and explain why.
"""

    def _build_user_message(self, task: PRRevisionTask, source_files: dict) -> str:
        comments_section = self._format_comments(task.comments)
        files_section    = "\n\n".join(
            f"### FILE: {path}\n```\n{content}\n```"
            for path, content in source_files.items()
        )
        return f"""## PR REVISION REQUEST

**PR:** {task.pr_url}
**Jira Ticket:** {task.jira_ticket_key}
**Revision round:** {task.revision_count + 1}

---

## REVIEWER FEEDBACK (comments containing /ai-fix)

{comments_section}

---

## CURRENT BRANCH SOURCE FILES

{files_section}

---

Address the reviewer feedback and return the JSON fix as instructed."""

    def _format_comments(self, comments: list) -> str:
        parts = []
        for i, c in enumerate(comments, 1):
            if c.file_path and c.line:
                location = f"`{c.file_path}` line {c.line}"
            elif c.file_path:
                location = f"`{c.file_path}`"
            else:
                location = "General PR comment"
            parts.append(
                f"### Comment {i} — {location}\n"
                f"**Reviewer:** @{c.author}\n"
                f"**Feedback:**\n{c.body}\n"
            )
        return "\n".join(parts)

    def _collect_source_files(self, repo_path: Path) -> dict:
        files = {}
        for root, dirs, filenames in os.walk(repo_path):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for filename in filenames:
                if len(files) >= MAX_FILES:
                    break
                if Path(filename).suffix.lower() not in CODE_EXTENSIONS:
                    continue
                full_path = Path(root) / filename
                rel_path  = str(full_path.relative_to(repo_path))
                try:
                    content = full_path.read_text(encoding="utf-8", errors="ignore")
                    if len(content) > MAX_FILE_CHARS:
                        content = content[:MAX_FILE_CHARS] + "\n... [TRUNCATED]"
                    files[rel_path] = content
                except Exception as e:
                    log.warning("Could not read %s: %s", rel_path, e)
        return files

    def _parse_and_apply(self, raw_text: str, repo_path: Path) -> FixResult:
        cleaned = re.sub(r"^```(?:json)?\s*", "", raw_text.strip(), flags=re.MULTILINE)
        cleaned = re.sub(r"\s*```$", "", cleaned.strip(), flags=re.MULTILINE)

        try:
            data = json.loads(cleaned)
        except json.JSONDecodeError as e:
            log.error("LLM returned invalid JSON: %s", e)
            return FixResult(success=False, error=f"JSON parse error: {e}")

        explanation    = data.get("explanation", "")
        files_to_patch = data.get("files", [])

        if not files_to_patch:
            return FixResult(success=False, error="LLM returned no file changes.", explanation=explanation)

        changed_files = []
        for entry in files_to_patch:
            rel_path    = entry.get("path", "").lstrip("/")
            new_content = entry.get("content", "")
            if not rel_path or not new_content:
                continue
            target = repo_path / rel_path
            if not target.exists():
                log.warning("LLM referenced non-existent file: %s — skipping.", rel_path)
                continue
            target.write_text(new_content, encoding="utf-8")
            changed_files.append(rel_path)
            log.info("Revised: %s", rel_path)

        if not changed_files:
            return FixResult(success=False, error="No valid files were patched.", explanation=explanation)

        return FixResult(success=True, changed_files=changed_files, explanation=explanation)
