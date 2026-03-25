#!/usr/bin/env python3
"""
AI Dev Agent - Entry Point
Usage: python main.py [--config path/to/config.yaml]
"""

import argparse
import os
import sys
import yaml
from pathlib import Path


def load_config(config_path: str) -> dict:
    path = Path(config_path)
    if not path.exists():
        print(f"ERROR: Config file not found: {config_path}")
        print(f"Copy config/config.yaml.sample to {config_path} and fill in your credentials.")
        sys.exit(1)
    with open(path) as f:
        return yaml.safe_load(f)


def override_from_env(config: dict) -> dict:
    """Allow environment variables to override config values.
    Useful for Docker/CI deployments.
    """
    overrides = {
        "JIRA_BASE_URL":        ("jira", "base_url"),
        "JIRA_PROJECT_KEY":     ("jira", "project_key"),
        "JIRA_EMAIL":           ("jira", "email"),
        "JIRA_API_TOKEN":       ("jira", "api_token"),
        "GITHUB_TOKEN":         ("github", "token"),
        "ANTHROPIC_API_KEY":    ("llm", "api_key"),
        "CLAUDE_MODEL":         ("llm", "model"),
        "POLL_INTERVAL":        ("poll_interval_seconds",),
    }
    # Ensure nested keys exist before env overrides
    if "llm" not in config:
        config["llm"] = {}
    for env_var, keys in overrides.items():
        value = os.environ.get(env_var)
        if value:
            if len(keys) == 2:
                config[keys[0]][keys[1]] = value
            else:
                config[keys[0]] = int(value) if keys[0] == "poll_interval_seconds" else value
    return config


def main():
    parser = argparse.ArgumentParser(description="AI Dev Agent - Auto-fix Jira tickets with Claude")
    parser.add_argument(
        "--config",
        default="config/config.yaml",
        help="Path to YAML config file (default: config/config.yaml)"
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single poll cycle and exit (useful for cron / testing)"
    )
    args = parser.parse_args()

    config = load_config(args.config)
    config = override_from_env(config)

    # Ensure logs dir exists (orchestrator writes logs/agent.log)
    Path("logs").mkdir(exist_ok=True)

    # Lazy import to avoid errors before config is validated
    from agent.orchestrator import AgentOrchestrator
    agent = AgentOrchestrator(config)

    if args.once:
        print("Running single poll cycle (--once mode)...")
        agent._poll_and_process()
    else:
        agent.run()


if __name__ == "__main__":
    main()
