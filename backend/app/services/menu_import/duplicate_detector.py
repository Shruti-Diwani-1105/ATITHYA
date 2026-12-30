import difflib
import re
import uuid
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from backend.app.services.menu_import.models import ExtractedCategory, ExtractedItem

_NON_WORD_SPACE_RE = re.compile(r"[^\w\s]")
_WS_RE = re.compile(r"\s+")
_DUP_SIMILARITY_THRESHOLD = 0.91


@dataclass
class _ItemMeta:
    item: ExtractedItem
    norm: str
    tok_count: int
    norm_len: int
    char_mask: int
    cat_norm: str
    vars_set: set
    desc_norm: str


def _compute_char_mask(norm: str) -> int:
    mask = 0
    for ch in norm:
        oc = ord(ch)
        if 97 <= oc <= 122:
            mask |= 1 << (oc - 97)
        elif 48 <= oc <= 57:
            mask |= 1 << (26 + oc - 48)
    return mask


def normalize_menu_text(value: str) -> str:
    text = (value or "").casefold()
    text = text.replace("&", " and ")
    text = _NON_WORD_SPACE_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip()
    return text


def _can_reach_similarity(
    len_a: int,
    len_b: int,
    mask_a: int = 0,
    mask_b: int = 0,
    threshold: float = _DUP_SIMILARITY_THRESHOLD,
) -> bool:
    if len_a <= 0 or len_b <= 0:
        return False
    if (2.0 * min(len_a, len_b)) / (len_a + len_b) < threshold:
        return False
    if mask_a and mask_b:
        missing_in_b = (mask_a & ~mask_b).bit_count()
        missing_in_a = (mask_b & ~mask_a).bit_count()
        max_matches = min(len_a - missing_in_b, len_b - missing_in_a)
        if (2.0 * max_matches) / (len_a + len_b) < threshold:
            return False
    return True


def _is_possible_duplicate(
    norm_a: str,
    norm_b: str,
    tok_cnt_a: Optional[int] = None,
    tok_cnt_b: Optional[int] = None,
) -> bool:
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True

    la, lb = len(norm_a), len(norm_b)
    if not _can_reach_similarity(la, lb):
        return False

    tc_a = tok_cnt_a if tok_cnt_a is not None else len(norm_a.split())
    tc_b = tok_cnt_b if tok_cnt_b is not None else len(norm_b.split())
    # Preserve genuinely different dishes with extra qualifier words
    # e.g., "paneer tikka" vs "paneer malai tikka"
    if tc_a != tc_b:
        return False

    # Same token count & compatible lengths: verify character similarity
    if difflib.SequenceMatcher(None, norm_a, norm_b).quick_ratio() < _DUP_SIMILARITY_THRESHOLD:
        return False
    return difflib.SequenceMatcher(None, norm_a, norm_b).ratio() >= _DUP_SIMILARITY_THRESHOLD


def _metas_conflict_as_distinct(meta_a: _ItemMeta, meta_b: _ItemMeta) -> bool:
    if (
        meta_a.cat_norm
        and meta_b.cat_norm
        and meta_a.cat_norm != meta_b.cat_norm
        and "unclassified items" not in (meta_a.cat_norm, meta_b.cat_norm)
    ):
        return True

    if meta_a.vars_set and meta_b.vars_set and meta_a.vars_set != meta_b.vars_set:
        return True
    if bool(meta_a.vars_set) != bool(meta_b.vars_set):
        return True

    pa = meta_a.item.price_paise
    pb = meta_b.item.price_paise
    if pa is not None and pb is not None and pa != pb:
        return True

    if meta_a.desc_norm and meta_b.desc_norm:
        if difflib.SequenceMatcher(None, meta_a.desc_norm, meta_b.desc_norm).ratio() < 0.70:
            return True

    return False


