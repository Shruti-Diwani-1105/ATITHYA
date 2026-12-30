from datetime import datetime, timezone
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session
from backend.app.database.session import engine, Base
from backend.app.models.user import Role, User
from backend.app.models.hotel import Customer
from backend.app.models.restaurant import Table, FoodCategory, MenuItem, MenuVariant, Disease, DiseaseMenuRule
from backend.app.models.kitchen import KitchenStation
from backend.app.models.billing import TaxConfiguration
from backend.app.models.inventory import Ingredient
from backend.app.auth.security import get_password_hash


def _drop_room_tables(bind=None):
    """Drop deprecated room-service tables if they still exist in an existing database."""
    target_bind = bind or engine
    inspector = inspect(target_bind)
    existing_tables = set(inspector.get_table_names())
    room_tables = ["room_charges", "room_bookings", "rooms", "room_categories", "hotel_floors"]
    to_drop = [t for t in room_tables if t in existing_tables]
    if not to_drop:
        return
    is_postgres = target_bind.dialect.name == "postgresql"
    with target_bind.begin() as conn:
        for t in to_drop:
            if is_postgres:
                conn.execute(text(f"DROP TABLE IF EXISTS {t} CASCADE"))
            else:
                conn.execute(text(f"DROP TABLE IF EXISTS {t}"))


def _ensure_schema_columns(bind=None):
    """Add new columns to existing tables without requiring a destructive reset."""
    target_bind = bind or engine
    inspector = inspect(target_bind)
    table_names = set(inspector.get_table_names())
    alter_statements = []

    if "tables" in table_names:
        existing_cols = {col["name"] for col in inspector.get_columns("tables")}
        if "occupied_since" not in existing_cols:
            alter_statements.append("ALTER TABLE tables ADD COLUMN occupied_since TIMESTAMP NULL")

    if "orders" in table_names:
        existing_cols = {col["name"] for col in inspector.get_columns("orders")}
        if "bill_requested" not in existing_cols:
            alter_statements.append("ALTER TABLE orders ADD COLUMN bill_requested BOOLEAN NOT NULL DEFAULT FALSE")
        if "bill_requested_at" not in existing_cols:
            alter_statements.append("ALTER TABLE orders ADD COLUMN bill_requested_at TIMESTAMP NULL")
        if "bill_requested_by_id" not in existing_cols:
            alter_statements.append("ALTER TABLE orders ADD COLUMN bill_requested_by_id VARCHAR(36) NULL")

    if "order_items" in table_names and target_bind.dialect.name == "postgresql":
        for col in inspector.get_columns("order_items"):
            if col["name"] == "menu_item_id" and not col.get("nullable", True):
                alter_statements.append("ALTER TABLE order_items ALTER COLUMN menu_item_id DROP NOT NULL")

    if "menu_import_items" in table_names:
        existing_cols = {col["name"] for col in inspector.get_columns("menu_import_items")}
        if "kitchen_station_id" not in existing_cols:
            alter_statements.append("ALTER TABLE menu_import_items ADD COLUMN kitchen_station_id VARCHAR(36) NULL")

    # Clean up unmapped NOT NULL columns without defaults left over on SQLite tables
    if target_bind.dialect.name == "sqlite":
        for tbl_name, table_obj in Base.metadata.tables.items():
            if tbl_name not in table_names:
                continue
            model_col_names = {c.name for c in table_obj.columns}
            indexed_cols = set()
            for idx in inspector.get_indexes(tbl_name):
                indexed_cols.update(idx.get("column_names") or [])
            for col in inspector.get_columns(tbl_name):
                cname = col["name"]
                if (
                    cname not in model_col_names
                    and cname not in indexed_cols
                    and not col.get("nullable", True)
                    and col.get("default") is None
                ):
                    alter_statements.append(f'ALTER TABLE "{tbl_name}" DROP COLUMN "{cname}"')

    if alter_statements:
        with target_bind.begin() as conn:
            for stmt in alter_statements:
                conn.execute(text(stmt))


