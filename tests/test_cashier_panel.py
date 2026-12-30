import json
import shutil
import subprocess

from tests.conftest import get_auth_token


def test_cashier_panel_serves_only_billing_inventory_reports_navigation(client):
    app_js = client.get("/js/app.js")
    assert app_js.status_code == 200
    assert "isCashier()" in app_js.text

    node_bin = shutil.which("node")
    if node_bin:
        probe_script = r"""
const fs = require("fs");
const vm = require("vm");
const code = fs.readFileSync("desktop/frontend/js/app.js", "utf8");
const context = {
  window: {
    location: { hash: "", origin: "http://127.0.0.1:8000" },
    addEventListener: () => {}
  },
  document: {
    getElementById: () => ({ innerHTML: "", innerText: "", classList: { add: () => {}, remove: () => {} } }),
    querySelectorAll: () => []
  },
  ApiClient: {
    getUser: () => ({}),
    getToken: () => null,
    getActiveBookings: () => Promise.resolve([]),
    getOrders: () => Promise.resolve([])
  }
};
vm.createContext(context);
vm.runInContext(code + "\nthis.__App = App;", context);
const App = context.__App;

App.currentUser = { role: "cashier", user_id: "u-cashier", full_name: "Suresh Kumar" };
const cashierNav = App.getNavItems();
const cashierResult = {
  isCashier: App.isCashier(),
  defaultModule: App.getDefaultModule(),
  navIds: cashierNav.map((x) => x.id),
  navLabels: cashierNav.map((x) => x.label),
  allowed: ["billing", "inventory", "reports"].map((m) => App.isModuleAllowed(m)),
  blocked: ["dashboard", "orders", "tables", "rooms", "room-bookings", "room-status", "menu"].map((m) => App.isModuleAllowed(m))
};

App.navigate("dashboard");
cashierResult.fallbackActiveModule = App.activeModule;

App.currentUser = { role: "admin", user_id: "u-admin", full_name: "Rajesh Sharma" };
const adminNav = App.getNavItems().map((x) => x.id);

console.log(JSON.stringify({ cashierResult, adminNav }));
"""
        proc = subprocess.run([node_bin, "-e", probe_script], capture_output=True, text=True, encoding="utf-8", check=True)
        parsed = json.loads(proc.stdout.strip())
        cashier_result = parsed["cashierResult"]
        assert cashier_result["isCashier"] is True
        assert cashier_result["defaultModule"] == "billing"
        assert cashier_result["navIds"] == ["billing", "inventory", "reports"]
        assert cashier_result["navLabels"] == ["Billing &amp; Invoices", "Inventory &amp; Stock", "Reports &amp; GST"]
        assert cashier_result["allowed"] == [True, True, True]
        assert cashier_result["blocked"] == [False, False, False, False, False, False, False]
        assert cashier_result["fallbackActiveModule"] == "billing"
        assert parsed["adminNav"] == [
            "dashboard", "orders", "tables", "menu", "billing", "inventory", "reports",
            "users-customers", "database-config", "data-backups", "admin-credentials",
        ]


def test_cashier_has_access_to_billing_inventory_and_reports_endpoints(client):
    cashier_token = get_auth_token(client, "cashier", "cash123")
    headers = {"Authorization": f"Bearer {cashier_token}"}

    # Billing & Invoices section endpoints
    assert client.get("/api/v1/billing/bill-requests", headers=headers).status_code == 200
    assert client.get("/api/v1/orders/?status=served", headers=headers).status_code == 200

    # Inventory & Stock section endpoints
    ing_res = client.get("/api/v1/inventory/ingredients", headers=headers)
    assert ing_res.status_code == 200
    assert client.get("/api/v1/inventory/alerts/low-stock", headers=headers).status_code == 200

    # Reports & GST section endpoints
    for report_path in ("/api/v1/reports/sales", "/api/v1/reports/tax-gst", "/api/v1/reports/profit-loss"):
        res = client.get(report_path, headers=headers)
        assert res.status_code == 200, f"cashier failed to access {report_path}: {res.text}"

    # Cashier still cannot mutate admin-only inventory master data
    create_ing_res = client.post(
        "/api/v1/inventory/ingredients",
        json={"name": "Unauthorized Spice", "unit": "kg", "current_stock_quantity": 1.0, "reorder_level": 0.5, "cost_per_unit_paise": 100},
        headers=headers,
    )
    assert create_ing_res.status_code == 403


