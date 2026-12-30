from collections import deque
from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from backend.app.database.session import get_db
from backend.app.models.kitchen import KitchenOrderItem, KitchenStation
from backend.app.models.restaurant import Order, OrderItem
from backend.app.models.user import Role, User
from backend.app.api.deps import get_current_user, RequireRoles
from backend.app.sockets.connection_manager import manager

router = APIRouter(prefix="/kitchen", tags=["Kitchen Display System (KDS)"])
_recent_chef_messages: deque = deque(maxlen=25)


class ChefMessageIn(BaseModel):
    message: str = Field(..., min_length=1, max_length=500)
    priority: str = Field(default="normal")

@router.get("/stations")
def list_stations(db: Session = Depends(get_db)):
    return db.query(KitchenStation).filter(KitchenStation.is_active == True).all()

@router.get("/orders")
def get_kitchen_tickets(
    station_id: Optional[str] = None,
    status: Optional[str] = None,
    db: Session = Depends(get_db),
    _role=Depends(RequireRoles(["chef", "admin"]))
):
    query = db.query(KitchenOrderItem).join(OrderItem).join(Order)
    if station_id:
        query = query.filter(KitchenOrderItem.kitchen_station_id == station_id)
    if status:
        query = query.filter(KitchenOrderItem.status == status)
    else:
        # Default: show active non-ready items
        query = query.filter(KitchenOrderItem.status.in_(["new", "accepted", "preparing"]))

    items = query.order_by(Order.created_at.asc()).all()
    tickets = []
    for ki in items:
        oi = ki.order_item
        ord_obj = oi.order
        tickets.append({
            "kitchen_item_id": ki.id,
            "order_id": ord_obj.id,
            "order_number": ord_obj.order_number,
            "order_type": ord_obj.order_type,
            "table_number": ord_obj.table.table_number if ord_obj.table else None,
            "room_number": None,
            "waiter_name": ord_obj.waiter.full_name if ord_obj.waiter else "Waiter",
            "food_item_name": oi.menu_item.name if oi.menu_item else "Item",
            "quantity": oi.quantity,
            "cooking_notes": oi.cooking_notes,
            "special_instructions": ord_obj.special_instructions,
            "station_name": ki.kitchen_station.name if ki.kitchen_station else "Kitchen",
            "status": ki.status,
            "created_at": ord_obj.created_at,
            "accepted_at": ki.accepted_at
        })
    return tickets

@router.patch("/items/{kitchen_item_id}/status")
async def update_kitchen_item_status(
    kitchen_item_id: str,
    status: str,  # accepted, preparing, ready
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    ki = db.query(KitchenOrderItem).filter(KitchenOrderItem.id == kitchen_item_id).first()
    if not ki:
        raise HTTPException(status_code=404, detail="Kitchen item not found")

    ki.status = status
    ki.chef_id = current_user.id
    now = datetime.now(timezone.utc)

    if status == "accepted" and not ki.accepted_at:
        ki.accepted_at = now
    elif status == "ready":
        ki.ready_at = now

    # Also update the parent OrderItem status
    ki.order_item.item_status = status

    # Check if ALL items in the parent Order are ready
    order = ki.order_item.order
    all_order_items = db.query(OrderItem).filter(OrderItem.order_id == order.id).all()
    all_ready = all(itm.item_status == "ready" for itm in all_order_items)
    food_item_name = ki.order_item.menu_item.name if ki.order_item and ki.order_item.menu_item else "Dish"
    table_number = order.table.table_number if order.table else None
    room_number = None

    if all_ready:
        order.status = "ready"
        db.commit()

        # Emit ORDER_READY notification to Waiter Mobile!
        ready_payload = {
            "order_id": order.id,
            "order_number": order.order_number,
            "order_item_id": ki.order_item.id,
            "kitchen_item_id": ki.id,
            "food_item_name": food_item_name,
            "quantity": ki.order_item.quantity,
            "table_number": table_number,
            "room_number": room_number,
            "waiter_id": order.waiter_id,
            "status": "ready",
            "all_order_items_ready": True,
            "message": f"{food_item_name} is ready!",
        }
        await manager.broadcast("ORDER_READY", ready_payload, channel="orders")
    else:
        db.commit()
        if status == "ready":
            await manager.broadcast("DISH_READY", {
                "order_id": order.id,
                "order_number": order.order_number,
                "order_item_id": ki.order_item.id,
                "kitchen_item_id": ki.id,
                "food_item_name": food_item_name,
                "quantity": ki.order_item.quantity,
                "table_number": table_number,
                "room_number": room_number,
                "waiter_id": order.waiter_id,
                "status": "ready",
                "all_order_items_ready": False,
                "message": f"{food_item_name} is ready!",
            }, channel="orders")

    # Broadcast item status change
    await manager.broadcast("KITCHEN_ITEM_UPDATED", {
        "kitchen_item_id": ki.id,
        "order_item_id": ki.order_item.id,
        "new_status": status,
        "order_id": order.id,
        "order_number": order.order_number,
        "food_item_name": food_item_name,
        "quantity": ki.order_item.quantity,
        "table_number": table_number,
        "room_number": room_number,
        "waiter_id": order.waiter_id,
        "all_order_items_ready": all_ready,
    }, channel="kitchen")

    return {
        "message": f"{food_item_name} is ready!" if status == "ready" else f"Item status updated to {status}",
        "food_item_name": food_item_name,
        "order_number": order.order_number,
        "all_order_items_ready": all_ready
    }


@router.get("/messages")
def get_chef_messages(
    _role=Depends(RequireRoles(["chef", "waiter", "receptionist", "cashier", "admin"]))
):
    """Return recent announcements sent to all chefs."""
    return list(_recent_chef_messages)


async def send_chef_announcement(
    db: Session,
    message: str,
    sender: User,
    priority: str = "normal",
    order_number: Optional[str] = None,
) -> dict:
    """Record and broadcast a real-time announcement to every active/connected Chef."""
    text = message.strip()
    normalized_priority = priority.lower().strip()
    if normalized_priority not in {"normal", "urgent"}:
        normalized_priority = "normal"

    active_chefs = (
        db.query(User)
        .join(Role, User.role_id == Role.id)
        .filter(Role.name == "chef", User.is_active == True)
        .all()
    )

    event_data = {
        "id": f"chef-msg-{int(datetime.now(timezone.utc).timestamp() * 1000)}",
        "message": text,
        "priority": normalized_priority,
        "order_number": order_number,
        "sender_id": sender.id,
        "sender_name": sender.full_name,
        "sender_role": sender.role.name if sender.role else "staff",
        "sent_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "target_chefs": [
            {"id": c.id, "username": c.username, "full_name": c.full_name}
            for c in active_chefs
        ],
        "total_chefs": len(active_chefs),
    }

    _recent_chef_messages.appendleft(event_data)
    delivered_sockets = await manager.broadcast_to_role(
        "CHEF_ANNOUNCEMENT",
        event_data,
        target_roles=["chef"],
        channel="kitchen",
    )

    return {
        "status": "sent",
        "delivered_connections": delivered_sockets,
        "total_chefs": len(active_chefs),
        **event_data,
    }


@router.post("/broadcast-message")
async def broadcast_message_to_all_chefs(
    payload: ChefMessageIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(RequireRoles(["admin", "waiter", "receptionist", "cashier", "chef"]))
):
    """Broadcast a real-time announcement to every active/connected Chef."""
    text = payload.message.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    return await send_chef_announcement(
        db=db,
        message=text,
        sender=current_user,
        priority=payload.priority,
    )
