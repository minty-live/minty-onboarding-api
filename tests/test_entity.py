"""Group C -- creating and editing the company.

The first group that writes, so the tests are weighted toward what a write can get wrong:
the resolvers that feed FK columns, idempotency on resume, and the presence-vs-truthiness
rule on the update path.

WHAT THESE CANNOT PROVE: that the writes actually land on Postgres. SQLite builds its tables
from the models, so a mirror missing a NOT NULL column passes here and fails in production --
which is exactly what happened with ``entity_function_map``. The suite's Postgres run
(``MINTY_TEST_PG_URI``) covers that and is not optional.
"""

import os
import uuid

import pytest
from minty_db.models import (
    Entity,
    EntityCashSetting,
    EntityFunctionMap,
    EntitySaleSetting,
    SaleInfo,
    UserEntity,
)

from tests.conftest import make_token, requires_postgres

CREATE = "/api/onboarding/create"

#: A complete Step 1 needs a country and a currency (owner, 2026-10-19). Tests about something
#: else send these; they need the ``countries`` and ``currencies`` fixtures.
STEP1 = {"country_id": "HK", "currency_id": "HKD"}


def put_url(entity_id):
    return f"/api/onboarding/entity/{entity_id}"


def post_create(client, auth, **payload):
    return client.post(CREATE, payload, content_type="application/json", **auth)


def put_entity(client, auth, entity_id, **payload):
    return client.put(put_url(entity_id), payload, content_type="application/json", **auth)


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_create_returns_201_with_the_new_id(client, auth, countries, currencies, modules):
    resp = post_create(client, auth, entity_name="Acme Trading", **STEP1)
    assert resp.status_code == 201
    body = resp.json()
    assert body["name"] == "Acme Trading"
    assert Entity.objects.filter(id=body["entity_id"], status="onboarding").exists()


@pytest.mark.django_db
def test_a_new_company_has_no_saved_step(client, auth, countries, currencies, modules):
    """NULL = "never saved". The column's database default is 9, which says "finished": left
    to it, resume and the reminder email treat a company just created as done (Flask's
    create sets NULL for the same reason)."""
    body = post_create(client, auth, entity_name="Fresh Start", **STEP1).json()
    assert Entity.objects.get(id=body["entity_id"]).onboarding_saved_step is None


@pytest.mark.django_db
def test_create_makes_the_caller_an_admin_member(
    client, auth, countries, currencies, user, modules
):
    entity_id = post_create(client, auth, entity_name="Acme", **STEP1).json()["entity_id"]
    membership = UserEntity.objects.get(user_id=user.id, entity_id=entity_id)
    # admin, not super_admin -- ported from Flask's "the creator becomes the entity admin
    # by policy". admin already clears every gate the wizard applies.
    assert membership.role == "admin"
    assert membership.approved is True


@pytest.mark.django_db
def test_the_creator_is_the_companys_subscriber(client, auth, countries, currencies, user, modules):
    """Owner, 2026-11-13: whoever creates a company holds its subscription - only they may
    activate or change it (minty-db v0.9 entities.subscriber_user_id)."""
    entity_id = post_create(client, auth, entity_name="Acme", **STEP1).json()["entity_id"]
    assert str(Entity.objects.get(id=entity_id).subscriber_user_id) == str(user.id)


@pytest.mark.django_db
def test_a_resumed_company_with_no_subscriber_gets_its_creator(
    client, auth, countries, currencies, user, modules
):
    """A company started before the column existed is resumed with its creator filled in."""
    entity_id = post_create(client, auth, entity_name="Older Co", **STEP1).json()["entity_id"]
    Entity.objects.filter(id=entity_id).update(subscriber_user_id=None)

    again = post_create(client, auth, entity_name="Older Co", **STEP1).json()["entity_id"]

    assert again == entity_id
    assert str(Entity.objects.get(id=entity_id).subscriber_user_id) == str(user.id)


@pytest.mark.django_db
def test_create_requires_a_name(client, auth, countries, currencies, modules):
    resp = post_create(client, auth, entity_name="   ", **STEP1)
    assert resp.status_code == 400
    assert resp.json() == {"error": "Entity name is required."}


@pytest.mark.django_db
def test_create_refuses_a_name_over_100_and_creates_nothing(
    client, auth, countries, currencies, modules
):
    """The same NAME_MAX as the PUT: entities.name holds 100, and the wizard's live check is
    a convenience on a plain JSON endpoint."""
    resp = post_create(client, auth, entity_name="x" * 101, **STEP1)
    assert resp.status_code == 400
    assert resp.json() == {"error": "Entity name must be 100 characters or fewer."}
    assert not Entity.objects.filter(name="x" * 101).exists()


@pytest.mark.django_db
def test_create_takes_a_name_of_exactly_100(client, auth, countries, currencies, modules):
    """Measured after the trim, like the PUT."""
    resp = post_create(client, auth, entity_name=" " + "x" * 100 + " ", **STEP1)
    assert resp.status_code == 201
    assert resp.json()["name"] == "x" * 100


@pytest.mark.django_db
def test_create_accepts_the_legacy_name_key(client, auth, countries, currencies, modules):
    """``name`` is the older alias for ``entity_name``. Both still work."""
    resp = post_create(client, auth, name="Legacy Caller Co", **STEP1)
    assert resp.status_code == 201
    assert resp.json()["name"] == "Legacy Caller Co"


def _own(user, name, status="disconnected"):
    """A company called ``name`` that ``user`` already belongs to."""
    company = Entity.objects.create(id=str(uuid.uuid4()), name=name, status=status,
                                    business_type=None if status == "onboarding" else "other")
    UserEntity.objects.create(user_id=user.id, entity_id=company.id, role="admin", approved=True)
    return company