def test_desktop_frontend_fixes_and_receipt_tax_labels(client):
    app_js = client.get("/js/app.js").text
    styles_css = client.get("/css/styles.css").text

    assert "updateOrderStatus(" in app_js
    assert "openInvoiceSettlementModal(" in app_js
    assert "ApiClient.recordPayment" in app_js
    assert "table-responsive" in app_js
    assert ".table-responsive" in styles_css
    assert "white-space: nowrap;" in styles_css

    node_bin = shutil.which("node")
    if node_bin:
        probe_script = r"""
const fs = require("fs");
const vm = require("vm");
const code = fs.readFileSync("desktop/frontend/js/app.js", "utf8");
let statusCalls = [];
let navigated = [];
let toasts = [];
const context = {
  window: { location: { hash: "", origin: "http://127.0.0.1:8000" }, addEventListener: () => {} },
  document: { getElementById: () => null, querySelectorAll: () => [] },
  ApiClient: {
    getUser: () => ({}),
    getToken: () => null,
    updateOrderStatus: (id, st) => { statusCalls.push([id, st]); return Promise.resolve({ message: "ok" }); }
  }
};
vm.createContext(context);
vm.runInContext(code + "\nthis.__App = App;", context);
const App = context.__App;
App.activeModule = "orders";
App.showToast = (msg, type) => toasts.push({ msg, type });
App.navigate = (mod) => navigated.push(mod);
Promise.resolve(App.updateOrderStatus("ord-1", "completed")).then(() => {
  console.log(JSON.stringify({ statusCalls, navigated, toasts }));
});
"""
        proc = subprocess.run([node_bin, "-e", probe_script], capture_output=True, text=True, encoding="utf-8", check=True)
        out = json.loads(proc.stdout.strip())
        assert out["statusCalls"] == [["ord-1", "completed"]]
        assert out["navigated"] == ["orders"]
        assert out["toasts"] and out["toasts"][0]["type"] == "success"

    # Verify completing a dine-in order frees its table if no other active orders remain
    cashier_token = get_auth_token(client, "cashier", "cash123")
    waiter_token = get_auth_token(client, "waiter1", "waiter123")
    waiter_headers = {"Authorization": f"Bearer {waiter_token}"}
    tables = client.get("/api/v1/tables/", headers=waiter_headers).json()
    free_table = next(t for t in tables if t["status"] == "available")
    menu_items = client.get("/api/v1/menu/items", headers=waiter_headers).json()
    ord_res = client.post(
        "/api/v1/orders/",
        json={"order_type": "dine_in", "table_id": free_table["id"], "items": [{"menu_item_id": menu_items[0]["id"], "quantity": 1}]},
        headers=waiter_headers,
    )
    assert ord_res.status_code == 200
    ord_id = ord_res.json()["id"]
    comp_res = client.patch(
        f"/api/v1/orders/{ord_id}/status?status=completed",
        headers={"Authorization": f"Bearer {cashier_token}"},
    )
    assert comp_res.status_code == 200
    refreshed_tables = client.get("/api/v1/tables/", headers=waiter_headers).json()
    refreshed_table = next(t for t in refreshed_tables if t["id"] == free_table["id"])
    assert refreshed_table["status"] == "available"


