# Social Accounts — OAuth Callback URLs

The **Social Accounts** module connects one account per platform per user via
OAuth 2.0. Every provider redirects back to a **fixed, stable callback URL** on
this backend. Register these exact URLs in each developer portal — they never
change and require no modification.

## Callback URLs to register

Local development (`BACKEND_URL=http://localhost:8000`):

| Platform  | Callback URL (Redirect URI)                          | Portal |
|-----------|------------------------------------------------------|--------|
| Facebook  | `http://localhost:8000/api/auth/facebook/callback`   | https://developers.facebook.com |
| Instagram | `http://localhost:8000/api/auth/instagram/callback`  | https://developers.facebook.com |
| LinkedIn  | `http://localhost:8000/api/auth/linkedin/callback`   | https://developer.linkedin.com |
| X (Twitter) | `http://localhost:8000/api/auth/x/callback`        | https://developer.x.com |
| Pinterest | `http://localhost:8000/api/auth/pinterest/callback`  | https://developers.pinterest.com |
| Threads   | `http://localhost:8000/api/auth/threads/callback`    | https://developers.facebook.com |

Production uses the exact same paths on the real HTTPS backend origin supplied
in the host environment (`BACKEND_URL`), and the exact redirect URIs already
registered in each provider's dashboard:
`{BACKEND_URL}/api/auth/{platform}/callback` (plus explicit `*_REDIRECT_URI`
overrides when a portal requires a byte-for-byte match). No production URL is
hardcoded or invented in this repo; `.env.production.example` and
`.env.production` intentionally leave them blank. Startup refuses placeholder
or `http://` values in production (`validate_production_config`).

Local development keeps its own callbacks in `.env.example`
(`BACKEND_URL=http://localhost:8000`). Do not point production provider
dashboards at local callbacks or invent new ones — update the host environment
to the registered domain instead.

> Note: X (Twitter) uses the public slug **`x`** in the callback path, while the
> app refers to it internally as `twitter`. Register `/api/auth/x/callback`.

## Environment variables

Add credentials to `.env` (see `.env.example`). A platform with no credentials
returns a clear error on Connect — there is **no simulated/mock connect**; every
account is connected through real OAuth.

```dotenv
# Local development only (see .env.production.example for the production template).
# Public base URL of THIS backend — callback URLs derive from it.
BACKEND_URL=http://localhost:8000

# Facebook + Instagram share the Meta app credentials (see Meta OAuth Setup).
META_APP_ID=
META_APP_SECRET=

# Other platforms: one client id/secret pair each.
LINKEDIN_CLIENT_ID=
LINKEDIN_CLIENT_SECRET=
X_CLIENT_ID=
X_CLIENT_SECRET=
PINTEREST_CLIENT_ID=
PINTEREST_CLIENT_SECRET=
THREADS_CLIENT_ID=
THREADS_CLIENT_SECRET=
```

## OAuth scopes requested and required for publishing

| Platform  | Requested scopes | Required publishing scopes |
|-----------|------------------|----------------------------|
| Facebook  | `public_profile`, `email`, `pages_show_list`, `pages_manage_posts` | `pages_show_list`, `pages_manage_posts` |
| Instagram | `instagram_basic`, `instagram_content_publish`, `instagram_manage_insights`, `pages_show_list`, `pages_read_engagement`, `business_management` | `instagram_basic`, `instagram_content_publish`, `pages_show_list`, `pages_read_engagement` |
| LinkedIn  | `openid`, `profile`, `email`, `w_member_social` (+ `r_organization_admin`, `w_organization_social`, `r_organization_social` for Company Pages) | `openid`, `profile`, `w_member_social` (+ the three org scopes for `org:` destinations) |
| X (Twitter) | `tweet.read`, `tweet.write`, `users.read`, `offline.access`, `media.write` (PKCE) | all five |
| Pinterest | `user_accounts:read`, `boards:read`, `boards:write`, `pins:read`, `pins:write` | `boards:read`, `boards:write`, `pins:read`, `pins:write` |
| Threads   | `threads_basic`, `threads_content_publish` | both |