# Owner, 2026-11-16: company names need not be unique, not even for one person (as in Xero,
# where an organisation is its id and the name only a label). Replaces 2026-11-03's per-person rule.
@pytest.mark.django_db
def test_a_name_the_user_already_has_may_be_used_again(
    client, auth, user, countries, currencies, modules
):
    first = _own(user, "Taken Co")
    resp = post_create(client, auth, entity_name="Taken Co", **STEP1)
    assert resp.status_code == 201
    assert resp.json()["entity_id"] != str(first.id)
    assert Entity.objects.filter(name="Taken Co").count() == 2


@pytest.mark.django_db
def test_another_customer_s_company_name_may_be_used(
    client, auth, other_user, countries, currencies, modules
):
    _own(other_user, "Taken Co")
    resp = post_create(client, auth, entity_name="Taken Co", **STEP1)
    assert resp.status_code == 201
    assert Entity.objects.filter(name="Taken Co").count() == 2


@pytest.mark.django_db
def test_the_name_is_trimmed_before_it_is_saved(
    client, auth, user, countries, currencies, modules
):
    entity_id = post_create(client, auth, entity_name="  Trimmed Co  ", **STEP1).json()["entity_id"]
    assert Entity.objects.get(id=entity_id).name == "Trimmed Co"


# ---------------------------------------------------------------------------
# Idempotency -- the resume path
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_resubmitting_step_one_reuses_the_in_progress_entity(
    client, auth, countries, currencies, user, modules
):
    """LOAD-BEARING, not a nicety.

    A cold resume has no localStorage, so a stale or racing wizard re-POSTs Step 1 for a
    company this user already created and abandoned. A second row would give them two
    half-finished companies with the same name and no way to tell which one the wizard is
    bound to.
    """
    first = post_create(client, auth, entity_name="Resumed Co", **STEP1).json()["entity_id"]
    second = post_create(client, auth, entity_name="Resumed Co", **STEP1)
    assert second.status_code == 201
    assert second.json()["entity_id"] == first
    assert Entity.objects.filter(name="Resumed Co").count() == 1


@pytest.mark.django_db
def test_reuse_does_not_duplicate_the_seeded_rows(client, auth, countries, currencies, modules):
    entity_id = post_create(client, auth, entity_name="Once Co", **STEP1).json()["entity_id"]
    maps = EntityFunctionMap.objects.filter(entity_id=entity_id).count()
    methods = EntitySaleSetting.objects.filter(entity_id=entity_id).count()

    post_create(client, auth, entity_name="Once Co", **STEP1)

    assert EntityFunctionMap.objects.filter(entity_id=entity_id).count() == maps
    assert EntitySaleSetting.objects.filter(entity_id=entity_id).count() == methods


@pytest.mark.django_db
def test_idempotency_does_not_match_a_finalized_company(
    client, auth, countries, currencies, user, modules
):
    """DELIBERATELY NARROW: the key is (member, name, status='onboarding').

    If it matched a finalized company, re-submitting Step 1 would silently rebind the wizard
    to a live company and start editing it. The answer is a new company of the same name.
    """
    live = Entity.objects.create(id=str(uuid.uuid4()), name="Live Co", status="disconnected", business_type="other")
    UserEntity.objects.create(user_id=user.id, entity_id=live.id, role="admin")
    resp = post_create(client, auth, entity_name="Live Co", **STEP1)
    assert resp.status_code == 201
    assert resp.json()["entity_id"] != str(live.id)


@pytest.mark.django_db
def test_idempotency_is_scoped_to_the_caller(
    client, auth, countries, currencies, other_user, modules
):
    """Another user's abandoned company is never adopted: the caller gets a company of their own
    (since 2026-11-03 the same name is no conflict - names are unique per person)."""
    theirs = Entity.objects.create(id=str(uuid.uuid4()), name="Theirs Co", status="onboarding")
    UserEntity.objects.create(user_id=other_user.id, entity_id=theirs.id, role="admin")
    resp = post_create(client, auth, entity_name="Theirs Co", **STEP1)
    assert resp.status_code == 201
    assert resp.json()["entity_id"] != str(theirs.id)
    assert not UserEntity.objects.filter(entity_id=theirs.id).exclude(user_id=other_user.id).exists()


@pytest.mark.django_db
def test_reuse_keeps_contact_details_the_wizard_did_not_resend(
    client, auth, currencies, modules, countries
):
    """A resumed wizard that omits the phone must not blank a stored one.

    The user typed it on a previous visit; an omitted key is not an instruction to delete.
    """
    entity_id = post_create(
        client, auth, entity_name="Keep Co", **STEP1, contact_phone="+85291234567"
    ).json()["entity_id"]
    post_create(client, auth, entity_name="Keep Co", **STEP1)
    assert Entity.objects.get(id=entity_id).contact_phone == "+85291234567"


# ---------------------------------------------------------------------------
# The module seed and its guard
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_creation_seeds_every_module_disabled(client, auth, countries, currencies, modules):
    """Creation GRANTS NOTHING.

    Flask's create.py comment says "Petty Cash enabled, Bill disabled". That comment is
    stale -- DEFAULT_MODULE_STATE is both False, and the note above it records the cost of
    the old behaviour: "every entity ever created kept Petty Cash for free while its card
    still offered Start free trial".
    """
    entity_id = post_create(client, auth, entity_name="Seeded Co", **STEP1).json()["entity_id"]
    rows = EntityFunctionMap.objects.filter(entity_id=entity_id)
    assert rows.count() == 2
    assert all(row.is_enabled is False for row in rows)


