"""The committed OpenAPI document is the contract (known-gaps "CI", 2026-12-07).

``docs/openapi.json`` is what minty-onboarding-web is written against. Before this, a renamed field,
a changed type or a dropped response here reached the front end unnoticed: ``test_routes.py`` pins
which paths exist, not what they take and answer, and django-ninja (with pydantic under it) is
pinned only to a range, so an upgrade could reshape the document too. The same rule as
minty-subscription-api's ``billing/tests/test_contract.py``: any change to the API's surface is a
diff in this file, made on purpose with ``manage.py export_openapi``.

The internal chart routes (``/api/internal/chart/*``) are plain Django views, not in the document.
"""

from __future__ import annotations

import json

from django.test import Client


def test_the_committed_openapi_document_is_current():
    from onboarding.management.commands.export_openapi import DEFAULT_PATH, render

    assert DEFAULT_PATH.exists(), "docs/openapi.json is missing - run: manage.py export_openapi"
    assert DEFAULT_PATH.read_text(encoding="utf-8") == render(), (
        "docs/openapi.json is stale - run: manage.py export_openapi"
    )


def test_the_served_document_is_the_committed_one():
    """What ``/api/onboarding/openapi.json`` serves is the file (no token needed to read it)."""
    from onboarding.management.commands.export_openapi import DEFAULT_PATH

    resp = Client().get("/api/onboarding/openapi.json")
    assert resp.status_code == 200
    assert resp.json() == json.loads(DEFAULT_PATH.read_text(encoding="utf-8"))