Granted scopes are recorded from what the provider actually returns (comma- and
whitespace-separated formats are both parsed). Where Meta's token endpoint omits
`scope`, the app reads `/me/permissions` rather than assuming every requested
scope was approved. A missing required scope flags the account for
re-authorization without disconnecting it.

## How the flow works

1. **Start** — the frontend calls `POST /api/social/{platform}/connect`. If the
   platform is configured, the response contains an `authorize_url`; the SPA
   redirects the browser there. (X uses PKCE; the code verifier is carried in a
   signed, short-lived `state` token, so no server session is needed.)
2. **Consent** — the user approves on the provider, which redirects to
   `GET /api/auth/{platform}/callback?code=...&state=...`.
3. **Exchange** — the backend verifies `state` (identifying the user, guarding
   CSRF and rejecting replay via a one-time JTI nonce plus an HttpOnly browser
   binding cookie), swaps the `code` for tokens, fetches the profile, and
   upserts the account. Tokens are stored server-side and **never** returned by
   the API.

   Token lifecycle per provider:
   - **Facebook / Instagram** — the short-lived code exchange is upgraded via
     `GET /oauth/access_token?grant_type=fb_exchange_token` to a ~60-day
     long-lived token. Renewal uses the same `fb_exchange_token` grant with the
     long-lived access token (there is no separate refresh token); expiry is
     updated from `expires_in` while scopes and `platform_user_id` are preserved.
   - **Threads** — `th_exchange_token` for the long-lived token, then
     `th_refresh_token` on the access token to renew it.
   - **Pinterest / LinkedIn / X** — standard `refresh_token` grant (Pinterest
     sends `continuous_refresh=true`).
4. **Return** — the browser is bounced back to `/accounts?connected={platform}`
   (or `?error=...`) so the UI can show a toast.

## Management API

| Method & path | Purpose |
|---|---|
| `GET /api/social/accounts` | Overview: connected accounts + per-platform summary |
| `GET /api/social/{platform}` | One connected account (404 if none) |
| `POST /api/social/{platform}/connect` | Begin connect (returns `authorize_url`) |
| `DELETE /api/social/{platform}` | Disconnect and delete stored credentials |
| `POST /api/social/{platform}/refresh` | Refresh tokens / re-sync |

`{platform}` here is the internal key (`instagram`, `facebook`, `twitter`,
`linkedin`, `threads`, `pinterest`). Only the OAuth **callback** uses the `x`
slug for Twitter.

Pinterest adds three endpoints, because every Pin must be saved to a board:

| Method & path | Purpose |
|---|---|
| `GET /api/social/pinterest/boards` | The caller's boards (live from Pinterest) + current default |
| `PUT /api/social/pinterest/default-board` | Set the board Pins default to (`{"board_id": "..."}`) |
| `DELETE /api/social/pinterest/default-board` | Clear that default |

---

# Data Deletion

Meta requires every app to declare how a user gets their data back. Three URLs
cover it, and all three are live:

| Meta dashboard field | URL (production) |
|---|---|
| Data Deletion Instructions URL | `https://xelobot.com/data-deletion` |
| Data Deletion Callback URL | `{BACKEND_URL}/api/auth/meta/delete` |
| Deauthorize Callback URL | `{BACKEND_URL}/api/auth/meta/deauthorize` |

`/api/auth/threads/delete` and `/api/auth/threads/uninstall` are the *same two
endpoints* under their original names, kept because they are already registered
in the Threads app. Either name works in either app — the handler verifies the
`signed_request` against every configured app secret (`THREADS_CLIENT_SECRET`
and `META_APP_SECRET`), so one URL serves the Threads app and the
Facebook/Instagram app alike.