@pytest.mark.django_db
def test_the_seed_writes_the_audit_columns(client, auth, countries, currencies, user, modules):
    """The stamps are set, and ``created_by`` is the person who created the company
    (a uuid FK to ``user``, schema section 4) - never a label like 'entity_create'."""
    entity_id = post_create(client, auth, entity_name="Audited Co", **STEP1).json()["entity_id"]
    for row in EntityFunctionMap.objects.filter(entity_id=entity_id):
        assert row.created_at is not None
        assert row.updated_at is not None
        assert str(row.created_by) == str(user.id)


@pytest.mark.django_db
def test_the_guard_refuses_to_enable_a_module(db, entity):
    """THE NARROWED RULE, ENFORCED IN CODE.

    This service may write entity_function_map only with is_enabled=False. Enabling is a
    subscription write. The guard raises rather than coercing, so a future caller that tries
    fails loudly here instead of quietly granting a paid module for free.
    """
    from onboarding.services.entity_create import _seed_module_defaults

    with pytest.raises(AssertionError, match="may not enable a module"):
        _seed_module_defaults(entity.id, {"PETTY_CASH": True})


@pytest.mark.django_db
def test_a_missing_module_catalog_does_not_block_creation(client, auth, countries, currencies):
    """No EntityFunction rows at all -- the seed migration has not run.

    Logged and tolerated rather than fatal: a company with no module rows is recoverable
    (the resolver denies every module, which is the safe answer), while refusing to create
    the company is not.
    """
    resp = post_create(client, auth, entity_name="No Catalog Co", **STEP1)
    assert resp.status_code == 201


# ---------------------------------------------------------------------------
# Default sales methods
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_a_new_company_is_linked_to_cash_only(client, auth, countries, currencies, modules):
    """Cash, type 'other' keyed cash_sales (the closing-balance figure is found by that key),
    and NO electronic or delivery method: those start empty on the wizard step until the
    user presses Auto Fill, so a seeded one would come back through /state as a fake choice."""
    entity_id = post_create(client, auth, entity_name="Fresh Co", **STEP1).json()["entity_id"]
    links = list(EntitySaleSetting.objects.filter(entity_id=entity_id).select_related("sale"))
    assert len(links) == 1
    cash = links[0]
    assert (
        cash.sale.type == "other"
        and cash.sale.sale_name == "Cash"
        and cash.sale.value_name == "cash_sales"
    )
    assert cash.is_active


@requires_postgres  # reads /state (a Postgres view)
@pytest.mark.django_db
def test_a_new_company_shows_no_sales_methods_in_state(
    client, auth, countries, currencies, modules
):
    """The wizard's electronic and delivery lists come from /state; both start empty."""
    entity_id = post_create(client, auth, entity_name="Empty Co", **STEP1).json()["entity_id"]
    resp = client.get(f"/api/onboarding/state?entity_id={entity_id}", **auth)
    assert resp.status_code == 200
    assert resp.json()["sales_methods"] == {"electronic": [], "delivery": [], "groups": "electronic_delivery",
                                             "sells_electronic": True, "sells_delivery": True}


@pytest.mark.django_db
def test_defaults_already_in_the_catalogue_are_linked_not_duplicated(
    client, auth, countries, currencies, modules
):
    """A catalogue that already has Cash (any spelling) gets no second Cash row."""
    cash = SaleInfo.objects.create(
        id=uuid.uuid4(),
        sale_name="CASH",
        type="other",
        value_name="cash_sales",
        enabled=True,
    )
    entity_id = post_create(client, auth, entity_name="Catalog Co", **STEP1).json()["entity_id"]
    assert SaleInfo.objects.filter(value_name="cash_sales").count() == 1
    assert EntitySaleSetting.objects.filter(entity_id=entity_id, sale=cash).exists()


@pytest.mark.django_db
def test_another_companys_custom_method_is_not_a_default(
    client, auth, countries, currencies, modules, entity
):
    """The catalogue is global, but a new company starts with the DEFAULT set only."""
    SaleInfo.objects.create(
        id=uuid.uuid4(), sale_name="Someone's Method", type="electronic", enabled=True
    )
    new_id = post_create(client, auth, entity_name="Other Co", **STEP1).json()["entity_id"]
    names = {
        s.sale.sale_name
        for s in EntitySaleSetting.objects.filter(entity_id=new_id).select_related("sale")
    }
    assert "Someone's Method" not in names
    assert names == {"Cash"}


# ---------------------------------------------------------------------------
# Resolvers
# ---------------------------------------------------------------------------
@pytest.mark.django_db
@pytest.mark.parametrize("value", ["HK", "hk", "HKG", "Hong Kong"])
def test_country_resolves_from_code_alpha3_or_name(
    client, auth, countries, currencies, modules, value
):
    entity_id = post_create(
        client, auth, entity_name=f"Co {value}", country_id=value, currency_id="HKD"
    ).json()["entity_id"]
    assert Entity.objects.get(id=entity_id).country_code == "HK"


UNAVAILABLE = "Minty isn't available in that country yet."


@pytest.mark.django_db
def test_a_country_minty_is_not_offered_in_is_refused_on_create(client, auth, countries, currencies, modules):
    """The user, 2026-12-09: not where GDPR or a GDPR-like law applies (country_info.is_active)."""
    resp = post_create(client, auth, entity_name="Euro Co", country_id="GB", currency_id="HKD")
    assert (resp.status_code, resp.json()) == (400, {"error": UNAVAILABLE})
    assert not Entity.objects.filter(name="Euro Co").exists()


@pytest.mark.django_db
def test_a_country_minty_is_not_offered_in_is_refused_on_update(client, auth, entity, countries, modules):
    resp = put_entity(client, auth, entity.id, country_id="GB")
    assert (resp.status_code, resp.json()) == (400, {"error": UNAVAILABLE})
    entity.refresh_from_db()
    assert entity.country_code == "HK"


