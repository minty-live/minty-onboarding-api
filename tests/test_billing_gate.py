"""The wizard's card steps: only the company's subscriber reaches Stripe.

Known gap (2026-12-08): an invited shop manager was walked through the card step of a company
still onboarding - the SetupIntent and the confirm went through (a card stored at Stripe, a
billing account opened with her as payer) and only ``/billing/authorize`` refused her. The card
steps now name the company, and this service refuses anyone but its subscriber BEFORE the call
goes on to minty-subscription-api (which owns Stripe).
"""

import uuid

import pytest
from django.http import JsonResponse
from minty_db.models import User, UserEntity

from core import subscription_client
from tests.conftest import make_token

SETUP = "/api/onboarding/billing/payment-methods/setup-intent"
CONFIRM = "/api/onboarding/billing/payment-methods/confirm"


@pytest.fixture
def forwarded(monkeypatch):
    """What reached minty-subscription-api: ``[(path, json)]``."""
    calls = []

    def fake(request, path, *, method="POST", json=None, params=None):
        calls.append((path, json))
        return JsonResponse({"ok": True})

    monkeypatch.setattr(subscription_client, "proxy", fake)
    return calls


def post(client, user_id, path, body):
    return client.post(path, body, content_type="application/json",
                       HTTP_AUTHORIZATION=f"Bearer {make_token(user_id)}")


def invitee(entity, role="shop_manager"):
    person = User.objects.create(id=str(uuid.uuid4()), email="inv@example.com", username="inv@example.com",
                                 password="x", system_role="normal", approved=True)
    UserEntity.objects.create(user_id=person.id, entity_id=entity.id, role=role, approved=True)
    return person


@pytest.mark.django_db
def test_the_subscriber_reaches_stripe_without_the_company_in_the_body(client, user, entity, forwarded):
    assert post(client, user.id, SETUP, {"entity_id": str(entity.id)}).status_code == 200
    assert post(client, user.id, CONFIRM, {"entity_id": str(entity.id), "setup_intent": "seti_1",
                                           "make_default": True}).status_code == 200
    assert forwarded == [(SETUP, {}), (CONFIRM, {"setup_intent": "seti_1", "make_default": True})]


@pytest.mark.django_db
@pytest.mark.parametrize("path", [SETUP, CONFIRM])
def test_an_invited_member_never_reaches_stripe(client, entity, forwarded, path):
    person = invitee(entity)
    resp = post(client, person.id, path, {"entity_id": str(entity.id), "setup_intent": "seti_1"})
    assert resp.status_code == 403 and resp.json()["code"] == "setup_owner_only"
    assert forwarded == []


@pytest.mark.django_db
@pytest.mark.parametrize("path", [SETUP, CONFIRM])
def test_a_live_companys_non_subscriber_never_reaches_stripe_either(client, entity, forwarded, path):
    from minty_db.models import Entity

    Entity.objects.filter(id=entity.id).update(status="connected", business_type="other")
    person = invitee(entity, role="admin")
    resp = post(client, person.id, path, {"entity_id": str(entity.id)})
    assert (resp.status_code, resp.json()) == (403, {"error": "Only this entity's subscriber can confirm its billing."})
    assert forwarded == []


@pytest.mark.django_db
@pytest.mark.parametrize("path", [SETUP, CONFIRM])
def test_no_company_or_a_stranger_is_refused_first(client, entity, other_user, forwarded, path):
    assert post(client, other_user.id, path, {}).status_code == 400
    assert post(client, other_user.id, path, {"entity_id": str(entity.id)}).status_code == 403
    assert forwarded == []


@pytest.mark.django_db
def test_removing_the_card_goes_on_with_the_company_named(client, user, entity, forwarded):
    """Step 2's Remove on the card (2026-12-21) acts on ONE company, so - unlike the card-shelf steps -
    the company stays in the body: minty-subscription-api checks membership and the subscriber
    rule itself, as for ``/billing/authorize``."""
    WITHDRAW = "/api/onboarding/billing/withdraw"
    assert post(client, user.id, WITHDRAW, {"entity_id": str(entity.id)}).status_code == 200
    assert forwarded == [(WITHDRAW, {"entity_id": str(entity.id)})]
