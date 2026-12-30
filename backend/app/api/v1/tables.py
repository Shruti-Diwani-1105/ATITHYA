from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from backend.app.database.session import get_db
from backend.app.models.restaurant import Table, Order
from backend.app.schemas.restaurant import TableCreate, TableCapacityUpdate, TableResponse
from backend.app.api.deps import RequireRoles

router = APIRouter(prefix="/tables", tags=["Tables & Floor Plan"])

@router.get("/", response_model=List[TableResponse])
def list_tables(category: Optional[str] = None, status: Optional[str] = None, db: Session = Depends(get_db)):
    query = db.query(Table)
    if category:
        query = query.filter(Table.category == category)
    if status:
        query = query.filter(Table.status == status)
    
    tables = query.order_by(Table.table_number).all()
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    results = []
    for t in tables:
        # Check active order
        active_order = db.query(Order).filter(
            Order.table_id == t.id,
            Order.status.in_(["new", "accepted", "preparing", "ready", "served"])
        ).order_by(Order.created_at.asc()).first()

        occupied_since = None
        occupied_seconds = None
        if t.status in ("occupied", "waiting_bill"):
            raw_dt = t.occupied_since or (active_order.created_at if active_order else t.updated_at)
            if raw_dt is not None:
                raw_naive = raw_dt.replace(tzinfo=None) if raw_dt.tzinfo is not None else raw_dt
                occupied_seconds = max(0, int((now_utc - raw_naive).total_seconds()))
                occupied_since = raw_naive.replace(tzinfo=timezone.utc)

        results.append(TableResponse(
            id=t.id,
            table_number=t.table_number,
            seating_capacity=t.seating_capacity,
            category=t.category,
            status=t.status,
            assigned_waiter_id=t.assigned_waiter_id,
            active_order_id=active_order.id if active_order else None,
            running_total_paise=active_order.total_paise if active_order else 0,
            occupied_since=occupied_since,
            occupied_seconds=occupied_seconds
        ))
    return results

@router.post("/", response_model=TableResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def create_table(payload: TableCreate, db: Session = Depends(get_db)):
    existing = db.query(Table).filter(Table.table_number == payload.table_number).first()
    if existing:
        raise HTTPException(status_code=400, detail=f"Table {payload.table_number} already exists")
    table = Table(**payload.model_dump())
    db.add(table)
    db.commit()
    db.refresh(table)
    return TableResponse(
        id=table.id,
        table_number=table.table_number,
        seating_capacity=table.seating_capacity,
        category=table.category,
        status=table.status
    )

@router.patch("/{table_id}/status")
def update_table_status(
    table_id: str,
    status: str,
    db: Session = Depends(get_db),
    _role=Depends(RequireRoles(["waiter", "cashier", "admin"]))
):
    table = db.query(Table).filter(Table.id == table_id).first()
    if not table:
        raise HTTPException(status_code=404, detail="Table not found")
    table.status = status
    if status in ("occupied", "waiting_bill"):
        if table.occupied_since is None:
            table.occupied_since = datetime.now(timezone.utc).replace(tzinfo=None)
    elif status == "available":
        table.occupied_since = None
    db.commit()
    return {"message": f"Table {table.table_number} status updated to {status}"}


@router.patch("/{table_id}/capacity", response_model=TableResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def update_table_capacity(
    table_id: str,
    payload: TableCapacityUpdate,
    db: Session = Depends(get_db),
):
    table = db.query(Table).filter(Table.id == table_id).first()
    if not table:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Table not found")

    table.seating_capacity = payload.seating_capacity
    db.commit()
    db.refresh(table)

    active_order = db.query(Order).filter(
        Order.table_id == table.id,
        Order.status.in_(["new", "accepted", "preparing", "ready", "served"]),
    ).first()
    return TableResponse(
        id=table.id,
        table_number=table.table_number,
        seating_capacity=table.seating_capacity,
        category=table.category,
        status=table.status,
        assigned_waiter_id=table.assigned_waiter_id,
        active_order_id=active_order.id if active_order else None,
        running_total_paise=active_order.total_paise if active_order else 0,
    )


@router.delete("/{table_id}", dependencies=[Depends(RequireRoles(["admin"]))])
def delete_table(table_id: str, db: Session = Depends(get_db)):
    table = db.query(Table).filter(Table.id == table_id).first()
    if not table:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Table not found")

    active_order = db.query(Order).filter(
        Order.table_id == table.id,
        Order.status.in_(["new", "accepted", "preparing", "ready", "served"]),
    ).first()
    if table.status in ("occupied", "waiting_bill") or active_order:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot remove table '{table.table_number}' while it is occupied or has active orders.",
        )

    # Detach historical completed/cancelled orders before removing the table
    db.query(Order).filter(Order.table_id == table.id).update(
        {"table_id": None}, synchronize_session=False
    )
    table_number = table.table_number
    db.delete(table)
    db.commit()
    return {"message": f"Table '{table_number}' removed"}
