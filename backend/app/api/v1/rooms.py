from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from backend.app.database.session import get_db
from backend.app.models.hotel import Room, RoomCategory, RoomBooking, HotelFloor
from backend.app.schemas.hotel import (
    RoomCategoryCreate, RoomCategoryUpdate, RoomCategoryResponse,
    HotelFloorCreate, HotelFloorResponse,
    RoomCreate, RoomUpdate, RoomResponse, RoomStatusUpdate
)
from backend.app.api.deps import RequireRoles

router = APIRouter(prefix="/rooms", tags=["Rooms"])

@router.get("/categories", response_model=List[RoomCategoryResponse])
def get_room_categories(db: Session = Depends(get_db)):
    return db.query(RoomCategory).all()

@router.post("/categories", response_model=RoomCategoryResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def create_room_category(payload: RoomCategoryCreate, db: Session = Depends(get_db)):
    clean_code = payload.code.strip().upper()
    clean_name = payload.name.strip()
    if not clean_name or not clean_code:
        raise HTTPException(status_code=400, detail="Category name and code are required")
    existing = db.query(RoomCategory).filter(RoomCategory.code == clean_code).first()
    if existing:
        raise HTTPException(status_code=400, detail=f"Category code '{clean_code}' already exists")
    data = payload.model_dump()
    data["code"] = clean_code
    data["name"] = clean_name
    cat = RoomCategory(**data)
    db.add(cat)
    db.commit()
    db.refresh(cat)
    return cat


@router.patch("/categories/{category_id}", response_model=RoomCategoryResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def update_room_category(category_id: str, payload: RoomCategoryUpdate, db: Session = Depends(get_db)):
    cat = db.query(RoomCategory).filter(RoomCategory.id == category_id).first()
    if not cat:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room category not found")
    if payload.name is not None:
        cat.name = payload.name.strip()
    if payload.description is not None:
        cat.description = payload.description
    if payload.base_price_paise is not None:
        cat.base_price_paise = payload.base_price_paise
    if payload.tax_rate_percent is not None:
        cat.tax_rate_percent = payload.tax_rate_percent
    db.commit()
    db.refresh(cat)
    return cat


@router.delete("/categories/{category_id}", dependencies=[Depends(RequireRoles(["admin"]))])
def delete_room_category(category_id: str, db: Session = Depends(get_db)):
    cat = db.query(RoomCategory).filter(RoomCategory.id == category_id).first()
    if not cat:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room category not found")
    room_count = db.query(Room).filter(Room.category_id == category_id).count()
    if room_count > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot remove '{cat.name}' because {room_count} room(s) still use this category. Reassign or remove those rooms first."
        )
    db.delete(cat)
    db.commit()
    return {"message": f"Room category '{cat.name}' removed"}


@router.get("/floors", response_model=List[HotelFloorResponse])
def get_hotel_floors(db: Session = Depends(get_db)):
    stored_floors = {f.floor_number: f for f in db.query(HotelFloor).all()}
    rooms = db.query(Room).all()
    room_counts = {}
    for r in rooms:
        room_counts[r.floor] = room_counts.get(r.floor, 0) + 1

    all_numbers = sorted(set(stored_floors.keys()) | set(room_counts.keys()))
    return [
        HotelFloorResponse(
            floor_number=num,
            label=stored_floors[num].label if num in stored_floors else None,
            room_count=room_counts.get(num, 0),
        )
        for num in all_numbers
    ]


@router.post("/floors", response_model=HotelFloorResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def create_hotel_floor(payload: HotelFloorCreate, db: Session = Depends(get_db)):
    existing_floor = db.query(HotelFloor).filter(HotelFloor.floor_number == payload.floor_number).first()
    existing_room = db.query(Room).filter(Room.floor == payload.floor_number).first()
    if existing_floor or existing_room:
        raise HTTPException(status_code=400, detail=f"Floor {payload.floor_number} already exists")
    floor = HotelFloor(
        floor_number=payload.floor_number,
        label=payload.label.strip() if payload.label and payload.label.strip() else None,
    )
    db.add(floor)
    db.commit()
    db.refresh(floor)
    return HotelFloorResponse(floor_number=floor.floor_number, label=floor.label, room_count=0)


@router.delete("/floors/{floor_number}", dependencies=[Depends(RequireRoles(["admin"]))])
def delete_hotel_floor(floor_number: int, db: Session = Depends(get_db)):
    room_count = db.query(Room).filter(Room.floor == floor_number).count()
    if room_count > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot remove Floor {floor_number} because {room_count} room(s) still exist on this floor. Remove those rooms first."
        )
    floor = db.query(HotelFloor).filter(HotelFloor.floor_number == floor_number).first()
    if not floor:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Floor {floor_number} not found")
    db.delete(floor)
    db.commit()
    return {"message": f"Floor {floor_number} removed"}

@router.get("/", response_model=List[RoomResponse])
def list_rooms(
    floor: Optional[int] = None,
    status: Optional[str] = None,
    category_id: Optional[str] = None,
    db: Session = Depends(get_db)
):
    query = db.query(Room)
    if floor is not None:
        query = query.filter(Room.floor == floor)
    if status:
        query = query.filter(Room.status == status)
    if category_id:
        query = query.filter(Room.category_id == category_id)
    return query.order_by(Room.room_number).all()

@router.post("/", response_model=RoomResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def create_room(payload: RoomCreate, db: Session = Depends(get_db)):
    existing = db.query(Room).filter(Room.room_number == payload.room_number).first()
    if existing:
        raise HTTPException(status_code=400, detail=f"Room {payload.room_number} already exists")
    room = Room(**payload.model_dump())
    db.add(room)
    db.commit()
    db.refresh(room)
    return room


@router.patch("/{room_id}", response_model=RoomResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def update_room(room_id: str, payload: RoomUpdate, db: Session = Depends(get_db)):
    room = db.query(Room).filter(Room.id == room_id).first()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room not found")

    if payload.category_id is not None:
        cat = db.query(RoomCategory).filter(RoomCategory.id == payload.category_id).first()
        if not cat:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room category not found")
        room.category_id = payload.category_id
    if payload.floor is not None:
        room.floor = payload.floor
    if payload.notes is not None:
        room.notes = payload.notes or None

    db.commit()
    db.refresh(room)
    return room


@router.delete("/{room_id}", dependencies=[Depends(RequireRoles(["admin"]))])
def delete_room(room_id: str, db: Session = Depends(get_db)):
    room = db.query(Room).filter(Room.id == room_id).first()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room not found")

    active_booking = db.query(RoomBooking).filter(
        RoomBooking.room_id == room.id,
        RoomBooking.status == "active",
    ).first()
    if room.status in ("occupied", "reserved") or active_booking:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot remove Room {room.room_number} while it is occupied or has an active booking.",
        )

    has_history = db.query(RoomBooking).filter(RoomBooking.room_id == room.id).first()
    if has_history:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot remove Room {room.room_number} because it has past booking history. Set it to Maintenance instead.",
        )

    room_number = room.room_number
    db.delete(room)
    db.commit()
    return {"message": f"Room {room_number} removed"}

@router.patch("/{room_id}/status", response_model=RoomResponse, dependencies=[Depends(RequireRoles(["receptionist", "admin"]))])
def update_room_status(room_id: str, payload: RoomStatusUpdate, db: Session = Depends(get_db)):
    room = db.query(Room).filter(Room.id == room_id).first()
    if not room:
        raise HTTPException(status_code=404, detail="Room not found")
    room.status = payload.status
    if payload.notes is not None:
        room.notes = payload.notes or None
    db.commit()
    db.refresh(room)
    return room


@router.delete("/{room_id}", dependencies=[Depends(RequireRoles(["admin"]))])
def delete_room(room_id: str, db: Session = Depends(get_db)):
    room = db.query(Room).filter(Room.id == room_id).first()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room not found")

    active_booking = db.query(RoomBooking).filter(
        RoomBooking.room_id == room.id,
        RoomBooking.status == "active",
    ).first()
    if room.status in ("occupied", "reserved") or active_booking:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot remove Room {room.room_number} while it is occupied or has an active booking.",
        )

    has_history = db.query(RoomBooking).filter(RoomBooking.room_id == room.id).first()
    if has_history:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot remove Room {room.room_number} because it has past booking history. Set it to Maintenance instead.",
        )

    room_number = room.room_number
    db.delete(room)
    db.commit()
    return {"message": f"Room {room_number} removed"}
