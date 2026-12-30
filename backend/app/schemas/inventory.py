from typing import Optional
from pydantic import BaseModel, Field

class IngredientBase(BaseModel):
    name: str
    unit: str
    current_stock_quantity: float = 0.0
    reorder_level: float = 5.0
    cost_per_unit_paise: int = 0

class IngredientCreate(IngredientBase):
    pass

class IngredientUpdate(BaseModel):
    name: Optional[str] = None
    unit: Optional[str] = None
    current_stock_quantity: Optional[float] = Field(default=None, ge=0)
    reorder_level: Optional[float] = Field(default=None, ge=0)
    cost_per_unit_paise: Optional[int] = Field(default=None, ge=0)

class IngredientResponse(IngredientBase):
    id: str

    class Config:
        from_attributes = True

class RecipeCreate(BaseModel):
    menu_item_id: str
    ingredient_id: str
    quantity_required: float

class StockMovementCreate(BaseModel):
    ingredient_id: str
    movement_type: str  # purchase_in, order_depletion, wastage_out, manual_adjustment
    quantity: float
    reference_id: Optional[str] = None
    notes: Optional[str] = None
