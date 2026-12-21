"""Validated chat preferences, separate from owner policies and provider credentials."""

from __future__ import annotations

import copy
import re

from .config import ConfigError


DEFAULT_SETTINGS = {
    "routing": {"mode": "auto", "implementer": None, "reviewers": [], "planning": "auto", "planner": None, "review": "auto", "independent_review": False, "confirm_publish": False, "role_models": {}},
    "instructions": "",
    "providers": {},
}


def provider_name(provider: str) -> str:
    return {"agy": "Gemini", "claude": "Claude", "codex": "Codex", "external": "External interface"}.get(provider, provider)


def model_options(config: dict, provider: str) -> list[dict]:
    """Use client discovery, retaining explicit owner configuration honestly."""
    spec = config["providers"][provider]
    catalogue = config.get("model_catalogue", {}).get("providers", {}).get(provider, {})
    models = copy.deepcopy(catalogue.get("models", []))
    known = {entry["id"] for entry in models}
    legacy = config.get("session_options", {}).get(provider, {})
    for model in [spec["model"], *legacy.get("models", [])]:
        if model in known:
            continue
        efforts = list(dict.fromkeys([spec["effort"], *legacy.get("efforts", [])]))
        models.append({
            "id": model, "label": model or "Client default", "description": "Configured by the owner; availability has not been verified by the client.",
            "efforts": [{"value": effort, "label": effort or "Client default"} for effort in efforts],
            "default_effort": spec["effort"], "availability": "configured",
        })
        known.add(model)
    # Legacy owner alternatives remain valid only for a configured, unverified
    # entry. They cannot override a discovered model's supported reasoning modes.
    for entry in models:
        if entry["id"] == spec["model"] and entry.get("availability") == "configured":
            values = {choice["value"] for choice in entry.get("efforts", [])}
            for effort in legacy.get("efforts", []):
                if effort not in values:
                    entry.setdefault("efforts", []).append({"value": effort, "label": effort or "Client default"})
                    values.add(effort)
    return models


def resolve_profile(config: dict, provider: str, selection: dict | None = None) -> dict:
    """Resolve one exact model/effort pair without cross-model effort fallback."""
    if provider not in config["providers"]:
        raise ConfigError("Model selections must name configured providers.")
    if selection is not None and (not isinstance(selection, dict) or set(selection) - {"model", "effort"}):
        raise ConfigError("Select a model and reasoning level, not executables or transport settings.")
    selected = selection or {}
    spec = config["providers"][provider]
    model = selected.get("model", spec["model"])
    if not isinstance(model, str):
        raise ConfigError(f"Choose a model reported by the {provider_name(provider)} client.")
    entry = next((entry for entry in model_options(config, provider) if entry["id"] == model), None)
    if entry is None:
        raise ConfigError(f"The {provider_name(provider)} model is not in the discovered or owner-approved model list. Refresh models or choose an available model.")
    if entry.get("availability") == "unavailable":
        raise ConfigError(f"{entry.get('label', model)} is unavailable through the configured {provider_name(provider)} client.")
    default_effort = entry.get("default_effort", "") if "model" in selected else spec["effort"]
    effort = selected.get("effort", default_effort)
    efforts = [choice["value"] for choice in entry.get("efforts", [])] or [""]
    if not isinstance(effort, str) or effort not in efforts:
        raise ConfigError(f"{entry.get('label', model) or provider_name(provider)} does not support the selected reasoning level. Choose one of its listed levels.")
    return {"model": model, "effort": effort, "label": entry.get("label") or model or "Client default"}


