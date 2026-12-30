from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
)
from sqlalchemy.orm import relationship

from backend.app.database.session import Base
from backend.app.models.base import BaseModelMixin


class MenuImportJob(Base, BaseModelMixin):
    __tablename__ = "menu_import_jobs"

    uploaded_file_name = Column(String(255), nullable=False)
    file_path = Column(String(500), nullable=False)
    file_size_bytes = Column(BigInteger, default=0, nullable=False)
    processing_status = Column(
        String(30), default="pending", nullable=False, index=True
    )  # pending, processing, ready_for_review, partially_completed, failed, approved, rejected
    total_pages = Column(Integer, default=0, nullable=False)
    processed_pages = Column(Integer, default=0, nullable=False)
    tax_rate_percent = Column(Float, default=5.0, nullable=False)
    kitchen_station_id = Column(String(36), ForeignKey("kitchen_stations.id"), nullable=True)
    ocr_languages = Column(String(100), default="eng", nullable=False)
    error_message = Column(Text, nullable=True)
    created_by = Column(String(36), ForeignKey("users.id"), nullable=True)
    completed_at = Column(DateTime, nullable=True)
    retention_expires_at = Column(DateTime, nullable=True)

    pages = relationship(
        "MenuImportPage",
        back_populates="job",
        cascade="all, delete-orphan",
        order_by="MenuImportPage.page_number",
    )
    categories = relationship(
        "MenuImportCategory",
        back_populates="job",
        cascade="all, delete-orphan",
        order_by="MenuImportCategory.display_order",
    )
    items = relationship(
        "MenuImportItem",
        back_populates="job",
        cascade="all, delete-orphan",
    )


class MenuImportPage(Base, BaseModelMixin):
    __tablename__ = "menu_import_pages"

    import_job_id = Column(
        String(36), ForeignKey("menu_import_jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    page_number = Column(Integer, nullable=False)
    extraction_method = Column(String(30), default="unknown", nullable=False)  # digital, ocr, hybrid, none
    extraction_status = Column(String(30), default="pending", nullable=False)  # pending, completed, failed, skipped
    ocr_confidence = Column(Float, nullable=True)
    raw_text_length = Column(Integer, default=0, nullable=False)
    error_message = Column(Text, nullable=True)

    job = relationship("MenuImportJob", back_populates="pages")


class MenuImportCategory(Base, BaseModelMixin):
    __tablename__ = "menu_import_categories"

    import_job_id = Column(
        String(36), ForeignKey("menu_import_jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    category_name = Column(String(150), nullable=False)
    confidence = Column(Float, default=0.0, nullable=False)
    source_page = Column(Integer, default=1, nullable=False)
    display_order = Column(Integer, default=0, nullable=False)
    is_unclassified = Column(Boolean, default=False, nullable=False)
    duplicate_of_id = Column(String(36), nullable=True)
    is_deleted = Column(Boolean, default=False, nullable=False)

    job = relationship("MenuImportJob", back_populates="categories")
    items = relationship(
        "MenuImportItem",
        back_populates="category",
        cascade="all, delete-orphan",
    )


class MenuImportItem(Base, BaseModelMixin):
    __tablename__ = "menu_import_items"

    import_job_id = Column(
        String(36), ForeignKey("menu_import_jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    category_id = Column(
        String(36), ForeignKey("menu_import_categories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kitchen_station_id = Column(String(36), ForeignKey("kitchen_stations.id"), nullable=True)
    item_name = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    price = Column(Float, nullable=True)  # Display price in INR (None if missing)
    price_paise = Column(BigInteger, nullable=True)
    confidence = Column(Float, default=0.0, nullable=False)
    name_confidence = Column(Float, default=0.0, nullable=False)
    price_confidence = Column(Float, default=0.0, nullable=False)
    category_confidence = Column(Float, default=0.0, nullable=False)
    source_page = Column(Integer, default=1, nullable=False)
    review_status = Column(
        String(30), default="pending", nullable=False
    )  # pending, needs_review, approved, rejected, merged
    is_veg = Column(Boolean, nullable=True)
    spice_level = Column(String(30), nullable=True)
    serving_size = Column(String(50), nullable=True)
    item_code = Column(String(40), nullable=True)
    validation_flags = Column(JSON, default=list, nullable=False)
    duplicate_group_id = Column(String(36), nullable=True)
    duplicate_of_item_id = Column(String(36), nullable=True)
    is_selected = Column(Boolean, default=True, nullable=False)
    is_deleted = Column(Boolean, default=False, nullable=False)
    approved_menu_item_id = Column(String(36), nullable=True)

    job = relationship("MenuImportJob", back_populates="items")
    category = relationship("MenuImportCategory", back_populates="items")
    variants = relationship(
        "MenuImportVariant",
        back_populates="item",
        cascade="all, delete-orphan",
    )


class MenuImportVariant(Base, BaseModelMixin):
    __tablename__ = "menu_import_variants"

    import_item_id = Column(
        String(36), ForeignKey("menu_import_items.id", ondelete="CASCADE"), nullable=False, index=True
    )
    variant_name = Column(String(80), nullable=False)
    price = Column(Float, nullable=False)
    price_paise = Column(BigInteger, nullable=False)

    item = relationship("MenuImportItem", back_populates="variants")