def _items_conflict_as_distinct_offerings(item_a: ExtractedItem, item_b: ExtractedItem) -> bool:
    """
    Return True when two items with similar names represent genuinely distinct offerings
    (different categories, prices, variants, or descriptions) and should not be marked duplicates.
    """
    cat_a = normalize_menu_text(item_a.category_name)
    cat_b = normalize_menu_text(item_b.category_name)
    if cat_a and cat_b and cat_a != cat_b and "unclassified items" not in (cat_a, cat_b):
        return True

    vars_a = {(v.variant_name.casefold(), v.price_paise) for v in item_a.variants}
    vars_b = {(v.variant_name.casefold(), v.price_paise) for v in item_b.variants}
    if vars_a and vars_b and vars_a != vars_b:
        return True
    if bool(vars_a) != bool(vars_b):
        return True

    if item_a.price_paise is not None and item_b.price_paise is not None:
        if item_a.price_paise != item_b.price_paise:
            return True

    desc_a = normalize_menu_text(item_a.description or "")
    desc_b = normalize_menu_text(item_b.description or "")
    if desc_a and desc_b:
        if difflib.SequenceMatcher(None, desc_a, desc_b).ratio() < 0.70:
            return True

    return False


def detect_duplicates(categories: List[ExtractedCategory]) -> None:
    """
    Flag possible duplicate food items across the extracted menu without deleting them,
    while preserving items distinguished by category, price, variants, or description.
    Uses category/token-count/char-mask bucketing, exact-match O(1) lookup, and
    conflict short-circuiting so large multi-page menus stay O(N).
    """
    metas: List[_ItemMeta] = []
    for cat in categories:
        for item in cat.items:
            norm = normalize_menu_text(item.name)
            metas.append(
                _ItemMeta(
                    item=item,
                    norm=norm,
                    tok_count=len(norm.split()) if norm else 0,
                    norm_len=len(norm),
                    char_mask=_compute_char_mask(norm),
                    cat_norm=normalize_menu_text(item.category_name),
                    vars_set={(v.variant_name.casefold(), v.price_paise) for v in item.variants},
                    desc_norm=normalize_menu_text(item.description or ""),
                )
            )

    all_groups: List[TupleGroup] = []
    exact_buckets: Dict[str, List[TupleGroup]] = {}
    groups_by_tok_cat: Dict[Tuple[int, str], List[TupleGroup]] = {}
    groups_by_tok_all: Dict[int, List[TupleGroup]] = {}

    for meta in metas:
        matched_group: Optional[TupleGroup] = None
        if meta.norm:
            # 1. Fast exact-match lookup first
            for grp in exact_buckets.get(meta.norm, ()):
                if not _metas_conflict_as_distinct(meta, grp["rep_meta"]):
                    matched_group = grp
                    break

            # 2. Fuzzy typo lookup checked only after cheap price/variant/mask guards
            if matched_group is None:
                if meta.cat_norm in ("", "unclassified items"):
                    candidates = groups_by_tok_all.get(meta.tok_count, ())
                else:
                    candidates = groups_by_tok_cat.get((meta.tok_count, meta.cat_norm), []) + groups_by_tok_cat.get((meta.tok_count, "unclassified items"), [])
                for grp in candidates:
                    rep: _ItemMeta = grp["rep_meta"]
                    if rep.norm == meta.norm:
                        continue
                    if not _can_reach_similarity(meta.norm_len, rep.norm_len, meta.char_mask, rep.char_mask):
                        continue
                    if _metas_conflict_as_distinct(meta, rep):
                        continue
                    if _is_possible_duplicate(meta.norm, rep.norm, meta.tok_count, rep.tok_count):
                        matched_group = grp
                        break

        if matched_group is None:
            new_grp = TupleGroup(norm=meta.norm, rep_meta=meta, items=[meta.item])
            all_groups.append(new_grp)
            if meta.norm:
                exact_buckets.setdefault(meta.norm, []).append(new_grp)
                groups_by_tok_cat.setdefault((meta.tok_count, meta.cat_norm or "unclassified items"), []).append(new_grp)
                groups_by_tok_all.setdefault(meta.tok_count, []).append(new_grp)
        else:
            matched_group["items"].append(meta.item)

    for grp in all_groups:
        if len(grp["items"]) > 1:
            group_id = str(uuid.uuid4())
            for item in grp["items"]:
                item.duplicate_group_id = group_id
                if "possible_duplicate" not in item.validation_flags:
                    item.validation_flags.append("possible_duplicate")


