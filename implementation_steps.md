# Patchwork — Implementation Steps (How Each Feature Is Implemented)

This document maps each advertised feature to the actual code paths and explains how they work. It also notes any deviations from the feature summary.

---

## 1. Core Agent Loop

### 1.1 Polls Jira every N minutes (configurable interval)

- **Where:** `main.py` and `agent/orchestrator.py`
- **How:**  
  - Without `--once`, `main()` builds `AgentOrchestrator(config)` and calls `agent.run()`.  
  - `AgentOrchestrator.run()` (orchestrator lines 69–77) runs a `while True` loop: calls `_poll_and_process()`, then `time.sleep(self.poll_interval)`.  
  - `poll_interval` comes from `config.get("poll_interval_seconds", 180)` (orchestrator line 56).
- **Config:** `poll_interval_seconds` in root of config (default 180). Can be overridden by env: `POLL_INTERVAL` (main.py line 37) — but note: `override_from_env` writes to `config["poll_interval_seconds"]` (top-level), which the orchestrator reads.

### 1.2 `--once` flag for single-cycle runs (cron / testing)

- **Where:** `main.py`
- **How:** `argparse` adds `--once` (store_true). When set, the script calls `agent._poll_and_process()` once and exits (lines 71–73). No loop, no sleep.

### 1.3 Deduplicates already-processed tickets within a run

- **Where:** `agent/orchestrator.py`
- **How:**  
  - `self.processed_tickets: set[str] = set()` (line 66).  
  - In `_poll_and_process()`, for each ticket from Jira: if `ticket.key in self.processed_tickets`, the loop `continue`s (lines 86–87). After a ticket is processed successfully, `self.processed_tickets.add(ticket.key)` (line 89).  
  - Deduplication is **in-memory only**; the set is reset on process restart.

### 1.4 Reports errors back to Jira as comments and moves to Blocked

- **Where:** `agent/orchestrator.py`
- **How:** In the ticket loop, `_process_ticket(ticket)` is in a try/except. On exception:  
  - Audit event `ERROR` is logged.  
  - `self.jira.add_comment(ticket.key, "❌ AI Failed\n\n{code}…{code}")` with the traceback.  
  - If not dry run, `self.jira.transition_ticket(ticket.key, "Blocked")`.  
  - The exception is not re-raised for the ticket loop, so the agent continues to the next ticket (and then PR polling). Same pattern for revision errors: comment is posted on the PR.

---

## 2. Jira Integration

### 2.1 Picking up tickets (status only, no labels)

- **Where:** `agent/jira_client.py`, `get_ai_ready_tickets()`.
- **How:** JQL is `project = X AND status = "AI Ready to Work"` with no label or other gates. All tickets in that status are returned and processed.

### 2.2 Status transitions

- **Where:** `agent/jira_client.py`, `transition_ticket(ticket_key, target_status)`.  
- **How:** Fetches available transitions via `_get_transitions()`, finds the one whose name matches `target_status` (case-insensitive), POSTs that transition ID.  
- **Used from orchestrator:** "Ready for Review" (after PR created), "Ready to Accept" (when PR is approved), "Blocked" (on error or when AI needs human — with comment explaining why).

### 2.3 Tickets in Ready for Review → Ready to Accept when PR approved

- **Where:** `agent/jira_client.py` `get_tickets_ready_for_review()`; `agent/github_client.py` `is_pr_approved(pr_url)`; `agent/orchestrator.py` `_check_pr_approvals_and_transition()`.
- **How:** Each poll, the orchestrator fetches tickets in status "Ready for Review" that have the PR URL custom field set. For each, it calls `github.is_pr_approved(pr_url)` (GitHub PR reviews: at least one APPROVED). If approved, transitions the ticket to "Ready to Accept" and adds a short comment.

### 2.4 Comments at every stage

- **Where:** `agent/jira_client.py`, `add_comment(ticket_key, body)` (lines 91–107).  
- **How:** POSTs to `/rest/api/3/issue/{key}/comment` with an ADF body (single paragraph of text).  
- **Orchestrator** calls this for: fix explanation + PR link + status note, revision start, revision complete, escalation ("AI needs Human" + explanation), and on error ("AI Failed" + traceback).

### 2.5 PR URL written to custom Jira field (required for approval check)

