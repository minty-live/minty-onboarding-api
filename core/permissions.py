"""Who may touch which company.

One rule, and it is the same one every ``/api/onboarding/*`` route in Flask applies:
the caller must hold a ``user_entity`` row for the entity they named. Plus, since 2026-12-08
(owner): while the company is still onboarding, the caller must be the person who started it
(its subscriber) or a superuser - any other member is 403 ``"code": "setup_owner_only"``. There is no role
matrix here -- unlike minty-payment-request-api, which grades cashier / shop_manager / accountant
/ admin against each action. Onboarding runs before any of that exists: the person
walking the wizard created the company thirty seconds ago and is its only member.

THE STATUS CODES ARE PART OF THE CONTRACT.

Ported from ``_entity_for_member`` (Minty blueprints/entity/routes/create.py:721) and
kept byte-compatible with it, because the wizard already branches on these:

    no entity_id given  -> 400  "entity_id is required"
    caller not a member -> 403  "You don't have access to this entity"
    entity does not exist -> 404  "Entity not found"
    a member, not its creator, mid-onboarding -> 403 + "code": "setup_owner_only"

Note the order: membership is checked BEFORE existence. That is deliberate and worth not
"fixing" -- checking existence first would let anyone probe which entity ids are real by
reading 403 against 404.
"""

from minty_db.models import Entity, User, UserEntity
from minty_shared import logctx

from core.exceptions import (
    AccessDeniedError,
    NotFoundError,
    OnboardingValidationError,
    SetupOwnerOnlyError,
)
from core.policy import is_superuser

SETUP_OWNER_ONLY = "This company is still being set up by the person who started it."


def require_entity_id(entity_id) -> str:
    """The trimmed entity id, or raise the 400 Flask raises."""
    entity_id = (entity_id or "").strip()
    if not entity_id:
        raise OnboardingValidationError("entity_id is required")
    return entity_id


def is_member(user_id, entity_id: str) -> bool:
    """Does this user hold a user_entity row for this entity?

    DELIBERATELY DOES NOT CHECK ``approved``, unlike ``core.policy.has_entity_access``.
    This is the door; approval is enforced per permission inside the room. Flask's
    ``_entity_for_member`` (blueprints/entity/routes/create.py) checks membership alone,
    and the door here mirrors it so the wire contract matches -- an unapproved member can
    still read ``/state`` and resume, and is refused anything that needs a role.
    tests/test_policy.py pins both halves.
    """
    return UserEntity.objects.filter(user_id=str(user_id), entity_id=entity_id).exists()


def may_set_up(user_id, entity: Entity) -> bool:
    """Owner, 2026-12-08: a company still onboarding is set up only by the person who started it -
    its subscriber (``entities.subscriber_user_id``, the creator from creation) - or a superuser.
    Anyone else it invited, any role, is refused (``setup_owner_only``) and waits on the company
    list. A company past onboarding has no setup to guard. accounts-api's ``hub.policy.may_set_up``
    is the same rule for the hand-offs and the company list."""
    if str(entity.status or "") != "onboarding":
        return True
    if entity.subscriber_user_id and str(entity.subscriber_user_id) == str(user_id):
        return True
    return is_superuser(User.objects.filter(id=str(user_id)).first())


def entity_for_member(user_id, entity_id) -> Entity:
    """The entity, if ``user_id`` is a member of it. Raises otherwise.

    The single gate in front of every endpoint that names an entity. Raising rather
    than returning ``(entity, error)`` as Flask does: the exception handlers in
    core/exceptions.py render each of these to the same status and body Flask sent, so
    the wire contract is identical while the call sites stay one line.
    """
    entity_id = require_entity_id(entity_id)

    # An archived company (``archived_at``; owner, 2026-11-10) is refused exactly as a company the
    # person doesn't belong to - the same status and sentence, superusers included - so nothing
    # here says it exists.
    if (
        not is_member(user_id, entity_id)
        or Entity.objects.filter(id=entity_id, archived_at__isnull=False).exists()
    ):
        raise AccessDeniedError("You don't have access to this entity")

    entity = Entity.objects.filter(id=entity_id).first()
    if entity is None:
        raise NotFoundError("Entity not found")
    if not may_set_up(user_id, entity):
        logctx.bind(entity=entity.id)
        raise SetupOwnerOnlyError(SETUP_OWNER_ONLY)
    # The company is on the log line only once the caller is known to belong to it.
    logctx.bind(entity=entity.id)
    return entity
