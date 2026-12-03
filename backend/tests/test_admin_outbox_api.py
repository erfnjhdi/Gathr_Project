"""GET /admin/outbox/dead."""

from datetime import timedelta

from app.api.schemas import DeadOutboxList
from app.data.models import Outbox
from app.domain import ids
from app.domain.enums import Role
from tests.api_helpers import auth, make_account, problem
from tests.helpers import NOW


def add(session, status, kind="promotion_offer", created=NOW, **kw) -> Outbox:
    row = Outbox(
        id=ids.new_id(ids.OUTBOX),
        kind=kind,
        recipient="student@example.com",
        payload={},
        status=status,
        created_at=created,
        **kw,
    )
    session.add(row)
    session.commit()
    return row


def test_admin_sees_only_dead_emails_newest_first(client, session, settings):
    old = add(session, "dead", created=NOW, attempts=5, last_error="mailgun 500")
    new = add(session, "dead", kind="seat_unfilled", created=NOW + timedelta(hours=1), attempts=1)
    add(session, "pending")
    add(session, "sent")
    admin = auth(make_account(session, Role.admin), settings)

    r = client.get("/admin/outbox/dead", headers=admin)
    assert r.status_code == 200, r.text
    items = DeadOutboxList.model_validate(r.json()).items
    assert [i.id for i in items] == [new.id, old.id]
    assert (items[1].kind, items[1].attempts, items[1].last_error) == (
        "promotion_offer",
        5,
        "mailgun 500",
    )
    assert items[1].recipient == "student@example.com"


def test_an_empty_dead_list(client, session, settings):
    admin = auth(make_account(session, Role.admin), settings)
    assert client.get("/admin/outbox/dead", headers=admin).json() == {"items": []}


def test_only_admins_may_read_it(client, session, settings):
    add(session, "dead")
    for role in (Role.student, Role.instructor):
        headers = auth(make_account(session, role), settings)
        problem(client.get("/admin/outbox/dead", headers=headers), 403, "forbidden")
    problem(client.get("/admin/outbox/dead"), 401, "unauthorized")


def test_a_deleted_admin_token_is_rejected(client, session, settings):
    admin = make_account(session, Role.admin)
    headers = auth(admin, settings)
    session.delete(admin)
    session.commit()
    problem(client.get("/admin/outbox/dead", headers=headers), 401, "unauthorized")
