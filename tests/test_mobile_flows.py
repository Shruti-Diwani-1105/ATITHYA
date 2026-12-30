from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import subprocess
import uuid

from tests.conftest import get_auth_token


def test_mobile_waiter_dine_in_room_service_and_chef_kds_flow(client):
    # Verify all kitchen stations referenced by KdsScreen exist
    stations = [s["name"] for s in client.get("/api/v1/kitchen/stations").json()]
    for expected in ("Main Kitchen", "Beverage Counter", "Bakery", "Dessert Counter"):
        assert expected in stations

    # Register mobile waiter and chef accounts
    suffix = uuid.uuid4().hex[:6]
    w_res = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Mobile Waiter",
            "username": f"mob_waiter_{suffix}",
            "email": f"mob_waiter_{suffix}@gmail.com",
            "role_name": "waiter",
            "password": "Password1",
        },
    )
    assert w_res.status_code == 201, w_res.text
    waiter_headers = {"Authorization": f"Bearer {w_res.json()['access_token']}"}

    c_res = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Mobile Chef",
            "username": f"mob_chef_{suffix}",
            "email": f"mob_chef_{suffix}@gmail.com",
            "role_name": "chef",
            "password": "Password1",
        },
    )
    assert c_res.status_code == 201, c_res.text
    chef_headers = {"Authorization": f"Bearer {c_res.json()['access_token']}"}

    # Fetch categories & available menu items
    cats = client.get("/api/v1/menu/categories", headers=waiter_headers).json()
    items = client.get("/api/v1/menu/items?available_only=true", headers=waiter_headers).json()
    assert len(cats) >= 5 and len(items) >= 5

    # Place dine-in order
    tables = client.get("/api/v1/tables/", headers=waiter_headers).json()
    table = next(t for t in tables if t["status"] == "available")
    dine_order = client.post(
        "/api/v1/orders/",
        json={
            "order_type": "dine_in",
            "table_id": table["id"],
            "idempotency_key": f"mob-dine-{uuid.uuid4().hex}",
            "items": [{"menu_item_id": items[0]["id"], "quantity": 1}],
        },
        headers=waiter_headers,
    ).json()

    # Room service orders are rejected now that room tables are removed
    room_order_res = client.post(
        "/api/v1/orders/",
        json={
            "order_type": "room_service",
            "idempotency_key": f"mob-room-{uuid.uuid4().hex}",
            "items": [{"menu_item_id": items[1]["id"], "quantity": 1}],
        },
        headers=waiter_headers,
    )
    assert room_order_res.status_code == 400

    # Chef accepts -> prepares -> marks ready on KDS
    tickets = client.get("/api/v1/kitchen/orders", headers=chef_headers).json()
    ki = next(t for t in tickets if t["order_id"] == dine_order["id"])
    for st in ("accepted", "preparing", "ready"):
        res = client.patch(f"/api/v1/kitchen/items/{ki['kitchen_item_id']}/status?status={st}", headers=chef_headers)
        assert res.status_code == 200

    # Waiter marks served and requests bill on dine-in table
    assert client.patch(f"/api/v1/orders/{dine_order['id']}/status?status=served", headers=waiter_headers).status_code == 200
    assert client.post(f"/api/v1/orders/{dine_order['id']}/bill-request", headers=waiter_headers).status_code == 200
    updated_table = next(t for t in client.get("/api/v1/tables/", headers=waiter_headers).json() if t["id"] == table["id"])
    assert updated_table["status"] == "waiting_bill"

    # Cleanup dine-in order so shared DB remains clean
    cashier_token = get_auth_token(client, "cashier", "cash123")
    cashier_headers = {"Authorization": f"Bearer {cashier_token}"}
    assert client.post("/api/v1/billing/invoices", json={"order_id": dine_order["id"]}, headers=cashier_headers).status_code == 200