A verified request deletes every Facebook, Instagram and Threads connection
belonging to the Meta user it names, including the stored access tokens, and
answers with the `{url, confirmation_code}` pair Meta's spec requires. Rows are
matched on `social_accounts.platform_user_id` — the app-scoped Meta user id —
because an Instagram row's `account_id` is the Instagram Business account id,
not the Facebook user id Meta sends. `account_id` is checked as a fallback so
connections made before that column existed are still found.

An unverifiable request is answered identically and changes nothing, so the
endpoint cannot be used to discover which accounts exist.

## The rest of the deletion flow

* **Disconnect one platform** — `DELETE /api/social/{platform}`, from the
  Social Accounts page. Deletes the row, and with it the access token, refresh
  token and account metadata. Nothing else about the account is touched.
* **Delete the whole account** — `DELETE /auth/me`, from Settings → Danger Zone.
  Requires the body `{"confirmation": "DELETE"}`; the user it deletes is taken
  from the bearer token and cannot be named in the request. Removes every
  user-owned row (see `app/services/account_deletion.py`) and then the user.
* **Public instructions** — `/data-deletion` on the frontend, no login required.

## Token encryption at rest

`social_accounts.access_token` / `refresh_token` are encrypted with Fernet via
the `EncryptedString` column type (`app/core/crypto.py`), keyed from
`TOKEN_ENCRYPTION_KEY`. Generate a key with:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

The variable accepts a comma-separated list so keys can be rotated: the first
encrypts, all of them are tried when decrypting. Tokens written before the key
was set stay readable and are re-written as ciphertext on the next startup, so
switching encryption on breaks no existing connection. **Losing the key means
every connected account must be reconnected** — it is not recoverable.

---

# Threads Setup (Threads API)

## 1. Meta dashboard

At <https://developers.facebook.com/apps/> open (or create) the app, add the
**Threads API** product, and under *Threads API → Settings* set:

| Dashboard field | URL (production) |
|---|---|
| Redirect Callback URL | `https://autosocial-backend-282n.onrender.com/api/auth/threads/callback` |
| Uninstall Callback URL | `https://autosocial-backend-282n.onrender.com/api/auth/threads/uninstall` |
| Delete Callback URL | `https://autosocial-backend-282n.onrender.com/api/auth/threads/delete` |

Locally the same three paths on `http://localhost:8000`. All three must be
**HTTPS in production** — Meta will not call an unsecured URL.

Meta requires all three before the settings will save, and validates the
uninstall/delete URLs by requesting them. Both answer `200` with JSON and
**never redirect**, which is what lets the dashboard save.

Copy the **App ID** → `THREADS_CLIENT_ID` (or `THREADS_APP_ID`) and the
**App secret** → `THREADS_CLIENT_SECRET` (or `THREADS_APP_SECRET`). The secret
is what verifies Meta's `signed_request` on those two callbacks, so an app with
no secret configured accepts the call and deletes nothing.

### What the uninstall / delete callbacks do

Meta POSTs a `signed_request` (HMAC-SHA256 over the payload, keyed with the app
secret) naming the Threads user. Both callbacks verify it and delete that
Threads connection — the stored token and handle, which is the entirety of what
this app holds for Threads. An unverified call is answered identically and
changes nothing, so the endpoint cannot be used to probe which accounts exist.

`delete` additionally answers with the `url` + `confirmation_code` pair Meta's
spec requires; the status URL (`/api/auth/threads/delete/status`) reports the
deletion complete, because it is done inline rather than queued.

Add yourself as a **Threads tester** (*App roles → Roles*) and accept the
invite from the Threads app settings, or authorization fails until the app is
reviewed. The Threads account being connected must be a public profile.

## 2. Permissions

`threads_basic` and `threads_content_publish`, both marked **required**: the
first identifies the account, the second creates and publishes the post. An
account authorized without one shows "Reconnect required" rather than failing at
publish time.

## 3. Tokens

- The code exchange returns a **short-lived** token (~1 hour), immediately
  swapped for a **long-lived** one (60 days) via
  `GET /access_token?grant_type=th_exchange_token`.