def test_waiter_bill_request_transfers_to_cashier_and_clears_on_invoice(client):
    waiter_token = get_auth_token(client, "waiter1", "waiter123")
    waiter_headers = {"Authorization": f"Bearer {waiter_token}"}
    cashier_token = get_auth_token(client, "cashier", "cash123")
    cashier_headers = {"Authorization": f"Bearer {cashier_token}"}

    # Waiter cannot access cashier bill-requests queue directly
    assert client.get("/api/v1/billing/bill-requests", headers=waiter_headers).status_code == 403

    tables = client.get("/api/v1/tables/", headers=waiter_headers).json()
    free_table = next(t for t in tables if t["status"] == "available")
    menu_items = client.get("/api/v1/menu/items", headers=waiter_headers).json()

    ord_res = client.post(
        "/api/v1/orders/",
        json={
            "order_type": "dine_in",
            "table_id": free_table["id"],
            "items": [{"menu_item_id": menu_items[0]["id"], "quantity": 2}],
        },
        headers=waiter_headers,
    )
    assert ord_res.status_code == 200, ord_res.text
    order = ord_res.json()
    order_id = order["id"]
    assert order["bill_requested"] is False

    # Not yet in cashier bill-requests queue
    before_queue = client.get("/api/v1/billing/bill-requests", headers=cashier_headers).json()
    assert all(o["id"] != order_id for o in before_queue)

    # Connect cashier websocket and have waiter request the bill
    with client.websocket_connect(f"/ws?token={cashier_token}") as cashier_ws:
        req_res = client.post(f"/api/v1/orders/{order_id}/bill-request", headers=waiter_headers)
        assert req_res.status_code == 200, req_res.text
        req_body = req_res.json()
        assert req_body["bill_requested"] is True
        assert req_body["transferred_to_cashier"] is True
        assert req_body["table_status"] == "waiting_bill"

        ws_msg = cashier_ws.receive_json()
        assert ws_msg["event"] == "BILL_REQUESTED"
        assert ws_msg["channel"] == "billing"
        assert ws_msg["data"]["order_id"] == order_id
        assert ws_msg["data"]["table_number"] == free_table["table_number"]
        assert ws_msg["data"]["bill_requested"] is True

    # Order now appears in cashier's transferred bill-requests queue even before being marked served
    after_queue = client.get("/api/v1/billing/bill-requests", headers=cashier_headers).json()
    transferred = next((o for o in after_queue if o["id"] == order_id), None)
    assert transferred is not None
    assert transferred["bill_requested"] is True
    assert transferred["bill_requested_at"] is not None
    assert transferred["bill_requested_by_name"] is not None

    filtered_orders = client.get("/api/v1/orders/?bill_requested=true", headers=cashier_headers).json()
    assert any(o["id"] == order_id for o in filtered_orders)

    updated_table = next(t for t in client.get("/api/v1/tables/", headers=waiter_headers).json() if t["id"] == free_table["id"])
    assert updated_table["status"] == "waiting_bill"

    # Verify cashier desktop UI renders the transferred bill request and updates badge/banner on BILL_REQUESTED
    node_bin = shutil.which("node")
    if node_bin:
        probe_script = r"""
const fs = require("fs");
const vm = require("vm");
const appCode = fs.readFileSync("desktop/frontend/js/app.js", "utf8");
const transferredOrder = %s;
const elements = {};
function makeEl(id) {
  if (!elements[id]) {
    elements[id] = {
      id,
      innerHTML: "",
      innerText: "",
      textContent: "",
      style: {},
      classList: { add: () => {}, remove: () => {} },
      appendChild: () => {},
      remove: () => {}
    };
  }
  return elements[id];
}
const socketHandlers = {};
const context = {
  window: { location: { hash: "", origin: "http://127.0.0.1:8000" }, addEventListener: () => {} },
  document: {
    getElementById: (id) => makeEl(id),
    querySelectorAll: () => [],
    createElement: () => makeEl("created-" + Math.random())
  },
  setTimeout: () => {},
  socketClient: {
    connect: () => {},
    on: (ev, cb) => { (socketHandlers[ev] = socketHandlers[ev] || []).push(cb); }
  },
  ApiClient: {
    getUser: () => ({ role: "cashier", user_id: "u-cashier", full_name: "Suresh Kumar" }),
    getToken: () => "tok",
    getProfile: () => Promise.resolve({ role: "cashier", id: "u-cashier" }),
    getActiveBookings: () => Promise.resolve([]),
    getBillRequests: () => Promise.resolve([transferredOrder]),
    getOrders: () => Promise.resolve([])
  }
};
vm.createContext(context);
vm.runInContext(appCode + "\nthis.__App = App;", context);
const App = context.__App;
App.currentUser = { role: "cashier", user_id: "u-cashier", full_name: "Suresh Kumar" };
App.renderAppShell();
App.setupSocketListeners();
App.renderBillingView().then(async () => {
  const billingHtml = makeEl("view-content").innerHTML;
  const badgeText = makeEl("billing-requests-badge").textContent;
  const badgeDisplay = makeEl("billing-requests-badge").style.display;

  App.activeModule = "inventory";
  socketHandlers["BILL_REQUESTED"].forEach((cb) => cb({
    order_id: transferredOrder.id,
    order_number: transferredOrder.order_number,
    table_number: transferredOrder.table_number,
    requested_by_name: "Rohan Mehta",
    total_paise: transferredOrder.total_paise
  }));
  const bannerHtml = makeEl("cashier-alert-banner").innerHTML;
  console.log(JSON.stringify({ billingHtml, badgeText, badgeDisplay, bannerHtml }));
});
""" % json.dumps(transferred)
        proc = subprocess.run([node_bin, "-e", probe_script], capture_output=True, text=True, encoding="utf-8", check=True)
        out = json.loads(proc.stdout.strip())
        assert "Transferred Bill Requests from Waiters (1)" in out["billingHtml"]
        assert transferred["order_number"] in out["billingHtml"]
        assert "Settle &amp; Print Bill" in out["billingHtml"]
        assert out["badgeText"] == "1"
        assert out["badgeDisplay"] == "inline-flex"
        assert transferred["order_number"] in out["bannerHtml"]
        assert "Settle Now" in out["bannerHtml"]

    # Cashier settles the transferred bill via invoice generation
    inv_res = client.post(
        "/api/v1/billing/invoices",
        json={"order_id": order_id},
        headers=cashier_headers,
    )
    assert inv_res.status_code == 200, inv_res.text

    # Cleared from pending bill requests and table returns to available
    settled_queue = client.get("/api/v1/billing/bill-requests", headers=cashier_headers).json()
    assert all(o["id"] != order_id for o in settled_queue)

    final_table = next(t for t in client.get("/api/v1/tables/", headers=waiter_headers).json() if t["id"] == free_table["id"])
    assert final_table["status"] == "available"

    # Cannot request bill again on a completed order
    re_req = client.post(f"/api/v1/orders/{order_id}/bill-request", headers=waiter_headers)
    assert re_req.status_code == 400