- **Where:** `agent/jira_client.py`: `FIELD_PR_URL = "customfield_10102"` (line 27), `set_field(ticket_key, field_name, value)` (lines 128–136).  
- **How:** `field_map = {"pr_url": FIELD_PR_URL}`; PUT to the issue with `fields` containing that custom field ID.  
- **Orchestrator:** After creating the PR, calls `self.jira.set_field(ticket.key, "pr_url", pr_url)` (orchestrator line 252).

### 2.6 Repo URL and base branch from Jira (optional custom fields)

- **Where:** `agent/jira_client.py`: `FIELD_REPO_URL`, `FIELD_BASE_BRANCH` (lines 25–26); requested in search `fields` (line 62); in `_parse_ticket()` the issue’s fields are read into `AgentTicket.repo_url` and `AgentTicket.base_branch` (lines 151–152).  
-- **Repo URL:** Used in orchestrator: `repo_url = ticket.repo_url`; then `clone_or_pull(repo_url)`. The repo URL must come from the Jira ticket description; there is no global default repo.  
- **Base branch:** Stored on `AgentTicket` but **not** passed to `create_branch()` in the orchestrator (orchestrator line 193: `create_branch(repo_path, branch_name)` with no third argument). So the “AI Base Branch” custom field is **not** used when creating the branch (see Deviations).

---

## 3. GitHub Integration

### 3.1 Clone or pull target repo (token-injected HTTPS)

- **Where:** `agent/github_client.py`, `clone_or_pull(repo_url)` (lines 25–44).  
- **How:** Uses `_inject_token(repo_url)` to add the token to the HTTPS URL. If the repo dir already exists under `workspace`, runs `git fetch`, checkout default branch, `git pull`. Otherwise runs `git clone` with the authed URL.  
- **Config:** `github.workspace_dir`, `github.token`.

### 3.2 Branch creation: `ai-fix/PROJ-X-slug` from default base

- **Where:** `agent/github_client.py`, `create_branch(repo_path, branch_name, base_branch=None)` (lines 46–56).  
- **How:** If `base_branch` is None, uses `_get_default_branch(repo_path)` (symbolic-ref of `origin/HEAD`). Then checkout base, pull, then `checkout -b branch_name`.  
- **Orchestrator:** Builds `branch_name = f"ai-fix/{ticket.key.lower()}-{self._slugify(ticket.summary)}"` (line 191) and calls `create_branch(repo_path, branch_name)` — **without** passing `ticket.base_branch` (see Deviations).

### 3.3 Stage and commit only files the LLM changed

- **Where:** `agent/github_client.py`, `commit_changes(repo_path, branch_name, commit_message, changed_files)` (lines 59–70).  
- **How:** For each path in `changed_files`, runs `git add <file>`, sets `user.email` and `user.name`, then `git commit -m commit_message`. So only the listed files are staged.

### 3.4 Push with token auth, no credential prompts

- **Where:** `agent/github_client.py`, `push_branch()` (lines 115–120) and `_run_git()` (lines 137–153).  
- **How:** Remote URL is rewritten with `_inject_token()` so push uses HTTPS with token. `GIT_TERMINAL_PROMPT=0` is set in the env for git subprocess to avoid prompts.

### 3.5 Open PR with Jira link, fix explanation, review checklist, `/ai-fix` instructions

- **Where:** `agent/github_client.py`, `push_and_create_pr(...)` (lines 72–113); PR body is built in `agent/orchestrator.py`, `_build_pr_body()` (lines 406–429).  
- **How:** After push, PR is created via PyGithub with `title`, `body`, `head`, `base`. The body includes Jira link, priority, problem description, fix explanation, files changed, review checklist, and a line telling reviewers to add `/ai-fix` for changes (with `max_revision_rounds`). CI note and dry-run note are conditional.

### 3.6 Label PR `patchwork-ai` on creation

- **Where:** `agent/github_client.py`, inside `push_and_create_pr()` (lines 103–108).  
- **How:** For each label in the `labels` argument, gets or creates the repo label, then `pr.add_to_labels(label_name)`. Orchestrator calls this with `labels=["patchwork-ai"]` so only our PRs are found by the poller.

### 3.7 Default repo and per-ticket override

- **Where:** Repo is derived from the Jira ticket description (first Git URL found). There is no `github.default_repo_full_name` or `github.default_repo_url` requirement in config.  
- **How:** Repo for clone is `ticket.repo_url` (extracted from description). For PR creation and GitHub API, repo full name is resolved from the remote URL of the cloned repo.