@pytest.mark.django_db
def test_an_entity_already_in_such_a_country_may_resend_it(client, auth, entity, countries, modules):
    entity.country_code = "GB"
    entity.save(update_fields=["country_code"])
    assert put_entity(client, auth, entity.id, country_id="GB", contact_phone="").status_code == 200


@pytest.mark.django_db
def test_an_unresolvable_country_is_a_400_not_a_null(client, auth, countries, modules):
    """Flask's note: skipping the assignment left country_code NULL while the currency
    still saved, so the two silently diverged and the 200 gave the wizard no way to
    notice."""
    resp = post_create(client, auth, entity_name="Bad Country Co", country_id="Atlantis")
    assert resp.status_code == 400
    assert resp.json() == {"error": "Unknown country: Atlantis"}
    assert not Entity.objects.filter(name="Bad Country Co").exists()


@pytest.mark.django_db
def test_an_ambiguous_country_prefix_resolves_to_nothing(client, auth, countries, modules):
    """The unique-prefix fallback must not guess between two countries."""
    from minty_db.models import CountryInfo

    CountryInfo.objects.create(
        country_code="AL", alpha3_code="ALB", country_name_en="Albania", is_active=True
    )
    # "A" now prefixes Australia, Afghanistan and Albania.
    resp = post_create(client, auth, entity_name="Ambiguous Co", country_id="A")
    assert resp.status_code == 400


@pytest.mark.django_db
def test_a_like_wildcard_does_not_match_an_arbitrary_country(client, auth, countries, modules):
    """``%`` must resolve to nothing.

    Flask escapes LIKE metacharacters by hand before its ``ilike`` calls. Django's
    ``istartswith`` escapes them itself, so the protection moved into the ORM rather than
    being dropped -- this test is what says so.
    """
    assert post_create(client, auth, entity_name="Wild Co", country_id="%").status_code == 400


@pytest.mark.django_db
def test_currency_resolves_from_uuid_or_iso_code(client, auth, countries, currencies, modules):
    for i, value in enumerate([str(currencies["HKD"].id), "HKD", "hkd"]):
        entity_id = post_create(
            client, auth, entity_name=f"Cur Co {i}", country_id="HK", currency_id=value
        ).json()["entity_id"]
        assert str(Entity.objects.get(id=entity_id).currency_id) == str(currencies["HKD"].id)


@pytest.mark.django_db
def test_a_malformed_uuid_is_a_400_and_not_a_crash(client, auth, currencies, modules):
    """On Postgres, comparing a uuid column to a bad literal aborts the transaction.

    So the resolver only queries the PK once the value is known to be a uuid. Without that
    guard a typo in this one field would take down the whole write.
    """
    resp = post_create(client, auth, entity_name="Bad Cur Co", currency_id="not-a-uuid")
    assert resp.status_code == 400
    assert resp.json() == {"error": "Unknown currency: not-a-uuid"}


@pytest.mark.django_db
@pytest.mark.parametrize(
    "phone,expected",
    [
        ("+85291234567", "+85291234567"),
        ("+852 9123-4567", "+85291234567"),  # the punctuation people type is dropped
        ("+61 (02) 9876 5432", "+61298765432"),  # the domestic trunk 0 is not part of E.164
        ("+61 4123", "+614123"),  # no fixed length for +61: E.164's floor of 4 digits
        ("", None),
    ],
)
def test_phone_is_stored_as_e164(client, auth, currencies, modules, countries, phone, expected):
    entity_id = post_create(
        client, auth, entity_name=f"Phone Co {phone or 'blank'}", **STEP1, contact_phone=phone
    ).json()["entity_id"]
    assert Entity.objects.get(id=entity_id).contact_phone == expected


@pytest.mark.django_db
def test_one_phone_serves_many_entities(client, auth, currencies, modules, countries):
    """A phone number is not unique: the same person's number on a second entity is fine."""
    first = post_create(client, auth, entity_name="First Co", **STEP1, contact_phone="+85291234567")
    second = post_create(client, auth, entity_name="Second Co", **STEP1, contact_phone="+852 9123 4567")
    assert (first.status_code, second.status_code) == (201, 201)
    ids = {first.json()["entity_id"], second.json()["entity_id"]}
    assert len(ids) == 2
    assert {e.contact_phone for e in Entity.objects.filter(id__in=ids)} == {"+85291234567"}


@pytest.mark.django_db
@pytest.mark.parametrize(
    "phone",
    [
        "91234567",  # no dial code: the old digits-only shape is no longer accepted
        "+852 9123 456",  # Hong Kong numbers are exactly 8 digits
        "+852 9123 45678",
        "+61 412",  # under E.164's 4-digit floor
        "+61 4123 4567 8901 23",  # 16 digits in all, over E.164's 15
        "+93 7012 3456",  # Afghanistan has no phone_code in the registry
        "+852 9123 4567 ext 2",  # letters
    ],
)
def test_phone_is_checked_server_side(client, auth, currencies, modules, countries, phone):
    """The wizard's check is a convenience, not a control -- this is plain JSON."""
    resp = post_create(client, auth, entity_name="Len Co", **STEP1, contact_phone=phone)
    assert resp.status_code == 400
    assert resp.json() == {"error": "Please check the phone number and its country code."}


@pytest.mark.django_db
@pytest.mark.parametrize(
    "email", ["no-at-sign", "@nolocal.com", "nodomain@", "a b@c.com", "a@b@c.com", "nodot@domain"]
)
def test_business_email_rejects_the_obviously_broken(
    client, auth, countries, currencies, modules, email
):
    resp = post_create(client, auth, entity_name="Email Co", **STEP1, business_email=email)
    assert resp.status_code == 400
    assert resp.json() == {"error": "Please enter a valid business email."}


