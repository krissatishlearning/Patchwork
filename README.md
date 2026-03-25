# 🤖 AI Dev Agent

Automatically fixes null pointer exceptions (and similar quick-win bugs) by:
1. Polling Jira every N minutes for tickets in status **`AI Ready to Work`**
2. Cloning the GitHub repository
3. Using **Claude** to analyse the ticket + codebase and write the fix
4. Committing the fix and raising a **GitHub Pull Request**
5. Updating the Jira ticket to **Ready for Review** with the PR link and a comment
6. When the PR is approved, moving the ticket to **Ready to Accept**

Branch names follow **`patchwork/{Jira ticket key}_fix`** (e.g. `patchwork/AVENGERS-5_fix`).

---

## Architecture

```
┌─────────────────────────────────────────────────────────┐
│                    AgentOrchestrator                    │
│  (polls every N mins, coordinates the full pipeline)    │
└────────┬──────────────┬──────────────┬──────────────────┘
         │              │              │
    JiraClient    GitHubClient    ClaudeFixer
    (REST API)    (git + API)   (Anthropic API)
         │              │              │
    Fetch tickets  Clone/branch   Analyse + patch
    Add comments   Commit/push    source files
    Transitions    Create PR
```

---

## Quick Start

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Configure

```bash
cp config/config.yaml.sample config/config.yaml
# Edit config/config.yaml with your credentials
```

| Field | Where to get it |
|-------|----------------|
| `jira.api_token` | https://id.atlassian.com/manage-profile/security/api-tokens |
| `github.token` | GitHub → Settings → Developer Settings → Personal Access Tokens (needs `repo` scope) |
| `llm.api_key` | https://console.anthropic.com (when using Claude) |

### 3. Run

```bash
# Continuous mode (polls every 3 minutes)
python main.py

# Single poll cycle (for testing / cron)
python main.py --once

# Custom config path
python main.py --config /etc/ai-agent/config.yaml
```

---

## Jira Setup

### Required Ticket Statuses
Add these workflow statuses to your Jira project (no labels or other gates required):

| Status | Meaning |
|--------|---------|
| `AI Ready to Work` | Agent picks up tickets from this status |
| `Ready for Review` | PR has been created; stays here until the PR is approved |
| `Ready to Accept` | PR has been approved |
| `Blocked` | AI needs human (e.g. max revision rounds, error, or scope violation) — see ticket comment for reason |

Flow: **AI Ready to Work** → (agent creates PR) → **Ready for Review** → (PR approved) → **Ready to Accept**.  
If the agent cannot complete the work or needs human help, the ticket is moved to **Blocked** with a comment (e.g. "AI needs Human" and an explanation).

---

## Review Comment Loop (/ai-fix)

Reviewers can request changes from the AI by adding `/ai-fix` anywhere in a PR comment (inline or general):

```
This null check is too broad — it swallows legitimate errors.
Please only catch NullPointerException, not Exception.

/ai-fix
```

The agent will (on the next poll cycle):
1. Detect the `/ai-fix` trigger and immediately acknowledge it
2. Pull the current branch code
3. Send the full code + all reviewer feedback to Claude
4. Push a new commit addressing the changes
5. Post a revision summary on the PR

The Jira ticket remains in **Ready for Review** until the PR is approved (then it moves to **Ready to Accept**).

After **3 rounds** (configurable via `max_revision_rounds`), if feedback remains unresolved:
- PR is labelled `ai-needs-human`
- A handoff comment is posted listing outstanding feedback
- Jira ticket moves to **Blocked** with a comment "AI needs Human" and an explanation

### Optional Custom Fields
Add these custom fields for better control:

| Field Name | Type | Purpose |
|------------|------|---------|
| `AI Repo URL` | Text | Override the default git repo URL |
| `AI Base Branch` | Text | Branch to PR against (default: `main`) |
| `AI PR URL` | URL | Auto-filled by agent with the PR link |

Update the field IDs in `agent/jira_client.py` to match your Jira instance:
```python
FIELD_REPO_URL   = "customfield_10100"
FIELD_BASE_BRANCH = "customfield_10101"
FIELD_PR_URL     = "customfield_10102"
```
Find your field IDs via: `GET /rest/api/3/field`

---

## Writing Good Jira Tickets for the Agent

The quality of the fix depends on the quality of the ticket description.  
Include in the **Description** field:

**Repository (required):** Use this exact format so the agent extracts the repo URL correctly and does not merge it with nearby text (e.g. "Stack trace"):

```
Repository: [https://github.com/yourorg/your-repo]
```

You can use `https://...` or `https://...git`; the value inside the square brackets is used as-is.

Then add problem context, for example:

```
## Problem
NullPointerException when user submits checkout form without a shipping address.

## Stack Trace (if available)
java.lang.NullPointerException
    at com.example.checkout.OrderService.calculateShipping(OrderService.java:87)
    at com.example.checkout.CheckoutController.submit(CheckoutController.java:42)

## Affected File(s)
- src/main/java/com/example/checkout/OrderService.java

## Root Cause (if known)
`order.getShippingAddress()` is not null-checked before calling `.getCity()`.

## Expected Fix
Add a null check before accessing the shipping address fields.
Throw an `IllegalArgumentException` with a user-friendly message if null.
```

The more context, the better the fix.

---

## Docker Deployment

```bash
# Build
docker build -t ai-dev-agent .

# Run with environment variables (recommended for production)
docker run -d \
  -e JIRA_BASE_URL=https://yourorg.atlassian.net \
  -e JIRA_PROJECT_KEY=PROJ \
  -e JIRA_EMAIL=bot@yourorg.com \
  -e JIRA_API_TOKEN=your_token \
  -e GITHUB_TOKEN=ghp_your_token \
  -e GITHUB_REPO_URL=https://github.com/yourorg/yourrepo.git \
  -e GITHUB_REPO_NAME=yourorg/yourrepo \
  -e ANTHROPIC_API_KEY=sk-ant-your_key \
  -e POLL_INTERVAL=180 \
  --name ai-dev-agent \
  ai-dev-agent
```

---

## Environment Variable Overrides

Any config value can be overridden with environment variables:

| Env Var | Config Key |
|---------|-----------|
| `JIRA_BASE_URL` | `jira.base_url` |
| `JIRA_PROJECT_KEY` | `jira.project_key` |
| `JIRA_EMAIL` | `jira.email` |
| `JIRA_API_TOKEN` | `jira.api_token` |
| `GITHUB_TOKEN` | `github.token` |
| `ANTHROPIC_API_KEY` | `llm.api_key` |
| `CLAUDE_MODEL` | `llm.model` |
| `POLL_INTERVAL` | `poll_interval_seconds` |

---

## Safety & Review

- The agent **never merges** the PR — a human always reviews and merges
- All AI changes are clearly labelled in commit messages and PR descriptions
- PRs include a review checklist
- If the agent fails, it comments on the Jira ticket with the full error
- The agent skips tickets it has already processed in the current session

---

## Logs

Logs are written to both stdout and `logs/agent.log`.

```bash
tail -f logs/agent.log
```

---

## Extending the Agent

- **Slack notifications**: Add a `SlackNotifier` called from the orchestrator after PR creation
- **Test running**: After patching, run `pytest` / `mvn test` before committing
- **Multiple repos**: Store repo URL per ticket using the `AI Repo URL` custom field
- **Smarter file selection**: Add a `relevant_files` field to the ticket to tell Claude exactly which files to look at
