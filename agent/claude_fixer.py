"""
Fixer — analyses a Jira ticket and produces code patches.
Uses the shared LLM client (Claude or Ollama) — controlled by config.yaml.
"""

import os
import json
import logging
import re
from pathlib import Path

from agent.llm_client import build_llm_client
from agent.models import AgentTicket, FixResult

log = logging.getLogger(__name__)

MAX_FILE_CHARS = 12_000
MAX_FILES      = 15
CODE_EXTENSIONS = {
    ".py", ".java", ".ts", ".tsx", ".js", ".jsx",
    ".cs", ".go", ".rb", ".php", ".kt", ".swift", ".cpp", ".c", ".h"
}
SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".gradle", "build",
    "dist", "target", ".idea", ".vscode", "vendor", "venv", ".env"
}


class ClaudeFixer:
    def __init__(self, config: dict):
        # config["llm"] drives provider selection (claude or ollama)
        self.llm = build_llm_client(config)

    def analyze_and_fix(self, ticket: AgentTicket, repo_path: Path) -> FixResult:
        source_files = self._collect_source_files(repo_path)
        log.info("Collected %d source files for context.", len(source_files))

        if not source_files:
            return FixResult(success=False, error="No source files found in repository.")

        system_prompt = self._build_system_prompt()
        user_message  = self._build_user_message(ticket, source_files)

        log.info("Sending fix request to LLM...")
        raw_text = self.llm.complete(system_prompt, user_message)
        log.debug("LLM raw response (first 500 chars): %s", raw_text[:500])

        return self._parse_and_apply(raw_text, repo_path)

    def _build_system_prompt(self) -> str:
        return """You are an expert software engineer. Your job is to read a Jira ticket
and the provided source files, understand the task fully, and produce the correct code changes.

1. Read the Jira ticket description carefully.
2. Analyse the provided source files to understand the codebase.
3. Apply the minimal, correct change — do not refactor unrelated code.
4. Respond ONLY with a valid JSON object in the schema below. No prose before or after.

RESPONSE SCHEMA:
{
  "explanation": "What was changed and why (2-5 sentences)",
  "files": [
    {
      "path": "relative/path/from/repo/root/to/file.ext",
      "content": "COMPLETE new file content"
    }
  ]
}

RULES:
- Only include files you actually changed.
- Always return COMPLETE file content, never partial snippets or diffs.
- If you cannot determine a safe fix, set "files": [] and explain why.
"""

    def _build_user_message(self, ticket: AgentTicket, source_files: dict) -> str:
        files_section = "\n\n".join(
            f"### FILE: {path}\n```\n{content}\n```"
            for path, content in source_files.items()
        )
        return f"""## JIRA TICKET: {ticket.key}

**Summary:** {ticket.summary}
**Priority:** {ticket.priority}

**Description / Instructions:**
{ticket.description}

---

## REPOSITORY SOURCE FILES

{files_section}

---

Analyse the issue and return the JSON fix as instructed."""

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
            log.error("LLM returned invalid JSON: %s\nRaw: %s", e, raw_text[:300])
            return FixResult(success=False, error=f"JSON parse error: {e}")

        explanation    = data.get("explanation", "No explanation provided.")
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
            log.info("Patched: %s", rel_path)

        if not changed_files:
            return FixResult(success=False, error="No valid files were patched.", explanation=explanation)

        return FixResult(success=True, changed_files=changed_files, explanation=explanation)
