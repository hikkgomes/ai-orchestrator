"""Revocable owner devices, Web Push and the native notification inbox."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

DEVICE_COOKIE = "relay_device"
DEVICE_LIFETIME = 90 * 24 * 60 * 60
PAIR_LIFETIME = 10 * 60
NATIVE_ALERT_LIFETIME = 7 * 24 * 60 * 60
NATIVE_ALERT_LIMIT = 500
log = logging.getLogger(__name__)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


class DeviceStore:
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.directory / "devices.sqlite3"
        if self.path.is_symlink():
            raise ValueError("Device storage must be a regular private file.")
        with self.db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS devices (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT UNIQUE NOT NULL,
                    created REAL NOT NULL, last_seen REAL NOT NULL, expires REAL NOT NULL,
                    subscription TEXT,
                    native_notifications INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS pairing (
                    code_hash TEXT PRIMARY KEY, expires REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS attempts (client TEXT NOT NULL, at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS cursors (node TEXT PRIMARY KEY, event_id INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS native_inbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, device TEXT NOT NULL,
                    node TEXT, event_id INTEGER, payload TEXT NOT NULL, created REAL NOT NULL,
                    UNIQUE(device,node,event_id)
                );
                CREATE INDEX IF NOT EXISTS native_inbox_device ON native_inbox(device,id);
                CREATE TABLE IF NOT EXISTS outbox (
                    node TEXT NOT NULL, event_id INTEGER NOT NULL, device TEXT NOT NULL,
                    payload TEXT NOT NULL, next_try REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (node, event_id, device)
                );
            """)
            if "native_notifications" not in {row[1] for row in db.execute("PRAGMA table_info(devices)")}:
                db.execute("ALTER TABLE devices ADD COLUMN native_notifications INTEGER NOT NULL DEFAULT 0")
        os.chmod(self.path, 0o600)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        try:
            with db:
                yield db
        finally:
            db.close()

    def pairing(self, public_url: str | None) -> dict:
        code = secrets.token_hex(8).upper()
        expires = time.time() + PAIR_LIFETIME
        with self.db() as db:
            db.execute("DELETE FROM pairing WHERE expires < ?", (time.time(),))
            db.execute("INSERT INTO pairing VALUES (?,?)", (_digest(code), expires))
        display = "-".join(code[i:i + 4] for i in range(0, len(code), 4))
        return {"code": display, "expires_at": expires,
                "url": public_url.rstrip("/") + "/#pair=" + display if public_url else None}

    def pair(self, code: str, name: str, client: str) -> tuple[dict, str]:
        if not isinstance(code, str) or not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise ValueError("Enter the pairing code and a device name of at most 80 characters.")
        cleaned = code.replace("-", "").replace(" ", "").upper()
        now = time.time()
        client = _digest(client)
        token, identifier = secrets.token_urlsafe(48), secrets.token_hex(12)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM attempts WHERE at < ?", (now - PAIR_LIFETIME,))
            recent = db.execute("SELECT COUNT(*) FROM attempts WHERE client=?", (client,)).fetchone()[0]
            total = db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
            if recent >= 10 or total >= 100:
                raise ValueError("Too many pairing attempts. Wait ten minutes and try again.")
            db.execute("INSERT INTO attempts VALUES (?,?)", (client, now))
            # Commit failed attempts too. Otherwise a rejected code would roll
            # back its own rate limit and allow unlimited online guesses.
            match = db.execute("DELETE FROM pairing WHERE code_hash=? AND expires>? RETURNING code_hash",
                               (_digest(cleaned), now)).fetchone() if re.fullmatch(r"[A-F0-9]{16}", cleaned) else None
            if match:
                db.execute("INSERT INTO devices(id,name,token_hash,created,last_seen,expires) VALUES (?,?,?,?,?,?)",
                           (identifier, name.strip(), _digest(token), now, now, now + DEVICE_LIFETIME))
        if not match:
            raise ValueError("That pairing code is invalid, expired or already used.")
        return {"id": identifier, "name": name.strip(), "expires_at": now + DEVICE_LIFETIME}, token

    def authenticate(self, token: str) -> dict | None:
        if not token or len(token) > 256:
            return None
        now = time.time()
        with self.db() as db:
            row = db.execute("SELECT id,name,created,last_seen,expires FROM devices WHERE token_hash=? AND expires>?",
                             (_digest(token), now)).fetchone()
            if row and row["last_seen"] < now - 60:
                db.execute("UPDATE devices SET last_seen=? WHERE id=?", (now, row["id"]))
            return dict(row) if row else None

    def list(self) -> list[dict]:
        with self.db() as db:
            return [dict(row) for row in db.execute(
                "SELECT id,name,created,last_seen,expires,(subscription IS NOT NULL OR native_notifications=1) AS notifications "
                "FROM devices WHERE expires>? ORDER BY created", (time.time(),))]

    def revoke(self, identifier: str) -> None:
        with self.db() as db:
            db.execute("DELETE FROM outbox WHERE device=?", (identifier,))
            db.execute("DELETE FROM native_inbox WHERE device=?", (identifier,))
            db.execute("DELETE FROM devices WHERE id=?", (identifier,))

    def local_browser(self) -> tuple[dict, str]:
        token, identifier, now = secrets.token_urlsafe(48), secrets.token_hex(12), time.time()
        with self.db() as db:
            db.execute("INSERT INTO devices(id,name,token_hash,created,last_seen,expires) VALUES (?,?,?,?,?,?)",
                       (identifier, "Desktop browser", _digest(token), now, now, now + DEVICE_LIFETIME))
        return {"id": identifier, "name": "Desktop browser", "expires_at": now + DEVICE_LIFETIME}, token

    def subscribe(self, identifier: str, subscription: dict | None) -> None:
        if subscription is not None:
            validate_subscription(subscription)
        with self.db() as db:
            changed = db.execute("UPDATE devices SET subscription=? WHERE id=? AND expires>?",
                                 (json.dumps(subscription) if subscription else None, identifier, time.time())).rowcount
            if not changed and subscription is not None:
                raise ValueError("Pair this device before enabling notifications.")
            if subscription is None:
                db.execute("DELETE FROM outbox WHERE device=?", (identifier,))
            else:
                db.execute("UPDATE devices SET native_notifications=0 WHERE id=?", (identifier,))
                db.execute("DELETE FROM native_inbox WHERE device=?", (identifier,))

    @staticmethod
    def _native_enabled(db, identifier: str) -> bool:
        return bool(db.execute(
            "SELECT 1 FROM devices WHERE id=? AND expires>? AND native_notifications=1",
            (identifier, time.time()),
        ).fetchone())

    def native_enable(self, identifier: str, enabled: bool) -> None:
        with self.db() as db:
            changed = db.execute(
                "UPDATE devices SET native_notifications=?,subscription=NULL WHERE id=? AND expires>?",
                (int(enabled), identifier, time.time()),
            ).rowcount
            if not changed:
                raise ValueError("Pair this device before enabling native notifications.")
            db.execute("DELETE FROM outbox WHERE device=?", (identifier,))
            if not enabled:
                db.execute("DELETE FROM native_inbox WHERE device=?", (identifier,))

    @staticmethod
    def _prune_native(db, identifier: str) -> None:
        db.execute("DELETE FROM native_inbox WHERE device=? AND created<?",
                   (identifier, time.time() - NATIVE_ALERT_LIFETIME))
        db.execute("DELETE FROM native_inbox WHERE device=? AND id NOT IN "
                   "(SELECT id FROM native_inbox WHERE device=? ORDER BY id DESC LIMIT ?)",
                   (identifier, identifier, NATIVE_ALERT_LIMIT))

    def native_pending(self, identifier: str) -> list[dict] | None:
        """Return a device-scoped batch, keeping it until acknowledged."""
        with self.db() as db:
            if not self._native_enabled(db, identifier):
                return None
            return [{"id": row["id"], "alert": json.loads(row["payload"])}
                    for row in db.execute("SELECT id,payload FROM native_inbox WHERE device=? AND created>=? ORDER BY id LIMIT 20",
                                          (identifier, time.time() - NATIVE_ALERT_LIFETIME))]

    def native_ack(self, identifier: str, ids: list[int]) -> None:
        if not isinstance(ids, list) or not 1 <= len(ids) <= 20 or any(
                type(value) is not int or not 1 <= value < 2**63 for value in ids):
            raise ValueError("Send one to twenty valid notification receipt IDs.")
        with self.db() as db:
            if not self._native_enabled(db, identifier):
                raise ValueError("Native notifications are not enabled for this device.")
            db.executemany("DELETE FROM native_inbox WHERE device=? AND id=?", [(identifier, value) for value in ids])

    def native_test(self, identifier: str) -> None:
        with self.db() as db:
            if not self._native_enabled(db, identifier):
                raise ValueError("Enable native notifications on this device first.")
            db.execute("INSERT INTO native_inbox(device,payload,created) VALUES (?,?,?)", (
                identifier, json.dumps({"title": "Relay", "body": "Native notifications are connected.",
                                        "tag": "relay-test", "url": "/"}), time.time(),
            ))
            self._prune_native(db, identifier)

    def cursor(self, node: str) -> int | None:
        with self.db() as db:
            row = db.execute("SELECT event_id FROM cursors WHERE node=?", (node,)).fetchone()
            return row[0] if row else None

    def record_events(self, node: str, cursor: int, notifications: list[tuple[int, dict]]) -> None:
        with self.db() as db:
            timestamp = time.time()
            devices = db.execute(
                "SELECT id,subscription IS NOT NULL AS browser,native_notifications FROM devices "
                "WHERE (subscription IS NOT NULL OR native_notifications=1) AND expires>?", (timestamp,)
            ).fetchall()
            # Cursor and enqueues commit together. An event already collected
            # must not be re-enqueued after its native receipt was acknowledged.
            previous = db.execute("SELECT event_id FROM cursors WHERE node=?", (node,)).fetchone()
            for event_id, payload in notifications:
                if previous and event_id <= previous[0]:
                    continue
                serialized = json.dumps(payload)
                for device in devices:
                    if device["browser"]:
                        db.execute("INSERT OR IGNORE INTO outbox(node,event_id,device,payload,next_try) VALUES (?,?,?,?,?)",
                                   (node, event_id, device["id"], serialized, timestamp))
                    if device["native_notifications"]:
                        db.execute("INSERT OR IGNORE INTO native_inbox(device,node,event_id,payload,created) VALUES (?,?,?,?,?)",
                                   (device["id"], node, event_id, serialized, timestamp))
            for device in devices:
                if device["native_notifications"]:
                    self._prune_native(db, device["id"])
            db.execute("DELETE FROM native_inbox WHERE created<? OR device NOT IN "
                       "(SELECT id FROM devices WHERE expires>? AND native_notifications=1)",
                       (timestamp - NATIVE_ALERT_LIFETIME, timestamp))
            db.execute("DELETE FROM outbox WHERE device NOT IN "
                       "(SELECT id FROM devices WHERE expires>? AND subscription IS NOT NULL)",
                       (timestamp,))
            db.execute("INSERT INTO cursors VALUES (?,?) ON CONFLICT(node) DO UPDATE SET "
                       "event_id=MAX(cursors.event_id,excluded.event_id)", (node, cursor))


