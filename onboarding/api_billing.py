"""Group G -- money, finalize, and the one Xero call that revokes a connection.

WHO OWNS WHAT:

  * ``payment-method`` and ``billing/*`` create Stripe customers, SetupIntents and payment
    methods, and record billing consent. Cards are captured in-app with Stripe Elements and
    always land on a billing account. The one writer of Stripe and the subscription tables is
    minty-subscription-api, so these are proxied there (``core/subscription_client.py``).
  * ``finalize`` is implemented HERE: it flips the company live (this service's own write on
    ``entities``, as ``/create`` is) and then asks the subscription API to start the card-free
    trials. A failed trial start FAILS finalize -- a company must never end up live with the
    trial it was promised silently missing -- and the All Set screen offers Try again. Both
    halves are idempotent, so the retry is safe.
  * ``xero/disconnect`` calls Xero's DELETE /connections and clears the local token state;
    Flask owns the Xero token, so it is proxied there (``core/minty_client.py``).

WHY PROXY RATHER THAN LET THE WIZARD CALL THOSE SERVICES DIRECTLY

So the frontend ends up with ONE base URL. ``lib/apiRoutes.ts`` maps paths to services, and a
path that has to bypass it is a path someone has to remember.

Each proxy forwards the caller's own bearer token, so the receiving service applies exactly the
membership and consent checks it would have applied to a direct call. This service adds no
privilege of its own -- there is no service credential here to scope wrongly.
"""

import logging

from minty_db.enums import EntityStatus
from minty_db.models import EntityFunctionMap, EntityPettycashSettings
from ninja import Body, Router, Status

from core import minty_client, subscription_client
from core.exceptions import AccessDeniedError, UpstreamError
from core.permissions import entity_for_member, require_entity_id
from onboarding.services import accounting, sales_methods
from onboarding.services import state as state_service

logger = logging.getLogger("minty-onboarding")

billing_router = Router()

#: The contacts step 7 asks for (the cash-sale one only with cash sales).
PETTY_CASH_CONTACTS = ("director_contact_id", "cash_sale_contact_id", "discrepancy_contact_id")


def _get(request, path: str, entity_id: str):
    entity_id = require_entity_id(entity_id)
    return subscription_client.proxy(request, path, method="GET", params={"entity_id": entity_id})


# --- Legacy per-entity payment method -------------------------------------------------
@billing_router.get("/payment-method")
def get_payment_method(request, entity_id: str = ""):
    """``{has_payment_method, has_billing_consent}`` for the entity."""
    return _get(request, "/api/onboarding/payment-method", entity_id)


# --- The payer's card shelf -----------------------------------------------------------
#
# The subscription API serves these under /api/onboarding/* beside the payer portal's
# /api/me/billing/payment-methods*, sharing service code underneath.
@billing_router.get("/billing/payment-methods")
def get_billing_payment_methods(request):
    return subscription_client.proxy(
        request, "/api/onboarding/billing/payment-methods", method="GET"
    )


def _subscriber_only(request, payload: dict) -> dict:
    """The wizard's card steps name the company (``entity_id``) and only its subscriber may take
    them - checked HERE, before any Stripe call (known gap 2026-12-08: an invited member reached
    the card step, had a card stored and a billing account opened, and only ``/billing/authorize``
    refused them). The rest of the body goes on to the subscription API unchanged; it acts on the
    person's own card shelf and takes no company."""
    payload = dict(payload or {})
    entity = entity_for_member(request.auth_user_id, payload.pop("entity_id", None))
    if str(entity.subscriber_user_id or "") != str(request.auth_user_id):
        raise AccessDeniedError("Only this entity's subscriber can confirm its billing.")
    return payload


@billing_router.post("/billing/payment-methods/setup-intent")
def post_setup_intent(request, payload: dict = Body(default={})):
    """Body ``{entity_id}``. Returns a Stripe SetupIntent AND the publishable key.

    The key comes from the subscription API rather than from a wizard build-time env var on
    purpose: one service owns the Stripe account, so the browser cannot end up talking to a
    different account than the backend does.
    """
    return subscription_client.proxy(
        request, "/api/onboarding/billing/payment-methods/setup-intent",
        json=_subscriber_only(request, payload),
    )


