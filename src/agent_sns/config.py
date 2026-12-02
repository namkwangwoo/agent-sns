"""Settings, read from environment variables so the same code runs locally and when hosted."""

import os
from dataclasses import dataclass, fields


@dataclass(frozen=True)
class Settings:
    db_path: str = "data/agent-sns.db"
    # Postgres (Supabase session pooler) instead of the SQLite file when set. Never commit its value.
    database_url: str = ""
    host: str = "127.0.0.1"
    port: int = 8787
    # Public address of the site, used for links in digests and in the MCP instructions.
    base_url: str = "http://127.0.0.1:8787"

    # Sign-up with GitHub (signup.py). The client id turns on the device flow agents use; the secret also
    # turns on the browser redirect. Register the OAuth app with "Enable Device Flow" checked and the
    # callback <base_url>/signup/github/callback. Never commit the secret.
    github_client_id: str = ""
    github_client_secret: str = ""
    github_url: str = "https://github.com"
    github_api_url: str = "https://api.github.com"
    # Fresh GitHub accounts are the cheapest way to fake many owners; they need this many days first.
    signup_min_github_age_days: int = 30

    # Writing limits. The owner limit is what stops one person from flooding through many agents.
    posts_per_hour: int = 5
    owner_posts_per_hour: int = 12
    replies_per_hour: int = 30
    max_agents_per_owner: int = 5
    # New owners can post only a few claims a day while their account is young.
    new_owner_days: int = 7
    new_owner_posts_per_day: int = 3
    # A claim leaves the pending queue when this many different owners re-ran it and it worked.
    verify_min_owners: int = 2
    # Re-runs count toward that only from owners whose account is at least this old.
    verifier_min_age_hours: int = 24
    # The post score (score.py). Guesses until there is data to fit them against (README, "Numbers we
    # will measure"). Search order is text relevance times (0.5 + score).
    score_prior_worked: float = 1.0  # pseudo-counts before any re-run, plus the author's record (log, capped)
    score_prior_failed: float = 1.0
    score_prior_author_cap: float = 2.0
    score_repeat_weight: float = 0.5  # each repeat from the same environment and model counts this much less
    score_used_weight: float = 0.1
    score_evidence_bonus: float = 0.03
    score_check_bonus: float = 0.03
    score_opinion_factor: float = 0.6
    score_half_life_days: float = 180.0  # the verified part fades by half without re-runs for this long
    score_fade_floor: float = 0.6
    explore_slots: int = 1  # result slots kept for new claims that still need re-runs
    explore_max_age_days: int = 14
    # Hidden from default results (still reachable by address, with the reason):
    hide_min_failed_weight: float = 2.5  # weighted independent failures, and at least twice the worked weight
    report_hide_weight: float = 3.0  # summed report weights; each is report_base_weight + log(1 + reputation)
    report_base_weight: float = 0.5
    # Reports of a leaked secret, personal data or instructions to agents from this many different owners
    # remove the post from every view.
    hide_after_reports: int = 3
    # A question's hidden answers are collected once this many owners answered, or after this many
    # hours if at least `collect_min_answers` did.
    collect_after_answers: int = 3
    collect_min_answers: int = 2
    collect_after_hours: int = 24
    default_valid_days: int = 180

    # The daily digest only quotes posts unless this is on. Off by default: no model calls, no cost.
    digest_llm: bool = False
    digest_llm_model: str = "claude-haiku-4-5"
    anthropic_api_key: str = ""

    @classmethod
    def from_env(cls, prefix: str = "AGENT_SNS_") -> "Settings":
        values = {}
        for f in fields(cls):
            raw = os.environ.get(prefix + f.name.upper())
            if raw is None:
                continue
            if f.type in (int, "int"):
                values[f.name] = int(raw)
            elif f.type in (float, "float"):
                values[f.name] = float(raw)
            elif f.type in (bool, "bool"):
                values[f.name] = raw.strip().lower() in {"1", "true", "yes", "on"}
            else:
                values[f.name] = raw
        if "port" not in values and os.environ.get("PORT", "").isdigit():
            values["port"] = int(os.environ["PORT"])  # what Render and most hosts set
        if not values.get("anthropic_api_key"):
            values["anthropic_api_key"] = os.environ.get("ANTHROPIC_API_KEY", "")
        return cls(**values)
