import math
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Any, List
from sqlalchemy.orm import Session
from backend.app.models.restaurant import Order

def round_paise(val: Decimal) -> int:
    """Safely round decimal to nearest integer paise."""
    return int(val.quantize(Decimal("1"), rounding=ROUND_HALF_UP))

class BillingCalculatorService:
    @staticmethod
    def compile_order_preview(db: Session, order_id: str) -> Dict[str, Any]:
        """Compile bill preview for a single restaurant order (Dine-in / Takeaway)."""
        order = db.query(Order).filter(Order.id == order_id).first()
        if not order:
            raise ValueError("Order not found")

        billable_items: List[Dict[str, Any]] = []
        for item in order.items:
            billable_items.append({
                "source_type": "food_order",
                "source_id": item.id,
                "description": f"{item.menu_item.name if item.menu_item else 'Item'} x {item.quantity}",
                "quantity": float(item.quantity),
                "unit_price_paise": item.unit_price_paise,
                "tax_rate_percent": float(item.tax_rate_percent),
                "tax_paise": item.tax_paise,
                "total_paise": item.total_paise
            })

        subtotal_paise = sum(int(item["unit_price_paise"] * item["quantity"]) for item in billable_items)
        total_tax_paise = sum(item["tax_paise"] for item in billable_items)
        gross_total_paise = subtotal_paise + total_tax_paise
        cgst_paise = total_tax_paise // 2
        sgst_paise = total_tax_paise - cgst_paise

        return {
            "reference_type": "order",
            "reference_id": order.id,
            "customer_id": order.customer_id,
            "customer_name": order.customer.name if order.customer else "Walk-in Guest",
            "customer_phone": order.customer.phone if order.customer else "",
            "room_id": None,
            "room_number": None,
            "table_id": order.table_id,
            "table_number": order.table.table_number if order.table else None,
            "items": billable_items,
            "subtotal_paise": subtotal_paise,
            "food_total_paise": gross_total_paise,
            "room_total_paise": 0,
            "cgst_paise": cgst_paise,
            "sgst_paise": sgst_paise,
            "total_tax_paise": total_tax_paise,
            "gross_total_paise": gross_total_paise,
            "advance_paid_paise": 0,
            "net_payable_paise": gross_total_paise
        }
