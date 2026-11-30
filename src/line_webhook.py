import os
import json
import hmac
import base64
import hashlib
from flask import Flask, request, abort

app = Flask(__name__)

CHANNEL_SECRET = os.getenv("LINE_CHANNEL_SECRET")


@app.before_request
def log_request():
    print("INCOMING REQUEST:", request.method, request.path, flush=True)


@app.route("/webhook", methods=["POST"])
def webhook():
    print("WEBHOOK POST RECEIVED", flush=True)

    if not CHANNEL_SECRET:
        print("CHANNEL_SECRET MISSING", flush=True)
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
        print("SIGNATURE ERROR", flush=True)
        abort(400)

    data = json.loads(body.decode("utf-8"))

    print("EVENT COUNT:", len(data.get("events", [])), flush=True)

    for event in data.get("events", []):
        print("EVENT TYPE:", event.get("type"), flush=True)

        source = event.get("source", {})
        user_id = source.get("userId")

        if user_id:
            print("LINE USER ID:", user_id, flush=True)

    return "OK", 200


@app.route("/", methods=["GET"])
def health():
    return "USDJPY FX LINE Webhook OK", 200


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", 5000))
    )