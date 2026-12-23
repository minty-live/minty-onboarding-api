import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv
from minty_shared.config import app_env
from minty_shared.logctx import logging_config

from config.dburl import database_url, parse_database_url
from config.preview_origin import preview_origin_regexes

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent

# Shared with the Flask app (Petty Cash) and minty-payment-request-api. Flask MINTS
# the JWTs this service verifies, so a mismatch here 401s every request rather
# than failing loudly at boot. All three services must read it from one source.
_DEFAULT_SECRET_KEY = "change-me-in-production"
SECRET_KEY = os.environ.get("SECRET_KEY", _DEFAULT_SECRET_KEY)
# development | production. Anything else, or unset, is production.
# APP_ENV: development (local only), staging (every hosted service that is not production) or
# production (the default); anything else refuses to boot (the user, 2026-12-22). Debug is local only.
APP_ENV = app_env()
DEBUG = APP_ENV == "development"

# REFUSE TO BOOT WITH THE PLACEHOLDER KEY OUTSIDE DEVELOPMENT. On 2026-09-14 the production
# deployment ran without SECRET_KEY set: every authenticated call answered 401
# "Signature verification failed" while the public endpoints kept working, and nothing
# said why. Worse than broken, it was forgeable -- the fallback string is in the repo.
# A crash at startup is the loud failure this comment used to say we did not have.
if not DEBUG and SECRET_KEY == _DEFAULT_SECRET_KEY:
    raise ImproperlyConfigured(
        "SECRET_KEY is not set. It must be the same value the Flask app mints tokens "
        "with; without it every request is refused with 401. Refusing to start."
    )
ALLOWED_HOSTS = os.environ.get("ALLOWED_HOSTS", "*").split(",")

# Deliberately no django.contrib.contenttypes / django.contrib.auth.
#
# Copied from minty-payment-request-api for the same reason, which holds doubly here:
# authentication is our own bearer scheme (core.auth) and authorisation our own
# membership checks (core.permissions). There is no admin, no sessions, no
# ContentType lookups. Installing them only made `migrate` want to CREATE TABLE
# django_content_type / auth_* inside pettycashv3 -- a schema Alembic owns --
# which fails on any database where those tables already exist.
INSTALLED_APPS = [
    "corsheaders",
    "core",
    "minty_db",
    "onboarding",
]
# minty_db's models are the schema (minty-db, generated from 01_schema_rebased.sql). Its
# migrations are run by hand (python -m minty_db migrate), never by a service: None here keeps
# `migrate` from ever touching them, and lets a SQLite test run build the tables from the models.
MIGRATION_MODULES = {"minty_db": None}

#: The ``service`` on this API's api_error / job_error rows in ui_event (minty_shared.django.ui_events).
MINTY_UI_EVENT_SERVICE = "onboarding-api"

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "core.middleware.RequestLoggingMiddleware",
    "minty_shared.django.ui_events.ApiErrorEventMiddleware",  # api_error rows in ui_event
    "django.middleware.common.CommonMiddleware",
]

# ---------------------------------------------------------------------------
# CORS -- the onboarding wizard is a separate origin (its own Next.js app)
#
# Note what is NOT in CORS_ALLOW_HEADERS: x-entity-id. minty-payment-request-api scopes a
# request to a company through that header; onboarding passes entity_id in the
# query string or body, because its FIRST call (create the entity) has no entity
# to name yet. Advertising a header nothing sends would only invite one to be
# sent and then silently ignored.
# ---------------------------------------------------------------------------
ONBOARDING_WEB_URL = os.environ.get("ONBOARDING_WEB_URL", "http://localhost:3030").rstrip("/")