def test_stored_bills_history_api_and_desktop_ui(client):
    waiter_token = get_auth_token(client, "waiter1", "waiter123")
    waiter_headers = {"Authorization": f"Bearer {waiter_token}"}
    cashier_token = get_auth_token(client, "cashier", "cash123")
    cashier_headers = {"Authorization": f"Bearer {cashier_token}"}

    # Waiter cannot list stored bills
    assert client.get("/api/v1/billing/invoices", headers=waiter_headers).status_code == 403

    # Create and settle a dine-in order so a restaurant bill is stored in DB
    tables = client.get("/api/v1/tables/", headers=waiter_headers).json()
    free_table = next(t for t in tables if t["status"] == "available")
    menu_items = client.get("/api/v1/menu/items", headers=waiter_headers).json()
    ord_res = client.post(
        "/api/v1/orders/",
        json={
            "order_type": "dine_in",
            "table_id": free_table["id"],
            "items": [{"menu_item_id": menu_items[0]["id"], "quantity": 1}],
        },
        headers=waiter_headers,
    )
    assert ord_res.status_code == 200
    ord_data = ord_res.json()

    inv_res = client.post(
        "/api/v1/billing/invoices",
        json={"order_id": ord_data["id"], "notes": "History check bill"},
        headers=cashier_headers,
    )
    assert inv_res.status_code == 200, inv_res.text
    created_inv = inv_res.json()
    assert created_inv["bill_type"] == "restaurant"
    assert created_inv["table_number"] == free_table["table_number"]
    assert created_inv["order_number"] == ord_data["order_number"]
    assert created_inv["payment_status"] == "pending"
    assert len(created_inv["items"]) >= 1

    # Record payment and verify status updates in stored invoice detail
    pay_res = client.post(
        "/api/v1/billing/payments",
        json={
            "invoice_id": created_inv["id"],
            "payment_type": "settlement",
            "payment_method": "upi",
            "amount_paise": created_inv["net_payable_paise"],
            "transaction_reference": "UPI-HIST-001",
        },
        headers=cashier_headers,
    )
    assert pay_res.status_code == 200

    # List stored bills with filters
    all_invoices = client.get("/api/v1/billing/invoices", headers=cashier_headers).json()
    assert any(i["id"] == created_inv["id"] for i in all_invoices)

    filtered_by_num = client.get(
        f"/api/v1/billing/invoices?search={created_inv['invoice_number']}&bill_type=restaurant&payment_status=paid",
        headers=cashier_headers,
    ).json()
    assert len(filtered_by_num) == 1
    assert filtered_by_num[0]["id"] == created_inv["id"]
    assert filtered_by_num[0]["payment_status"] == "paid"
    assert filtered_by_num[0]["balance_amount_paise"] == 0

    # Detail endpoint returns full items and payment history
    detail_res = client.get(f"/api/v1/billing/invoices/{created_inv['id']}", headers=cashier_headers)
    assert detail_res.status_code == 200
    detail = detail_res.json()
    assert detail["invoice_number"] == created_inv["invoice_number"]
    assert len(detail["payments"]) == 1
    assert detail["payments"][0]["transaction_reference"] == "UPI-HIST-001"
    assert detail["payments"][0]["received_by_name"] is not None

    # Unknown invoice returns 404
    assert client.get("/api/v1/billing/invoices/non-existent-id", headers=cashier_headers).status_code == 404

    # Verify desktop UI renders Saved Bills & Invoices History
    node_bin = shutil.which("node")
    if node_bin:
        probe_script = r"""
const fs = require("fs");
const vm = require("vm");
const appCode = fs.readFileSync("desktop/frontend/js/app.js", "utf8");
const savedInv = %s;
const elements = {};
function makeEl(id) {
  if (!elements[id]) {
    elements[id] = {
      id,
      innerHTML: "",
      innerText: "",
      textContent: "",
      style: {},
      classList: { add: () => {}, remove: () => {} },
      appendChild: () => {},
      remove: () => {}
    };
  }
  return elements[id];
}
const context = {
  window: { location: { hash: "", origin: "http://127.0.0.1:8000" }, addEventListener: () => {} },
  document: {
    getElementById: (id) => makeEl(id),
    querySelectorAll: () => [],
    createElement: () => makeEl("created-" + Math.random())
  },
  ApiClient: {
    getUser: () => ({ role: "cashier", user_id: "u-cashier", full_name: "Suresh Kumar" }),
    getToken: () => "tok",
    getActiveBookings: () => Promise.resolve([]),
    getBillRequests: () => Promise.resolve([]),
    getOrders: () => Promise.resolve([]),
    getInvoices: () => Promise.resolve([savedInv])
  }
};
vm.createContext(context);
vm.runInContext(appCode + "\nthis.__App = App;", context);
const App = context.__App;
App.currentUser = { role: "cashier", user_id: "u-cashier", full_name: "Suresh Kumar" };
App.renderBillingView().then(() => {
  const html = makeEl("view-content").innerHTML;
  console.log(JSON.stringify({ html }));
});
""" % json.dumps(detail)
        proc = subprocess.run([node_bin, "-e", probe_script], capture_output=True, text=True, encoding="utf-8", check=True)
        out = json.loads(proc.stdout.strip())
        assert "Saved Food Bills &amp; Invoices History (1)" in out["html"]
        assert detail["invoice_number"] in out["html"]
        assert "View Bill" in out["html"]
        assert "Receipt" in out["html"]
        assert "Active Hotel Room Folios" not in out["html"]
        assert "Hotel Folio" not in out["html"]


