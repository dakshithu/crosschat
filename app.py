import asyncio
import hashlib
import hmac
import logging
import os
import threading
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import discord
import requests
from discord.ext import commands
from flask import Flask, jsonify, request


logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("crosschat")

app = Flask(__name__)


def _required_env(name: str) -> str | None:
    value = os.getenv(name)
    if not value:
        logger.warning("%s is not set", name)
    return value


DISCORD_TOKEN = _required_env("DISCORD_TOKEN")
DISCORD_CHANNEL_ID_RAW = _required_env("DISCORD_CHANNEL_ID")
ZOOM_WEBHOOK_URL = _required_env("ZOOM_WEBHOOK_URL")
ZOOM_VERIFICATION_TOKEN = _required_env("ZOOM_VERIFICATION_TOKEN")
ZOOM_WEBHOOK_SECRET_TOKEN = os.getenv("ZOOM_WEBHOOK_SECRET_TOKEN") or ZOOM_VERIFICATION_TOKEN

try:
    DISCORD_CHANNEL_ID = int(DISCORD_CHANNEL_ID_RAW or "0")
except ValueError:
    logger.error("DISCORD_CHANNEL_ID must be a Discord channel ID integer")
    DISCORD_CHANNEL_ID = 0

intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)

_discord_thread: threading.Thread | None = None
_discord_started = threading.Event()


def _with_query_param(url: str, key: str, value: str) -> str:
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query[key] = value
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def send_to_zoom(text: str) -> tuple[bool, str]:
    if not ZOOM_WEBHOOK_URL or not ZOOM_VERIFICATION_TOKEN:
        return False, "Zoom webhook env vars are missing"

    headers = {
        "Authorization": ZOOM_VERIFICATION_TOKEN,
        "Content-Type": "application/json",
    }
    try:
        zoom_url = _with_query_param(ZOOM_WEBHOOK_URL, "format", "message")
        response = requests.post(zoom_url, headers=headers, data=text.encode("utf-8"), timeout=10)

        if 200 <= response.status_code < 300:
            return True, "sent"
        return False, f"Zoom returned {response.status_code}: {response.text[:300]}"
    except requests.RequestException as exc:
        return False, f"Zoom request failed: {exc}"


async def send_to_discord(text: str) -> None:
    channel = bot.get_channel(DISCORD_CHANNEL_ID)
    if channel is None:
        channel = await bot.fetch_channel(DISCORD_CHANNEL_ID)
    await channel.send(text)


def _extract_zoom_text(data: dict[str, Any]) -> str:
    # Handles common Zoom webhook/chatbot shapes and keeps unknown payloads useful.
    for path in (
        ("payload", "object", "message"),
        ("payload", "message"),
        ("message",),
        ("text",),
        ("content",),
    ):
        current: Any = data
        for key in path:
            if not isinstance(current, dict):
                current = None
                break
            current = current.get(key)
        if isinstance(current, str) and current.strip():
            return current.strip()

    sender = (
        data.get("payload", {})
        .get("object", {})
        .get("sender", {})
        .get("user_name")
    )
    if sender:
        return f"Zoom message from {sender}"
    return f"Zoom event: {data.get('event', 'unknown')}"