@pytest.mark.django_db
@pytest.mark.parametrize("email", ["김철수@walk.test", "hello@회사.한국", "café@walk.test"])
def test_business_email_is_english_only(client, auth, countries, currencies, modules, email):
    """Printable ASCII only (2026-10-01), refused in the wizard's own words -- and before the
    company is created, like every contact-detail refusal."""
    resp = post_create(client, auth, entity_name="Korean Email Co", **STEP1, business_email=email)
    assert resp.status_code == 400
    assert resp.json() == {"error": "Email can only contain English letters, numbers and symbols."}
    assert not Entity.objects.filter(name="Korean Email Co").exists()


@pytest.mark.django_db
def test_update_holds_the_business_email_to_the_same_rule(client, auth, entity, modules):
    entity.business_email = "old@example.com"
    entity.save()

    resp = put_entity(client, auth, entity.id, business_email="김철수@walk.test")

    assert resp.status_code == 400
    assert resp.json() == {"error": "Email can only contain English letters, numbers and symbols."}
    entity.refresh_from_db()
    assert entity.business_email == "old@example.com"


@pytest.mark.django_db
def test_business_email_validation_is_deliberately_shallow(
    client, auth, countries, currencies, modules
):
    """One @ with something either side. The column never authenticates anybody and nothing
    is sent to it to confirm it, so a stricter parser would reject legitimate addresses for
    no gain."""
    resp = post_create(
        client, auth, entity_name="Odd Email Co", **STEP1, business_email="a+b@sub.domain.museum"
    )
    assert resp.status_code == 201


@pytest.mark.django_db
def test_contact_details_are_validated_before_the_company_is_created(
    client, auth, countries, currencies, modules
):
    """A bad phone must be a 400, not a half-saved company the user has to find again."""
    post_create(client, auth, entity_name="Atomic Co", **STEP1, contact_phone="123")
    assert not Entity.objects.filter(name="Atomic Co").exists()


# ---------------------------------------------------------------------------
# Country and currency are required on create (owner, 2026-10-19)
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_create_without_a_country_is_a_400_and_creates_nothing(
    client, auth, countries, currencies, modules
):
    """Step 1 no longer pre-fills Hong Kong, so the API must refuse a company without one --
    before the company exists, like every other Step 1 refusal."""
    resp = post_create(client, auth, entity_name="Countryless Co", currency_id="HKD")
    assert resp.status_code == 400
    assert resp.json() == {"error": "Choose the entity's country."}
    assert not Entity.objects.filter(name="Countryless Co").exists()


@pytest.mark.django_db
def test_create_with_neither_country_nor_currency_is_a_400(
    client, auth, countries, currencies, modules
):
    resp = post_create(client, auth, entity_name="Bare Co")
    assert resp.status_code == 400
    assert resp.json() == {"error": "Choose the entity's country."}
    assert not Entity.objects.filter(name="Bare Co").exists()


@pytest.mark.django_db
def test_create_with_no_currency_to_derive_is_a_400(client, auth, countries, currencies, modules):
    """The fixture's HK has no registry currency, so nothing can be derived."""
    resp = post_create(client, auth, entity_name="No Currency Co", country_id="HK")
    assert resp.status_code == 400
    assert resp.json() == {"error": "Choose the entity's currency."}
    assert not Entity.objects.filter(name="No Currency Co").exists()


@pytest.mark.django_db
def test_create_keeps_an_explicit_currency(client, auth, countries, currencies, modules):
    from minty_db.models import CountryInfo

    CountryInfo.objects.filter(country_code="HK").update(currency_id=currencies["HKD"].id)
    resp = post_create(client, auth, entity_name="Yen Co", country_id="HK", currency_id="JPY")
    assert resp.status_code == 201
    assert str(Entity.objects.get(id=resp.json()["entity_id"]).currency_id) == str(
        currencies["JPY"].id
    )


# ---------------------------------------------------------------------------
# Update
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_update_edits_in_place_and_never_creates(client, auth, entity, countries, modules):
    before = Entity.objects.count()
    resp = put_entity(client, auth, entity.id, country_id="AU")
    assert resp.status_code == 200
    assert Entity.objects.count() == before
    assert Entity.objects.get(id=entity.id).country_code == "AU"


@pytest.mark.django_db
def test_update_requires_membership(client, other_user, entity):
    resp = client.put(
        put_url(entity.id),
        {"country_id": "AU"},
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {make_token(other_user.id)}",
    )
    assert resp.status_code == 403


@pytest.mark.django_db
@pytest.mark.skipif(
    bool(os.environ.get("MINTY_TEST_PG_URI")),
    reason="user_entity.entity_id is a real FK on the schema: a membership of a missing entity cannot exist",
)
def test_update_404s_for_a_member_of_a_missing_entity(client, auth, user):
    ghost = str(uuid.uuid4())
    UserEntity.objects.create(user_id=user.id, entity_id=ghost, role="admin")
    assert put_entity(client, auth, ghost, country_id="AU").status_code == 404


@pytest.mark.django_db
def test_an_empty_contact_field_clears_it(client, auth, entity, modules):
    """PRESENCE, NOT TRUTHINESS. "" means "clear this"."""
    entity.contact_phone = "12345678"
    entity.business_email = "old@example.com"
    entity.save()

    resp = put_entity(client, auth, entity.id, contact_phone="", business_email="")
    assert resp.status_code == 200
    entity.refresh_from_db()
    assert entity.contact_phone is None
    assert entity.business_email is None


