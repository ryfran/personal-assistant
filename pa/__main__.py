"""
Command-line entry point.  Run `python -m pa --help`.

  python -m pa init             create/upgrade the instance database
  python -m pa chat             text the assistant from your terminal
  python -m pa preview          show today's daily message (no send)
  python -m pa send [--force]   send today's daily message now
  python -m pa serve            run the SMS webhook + daily scheduler
  python -m pa feedback export  write an anonymised usage report
  python -m pa feedback summarize <dir>   (master side) combine reports
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import sys
from pathlib import Path

from pa.config import ConfigError, load_settings

DEMO_PHONE = "+15555550100"  # used by `chat` when no owner phone is configured


def _assistant(settings, **kwargs):
    from pa.app import Assistant  # imported late so --help is fast

    return Assistant(settings, **kwargs)


def cmd_init(settings, args) -> int:
    assistant = _assistant(settings)
    print(f"Instance ready at {settings.db_path} (schema v{assistant.db.schema_version}).")
    print(f"Daily message at {assistant.db.get_meta('send_time')} {assistant.db.get_meta('timezone')}.")
    print("AI requests: " + ("enabled" if assistant.llm else "disabled (set ANTHROPIC_API_KEY to enable)"))
    return 0


def cmd_chat(settings, args) -> int:
    from pa.channels import ConsoleChannel

    if not settings.owner_phone:
        settings = dataclasses.replace(settings, owner_phone=DEMO_PHONE)
    assistant = _assistant(dataclasses.replace(settings, channel="console"), channel=ConsoleChannel())
    print("Texting your assistant. Type a message, '/send' for today's reminder, '/quit' to exit.")
    from pa import consent
    if not consent.is_opted_in(assistant.db):
        print("You haven't opted in yet: text JOIN to start receiving the daily message.")
    while True:
        try:
            text = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if text in ("/quit", "/exit"):
            return 0
        if text == "/send":
            if assistant.send_daily_reminder(force=True) is None:
                print("(Not sent: text JOIN first to opt in to the daily message.)")
            continue
        if text:
            assistant.reply_to(settings.owner_phone, text)


def cmd_preview(settings, args) -> int:
    print(_assistant(settings).preview())
    return 0


def cmd_send(settings, args) -> int:
    sent = _assistant(settings).send_daily_reminder(force=args.force)
    if sent is None:
        print("Not sent: already sent today or paused. Use --force to send anyway.")
    return 0


def cmd_serve(settings, args) -> int:
    from pa.scheduler import ReminderScheduler
    from pa.server import create_app

    verify = settings.channel == "twilio"
    if not verify:
        print("WARNING: console channel - Twilio signature checks are OFF. Do not expose this port.")
    assistant = _assistant(settings)
    scheduler = ReminderScheduler(assistant)
    scheduler.start()
    try:
        create_app(assistant, verify_signatures=verify).run(host=args.host, port=args.port)
    finally:
        scheduler.stop()
    return 0


def cmd_feedback(settings, args) -> int:
    from pa import feedback

    if args.action == "export":
        if not settings.share_feedback and not args.yes:
            print("Feedback sharing is off. Set PA_SHARE_FEEDBACK=true or pass --yes to export anyway.")
            return 1
        assistant = _assistant(settings)
        out = Path(args.out or settings.data_dir / "feedback_report.json")
        feedback.write_report(assistant.db, out, include_feature_requests=not args.no_requests)
        print(f"Wrote {out}. Please review it before sharing.")
        return 0
    # summarize (master side)
    if not args.dir:
        print("Usage: python -m pa feedback summarize <folder-of-reports>")
        return 2
    reports = feedback.load_reports(sorted(Path(args.dir).glob("*.json")))
    print(json.dumps(feedback.aggregate_reports(reports), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pa", description="Text-message personal assistant")
    parser.add_argument("--env-file", default=".env", help="settings file (default: .env)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init").set_defaults(func=cmd_init)
    sub.add_parser("chat").set_defaults(func=cmd_chat)
    sub.add_parser("preview").set_defaults(func=cmd_preview)
    p = sub.add_parser("send")
    p.add_argument("--force", action="store_true", help="send even if already sent today or paused")
    p.set_defaults(func=cmd_send)
    p = sub.add_parser("serve")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=5000)
    p.set_defaults(func=cmd_serve)
    p = sub.add_parser("feedback")
    p.add_argument("action", choices=["export", "summarize"])
    p.add_argument("dir", nargs="?", help="folder of reports (summarize)")
    p.add_argument("--out", help="output file (export)")
    p.add_argument("--no-requests", action="store_true", help="leave feature-request text out")
    p.add_argument("--yes", action="store_true", help="export even if PA_SHARE_FEEDBACK is off")
    p.set_defaults(func=cmd_feedback)

    args = parser.parse_args(argv)
    # In chat mode, routine log lines would clutter the conversation.
    quiet = args.command == "chat" and not args.verbose
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else (logging.WARNING if quiet else logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # Keep third-party HTTP logs quiet unless debugging.
    for noisy in ("httpx", "httpx2", "urllib3", "werkzeug"):
        logging.getLogger(noisy).setLevel(logging.DEBUG if args.verbose else logging.WARNING)
    try:
        settings = load_settings(args.env_file)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    return args.func(settings, args)


if __name__ == "__main__":
    sys.exit(main())
