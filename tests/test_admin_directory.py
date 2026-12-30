from pathlib import Path
from tests.conftest import get_auth_token


def test_admin_can_list_users_and_customers(client):
    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}

    users_res = client.get("/api/v1/auth/users", headers=headers)
    assert users_res.status_code == 200
    users = users_res.json()
    assert len(users) >= 5
    usernames = {u["username"] for u in users}
    assert {"admin", "reception", "cashier", "waiter1", "chef1"}.issubset(usernames)
    assert all("hashed_password" not in u for u in users)

    customers_res = client.get("/api/v1/reservations/customers", headers=headers)
    assert customers_res.status_code == 200
    customers = customers_res.json()
    assert isinstance(customers, list)
    assert len(customers) >= 1
    assert {"id", "name", "phone", "customer_type", "outstanding_balance_paise"}.issubset(customers[0].keys())


def test_non_admin_forbidden_from_directory_endpoints(client):
    assert client.get("/api/v1/auth/users").status_code == 401
    assert client.get("/api/v1/reservations/customers").status_code == 401

    for username, password in [
        ("reception", "hotel123"),
        ("cashier", "cash123"),
        ("waiter1", "waiter123"),
        ("chef1", "chef123"),
    ]:
        token = get_auth_token(client, username, password)
        headers = {"Authorization": f"Bearer {token}"}
        assert client.get("/api/v1/auth/users", headers=headers).status_code == 403
        assert client.get("/api/v1/reservations/customers", headers=headers).status_code == 403


def test_admin_panel_serves_users_and_customers_view():
    root = Path(__file__).resolve().parent.parent
    api_js = (root / "desktop" / "frontend" / "js" / "api.js").read_text(encoding="utf-8")
    app_js = (root / "desktop" / "frontend" / "js" / "app.js").read_text(encoding="utf-8")

    assert "getUsers()" in api_js
    assert '"/auth/users"' in api_js
    assert "getCustomers()" in api_js
    assert '"/reservations/customers"' in api_js

    assert "users-customers" in app_js
    assert "renderUsersCustomersView" in app_js
    assert "renderUsersCustomersTables" in app_js
    assert "removeUser" in app_js
    assert "removeCustomer" in app_js
    assert "App.showEditUserModal" not in app_js
    assert "App.showEditCustomerModal" not in app_js


def test_admin_can_edit_and_remove_staff_user(client):
    from backend.app.auth.security import get_password_hash
    from backend.app.database.session import SessionLocal
    from backend.app.models.user import Role, User

    db = SessionLocal()
    try:
        role = db.query(Role).filter(Role.name == "waiter").first()
        temp_user = User(
            username="temp_staff_edit",
            email="temp_staff_edit@smarthotel.local",
            full_name="Temp Staff",
            phone="9999911111",
            hashed_password=get_password_hash("Temp@123"),
            role_id=role.id,
            is_active=True,
        )
        db.add(temp_user)
        db.commit()
        db.refresh(temp_user)
        temp_id = temp_user.id
    finally:
        db.close()

    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}

    # Edit user
    upd = client.put(
        f"/api/v1/auth/users/{temp_id}",
        json={
            "full_name": "Updated Staff Name",
            "username": "temp_staff_updated",
            "email": "temp_staff_updated@smarthotel.local",
            "phone": "9888877777",
            "role": "cashier",
            "is_active": False,
        },
        headers=headers,
    )
    assert upd.status_code == 200, upd.text
    body = upd.json()
    assert body["full_name"] == "Updated Staff Name"
    assert body["role"] == "cashier"
    assert body["is_active"] is False

    # Remove user
    rem = client.delete(f"/api/v1/auth/users/{temp_id}", headers=headers)
    assert rem.status_code == 200, rem.text

    # Verify removed
    users = client.get("/api/v1/auth/users", headers=headers).json()
    assert all(u["id"] != temp_id for u in users)


def test_admin_can_edit_and_remove_customer(client):
    from backend.app.database.session import SessionLocal
    from backend.app.models.hotel import Customer

    db = SessionLocal()
    try:
        cust = Customer(
            name="Temp Guest",
            phone="9111122222",
            email="tempguest@example.com",
            customer_type="regular",
        )
        db.add(cust)
        db.commit()
        db.refresh(cust)
        cust_id = cust.id
    finally:
        db.close()

    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}

    # Edit customer
    upd = client.put(
        f"/api/v1/reservations/customers/{cust_id}",
        json={
            "name": "Temp Guest Updated",
            "phone": "9111133333",
            "email": "updated@example.com",
            "customer_type": "corporate",
            "id_proof_type": "Passport",
            "id_proof_number": "P1234567",
            "gstin": "24AAAAA0000A1Z5",
        },
        headers=headers,
    )
    assert upd.status_code == 200, upd.text
    body = upd.json()
    assert body["name"] == "Temp Guest Updated"
    assert body["customer_type"] == "corporate"
    assert body["gstin"] == "24AAAAA0000A1Z5"

    # Remove customer
    rem = client.delete(f"/api/v1/reservations/customers/{cust_id}", headers=headers)
    assert rem.status_code == 200, rem.text

    customers = client.get("/api/v1/reservations/customers", headers=headers).json()
    assert all(c["id"] != cust_id for c in customers)
