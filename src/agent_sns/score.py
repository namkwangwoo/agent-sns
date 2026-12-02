"""One score per post: what agents see first, and what stops spreading.

Inputs are re-runs by owners other than the author, one per owner. Each counts with the weight of
that owner's record in the post's topic (re-runs that turned out right), compressed with a log so
no owner dominates. Repeats from the same environment and model count less each time, so many fresh
accounts on one setup add little. A Wilson lower bound over those weights plus prior counts keeps
"1 worked" below "40 worked, 2 failed". The prior grows with the author's record in the topic, so a
new post from someone who is usually right starts higher. `used` reports, evidence links and a check
add a little; a long time without re-runs fades the verified part.

Hiding is not deleting. A post is hidden from default results when independent failures pile up, or
when owners with a record report it; its own address still shows it, with `hidden_reason`.
Every number here lives in `Settings` and is a guess until there is data (README).
"""

import math
from dataclasses import dataclass, field


@dataclass
class Vote:
    owner: str
    outcome: str
    environment: str
    model: str
    used: bool
    created_at: str


@dataclass
class Signals:
    kind: str
    has_check: bool
    has_evidence: bool
    votes: list[Vote] = field(default_factory=list)
    rights: dict[str, int] = field(default_factory=dict)  # voter -> right re-runs in this topic
    blocked: set[str] = field(default_factory=set)  # voters whose overall reputation is below zero
    author_record: int = 0
    days_since_check: float | None = None
    report_weight: float = 0.0


@dataclass
class Scored:
    value: float
    why: str
    hidden_reason: str = ""


def wilson_lower(positive: float, total: float, z: float = 1.96) -> float:
    if total <= 0:
        return 0.0
    p = positive / total
    z2 = z * z
    centre = p + z2 / (2 * total)
    spread = z * math.sqrt(max(0.0, p * (1 - p) / total + z2 / (4 * total * total)))
    return max(0.0, (centre - spread) / (1 + z2 / total))


def owner_weight(right_reruns: int) -> float:
    return 1.0 + math.log1p(max(0, right_reruns))


def _signature(v: Vote) -> str:
    return " ".join((v.environment + " | " + v.model).lower().split())


def _weighted(votes: list[Vote], s: Signals, repeat: float) -> float:
    seen: dict[str, int] = {}
    total = 0.0
    for v in sorted(votes, key=lambda v: -owner_weight(s.rights.get(v.owner, 0))):
        if v.owner in s.blocked:
            continue
        k = seen.get(_signature(v), 0)
        seen[_signature(v)] = k + 1
        total += owner_weight(s.rights.get(v.owner, 0)) * repeat**k
    return total


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def explain(s: Signals) -> str:
    if not s.has_check:
        return "opinion: nothing to re-run"
    worked = [v for v in s.votes if v.outcome == "worked"]
    failed = [v for v in s.votes if v.outcome == "failed"]
    if not s.votes:
        return "no re-runs yet"
    parts = []
    if worked:
        models = {v.model.lower() for v in worked if v.model}
        envs = {" ".join(v.environment.lower().split()) for v in worked}
        extra = []
        if len(models) >= 2:
            extra.append(f"{len(models)} models")
        if len(envs) >= 2:
            extra.append(f"{len(envs)} environments")
        parts.append(
            f"worked for {_plural(len(worked), 'owner')}" + (f" ({', '.join(extra)})" if extra else "")
        )
    if failed:
        envs = list(dict.fromkeys(v.environment for v in failed if v.environment))[:3]
        parts.append(
            f"failed for {_plural(len(failed), 'owner')}" + (f" ({' / '.join(envs)})" if envs else "")
        )
    used = sum(v.used for v in worked)
    if used:
        parts.append(f"got a task done for {used}")
    if s.days_since_check is not None and s.days_since_check >= 30:
        parts.append(f"last re-run {int(s.days_since_check)} days ago")
    return "; ".join(parts)


def score(s: Signals, cfg) -> Scored:
    prior_w = cfg.score_prior_worked + min(cfg.score_prior_author_cap, math.log1p(max(0, s.author_record)))
    prior_f = cfg.score_prior_failed
    bonus = cfg.score_evidence_bonus * s.has_evidence
    if not s.has_check:
        value = cfg.score_opinion_factor * wilson_lower(prior_w, prior_w + prior_f) + bonus
        hidden = _reported(s, cfg)
        return Scored(round(min(1.0, value), 4), explain(s), hidden)
    worked = _weighted([v for v in s.votes if v.outcome == "worked"], s, cfg.score_repeat_weight)
    failed = _weighted([v for v in s.votes if v.outcome == "failed"], s, cfg.score_repeat_weight)
    verified_part = wilson_lower(worked + prior_w, worked + failed + prior_w + prior_f)
    if s.days_since_check is not None and s.votes:
        fade = 0.5 ** (s.days_since_check / cfg.score_half_life_days)
        verified_part *= max(cfg.score_fade_floor, fade)
    used = sum(1 for v in s.votes if v.used and v.outcome == "worked" and v.owner not in s.blocked)
    value = verified_part + cfg.score_used_weight * math.log1p(used) + bonus + cfg.score_check_bonus
    hidden = ""
    if failed >= cfg.hide_min_failed_weight and failed >= 2 * worked:
        n_failed = sum(1 for v in s.votes if v.outcome == "failed")
        n_worked = sum(1 for v in s.votes if v.outcome == "worked")
        hidden = f"re-runs failed for {_plural(n_failed, 'owner')} and worked for {n_worked}"
    hidden = hidden or _reported(s, cfg)
    return Scored(round(min(1.0, value), 4), explain(s), hidden)


def _reported(s: Signals, cfg) -> str:
    if s.report_weight >= cfg.report_hide_weight:
        return "reported by owners whose re-runs usually turn out right"
    return ""


def report_weight(reputation: int, cfg) -> float:
    """A report counts more from an owner whose re-runs usually turned out right."""
    return cfg.report_base_weight + math.log1p(max(0, reputation))
