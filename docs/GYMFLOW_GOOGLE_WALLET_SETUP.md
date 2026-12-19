# GymFlow — Google Wallet Membership Pass Setup

GymFlow implements the official **Google Wallet Generic Pass** specification (`GenericClass` + `GenericObject` signed via RS256 JWT Save-to-Google-Wallet URL).

## Current Status Without Credentials
When Google Wallet credentials are **not** configured, GymFlow transparently uses **`local_fallback`** mode:
- Each member receives a unique, non-guessable opaque QR token (`gf_...`) stored in `wallet_passes`.
- The QR code contains **only** that opaque token (never DB IDs, phone numbers, names, or payment details).
- Members access their crisp SVG QR pass (rendered server-side via `segno`) from `/member/`.
- Reception scanners validate the exact same token whether scanned from Google Wallet or the backup QR page.

## Enabling Production Google Wallet Passes
1. **Google Cloud Project:** Create or select a project and enable the **Google Wallet API**.
2. **Service Account:** Create a service account, generate a JSON key, and store it securely outside git (never commit it!).
3. **Google Pay & Wallet Console:** Register an **Issuer Account** at the Google Pay & Wallet Business Console, copy your **Issuer ID**, and authorize the service account email under **Users → Invite a user**.
4. **Optional Python dependencies:** Install `cryptography` (for RS256 JWT signing):
   ```bash
   pip install "cryptography>=42.0.0"
   ```
5. **Environment variables:**
   ```env
   GOOGLE_WALLET_ISSUER_ID=33880000000XXXXXXXX
   GOOGLE_WALLET_CLASS_SUFFIX=gymflow_membership_v1
   GOOGLE_APPLICATION_CREDENTIALS=/secure/path/service-account.json
   # OR inline JSON string for cloud platforms:
   # GOOGLE_WALLET_CREDENTIALS_JSON={"type":"service_account",...}
   GOOGLE_WALLET_ALLOWED_ORIGINS=https://your-gymflow-domain.com
   ```
6. **Restart GymFlow** and open any member profile or `/member/` portal:
   - GymFlow constructs the official JWT (`iss`, `aud="google"`, `typ="savetowallet"`, `iat`, `origins`, `payload.genericClasses`, `payload.genericObjects`).
   - Signs it with `RS256` using the service account private key.
   - Outputs `https://pay.google.com/gp/v/save/<SIGNED_JWT>` as the **Save to Google Wallet** button.

## Security Notes
- Staff can **Rotate QR Token** from any member profile to immediately revoke a compromised pass and issue a fresh token.
- Do not claim production Google Wallet issuance is live until tested end-to-end with a real Google Wallet Issuer ID and Android device.
