import json
import shutil
import subprocess
from sqlalchemy import inspect

from tests.conftest import get_auth_token


def test_receptionist_panel_serves_room_only_navigation(client):
    app_js = client.get("/js/app.js")
    assert app_js.status_code == 200
    assert "isReceptionist" not in app_js.text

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
    getElementById: () => null,
    querySelectorAll: () => []
  },
  ApiClient: { getUser: () => ({}), getToken: () => null }
};
vm.createContext(context);
vm.runInContext(code + "\nthis.__App = App;", context);
const App = context.__App;

App.currentUser = { role: "admin", user_id: "u2", full_name: "Rajesh Sharma" };
const adminNav = App.getNavItems().map((x) => x.id);
const roomModulesAllowed = ["rooms", "room-bookings", "room-status", "room-bills"].map((m) => App.isModuleAllowed(m));

console.log(JSON.stringify({ adminNav, roomModulesAllowed }));
"""
        proc = subprocess.run([node_bin, "-e", probe_script], capture_output=True, text=True, encoding="utf-8", check=True)
        parsed = json.loads(proc.stdout.strip())
        assert parsed["roomModulesAllowed"] == [False, False, False, False]
        assert "rooms" not in parsed["adminNav"]
        assert "upi-settings" not in parsed["adminNav"]
        assert parsed["adminNav"] == [
            "dashboard", "orders", "tables", "menu", "billing", "inventory", "reports",
            "users-customers", "database-config", "data-backups", "admin-credentials",
        ]


def test_room_tables_removed_from_database_and_api(client):
    from backend.app.database.session import engine

    table_names = set(inspect(engine).get_table_names())
    for removed in ("rooms", "room_categories", "hotel_floors", "room_bookings", "room_charges"):
        assert removed not in table_names

    admin_token = get_auth_token(client, "admin", "admin123")
    headers = {"Authorization": f"Bearer {admin_token}"}
    assert client.get("/api/v1/rooms/", headers=headers).status_code == 404
    assert client.get("/api/v1/reservations/active", headers=headers).status_code == 404