def test_chef_mark_ready_notifies_waiter_dish_is_ready(client):
    waiter_token = get_auth_token(client, "waiter1", "waiter123")
    waiter_headers = {"Authorization": f"Bearer {waiter_token}"}
    chef_token = get_auth_token(client, "chef1", "chef123")
    chef_headers = {"Authorization": f"Bearer {chef_token}"}
    cashier_token = get_auth_token(client, "cashier", "cash123")
    cashier_headers = {"Authorization": f"Bearer {cashier_token}"}

    tables = client.get("/api/v1/tables/", headers=waiter_headers).json()
    free_table = next(t for t in tables if t["status"] == "available")
    menu_items = client.get("/api/v1/menu/items?available_only=true", headers=waiter_headers).json()
    assert len(menu_items) >= 2

    # Place a 2-dish dine-in order
    order = client.post(
        "/api/v1/orders/",
        json={
            "order_type": "dine_in",
            "table_id": free_table["id"],
            "idempotency_key": f"dish-ready-{uuid.uuid4().hex}",
            "items": [
                {"menu_item_id": menu_items[0]["id"], "quantity": 1},
                {"menu_item_id": menu_items[1]["id"], "quantity": 2},
            ],
        },
        headers=waiter_headers,
    ).json()

    tickets = [t for t in client.get("/api/v1/kitchen/orders", headers=chef_headers).json() if t["order_id"] == order["id"]]
    assert len(tickets) == 2

    with client.websocket_connect(f"/ws?token={waiter_token}") as waiter_ws:
        # Chef marks first dish ready -> DISH_READY + KITCHEN_ITEM_UPDATED
        for st in ("accepted", "preparing", "ready"):
            res = client.patch(f"/api/v1/kitchen/items/{tickets[0]['kitchen_item_id']}/status?status={st}", headers=chef_headers)
            assert res.status_code == 200
            if st == "ready":
                body = res.json()
                assert body["all_order_items_ready"] is False
                assert body["food_item_name"] == tickets[0]["food_item_name"]
                assert "is ready!" in body["message"]

        received_events = []
        for _ in range(4):
            received_events.append(waiter_ws.receive_json())

        dish_ready_ev = next((e for e in received_events if e["event"] == "DISH_READY"), None)
        assert dish_ready_ev is not None
        assert dish_ready_ev["data"]["order_id"] == order["id"]
        assert dish_ready_ev["data"]["food_item_name"] == tickets[0]["food_item_name"]
        assert dish_ready_ev["data"]["table_number"] == free_table["table_number"]
        assert "is ready!" in dish_ready_ev["data"]["message"]

        # Verify waiter orders endpoint reflects item_status == "ready" on dish 1
        waiter_orders = client.get("/api/v1/orders/", headers=waiter_headers).json()
        refreshed = next(o for o in waiter_orders if o["id"] == order["id"])
        ready_items = [it for it in refreshed["items"] if it["item_status"] == "ready"]
        assert len(ready_items) == 1
        assert ready_items[0]["item_name"] == tickets[0]["food_item_name"]

        # Chef marks second dish ready -> ORDER_READY + KITCHEN_ITEM_UPDATED
        for st in ("accepted", "preparing", "ready"):
            res = client.patch(f"/api/v1/kitchen/items/{tickets[1]['kitchen_item_id']}/status?status={st}", headers=chef_headers)
            assert res.status_code == 200
            if st == "ready":
                assert res.json()["all_order_items_ready"] is True

        second_events = [waiter_ws.receive_json() for _ in range(4)]
        order_ready_ev = next((e for e in second_events if e["event"] == "ORDER_READY"), None)
        assert order_ready_ev is not None
        assert order_ready_ev["data"]["order_id"] == order["id"]
        assert order_ready_ev["data"]["food_item_name"] == tickets[1]["food_item_name"]
        assert order_ready_ev["data"]["all_order_items_ready"] is True

    # Waiter marks served -> all items transition to served
    assert client.patch(f"/api/v1/orders/{order['id']}/status?status=served", headers=waiter_headers).status_code == 200
    served_order = next(o for o in client.get("/api/v1/orders/", headers=waiter_headers).json() if o["id"] == order["id"])
    assert served_order["status"] == "served"
    assert all(it["item_status"] == "served" for it in served_order["items"])

    # Cleanup
    assert client.post("/api/v1/billing/invoices", json={"order_id": order["id"]}, headers=cashier_headers).status_code == 200


def test_mobile_typescript_typecheck():
    table_select_src = Path("mobile/src/waiter/TableSelectScreen.tsx").read_text(encoding="utf-8")
    assert "Room Service" not in table_select_src
    assert "/reservations/active" not in table_select_src
    tsc_bin = shutil.which("tsc", path="mobile/node_modules/.bin")
    if tsc_bin:
        subprocess.run([str(Path(tsc_bin).resolve()), "--noEmit"], cwd="mobile", check=True)