---

## 4. LLM Integration

### 4.1 Switchable provider via config (no code change)

- **Where:** `agent/llm_client.py`, `build_llm_client(config)` (lines 20–36).  
- **How:** Reads `config.get("llm", {}).get("provider", "claude").lower()`. If `"ollama"` returns `OllamaClient(llm_cfg)`, if `"claude"` returns `ClaudeClient(llm_cfg)`. Otherwise raises. All other code uses the same `complete(system_prompt, user_message)` interface.

### 4.2 Claude (Anthropic) and Ollama (local)

- **Claude:** `ClaudeClient` in `agent/llm_client.py` (lines 54–86). Uses `anthropic.Anthropic(api_key=...)`, `messages.create(system=..., messages=[...])`. Config: `llm.api_key` (or `llm.claude_api_key`), `llm.model`, `llm.max_tokens`.  
- **Ollama:** `OllamaClient` (lines 90–127). Uses `OpenAI(base_url=..., api_key="ollama")`, `chat.completions.create()` with system + user messages. Config: `llm.base_url`, `llm.model`, `llm.max_tokens`.

### 4.3 Up to 15 source files, 12,000 chars per file

- **Where:** `agent/claude_fixer.py` and `agent/claude_reviser.py`: `MAX_FILES = 15`, `MAX_FILE_CHARS = 12_000` (fixer lines 17–18, reviser 17–18).  
- **How:** In `_collect_source_files()`: only files with extensions in `CODE_EXTENSIONS`, skip dirs in `SKIP_DIRS`, truncate file content at `MAX_FILE_CHARS`, stop collecting after `MAX_FILES` files. Same logic in both fixer and reviser.

### 4.4 Strict JSON response: `{"explanation": "...", "files": [...]}`

- **Where:** `agent/claude_fixer.py` and `agent/claude_reviser.py`: system prompts define the schema (fixer 59–73, reviser 55–70); `_parse_and_apply()` strips optional markdown code fences, then `json.loads()`, then validates and applies.  
- **How:** Both expect `explanation` and `files` (array of `path` and `content`). Only changed files are included; full file content is required.

### 4.5 ClaudeFixer (initial fix) vs ClaudeReviser (review loop)

- **Where:** `agent/claude_fixer.py` (ClaudeFixer) and `agent/claude_reviser.py` (ClaudeReviser).  
- **How:** Fixer’s system prompt is “read Jira ticket and source files, produce minimal fix.” Reviser’s is “you are the AI author; address reviewer feedback from /ai-fix.” Both use `build_llm_client(config)` and the same JSON contract; only prompts and input (ticket vs. task + comments) differ.

---

## 5. CI / Jenkins Build Validation

### 5.1 Wait for CI to complete (configurable timeout)

- **Where:** `agent/github_client.py`, `wait_for_ci_checks(pr_url, repo_full_name, timeout, poll_interval, use_legacy_commit_status)` (lines 186–251).  
- **How:** Loop until `timeout` seconds: poll either Check Runs or Commit Status (see below); if any result is not “pending,” return `(passed, summary)`. On timeout return `(False, "CI checks timed out…")`.  
- **Orchestrator:** Only runs when `self.ci_enabled` is True, from `ci.wait_for_checks` (default True). So `ci.wait_for_checks: false` disables waiting (e.g. local/POC).

### 5.2 Two modes: Check Runs vs Legacy Commit Status

- **Where:** `agent/github_client.py`: `use_legacy_commit_status` is passed from orchestrator (from `ci.use_legacy_commit_status`).  
- **Mode A (default):** `_poll_check_runs()` — `get_commit(head_sha).get_check_runs()`; all must be `status == "completed"`; then all conclusions must be success/skipped/neutral.  
- **Mode B (flag True):** `_poll_commit_status()` — `get_combined_status()`; state must not be "pending" and statuses present; success vs failure/error.

### 5.3 CI fix loop (failure log + annotations → LLM, push fix, retry)

- **Where:** `agent/orchestrator.py`, `_ci_fix_loop()` (lines 257–312).  
- **How:** For attempt 1 to `max_ci_retries`: call `wait_for_ci_checks()`; if passed, return True. If failed and not last attempt: build enriched ticket via `_inject_ci_failure()` (appends failure log to description), call `fixer.analyze_and_fix()`, run scope guard on changed files, commit (message includes “address CI failure”), push, sleep 10s, next attempt. If last attempt: post warning comment on PR and return False.