def init_db(db: Session):
    # Create all tables in database
    bind = db.get_bind() or engine
    _drop_room_tables(bind)
    Base.metadata.create_all(bind=bind)
    _ensure_schema_columns(bind)

    # 1. Seed Roles (5 roles: admin, receptionist, cashier, waiter, chef)
    roles_data = [
        ("admin", "System administration, financial reports, menu, room, table, employee and inventory management", ["*"]),
        ("receptionist", "Guest registration, room reservations, check-in, check-out and room charges", ["rooms.*", "reservations.*", "customers.*"]),
        ("cashier", "Billing, invoices, settlement, payments, receipts, inventory view and GST reports", ["billing.*", "payments.*", "invoices.*", "orders.view", "inventory.view", "reports.view"]),
        ("waiter", "Mobile order entry, table occupancy, food cart submission and bill requests", ["orders.create", "tables.view", "menu.view"]),
        ("chef", "Kitchen display system, order item acceptance and preparation timers", ["kitchen.*", "menu.availability"])
    ]

    existing_roles = {r.name: r for r in db.query(Role).all()}
    roles_dict = {}
    for name, desc, perms in roles_data:
        role = existing_roles.get(name)
        if not role:
            role = Role(name=name, description=desc, permissions=perms)
            db.add(role)
            db.flush()
        else:
            role.description = desc
            role.permissions = perms
        roles_dict[name] = role

    # Remove deprecated roles ('owner', 'manager') if present from an older DB
    obsolete_roles = [r for rname, r in existing_roles.items() if rname not in roles_dict]
    if obsolete_roles:
        obsolete_role_ids = [r.id for r in obsolete_roles]
        obsolete_users = db.query(User).filter(User.role_id.in_(obsolete_role_ids)).all()
        for u in obsolete_users:
            if u.username in ("owner", "manager"):
                # Delete seeded deprecated users if unreferenced; otherwise reassign to admin and deactivate
                has_refs = bool(
                    u.orders_taken or u.invoices_created or u.payments_received or u.shifts
                )
                if not has_refs:
                    db.delete(u)
                else:
                    u.role_id = roles_dict["admin"].id
                    u.is_active = False
            else:
                u.role_id = roles_dict["admin"].id
        db.flush()
        for r in obsolete_roles:
            db.delete(r)
        db.flush()

    # 2. Seed Default Users for all 5 roles
    users_data = [
        ("admin", "admin@gmail.com", "admin123", "Rajesh Sharma (System Admin)", "9876500002", "admin"),
        ("reception", "reception@gmail.com", "hotel123", "Pooja Patel (Head Receptionist)", "9876500004", "receptionist"),
        ("cashier", "cashier@gmail.com", "cash123", "Suresh Kumar (Chief Cashier)", "9876500005", "cashier"),
        ("waiter1", "waiter1@gmail.com", "waiter123", "Rohan Mehta (Senior Waiter)", "9876500006", "waiter"),
        ("chef1", "chef1@gmail.com", "chef123", "Chef Sanjeev Kapoor (Executive Chef)", "9876500007", "chef")
    ]

    all_users = db.query(User).all()
    existing_users = {u.username: u for u in all_users}
    existing_emails = {u.email: u for u in all_users}
    for uname, email, pwd, fname, ph, rname in users_data:
        user = existing_users.get(uname)
        if not user:
            user = User(
                username=uname,
                email=email,
                hashed_password=get_password_hash(pwd),
                full_name=fname,
                phone=ph,
                is_active=True,
                role_id=roles_dict[rname].id
            )
            db.add(user)
        elif user.email != email and user.email.endswith("@grandimperial.com"):
            if email not in existing_emails:
                user.email = email
                existing_emails[email] = user

    # 3. Seed Kitchen Stations
    stations_data = [
        ("Main Kitchen", "MAIN", "Curries, grills, tandoor and hot meals"),
        ("Beverage Counter", "BEV", "Mocktails, coffee, fresh juices and hot beverages"),
        ("Bakery", "BAKE", "Artisanal breads, pizzas and rolls"),
        ("Dessert Counter", "DESSERT", "Ice creams, pastries, puddings and sweets")
    ]
    existing_stations = {s.code: s for s in db.query(KitchenStation).all()}
    station_dict = {}
    for name, code, desc in stations_data:
        st = existing_stations.get(code)
        if not st:
            st = KitchenStation(name=name, code=code, description=desc, is_active=True)
            db.add(st)
            db.flush()
        station_dict[code] = st

    # 4. Seed Restaurant Tables
    tables_seed = [
        ("T-01", 2, "indoor"), ("T-02", 4, "indoor"), ("T-03", 4, "indoor"),
        ("T-04", 6, "indoor"), ("T-05", 2, "outdoor"), ("T-06", 4, "outdoor"),
        ("VIP-01", 8, "vip")
    ]
    existing_tables = {t.table_number: t for t in db.query(Table).all()}
    for tnum, cap, cat in tables_seed:
        if tnum not in existing_tables:
            t = Table(table_number=tnum, seating_capacity=cap, category=cat, status="available")
            db.add(t)

    # 7. Seed Food Categories & Menu Items (only when the catalog has no dishes yet)
    if db.query(MenuItem).count() == 0:
        food_cats = [
            ("Starters", 1, "utensils"),
            ("Main Course", 2, "drumstick-bite"),
            ("Breads & Rice", 3, "bread-slice"),
            ("Beverages", 4, "glass-martini"),
            ("Desserts", 5, "ice-cream")
        ]
        existing_food_cats = {fc.name: fc for fc in db.query(FoodCategory).all()}
        fcat_dict = {}
        for name, order, icon in food_cats:
            fc = existing_food_cats.get(name)
            if not fc:
                fc = FoodCategory(name=name, display_order=order, icon=icon, is_active=True)
                db.add(fc)
                db.flush()
            fcat_dict[name] = fc

        menu_seed = [
            ("Paneer Tikka Angara", "STAR-01", "Cottage cheese marinated in royal spices & roasted in clay tandoor", 32000, "Starters", "MAIN", True),
            ("Dal Makhani Bukhara", "MAIN-01", "Black lentils slow-cooked overnight with churned butter and cream", 36000, "Main Course", "MAIN", True),
            ("Paneer Butter Masala", "MAIN-03", "Cubes of fresh paneer in aromatic tomato cashew nut gravy", 38000, "Main Course", "MAIN", True),
            ("Butter Garlic Naan", "BRD-01", "Crisp refined flour bread baked in tandoor with roasted garlic", 9000, "Breads & Rice", "MAIN", True),
            ("Dum Dum Biryani", "BRD-02", "Long grain basmati rice layered with fragrant saffron spices", 45000, "Breads & Rice", "MAIN", True),
            ("Woodfired Margherita Pizza", "BAK-01", "Classic Neapolitan crust with san marzano sauce & fresh mozzarella", 49000, "Main Course", "BAKE", True),
            ("Cold Brew Iced Latte", "BEV-01", "Slow-steeped Arabica coffee poured over chilled milk and vanilla", 22000, "Beverages", "BEV", True),
            ("Fresh Royal Mint Mojito", "BEV-02", "Muddled fresh mint leaves, zesty lime and crushed ice", 18000, "Beverages", "BEV", True),
            ("Warm Belgium Brownie Sundae", "DES-01", "Decadent dark chocolate brownie crowned with vanilla gelato", 26000, "Desserts", "DESSERT", True)
        ]

        existing_menu_items = {m.code: m for m in db.query(MenuItem).all()}

        for name, code, desc, price_paise, fcname, stcode, is_veg in menu_seed:
            if code not in existing_menu_items:
                mi = MenuItem(
                    name=name, code=code, description=desc, base_price_paise=price_paise,
                    tax_rate_percent=5.0, is_veg=is_veg, is_available=True,
                    category_id=fcat_dict[fcname].id,
                    kitchen_station_id=station_dict[stcode].id
                )
                db.add(mi)

        db.flush()

    # 7b. Seed initial Disease & Dietary Profiles (only if empty)
    if db.query(Disease).count() == 0:
        menu_by_code = {m.code: m for m in db.query(MenuItem).all()}
        diseases_seed = [
            (
                "Diabetes (Type 2)",
                "high",
                "Manage glycemic load by avoiding refined sugars and high-carb sweet items.",
                "Refined Sugar, Honey, Sweet Syrups, Chocolate Fudge",
                "Prefer grilled proteins, tandoor paneer, and unsweetened beverages.",
                [("STAR-01", "recommended"), ("BEV-01", "recommended"), ("DES-01", "restricted"), ("BEV-02", "restricted")],
            ),
            (
                "Hypertension (High BP)",
                "moderate",
                "Low-sodium meal preparation recommended to control blood pressure.",
                "Excess Salt, Heavy Salted Butter, Pickles",
                "Request light-salt tandoori dishes and fresh lime infusions.",
                [("STAR-01", "recommended"), ("BEV-02", "recommended"), ("MAIN-01", "restricted")],
            ),
            (
                "Lactose Intolerance",
                "moderate",
                "Avoid dairy-heavy gravies, cream, paneer, and milk-based desserts.",
                "Milk, Cream, Paneer, Butter, Cheese, Gelato",
                "Choose dairy-free beverages or request oil-based preparation.",
                [("BEV-02", "recommended"), ("MAIN-03", "restricted"), ("DES-01", "restricted")],
            ),
        ]
        for dname, sev, desc, avoid, rec, rules in diseases_seed:
            dis = Disease(
                name=dname,
                severity_level=sev,
                description=desc,
                avoid_ingredients=avoid,
                recommended_notes=rec,
                is_active=True,
            )
            db.add(dis)
            db.flush()
            for code, rtype in rules:
                if code in menu_by_code:
                    db.add(
                        DiseaseMenuRule(
                            disease_id=dis.id,
                            menu_item_id=menu_by_code[code].id,
                            rule_type=rtype,
                        )
                    )

    # 8. Seed Ingredients for Inventory
    ingredients_seed = [
        ("Fresh Paneer", "kg", 25.0, 5.0, 32000),
        ("Amul Butter", "kg", 40.0, 10.0, 48000),
        ("Heavy Cream", "ltr", 30.0, 8.0, 22000),
        ("Basmati Rice", "kg", 100.0, 20.0, 11000),
        ("Fresh Chicken", "kg", 35.0, 10.0, 24000),
        ("Coffee Beans", "kg", 15.0, 3.0, 85000),
        ("Milk", "ltr", 50.0, 15.0, 6500)
    ]
    existing_ingredients = {i.name: i for i in db.query(Ingredient).all()}
    for iname, unit, qty, reorder, cost in ingredients_seed:
        if iname not in existing_ingredients:
            ing = Ingredient(name=iname, unit=unit, current_stock_quantity=qty, reorder_level=reorder, cost_per_unit_paise=cost)
            db.add(ing)

    # 9. Seed Sample Customer
    cust = db.query(Customer).filter(Customer.phone == "9811122233").first()
    if not cust:
        cust = Customer(
            name="Aditya Singhal",
            phone="9811122233",
            email="aditya.singhal@corp.com",
            customer_type="corporate",
            id_proof_type="Aadhaar",
            id_proof_number="XXXX-XXXX-1234"
        )
        db.add(cust)

    db.commit()
    print("Database initialization and master data seeding completed successfully.")

if __name__ == "__main__":
    from backend.app.database.session import SessionLocal
    db = SessionLocal()
    try:
        init_db(db)
    finally:
        db.close()