def validate_subscription(subscription: dict) -> None:
    if not isinstance(subscription, dict):
        raise ValueError("Invalid push subscription.")
    endpoint = subscription.get("endpoint", "")
    if not isinstance(endpoint, str) or len(endpoint) > 4096:
        raise ValueError("Invalid push endpoint.")
    parsed = urlsplit(endpoint)
    host = parsed.hostname or ""
    allowed = host in {"fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com"} or host.endswith(".notify.windows.com")
    if parsed.scheme != "https" or not allowed or parsed.username or parsed.password or parsed.port not in {None, 443} or parsed.fragment:
        raise ValueError("The push endpoint must belong to a supported browser push service.")
    try:
        keys = subscription["keys"]
        if len(_decode(keys["auth"])) != 16 or len(_decode(keys["p256dh"])) != 65:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ValueError("Invalid push encryption keys.") from None


class PushService:
    def __init__(self, devices: DeviceStore, public_url: str | None):
        self.devices = devices
        self.public_url = public_url
        self.key_path = devices.directory / "push-private.pem"
        if self.key_path.is_symlink():
            raise ValueError("Push keys must be stored in a regular private file.")
        if not self.key_path.exists():
            key = ec.generate_private_key(ec.SECP256R1())
            encoded = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
            try:
                fd = os.open(self.key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(encoded)
        os.chmod(self.key_path, 0o600)
        key = serialization.load_pem_private_key(self.key_path.read_bytes(), password=None)
        public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        self.public_key = base64.urlsafe_b64encode(public).decode().rstrip("=")

    def send(self, subscription: dict, payload: dict) -> None:
        from pywebpush import webpush
        import requests

        class DirectPushSession(requests.Session):
            def request(self, method, url, **kwargs):
                kwargs["allow_redirects"] = False
                return super().request(method, url, **kwargs)

        validate_subscription(subscription)
        with DirectPushSession() as session:
            session.trust_env = False
            response = webpush(subscription, json.dumps(payload), vapid_private_key=str(self.key_path),
                               vapid_claims={"sub": self.public_url or "https://localhost"}, ttl=24 * 60 * 60,
                               timeout=10, requests_session=session)
            if getattr(response, "is_redirect", False):
                raise ValueError("The push service redirected the request.")

    async def test(self, identifier: str) -> None:
        with self.devices.db() as db:
            row = db.execute("SELECT subscription FROM devices WHERE id=? AND expires>?", (identifier, time.time())).fetchone()
        if not row or not row[0]:
            raise ValueError("Enable notifications on this device first.")
        await asyncio.to_thread(self.send, json.loads(row[0]), {"title": "Relay", "body": "Notifications are connected.", "tag": "relay-test", "url": "/"})

    async def flush(self) -> None:
        with self.devices.db() as db:
            items = [dict(row) for row in db.execute(
                "SELECT outbox.*,devices.subscription FROM outbox JOIN devices ON devices.id=outbox.device "
                "WHERE next_try<=? AND devices.expires>? AND devices.subscription IS NOT NULL LIMIT 20", (time.time(), time.time()))]
        for item in items:
            with self.devices.db() as db:
                current = db.execute("SELECT subscription FROM devices WHERE id=? AND expires>?", (item["device"], time.time())).fetchone()
            if not current or current[0] != item["subscription"]:
                with self.devices.db() as db:
                    db.execute("DELETE FROM outbox WHERE node=? AND event_id=? AND device=?", (item["node"], item["event_id"], item["device"]))
                continue
            remove = False
            try:
                await asyncio.to_thread(self.send, json.loads(item["subscription"]), json.loads(item["payload"]))
                remove = True
            except Exception as error:
                response = getattr(error, "response", None)
                status = getattr(error, "status_code", None) or (response.status_code if response is not None else None)
                if status in {404, 410}:
                    self.devices.subscribe(item["device"], None)
                    remove = True
                elif item["attempts"] >= 12:
                    remove = True
                # Never log a push subscription URL or encrypted payload.
                log.warning("Push delivery deferred (%s).", type(error).__name__)
            with self.devices.db() as db:
                identity = (item["node"], item["event_id"], item["device"])
                if remove:
                    db.execute("DELETE FROM outbox WHERE node=? AND event_id=? AND device=?", identity)
                else:
                    delay = min(3600, 15 * 2 ** item["attempts"])
                    db.execute("UPDATE outbox SET attempts=attempts+1,next_try=? WHERE node=? AND event_id=? AND device=?", (time.time() + delay, *identity))


def notification(event: dict, node: str) -> dict | None:
    kind, data = event.get("type", ""), event.get("data") or {}
    status = data.get("status", "")
    titles = {
        "task.ready": "Work is ready", "task.integrated": "Changes applied",
        "task.blocked": "Relay needs attention", "task.failed": "Work needs attention",
        "task.waiting_for_quota": "Waiting for model access", "task.waiting_for_approval": "Approval needed",
        "conversation.blocked": "Relay needs attention", "conversation.failed": "Relay needs attention",
        "conversation.waiting_for_quota": "Waiting for model access",
        "conversation.summarised": "Neon has replied",
        "message.completed": "Neon has replied", "message.failed": "Relay needs attention",
        "conversation.answered": "Neon has replied",
    }
    title = titles.get(kind) or (titles.get("task." + status) if kind in {"task.changed", "task.status"} else None)
    if not title:
        return None
    conversation = event.get("conversation_id") or ""
    task = event.get("task_id") or ""
    # IDs come from our store; encode the fragment anyway so a compromised peer
    # cannot turn a notification click into an external navigation.
    from urllib.parse import urlencode
    return {"title": title, "body": "Open Relay to continue.", "tag": f"relay:{node}:{task or conversation}",
            "url": "/#" + urlencode({"node": node, "conversation": conversation, "task": task}),
            "nodeId": node, "conversationId": conversation, "taskId": task}


async def monitor_notifications(controller, nodes, push: PushService) -> None:
    from .remote_nodes import NodeClient

    async def collect(node_id: str):
        try:
            cursor = push.devices.cursor(node_id)
            if node_id == "local":
                if cursor is None:
                    push.devices.record_events(node_id, controller.snapshot().get("event_cursor", 0), [])
                    return
                events = controller.events(cursor)
            else:
                client = NodeClient(nodes.get(node_id), timeout=5)
                if cursor is None:
                    snapshot = await client.tool("harness_open_workspace", {})
                    push.devices.record_events(node_id, snapshot.get("event_cursor", 0), [])
                    return
                events = (await client.tool("harness_events", {"after": cursor})).get("events", [])
            if events:
                messages = [(event["id"], payload) for event in events if (payload := notification(event, node_id))]
                push.devices.record_events(node_id, max(event["id"] for event in events), messages)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if node_id == "local":
                log.warning("Local notification collector failed (%s).", type(error).__name__)
            else:
                log.debug("Notification source unavailable (%s).", type(error).__name__)

    while True:
        try:
            await asyncio.gather(collect("local"), *(collect(node["id"]) for node in nodes.list() if node["enabled"]))
            await push.flush()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning("Notification delivery will retry (%s).", type(error).__name__)
        await asyncio.sleep(4)
