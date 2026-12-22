"""Telegram transport. No token-bearing URLs or API error bodies in exceptions."""
import json
import logging
import re
import secrets
import time
from contextlib import suppress
from datetime import datetime

import requests
from dotenv import dotenv_values

import config
import db
import incident
from bot import commands, messages, settings


class TelegramError(RuntimeError):
    def __init__(self, method, code, retry=0):
        super().__init__(f"Telegram {method} failed ({code})")
        self.code = code
        self.retry = retry


class Client:
    def __init__(self, token, admin):
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token or ""):
            raise ValueError("Missing or invalid TELEGRAM_BOT_TOKEN.")
        if not re.fullmatch(r"[1-9][0-9]{0,15}", str(admin)):
            raise ValueError("TELEGRAM_ADMIN_ID must be your numeric Telegram user ID.")
        self.token = token
        self.admin = int(admin)
        self.retry_at = 0

    @classmethod
    def load(cls):
        env = dotenv_values(config.BASE / ".env", interpolate=False)
        return cls(env.get("TELEGRAM_BOT_TOKEN"), env.get("TELEGRAM_ADMIN_ID"))

    def call(self, method, **data):
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        try:
            response = requests.post(url, json=data, timeout=(5, 10 + data.get("timeout", 0)),
                                     allow_redirects=False)
            result = response.json()
        except (requests.RequestException, ValueError):
            raise TelegramError(method, "connection or response error") from None
        if not isinstance(result, dict) or not isinstance(result.get("parameters", {}), dict):
            raise TelegramError(method, "unexpected response")
        if result.get("ok") and "result" in result:
            return result["result"]
        code = result.get("error_code", response.status_code)
        if method == "editMessageText" and code == 400:
            reason = str(result.get("description", "")).lower()
            if "message is not modified" in reason:
                return None
            if "message to edit not found" in reason or "message can't be edited" in reason:
                # A confirmation may already be committed. Preserve its receipt.
                data.pop("message_id")
                return self.call("sendMessage", **data)
        retry = result.get("parameters", {}).get("retry_after", 0)
        raise TelegramError(method, code if isinstance(code, int) else response.status_code,
                            retry if isinstance(retry, int) else 0)

    @classmethod
    def pair(cls, token):
        # Only a private message containing the random code from this terminal can pair.
        client = cls(token, 1)  # No chat operations during pairing.
        client.check_bot()
        code = "/start " + secrets.token_hex(6)
        print("Send this in your bot's private chat within two minutes:", code)
        deadline = time.monotonic() + 120
        offset = 0
        while time.monotonic() < deadline:
            updates = client.call("getUpdates", offset=offset, timeout=5,
                                  allowed_updates=["message", "callback_query"])
            if time.monotonic() >= deadline:
                break
            for update in updates:
                offset = update["update_id"] + 1
                message = update.get("message", {})
                sender = message.get("from", {})
                chat = message.get("chat", {})
                if (message.get("text") == code and chat.get("type") == "private"
                        and sender.get("id") == chat.get("id") and not sender.get("is_bot")):
                    print(f"Paired Telegram user {sender['id']}.")
                    return str(sender["id"])
        raise ValueError("Pairing timed out. Run setup again.")

    def check_bot(self):
        self.call("getMe")
        if self.call("getWebhookInfo").get("url"):
            raise ValueError("Use a dedicated bot without an active webhook.")

    def validate(self):
        self.check_bot()
        try:
            chat = self.call("getChat", chat_id=self.admin)
        except TelegramError as exc:
            if exc.code not in (400, 403):
                raise
            raise ValueError("Check your admin ID and press Start in the bot's private chat.") from None
        if chat.get("type") != "private" or chat.get("id") != self.admin:
            raise ValueError("A private admin chat is required.")

    def send(self, view, message_id=None):
        payload = view.payload()
        if message_id:
            return self.call("editMessageText", chat_id=self.admin, message_id=message_id, **payload)
        return self.call("sendMessage", chat_id=self.admin, **payload)

    def process(self, update, now=None):
        query = update.get("callback_query")
        message = (query or update).get("message") or {}
        sender = (query or message).get("from", {})
        chat = message.get("chat", {})
        if (sender.get("id") != self.admin or sender.get("is_bot")
                or chat.get("type") != "private" or chat.get("id") != self.admin):
            return
        text = query.get("data") if query else message.get("text")
        received_at = time.time() if now is None else now
        if not text or (not query and abs(received_at - message.get("date", 0)) > settings.LIFETIME):
            return
        open_new = query and text.startswith("open:")
        if open_new:
            text = text[5:]
        if query:
            with suppress(TelegramError):
                self.call("answerCallbackQuery", callback_query_id=query["id"])
        try:
            with db.connect() as conn:
                view = commands.handle(conn, self.admin, now, text, callback=bool(query))
        except ValueError as exc:
            view = messages.View("Settings", str(exc), ((messages.SETTINGS, messages.STATUS),))
            self.send(view)
            return
        # Preserve notification messages when opening their navigation buttons.
        self.send(view, message.get("message_id") if query and not open_new else None)

    def poll(self, stop):
        offset = 0
        register_at = 0
        delay = 2
        while not stop.is_set():
            try:
                if time.monotonic() >= register_at:
                    menu = [{"command": k, "description": v} for k, v in commands.COMMANDS.items()]
                    try:
                        self.call("setMyCommands", scope={"type": "chat", "chat_id": self.admin}, commands=menu)
                        register_at = float("inf")
                    except TelegramError as exc:
                        logging.warning("%s", exc)
                        register_at = time.monotonic() + max(300, exc.retry)
                updates = self.call("getUpdates", offset=offset, timeout=20, limit=30,
                                    allowed_updates=["message", "callback_query"])
                for update in updates:
                    if stop.is_set():
                        return
                    offset = update["update_id"] + 1
                    self.process(update)
                delay = 2
            except Exception as exc:
                # Continue collection and avoid token leakage even on malformed input.
                logging.warning("Bot polling failed (%s)", exc if isinstance(exc, TelegramError)
                                else type(exc).__name__)
                stop.wait(max(delay, getattr(exc, "retry", 0)))
                delay = min(delay * 2, 60)

    def deliver(self):
        if time.monotonic() < self.retry_at:
            return False
        with db.connect(readonly=True) as conn:
            row = conn.execute("SELECT * FROM outbox ORDER BY id LIMIT 1").fetchone()
            if not row:
                return True
            overrides = db.get(conn, "overrides", {})

        now = time.time()
        muted = False
        try:
            item = json.loads(row["payload"])
            if not all(isinstance(item[key], str) for key in ("key", "severity", "name", "text")):
                raise ValueError
            if item["time"] != row["created_at"]:
                raise ValueError
            muted = item["severity"] == "warning" and overrides.get("mute_until", 0) > now
            expired = row["created_at"] < now - config.OUTBOX_SECONDS
            send = not muted and not expired and incident.target_enabled(item["key"])
            if send:
                view = messages.notification(item)
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            # Discard a malformed local record so subsequent alerts can proceed.
            logging.warning("Invalid alert in outbox (id=%s)", row["id"])
            send = False

        if send:
            try:
                self.send(view)
            except TelegramError as exc:
                logging.warning("%s", exc)
                self.retry_at = time.monotonic() + exc.retry
                return False

        with db.connect() as conn:
            conn.execute("DELETE FROM outbox WHERE id=? AND payload=?", (row["id"], row["payload"]))
            if send:
                conn.execute("""INSERT INTO alert_history(item,severity,message,sent_at)
                                VALUES (?,?,?,?)""", (item["key"], item["severity"], item["text"],
                                                       datetime.now().isoformat()))
            elif muted:
                # Do not clear a newer alert for the same resource.
                key = "notified:" + item["key"]
                if db.get(conn, key) == item["time"]:
                    db.put(conn, key, None)
        return True
