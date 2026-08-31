# Deploying Daily Digest

Two pieces: the **backend on Railway** (Postgres) and the **Android APK** you sideload.

## 1. Backend → Railway

1. **Railway** → **New Project** → **Deploy from GitHub repo** → select `dailyNews`.
2. Point the service at the backend: set **Root Directory** to `backend/` (Settings → Root Directory). `backend/railway.json` also declares the Dockerfile + `/health` healthcheck.
3. Add the **PostgreSQL** plugin — Railway injects `DATABASE_URL` automatically (the app already reads it; SQLite → Postgres is a free swap).
4. Add **Variables**:
   | Var | Value |
   |---|---|
   | `API_KEY` | a random secret — `openssl rand -hex 32` |
   | `LLM_API_KEY` | your DeepSeek key |
   | `LLM_MODEL` | `deepseek-v4-flash` |
   | `LLM_BASE_URL` | `https://api.deepseek.com` (default, optional) |
   | `DIGEST_REFRESH_CRON` | `0 13 * * *` (daily at 13:00 UTC; optional) |
   | `EXPO_PUSH_ACCESS_TOKEN` | Expo access token when Expo push security is enabled (optional) |

   `DIGEST_REFRESH_CRON` is a five-field UTC cron expression. The scheduler runs in
   the backend process, so deploy exactly one Uvicorn worker/replica. For multiple
   replicas, move this job to a singleton platform cron service before enabling it.
5. **Deploy.** Copy the public URL: `https://<service>.up.railway.app`.

Smoke-test: `curl https://<service>.up.railway.app/health` → `{"status":"ok"}`.

## 2. Build the Android APK

```bash
./scripts/build-apk.sh
```

This ensures `mobile/.env` exists and runs EAS Build with the `preview` profile (produces a plain **APK**).

Prereqs (one-time):
```bash
npm i -g eas-cli
eas login            # free Expo account
eas update:configure # one-time: links the EAS project + sets the updates URL (enables OTA)
```

For Android remote pushes, configure Firebase Cloud Messaging **v1** before the
first push-enabled build: generate a Firebase service-account key and upload it
through `eas credentials` → Android → Google Service Account → FCM V1. In EAS
Environment Variables, add the Firebase `google-services.json` as a secret
**file** variable named `GOOGLE_SERVICES_JSON` for every build environment used
(`preview` and/or `production`). `mobile/app.config.js` supplies that file to
`expo.android.googleServicesFile`; it also uses `mobile/google-services.json`
when present for a local build. Do not commit the service-account key.
`EXPO_PUSH_ACCESS_TOKEN` is separate optional Expo push-service authentication,
not an FCM credential.

Set these in `mobile/.env` before building:

```bash
EXPO_PUBLIC_API_URL=https://<service>.up.railway.app
EXPO_PUBLIC_API_KEY=<same API_KEY as the backend>
```

> Leave `EXPO_PUBLIC_API_URL` empty to fall back to local dev (`10.0.2.2:8000` on the emulator).

### Local build (alternative, no Expo account)

Requires the Android SDK (already set up on this machine):

```bash
cd mobile
npx expo prebuild -p android
npx expo run:android --variant release
# APK: android/app/build/outputs/apk/release/app-release.apk
```

## 3. Sideload the APK

1. Get the `.apk` onto your phone (EAS gives a download link; or AirDrop / Drive / USB for a local build).
2. Open it → allow **"Install unknown apps"** for the source app.
3. Open **Daily Digest** and grant notification permission. The app registers its Expo token with the backend; the backend generates a digest daily on the configured UTC cron and sends a readiness alert when it completes. **Refresh digest** still triggers an on-demand generation when the current digest is stale.

## 4. OTA updates (no reinstall)

After the first APK install, push **JS-only** changes over the air — no new APK, no store:

```bash
./scripts/update-app.sh "changed the header"
# or:
npx eas update --channel preview --message "changed the header"
```

The installed app fetches the new bundle on next launch. Native changes (new native modules, `app.json` native keys, SDK bumps) still need a fresh `./scripts/build-apk.sh`.

## Environment reference

| Var | Where | Purpose |
|---|---|---|
| `DATABASE_URL` | backend (Railway auto) | Postgres connection |
| `API_KEY` | backend | shared auth key (`X-API-Key`) |
| `LLM_API_KEY` / `LLM_MODEL` / `LLM_BASE_URL` | backend | DeepSeek / OpenAI-compatible LLM |
| `DIGEST_REFRESH_CRON` | backend | five-field UTC digest schedule; defaults to daily 13:00 UTC |
| `EXPO_PUSH_ACCESS_TOKEN` | backend | optional Expo token for push-security-enabled projects |
| `EXPO_PUBLIC_API_URL` | mobile build | backend URL |
| `EXPO_PUBLIC_API_KEY` | mobile build | must match backend `API_KEY` |

## Security notes

- The key embedded in the APK is **extractable** — it stops casual abuse and protects your LLM spend, but not a determined attacker. Move to real user auth for a multi-user product.
- Never commit `API_KEY` or `.env` — both are gitignored (`.env` files).