def test_cashier_receipt_modal_shows_mark_table_available_and_hides_mark_room_available(client):
    waiter_token = get_auth_token(client, "waiter1", "waiter123")
    waiter_headers = {"Authorization": f"Bearer {waiter_token}"}
    cashier_token = get_auth_token(client, "cashier", "cash123")
    cashier_headers = {"Authorization": f"Bearer {cashier_token}"}

    tables = client.get("/api/v1/tables/", headers=waiter_headers).json()
    free_table = next(t for t in tables if t["status"] == "available")
    menu_items = client.get("/api/v1/menu/items", headers=waiter_headers).json()

    ord_res = client.post(
        "/api/v1/orders/",
        json={
            "order_type": "dine_in",
            "table_id": free_table["id"],
            "items": [{"menu_item_id": menu_items[0]["id"], "quantity": 1}],
        },
        headers=waiter_headers,
    )
    assert ord_res.status_code == 200
    ord_data = ord_res.json()

    preview_res = client.get(f"/api/v1/billing/preview?order_id={ord_data['id']}", headers=cashier_headers)
    assert preview_res.status_code == 200
    assert preview_res.json()["table_id"] == free_table["id"]

    inv_res = client.post(
        "/api/v1/billing/invoices",
        json={"order_id": ord_data["id"]},
        headers=cashier_headers,
    )
    assert inv_res.status_code == 200
    inv_data = inv_res.json()
    assert inv_data["table_id"] == free_table["id"]

    node_bin = shutil.which("node")
    if node_bin:
        probe_script = r"""
const fs = require("fs");
const vm = require("vm");
const appCode = fs.readFileSync("desktop/frontend/js/app.js", "utf8");
const tableInv = %s;
const elements = {};
function makeEl(id) {
  if (!elements[id]) {
    elements[id] = {
      id,
      innerHTML: "",
      innerText: "",
      textContent: "",
      disabled: false,
      style: {},
      classList: { add: () => {}, remove: () => {} },
      appendChild: () => {},
      remove: () => {}
    };
  }
  return elements[id];
}
let tableUpdates = [];
const context = {
  window: { location: { hash: "", origin: "http://127.0.0.1:8000" }, addEventListener: () => {} },
  document: {
    getElementById: (id) => makeEl(id),
    querySelectorAll: () => [],
    createElement: () => makeEl("created-" + Math.random())
  },
  setTimeout: () => {},
  ApiClient: {
    getUser: () => ({ role: "cashier", user_id: "u-cashier", full_name: "Suresh Kumar" }),
    getToken: () => "tok",
    getActiveBookings: () => Promise.resolve([]),
    getBillRequests: () => Promise.resolve([]),
    getOrders: () => Promise.resolve([]),
    getInvoices: () => Promise.resolve([]),
    createInvoice: (payload) => Promise.resolve(payload.room_booking_id
      ? { id: "inv-room", invoice_number: "INV-ROOM", net_payable_paise: 1000 }
      : tableInv),
    recordPayment: () => Promise.resolve({ message: "ok" }),
    getThermalReceiptText: () => Promise.resolve({ receipt_text: "RECEIPT" }),
    updateTableStatus: (id, st) => { tableUpdates.push([id, st]); return Promise.resolve({ message: "ok" }); }
  }
};
vm.createContext(context);
vm.runInContext(appCode + "\nthis.__App = App;", context);
const App = context.__App;
App.currentUser = { role: "cashier", user_id: "u-cashier", full_name: "Suresh Kumar" };
App.activeModule = "billing";
App.navigate = () => {};

(async () => {
  // 1. Room bill in cashier panel must NOT show "Mark Room Available"
  await App.finalizeInvoice(
    { room_booking_id: "bk-1", room_status_after_checkout: "cleaning" },
    { checkoutMode: true, checkoutRoom: { id: "rm-1", number: "101", status: "cleaning" } }
  );
  const roomReceiptHtml = makeEl("modal-container").innerHTML;

  // 2. Table bill in cashier panel MUST show "Mark Table Available" and update table status
  await App.finalizeInvoice(
    { order_id: tableInv.order_id },
    { checkoutMode: false, restaurantTable: { id: tableInv.table_id, number: tableInv.table_number } }
  );
  const tableReceiptHtml = makeEl("modal-container").innerHTML;

  await App.markTableAvailableFromBilling(tableInv.table_id, tableInv.table_number);
  const btnText = makeEl("receipt-mark-table-available-btn").textContent;
  console.log(JSON.stringify({ roomReceiptHtml, tableReceiptHtml, tableUpdates, btnText }));
})();
""" % json.dumps(inv_data)
        proc = subprocess.run([node_bin, "-e", probe_script], capture_output=True, text=True, encoding="utf-8", check=True)
        out = json.loads(proc.stdout.strip())
        assert "Mark Room Available" not in out["roomReceiptHtml"]
        assert "Mark Table Available" not in out["roomReceiptHtml"]
        assert "Mark Table Available" in out["tableReceiptHtml"]
        assert "Mark Room Available" not in out["tableReceiptHtml"]
        assert "markTableAvailableFromBilling" in out["tableReceiptHtml"]
        assert out["tableUpdates"] == [[free_table["id"], "available"]]
        assert out["btnText"] == "✓ Table Available"