@pytest.mark.django_db
def test_an_absent_contact_key_leaves_the_value_alone(client, auth, entity, modules):
    """The other half of the same rule -- and what keeps older callers working."""
    entity.contact_phone = "12345678"
    entity.save()
    put_entity(client, auth, entity.id, country_id="HK")
    entity.refresh_from_db()
    assert entity.contact_phone == "12345678"


@pytest.mark.django_db
def test_currency_is_derived_from_the_country_when_not_given(
    client, auth, entity, countries, currencies, modules
):
    """Picking a country alone still leaves the company with a currency."""
    from minty_db.models import CountryInfo

    CountryInfo.objects.filter(country_code="HK").update(currency_id=currencies["HKD"].id)
    resp = put_entity(client, auth, entity.id, country_id="HK")
    assert resp.status_code == 200
    entity.refresh_from_db()
    assert str(entity.currency_id) == str(currencies["HKD"].id)


@pytest.mark.django_db
def test_an_explicit_currency_beats_the_derived_one(
    client, auth, entity, countries, currencies, modules
):
    from minty_db.models import CountryInfo

    CountryInfo.objects.filter(country_code="HK").update(currency_id=currencies["HKD"].id)
    put_entity(client, auth, entity.id, country_id="HK", currency_id="JPY")
    entity.refresh_from_db()
    assert str(entity.currency_id) == str(currencies["JPY"].id)


@pytest.mark.django_db
def test_update_sets_currency_format_from_the_symbol(client, auth, entity, currencies, modules):
    put_entity(client, auth, entity.id, currency_id="HKD")
    entity.refresh_from_db()
    assert entity.currency_format == "HK$"


@pytest.mark.django_db
def test_currency_format_falls_back_to_a_dollar_sign(client, auth, entity, currencies, modules):
    """JPY has no symbol in the fixture -- and no row in the dev database has one either.

    A blank currency_format renders as nothing, so "$" is the fallback. Flask does the same.
    """
    put_entity(client, auth, entity.id, currency_id="JPY")
    entity.refresh_from_db()
    assert entity.currency_format == "$"


@pytest.mark.django_db
def test_create_does_not_set_currency_format(client, auth, countries, currencies, modules):
    """ASYMMETRY WITH UPDATE, ported rather than tidied.

    Both derive a currency, but only update sets currency_format. Making create
    match would change what a created row contains, and this port is not the place to decide
    that -- but it should be visible rather than discovered later.
    """
    entity_id = post_create(client, auth, entity_name="No Format Co", **STEP1).json()["entity_id"]
    assert Entity.objects.get(id=entity_id).currency_format is None


# ---------------------------------------------------------------------------
# The currency is locked while Xero is connected (2026-11-24): Xero can't change an
# organisation's currency, and the connect checked the two match.
# ---------------------------------------------------------------------------
LOCKED = (
    "This entity is connected to Xero, so its currency stays the same as Xero's. "
    "To change it, disconnect Xero first."
)


def _linked(entity, currency, status="onboarding"):
    entity.xero_org_id = str(uuid.uuid4())
    entity.status = status
    entity.business_type = None if status == "onboarding" else "other"  # live: one (minty-db v0.37)
    entity.currency_id = currency.id
    entity.save()


FIXED = "This entity's currency can't be changed once setup is finished."


@pytest.mark.django_db
@pytest.mark.parametrize("status, error", [("onboarding", LOCKED), ("connected", FIXED)])
def test_a_linked_company_s_currency_cannot_change(
    client, auth, entity, currencies, cash_catalogue, modules, status, error
):
    _linked(entity, currencies["HKD"], status)
    resp = put_entity(client, auth, entity.id, currency_id="JPY")
    assert resp.status_code == 409
    assert resp.json() == {"error": error}
    entity.refresh_from_db()
    assert str(entity.currency_id) == str(currencies["HKD"].id)
    assert not EntityCashSetting.objects.filter(
        entity_id=entity.id, cash_id__in=[c.id for c in cash_catalogue["JPY"]]
    ).exists()


@pytest.mark.django_db
def test_a_linked_company_may_resend_its_own_currency(client, auth, entity, currencies, modules):
    _linked(entity, currencies["HKD"])
    resp = put_entity(client, auth, entity.id, currency_id="HKD", contact_phone="")
    assert resp.status_code == 200
    entity.refresh_from_db()
    assert str(entity.currency_id) == str(currencies["HKD"].id)


@pytest.mark.django_db
def test_a_linked_company_s_country_change_keeps_its_currency(
    client, auth, entity, countries, currencies, modules
):
    """A country normally brings its own currency; while linked it doesn't."""
    from minty_db.models import CountryInfo

    CountryInfo.objects.filter(country_code="AU").update(currency_id=currencies["JPY"].id)
    _linked(entity, currencies["HKD"])
    resp = put_entity(client, auth, entity.id, country_id="AU")
    assert resp.status_code == 200
    entity.refresh_from_db()
    assert entity.country_code == "AU"
    assert str(entity.currency_id) == str(currencies["HKD"].id)


# ---------------------------------------------------------------------------
# Past onboarding the currency is fixed (the owner, 2026-12-09), Xero or not; a company with no
# currency may set one once.
# ---------------------------------------------------------------------------
def _live(entity, currency, status="disconnected"):
    entity.status = status
    entity.business_type = entity.business_type or "other"  # a live company has one (minty-db v0.37)
    entity.currency_id = currency.id if currency else None
    entity.save()


