# CrossChat

CrossChat bridges messages between one Discord channel and Zoom chat.

## Environment variables

Set these in Render instead of committing real values:

- `DISCORD_CHANNEL_ID`
- `DISCORD_TOKEN`
- `ZOOM_WEBHOOK_URL` for Discord-to-Zoom, created with `/inc connect` in the target Zoom channel
- `ZOOM_VERIFICATION_TOKEN` for Discord-to-Zoom, shown beside that incoming webhook URL
- `ZOOM_WEBHOOK_SECRET_TOKEN` for Zoom-to-Discord, from the Zoom app/webhook event subscription

Rotate any token that has ever been pasted into chat or committed to git.

## Render

Use the included `render.yaml`, or create a Python web service with:

```bash
pip install -r requirements.txt
gunicorn app:app --workers 1 --threads 8 --timeout 0
```

The app exposes:

- `GET /health` for health checks
- `POST /zoom` for Zoom-to-Discord webhooks

To receive Zoom messages, the `/inc connect` incoming webhook is not enough. That URL only lets CrossChat send messages into Zoom.

Create a Zoom webhook/event subscription that sends chat message events to:

```text
https://your-render-service.onrender.com/zoom
```

Use that webhook app's secret token as `ZOOM_WEBHOOK_SECRET_TOKEN`. Zoom must be able to reach this public HTTPS URL, so local `127.0.0.1` will not work unless you expose it through something like ngrok.

Discord-to-Zoom uses `ZOOM_WEBHOOK_URL`. Zoom incoming webhook URLs are scoped to the chat/channel where `/inc connect` was run, so generate this URL inside the target Zoom channel.

## Discord setup

In the Discord Developer Portal, enable the bot's `MESSAGE CONTENT INTENT`. Invite the bot with permission to view and send messages in the configured channel.
