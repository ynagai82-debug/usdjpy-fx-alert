import os
import json
import hmac
import base64
import hashlib
from pathlib import Path

from flask import Flask, request, abort

app = Flask(__name__)

CHANNEL_SECRET = os.getenv("LINE_CHANNEL_SECRET")

BASE_DIR = Path(__file__).resolve().parent.parent
USER_ID_FILE = BASE_DIR / "data" / "line_user_id.txt"


@app.route("/webhook", methods=["POST"])
def webhook():

    if not CHANNEL_SECRET:
        abort(500)

    signature = request.headers.get("X-Line-Signature", "")
    body = request.get_data()

    digest = hmac.new(
        CHANNEL_SECRET.encode("utf-8"),
        body,
        hashlib.sha256
    ).digest()

    expected = base64.b64encode(digest).decode("utf-8")

    if not hmac.compare_digest(signature, expected):
        abort(400)

    data = json.loads(body.decode("utf-8"))

    for event in data.get("events", []):
        source = event.get("source", {})
        user_id = source.get("userId")

        if user_id and event.get("type") in ["follow", "message"]:
            USER_ID_FILE.parent.mkdir(parents=True, exist_ok=True)
            USER_ID_FILE.write_text(user_id, encoding="utf-8")

            print("LINE_USER_ID:", user_id)

    return "OK", 200


@app.route("/", methods=["GET"])
def health():
    return "USDJPY FX LINE Webhook OK", 200


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", 5000))
    )
