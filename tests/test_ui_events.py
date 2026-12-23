"""api_error rows in ui_event (minty_shared.django.ui_events, the user, 2026-12-22): every 5xx and
every 4xx but 401 and 404, with the endpoint's template, the request id and the tab; and the
preflight lets the front end send its call id and tab."""

from __future__ import annotations

import uuid

import pytest
from django.db import connection
from minty_db.models import UiEvent

#: The rows are written with Postgres SQL into the schema: the SQLite run checks none of them.
pg_only = pytest.mark.skipif(connection.vendor != "postgresql", reason="ui_event rows are Postgres SQL")


@pytest.fixture(autouse=True)
def _no_storm():
    from minty_shared.django import ui_events

    ui_events.storm.reset()


def _rows():
    return list(UiEvent.objects.filter(event_type="api_error"))


@pg_only
@pytest.mark.django_db
def test_a_refused_request_is_a_row_with_its_template_request_id_and_tab(client, auth, user):
    call, tab = uuid.uuid4(), uuid.uuid4()
    res = client.get("/api/onboarding/state", **auth, HTTP_X_REQUEST_ID=str(call), HTTP_X_MINTY_SESSION=str(tab))
    assert res.status_code == 400  # no entity_id
    (row,) = _rows()
    assert (row.app, row.service, row.http_status, row.http_method) == ("api", "onboarding-api", 400, "GET")
    assert row.endpoint == "/api/onboarding/state" and str(row.user_id) == str(user.id)
    assert (row.request_id, row.session_id, row.error_message) == (call, tab, None)


@pg_only
@pytest.mark.django_db
def test_signed_out_and_not_found_write_nothing(client):
    assert client.get("/api/onboarding/state").status_code == 401
    assert client.get("/api/onboarding/no-such-thing").status_code == 404
    assert _rows() == []


def test_the_preflight_lets_the_front_end_send_its_call_id_and_tab(client, settings):
    res = client.options(
        "/api/onboarding/state",
        HTTP_ORIGIN=settings.ONBOARDING_WEB_URL,
        HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET",
        HTTP_ACCESS_CONTROL_REQUEST_HEADERS="authorization, x-request-id, x-minty-session",
    )
    allowed = res["Access-Control-Allow-Headers"].lower()
    assert "x-request-id" in allowed and "x-minty-session" in allowed
