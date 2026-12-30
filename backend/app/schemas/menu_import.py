from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, Field


class MenuImportVariantSchema(BaseModel):
    id: Optional[str] = None
    variant_name: str
    price: float = Field(..., ge=0)
    price_paise: Optional[int] = None

    class Config:
        from_attributes = True


class MenuImportItemResponse(BaseModel):
    id: str
    category_id: str
    category_name: Optional[str] = None
    kitchen_station_id: Optional[str] = None
    kitchen_station_name: Optional[str] = None
    item_name: str
    description: Optional[str] = None
    price: Optional[float] = None
    price_paise: Optional[int] = None
    confidence: float
    name_confidence: float
    price_confidence: float
    category_confidence: float
    source_page: int
    review_status: str
    is_veg: Optional[bool] = None
    spice_level: Optional[str] = None
    serving_size: Optional[str] = None
    item_code: Optional[str] = None
    validation_flags: List[str] = []
    duplicate_group_id: Optional[str] = None
    duplicate_of_item_id: Optional[str] = None
    is_selected: bool = True
    is_deleted: bool = False
    approved_menu_item_id: Optional[str] = None
    variants: List[MenuImportVariantSchema] = []

    class Config:
        from_attributes = True


class MenuImportCategoryResponse(BaseModel):
    id: str
    category_name: str
    confidence: float
    source_page: int
    display_order: int
    is_unclassified: bool = False
    duplicate_of_id: Optional[str] = None
    is_deleted: bool = False
    items: List[MenuImportItemResponse] = []

    class Config:
        from_attributes = True


class MenuImportPageResponse(BaseModel):
    id: str
    page_number: int
    extraction_method: str
    extraction_status: str
    ocr_confidence: Optional[float] = None
    raw_text_length: int = 0
    error_message: Optional[str] = None

    class Config:
        from_attributes = True


class MenuImportJobResponse(BaseModel):
    id: str
    uploaded_file_name: str
    file_size_bytes: int
    processing_status: str
    total_pages: int
    processed_pages: int
    completed_pages: int = 0
    processing_pages: List[int] = []
    digital_pages: int = 0
    ocr_pages: int = 0
    failed_pages: int = 0
    items_extracted_so_far: int = 0
    current_stage: str = "pending"
    processing_time_ms: Optional[int] = None
    auto_imported: bool = False
    saved_items_count: int = 0
    categories_created_count: int = 0
    duplicate_skipped_count: int = 0
    missing_price_count: int = 0
    needs_category_count: int = 0
    possible_duplicate_count: int = 0
    unresolved_items_count: int = 0
    parser_engine: str = "hybrid_local"
    fallback_reason: Optional[str] = None
    tax_rate_percent: float
    kitchen_station_id: Optional[str] = None
    ocr_languages: str
    error_message: Optional[str] = None
    created_by: Optional[str] = None
    created_at: datetime
    completed_at: Optional[datetime] = None
    pages: List[MenuImportPageResponse] = []

    class Config:
        from_attributes = True


class MenuImportPreviewSummary(BaseModel):
    total_pages: int = 0
    processed_pages: int = 0
    ocr_pages: int = 0
    failed_pages: int = 0
    failed_page_errors: List[str] = []
    total_categories: int
    total_items: int
    classified_items: int = 0
    ready_to_import_items: int = 0
    high_confidence_items: int
    medium_confidence_items: int
    low_confidence_items: int
    missing_price_items: int
    duplicate_flagged_items: int
    unclassified_items: int
    uncertain_items: int = 0
    parser_engine: str = "hybrid_local"
    fallback_reason: Optional[str] = None


class MenuImportPreviewResponse(BaseModel):
    job: MenuImportJobResponse
    summary: MenuImportPreviewSummary
    categories: List[MenuImportCategoryResponse]


class CategoryCreateOrRename(BaseModel):
    id: Optional[str] = None
    category_name: str = Field(..., min_length=1, max_length=150)
    display_order: Optional[int] = None
    is_deleted: Optional[bool] = None


class CategoriesBatchUpdateRequest(BaseModel):
    categories: List[CategoryCreateOrRename] = []
    delete_category_ids: List[str] = []


class MenuImportItemCreateRequest(BaseModel):
    category_id: str
    kitchen_station_id: Optional[str] = None
    item_name: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = None
    price: Optional[float] = Field(None, ge=0)
    is_veg: Optional[bool] = True
    spice_level: Optional[str] = None
    serving_size: Optional[str] = None
    item_code: Optional[str] = None
    is_selected: bool = True


class MenuImportItemUpdateRequest(BaseModel):
    category_id: Optional[str] = None
    kitchen_station_id: Optional[str] = None
    item_name: Optional[str] = Field(None, min_length=1, max_length=200)
    description: Optional[str] = None
    price: Optional[float] = Field(None, ge=0)
    is_veg: Optional[bool] = None
    clear_is_veg: bool = False
    spice_level: Optional[str] = None
    serving_size: Optional[str] = None
    item_code: Optional[str] = None
    review_status: Optional[str] = None
    is_selected: Optional[bool] = None
    is_deleted: Optional[bool] = None
    merge_into_item_id: Optional[str] = None
    variants: Optional[List[MenuImportVariantSchema]] = None


class MenuImportApproveRequest(BaseModel):
    item_ids: Optional[List[str]] = None
    approve_all_valid: bool = False
    kitchen_station_id: Optional[str] = None
    tax_rate_percent: Optional[float] = Field(None, ge=0, le=28)
