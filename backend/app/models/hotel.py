from sqlalchemy import Column, String, BigInteger, Text
from sqlalchemy.orm import relationship
from backend.app.database.session import Base
from backend.app.models.base import BaseModelMixin


class Customer(Base, BaseModelMixin):
    __tablename__ = "customers"

    name = Column(String(150), nullable=False)
    phone = Column(String(30), nullable=False, index=True)
    email = Column(String(255), nullable=True)
    address = Column(Text, nullable=True)
    id_proof_type = Column(String(50), nullable=True)  # Passport, Aadhaar, Driving License, Voter ID
    id_proof_number = Column(String(100), nullable=True)
    gstin = Column(String(20), nullable=True)
    customer_type = Column(String(50), default="regular")  # regular, corporate, vip
    outstanding_balance_paise = Column(BigInteger, default=0, nullable=False)

    orders = relationship("Order", back_populates="customer")
    invoices = relationship("Invoice", back_populates="customer")
    payments = relationship("Payment", back_populates="customer")