### 5.4 Scope guard applied to CI fix commits

- **Where:** `agent/orchestrator.py`, inside `_ci_fix_loop()` (lines 297–302). After the fixer returns, `scope.check(fix_result.changed_files, repo_path)` is run; if violations and nothing allowed, CI loop aborts; otherwise `fix_result.changed_files` is set to `scope_result.allowed` before commit.

### 5.5 Config: timeout, max_retries, disable waiting, legacy flag

- **Where:** `agent/orchestrator.py`: `ci_cfg.get("wait_for_checks", True)`, `timeout_seconds` (default 600), `max_retries` (default 3), `use_legacy_commit_status` (default False).  
- **Config keys:** `ci.wait_for_checks`, `ci.timeout_seconds`, `ci.max_retries`, `ci.use_legacy_commit_status`.

---

## 6. Review Loop (/ai-fix)

### 6.1 PR poller scans open patchwork-ai PRs for `/ai-fix`

- **Where:** `agent/pr_review_poller.py`, `get_revision_tasks()` (lines 38–91).  
- **How:** Gets open PRs with label `patchwork-ai` (unique so we don't match other projects' PRs). For each, parses Jira key from PR body, skips if revision_count >= max_rounds, then collects unaddressed comments containing `/ai-fix` (inline and issue comments). Returns a list of `PRRevisionTask`.

### 6.2 Acknowledges comments with hidden HTML marker

- **Where:** `agent/pr_review_poller.py`, `mark_comments_addressed(pr_number, comment_ids)` (lines 133–155).  
- **How:** For each comment ID, tries to reply to the review comment with text that includes `ADDRESSED_MARKER = "<!-- ai-agent-addressed -->"`. If that fails (e.g. issue comment), posts a general PR comment with the marker. This prevents the same comment from being picked again by `_collect_unaddressed_comments()`.

### 6.3 Checkout existing branch, pull latest, send code + feedback to LLM

- **Where:** `agent/orchestrator.py`, `_process_revision()` (lines 326–388); `agent/github_client.py`, `checkout_existing_branch()`.  
- **How:** Orchestrator derives `repo_url` from `task.repo_full_name` (for example `https://github.com/org/repo.git`), calls `clone_or_pull(repo_url)`, then `checkout_existing_branch(repo_path, task.branch_name)` (fetch/checkout/pull). Then `reviser.revise(task, repo_path)` which collects current branch source files and builds a user message with reviewer feedback; LLM returns JSON; reviser parses and applies.

### 6.4 Revision commit message: `ai-revision(PROJ-X): round N`

- **Where:** `agent/orchestrator.py`, commit message in `_process_revision()` (lines 365–367): `f"ai-revision({task.jira_ticket_key}): round {task.revision_count + 1}\n\n…"`.  
- **How:** Round counting in the poller is `_count_revision_commits(pr)` — counts commits whose message contains `"ai-revision"` (pr_review_poller lines 241–245).

### 6.5 Revision summary comment and rounds remaining

- **Where:** `agent/orchestrator.py`, after revision push (lines 378–384): posts a PR comment with “AI Revision — Round X/Y”, feedback addressed, what changed, files updated, and “(Y-X round(s) remaining).”

### 6.6 Up to N rounds (configurable, default 3)

- **Where:** `agent/pr_review_poller.py`: `self.max_rounds = config.get("max_revision_rounds", MAX_REVISION_ROUNDS)` (3).  
- **How:** If `_count_revision_commits(pr) >= self.max_rounds`, the PR is not returned as a revision task (handed to escalation path instead).

---

## 7. Escalation

### 7.1 After max revision rounds with unresolved /ai-fix: stop, label, handoff

- **Where:** `agent/orchestrator.py`, `_escalate_to_human(task)` (lines 394–408); `agent/pr_review_poller.py`, `get_prs_needing_escalation()` (lines 93–131).  
- **How:** Poller finds open PRs with `patchwork-ai`, without `ai-needs-human`, with revision_count >= max_rounds and still unaddressed /ai-fix comments. For each such PR the orchestrator calls `_escalate_to_human()`: audit ESCALATED, add PR label `ai-needs-human` (creating label if needed), post “Human Review Required” comment with summary of feedback, post Jira comment “Exhausted N revision rounds…”, transition Jira to “AI Needs Human”.

