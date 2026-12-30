from starlette.websockets import WebSocketDisconnect

from backend.app.auth.security import get_password_hash
from backend.app.database.session import SessionLocal
from backend.app.models.user import Role, User
from tests.conftest import get_auth_token


def _ensure_second_chef() -> None:
    db = SessionLocal()
    try:
        existing = db.query(User).filter(User.username == "chef2").first()
        if existing:
            return
        chef_role = db.query(Role).filter(Role.name == "chef").first()
        assert chef_role is not None
        db.add(
            User(
                username="chef2",
                email="chef2@smarthotel.local",
                full_name="Chef Two",
                hashed_password=get_password_hash("chef123"),
                role_id=chef_role.id,
                is_active=True,
            )
        )
        db.commit()
    finally:
        db.close()


def test_broadcast_message_delivers_to_all_connected_chefs(client):
    _ensure_second_chef()

    admin_token = get_auth_token(client, "admin", "admin123")
    chef1_token = get_auth_token(client, "chef1", "chef123")
    chef2_token = get_auth_token(client, "chef2", "chef123")
    waiter_token = get_auth_token(client, "waiter1", "waiter123")

    with (
        client.websocket_connect(f"/ws?token={chef1_token}") as ws_chef1,
        client.websocket_connect(f"/ws?token={chef2_token}") as ws_chef2,
        client.websocket_connect(f"/ws?token={waiter_token}") as ws_waiter,
    ):
        res = client.post(
            "/api/v1/kitchen/broadcast-message",
            json={"message": "Table 4 VIP guest: prepare urgently", "priority": "urgent"},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["status"] == "sent"
        assert body["total_chefs"] >= 2
        assert body["delivered_connections"] == 2
        assert body["priority"] == "urgent"

        msg1 = ws_chef1.receive_json()
        msg2 = ws_chef2.receive_json()
        assert msg1["event"] == "CHEF_ANNOUNCEMENT"
        assert msg2["event"] == "CHEF_ANNOUNCEMENT"
        assert msg1["data"]["message"] == "Table 4 VIP guest: prepare urgently"
        assert msg2["data"]["message"] == "Table 4 VIP guest: prepare urgently"

        # Waiter socket should not receive chef-targeted announcement; verify ping/pong works cleanly
        ws_waiter.send_text("ping")
        assert ws_waiter.receive_text() == "pong"

    # Verify recent messages history endpoint
    hist_res = client.get(
        "/api/v1/kitchen/messages",
        headers={"Authorization": f"Bearer {chef1_token}"},
    )
    assert hist_res.status_code == 200
    messages = hist_res.json()
    assert any(m["message"] == "Table 4 VIP guest: prepare urgently" for m in messages)


def test_broadcast_message_rejects_empty_text(client):
    admin_token = get_auth_token(client, "admin", "admin123")
    res = client.post(
        "/api/v1/kitchen/broadcast-message",
        json={"message": "   ", "priority": "normal"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert res.status_code == 400
