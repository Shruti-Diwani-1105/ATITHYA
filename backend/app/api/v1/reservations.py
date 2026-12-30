from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from backend.app.database.session import get_db
from backend.app.models.hotel import Customer
from backend.app.schemas.hotel import CustomerResponse
from backend.app.api.deps import RequireRoles

router = APIRouter(prefix="/reservations", tags=["Customer Directory"])


@router.get("/customers", response_model=List[CustomerResponse], dependencies=[Depends(RequireRoles(["admin"]))])
def list_customers(db: Session = Depends(get_db)):
    return db.query(Customer).order_by(Customer.name.asc()).all()


class AdminCustomerUpdateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=150)
    phone: str = Field(..., min_length=1, max_length=25)
    email: Optional[str] = Field(default=None, max_length=150)
    customer_type: str = Field(default="regular", max_length=50)
    id_proof_type: Optional[str] = Field(default=None, max_length=50)
    id_proof_number: Optional[str] = Field(default=None, max_length=100)
    gstin: Optional[str] = Field(default=None, max_length=50)


@router.put("/customers/{customer_id}", response_model=CustomerResponse, dependencies=[Depends(RequireRoles(["admin"]))])
def update_customer(customer_id: str, payload: AdminCustomerUpdateRequest, db: Session = Depends(get_db)):
    customer = db.query(Customer).filter(Customer.id == customer_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found.")

    name = payload.name.strip()
    phone = payload.phone.strip()
    if not name or not phone:
        raise HTTPException(status_code=400, detail="Customer name and phone are required.")

    customer.name = name
    customer.phone = phone
    customer.email = payload.email.strip() if payload.email and payload.email.strip() else None
    customer.customer_type = (payload.customer_type or "regular").strip().lower()
    customer.id_proof_type = payload.id_proof_type.strip() if payload.id_proof_type and payload.id_proof_type.strip() else None
    customer.id_proof_number = payload.id_proof_number.strip() if payload.id_proof_number and payload.id_proof_number.strip() else None
    customer.gstin = payload.gstin.strip().upper() if payload.gstin and payload.gstin.strip() else None

    db.commit()
    db.refresh(customer)
    return customer


@router.delete("/customers/{customer_id}", dependencies=[Depends(RequireRoles(["admin"]))])
def delete_customer(customer_id: str, db: Session = Depends(get_db)):
    customer = db.query(Customer).filter(Customer.id == customer_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found.")

    try:
        db.delete(customer)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Cannot remove customer with existing invoices or payments.",
        )

    return {"message": f"Removed customer '{customer.name}'."}
