from datetime import datetime, timedelta, timezone
from tests.conftest import get_auth_token

def test_auth_all_roles(client):
    """TEST 11: Verify authentication and role extraction for all 5 roles."""
    roles = [
        ("admin", "admin@gmail.com", "admin123", "admin"),
        ("reception", "reception@gmail.com", "hotel123", "receptionist"),
        ("cashier", "cashier@gmail.com", "cash123", "cashier"),
        ("waiter1", "waiter1@gmail.com", "waiter123", "waiter"),
        ("chef1", "chef1@gmail.com", "chef123", "chef"),
    ]
    for username, expected_email, password, expected_role in roles:
        token = get_auth_token(client, username, password)
        assert token is not None
        me_res = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me_res.status_code == 200
        data = me_res.json()
        assert data["username"] == username
        assert data["email"] == expected_email
        assert data["role"] == expected_role

        # Also verify login directly by @gmail.com email
        email_token = get_auth_token(client, expected_email, password)
        assert email_token is not None

    for removed_username, password in [("owner", "owner123"), ("manager", "mgr123")]:
        res = client.post(
            "/api/v1/auth/login",
            json={"username_or_email": removed_username, "password": password},
        )
        assert res.status_code == 401

    from backend.app.database.session import SessionLocal
    from backend.app.models.user import Role
    db = SessionLocal()
    try:
        role_names = {r.name for r in db.query(Role).all()}
        assert role_names == {"admin", "receptionist", "cashier", "waiter", "chef"}
    finally:
        db.close()

def test_waiter_dine_in_order(client):
    """TEST 1, 2 & 6: Waiter places a dine-in order for an available table."""
    waiter_token = get_auth_token(client, "waiter1", "waiter123")
    headers = {"Authorization": f"Bearer {waiter_token}"}

    tables = client.get("/api/v1/tables/", headers=headers).json()
    free_table = next(t for t in tables if t["status"] == "available")

    # Fetch menu items
    menu_items = client.get("/api/v1/menu/items", headers=headers).json()
    assert len(menu_items) >= 2
    item1 = menu_items[0]
    item2 = menu_items[1]

    order_payload = {
        "order_type": "dine_in",
        "table_id": free_table["id"],
        "special_instructions": "Less spicy, extra napkins please",
        "items": [
            {"menu_item_id": item1["id"], "quantity": 2, "cooking_notes": "Well done"},
            {"menu_item_id": item2["id"], "quantity": 1}
        ]
    }

    res = client.post("/api/v1/orders/", json=order_payload, headers=headers)
    assert res.status_code == 200, res.text
    order = res.json()
    assert order["order_number"].startswith("ORD-")
    assert order["status"] == "new"
    assert order["total_paise"] > 0
    assert order["table_id"] == free_table["id"]

def test_chef_kds_workflow(client):
    """TEST 3 & 4: Chef receives order, updates status to preparing then ready."""
    chef_token = get_auth_token(client, "chef1", "chef123")
    headers = {"Authorization": f"Bearer {chef_token}"}

    # Fetch live kitchen orders
    tickets = client.get("/api/v1/kitchen/orders", headers=headers).json()
    assert len(tickets) > 0
    ticket = tickets[0]

    ki_id = ticket["kitchen_item_id"]

    # Step 1: Accept
    res_accept = client.patch(f"/api/v1/kitchen/items/{ki_id}/status?status=accepted", headers=headers)
    assert res_accept.status_code == 200

    # Step 2: Preparing
    res_prep = client.patch(f"/api/v1/kitchen/items/{ki_id}/status?status=preparing", headers=headers)
    assert res_prep.status_code == 200

    # Step 3: Ready
    res_ready = client.patch(f"/api/v1/kitchen/items/{ki_id}/status?status=ready", headers=headers)
    assert res_ready.status_code == 200