@billing_router.post("/billing/payment-methods/confirm")
def post_confirm_payment_method(request, payload: dict = Body(default={})):
    """Body ``{entity_id, setup_intent, ...}``. Adopts a confirmed card: creates the Stripe
    customer and opens the billing account."""
    return subscription_client.proxy(
        request, "/api/onboarding/billing/payment-methods/confirm",
        json=_subscriber_only(request, payload),
    )


@billing_router.post("/billing/payment-methods/default")
def post_default_payment_method(request, payload: dict = Body(default={})):
    """Kept for completeness; the wizard deliberately no longer calls it."""
    return subscription_client.proxy(
        request, "/api/onboarding/billing/payment-methods/default", json=payload
    )


@billing_router.get("/billing/accounts")
def get_billing_accounts(request):
    return subscription_client.proxy(request, "/api/onboarding/billing/accounts", method="GET")


@billing_router.post("/billing/accounts")
def post_billing_accounts(request, payload: dict = Body(default={})):
    return subscription_client.proxy(request, "/api/onboarding/billing/accounts", json=payload)


@billing_router.post("/billing/authorize")
def post_billing_authorize(request, payload: dict = Body(default={})):
    """Records per-entity billing consent -- who agreed that this card pays for this company."""
    return subscription_client.proxy(request, "/api/onboarding/billing/authorize", json=payload)


@billing_router.post("/billing/withdraw")
def post_billing_withdraw(request, payload: dict = Body(default={})):
    """Step 2's Remove on the card (2026-12-21): takes this company off the payer's card, undoing
    ``/billing/authorize`` -- the trials lapse at their end. The card and its account stay."""
    return subscription_client.proxy(request, "/api/onboarding/billing/withdraw", json=payload)


# --- Finishing, and disconnecting -----------------------------------------------------
def setup_gaps(entity) -> list[dict]:
    """What the company's chosen modules still need before it can go live, as
    ``[{"step": <wizard step>, "message": ...}]`` - empty when nothing is missing.

    Petty Cash needs Xero plus daily closing's accounts as step 4 lists them and the contacts
    publishing posts with (none for cash sales when the company banks them all);
    Payment Request needs Xero plus at least one ticked bill account code, and a default code
    (if one is set) that is ticked. Read from ``entity_setup_summary`` (a Postgres view) and,
    for the default code, ``entity_bill_account_xero``; only when a module is on - a company
    with none has nothing to check.

    Every company needs its business type, modules or not (the user, 2026-12-21; the database's
    ck_entities_business_type_live refuses a live company without one).
    """
    if entity.business_type is None:
        return [{"step": 4, "message": accounting.NO_BUSINESS_TYPE}]
    if not EntityFunctionMap.objects.filter(entity_id=entity.id, is_enabled=True).exists():
        return []
    setup = state_service.setup_summary(entity.id)
    if setup is None:
        return []
    pettycash, bills = setup.pettycash_module_enabled, setup.bill_module_enabled
    gaps = []
    if accounting.minty_on_its_own(entity):
        # Xero optional (2026-11-10): no Xero, no Xero-only contacts, and a missing daily-closing
        # account only warns (Petty Cash asks again before the first closing). The business
        # answers come first; bill codes are the company's own expense accounts.
        if entity.uses_sales_cash is None:
            gaps.append({"step": 4, "message": "Answer the questions about your business."})
            return gaps
    elif (pettycash or bills) and not setup.xero_org_linked:
        gaps.append({"step": 4, "message": "Connect Xero."})
        return gaps  # nothing below can be mapped without it
    if pettycash and not accounting.minty_on_its_own(entity):
        # Daily closing's accounts as step 4 (X4) lists them, and the contacts step 7 asks for: a
        # company banking all its sales has no cash-sale account or contact (2026-11-11). The
        # discrepancy bank isn't counted - choosing petty cash fills it.
        settings = EntityPettycashSettings.objects.filter(entity_id=entity.id).first()
        roles = accounting._slot_roles(entity)
        accounts = sum(
            1 for r in roles if settings and getattr(settings, accounting.SLOTS[r][0]) is not None
        )
        if accounts < len(roles):
            gaps.append(
                {
                    # Petty Cash Settings' Account Code (step 6) chooses them on the Xero path again
                    # (owner, 2026-11-11: Accounting Setup has no daily-closing screen).
                    "step": 6,
                    "message": f"Choose the accounts daily closing needs ({accounts} of {len(roles)} set).",
                }
            )
        contacts = [c for c in PETTY_CASH_CONTACTS if c != "cash_sale_contact_id" or "cash_sale" in roles]
        chosen = sum(1 for c in contacts if settings and getattr(settings, c) is not None)
        if chosen < len(contacts):
            gaps.append(
                {
                    "step": 7,
                    "message": f"Choose the petty cash contacts ({chosen} of {len(contacts)} set).",
                }
            )
    if pettycash:
        # each ticked Electronic / Delivery account needs a method (the user, 2026-12-11, as Petty
        # Cash Settings); step 5's Save & Exit may leave one empty, finishing may not
        gaps += [{"step": 5, "message": message} for message in sales_methods.missing_methods(entity.id)]
    if bills and setup.bill_accounts_set < 1:
        gaps.append({"step": 8, "message": "Tick at least one payment request account code."})
    return gaps


