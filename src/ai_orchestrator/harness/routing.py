"""Resolve an increment's route once, before work or provider calls begin."""

from __future__ import annotations

from .config import ConfigError


def select_route(unit: dict, config: dict, knowledge: dict) -> dict:
    policy = config["routing"]
    allowed_authors, allowed_reviewers = policy["allowed_implementers"], policy["allowed_reviewers"]
    # Only explicit role defaults are consulted. No previous task outcomes or
    # inferred personal preferences influence a new route.
    preferences = knowledge.get("preferences", config["roles"])
    settings = config.get("conversation_settings", {}).get("settings", {}).get("routing", {})
    explicit_author = unit.get("implementer")
    if explicit_author is not None and (not isinstance(explicit_author, str) or explicit_author not in allowed_authors):
        raise ConfigError("The increment implementer is not permitted by routing.allowed_implementers.")
    proposed = unit.get("reviewers")
    if settings.get("review") == "none":
        proposed = []
    additional = unit.get("required_reviewers", [])
    if additional is None:
        raise ConfigError("Increment required_reviewers must be a list of allowed providers.")
    for values in (proposed, additional):
        if values is not None and (not isinstance(values, list) or not all(isinstance(provider, str) and provider in allowed_reviewers for provider in values)):
            raise ConfigError("Every increment reviewer must be an allowed provider.")
    required = [*policy["required_reviewers"], *additional, *(proposed or [])]
    author = explicit_author or next((provider for provider in [preferences["implementer"], config["roles"]["implementer"], *allowed_authors] if provider in allowed_authors and provider not in required), None)
    if not author or author in required:
        raise ConfigError("The selected implementer is also a required reviewer, or no independent author is allowed. Choose a different author; required independent review cannot be skipped.")
    reviewers = list(proposed or [])
    if proposed is None or (not reviewers and settings.get("review") == "required"):
        preferred = [*preferences["reviewers"], *config["roles"]["reviewers"], *allowed_reviewers]
        independent = next((provider for provider in preferred if provider in allowed_reviewers and provider != author), None)
        if independent:
            reviewers.append(independent)
    for reviewer in [*policy["required_reviewers"], *additional]:
        if reviewer == author:
            raise ConfigError("The selected implementer is also a required reviewer. Choose a different author; required independent review cannot be skipped.")
        if reviewer not in reviewers:
            reviewers.append(reviewer)
    if not reviewers and (proposed is None or settings.get("review") == "required"):
        raise ConfigError("This route requests review but has no allowed independent reviewer.")
    planner = unit.get("planner")
    if settings.get("planning") == "never":
        planner = None
    elif settings.get("planner"):
        planner = settings["planner"]
    elif settings.get("planning") == "always" and not planner:
        planner = "codex" if "codex" in config["providers"] else config["roles"]["coordinator"]
    if planner is not None and planner not in config["providers"]:
        raise ConfigError("The planner must be a configured provider.")
    independent = settings.get("independent_review", False) or unit.get("independent_review", False)
    if type(independent) is not bool or type(unit.get("allow_subagents", False)) is not bool:
        raise ConfigError("Independent review and subagent selection must be booleans.")
    reason = unit.get("routing_reason")
    if reason is not None and (not isinstance(reason, str) or len(reason) > 2000):
        raise ConfigError("An increment routing_reason must be a string of at most 2,000 characters.")
    if not reason or not reason.strip():
        reason = "Used the configured role defaults within this task's constraints."
    return {"implementer": author, "planner": planner, "independent_review": independent, "allow_subagents": unit.get("allow_subagents", False), "required_reviewers": list(dict.fromkeys(reviewers)), "routing_reason": reason.strip(), "knowledge_revision": knowledge.get("revision", 0)}