- Threads issues **no refresh token** — the long-lived token renews *itself* via
  `GET /refresh_access_token?grant_type=th_refresh_token`, returning a fresh
  60-day token. It must be at least 24 hours old to be refreshable.
- **A token left unrefreshed for 60 days dies permanently** and the account must
  be reconnected. The backend therefore refreshes proactively before publishing,
  and once reactively if a token is rejected mid-post.

## 4. Publishing

Two steps, the same container model as Instagram:

1. `POST /v1.0/{threads-user-id}/threads` with `media_type=TEXT` (plus `text`),
   or `media_type=IMAGE` with `image_url` — returns a `creation_id`.
2. `POST /v1.0/{threads-user-id}/threads_publish` with that `creation_id` —
   returns the published post id, saved as the post's `external_id`.

Image containers are polled until Threads reports `FINISHED` before publishing.
Threads downloads the image itself, so it must be a public URL — which is what
`POST /api/media` provides for uploads.

Limits: 500 characters per post; images JPEG/PNG. **Video is not published** —
nothing in the post pipeline hosts video, so a video attachment is refused with
a clear message instead of being sent as an image.

---

# Pinterest Setup (API v5)

## 1. Developer dashboard

At <https://developers.pinterest.com/apps/> open your app and set:

- **Redirect URI** — exactly `{BACKEND_URL}/api/auth/pinterest/callback`
  (local: `http://localhost:8000/api/auth/pinterest/callback`). Pinterest
  matches this byte-for-byte, including the trailing path and scheme.
- Copy the **App ID** → `PINTEREST_CLIENT_ID` and **App secret** →
  `PINTEREST_CLIENT_SECRET` into `.env`, then restart the backend.

Pinterest only allows an HTTPS redirect URI on some app configurations; if
`http://localhost` is rejected, register the deployed HTTPS callback and test
the connect flow against the deployed backend.

## 2. Scopes

Requested at connect time: `user_accounts:read`, `boards:read`, `boards:write`,
`pins:read`, `pins:write`. The last four are exactly what `POST /v5/pins`
requires, so all four are marked **required** — an account authorized before one
of them was requested shows "Reconnect required" on its card instead of failing
at publish time.

## 3. Tokens

- Access token: 30 days. Refresh token: 60 days, refreshable indefinitely
  (continuous refresh).
- Token requests use HTTP **Basic** client auth and always send
  `continuous_refresh=true` — required by apps created before 2025-09-25 and
  ignored by newer ones.
- The backend refreshes proactively before publishing and reactively once on a
  401, persisting rotated tokens immediately.

## 4. Trial access and the Sandbox

A newly approved app has **Trial** access, and this is the part that decides
whether publishing works at all:

> A Trial-tier app may create Pins **only in Pinterest's Sandbox environment**.
> Creating one in production is refused with **403**.

Sandbox is the same v5 API on a different host, with its own tokens:

| | Production | Sandbox |
|---|---|---|
| API + token host | `api.pinterest.com/v5` | `api-sandbox.pinterest.com/v5` |
| Consent screen | `www.pinterest.com/oauth/` | same |
| Creating Pins on Trial | ❌ 403 | ✅ |

`PINTEREST_SANDBOX` (default `true`) selects the host for **both** the token
exchange and every API call. Once the app is granted Standard access, set it to
`false` and **reconnect Pinterest** — a token issued by one environment is
rejected by the other. No other change is needed.

Other Trial notes:

- Pins created in Sandbox are visible on your own profile but are separate
  entities from production ones.
- Video Pins are not available in Sandbox. This integration only creates image
  Pins, so nothing here depends on that.
- Rate limits are per-app **per-day** rather than per-user per-minute; a 429
  surfaces as "Pinterest rate limit reached" on the post.

---

# Meta OAuth Setup

Facebook and Instagram are both connected through a single **Meta app**. This
section is the complete, step-by-step setup.