### 7.2 Add `ai-needs-human` label (create if missing)

- **Where:** `agent/pr_review_poller.py`, `add_pr_label(pr_number, label)` (lines 163–172).  
- **How:** `get_label`; on exception (missing) calls `repo.create_label(label, color="e4e669")`, then `pr.add_to_labels(label)`.

---

## 8. Trust Layer (trust/ — standalone)

### 8.1 Audit logger: one JSON record per line, 15 event types

- **Where:** `trust/audit.py`.  
- **How:** `AuditLogger(config)` writes to a file under `trust.audit.log_dir` (default `logs`) with `trust.audit.log_file` (default `audit.jsonl`). Each `log(event_type, ticket_key=, details=, outcome=)` builds a record (timestamp, event_type, ticket_key, run_id, dry_run, outcome, details) and calls `_write_event(record)` which appends one JSON line.  
- **Event types (enum):** TICKET_PICKED_UP, DRY_RUN_PLAN, SCOPE_VIOLATION, PR_SIZE_VIOLATION, FIX_ATTEMPTED, FIX_SUCCEEDED, FIX_FAILED, CI_CHECK_RESULT, CI_FIX_ATTEMPTED, PR_OPENED, REVISION_REQUESTED, REVISION_ATTEMPTED, REVISION_SUCCEEDED, ESCALATED, ERROR. (Feature summary said “14 event types”; implementation has **15**.)

### 8.2 Audit never raises

- **Where:** `trust/audit.py`, `log()` (lines 84–108).  
- **How:** Exceptions in the audit path are caught and only a warning is logged; no re-raise. So audit failures cannot crash the agent.

### 8.3 Swappable sink (subclass, override `_write_event`)

- **Where:** `trust/audit.py`, docstring and `_write_event(record)` (lines 112–115).  
- **How:** Default implementation appends one JSON line to the file. Subclass `AuditLogger` and override `_write_event()` to send to Datadog/CloudWatch/Splunk/DB; no other call sites need to change.

### 8.4 Dry run: one line `trust.dry_run: true`

- **Where:** `trust/dry_run.py`, `DryRunGuard(config)`; `config.get("trust", {}).get("dry_run", False)`.  
- **How:** When True, orchestrator: does not create branch, commit, push, open PR, or transition Jira status for the initial fix. It does call the LLM, run scope guard, post the dry-run plan comment on Jira (via `dry_run.build_jira_comment(...)`), and write an audit record. So “what would have happened” is visible in Jira and audit.

### 8.5 Scope guard: patchwork.yaml in repo > config.yaml defaults

- **Where:** `trust/scope_guard.py`.  
- **How:** `ScopeGuard(config)` reads `trust.scope` defaults. `check(changed_files, repo_path, diff_lines)` calls `_load_rules(repo_path)`: if `repo_path/patchwork.yaml` exists, load allowed_paths, blocked_paths, max_files_changed, max_lines_changed from it (with config as fallback). Priority: repo file over config.  
- **Rules:** allowed_paths (only these dirs); blocked_paths (always reject); max_files_changed / max_lines_changed (hard stop for the whole batch).  
- **Partial pass:** If some files allowed and some blocked, orchestrator logs and proceeds with `scope_result.allowed` only (orchestrator 192–196). Scope guard is used for initial fix, CI fix commits, and revision rounds.

---

## 9. Configuration and Deployment

### 9.1 config.yaml and environment overrides

- **Where:** `config/config.yaml.sample` documents structure; `main.py` has `load_config(path)` and `override_from_env(config)`.  
- **Env mapping (main.py):** JIRA_BASE_URL, JIRA_PROJECT_KEY, JIRA_EMAIL, JIRA_API_TOKEN → `jira.*`; GITHUB_TOKEN, GITHUB_REPO_URL, GITHUB_REPO_NAME → `github.*`; POLL_INTERVAL → `poll_interval_seconds`; **ANTHROPIC_API_KEY → `config["claude"]["api_key"]`**; **CLAUDE_MODEL → `config["claude"]["model"]`**.  
- **Important:** The LLM client reads **`config["llm"]`** only. So `ANTHROPIC_API_KEY` and `CLAUDE_MODEL` set `config["claude"]`, which is **not** used by `build_llm_client()` (see Deviations).

### 9.2 Dockerfile and --once for cron

