# Authentication — minty-onboarding-api's half

This service **verifies tokens; it never mints them** (`core/auth.py`). Minty (Flask)
signs the person in — email OTP or Xero — mints the onboarding JWT and hands it to the
wizard in the launch URL; the system-wide picture is `minty-accounts-api/docs/features/authentication.md`.
The repo `README.md` §Auth is the short version of this page.

## The bearer token

`Authorization: Bearer <jwt>` on every `/api/onboarding/*` endpoint except the public
reference ones (`server-time`, `currencies`, `countries`). `OnboardingBearerAuth`:

- HS256 over the **shared `SECRET_KEY`**; a malformed token, a bad signature, an expired
  one (`exp`, 60 minutes from Minty's `_mint_onboarding_token`, with 60 s of leeway for
  clock skew between hosts — `CLOCK_SKEW_LEEWAY_SECONDS`), a wrong `scope` (must be
  `"onboarding"`; `ACCEPT_ANY_SCOPE` is the documented escape hatch, `False`) and an
  unknown `user_id` are all 401. The message the wizard shows for an expired session comes from here.
- **The sign-in behind the token** (its `sid`, Phase 9, 2026-11-19): once the user is loaded,
  `minty_shared.tokens.session_alive` asks minty-accounts-api (`POST /api/internal/session/touch`,
  at most once a minute per `sid` per process; the ask keeps it alive). Signed out of Minty, or 60
  minutes without activity, is a 401 too, and the wizard sends the person to sign in again. A
  token with no `sid` passes until it expires; accounts-api unreachable is logged at ERROR and
  (minty-shared v0.9, owner 2026-11-19: "short grace, then refuse") the token is honoured only while that sign-in was confirmed alive in the last 5 minutes, then the request is refused 503 "Minty can't check your sign-in just now. Try again in a minute." (`SessionCheckUnavailableError`) - nobody is signed out by an outage, and a sign-in known to have ended stays ended (accounts-api's authentication.md section 3.3; `core/exceptions.py`). The Terms (minty-shared v0.30, the T&C rework 2026-12-02, fail closed): the touch also says whether the person still owes Minty's Terms, and unless it says explicitly that they don't, the request is refused 403 `{"error": "Accept Minty's terms to continue.", "code": "terms_acceptance_required"}` (`TermsOwedError`, `core/exceptions.py`); the app sends the person to the acceptance panel. Only "alive and nothing owed" is remembered, so the first request after accepting passes. When the sign-in has ENDED - the
  token still valid, or run out too (`minty_shared.tokens.session_ended`, owner 2026-11-19) - the
  401 is `{"error": "Unauthorized", "reason": "session_expired"}` and the wizard says the session
  has expired instead of relaunching quietly; any other 401 carries no reason.
- It answers only *who is this person*. **No role on an entity is required at the
  door**, unlike minty-payment-request-api: the first authenticated call, `POST /create`, exists to
  create the company the caller will then hold a role on. Every endpoint that names an
  entity checks membership itself — `core/permissions.entity_for_member(user_id,
  entity_id)` (a `user_entity` row, else 403 with Flask's wording). **While the company is still
  onboarding, only the person who started it may set it up (owner, 2026-12-08):** its subscriber
  (`entities.subscriber_user_id`, the creator from creation) or a superuser member. Any other member,
  any role, approved or not, is 403 `{"error": "This entity is still being set up by the person who
  started it.", "code": "setup_owner_only"}` (`SetupOwnerOnlyError`), and the wizard sends them to the
  company list. A company past onboarding is not guarded (`tests/test_state.py`). An **archived** company
  (`entities.archived_at`, minty-db v0.5; owner, 2026-11-10) gets the same 403 and sentence, superusers
  included, so nothing says it exists; and `find_resumable_entity` never resumes one
  (`tests/test_archived.py`).
- **The entity comes from the query string or the JSON body, never a header** — that is
  how Flask reads it and how the wizard sends it; `X-Entity-Id` is deliberately absent
  from `CORS_ALLOW_HEADERS` so a header nothing sends cannot be silently ignored.

## Permissions

`core/policy.py` is a port of Minty's `services/permission_policy.py` — the same roles
(`entity_base` … `super_admin`), the same `Permission` names, `has_permission`,
`is_superuser_readonly` (a system superuser with no row on the company can look, not
touch), `can_manage_role_assignment`. The petty-cash and invite endpoints gate on the
Minty permissions they port (`SALES_METHOD_VIEW` / `_CREATE`, `USER_VIEW_ALL`, …), so a
cashier who could not do it in Flask cannot do it here; `test_policy.py` pins the port
against the Flask matrix.

## What this service never does

- **Refresh a Xero token.** `core/xero_tokens.access_token_for(entity_id)` asks Minty's
  internal token service for a currently-valid token (the same assertion JWT
  minty-payment-request-api uses) and returns `None` when it cannot — *inconclusive*, never "not
  connected". `connected_tenant_ids` is the one read it makes against Xero.
- **Write to Stripe, subscriptions or `entity_function_map`.** Those endpoints proxy as the
  caller — cards, billing accounts, consent and finalize's trial start to
  minty-subscription-api (`core/subscription_client`, since 2026-10-06), `POST /modules` to
  Flask (`core/minty_client.forward` / `proxy`): the bearer forwarded verbatim, the
  upstream's status returned unflattened — a 402 for a declined card stays a 402. (Finalize
  itself writes only `entities.status` here.)
- **Send mail.** Invitations are sent by Flask; this service lists and cancels.

## Configuration

`APP_ENV` (`development`, local only, turns on DEBUG; `staging` (hosted) and `production` refuse the
placeholder `SECRET_KEY`; any other value refuses to boot - the user, 2026-12-22),
`SECRET_KEY` (shared), `ACCOUNTS_API_URL` (minty-accounts-api: the proxies, and the token service derived from it:
`ACCOUNTS_API_URL` + `/api/internal/xero/token`; required outside development, default
`http://localhost:8000` there), `SUBSCRIPTION_API_URL` (minty-subscription-api;
required outside development, default `http://localhost:8001` there — 2026-10-06),
`DATABASE_URL` `?schema=` → `DB_SCHEMA` (the
`search_path`), `ONBOARDING_WEB_URL` / `CORS_ALLOWED_ORIGINS` for the wizard's origin.
`PREVIEW_ORIGIN_REGEX` (optional, unset = off) adds a branch's preview-set origins (`https://pr-<slug>-<app>.dailyminty.com`) to CORS; minty-infra sets it on one environment only, and a value that could let in any other origin refuses to boot (`config/preview_origin.py`, the same file in all three APIs).

## Tests

`tests/test_auth.py` (every refusal, the leeway), `tests/test_policy.py`,
`tests/test_minty_client.py` (the proxy keeps Flask's status), `tests/test_xero_tokens.py`;
in the browser `minty-onboarding-web/e2e/resume.spec.ts` (a forged, expired or wrong-scope token is
refused; a valid one opens the wizard).
