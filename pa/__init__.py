"""
Personal Assistant (PA) - a text-message-based personal assistant.

The package is the "master codebase". Each user runs their own *instance*
(think: a fork). Everything that makes an instance personal - its daily
message sections, its contacts, its quotes, its custom plugins - lives in
the instance's data directory and database, NOT in this package. That
separation is what lets an instance pull upgrades from the master codebase
without losing its customizations.

Three kinds of messages flow through the app:
  1. Reminder  (agent -> user): the daily message, built from "sections".
  2. Request   (user -> agent): change sections, formatting or data.
  3. Response  (agent -> user): describes changes made / answers questions.
"""

__version__ = "0.1.0"