- **Where:** `Dockerfile`: Python 3.11-slim, git, pip install, WORKDIR /app, CMD runs `python main.py --config config/config.yaml`.  
- **How:** For cron, run the image with `--once` so one poll cycle runs and the process exits. Secrets via env; no credentials in the image.

### 9.3 Operational logging

- **Where:** `agent/orchestrator.py` top-level: `logging.basicConfig(..., handlers=[StreamHandler(), FileHandler("logs/agent.log")])`. So `logs/agent.log` is used alongside `logs/audit.jsonl`.

---

## 10. Deviations and Gaps (vs. Feature Summary)

These are places where the implementation does not fully match the described behavior or where the summary was slightly wrong.

1. **Jira “AI Base Branch” custom field not used**  
   The ticket’s `base_branch` is parsed from the Jira custom field `FIELD_BASE_BRANCH` and stored on `AgentTicket`, but the orchestrator never passes it to `create_branch()`. So the branch is always created from the repo’s default branch (e.g. `main`), not from the per-ticket base branch.  
   **Fix:** In `_process_ticket()`, call `create_branch(repo_path, branch_name, ticket.base_branch)` (and ensure `push_and_create_pr` base is consistent if needed).

2. **Environment overrides for Claude not applied to LLM**  
   `override_from_env()` in main.py sets `config["claude"]["api_key"]` and `config["claude"]["model"]` from `ANTHROPIC_API_KEY` and `CLAUDE_MODEL`. The LLM client uses only `config.get("llm", {})`. So in a Docker/CI setup that only sets env vars, the Claude API key and model would not be overridden.  
   **Fix:** Either (a) map these env vars to `config["llm"]["api_key"]` and `config["llm"]["model"]`, or (b) in `build_llm_client()` / `ClaudeClient` also read from `config.get("claude", {})` when `config["llm"]` values are missing.

3. **Audit event type count**  
   The summary said “14 event types”; the code defines **15** in `AuditEvent` (including e.g. PR_SIZE_VIOLATION). This is a documentation inaccuracy, not a behavioral deviation.

4. **Revision poller repo**  
   For revision tasks, the orchestrator derives the repo from the PR itself (via `task.repo_full_name`) and calls `clone_or_pull` with that URL. This makes revisions multi-repo aware with no default repo.

5. **logs/ directory**  
   The code writes to `logs/agent.log` and `logs/audit.jsonl`. The Dockerfile creates `logs` and `/tmp/ai-agent-repos`. If `trust.audit.log_dir` is set to something other than `logs`, the audit file path is under that dir; the agent.log path is hardcoded to `logs/agent.log` in the orchestrator’s logging config.

---

## Summary Table (Feature → Primary Location)

| Feature | Primary file(s) | Key symbol(s) |
|--------|------------------|----------------|
| Entry, args, config | main.py | main(), load_config(), override_from_env(), --once, --config |
| Poll loop, dedupe, error→Jira | agent/orchestrator.py | run(), _poll_and_process(), processed_tickets, exception handler |
| Jira status-only pickup, transitions, comments, PR URL, Ready for Review → Ready to Accept | agent/jira_client.py | get_ai_ready_tickets(), get_tickets_ready_for_review(), transition_ticket(), add_comment(), set_field() |
| GitHub clone/branch/commit/push/PR+labels | agent/github_client.py | clone_or_pull(), create_branch(), commit_changes(), push_branch(), push_and_create_pr() |
| LLM provider, file limits, JSON, Fixer vs Reviser | agent/llm_client.py, claude_fixer.py, claude_reviser.py | build_llm_client(), MAX_FILES, MAX_FILE_CHARS, analyze_and_fix(), revise() |
| CI wait, legacy flag, fix loop | agent/github_client.py, agent/orchestrator.py | wait_for_ci_checks(), _ci_fix_loop(), max_ci_retries |
| /ai-fix polling, revision rounds | agent/pr_review_poller.py, agent/orchestrator.py | get_revision_tasks(), _process_revision() |
| Escalation | agent/pr_review_poller.py, agent/orchestrator.py | get_prs_needing_escalation(), _escalate_to_human() |
| Trust: audit, dry run, scope | trust/audit.py, trust/dry_run.py, trust/scope_guard.py | AuditLogger, AuditEvent; DryRunGuard; ScopeGuard, ScopeResult |
| Config + Docker | config/config.yaml.sample, main.py, Dockerfile | override_from_env(); CMD with --config |