def test_thermal_receipt_matches_hotel_white_palace_format(client):
    waiter_token = get_auth_token(client, "waiter1", "waiter123")
    cashier_token = get_auth_token(client, "cashier", "cash123")
    waiter_headers = {"Authorization": f"Bearer {waiter_token}"}
    cashier_headers = {"Authorization": f"Bearer {cashier_token}"}

    tables = client.get("/api/v1/tables/", headers=waiter_headers).json()
    free_table = next(t for t in tables if t["status"] == "available")
    menu_items = client.get("/api/v1/menu/items", headers=waiter_headers).json()

    order = client.post(
        "/api/v1/orders/",
        json={
            "order_type": "dine_in",
            "table_id": free_table["id"],
            "items": [{"menu_item_id": menu_items[0]["id"], "quantity": 2}],
        },
        headers=waiter_headers,
    ).json()

    inv = client.post(
        "/api/v1/billing/invoices",
        json={"order_id": order["id"]},
        headers=cashier_headers,
    ).json()

    receipt_res = client.get(f"/api/v1/billing/invoices/{inv['id']}/receipt-text", headers=cashier_headers)
    assert receipt_res.status_code == 200
    text = receipt_res.json()["receipt_text"]

    assert "Hotel the white palace" in text
    assert "Village - Dayapar, tehsil- Lakhpat," in text
    assert "Dist - Kutchh Phone:" in text
    assert "GST- 24AARFH6246A1Z1" in text
    assert "FSSAI- 20726013001201" in text
    assert f"Dine In: {free_table['table_number']}" in text
    assert f"Bill No.: {inv['invoice_number']}" in text
    assert "Item" in text and "Qty." in text and "Price" in text and "Amount" in text
    assert "Total Qty: 2" in text
    assert "Sub Total" in text
    assert "CGST@2.5" in text and "2.5%" in text
    assert "SGST@2.5" in text
    assert "Round off" in text
    assert "Grand Total" in text
    assert "Not Paid" in text
    assert "Thanks" in text