def conversation_options(config: dict, provider: str | None = None) -> dict:
    profiles = []
    for selected, spec in config["providers"].items():
        models = model_options(config, selected)
        catalogue = config.get("model_catalogue", {}).get("providers", {}).get(selected, {})
        configured = next((entry for entry in models if entry["id"] == spec["model"]), {})
        profiles.append({
            "provider": selected, "provider_name": provider_name(selected), "display_name": provider_name(selected),
            "model": spec["model"], "effort": spec["effort"],
            "models": [entry["id"] for entry in models],
            "efforts": [entry["value"] for entry in configured.get("efforts", [])],
            "model_options": models,
            "catalogue_status": catalogue.get("status", "unavailable"),
            "catalogue_message": catalogue.get("message", "Refresh models to check this signed-in client's choices."),
            "catalogue_source": catalogue.get("source", "Owner configuration"),
            "catalogue_checked_at": catalogue.get("checked_at"),
            "can_implement": selected in config["routing"]["allowed_implementers"] and selected not in config["routing"]["required_reviewers"],
            "can_review": selected in config["routing"]["allowed_reviewers"],
        })
    coordinator = provider or config["roles"]["coordinator"]
    profile = next((entry for entry in profiles if entry["provider"] == coordinator), {"provider": coordinator, "display_name": provider_name(coordinator), "model": "", "effort": ""})
    return {
        "routing_modes": ["auto", "manual"], "profiles": profiles,
        "coordinator": {key: profile[key] for key in ("provider", "display_name", "model", "effort")},
        "required_reviewers": list(config["routing"]["required_reviewers"]),
        "planning_modes": ["auto", "always", "never"], "review_modes": ["auto", "required", "none"],
    }


def validate_settings(value: dict | None, config: dict, base: dict | None = None) -> dict:
    if value is None:
        value = {}
    if not isinstance(value, dict) or set(value) - set(DEFAULT_SETTINGS):
        raise ConfigError("Chat settings support only routing, instructions and providers.")
    result = copy.deepcopy(DEFAULT_SETTINGS)
    if base:
        result.update(copy.deepcopy(base))
        result["routing"] = {**DEFAULT_SETTINGS["routing"], **base.get("routing", {})}
    if "routing" in value:
        routing = value["routing"]
        if not isinstance(routing, dict) or set(routing) - set(DEFAULT_SETTINGS["routing"]):
            raise ConfigError("Unknown chat routing option.")
        result["routing"].update(routing)
    for key in ("instructions",):
        if key in value:
            result[key] = copy.deepcopy(value[key])
    if "providers" in value:
        if not isinstance(value["providers"], dict):
            raise ConfigError("Provider overrides must be an object.")
        result["providers"] = {}
        for provider, profile in value["providers"].items():
            if not isinstance(profile, dict):
                raise ConfigError("Provider selections must be objects.")
            result["providers"][provider] = copy.deepcopy(profile)
    if not isinstance(result["instructions"], str) or "\0" in result["instructions"]:
        raise ConfigError("Chat instructions must be text without NUL characters.")
    result["instructions"] = result["instructions"].strip()
    routing = result["routing"]
    if not isinstance(routing["mode"], str) or routing["mode"] not in {"auto", "manual"}:
        raise ConfigError("Chat routing mode must be auto or manual.")
    if routing["mode"] == "auto":
        routing.update(implementer=None, reviewers=[])
    else:
        author, reviewers = routing["implementer"], routing["reviewers"]
        policy = config["routing"]
        if not isinstance(author, str) or author not in policy["allowed_implementers"]:
            raise ConfigError("Choose an allowed implementer for manual chat routing.")
        if not isinstance(reviewers, list) or not all(isinstance(item, str) and item in policy["allowed_reviewers"] for item in reviewers):
            raise ConfigError("Manual chat routing reviewers must be allowed providers.")
        if author in reviewers or author in policy["required_reviewers"]:
            raise ConfigError("The implementer must differ from every required independent reviewer.")
        routing["reviewers"] = list(dict.fromkeys(reviewers))
    if routing["planning"] not in {"auto", "always", "never"} or routing["review"] not in {"auto", "required", "none"}:
        raise ConfigError("Choose a supported planning and review mode.")
    if routing["planner"] is not None and routing["planner"] not in config["providers"]:
        raise ConfigError("The planner must be a configured provider.")
    if type(routing["independent_review"]) is not bool:
        raise ConfigError("independent_review must be a boolean.")
    if type(routing["confirm_publish"]) is not bool:
        raise ConfigError("confirm_publish must be a boolean.")
    role_models = routing.get("role_models")
    if role_models is None:
        role_models = {}
    if not isinstance(role_models, dict) or set(role_models) - {"planner", "implementer", "reviewer"}:
        raise ConfigError("role_models supports only planner, implementer and reviewer.")
    normalised_role_models = {}
    for role_name, entry in role_models.items():
        if entry is None:
            continue
        if not isinstance(entry, dict) or set(entry) - {"provider", "model", "effort"} or not isinstance(entry.get("provider"), str):
            raise ConfigError("Each role_models entry needs a provider and supports only model and effort.")
        selected_provider = entry["provider"]
        resolved = resolve_profile(config, selected_provider, {k: v for k, v in entry.items() if k != "provider"})
        normalised_role_models[role_name] = {"provider": selected_provider, "model": resolved["model"], "effort": resolved["effort"]}
    routing["role_models"] = normalised_role_models
    if routing["review"] == "none" and config["routing"]["required_reviewers"]:
        raise ConfigError("This project requires review. Its required reviewers cannot be skipped.")
    overrides = result["providers"]
    if not isinstance(overrides, dict) or set(overrides) - set(config["providers"]):
        raise ConfigError("Chat provider overrides must name configured providers.")
    for provider, overrides_for_provider in overrides.items():
        if not isinstance(overrides_for_provider, dict) or set(overrides_for_provider) - {"model", "effort"}:
            raise ConfigError("Chats can select approved model and effort values, not executables or transport settings.")
        resolve_profile(config, provider, overrides_for_provider)
    return result