## 1. Required Meta products

In the [Meta Developer Portal](https://developers.facebook.com) create an app
(type **Business**) and add these products:

| Product | Used for |
|---|---|
| **Facebook Login** (or *Facebook Login for Business*) | Connecting a Facebook account + its Pages, and Instagram via those Pages |
| **Instagram Graph API** (Instagram product) | Reading/publishing to the linked Instagram Business account |

Both Facebook and Instagram authenticate through the **official Facebook Login**
dialog and the single **Meta app** (`META_APP_ID` / `META_APP_SECRET`) — the same
model Buffer/Hootsuite/Later use. They are still **separate connections** in the
UI (separate Connect buttons); connecting Instagram never marks Facebook as
connected.

On **Connect Instagram**:

- The user logs in with **Facebook** (fresh login forced via
  `auth_type=reauthenticate`) and grants Pages access.
- The app lists **every** Instagram Business account linked to a granted Page.
  - **0** → clear error, nothing connected.
  - **1** → connected automatically.
  - **many** → the user **picks one**; only that account is stored.
- **Business/Creator accounts only** (they must be linked to a Facebook Page).
- There is **no simulated/mock connect** and no hard-coded token anywhere.

## 2. Required permissions / scopes

Requested automatically by the app during the OAuth redirect — you only need to
add them to the app's permission list and (for production) submit them for App
Review.

**Facebook** (`/api/auth/facebook/callback`)
- `public_profile`
- `email`
- `pages_show_list`
- `pages_manage_posts`

**Instagram** (`/api/auth/instagram/callback`) — granted through Facebook Login
- `instagram_basic`
- `instagram_content_publish`
- `instagram_manage_insights`
- `pages_show_list`
- `pages_read_engagement`
- `business_management`

While the app is in **Development mode** these work for users with a **role** on
the app (Admin/Developer/Tester) without App Review. Add your test users under
*App Roles → Roles*.

## 3. Callback URLs to register

Add these **exact** Valid OAuth Redirect URIs.

- Facebook → *Facebook Login → Settings → Valid OAuth Redirect URIs*:
  ```
  http://localhost:8000/api/auth/facebook/callback
  ```
- Instagram (authorizes via the same Facebook Login dialog) — add to *Facebook
  Login → Settings → Valid OAuth Redirect URIs*:
  ```
  http://localhost:8000/api/auth/instagram/callback
  ```

For production, register the same paths on the real HTTPS `BACKEND_URL` already
configured on the host. HTTPS is required by Meta for non-localhost URLs.

## 4. Where to place App ID and App Secret

Copy them from *App → Settings → Basic* into **`.env`** (never commit real
secrets — `.env` is git-ignored):

```dotenv
# Facebook — from App > Settings > Basic
META_APP_ID=1604802984403205
META_APP_SECRET=<your app secret>
META_GRAPH_VERSION=v21.0
META_REDIRECT_URI=http://localhost:8000/api/auth/facebook/callback

# Instagram uses the SAME Meta app — only its redirect URI is separate.
INSTAGRAM_REDIRECT_URI=http://localhost:8000/api/auth/instagram/callback
```

The app reads all of these from the environment — nothing is hardcoded. Both
Facebook and Instagram use `META_APP_ID` / `META_APP_SECRET`. There is no
personal access token and no simulated connect — every account is connected
per-user via real OAuth. Restart the backend after editing `.env`.

## 5. How to test Facebook login

1. Put `META_APP_ID` / `META_APP_SECRET` in `.env` and restart the backend.
2. Open the app → **Social Accounts** → click **Connect** on the Facebook card.
3. You're redirected to `https://www.facebook.com/v21.0/dialog/oauth?...` — log
   in and approve the permissions.
4. Facebook redirects to `/api/auth/facebook/callback`, which exchanges the
   code for a token, fetches your profile, stores the account, and bounces you
   back to `/accounts?connected=facebook` with a success toast.
5. The card now shows **Connected**, your name, and the last sync time.

Backend logs for each step:
```
OAuth callback: exchanging code for facebook (user N)
Connected facebook account @<name> (user N), token expires in <s>s
```

## 6. How to test Instagram login

1. Add the **Instagram Graph API** product to the same Meta app. No extra
   credentials — Instagram uses `META_APP_ID` / `META_APP_SECRET`. Register the
   Instagram callback URL (step 3). Restart the backend.
2. Your Instagram account must be **Professional** (Business/Creator) **and
   linked to a Facebook Page** you manage.
3. **Social Accounts → Connect** on the Instagram card → you're sent to the
   **Facebook** login dialog (forced fresh login); grant the account/Pages →
   approve.
4. The callback exchanges the code, upgrades to a **long-lived** token (~60
   days), and lists every Instagram Business account linked to a granted Page:
   - none → clear error, nothing connected;
   - one → connected automatically;
   - several → a picker appears; **choose one**, only it is stored.
5. The card shows **Connected** with your `@username`, profile picture, and
   connected date. Facebook stays a **separate** card (Not Connected unless you
   connect it too).

## 7. Additional required steps (checklist)

- [ ] App created (Business type) in the Meta Developer Portal.
- [ ] Facebook Login + Instagram products added.
- [ ] Both callback URLs registered exactly as above.
- [ ] `META_APP_ID` / `META_APP_SECRET` in `.env`; backend restarted.
- [ ] Test users given an app **role** (dev mode) — or the app submitted for
      **App Review** with the scopes above (production).
- [ ] Instagram account is Professional (Business/Creator) and linked to a
      Facebook Page.
- [ ] For production: app switched to **Live** mode, HTTPS callback URLs added,
      a Privacy Policy URL set in *Settings → Basic*.
- [ ] **Rotate the App Secret** if it was ever shared in plaintext.

## Security notes

- Access/refresh tokens are stored server-side and **never** returned by the
  API (`SocialAccountRead` omits them). The connect flow only takes secrets in.
- `access_token` and `refresh_token` on both `social_accounts` and
  `pending_connections` are encrypted at rest with Fernet
  (`TOKEN_ENCRYPTION_KEY`). Production fails closed at startup if the key is
  missing or invalid; there is no plaintext fallback in production. Existing
  plaintext rows are encrypted in place on startup and by migration `0011`.
- The OAuth `state` is a signed, short-lived JWT (15 minutes) keyed by the
  dedicated `OAUTH_STATE_SECRET` in production (distinct from `JWT_SECRET`). It
  carries the user id, PKCE verifier where used, and a random JTI whose row in
  `oauth_state_nonces` is consumed exactly once by the callback, alongside an
  HttpOnly `xelobot_oauth_state` cookie bound to the same JTI and user. Replayed,
  expired, tampered, cross-user and cross-platform callbacks are rejected.

## Missing external configuration (production)

The repository intentionally contains no real production URLs, credentials, or
generated secrets. Before a production deploy, supply on the host (Render
Environment, not in this repo):

- `JWT_SECRET` and `OAUTH_STATE_SECRET` — distinct strong random secrets.
- `TOKEN_ENCRYPTION_KEY` — existing Fernet key (comma-separated when rotating;
  keep the old key so stored tokens remain readable). Never auto-replace it.
- `BACKEND_URL`, `FRONTEND_URL` — the real HTTPS origins matching the provider
  dashboards; `META_REDIRECT_URI`, `INSTAGRAM_REDIRECT_URI`,
  `PINTEREST_REDIRECT_URI`, `THREADS_REDIRECT_URI` only if a portal requires an
  explicit exact match.
- `META_APP_ID` / `META_APP_SECRET` plus the per-platform client id/secret pairs
  for LinkedIn, X, Pinterest and Threads as used.

Provider dashboards and Render environment variables are not modified by this
code; update them out of band to match the real registered callback URLs.