def match_existing_catalog_records(
    extracted_cats: List[ExtractedCategory],
    existing_categories: List[Tuple[str, str]],
    existing_items: List[Tuple[str, str, str, Optional[int], List[Tuple[str, int]], Optional[str]]],
) -> Tuple[Dict[str, str], Dict[int, str]]:
    """
    Compare extracted categories & items against existing catalog records using O(1) exact
    plus category/token-count/char-mask-bucketed fuzzy lookups.
    """
    cat_by_norm: Dict[str, str] = {}
    for cid, cname in existing_categories:
        nc = normalize_menu_text(cname)
        if nc and nc not in cat_by_norm:
            cat_by_norm[nc] = cid

    cat_matches: Dict[str, str] = {}
    for cat in extracted_cats:
        if cat.is_unclassified:
            continue
        nc = normalize_menu_text(cat.name)
        if nc in cat_by_norm:
            cat_matches[cat.name.strip().casefold()] = cat_by_norm[nc]

    existing_exact: Dict[str, List[tuple]] = {}
    existing_by_tok_cat: Dict[Tuple[int, str], List[tuple]] = {}
    existing_by_tok_all: Dict[int, List[tuple]] = {}
    for iid, iname, icat, iprice, ivars, idesc in existing_items:
        enorm = normalize_menu_text(iname)
        if not enorm:
            continue
        tc = len(enorm.split())
        ecat = normalize_menu_text(icat)
        entry = (
            iid,
            enorm,
            tc,
            len(enorm),
            _compute_char_mask(enorm),
            ecat,
            iprice,
            {(vn.casefold(), vp) for vn, vp in (ivars or [])},
            normalize_menu_text(idesc or ""),
        )
        existing_exact.setdefault(enorm, []).append(entry)
        existing_by_tok_cat.setdefault((tc, ecat), []).append(entry)
        existing_by_tok_all.setdefault(tc, []).append(entry)

    def _entry_matches(item: ExtractedItem, icat_norm: str, ivars_set: set, idesc_norm: str, entry: tuple) -> bool:
        _, _, _, _, _, ecat, eprice, evars, edesc = entry
        if icat_norm and ecat and icat_norm != "unclassified items" and icat_norm != ecat:
            return False
        if ivars_set and evars and ivars_set != evars:
            return False
        if bool(ivars_set) != bool(evars):
            return False
        if item.price_paise is not None and eprice is not None and item.price_paise != eprice:
            return False
        if idesc_norm and edesc and difflib.SequenceMatcher(None, idesc_norm, edesc).ratio() < 0.70:
            return False
        return True

    item_matches: Dict[int, str] = {}
    for cat in extracted_cats:
        for item in cat.items:
            inorm = normalize_menu_text(item.name)
            if not inorm:
                continue
            itc = len(inorm.split())
            ilen = len(inorm)
            imask = _compute_char_mask(inorm)
            icat_norm = normalize_menu_text(item.category_name)
            ivars_set = {(v.variant_name.casefold(), v.price_paise) for v in item.variants}
            idesc_norm = normalize_menu_text(item.description or "")

            matched_eid: Optional[str] = None
            for entry in existing_exact.get(inorm, ()):
                if _entry_matches(item, icat_norm, ivars_set, idesc_norm, entry):
                    matched_eid = entry[0]
                    break

            if matched_eid is None:
                cands = (
                    existing_by_tok_all.get(itc, ())
                    if icat_norm in ("", "unclassified items")
                    else existing_by_tok_cat.get((itc, icat_norm), ())
                )
                for entry in cands:
                    enorm, etc, elen, emask = entry[1], entry[2], entry[3], entry[4]
                    if enorm == inorm:
                        continue
                    if not _can_reach_similarity(ilen, elen, imask, emask):
                        continue
                    if not _entry_matches(item, icat_norm, ivars_set, idesc_norm, entry):
                        continue
                    if _is_possible_duplicate(inorm, enorm, itc, etc):
                        matched_eid = entry[0]
                        break

            if matched_eid is not None:
                item_matches[id(item)] = matched_eid

    return cat_matches, item_matches


class TupleGroup(dict):
    pass