def effective_config(config: dict, snapshot: dict) -> dict:
    result = copy.deepcopy(config)
    settings = validate_settings(snapshot["settings"], config)
    for provider, override in settings["providers"].items():
        selected = resolve_profile(config, provider, override)
        result["providers"][provider].update({key: selected[key] for key in ("model", "effort")})
    result["conversation_settings"] = {"conversation_id": snapshot["conversation_id"], "revision": snapshot["revision"], "settings": settings}
    return result


def unit_profiles(unit: dict, config: dict, providers: list[str], role: str | None = None) -> dict:
    """Chat pins take precedence; every chosen pair is frozen with the task."""
    proposed = unit.get("models", [])
    if not isinstance(proposed, list):
        raise ConfigError("Increment models must be a list of provider, model and reasoning choices.")
    choices = {}
    for choice in proposed:
        if not isinstance(choice, dict) or set(choice) - {"provider", "model", "effort", "role"} or not isinstance(choice.get("provider"), str):
            raise ConfigError("Each increment model needs a provider and supports only model and effort.")
        provider = choice["provider"]
        selected_role = choice.get("role")
        if selected_role is not None and (not isinstance(selected_role, str) or selected_role not in {"planner", "implementer", "reviewer"}):
            raise ConfigError("Increment model choices must name a supported role.")
        key = (provider, selected_role)
        if provider not in config["providers"] or key in choices:
            raise ConfigError("Increment model choices must name each configured provider and role at most once.")
        choices[key] = {field: value for field, value in choice.items() if field not in {"provider", "role"}}
    settings = config.get("conversation_settings", {}).get("settings", {})
    pins = settings.get("providers", {})
    role_pin = (settings.get("routing", {}).get("role_models") or {}).get(role) if role else None
    result = {}
    for provider in providers:
        pin = ({k: role_pin[k] for k in ("model", "effort") if k in role_pin}
               if role_pin and role_pin.get("provider") == provider else pins.get(provider))
        choice = pin or choices.get((provider, role)) or choices.get((provider, None))
        source = "chat" if pin else "coordinator" if choice else "configured"
        result[provider] = {**resolve_profile(config, provider, choice), "source": source}
    return result


def human_title(text: str, *, explicit: bool = False) -> str:
    if not isinstance(text, str) or "\0" in text:
        raise ConfigError("A conversation title must be text.")
    title = re.sub(r"\s+", " ", text).strip()
    if explicit and (not title or len(title) > 120):
        raise ConfigError("Use a conversation title between 1 and 120 characters.")
    if len(title) > 80 and not explicit:
        shortened = title[:77].rsplit(" ", 1)[0]
        title = (shortened or title[:77]) + "…"
    return title or "New conversation"
