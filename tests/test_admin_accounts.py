"""DELETE /api/admin/users/{id}: the panel deletes an account exactly as the student does, on record.

flueai-app spec 2026-12-22-painel-do-dono, stories 18, 24, 55 and 57. The providers are the fakes of
test_account.py; this one adds the roles and the panel's record of actions.
"""
# ruff: noqa: F811 — fixtures imported from test_account.py share the name of the argument that receives them
import json

import httpx
import pytest

from tests.conftest import make_token
from tests.test_account import (  # noqa: F401 — revenuecat_key and stripe_account are fixtures
    USER,
    FakeSupabase,
    revenuecat_key,
    stripe_account,
)

OWNER = "aaaaaaaa-0000-4000-8000-000000000001"
OTHER_ADMIN = "aaaaaaaa-0000-4000-8000-000000000002"
MODERATOR = "aaaaaaaa-0000-4000-8000-000000000003"


class Panel(FakeSupabase):
    def __init__(self):
        super().__init__()
        self.roles = {OWNER: "admin", OTHER_ADMIN: "admin", MODERATOR: "moderator", USER: "user"}
        self.profiles = "up"
        self.record_of_actions = "up"  # "down": no line can be written; "no_result": the line cannot be closed
        self.lines: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/rest/v1/profiles"):
            if self.profiles == "down":
                return httpx.Response(500, json={"message": "down"})
            user_id = request.url.params["id"].removeprefix("eq.")
            gone = user_id not in self.roles or (user_id == USER and not self.login)
            return httpx.Response(200, json=[] if gone else [{"id": user_id, "role": self.roles[user_id]}])
        if path.endswith("/rest/v1/panel_actions"):
            self.calls.append(("record", request.method))
            if self.record_of_actions == "down" or (self.record_of_actions == "no_result" and request.method == "PATCH"):
                return httpx.Response(500, json={"message": "down"})
            body = json.loads(request.content)
            if request.method == "POST":
                line = {"id": f"line-{len(self.lines) + 1}", "status": "started", **body}  # the column's default
                self.lines.append(line)
                return httpx.Response(201, json=[line])
            line = next(line for line in self.lines if f"eq.{line['id']}" == request.url.params["id"])
            line.update(body)
            return httpx.Response(200, json=[line])
        return super().__call__(request)

    def on_record(self) -> list[tuple]:
        return [(line["actor_id"], line["action"], line["student_id"], line["status"]) for line in self.lines]


@pytest.fixture()
def panel(mock_transport):
    fake = Panel()
    mock_transport(fake)
    return fake


def delete(client, target=USER, by=OWNER) -> httpx.Response:
    return client.delete(f"/api/admin/users/{target}", headers={"Authorization": f"Bearer {make_token(by)}"})


def test_the_owner_deletes_a_student_and_stripe_stops_first(client, panel, stripe_account, revenuecat_key):
    assert delete(client).status_code == 204
    assert stripe_account.subscriptions == {"sub_1": "canceled"}
    assert panel.login is False
    assert ("revenuecat", f"DELETE /v1/subscribers/{USER}") in panel.calls
    assert panel.files == []


def test_the_deletion_is_on_record_from_before_it_starts(client, panel, stripe_account):
    delete(client)
    assert panel.on_record() == [(OWNER, "delete", USER, "done")]
    assert panel.lines[0]["finished_at"]
    assert set(panel.lines[0]) == {"id", "actor_id", "action", "student_id", "status", "finished_at"}  # no e-mail, no name
    assert [kind for kind in panel.kinds() if kind in ("record", "auth")] == ["record", "auth", "record"]


def test_a_stripe_failure_keeps_the_account_and_says_why(client, panel, stripe_account):
    stripe_account.failure = RuntimeError("stripe down")
    res = delete(client)
    assert res.status_code == 502
    assert res.json()["detail"] == {
        "code": "billing_unavailable", "message": "Não conseguimos cancelar a assinatura agora."}
    assert panel.login is True
    assert panel.files == ["avatar_1.png"]
    assert panel.on_record() == [(OWNER, "delete", USER, "failed")]


def test_a_login_that_is_not_removed_can_be_deleted_again(client, panel, stripe_account):
    panel.auth_answers = [httpx.Response(500, json={"msg": "internal detail"})]
    res = delete(client)
    assert res.status_code == 502
    assert res.json()["detail"]["code"] == "deletion_unfinished"
    assert "internal detail" not in res.text
    assert delete(client).status_code == 204
    assert [status for *_, status in panel.on_record()] == ["failed", "done"]


def test_without_a_line_on_record_nothing_is_deleted(client, panel, stripe_account):
    panel.record_of_actions = "down"
    res = delete(client)
    assert res.status_code == 503
    assert res.json()["detail"]["code"] == "record_unavailable"
    assert stripe_account.requests == []
    assert panel.login is True


def test_a_result_that_cannot_be_written_does_not_undo_the_answer(client, panel, stripe_account):
    panel.record_of_actions = "no_result"
    assert delete(client).status_code == 204
    assert panel.on_record() == [(OWNER, "delete", USER, "started")]


@pytest.mark.parametrize("by", [MODERATOR, USER])
def test_only_an_admin_deletes(client, panel, stripe_account, by):
    target = USER if by == MODERATOR else MODERATOR
    assert delete(client, target, by=by).status_code == 403
    assert (stripe_account.requests, panel.lines, panel.login) == ([], [], True)


def test_it_needs_a_session(client, panel):
    assert client.delete(f"/api/admin/users/{USER}").status_code == 401


@pytest.mark.parametrize("target,code", [(OWNER, "own_account"), (OWNER.upper(), "own_account"), (OTHER_ADMIN, "admin_account")])
def test_no_admin_account_is_deleted_from_the_panel(client, panel, stripe_account, target, code):
    res = delete(client, target)
    assert (res.status_code, res.json()["detail"]["code"]) == (403, code)
    assert (stripe_account.requests, panel.lines) == ([], [])


def test_an_account_that_does_not_exist(client, panel, stripe_account):
    assert delete(client, "bbbbbbbb-0000-4000-8000-000000000009").status_code == 404
    assert delete(client, "not-an-id").status_code == 422
    assert panel.lines == []


def test_an_unreadable_role_deletes_nothing(client, panel, stripe_account):
    panel.profiles = "down"
    res = delete(client)
    assert (res.status_code, res.json()["detail"]["code"]) == (503, "accounts_unavailable")
    assert (stripe_account.requests, panel.lines, panel.login) == ([], [], True)
