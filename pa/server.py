"""
Web server that receives incoming texts from Twilio.

Twilio calls POST /sms for each text sent to your number. We:
  1. verify the request really came from Twilio (signature check);
  2. answer immediately with an empty TwiML response (Twilio gives up
     after 15 seconds, and an AI reply can take longer);
  3. process the text on a worker thread and send the reply via the API.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor

from flask import Flask, Response, abort, request

from pa.security import verify_twilio_signature

log = logging.getLogger(__name__)

EMPTY_TWIML = '<?xml version="1.0" encoding="UTF-8"?><Response></Response>'


def create_app(assistant, verify_signatures: bool = True) -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024  # SMS webhooks are tiny
    # One worker: texts are handled one at a time, in order.
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="inbound")
    app.extensions["pa_executor"] = executor

    def _process(sender: str, body: str) -> None:
        try:
            assistant.reply_to(sender, body)
        except Exception:
            log.exception("Failed to handle inbound text")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/sms")
    def sms():
        params = request.form.to_dict()
        if verify_signatures:
            # Twilio signs the exact public URL it called (e.g. your ngrok URL),
            # which can differ from what Flask sees behind a tunnel or proxy.
            url = assistant.settings.public_url + "/sms"
            signature = request.headers.get("X-Twilio-Signature", "")
            if not verify_twilio_signature(assistant.settings.twilio_auth_token, url, params, signature):
                log.warning("Rejected /sms request with an invalid Twilio signature")
                abort(403)
        sender = params.get("From", "")
        body = params.get("Body", "")
        executor.submit(_process, sender, body)
        return Response(EMPTY_TWIML, mimetype="application/xml")

    return app
