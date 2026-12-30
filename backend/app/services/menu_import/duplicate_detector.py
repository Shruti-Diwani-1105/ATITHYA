import difflib
import re
import uuid
from typing import Dict, List

from backend.app.services.menu_import.models import ExtractedCategory, ExtractedItem


def normalize_menu_text(value: str) -> str:
    text = (value or "").casefold()
    text = text.replace("&", " and ")
    text = re.sub(r"[^\w\s]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _is_possible_duplicate(norm_a: str, norm_b: str) -> bool:
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True

    tokens_a = norm_a.split()
    tokens_b = norm_b.split()
    # Preserve genuinely different dishes with extra qualifier words
    # e.g., "paneer tikka" vs "paneer malai tikka" or "paneer achari tikka"
    if len(tokens_a) != len(tokens_b):
        return False

    # Same word count: only flag if very high character similarity (typo / OCR glitch)
    ratio = difflib.SequenceMatcher(None, norm_a, norm_b).ratio()
    return ratio >= 0.91


def detect_duplicates(categories: List[ExtractedCategory]) -> None:
    """
    Flag possible duplicate categories and food items across the menu
    without automatically deleting them.
    """
    all_items: List[ExtractedItem] = []
    for cat in categories:
        all_items.extend(cat.items)

    # Group duplicate items
    groups: List[TupleGroup] = []
    for item in all_items:
        norm = normalize_menu_text(item.name)
        matched_group = None
        for grp in groups:
            if _is_possible_duplicate(norm, grp["norm"]):
                matched_group = grp
                break
        if matched_group is None:
            groups.append({"norm": norm, "items": [item]})
        else:
            matched_group["items"].append(item)

    for grp in groups:
        if len(grp["items"]) > 1:
            group_id = str(uuid.uuid4())
            for item in grp["items"]:
                item.duplicate_group_id = group_id
                if "possible_duplicate" not in item.validation_flags:
                    item.validation_flags.append("possible_duplicate")


class TupleGroup(dict):
    pass