@pytest.mark.django_db
@pytest.mark.parametrize("linked", [False, True])
def test_past_onboarding_the_currency_is_fixed(
    client, auth, entity, countries, currencies, cash_catalogue, modules, linked
):
    from minty_db.models import CountryInfo

    CountryInfo.objects.filter(country_code="AU").update(currency_id=currencies["JPY"].id)
    if linked:  # a disconnect keeps the organisation: not Xero-locked, still fixed
        _linked(entity, currencies["HKD"], status="disconnected")
    else:
        _live(entity, currencies["HKD"])
    resp = put_entity(client, auth, entity.id, currency_id="JPY")
    assert (resp.status_code, resp.json()) == (409, {"error": FIXED})
    assert put_entity(client, auth, entity.id, currency_id="HKD").status_code == 200
    assert put_entity(client, auth, entity.id, country_id="AU").status_code == 200
    entity.refresh_from_db()
    assert entity.country_code == "AU"
    assert str(entity.currency_id) == str(currencies["HKD"].id)
    assert not EntityCashSetting.objects.filter(
        entity_id=entity.id, cash_id__in=[c.id for c in cash_catalogue["JPY"]]
    ).exists()


@pytest.mark.django_db
def test_a_live_company_with_no_currency_may_set_one_once(client, auth, entity, currencies, modules):
    _live(entity, None)
    assert put_entity(client, auth, entity.id, currency_id="JPY").status_code == 200
    entity.refresh_from_db()
    assert str(entity.currency_id) == str(currencies["JPY"].id)
    resp = put_entity(client, auth, entity.id, currency_id="HKD")
    assert (resp.status_code, resp.json()) == (409, {"error": FIXED})


@pytest.mark.django_db
def test_in_the_wizard_the_currency_may_still_change(client, auth, entity, currencies, modules):
    _live(entity, currencies["HKD"], status="onboarding")
    assert put_entity(client, auth, entity.id, currency_id="JPY").status_code == 200
    entity.refresh_from_db()
    assert str(entity.currency_id) == str(currencies["JPY"].id)


# ---------------------------------------------------------------------------
# Cash denominations follow the currency
# ---------------------------------------------------------------------------
def cash_ids(entity_id):
    return {
        str(c)
        for c in EntityCashSetting.objects.filter(entity_id=entity_id).values_list(
            "cash_id", flat=True
        )
    }


def ids(rows):
    return {str(r.id) for r in rows}


@pytest.mark.django_db
def test_create_copies_the_currency_s_active_denominations(
    client, auth, countries, currencies, cash_catalogue, modules
):
    entity_id = post_create(client, auth, entity_name="Cash Co", **STEP1).json()["entity_id"]
    assert cash_ids(entity_id) == ids(cash_catalogue["HKD"])  # the retired $1000 is left out
    rows = EntityCashSetting.objects.filter(entity_id=entity_id)
    assert all(r.is_active for r in rows)
    orders = {str(r.cash_id): r.display_order for r in rows}
    assert orders == {str(c.id): c.display_order for c in cash_catalogue["HKD"]}


@pytest.mark.django_db
def test_a_refused_create_writes_no_denominations(client, auth, countries, cash_catalogue, modules):
    """No currency is now a 400 before the company exists, so nothing is copied either."""
    assert post_create(client, auth, entity_name="No Cur Co", country_id="HK").status_code == 400
    assert not EntityCashSetting.objects.exists()


@pytest.mark.django_db
def test_changing_the_currency_swaps_the_denominations(
    client, auth, entity, currencies, cash_catalogue, modules
):
    assert put_entity(client, auth, entity.id, currency_id="HKD").status_code == 200
    assert cash_ids(entity.id) == ids(cash_catalogue["HKD"])
    assert put_entity(client, auth, entity.id, currency_id="JPY").status_code == 200
    assert cash_ids(entity.id) == ids(cash_catalogue["JPY"])


@pytest.mark.django_db
def test_a_derived_currency_also_brings_its_denominations(
    client, auth, entity, countries, currencies, cash_catalogue, modules
):
    from minty_db.models import CountryInfo

    CountryInfo.objects.filter(country_code="HK").update(currency_id=currencies["HKD"].id)
    put_entity(client, auth, entity.id, country_id="HK")
    assert cash_ids(entity.id) == ids(cash_catalogue["HKD"])


@pytest.mark.django_db
def test_resaving_the_currency_keeps_the_company_s_own_choices(
    client, auth, entity, currencies, cash_catalogue, modules
):
    put_entity(client, auth, entity.id, currency_id="HKD")
    switched_off = cash_catalogue["HKD"][0]
    EntityCashSetting.objects.filter(entity_id=entity.id, cash_id=switched_off.id).update(
        is_active=False, display_order=99
    )
    put_entity(client, auth, entity.id, currency_id="HKD")
    row = EntityCashSetting.objects.get(entity_id=entity.id, cash_id=switched_off.id)
    assert (row.is_active, row.display_order) == (False, 99)
    assert cash_ids(entity.id) == ids(cash_catalogue["HKD"])


@pytest.mark.django_db
def test_an_edit_without_a_currency_leaves_the_denominations(
    client, auth, entity, currencies, cash_catalogue, modules
):
    put_entity(client, auth, entity.id, currency_id="HKD")
    put_entity(client, auth, entity.id, contact_phone="")
    assert cash_ids(entity.id) == ids(cash_catalogue["HKD"])


# ---------------------------------------------------------------------------
# Renaming -- a second gate, above membership
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_an_admin_can_rename(client, auth, entity, modules):
    resp = put_entity(client, auth, entity.id, entity_name="Renamed Co")
    assert resp.status_code == 200
    assert resp.json()["name"] == "Renamed Co"


