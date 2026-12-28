"""SQLite source of truth shared by both interfaces."""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import sqlite3
import uuid
from pathlib import Path

from .chat_settings import DEFAULT_SETTINGS, human_title


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def identifier() -> str:
    return uuid.uuid4().hex


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path, timeout=15, isolation_level=None)
        self.connection.row_factory = sqlite3.Row
        self.connection.create_function("relay_casefold", 1, lambda value: str(value or "").casefold(), deterministic=True)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=NORMAL")
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA busy_timeout=15000")
        self.connection.executescript("""
        CREATE TABLE IF NOT EXISTS projects (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT UNIQUE NOT NULL,
            common_dir TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY, project_id TEXT REFERENCES projects(id),
            provider TEXT NOT NULL, session_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL REFERENCES conversations(id),
            role TEXT NOT NULL, content TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
            conversation_id TEXT REFERENCES conversations(id), goal TEXT NOT NULL,
            status TEXT NOT NULL, units_json TEXT NOT NULL, unit_index INTEGER NOT NULL DEFAULT 0,
            worktree TEXT, branch TEXT, source_branch TEXT, source_head TEXT, base_head TEXT, config_json TEXT NOT NULL,
            sessions_json TEXT NOT NULL DEFAULT '{}', error TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS receipts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES tasks(id),
            unit_index INTEGER NOT NULL, kind TEXT NOT NULL, provider TEXT,
            fingerprint TEXT, status TEXT NOT NULL, details_json TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, type TEXT NOT NULL, task_id TEXT,
            conversation_id TEXT, data_json TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS requests (
            scope TEXT NOT NULL, key TEXT NOT NULL, kind TEXT NOT NULL, result_id TEXT NOT NULL, payload_json TEXT,
            PRIMARY KEY(scope,key)
        );
        CREATE TABLE IF NOT EXISTS steering (
            id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES tasks(id),
            message TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS routing_knowledge (
            revision INTEGER PRIMARY KEY, document_json TEXT NOT NULL,
            source TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS worker_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT REFERENCES tasks(id),
            conversation_id TEXT REFERENCES conversations(id), unit_index INTEGER,
            provider TEXT NOT NULL, role TEXT NOT NULL, direction TEXT NOT NULL,
            content TEXT NOT NULL, session_id TEXT, model TEXT, status TEXT NOT NULL,
            metadata_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS approvals (
            id TEXT PRIMARY KEY, task_id TEXT REFERENCES tasks(id), conversation_id TEXT REFERENCES conversations(id),
            provider TEXT NOT NULL, role TEXT NOT NULL, native_request_id TEXT NOT NULL,
            request_json TEXT NOT NULL, status TEXT NOT NULL, decision_json TEXT,
            created_at TEXT NOT NULL, resolved_at TEXT
        );
        CREATE INDEX IF NOT EXISTS approval_task ON approvals(task_id,status);
        CREATE INDEX IF NOT EXISTS worker_message_task ON worker_messages(task_id,id);
        CREATE INDEX IF NOT EXISTS messages_conversation ON messages(conversation_id,id);
        CREATE INDEX IF NOT EXISTS task_project ON tasks(project_id,status);
        CREATE INDEX IF NOT EXISTS event_task ON events(task_id,id);
        CREATE INDEX IF NOT EXISTS event_conversation ON events(conversation_id,id);
        """)
        if "source_branch" not in {row[1] for row in self.connection.execute("PRAGMA table_info(tasks)")}:
            self.connection.execute("ALTER TABLE tasks ADD COLUMN source_branch TEXT")
        if "source_head" not in {row[1] for row in self.connection.execute("PRAGMA table_info(tasks)")}:
            self.connection.execute("ALTER TABLE tasks ADD COLUMN source_head TEXT")
        if "payload_json" not in {row[1] for row in self.connection.execute("PRAGMA table_info(requests)")}:
            self.connection.execute("ALTER TABLE requests ADD COLUMN payload_json TEXT")
        if "routing_json" not in {row[1] for row in self.connection.execute("PRAGMA table_info(tasks)")}:
            self.connection.execute("ALTER TABLE tasks ADD COLUMN routing_json TEXT")
        conversation_columns = {row[1] for row in self.connection.execute("PRAGMA table_info(conversations)")}
        if "title" not in conversation_columns:
            self.connection.execute("ALTER TABLE conversations ADD COLUMN title TEXT NOT NULL DEFAULT 'New conversation'")
        if "title_source" not in conversation_columns:
            self.connection.execute("ALTER TABLE conversations ADD COLUMN title_source TEXT NOT NULL DEFAULT 'auto'")
        for row in self.connection.execute("SELECT c.id,(SELECT content FROM messages WHERE conversation_id=c.id AND role='user' ORDER BY id LIMIT 1) AS first_message FROM conversations c WHERE title_source='auto'").fetchall():
            if row["first_message"]:
                self.connection.execute("UPDATE conversations SET title=?,title_source='message' WHERE id=?", (human_title(row["first_message"]), row["id"]))
        if "settings_json" not in conversation_columns:
            self.connection.execute("ALTER TABLE conversations ADD COLUMN settings_json TEXT NOT NULL DEFAULT '" + encode(DEFAULT_SETTINGS) + "'")
        if "settings_revision" not in conversation_columns:
            self.connection.execute("ALTER TABLE conversations ADD COLUMN settings_revision INTEGER NOT NULL DEFAULT 1")
        if "settings_json" not in {row[1] for row in self.connection.execute("PRAGMA table_info(messages)")}:
            self.connection.execute("ALTER TABLE messages ADD COLUMN settings_json TEXT")
        if "initial_commit" not in {row[1] for row in self.connection.execute("PRAGMA table_info(projects)")}:
            self.connection.execute("ALTER TABLE projects ADD COLUMN initial_commit TEXT")
        if "attachments_json" not in {row[1] for row in self.connection.execute("PRAGMA table_info(messages)")}:
            self.connection.execute("ALTER TABLE messages ADD COLUMN attachments_json TEXT NOT NULL DEFAULT '[]'")
        for column in ("pending_action_json", "execution_json"):
            if column not in {row[1] for row in self.connection.execute("PRAGMA table_info(messages)")}:
                self.connection.execute(f"ALTER TABLE messages ADD COLUMN {column} TEXT")
        if "pending_action_json" not in {row[1] for row in self.connection.execute("PRAGMA table_info(tasks)")}:
            self.connection.execute("ALTER TABLE tasks ADD COLUMN pending_action_json TEXT")
        if next(row for row in self.connection.execute("PRAGMA table_info(conversations)") if row[1] == "project_id")[3]:
            # Rebuild only this table to remove NOT NULL. Existing child rows
            # retain their original foreign key target and all conversation data.
            self.connection.execute("PRAGMA foreign_keys=OFF")
            try:
                with self.transaction():
                    self.connection.execute("""CREATE TABLE conversations_nullable (
                        id TEXT PRIMARY KEY, project_id TEXT REFERENCES projects(id), provider TEXT NOT NULL,
                        session_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                        title TEXT NOT NULL DEFAULT 'New conversation', title_source TEXT NOT NULL DEFAULT 'auto',
                        settings_json TEXT NOT NULL, settings_revision INTEGER NOT NULL DEFAULT 1
                    )""")
                    columns = "id,project_id,provider,session_id,created_at,updated_at,title,title_source,settings_json,settings_revision"
                    self.connection.execute(f"INSERT INTO conversations_nullable({columns}) SELECT {columns} FROM conversations")
                    self.connection.execute("DROP TABLE conversations")
                    self.connection.execute("ALTER TABLE conversations_nullable RENAME TO conversations")
            finally:
                self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA user_version=7")

    @contextlib.contextmanager
    def transaction(self):
        if self.connection.in_transaction:
            name = f"sp_{identifier()[:12]}"
            self.connection.execute(f"SAVEPOINT {name}")
            try:
                yield
            except BaseException:
                if self.connection.in_transaction:
                    self.connection.execute(f"ROLLBACK TO SAVEPOINT {name}")
                    self.connection.execute(f"RELEASE SAVEPOINT {name}")
                raise
            else:
                self.connection.execute(f"RELEASE SAVEPOINT {name}")
            return
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise
        else:
            if self.connection.in_transaction:
                self.connection.execute("COMMIT")

    @staticmethod
    def unpack(row):
        if row is None:
            return None
        result = dict(row)
        for key in list(result):
            if key.endswith("_json"):
                encoded = result.pop(key)
                result[key[:-5]] = json.loads(encoded) if encoded is not None else None
        return result

    def one(self, sql, args=()):
        return self.unpack(self.connection.execute(sql, args).fetchone())

    def all(self, sql, args=()):
        return [self.unpack(row) for row in self.connection.execute(sql, args).fetchall()]

    def execute(self, sql, args=()):
        return self.connection.execute(sql, args)

    def event(self, type, *, task_id=None, conversation_id=None, data=None):
        result = self.execute(
            "INSERT INTO events(type,task_id,conversation_id,data_json,created_at) VALUES(?,?,?,?,?)",
            (type, task_id, conversation_id, encode(data or {}), now()),
        )
        return result.lastrowid

    def receipt(self, task_id, unit_index, kind, status, *, provider=None, fingerprint=None, details=None):
        result = self.execute(
            "INSERT INTO receipts(task_id,unit_index,kind,provider,fingerprint,status,details_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (task_id, unit_index, kind, provider, fingerprint, status, encode(details or {}), now()),
        )
        return result.lastrowid

    def worker_message(self, provider, role, direction, content, *, task_id=None, conversation_id=None, unit_index=None, session_id=None, model=None, status="completed", metadata=None):
        result = self.execute(
            "INSERT INTO worker_messages(task_id,conversation_id,unit_index,provider,role,direction,content,session_id,model,status,metadata_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (task_id, conversation_id, unit_index, provider, role, direction, content, session_id, model, status, encode(metadata or {}), now()),
        )
        self.event("discussion.message", task_id=task_id, conversation_id=conversation_id, data={"message_id": result.lastrowid, "provider": provider, "role": role, "direction": direction, "status": status})
        return result.lastrowid

    def update_task(self, task_id, **values):
        permitted = {"status", "units", "unit_index", "worktree", "branch", "source_branch", "source_head", "base_head", "sessions", "error", "pending_action", "routing", "conversation_id"}
        if not values.keys() <= permitted:
            raise ValueError("Invalid task update")
        columns = {}
        for key, value in values.items():
            columns[key + "_json" if key in {"units", "sessions", "pending_action", "routing"} else key] = encode(value) if key in {"units", "sessions", "pending_action", "routing"} else value
        columns["updated_at"] = now()
        self.execute("UPDATE tasks SET " + ",".join(f"{key}=?" for key in columns) + " WHERE id=?", (*columns.values(), task_id))

    def close(self):
        self.connection.close()
