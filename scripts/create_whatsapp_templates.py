"""
One-time helper to create GymFlow's 6 official Twilio Quick Reply Content Templates
using the Twilio Content API (https://www.twilio.com/docs/content/twilio-quick-reply).

Usage (run manually with your configured .env):
    python scripts/create_whatsapp_templates.py

It prints the exact TWILIO_CONTENT_SID_* lines to paste into your .env file.
It does NOT modify .env and does NOT send any WhatsApp messages.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import Config
from services.whatsapp_bot_service import TEMPLATE_BUTTONS
from twilio.rest import Client


TEMPLATE_SPECS = [
    ("TWILIO_CONTENT_SID_MAIN_MENU", "gymflow_main_menu", "main_menu", "Welcome to {{1}}!\n\nHow can we help you today?", {"1": "GymFlow Fitness Studio"}),
    ("TWILIO_CONTENT_SID_MEMBERSHIP", "gymflow_membership_result", "membership_result", "{{1}}", {"1": "Your Membership Details"}),
    ("TWILIO_CONTENT_SID_BOOKINGS", "gymflow_bookings_result", "bookings_result", "{{1}}", {"1": "Your Upcoming Confirmed Bookings"}),
    ("TWILIO_CONTENT_SID_MORE_OPTIONS", "gymflow_more_options", "more_options", "{{1}}", {"1": "More Options — choose what you'd like to manage:"}),
    ("TWILIO_CONTENT_SID_NOTIFICATIONS", "gymflow_notifications", "notifications", "{{1}}", {"1": "Notification Preferences"}),
    ("TWILIO_CONTENT_SID_CANCEL_CONFIRM", "gymflow_cancel_confirm", "cancel_confirm", "{{1}}", {"1": "Confirm booking cancellation?"}),
]


def main():
    if not Config.TWILIO_SID or not Config.TWILIO_TOKEN:
        print("ERROR: TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN must be set in .env first.")
        sys.exit(1)

    client = Client(Config.TWILIO_SID, Config.TWILIO_TOKEN)
    print("Creating GymFlow Twilio Quick Reply Content Templates...\n")
    for env_var, friendly_name, btn_key, body, variables in TEMPLATE_SPECS:
        actions = [
            {"title": b["title"], "id": b["id"]}
            for b in TEMPLATE_BUTTONS[btn_key]
        ]
        created = client.content.v1.contents.create(
            friendly_name=friendly_name,
            language="en",
            variables=variables,
            types={"twilio/quick-reply": {"body": body, "actions": actions}},
        )
        print(f"{env_var}={created.sid}")
    print("\nCopy the lines above into your .env file and restart GymFlow.")


if __name__ == "__main__":
    main()