@billing_router.post("/finalize", response={200: dict, 409: dict})
def post_finalize(request, payload: dict = Body(default={})):
    """Body ``{entity_id}`` -> ``{"status": "success", "trial_end": iso8601 | null}``.

    Called on ARRIVAL at the All Set step. Two halves, both idempotent:

    1. A company still ``onboarding`` goes live: ``connected`` when a Xero org is linked,
       else ``disconnected`` (``entity_status`` has no ``active``). Already live -> untouched.
    2. ``POST /api/onboarding/trials/start`` on the subscription API starts the card-free
       trials for the modules the wizard enabled and reads ``trial_end`` back from the rows.
       Called on every finalize, not only the first: a retry after a failed start must reach
       it, and modules that already hold a trial are skipped there.

    A failed trial start FAILS finalize with the subscription API's own status and sentence.
    The company stays live (half 1 is not undone) and Try again redoes half 2.

    Before either half: a company whose chosen modules are not set up (``setup_gaps``) is
    refused with 409 ``{"error", "missing": [{"step", "message"}]}`` and stays ``onboarding``
    - going live half set up only moves the failure to its first publish.
    """
    entity = entity_for_member(request.auth_user_id, (payload or {}).get("entity_id"))

    gaps = setup_gaps(entity)
    if gaps:
        logger.info("onboarding: finalize of entity %s refused: %s", entity.id, gaps)
        return Status(
            409,
            {
                "error": "Finish setting up first: " + " ".join(g["message"] for g in gaps),
                "missing": gaps,
            },
        )

    if entity.status == EntityStatus.ONBOARDING:
        # A Minty company whose accounts are still being matched has an org but isn't connected:
        # only matching's Finish connects it (Settings Phase 2, 2026-11-11).
        xero_live = bool(entity.xero_org_id) and entity.setup_mode != "minty"
        entity.status = EntityStatus.CONNECTED if xero_live else EntityStatus.DISCONNECTED
        entity.save(update_fields=["status"])
        logger.info("onboarding: entity %s finalized (%s)", entity.id, entity.status)

    answer, status = subscription_client.forward(
        request, "/api/onboarding/trials/start", json={"entity_id": str(entity.id)}
    )
    if status != 200:
        message = answer.get("error") if isinstance(answer, dict) else None
        logger.error(
            "onboarding: finalize of entity %s failed to start trials (%s)", entity.id, status
        )
        raise UpstreamError(message or minty_client.UNREACHABLE, status=status)

    return {"status": "success", "trial_end": answer.get("trial_end")}


@billing_router.post("/xero/disconnect")
def post_xero_disconnect(request, payload: dict = Body(default={})):
    """Revokes the Xero connection at Xero and clears the local token state."""
    return minty_client.proxy(request, "/api/onboarding/xero/disconnect", json=payload)


@billing_router.post("/xero/release")
def post_xero_release(request, payload: dict = Body(default={})):
    """Frees the Xero organisation held by ANOTHER company, so this one can connect it.

    The wizard's half of the move offered when a connect is refused ("one organisation, one
    company"). ``entity_id`` in the body is the company being FREED, never the one being
    onboarded; Flask authorizes it on that company and leaves it ``disconnected``. Proxied for
    the same reason as ``xero/disconnect``: Flask owns the Xero token.
    """
    return minty_client.proxy(request, "/api/onboarding/xero/release", json=payload)
