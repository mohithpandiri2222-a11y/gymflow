# GymFlow — WhatsApp Integration Setup

GymFlow uses **deterministic, rule-based WhatsApp commands** via Twilio — **no AI or LLM is used**.

## 1. Environment Variables
Add these to `.env`:
```env
TWILIO_ACCOUNT_SID=ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
TWILIO_AUTH_TOKEN=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
TWILIO_WHATSAPP_FROM=whatsapp:+14155238886
TWILIO_VALIDATE_SIGNATURE=true
ADMIN_PHONE=whatsapp:+91XXXXXXXXXX
```
If Twilio credentials are empty, GymFlow continues working cleanly and logs outbound notifications as `skipped` without crashing.

## 2. Webhook Configuration
1. Expose your server publicly with HTTPS (e.g. Render URL or `ngrok http 5000`).
2. In **Twilio Console → Messaging → WhatsApp Sandbox Settings** (or WhatsApp Sender settings):
   - **When a message comes in:** `https://your-domain.com/whatsapp-webhook`
   - **Method:** `POST`
3. Set `TWILIO_VALIDATE_SIGNATURE=true` in production to reject spoofed webhook POST requests.

## 3. Supported Deterministic Member Commands
| Command | Response |
|---|---|
| `hi` / `menu` / `help` | Deterministic command menu |
| `status` / `membership` / `expiry` | Plan name, expiry date, days remaining (verified phone only) |
| `bookings` / `my bookings` | Upcoming or recent bookings |
| `CANCEL BK-000001` | Cancels eligible booking linked to sender's verified phone |
| `STOP` / `OPTOUT` | Sets `whatsapp_opt_in = 0` (stops proactive reminders) |
| `OPTIN` | Re-enables proactive reminders |

## 4. Proactive Notifications & Compliance
- Notifications respect each member's `whatsapp_opt_in` flag and the gym's global `whatsapp_enabled` setting.
- **Deduplication:** `notification_logs.dedupe_key` (UNIQUE) prevents duplicate expiry or inactivity messages even if jobs rerun.
- **Retries:** Failed deliveries are queued with backoff (`attempts < 3`) and retried by the `whatsapp_retries` job.
- For production WhatsApp Business Platform accounts (outside the 24-hour customer care window), configure approved message templates in Meta/Twilio for expiry and inactivity reminders.