# Optional override; defaults to the wizard's own origin.
CORS_ALLOWED_ORIGINS = [
    origin.strip().rstrip("/")
    for origin in (os.environ.get("CORS_ALLOWED_ORIGINS") or ONBOARDING_WEB_URL).split(",")
    if origin.strip()
]
# A branch's preview set (config/preview_origin.py); unset = off.
CORS_ALLOWED_ORIGIN_REGEXES = preview_origin_regexes(os.environ.get("PREVIEW_ORIGIN_REGEX"))
CORS_ALLOW_HEADERS = [
    "authorization",
    "content-type",
    "accept",
    "origin",
    "x-minty-session",  # the tab id on api_error rows (ui_event)
    "x-request-id",  # the front end's id for this call, on its error rows (ui_event)
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

# ---------------------------------------------------------------------------
# Database -- the same database and schema the Flask app owns
#
# This service is a TENANT of pettycashv3, never its owner. Every model is
# managed = False and this repo ships no migrations: Alembic in Minty is the
# owner-of-record for all DDL. A new column means an Alembic migration there
# first, then a hand-edit of the model here.
# ---------------------------------------------------------------------------
# One DATABASE_URL, the schema inside it: postgresql://user:pass@host:5432/db?schema=pettycashv3
# (config/dburl.py). DB_SCHEMA is the schema every model lives in, shared with Minty, which
# reads the same URL the same way. pettycashv3 is the permanent production name and the
# default; it is a setting, not a literal - every db_table is unqualified and resolves through
# search_path, and the raw queries read this. The test settings and the root conftest read it
# too, so `?schema=pettycash_alt` on the test URL proves it.
_DEFAULT_DB, DB_SCHEMA = parse_database_url(database_url())

DATABASES = {"default": _DEFAULT_DB}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LANGUAGE_CODE = "en-us"
USE_I18N = False
USE_TZ = True

# UTC for storage, Hong Kong for the one thing that is a display decision:
# GET /api/onboarding/server-time answers "what is today" so the wizard's date
# picker caps at the user's local midnight rather than the browser's. Minty
# hardcodes Asia/Hong_Kong (models/db.py, bootstrap.py) and this must agree with
# it, or the two services disagree about what day it is.
TIME_ZONE = "UTC"
DISPLAY_TIMEZONE = os.environ.get("DISPLAY_TIMEZONE", "Asia/Hong_Kong")

# ---------------------------------------------------------------------------
# Cross-module: the Flask app and the subscription API
#
# There are no STRIPE_* or XERO_* credentials in this service, and adding any
# would be a bug. Whoever owns the external rail owns the write:
#
#   * Xero rotates refresh tokens on every use and invalidates the previous one,
#     so only ONE service may call /connect/token. That service is Flask.
#     minty-payment-request-api's settings.py makes the same choice for the same reason.
#   * Stripe and the subscription tables have one writer, minty-subscription-api
#     (the subscription engine). A second writer there is a money bug, not a merge
#     conflict.
#
# So anything touching a Xero token or a module grant is a call to Flask, and
# anything touching cards, trials or billing consent is a call to the
# subscription API. core/minty_client.py and core/subscription_client.py are the
# only modules that make those calls, so the rule is enforceable by reading two
# files.
# ---------------------------------------------------------------------------
# Required outside development (no silent default): locally it is accounts-api on 8000.
ACCOUNTS_API_URL = (os.environ.get("ACCOUNTS_API_URL") or ("http://localhost:8000" if DEBUG else "")).strip().rstrip("/")
if not ACCOUNTS_API_URL:
    raise ImproperlyConfigured("ACCOUNTS_API_URL is required and is not set")
# Required outside development: a missing value would send every card, consent and
# finalize call to a localhost that does not exist on the host, and the wizard would
# only ever say "something went wrong".
SUBSCRIPTION_API_URL = os.environ.get("SUBSCRIPTION_API_URL", "").strip().rstrip("/")
if not SUBSCRIPTION_API_URL:
    if not DEBUG:
        raise ImproperlyConfigured("SUBSCRIPTION_API_URL is not set.")
    SUBSCRIPTION_API_URL = "http://localhost:8001"
# Seconds. A constant, not configuration.
MINTY_PROXY_TIMEOUT = 20

# Flask's internal Xero token endpoint, authenticated with the shared SECRET_KEY. Derived
# from ACCOUNTS_API_URL, the same way minty-payment-request-api derives it, so the two
# services cannot point at different token services.
#
# These were previously read by core/xero_tokens.py via getattr() with a fallback, but were
# never defined here -- so the getattr could only ever return its fallback and the setting
# looked configurable while being nothing of the sort. Defining them is the fix; do not
# re-introduce the getattr.
#
# SECURITY: this endpoint vends live Xero access tokens. It must not be routable from the
# public internet -- restrict it at the ingress.
XERO_TOKEN_SERVICE_URL = f"{ACCOUNTS_API_URL}/api/internal/xero/token"
XERO_TOKEN_SERVICE_TIMEOUT = 15
# accounts-api's one Xero account/contact sync, on the same host (Phase 4 of the Flask retirement,
# 2026-11-06; onboarding/services/xero_lists.py), and Xero's accounting API for the wizard's lists.
XERO_SYNC_URL = f"{ACCOUNTS_API_URL}/api/internal/xero/sync"
XERO_API_BASE_URL = (os.environ.get("XERO_API_BASE_URL") or "https://api.xero.com/api.xro/2.0").rstrip("/")

# ---------------------------------------------------------------------------
# Logging - one line format for every Minty backend (minty_shared.logctx):
#   <UTC>Z LEVEL [trace=…] [user=…|entity=…|step=…] message
# ---------------------------------------------------------------------------
LOG_DIR = BASE_DIR / "logs"

LOGGING = logging_config(
    {"minty-onboarding": "core.log", "minty-onboarding.http": "api.log"},
    log_dir=LOG_DIR,
    no_propagate=["minty-onboarding.http"],
    level=os.environ.get("LOG_LEVEL", "INFO"),
)