@pytest.mark.django_db
def test_a_cashier_cannot_rename(client, user, entity, modules):
    """Membership gets you through the door; ENTITY_RENAME gets you this field.

    Re-checked here because a crafted PUT can carry a name the UI never offered.
    """
    UserEntity.objects.filter(user_id=user.id, entity_id=entity.id).update(role="cashier")
    resp = client.put(
        put_url(entity.id),
        {"entity_name": "Sneaky Rename"},
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {make_token(user.id)}",
    )
    assert resp.status_code == 403
    assert resp.json() == {"error": "You don't have permission to rename this entity"}
    entity.refresh_from_db()
    assert entity.name == "Wizard Trading Co"


@pytest.mark.django_db
def test_resending_the_same_name_is_not_a_rename(client, user, entity, modules):
    """A cashier resubmitting Step 1 unchanged must not be refused.

    The gate fires on a CHANGE, not on the key's presence -- otherwise every Step 1 save
    would 403 for anyone below admin.
    """
    UserEntity.objects.filter(user_id=user.id, entity_id=entity.id).update(role="cashier")
    resp = client.put(
        put_url(entity.id),
        {"entity_name": "Wizard Trading Co"},
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {make_token(user.id)}",
    )
    assert resp.status_code == 200


@pytest.mark.django_db
def test_renaming_to_a_name_the_user_already_has_is_allowed(client, auth, user, entity, modules):
    _own(user, "Other Co")
    resp = put_entity(client, auth, entity.id, entity_name="Other Co")
    assert resp.status_code == 200
    assert Entity.objects.filter(name="Other Co").count() == 2


@pytest.mark.django_db
def test_renaming_to_another_customer_s_company_name_is_allowed(
    client, auth, other_user, entity, modules
):
    _own(other_user, "Other Co")
    assert put_entity(client, auth, entity.id, entity_name="Other Co").status_code == 200


@pytest.mark.django_db
def test_renaming_is_not_blocked_by_the_entity_s_own_name(client, auth, entity, modules):
    """Re-saving a company under its own name (trimmed) is a plain save."""
    resp = put_entity(client, auth, entity.id, entity_name="  Wizard Trading Co  ")
    assert resp.status_code == 200


@pytest.mark.django_db
def test_renaming_to_blank_is_400(client, auth, entity, modules):
    resp = put_entity(client, auth, entity.id, entity_name="   ")
    assert resp.status_code == 400
    assert resp.json() == {"error": "Entity name is required."}


@pytest.mark.django_db
def test_an_over_long_name_is_400(client, auth, entity, modules):
    resp = put_entity(client, auth, entity.id, entity_name="x" * 101)
    assert resp.status_code == 400
    assert resp.json() == {"error": "Entity name must be 100 characters or fewer."}


@pytest.mark.django_db
def test_an_unresolvable_country_on_update_changes_nothing(
    client, auth, entity, countries, modules
):
    entity.country_code = "HK"
    entity.save()
    resp = put_entity(client, auth, entity.id, entity_name="Renamed", country_id="Atlantis")
    assert resp.status_code == 400
    entity.refresh_from_db()
    # The name assignment happens before the country check, but nothing was committed.
    assert entity.name == "Wizard Trading Co"
    assert entity.country_code == "HK"


# ---------------------------------------------------------------------------
# Round 2 (2026-10-13): the timezone (the country's since 2026-11-04), the country's
# currency, the creator's join date
# ---------------------------------------------------------------------------
@pytest.mark.django_db
def test_the_company_takes_its_country_s_timezone_on_create_and_edit(
    client, auth, countries, currencies, modules
):
    """minty_shared.time.country_timezone, never the browser's zone (owner, 2026-11-04)."""
    entity_id = post_create(
        client, auth, entity_name="Tz Co", **STEP1, timezone="Europe/London"
    ).json()["entity_id"]
    assert Entity.objects.get(id=entity_id).timezone == "Asia/Hong_Kong"

    assert put_entity(client, auth, entity_id, country_id="AU").status_code == 200
    assert Entity.objects.get(id=entity_id).timezone == "Australia/Sydney"

    # A zone sent on its own changes nothing, and is not refused either.
    assert put_entity(client, auth, entity_id, timezone="Mars/Olympus").status_code == 200
    assert Entity.objects.get(id=entity_id).timezone == "Australia/Sydney"


@pytest.mark.django_db
def test_a_country_the_map_does_not_list_keeps_the_stored_timezone(
    client, auth, countries, currencies, modules, monkeypatch, caplog
):
    from onboarding import api_entity

    entity_id = post_create(client, auth, entity_name="Unmapped Co", **STEP1).json()["entity_id"]
    monkeypatch.setattr(api_entity, "country_timezone", lambda code: None)
    with caplog.at_level("WARNING"):
        assert put_entity(client, auth, entity_id, country_id="AF").status_code == 200
    entity = Entity.objects.get(id=entity_id)
    assert entity.country_code == "AF"
    assert entity.timezone == "Asia/Hong_Kong"
    assert "no timezone for country AF" in caplog.text


@pytest.mark.django_db
def test_create_takes_the_country_s_currency_when_none_is_sent(
    client, auth, countries, currencies, modules
):
    from minty_db.models import CountryInfo

    CountryInfo.objects.filter(country_code="HK").update(currency_id=currencies["HKD"].id)
    entity_id = post_create(client, auth, entity_name="Country Co", country_id="HK").json()[
        "entity_id"
    ]
    assert str(Entity.objects.get(id=entity_id).currency_id) == str(currencies["HKD"].id)


@pytest.mark.django_db
def test_the_creator_joins_when_the_company_is_created(
    client, auth, countries, currencies, user, modules
):
    entity_id = post_create(client, auth, entity_name="Join Co", **STEP1).json()["entity_id"]
    membership = UserEntity.objects.get(entity_id=entity_id, user_id=user.id)
    assert membership.joined_at is not None
