"""The business type comes first and is required (the user, 2026-12-21; minty-db v0.37).

Step 4 asks it before 4.1 (Use Minty on its own / Connect with Xero), on both paths; "None of these"
is stored as 'other'; choosing Minty then adds the type's accounts; the wizard does not pass step 4
and finalize refuses while it is missing (the database refuses a live company without one).
"""

import json

import pytest
import requests
from minty_db.models import AccountInfo, AccountTemplate, Entity

from onboarding.services import accounting
from tests.test_minty_client import FakeResponse, Recorder

pytestmark = pytest.mark.django_db

BASE = "/api/onboarding/accounting"


def post(client, auth, path, payload):
    return client.post(BASE + path, payload, content_type="application/json", **auth)


def _business(client, auth, entity, business="fnb", cash=True):
    return post(client, auth, "/business", {"entity_id": str(entity.id), "business_type": business,
                                            "uses_sales_cash": cash})


def _mode(client, auth, entity, mode):
    return post(client, auth, "/mode", {"entity_id": str(entity.id), "mode": mode})


@pytest.fixture
def templates(db, countries):
    rows = [
        (None, None, "1011", "Petty Cash", "bank", "petty_cash"),
        (None, None, "1021", "Bank Account", "bank", "bank"),
        (None, None, "2101", "Amount Due to Director", "current_liability", "director"),
        ("fnb", True, "4100", "Food sales", "sales", None),
        ("general", True, "4200", "General sales", "sales", None),
    ]
    for bt, cash, code, name, typ, role in rows:
        AccountTemplate.objects.create(business_type=bt, uses_sales_cash=cash, code=code, name=name, type=typ,
                                       pettycash_role=role, ticked_by_default=True)


@pytest.mark.parametrize("mode", ["minty", "xero"])
def test_neither_way_of_working_is_chosen_before_the_business_type(client, auth, entity, mode):
    resp = _mode(client, auth, entity, mode)
    assert resp.status_code == 409
    assert resp.json() == {"error": "Choose what best describes your business first."}
    entity.refresh_from_db()
    assert entity.setup_mode is None


@pytest.mark.parametrize("business", [None, "", "restaurant"])
def test_the_business_type_is_required(client, auth, entity, business):
    resp = _business(client, auth, entity, business=business)
    assert resp.status_code == 400
    assert resp.json()["fields"] == {"business_type": "Choose what best describes your business."}
    entity.refresh_from_db()
    assert entity.business_type is None


def test_none_of_these_is_stored_as_other_and_answers_the_question(client, auth, entity):
    resp = _business(client, auth, entity, business="other")
    assert resp.status_code == 200, resp.content
    assert resp.json()["business_type"] == "other" and resp.json()["business_answered"] is True
    entity.refresh_from_db()
    assert entity.business_type == "other"


def test_the_question_is_unanswered_until_the_type_is_saved(client, auth, entity):
    Entity.objects.filter(id=entity.id).update(uses_sales_cash=True)
    body = client.get(BASE, {"entity_id": str(entity.id)}, **auth).json()
    assert body["business_answered"] is False


def test_the_type_first_adds_nothing_and_minty_then_adds_its_accounts(client, auth, entity, templates):
    assert _business(client, auth, entity, business="fnb").status_code == 200
    assert not AccountInfo.objects.filter(entity_id=entity.id).exists(), "no way of working yet: nothing added"
    assert _mode(client, auth, entity, "minty").status_code == 200
    rows = AccountInfo.objects.filter(entity_id=entity.id)
    assert sorted(rows.filter(is_system=True).values_list("code", flat=True)) == ["1011", "1021", "2101"]
    assert list(rows.filter(is_system=False).values_list("name", flat=True)) == ["Food sales"]


def test_the_xero_path_keeps_the_type_and_adds_no_account(client, auth, entity, templates):
    assert _business(client, auth, entity, business="retail").status_code == 200
    assert _mode(client, auth, entity, "xero").status_code == 200
    entity.refresh_from_db()
    assert entity.business_type == "retail" and entity.setup_mode == "xero"
    assert not AccountInfo.objects.filter(entity_id=entity.id).exists()


def test_other_takes_the_general_set_as_none_of_these_did(client, auth, entity, templates):
    _business(client, auth, entity, business="other")
    _mode(client, auth, entity, "minty")
    entity.refresh_from_db()
    assert accounting.template_set(entity) == "general"
    assert list(AccountInfo.objects.filter(entity_id=entity.id, is_system=False)
                .values_list("name", flat=True)) == ["General sales"]


@pytest.mark.parametrize("business, cash, expected", [
    ("other", True, (True, False, False)),   # "None of these": only Sales - Cash until chosen
    ("other", None, (True, True, True)),     # from before the questions (backfilled): both lists
    (None, True, (True, False, False)),      # "None of these" saved before v0.37, mid-onboarding
])
def test_other_ticks_as_none_of_these_did(entity, business, cash, expected):
    Entity.objects.filter(id=entity.id).update(business_type=business, uses_sales_cash=cash)
    entity.refresh_from_db()
    got = accounting.sales_ticks(entity)
    assert (got["sells_cash"], got["sells_electronic"], got["sells_delivery"]) == expected


def test_the_wizard_stays_on_accounting_until_the_type_is_saved(entity):
    """Even with Xero connected (a Xero org recorded before step 4 asked)."""
    from onboarding.services import state
    from onboarding.services.plans import MODULE_PETTY_CASH

    Entity.objects.filter(id=entity.id).update(xero_org_id="org-1", setup_mode="xero")
    entity.refresh_from_db()
    step = state.derive_current_step(entity, [MODULE_PETTY_CASH], {"connected": True}, False)
    assert step == state.step_defs.STEP_ACCOUNTING
    Entity.objects.filter(id=entity.id).update(business_type="fnb")
    entity.refresh_from_db()
    step = state.derive_current_step(entity, [MODULE_PETTY_CASH], {"connected": True}, False)
    assert step == state.step_defs.STEP_SALES


def test_finalize_refuses_a_company_without_a_type_even_with_no_module(client, auth, entity, monkeypatch):
    rec = Recorder(FakeResponse(200, {"trial_end": None}))
    monkeypatch.setattr(requests, "request", rec)
    resp = client.post("/api/onboarding/finalize", data=json.dumps({"entity_id": str(entity.id)}),
                       content_type="application/json", **auth)
    assert resp.status_code == 409
    assert resp.json()["missing"] == [{"step": 4, "message": "Choose what best describes your business."}]
    entity.refresh_from_db()
    assert entity.status == "onboarding" and rec.calls == []
