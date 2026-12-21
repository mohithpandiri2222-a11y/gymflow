# GymFlow — WhatsApp Integration Setup Guide

GymFlow uses the **Twilio WhatsApp API** with **deterministic, rule-based commands** — **no AI, no LLMs, and no chatbot APIs**.

---

## 1. Environment Variables

Configure these in `.env` (never commit `.env` or hardcode secrets):

```env
WHATSAPP_ENABLED=true
TWILIO_ACCOUNT_SID=ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
TWILIO_AUTH_TOKEN=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
TWILIO_WHATSAPP_FROM=whatsapp:+14155238886
TWILIO_WEBHOOK_URL=https://your-domain.com/whatsapp-webhook
TWILIO_VALIDATE_SIGNATURE=true
ADMIN_PHONE=whatsapp:+91XXXXXXXXXX
```

If Twilio credentials are missing, **Admin → Settings & Logs** honestly displays **`NOT CONFIGURED`** and lists missing variable names (never values). Outbound messages are logged as `skipped` and never faked as delivered.

---

## 2. Step-by-Step Setup (Twilio WhatsApp Sandbox — Development)

1. **Create a Twilio account** at https://www.twilio.com/try-twilio.
2. **Activate WhatsApp Sandbox:** In Twilio Console → *Messaging → Try it out → Send a WhatsApp message*.
3. **Connect your test phone:** Send the displayed `join <sandbox-word>` message from your phone's WhatsApp to the sandbox number (`+1 415 523 8886`).
4. **Configure `.env`:** Paste your Account SID, Auth Token, and Sandbox `From` number (`whatsapp:+14155238886`).
5. **Expose your local server over HTTPS** (e.g. `ngrok http 5000`) or deploy GymFlow to Render/Railway.
6. **Set `TWILIO_WEBHOOK_URL`** in `.env` to `https://<your-https-host>/whatsapp-webhook` and keep `TWILIO_VALIDATE_SIGNATURE=true`.
7. **Configure Incoming Webhook URL** in Twilio Sandbox Settings:
   - *When a message comes in:* `https://<your-https-host>/whatsapp-webhook`
   - *Method:* `POST`
8. **Configure Status Callback URL:** GymFlow automatically attaches `https://<your-https-host>/whatsapp-status` to every outbound Twilio REST call when `TWILIO_WEBHOOK_URL` is set. You can also set this URL directly in Twilio Messaging Service settings.
9. **Test outgoing messages:** Go to **Admin → Settings & Logs → Send Test WhatsApp Message**, enter your connected test phone (`E.164`), check the confirmation box, and submit.
10. **Test incoming commands:** Reply `STATUS`, `BOOKINGS`, `CANCEL BK-000001`, `STOP`, or `OPTIN` from WhatsApp.

---

## 3. Production WhatsApp Sender & Template Approval

- Register your dedicated business phone number in **Twilio Console → Messaging → Senders → WhatsApp Senders** (requires Meta Business verification).
- **24-hour customer care window:** Free-form replies are allowed within 24 hours of a user's inbound message.
- **Business-initiated notifications** (expiry reminders, inactivity reminders, payment/activation confirmations outside the 24h window) require **Meta-approved WhatsApp message templates**.
- GymFlow's `send_whatsapp()` and `send_and_log_whatsapp()` accept `template_sid` (Twilio Content Template SID) and `content_variables` for production template sending.
- **Transactional vs Promotional:** Promotional messages (`is_promotional=True`) are suppressed unless `members.whatsapp_marketing_opt_in = 1`.

---

## 4. Supported Deterministic Commands

| Command | Behavior |
|---|---|
| `STATUS` | Current plan, status (`ACTIVE` / `EXPIRING SOON` / `EXPIRED`), start date, expiry date, days remaining |
| `BOOKINGS` | Upcoming confirmed bookings (ID, date, time, category, trainer/class) |
| `CANCEL BK-000001` | Cancels booking owned by verified sender phone (respects cancellation cutoff) |
| `STOP` / `OPTOUT` | Sets `whatsapp_opt_in = 0`, `whatsapp_marketing_opt_in = 0`, records `whatsapp_opt_out_at` |
| `OPTIN` | Sets `whatsapp_opt_in = 1`, records `whatsapp_opt_in_at` |

---

## 5. Delivery Tracking, Retries & Security

- **Statuses:** `QUEUED`, `SENT` (Twilio accepted — not yet delivered), `DELIVERED`, `READ`, `FAILED`, `SKIPPED`. Status callbacks never downgrade `delivered`/`read` back to `sent`.
- **Retries:** Temporary failures retry with exponential backoff (`15m → 60m → 240m`, max 3 attempts) and respect member opt-out. Permanent Twilio error codes (`21211`, `21614`, `63016`, `63024`, etc.) are flagged `permanent_failure=1` and excluded from automatic and manual retries.
- **Webhook security:** Official Twilio `RequestValidator` checks `X-Twilio-Signature` using `TWILIO_WEBHOOK_URL`. Inbound webhooks deduplicate idempotently via `MessageSid` and return valid TwiML XML. Error strings scrub tokens/SIDs before logging or storing.
