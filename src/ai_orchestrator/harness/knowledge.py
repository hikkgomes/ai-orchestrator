"""Explicit role defaults. Task history is never learned or fed into new work."""

from __future__ import annotations

import copy
import datetime as dt
import re

from .store import Store, encode, identifier, now


PROVIDERS = {"agy", "codex", "claude"}
KINDS = {"strength", "limitation", "preference", "prompt_style"}
ROLES = {"all", "coordinator", "implementer", "reviewer"}
CAVEAT = "These are recorded outcomes, not provider rankings. Task difficulty, model versions, access failures and repeated attempts differ; counts alone do not establish superiority."


class KnowledgeError(ValueError):
    pass


def seed_entries() -> list[dict]:
    return []


def validate_editable(value: dict) -> dict:
    if not isinstance(value, dict):
        raise KnowledgeError("Routing knowledge must be an object.")
    preferences = value.get("preferences")
    if not isinstance(preferences, dict) or set(preferences) != {"implementer", "reviewers"}:
        raise KnowledgeError("Preferences require implementer and reviewers.")
    author, reviewers = preferences["implementer"], preferences["reviewers"]
    if not isinstance(author, str) or author not in PROVIDERS or not isinstance(reviewers, list) or not reviewers or not all(isinstance(item, str) and item in PROVIDERS and item != author for item in reviewers):
        raise KnowledgeError("Choose a known preferred implementer and at least one different preferred reviewer.")
    entries = value.get("entries")
    if not isinstance(entries, list) or len(entries) > 64:
        raise KnowledgeError("Knowledge entries must be a list of at most 64 items.")
    normalised, ids = [], set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) - {"id", "provider", "kind", "role", "text", "source", "date", "evidence"}:
            raise KnowledgeError("Each knowledge entry needs provider, kind, role, text, source, date and evidence.")
        item = copy.deepcopy(entry)
        item.setdefault("id", identifier())
        item.setdefault("date", now()[:10])
        item.setdefault("evidence", [])
        if not isinstance(item["id"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", item["id"]) or item["id"] in ids:
            raise KnowledgeError("Knowledge entry IDs must be unique short identifiers.")
        if not all(isinstance(item.get(key), str) and item[key] in choices for key, choices in (("provider", PROVIDERS), ("kind", KINDS), ("role", ROLES))):
            raise KnowledgeError("Unknown knowledge provider, kind or role.")
        for field, limit in (("text", 3000), ("source", 1000)):
            if not isinstance(item.get(field), str) or not item[field].strip() or len(item[field]) > limit:
                raise KnowledgeError(f"Knowledge {field} must be a non-empty string of at most {limit} characters.")
            item[field] = item[field].strip()
        try:
            if not isinstance(item["date"], str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", item["date"]):
                raise ValueError
            dt.date.fromisoformat(item["date"])
        except (ValueError, TypeError):
            raise KnowledgeError("Knowledge dates must use YYYY-MM-DD.") from None
        if not isinstance(item["evidence"], list) or len(item["evidence"]) > 12 or not all(isinstance(ref, str) and 0 < len(ref) <= 1500 for ref in item["evidence"]):
            raise KnowledgeError("Evidence must be a list of at most 12 source references, URLs or receipt references.")
        normalised.append(item)
        ids.add(item["id"])
    result = {"preferences": {"implementer": author, "reviewers": list(dict.fromkeys(reviewers))}, "entries": normalised}
    if len(encode(result)) > 100_000:
        raise KnowledgeError("Routing guidance exceeds its 100,000-character limit.")
    return result


class Knowledge:
    def __init__(self, store: Store):
        self.store = store
        with store.transaction():
            if not store.one("SELECT revision FROM routing_knowledge LIMIT 1"):
                self._save({"preferences": {"implementer": "claude", "reviewers": ["codex"]}, "entries": seed_entries(), "observations": {"through_receipt_id": 0, "refreshed_at": None, "by_provider": [], "validation_counts": {}, "task_status_counts": {}, "caveat": CAVEAT}}, "initial-guidance", 1)

    def _save(self, document: dict, source: str, revision: int) -> dict:
        document = copy.deepcopy(document)
        document.update(revision=revision, updated_at=now())
        self.store.execute("INSERT INTO routing_knowledge(revision,document_json,source,created_at) VALUES(?,?,?,?)", (revision, encode(document), source, document["updated_at"]))
        return document

    def read(self) -> dict:
        document = self.store.one("SELECT document_json FROM routing_knowledge ORDER BY revision DESC LIMIT 1")["document"]
        # Old installations may contain aggregate receipts. Never expose them
        # as current routing context, even before the next explicit edit.
        document["observations"] = {"enabled": False, "through_receipt_id": 0, "refreshed_at": None, "by_provider": [], "validation_counts": {}, "task_status_counts": {}, "caveat": "Cross-project learning is disabled."}
        return document

    def update(self, patch: dict, expected_revision: int) -> dict:
        if type(expected_revision) is not int or not isinstance(patch, dict):
            raise KnowledgeError("Supply an integer expected_revision and a knowledge object.")
        with self.store.transaction():
            previous = self.read()
            if previous["revision"] != expected_revision:
                raise KnowledgeError("Routing knowledge changed. Reload it before saving your edits.")
            if set(patch) - set(previous):
                raise KnowledgeError("Unknown routing knowledge field.")
            for key in ("revision", "updated_at", "observations"):
                if key in patch and patch[key] != previous[key]:
                    raise KnowledgeError(f"{key} is controller-owned and cannot be edited.")
            updated = validate_editable({"preferences": patch.get("preferences", previous["preferences"]), "entries": patch.get("entries", previous["entries"])})
            if all(updated[key] == previous[key] for key in updated):
                return previous
            result = self._save({**previous, **updated}, "owner-edit", expected_revision + 1)
            self.store.event("routing.updated", data={"revision": result["revision"], "source": "owner-edit"})
            return result

    def refresh(self) -> dict:
        """Keep the old settings API without collecting cross-project history."""
        return self.read()


def provider_guidance(document: dict | None, provider: str, role: str) -> str:
    # Model-specific tool permissions live in adapters, not learned prompts.
    return ""