def test_restaurant_billing_and_payment(client):
    """TEST 7 & 8: Cashier generates restaurant invoice with GST and records payment."""
    cashier_token = get_auth_token(client, "cashier", "cash123")
    headers = {"Authorization": f"Bearer {cashier_token}"}

    orders = client.get("/api/v1/orders/", headers=headers).json()
    assert len(orders) > 0
    target_order = orders[0]

    # Preview order bill
    preview_res = client.get(f"/api/v1/billing/preview?order_id={target_order['id']}", headers=headers)
    assert preview_res.status_code == 200
    preview = preview_res.json()
    assert preview["food_total_paise"] > 0

    # Generate Final Immutable Invoice
    inv_res = client.post(
        "/api/v1/billing/invoices",
        json={"order_id": target_order["id"], "discount_paise": 1000, "discount_reason": "Loyalty Discount", "customer_name": "Vikram"},
        headers=headers
    )
    assert inv_res.status_code == 200, inv_res.text
    invoice = inv_res.json()
    assert invoice["invoice_number"].startswith("INV-")
    assert invoice["discount_paise"] == 1000

    # Settle balance payment
    pay_res = client.post(
        "/api/v1/billing/payments",
        json={
            "invoice_id": invoice["id"],
            "payment_type": "settlement",
            "payment_method": "card_credit",
            "amount_paise": invoice["balance_amount_paise"],
            "transaction_reference": "TXN_CC_778899"
        },
        headers=headers
    )
    assert pay_res.status_code == 200
    assert pay_res.json()["balance_remaining_paise"] == 0

def test_offline_sync_and_idempotency(client):
    """TEST 9 & 10: Reconnection sync handles queued offline orders idempotently without duplication."""
    import uuid
    waiter_token = get_auth_token(client, "waiter1", "waiter123")
    headers = {"Authorization": f"Bearer {waiter_token}"}

    menu_items = client.get("/api/v1/menu/items", headers=headers).json()
    tables = client.get("/api/v1/tables/", headers=headers).json()

    unique_key = f"offline-client-key-{uuid.uuid4().hex}"

    batch_payload = {
        "device_uuid": "android-waiter-handheld-01",
        "client_timestamp": datetime.now(timezone.utc).isoformat(),
        "queued_orders": [
            {
                "order_type": "dine_in",
                "table_id": tables[0]["id"],
                "idempotency_key": unique_key,
                "special_instructions": "Offline queued order",
                "items": [{"menu_item_id": menu_items[0]["id"], "quantity": 1}]
            }
        ]
    }

    # First push: should sync successfully
    res1 = client.post("/api/v1/sync/push", json=batch_payload, headers=headers)
    assert res1.status_code == 200
    data1 = res1.json()
    assert data1["synced_count"] == 1

    # Second push: same idempotency key, should skip duplication
    res2 = client.post("/api/v1/sync/push", json=batch_payload, headers=headers)
    assert res2.status_code == 200
    data2 = res2.json()
    assert data2["synced_count"] == 0
    assert data2["skipped_duplicate_count"] == 1

def test_dashboard_access_for_desktop_roles(client):
    """TEST 12: Verify Cashier, Receptionist, Admin can access Dashboard metrics and charts, and Admin accesses all reports."""
    allowed_desktop_users = [
        ("cashier", "cash123"),
        ("reception", "hotel123"),
        ("admin", "admin123"),
    ]
    for username, password in allowed_desktop_users:
        token = get_auth_token(client, username, password)
        headers = {"Authorization": f"Bearer {token}"}
        
        # Test /dashboard/metrics
        metrics_res = client.get("/api/v1/dashboard/metrics", headers=headers)
        assert metrics_res.status_code == 200, f"{username} failed to access /dashboard/metrics: {metrics_res.text}"
        metrics = metrics_res.json()
        assert "total_revenue_today_paise" in metrics
        assert "occupancy_rate_percent" in metrics
        
        # Test /dashboard/charts
        charts_res = client.get("/api/v1/dashboard/charts", headers=headers)
        assert charts_res.status_code == 200, f"{username} failed to access /dashboard/charts: {charts_res.text}"
        charts = charts_res.json()
        assert "daily_revenue_7_days" in charts
        assert "payment_methods_breakdown" in charts

    # Admin has access to all financial reports (sales, tax-gst, profit-loss)
    admin_token = get_auth_token(client, "admin", "admin123")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    for report_path in ("/api/v1/reports/sales", "/api/v1/reports/tax-gst", "/api/v1/reports/profit-loss"):
        res = client.get(report_path, headers=admin_headers)
        assert res.status_code == 200, f"admin failed to access {report_path}: {res.text}"

    # Waiter and Chef cannot access desktop dashboard or financial reports
    for username, password in [("waiter1", "waiter123"), ("chef1", "chef123")]:
        token = get_auth_token(client, username, password)
        headers = {"Authorization": f"Bearer {token}"}
        assert client.get("/api/v1/dashboard/metrics", headers=headers).status_code == 403
        assert client.get("/api/v1/reports/profit-loss", headers=headers).status_code == 403

