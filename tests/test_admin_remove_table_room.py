from tests.conftest import get_auth_token


def test_admin_can_remove_table_and_blocks_occupied_or_non_admin(client):
    admin_token = get_auth_token(client, "admin", "admin123")
    waiter_token = get_auth_token(client, "waiter1", "waiter123")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    waiter_headers = {"Authorization": f"Bearer {waiter_token}"}

    # Create a table
    create_res = client.post(
        "/api/v1/tables/",
        json={"table_number": "T-DEL-1", "seating_capacity": 4, "category": "indoor"},
        headers=admin_headers,
    )
    assert create_res.status_code == 200, create_res.text
    table_id = create_res.json()["id"]

    # Non-admin cannot delete
    forbidden_res = client.delete(f"/api/v1/tables/{table_id}", headers=waiter_headers)
    assert forbidden_res.status_code == 403

    # Occupied table cannot be deleted
    patch_res = client.patch(
        f"/api/v1/tables/{table_id}/status?status=occupied",
        headers=admin_headers,
    )
    assert patch_res.status_code == 200
    occupied_del = client.delete(f"/api/v1/tables/{table_id}", headers=admin_headers)
    assert occupied_del.status_code == 409

    # Mark available again and delete
    client.patch(f"/api/v1/tables/{table_id}/status?status=available", headers=admin_headers)
    del_res = client.delete(f"/api/v1/tables/{table_id}", headers=admin_headers)
    assert del_res.status_code == 200, del_res.text

    # Verify table is gone
    tables = client.get("/api/v1/tables/").json()
    assert all(t["id"] != table_id for t in tables)


def test_admin_can_edit_table_capacity_and_blocks_non_admin_or_invalid(client):
    admin_token = get_auth_token(client, "admin", "admin123")
    waiter_token = get_auth_token(client, "waiter1", "waiter123")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    waiter_headers = {"Authorization": f"Bearer {waiter_token}"}

    create_res = client.post(
        "/api/v1/tables/",
        json={"table_number": "T-CAP-1", "seating_capacity": 4, "category": "indoor"},
        headers=admin_headers,
    )
    assert create_res.status_code == 200, create_res.text
    table_id = create_res.json()["id"]

    # Non-admin cannot edit capacity
    forbidden_res = client.patch(
        f"/api/v1/tables/{table_id}/capacity",
        json={"seating_capacity": 6},
        headers=waiter_headers,
    )
    assert forbidden_res.status_code == 403

    # Invalid capacity rejected
    invalid_res = client.patch(
        f"/api/v1/tables/{table_id}/capacity",
        json={"seating_capacity": 0},
        headers=admin_headers,
    )
    assert invalid_res.status_code == 422

    # Admin updates capacity successfully
    upd_res = client.patch(
        f"/api/v1/tables/{table_id}/capacity",
        json={"seating_capacity": 8},
        headers=admin_headers,
    )
    assert upd_res.status_code == 200, upd_res.text
    assert upd_res.json()["seating_capacity"] == 8

    tables = client.get("/api/v1/tables/").json()
    matched = [t for t in tables if t["id"] == table_id]
    assert len(matched) == 1
    assert matched[0]["seating_capacity"] == 8

    # Clean up
    client.delete(f"/api/v1/tables/{table_id}", headers=admin_headers)


def test_frontend_remove_table_assets_served(client):
    app_js = client.get("/js/app.js")
    assert app_js.status_code == 200
    assert "confirmRemoveTable" in app_js.text
    assert "showEditTableCapacityModal" in app_js.text

    api_js = client.get("/js/api.js")
    assert api_js.status_code == 200
    assert "deleteTable" in api_js.text
    assert "updateTableCapacity" in api_js.text


def test_occupied_table_returns_occupied_since_timestamp(client):
    admin_token = get_auth_token(client, "admin", "admin123")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    create_res = client.post(
        "/api/v1/tables/",
        json={"table_number": "T-TIME-1", "seating_capacity": 4, "category": "indoor"},
        headers=admin_headers,
    )
    assert create_res.status_code == 200
    table_id = create_res.json()["id"]

    # Available table has no occupied_since / occupied_seconds
    tables = client.get("/api/v1/tables/").json()
    t_avail = next(t for t in tables if t["id"] == table_id)
    assert t_avail["occupied_since"] is None
    assert t_avail["occupied_seconds"] is None

    # Occupied table returns occupied_since and starts near 0 seconds
    client.patch(f"/api/v1/tables/{table_id}/status?status=occupied", headers=admin_headers)
    tables = client.get("/api/v1/tables/").json()
    t_occ = next(t for t in tables if t["id"] == table_id)
    assert t_occ["occupied_since"] is not None
    assert t_occ["occupied_seconds"] is not None
    assert 0 <= t_occ["occupied_seconds"] < 60

    # Waiting bill continues timer without resetting
    client.patch(f"/api/v1/tables/{table_id}/status?status=waiting_bill", headers=admin_headers)
    tables = client.get("/api/v1/tables/").json()
    t_wait = next(t for t in tables if t["id"] == table_id)
    assert t_wait["occupied_since"] == t_occ["occupied_since"]

    # Clean up (available resets timer)
    client.patch(f"/api/v1/tables/{table_id}/status?status=available", headers=admin_headers)
    tables = client.get("/api/v1/tables/").json()
    t_reset = next(t for t in tables if t["id"] == table_id)
    assert t_reset["occupied_since"] is None
    assert t_reset["occupied_seconds"] is None
    client.delete(f"/api/v1/tables/{table_id}", headers=admin_headers)