def _zoom_validation_response(data: dict[str, Any]) -> dict[str, str] | None:
    plain_token = data.get("payload", {}).get("plainToken")
    if data.get("event") != "endpoint.url_validation" or not plain_token or not ZOOM_WEBHOOK_SECRET_TOKEN:
        return None

    encrypted_token = hmac.new(
        ZOOM_WEBHOOK_SECRET_TOKEN.encode("utf-8"),
        plain_token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return {"plainToken": plain_token, "encryptedToken": encrypted_token}


def _verify_zoom_signature(raw_body: bytes) -> bool:
    if not ZOOM_WEBHOOK_SECRET_TOKEN:
        return False

    timestamp = request.headers.get("x-zm-request-timestamp")
    signature = request.headers.get("x-zm-signature")
    if not timestamp or not signature:
        return False

    message = f"v0:{timestamp}:".encode("utf-8") + raw_body
    digest = hmac.new(
        ZOOM_WEBHOOK_SECRET_TOKEN.encode("utf-8"),
        message,
        hashlib.sha256,
    ).hexdigest()
    expected_signature = f"v0={digest}"
    return hmac.compare_digest(expected_signature, signature)


@app.get("/")
def home():
    return jsonify(
        {
            "service": "CrossChat",
            "status": "running",
            "discord_ready": bot.is_ready(),
        }
    )


@app.get("/health")
def health():
    return jsonify({"ok": True, "discord_ready": bot.is_ready()})


@app.post("/zoom")
def zoom_to_discord():
    raw_body = request.get_data()
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        body = {}

    # --- 1. HANDLE NATIVE OUTGOING WEBHOOK FORMAT ---
    # Native Outgoing Webhook app puts token/cmd directly in top level body layout
    if "cmd" in body or "content" in body:
        incoming_token = request.headers.get("Authorization") or body.get("token")
        if incoming_token != ZOOM_WEBHOOK_SECRET_TOKEN:
            logger.warning("Unauthorized native Outgoing Webhook token mismatch.")
            return jsonify({"error": "unauthorized"}), 401

        # DEDUPLICATION FILTER: Ignore messages sent by the Discord bot or the incoming link itself
        sender_name = body.get("userName", "")
        if "CrossChat" in sender_name or body.get("userId") == "bot":
            logger.info("Ignored looped webhook message sent by bot user: %s", sender_name)
            return jsonify({"ok": True, "status": "ignored loop"}), 200

        if not bot.is_ready():
            return jsonify({"error": "discord bot is not ready"}), 503

        text = body.get("content", "").strip()
        if not text:
            return jsonify({"ok": True, "status": "no text"})

        future = asyncio.run_coroutine_threadsafe(
            send_to_discord(f"**Zoom [{sender_name}]:** {text}"),
            bot.loop,
        )
        try:
            future.result(timeout=10)
            return jsonify({"ok": True})
        except Exception as exc:
            logger.exception("Failed to relay Zoom text to Discord")
            return jsonify({"error": str(exc)}), 500

    # --- 2. FALLBACK FOR STANDARD EVENT SUBSCRIPTION FORMAT ---
    validation = _zoom_validation_response(body)
    if validation:
        return jsonify(validation)

    token = request.headers.get("Authorization") or request.args.get("token")
    body_token = body.get("token") if isinstance(body, dict) else None
    signed_by_zoom = _verify_zoom_signature(raw_body)
    authorized_manual_test = ZOOM_VERIFICATION_TOKEN and (
        token == ZOOM_VERIFICATION_TOKEN or body_token == ZOOM_VERIFICATION_TOKEN
    )

    if not signed_by_zoom and not authorized_manual_test:
        return jsonify({"error": "unauthorized"}), 401

    if not bot.is_ready():
        return jsonify({"error": "discord bot is not ready"}), 503

    text = _extract_zoom_text(body)
    future = asyncio.run_coroutine_threadsafe(
        send_to_discord(f"[Zoom] {text}"),
        bot.loop,
    )
    try:
        future.result(timeout=10)
    except Exception as exc:
        logger.exception("Failed to relay Zoom message to Discord")
        return jsonify({"error": str(exc)}), 500

    return jsonify({"ok": True})


@bot.event
async def on_ready():
    logger.info("Connected to Discord as %s; monitoring channel %s", bot.user, DISCORD_CHANNEL_ID)


@bot.event
async def on_message(message: discord.Message):
    if message.author == bot.user:
        return

    if message.channel.id != DISCORD_CHANNEL_ID:
        return

    content = message.content.strip()
    if not content and message.attachments:
        content = " ".join(attachment.url for attachment in message.attachments)
    if not content:
        return

    formatted_msg = f"{message.author.display_name}: {content}"
    ok, detail = await asyncio.to_thread(send_to_zoom, formatted_msg)
    if ok:
        logger.info("Relayed Discord message to Zoom")
    else:
        logger.warning("Discord to Zoom relay failed: %s", detail)

    await bot.process_commands(message)


def start_discord_bot_once() -> None:
    global _discord_thread

    if _discord_thread and _discord_thread.is_alive():
        return
    if not DISCORD_TOKEN:
        logger.error("Discord bot not started because DISCORD_TOKEN is missing")
        return

    def runner() -> None:
        _discord_started.set()
        try:
            asyncio.run(bot.start(DISCORD_TOKEN))
        except Exception:
            logger.exception("Discord bot crashed")

    _discord_thread = threading.Thread(target=runner, name="discord-bot", daemon=True)
    _discord_thread.start()


if os.getenv("DISABLE_DISCORD_BOT") != "1":
    start_discord_bot_once()


if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, use_reloader=False)
