"""Fingerprinting, semantic DOM diffing, SSIM/OpenCV visual diffing, selective OCR, and noise confirmation."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from difflib import SequenceMatcher
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import cv2
import numpy as np
from skimage.metrics import structural_similarity

from .storage import (
    ChangedRegion,
    FingerprintSet,
    MonitorSettings,
    SemanticChange,
    Tier1Decision,
)

VOLATILE_QUERY_PARAMS: frozenset[str] = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "gclid",
        "fbclid",
        "msclkid",
        "yclid",
        "mc_cid",
        "mc_eid",
        "_ga",
        "_gl",
        "igshid",
        "sessionid",
        "session_id",
        "sid",
        "token",
        "csrf",
        "csrftoken",
        "nonce",
        "_t",
        "cb",
        "cachebuster",
        "timestamp",
        "ts",
    }
)

VOLATILE_ID_RE = re.compile(
    r"^(?::r[0-9a-z]+:|react-aria-\d+|radix-[:a-z0-9-]+|headlessui-[a-z0-9-]+|"
    r"mui-\d+|select2-[a-z0-9_-]+|ember\d+|ng-tns-c\d+-\d+|uid-\d+|"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|"
    r"[0-9a-f]{16,}|\d{6,})$",
    re.IGNORECASE,
)

PRICE_TOKEN_RE = re.compile(
    r"(?:£|\$|€|₹)\s?\d[\d,]*(?:\.\d{1,2})?(?:\s?(?:/\s?mo|per\s+month|p/m|one[- ]off|upfront))?|"
    r"\b\d[\d,]*(?:\.\d{1,2})?\s?(?:GBP|USD|EUR|INR)\b",
    re.IGNORECASE,
)

PROMO_HINT_RE = re.compile(
    r"\b(?:save\s+[£$€₹]?\d+|off|discount|deal|offer|promo|promotion|free\s+delivery|"
    r"unlimited|cashback|sale|limited\s+time)\b",
    re.IGNORECASE,
)

TIMESTAMP_TEXT_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b|"
    r"\b\d{1,2}/\d{1,2}/\d{2,4},?\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s?[AP]M)?\b|"
    r"\b\d{1,2}:\d{2}:\d{2}(?:\s?(?:AM|PM|UTC|GMT))?\b",
    re.IGNORECASE,
)
RELATIVE_TIME_RE = re.compile(
    r"\b(?:updated|refreshed|checked|synced|generated|loaded)\s+(?:just\s+now|at\s+\S+|\d+\s+(?:sec(?:ond)?|min(?:ute)?|hour|hr)s?\s+ago)\b",
    re.IGNORECASE,
)
UUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)
LONG_HEX_RE = re.compile(r"\b[0-9a-f]{24,}\b", re.IGNORECASE)
SESSION_KV_RE = re.compile(
    r"\b(?:session(?:_?id)?|csrf(?:_?token)?|nonce|request_?id)\s*[:=]\s*[A-Za-z0-9._-]{6,}\b",
    re.IGNORECASE,
)

IGNORED_TAGS: frozenset[str] = frozenset({"script", "style", "noscript", "template"})
SECTION_TAGS: frozenset[str] = frozenset(
    {"header", "nav", "main", "section", "article", "aside", "footer"}
)
HEADING_TAGS: frozenset[str] = frozenset({"h1", "h2", "h3", "h4"})
CARD_HINT_RE = re.compile(
    r"(?:product|card|item|deal|plan|offer|tile|listing|sku|handset)",
    re.IGNORECASE,
)

OcrCallable = Callable[[np.ndarray], tuple[str | None, str]]
_CACHED_RAPID_OCR: Any | None = None
_RAPID_OCR_INIT_FAILED = False


def normalize_url(raw_url: str | None) -> str | None:
    """Normalize a URL by stripping volatile tracking/session parameters and fragments."""
    if not raw_url:
        return None
    cleaned = raw_url.strip()
    if not cleaned or cleaned.startswith(("javascript:", "data:", "mailto:", "tel:")):
        return None
    parsed = urlparse(cleaned)
    filtered_qs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in VOLATILE_QUERY_PARAMS and not k.lower().startswith("utm_")
    ]
    normalized_path = parsed.path.rstrip("/") or "/" if parsed.netloc else parsed.path
    return urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            normalized_path,
            "",
            urlencode(sorted(filtered_qs)),
            "",
        )
    )


def normalize_text(raw_text: str | None) -> str:
    """Normalize whitespace and volatile tokens while preserving prices, promos, and product data."""
    if not raw_text:
        return ""
    text = raw_text.replace("\xa0", " ")
    text = TIMESTAMP_TEXT_RE.sub("<TIMESTAMP>", text)
    text = RELATIVE_TIME_RE.sub("<RELATIVE_TIME>", text)
    text = UUID_RE.sub("<UUID>", text)
    text = SESSION_KV_RE.sub("<SESSION_TOKEN>", text)
    text = LONG_HEX_RE.sub("<HEX_TOKEN>", text)
    return " ".join(text.split())


def extract_prices(text: str) -> list[str]:
    """Extract normalized price tokens from text."""
    return [" ".join(match.group(0).split()) for match in PRICE_TOKEN_RE.finditer(text)]


def is_volatile_id(raw_id: str | None) -> bool:
    """Return True if an HTML id appears dynamically generated or session-specific."""
    if not raw_id:
        return True
    cleaned = raw_id.strip()
    if not cleaned:
        return True
    return bool(VOLATILE_ID_RE.match(cleaned))


class _SemanticHTMLParser(HTMLParser):
    """Lightweight stdlib HTML parser extracting normalized text, structure, sections, and items."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._svg_depth = 0
        self._noise_tags: list[str] = []
        self._stack: list[dict[str, Any]] = []
        self._context_stack: list[str] = []
        self.structure_tokens: list[str] = []
        self.text_blocks: list[str] = []
        self.sections: list[dict[str, Any]] = []
        self.items: list[dict[str, Any]] = []
        self._item_seq = 0
        self._section_seq = 0

    @staticmethod
    def _is_volatile_noise_node(tag: str, attrs: dict[str, str]) -> bool:
        if tag == "ins" and "adsbygoogle" in (attrs.get("class") or "").lower():
            return True
        if attrs.get("aria-busy", "").lower() == "true":
            return True
        if tag in {"img", "iframe", "script"}:
            src_val = attrs.get("src") or attrs.get("data-src") or ""
            if src_val and ANALYTICS_URL_HINT_RE.search(src_val):
                return True
        blob = " ".join(
            filter(None, [attrs.get("id"), attrs.get("class"), attrs.get("aria-label"), attrs.get("data-testid")])
        )
        return bool(blob and (AD_NOISE_RE.search(blob) or LOADING_PLACEHOLDER_RE.search(blob)))

    def _current_context(self) -> str:
        return " > ".join(self._context_stack[-3:]) if self._context_stack else "root"

    @staticmethod
    def _extract_stable_id(attrs: dict[str, str]) -> str | None:
        for attr in ("data-testid", "data-product-id", "data-sku", "data-item-id", "id", "name"):
            val = attrs.get(attr)
            if val and not is_volatile_id(val):
                return val.strip()
        return None

    @staticmethod
    def _classify_role(tag: str, attrs: dict[str, str]) -> str | None:
        explicit_role = (attrs.get("role") or "").strip().lower()
        classes = attrs.get("class") or ""
        if tag == "button" or explicit_role == "button":
            return "button"
        if tag == "a" and attrs.get("href"):
            return "link"
        if tag in HEADING_TAGS or explicit_role == "heading":
            return "heading"
        if tag == "img":
            return "image"
        if tag == "canvas":
            return "canvas"
        if CARD_HINT_RE.search(classes) or attrs.get("data-product-id") or attrs.get("data-sku"):
            return "product_card"
        if tag == "li" and CARD_HINT_RE.search(classes):
            return "product_card"
        if "price" in classes.lower() or "price" in (attrs.get("data-testid") or "").lower():
            return "price"
        if tag in {"p", "li"}:
            return "item"
        return None

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in IGNORED_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if tag == "svg":
            self._svg_depth += 1
            return
        if self._svg_depth > 0:
            return
        if self._noise_tags:
            if tag not in VOID_HTML_TAGS:
                self._noise_tags.append(tag)
            return

        attrs = {k.lower(): (v or "") for k, v in attrs_list}
        if self._is_volatile_noise_node(tag, attrs):
            if tag not in VOID_HTML_TAGS:
                self._noise_tags.append(tag)
            return

        role_attr = (attrs.get("role") or "").strip().lower()
        stable_id = self._extract_stable_id(attrs)
        aria_label = normalize_text(attrs.get("aria-label"))

        struct_part = tag
        if role_attr:
            struct_part += f"[role={role_attr}]"
        if stable_id:
            struct_part += f"#{stable_id}"
        if tag not in {"link", "meta"}:
            raw_cls = attrs.get("class") or ""
            if raw_cls:
                kept_cls = [
                    c for c in raw_cls.split() if c and not VOLATILE_CAROUSEL_CLASS_RE.match(c)
                ]
                if kept_cls:
                    struct_part += "." + ".".join(sorted(kept_cls)[:4])
            for attr_name in (
                "type",
                "name",
                "disabled",
                "checked",
                "selected",
                "required",
                "hidden",
                "aria-hidden",
                "aria-expanded",
                "alt",
                "title",
                "placeholder",
                "poster",
                "href",
                "src",
                "action",
            ):
                if attr_name in attrs:
                    val = (attrs.get(attr_name) or "").strip()
                    if attr_name in {"href", "src", "action", "poster"}:
                        val = normalize_url(val) or val
                    else:
                        val = normalize_text(val)
                    struct_part += f"[{attr_name}={val[:80]}]"
            for data_k, data_v in sorted(attrs.items()):
                if data_k.startswith("data-") and not VOLATILE_ATTR_RE.match(data_k) and data_k not in {"data-testid", "data-product-id", "data-sku", "data-item-id"}:
                    d_val = normalize_text(data_v)
                    if d_val:
                        struct_part += f"[{data_k}={d_val[:48]}]"
        self.structure_tokens.append(f"<{struct_part}>")

        item_role = self._classify_role(tag, attrs)
        pushed_context = False
        if tag in SECTION_TAGS or role_attr in {"region", "navigation", "main", "banner"}:
            ctx_label = aria_label or stable_id or role_attr or tag
            self._context_stack.append(ctx_label)
            pushed_context = True
            self._section_seq += 1
            self.sections.append(
                {
                    "section_key": stable_id or f"{tag}:{ctx_label}:{self._section_seq}",
                    "tag": tag,
                    "label": ctx_label,
                    "order_index": self._section_seq,
                }
            )
        elif item_role == "product_card" and (stable_id or aria_label):
            self._context_stack.append(stable_id or aria_label)
            pushed_context = True

        capture_item = item_role is not None
        node: dict[str, Any] = {
            "tag": tag,
            "attrs": attrs,
            "pushed_context": pushed_context,
            "capture_item": capture_item,
            "role": item_role,
            "stable_id": stable_id,
            "text_parts": [],
            "child_links": [],
            "child_images": [],
        }
        if aria_label:
            node["text_parts"].append(aria_label)
        if tag == "img":
            alt = normalize_text(attrs.get("alt"))
            if alt:
                node["text_parts"].append(alt)

        href = normalize_url(attrs.get("href"))
        src = normalize_url(attrs.get("src") or attrs.get("data-src"))
        for ancestor in reversed(self._stack):
            if href and href not in ancestor["child_links"]:
                ancestor["child_links"].append(href)
            if src and src not in ancestor["child_images"]:
                ancestor["child_images"].append(src)

        self._stack.append(node)

        if tag in {"img", "canvas"}:
            self._finalize_top_node(is_void=True)

    def handle_startendtag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs_list)
        if tag.lower() not in {"img", "canvas", *IGNORED_TAGS, "svg"}:
            self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or self._svg_depth > 0 or self._noise_tags:
            return
        cleaned = normalize_text(data)
        if not cleaned:
            return
        self.text_blocks.append(cleaned)
        for node in self._stack:
            node["text_parts"].append(cleaned)

    def _finalize_top_node(self, *, is_void: bool = False) -> None:
        if not self._stack:
            return
        node = self._stack.pop()
        tag = node["tag"]
        if not is_void:
            self.structure_tokens.append(f"</{tag}>")

        text = normalize_text(" ".join(node["text_parts"]))
        if tag in HEADING_TAGS and text and self._context_stack:
            self._context_stack[-1] = text[:60]

        if node["capture_item"]:
            attrs = node["attrs"]
            role = node["role"]
            href = normalize_url(attrs.get("href")) or (
                node["child_links"][0] if node["child_links"] else None
            )
            src = normalize_url(attrs.get("src") or attrs.get("data-src")) or (
                node["child_images"][0] if node["child_images"] else None
            )
            prices = extract_prices(text)
            if text or src or href or node["stable_id"] or role == "canvas":
                self._item_seq += 1
                self.items.append(
                    {
                        "order_index": self._item_seq,
                        "tag": tag,
                        "role": role,
                        "stable_id": node["stable_id"],
                        "product_url": href,
                        "image_url": src,
                        "normalized_text": text[:600],
                        "prices": prices,
                        "parent_context": self._current_context(),
                        "bbox": None,
                    }
                )

        if node["pushed_context"] and self._context_stack:
            self._context_stack.pop()

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in IGNORED_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if tag == "svg":
            self._svg_depth = max(0, self._svg_depth - 1)
            return
        if self._svg_depth > 0:
            return
        if self._noise_tags:
            if tag in VOID_HTML_TAGS:
                return
            while self._noise_tags:
                if self._noise_tags.pop() == tag:
                    break
            return
        if tag in {"img", "canvas"}:
            return
        while self._stack:
            top_tag = self._stack[-1]["tag"]
            self._finalize_top_node()
            if top_tag == tag:
                break


def extract_dom_snapshot(
    html: str,
    *,
    url: str = "",
    page_title: str = "",
    live_elements: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Parse HTML into a normalized DOM snapshot with optional live bounding-box metadata."""
    parser = _SemanticHTMLParser()
    parser.feed(html or "")
    parser.close()

    visual_elements: list[dict[str, Any]] = []
    if live_elements:
        id_bbox_map: dict[str, list[int]] = {}
        url_bbox_map: dict[str, list[int]] = {}
        text_bbox_map: dict[tuple[str, str], list[int]] = {}
        for el in live_elements:
            bbox = el.get("bbox")
            if not (isinstance(bbox, list) and len(bbox) == 4):
                continue
            tag = str(el.get("tag") or "").lower()
            el_type = str(el.get("kind") or tag)
            if el_type in {"img", "canvas", "svg", "image"}:
                visual_elements.append(
                    {
                        "kind": "canvas" if el_type == "canvas" else "image",
                        "bbox": [int(v) for v in bbox],
                        "src": normalize_url(el.get("src")),
                        "alt": normalize_text(el.get("alt")),
                    }
                )
            sid = el.get("stable_id")
            if isinstance(sid, str) and sid:
                id_bbox_map[sid] = [int(v) for v in bbox]
            href = normalize_url(el.get("href"))
            if href:
                url_bbox_map[href] = [int(v) for v in bbox]
            norm_txt = normalize_text(el.get("text"))
            if norm_txt:
                text_bbox_map[(tag, norm_txt[:120])] = [int(v) for v in bbox]

        for item in parser.items:
            if item.get("stable_id") and item["stable_id"] in id_bbox_map:
                item["bbox"] = id_bbox_map[item["stable_id"]]
            elif item.get("product_url") and item["product_url"] in url_bbox_map:
                item["bbox"] = url_bbox_map[item["product_url"]]
            elif item.get("image_url") and item["image_url"] in url_bbox_map:
                item["bbox"] = url_bbox_map[item["image_url"]]
            elif item.get("normalized_text"):
                key = (item["tag"], item["normalized_text"][:120])
                if key in text_bbox_map:
                    item["bbox"] = text_bbox_map[key]

    return {
        "url": normalize_url(url) or url,
        "page_title": normalize_text(page_title),
        "text_blocks": parser.text_blocks,
        "structure_tokens": parser.structure_tokens,
        "sections": parser.sections,
        "items": parser.items,
        "visual_elements": visual_elements,
    }


def compute_dom_fingerprints(snapshot: dict[str, Any]) -> tuple[str, str]:
    """Compute separate SHA-256 fingerprints for normalized DOM content and DOM structure."""
    content_repr = {
        "page_title": snapshot.get("page_title", ""),
        "text_blocks": snapshot.get("text_blocks", []),
        "items": [
            {
                "role": item.get("role"),
                "stable_id": item.get("stable_id"),
                "product_url": item.get("product_url"),
                "image_url": item.get("image_url"),
                "normalized_text": item.get("normalized_text"),
                "prices": item.get("prices"),
                "parent_context": item.get("parent_context"),
            }
            for item in snapshot.get("items", [])
        ],
    }
    structure_repr = {
        "structure_tokens": snapshot.get("structure_tokens", []),
        "sections": [
            {"tag": sec.get("tag"), "label": sec.get("label")}
            for sec in snapshot.get("sections", [])
        ],
    }
    content_hash = hashlib.sha256(
        repr(content_repr).encode("utf-8")
    ).hexdigest()
    structure_hash = hashlib.sha256(
        repr(structure_repr).encode("utf-8")
    ).hexdigest()
    return content_hash, structure_hash


def compute_phash(screenshot_bytes: bytes) -> str:
    """Compute a 64-bit DCT perceptual hash (pHash) hex string from PNG bytes."""
    arr = np.frombuffer(screenshot_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise ValueError("Could not decode screenshot bytes for pHash computation.")
    resized = cv2.resize(img, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    dct = cv2.dct(resized)
    low_freq = dct[:8, :8].flatten()
    ac_median = float(np.median(low_freq[1:]))
    bits = "".join("1" if val > ac_median else "0" for val in low_freq)
    return f"{int(bits, 2):016x}"


def phash_distance(hash_a: str, hash_b: str) -> int:
    """Return Hamming distance between two 16-char hex pHashes."""
    return (int(hash_a, 16) ^ int(hash_b, 16)).bit_count()


def compute_fingerprints(snapshot: dict[str, Any], screenshot_bytes: bytes) -> FingerprintSet:
    """Compute all three independent Tier 1 fingerprints."""
    content_hash, structure_hash = compute_dom_fingerprints(snapshot)
    return FingerprintSet(
        dom_content_hash=content_hash,
        dom_structure_hash=structure_hash,
        screenshot_phash=compute_phash(screenshot_bytes),
    )


def classify_tier1(
    baseline: FingerprintSet,
    current: FingerprintSet,
    *,
    phash_threshold: int = 2,
) -> Tier1Decision:
    """Apply Tier 1 filtering rules across DOM and visual fingerprints."""
    dom_changed = (
        baseline.dom_content_hash != current.dom_content_hash
        or baseline.dom_structure_hash != current.dom_structure_hash
    )
    visual_changed = (
        phash_distance(baseline.screenshot_phash, current.screenshot_phash) > phash_threshold
    )
    if not dom_changed and not visual_changed:
        return "no_change"
    if dom_changed and not visual_changed:
        return "dom_only"
    if not dom_changed and visual_changed:
        return "visual_only"
    return "both"


def _similarity(a: str, b: str) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def _match_score(old_item: dict[str, Any], new_item: dict[str, Any]) -> float:
    """Score candidate semantic match using stable IDs, URLs, roles, text, context, and weak position."""
    old_sid = old_item.get("stable_id")
    new_sid = new_item.get("stable_id")
    if old_sid and new_sid and old_sid != new_sid:
        return -1.0

    old_url = old_item.get("product_url")
    new_url = new_item.get("product_url")
    if old_url and new_url and old_url != new_url:
        return -1.0

    score = 0.0
    if old_sid and old_sid == new_sid:
        score += 100.0
    if old_url and old_url == new_url:
        score += 65.0
    if old_item.get("image_url") and old_item["image_url"] == new_item.get("image_url"):
        score += 45.0

    same_role = old_item.get("role") == new_item.get("role")
    if same_role:
        score += 15.0

    ctx_sim = _similarity(
        str(old_item.get("parent_context") or ""),
        str(new_item.get("parent_context") or ""),
    )
    score += ctx_sim * 20.0

    text_sim = _similarity(
        str(old_item.get("normalized_text") or ""),
        str(new_item.get("normalized_text") or ""),
    )
    score += text_sim * 35.0

    # Position is supporting evidence only (max +5), never enough to force a match alone.
    pos_diff = abs(int(old_item.get("order_index", 0)) - int(new_item.get("order_index", 0)))
    score += max(0.0, 5.0 - float(pos_diff))

    # Avoid cross-matching unrelated roles when no ID/URL links them.
    if not same_role and not (
        old_item.get("stable_id") == new_item.get("stable_id") and old_item.get("stable_id")
    ):
        score -= 25.0
    return score


def _item_key(item: dict[str, Any]) -> str:
    return (
        item.get("stable_id")
        or item.get("product_url")
        or item.get("image_url")
        or f"{item.get('role')}:{str(item.get('normalized_text') or '')[:40]}"
    )


def analyze_semantic_dom_diff(
    baseline_snapshot: dict[str, Any],
    current_snapshot: dict[str, Any],
) -> list[SemanticChange]:
    """Detect semantic item, price, button/link, section, layout, and content changes."""
    changes: list[SemanticChange] = []

    old_sections = baseline_snapshot.get("sections", [])
    new_sections = current_snapshot.get("sections", [])
    old_sec_sigs = {(s.get("tag"), s.get("label")) for s in old_sections}
    new_sec_sigs = {(s.get("tag"), s.get("label")) for s in new_sections}
    for tag, label in sorted(new_sec_sigs - old_sec_sigs):
        changes.append(
            SemanticChange(
                change_type="section_added_or_removed",
                severity="medium",
                summary=f"Section added: {label} ({tag})",
                element_key=f"{tag}:{label}",
                new_value=label,
            )
        )
    for tag, label in sorted(old_sec_sigs - new_sec_sigs):
        changes.append(
            SemanticChange(
                change_type="section_added_or_removed",
                severity="medium",
                summary=f"Section removed: {label} ({tag})",
                element_key=f"{tag}:{label}",
                old_value=label,
            )
        )

    old_items: list[dict[str, Any]] = baseline_snapshot.get("items", [])
    new_items: list[dict[str, Any]] = current_snapshot.get("items", [])

    candidates: list[tuple[float, int, int]] = []
    for oi, old_item in enumerate(old_items):
        for ni, new_item in enumerate(new_items):
            score = _match_score(old_item, new_item)
            if score >= 45.0:
                candidates.append((score, oi, ni))
    candidates.sort(key=lambda entry: entry[0], reverse=True)

    matched_old: set[int] = set()
    matched_new: set[int] = set()
    matched_pairs: list[tuple[int, int]] = []
    for _, oi, ni in candidates:
        if oi in matched_old or ni in matched_new:
            continue
        matched_old.add(oi)
        matched_new.add(ni)
        matched_pairs.append((oi, ni))

    # Check reordering among matched pairs.
    matched_pairs_sorted = sorted(matched_pairs, key=lambda pair: pair[0])
    new_order = [pair[1] for pair in matched_pairs_sorted]
    if new_order != sorted(new_order):
        changes.append(
            SemanticChange(
                change_type="layout_or_ordering_changed",
                severity="medium",
                summary="Matched elements or sections were reordered.",
            )
        )
    elif baseline_snapshot.get("structure_tokens") != current_snapshot.get("structure_tokens"):
        changes.append(
            SemanticChange(
                change_type="layout_or_ordering_changed",
                severity="low",
                summary="DOM structural layout changed.",
            )
        )

    for oi, ni in matched_pairs_sorted:
        old_item = old_items[oi]
        new_item = new_items[ni]
        role = str(new_item.get("role") or old_item.get("role") or "item")
        key = _item_key(new_item)
        coords = new_item.get("bbox") or old_item.get("bbox")
        ctx = new_item.get("parent_context") or old_item.get("parent_context")

        old_prices = old_item.get("prices") or []
        new_prices = new_item.get("prices") or []
        if old_prices != new_prices and (old_prices or new_prices):
            changes.append(
                SemanticChange(
                    change_type="price_changed",
                    severity="high",
                    summary=f"Price changed on '{key}': {', '.join(old_prices) or 'none'} -> {', '.join(new_prices) or 'none'}",
                    element_key=key,
                    old_value=", ".join(old_prices),
                    new_value=", ".join(new_prices),
                    parent_context=ctx,
                    coordinates=coords,
                )
            )

        old_text = str(old_item.get("normalized_text") or "")
        new_text = str(new_item.get("normalized_text") or "")
        non_price_changed = PRICE_TOKEN_RE.sub("<PRICE>", old_text) != PRICE_TOKEN_RE.sub(
            "<PRICE>", new_text
        )
        if old_text != new_text and (non_price_changed or not (old_prices != new_prices)):
            if role in {"button", "link"}:
                changes.append(
                    SemanticChange(
                        change_type="button_or_link_text_changed",
                        severity="medium",
                        summary=f"{role.title()} text changed: '{old_text}' -> '{new_text}'",
                        element_key=key,
                        old_value=old_text,
                        new_value=new_text,
                        parent_context=ctx,
                        coordinates=coords,
                    )
                )
            elif role in {"product_card", "image"}:
                changes.append(
                    SemanticChange(
                        change_type="item_modified",
                        severity="medium",
                        summary=f"Item modified ({key})",
                        element_key=key,
                        old_value=old_text[:200],
                        new_value=new_text[:200],
                        parent_context=ctx,
                        coordinates=coords,
                    )
                )
            else:
                changes.append(
                    SemanticChange(
                        change_type="text_content_changed",
                        severity="low",
                        summary=f"Text changed in {role} ({key})",
                        element_key=key,
                        old_value=old_text[:200],
                        new_value=new_text[:200],
                        parent_context=ctx,
                        coordinates=coords,
                    )
                )
        elif old_item.get("image_url") != new_item.get("image_url") or old_item.get("product_url") != new_item.get("product_url"):
            changes.append(
                SemanticChange(
                    change_type="item_modified",
                    severity="medium",
                    summary=f"Item attributes modified ({key})",
                    element_key=key,
                    old_value=str(old_item.get("image_url") or old_item.get("product_url") or ""),
                    new_value=str(new_item.get("image_url") or new_item.get("product_url") or ""),
                    parent_context=ctx,
                    coordinates=coords,
                )
            )

    for oi, old_item in enumerate(old_items):
        if oi in matched_old:
            continue
        role = str(old_item.get("role") or "item")
        key = _item_key(old_item)
        ctype = "item_deleted" if role in {"product_card", "button", "link", "image", "item"} else "text_content_changed"
        changes.append(
            SemanticChange(
                change_type=ctype,
                severity="high" if role == "product_card" else "medium",
                summary=f"Removed {role}: {old_item.get('normalized_text') or key}",
                element_key=key,
                old_value=str(old_item.get("normalized_text") or "")[:200],
                parent_context=old_item.get("parent_context"),
                coordinates=old_item.get("bbox"),
            )
        )

    for ni, new_item in enumerate(new_items):
        if ni in matched_new:
            continue
        role = str(new_item.get("role") or "item")
        key = _item_key(new_item)
        ctype = "item_added" if role in {"product_card", "button", "link", "image", "item"} else "text_content_changed"
        changes.append(
            SemanticChange(
                change_type=ctype,
                severity="high" if role == "product_card" else "medium",
                summary=f"Added {role}: {new_item.get('normalized_text') or key}",
                element_key=key,
                new_value=str(new_item.get("normalized_text") or "")[:200],
                parent_context=new_item.get("parent_context"),
                coordinates=new_item.get("bbox"),
            )
        )

    old_blocks = [str(b) for b in (baseline_snapshot.get("text_blocks") or [])]
    new_blocks = [str(b) for b in (current_snapshot.get("text_blocks") or [])]
    if old_blocks != new_blocks:
        recorded_pairs = {
            (str(c.old_value or ""), str(c.new_value or ""))
            for c in changes
            if c.old_value or c.new_value
        }
        sm = SequenceMatcher(None, old_blocks, new_blocks)
        emitted_block_diffs = 0
        for op, i1, i2, j1, j2 in sm.get_opcodes():
            if op == "equal":
                continue
            old_frag = normalize_text(" ".join(old_blocks[i1:i2]))[:200]
            new_frag = normalize_text(" ".join(new_blocks[j1:j2]))[:200]
            if not old_frag and not new_frag:
                continue
            if (old_frag, new_frag) in recorded_pairs:
                continue
            # Avoid duplicating an already-reported substring/item change
            if any(
                (old_frag and old_frag in o) or (new_frag and new_frag in n) or (o and o in old_frag and n and n in new_frag)
                for o, n in recorded_pairs
            ):
                continue
            emitted_block_diffs += 1
            changes.append(
                SemanticChange(
                    change_type="text_content_changed",
                    severity="low",
                    summary=(
                        f"Text modified: '{old_frag}' -> '{new_frag}'"
                        if old_frag and new_frag
                        else (f"Text added: '{new_frag}'" if new_frag else f"Text removed: '{old_frag}'")
                    ),
                    element_key=f"text_block:{i1}->{j1}",
                    old_value=old_frag or None,
                    new_value=new_frag or None,
                )
            )
            if emitted_block_diffs >= 8:
                break
        if not changes:
            changes.append(
                SemanticChange(
                    change_type="text_content_changed",
                    severity="low",
                    summary="Normalized page text content changed.",
                )
            )

    return changes


def _default_ocr_region(crop_bgr: np.ndarray) -> tuple[str | None, str]:
    """Run OCR on a single cropped region using RapidOCR if installed."""
    global _CACHED_RAPID_OCR, _RAPID_OCR_INIT_FAILED
    if _RAPID_OCR_INIT_FAILED:
        return None, "unavailable"
    try:
        if _CACHED_RAPID_OCR is None:
            from rapidocr_onnxruntime import RapidOCR

            _CACHED_RAPID_OCR = RapidOCR()
        result, _ = _CACHED_RAPID_OCR(crop_bgr)
        if not result:
            return None, "empty"
        lines = [str(entry[1]).strip() for entry in result if len(entry) >= 2 and str(entry[1]).strip()]
        text = " | ".join(lines)
        return (text or None), ("ok" if text else "empty")
    except Exception:
        _RAPID_OCR_INIT_FAILED = True
        return None, "unavailable"


def _align_images(img_a: np.ndarray, img_b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Align two BGR screenshots to matching dimensions without distorting aspect ratio."""
    ha, wa = img_a.shape[:2]
    hb, wb = img_b.shape[:2]

    if wb != wa:
        scaled_hb = max(1, round(hb * (wa / float(wb))))
        img_b = cv2.resize(img_b, (wa, scaled_hb), interpolation=cv2.INTER_AREA)
        hb = scaled_hb

    target_h = max(ha, hb)
    if ha < target_h:
        pad_a = np.full((target_h - ha, wa, 3), 255, dtype=np.uint8)
        img_a = np.vstack([img_a, pad_a])
    if hb < target_h:
        pad_b = np.full((target_h - hb, wa, 3), 255, dtype=np.uint8)
        img_b = np.vstack([img_b, pad_b])
    return img_a, img_b


def _boxes_intersect(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and ax + aw > bx and ay < by + bh and ay + ah > by


def analyze_visual_diff(
    baseline_png: bytes,
    current_png: bytes,
    *,
    settings: MonitorSettings | None = None,
    visual_elements: list[dict[str, Any]] | None = None,
    dom_only_visual_hint: bool = False,
    ignore_regions: list[tuple[int, int, int, int]] | None = None,
    ocr_fn: OcrCallable | None = None,
) -> tuple[float, float, list[ChangedRegion], list[dict[str, Any]]]:
    """Compare screenshots at matching dimensions via SSIM + OpenCV and run OCR only on changed regions."""
    cfg = settings or MonitorSettings()
    arr_a = np.frombuffer(baseline_png, dtype=np.uint8)
    arr_b = np.frombuffer(current_png, dtype=np.uint8)
    raw_a = cv2.imdecode(arr_a, cv2.IMREAD_COLOR)
    raw_b = cv2.imdecode(arr_b, cv2.IMREAD_COLOR)
    if raw_a is None or raw_b is None:
        raise ValueError("Could not decode baseline or current screenshot PNG.")

    aligned_a, aligned_b = _align_images(raw_a, raw_b)
    del arr_a, arr_b, raw_a, raw_b
    gray_a = cv2.cvtColor(aligned_a, cv2.COLOR_BGR2GRAY)
    gray_b = cv2.cvtColor(aligned_b, cv2.COLOR_BGR2GRAY)

    h, w = gray_a.shape
    # Downsample very tall/large screenshots before float64 SSIM to avoid 400+ MiB memory spikes,
    # while keeping pixel-diff masks and bounding boxes at full native resolution.
    if h * w > 1_500_000:
        scale = 0.5
        sw = max(3, int(round(w * scale)))
        sh = max(3, int(round(h * scale)))
        s_gray_a = cv2.resize(gray_a, (sw, sh), interpolation=cv2.INTER_AREA)
        s_gray_b = cv2.resize(gray_b, (sw, sh), interpolation=cv2.INTER_AREA)
        win_size = min(7, sh if sh % 2 == 1 else sh - 1, sw if sw % 2 == 1 else sw - 1)
        if win_size >= 3:
            ssim_score, diff_map = structural_similarity(
                s_gray_a,
                s_gray_b,
                full=True,
                win_size=win_size,
                data_range=255,
            )
            ssim_diff_small = np.clip((1.0 - diff_map) * 255.0, 0, 255).astype(np.uint8)
            ssim_diff = cv2.resize(ssim_diff_small, (w, h), interpolation=cv2.INTER_LINEAR)
            del diff_map, ssim_diff_small
        else:
            abs_tmp = cv2.absdiff(s_gray_a, s_gray_b)
            ssim_score = float(1.0 - np.mean(abs_tmp) / 255.0)
            ssim_diff = cv2.resize(abs_tmp, (w, h), interpolation=cv2.INTER_LINEAR)
            del abs_tmp
        del s_gray_a, s_gray_b
    else:
        win_size = min(7, h if h % 2 == 1 else h - 1, w if w % 2 == 1 else w - 1)
        if win_size >= 3:
            ssim_score, diff_map = structural_similarity(
                gray_a,
                gray_b,
                full=True,
                win_size=win_size,
                data_range=255,
            )
            ssim_diff = np.clip((1.0 - diff_map) * 255.0, 0, 255).astype(np.uint8)
            del diff_map
        else:
            abs_tmp = cv2.absdiff(gray_a, gray_b)
            ssim_score = float(1.0 - np.mean(abs_tmp) / 255.0)
            ssim_diff = abs_tmp

    # Include per-channel BGR pixel difference alongside grayscale SSIM so isoluminant color shifts are detected.
    abs_diff_gray = cv2.absdiff(gray_a, gray_b)
    del gray_a, gray_b
    abs_diff_bgr = cv2.absdiff(aligned_a, aligned_b)
    del aligned_a
    max_channel_diff = np.max(abs_diff_bgr, axis=2)
    del abs_diff_bgr
    combined_mask = ((ssim_diff > 28) | (abs_diff_gray > 18) | (max_channel_diff > 18)).astype(np.uint8) * 255
    del ssim_diff, abs_diff_gray, max_channel_diff
    for rx, ry, rw, rh in ignore_regions or []:
        x1 = max(0, int(rx) - 2)
        y1 = max(0, int(ry) - 2)
        x2 = min(w, int(rx) + int(rw) + 2)
        y2 = min(h, int(ry) + int(rh) + 2)
        if x2 > x1 and y2 > y1:
            combined_mask[y1:y2, x1:x2] = 0
    changed_pixels = int(np.count_nonzero(combined_mask))
    total_pixels = max(1, h * w)
    visual_diff_ratio = round(changed_pixels / float(total_pixels), 6)

    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (11, 11))
    dilated = cv2.dilate(combined_mask, kernel, iterations=2)
    contours, _ = cv2.findContours(dilated, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    del dilated

    visual_boxes: list[tuple[str, tuple[int, int, int, int]]] = []
    for el in visual_elements or []:
        bbox = el.get("bbox")
        if isinstance(bbox, list) and len(bbox) == 4:
            visual_boxes.append(
                (
                    "canvas" if el.get("kind") == "canvas" else "image",
                    (int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3])),
                )
            )

    regions: list[ChangedRegion] = []
    for contour in contours:
        x, y, bw, bh = cv2.boundingRect(contour)
        box_area = bw * bh
        if box_area < cfg.min_region_area or bw < 6 or bh < 6:
            continue
        roi_mask = combined_mask[y : y + bh, x : x + bw]
        roi_ratio = round(float(np.count_nonzero(roi_mask)) / float(max(1, box_area)), 4)

        region_type: str = "visual"
        for kind, vbox in visual_boxes:
            if _boxes_intersect((x, y, bw, bh), vbox):
                region_type = kind
                break

        regions.append(
            ChangedRegion(
                x=int(x),
                y=int(y),
                width=int(bw),
                height=int(bh),
                area=int(box_area),
                change_ratio=roi_ratio,
                region_type=region_type,  # type: ignore[arg-type]
            )
        )

    regions.sort(key=lambda r: r.area, reverse=True)

    # Selective OCR ONLY on relevant changed image/canvas regions (or visual-only CSS/image changes).
    ocr_runner = ocr_fn or _default_ocr_region
    ocr_findings: list[dict[str, Any]] = []
    ocr_count = 0
    for region in regions:
        if ocr_count >= cfg.max_ocr_regions:
            break
        is_relevant = region.region_type in {"image", "canvas"} or (
            dom_only_visual_hint and region.region_type == "visual"
        )
        if not is_relevant:
            continue
        crop = aligned_b[
            region.y : min(aligned_b.shape[0], region.y + region.height),
            region.x : min(aligned_b.shape[1], region.x + region.width),
        ]
        if crop.size == 0:
            continue
        ocr_text, ocr_status = ocr_runner(crop)
        region.ocr_text = ocr_text
        region.ocr_status = ocr_status
        ocr_count += 1
        if ocr_text:
            ocr_findings.append(
                {
                    "region": [region.x, region.y, region.width, region.height],
                    "region_type": region.region_type,
                    "text": ocr_text,
                    "prices": extract_prices(ocr_text),
                }
            )

    return float(ssim_score), visual_diff_ratio, regions, ocr_findings


def confirm_persistent_changes(
    *,
    baseline_png: bytes,
    initial_regions: list[ChangedRegion],
    initial_semantic_changes: list[SemanticChange],
    confirm_png: bytes,
    confirm_snapshot: dict[str, Any],
    baseline_snapshot: dict[str, Any],
    settings: MonitorSettings | None = None,
) -> tuple[list[ChangedRegion], list[SemanticChange], int]:
    """Filter out transient animations/content that disappeared during short-delay confirmation."""
    cfg = settings or MonitorSettings()
    filtered_count = 0

    arr_base = np.frombuffer(baseline_png, dtype=np.uint8)
    arr_conf = np.frombuffer(confirm_png, dtype=np.uint8)
    raw_base_bgr = cv2.imdecode(arr_base, cv2.IMREAD_COLOR)
    raw_conf_bgr = cv2.imdecode(arr_conf, cv2.IMREAD_COLOR)

    confirmed_regions: list[ChangedRegion] = []
    if raw_base_bgr is not None and raw_conf_bgr is not None:
        base_bgr, conf_bgr = _align_images(raw_base_bgr, raw_conf_bgr)
        del raw_base_bgr, raw_conf_bgr
        for region in initial_regions:
            x2 = min(base_bgr.shape[1], region.x + region.width)
            y2 = min(base_bgr.shape[0], region.y + region.height)
            if x2 <= region.x or y2 <= region.y:
                continue
            roi_diff = np.max(
                cv2.absdiff(base_bgr[region.y : y2, region.x : x2], conf_bgr[region.y : y2, region.x : x2]),
                axis=2,
            )
            persistent_ratio = float(np.count_nonzero(roi_diff > 18)) / float(max(1, roi_diff.size))
            if persistent_ratio >= 0.01:
                region.confirmed = True
                confirmed_regions.append(region)
            else:
                filtered_count += 1
    else:
        confirmed_regions = list(initial_regions)

    # Re-run semantic comparison against confirmation capture; discard changes that vanished.
    confirm_semantic = analyze_semantic_dom_diff(baseline_snapshot, confirm_snapshot)
    confirm_keys = {(c.change_type, c.element_key, c.new_value) for c in confirm_semantic}
    confirmed_semantic: list[SemanticChange] = []
    for change in initial_semantic_changes:
        sig = (change.change_type, change.element_key, change.new_value)
        # Never automatically discard genuine price/product/promotion changes unless they truly vanished.
        is_critical = change.change_type == "price_changed" or bool(
            PROMO_HINT_RE.search(change.summary)
        )
        if sig in confirm_keys:
            confirmed_semantic.append(change)
        elif is_critical and any(
            c.change_type == change.change_type and c.element_key == change.element_key
            for c in confirm_semantic
        ):
            confirmed_semantic.append(change)
        else:
            filtered_count += 1

    # Conservative fallback: if critical price/product changes appeared in confirm_semantic, keep them.
    if not confirmed_semantic and confirm_semantic:
        confirmed_semantic = confirm_semantic

    if len(confirmed_regions) == 0 and len(confirmed_semantic) == 0:
        return [], [], filtered_count
    return confirmed_regions, confirmed_semantic, max(0, filtered_count)


def summarize_classifications(
    semantic_changes: list[SemanticChange],
    changed_regions: list[ChangedRegion],
    ocr_findings: list[dict[str, Any]],
) -> list[str]:
    """Produce deduplicated ordered list of change classifications."""
    ordered: list[str] = []
    seen: set[str] = set()
    for item in semantic_changes:
        if item.change_type not in seen:
            seen.add(item.change_type)
            ordered.append(item.change_type)
    for finding in ocr_findings:
        if finding.get("prices") and "price_changed" not in seen:
            seen.add("price_changed")
            ordered.append("price_changed")
    if changed_regions and not ordered:
        ordered.append("css_or_visual_changed")
    return ordered


# ---------------------------------------------------------------------------
# Phase 3: DOM Normalizer, Component/Structured/Layout Extractors & Merkle Tree
# ---------------------------------------------------------------------------

VOID_HTML_TAGS: frozenset[str] = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)
AD_NOISE_RE = re.compile(
    r"(?:^|[\s_-])(?:ad-slot|ad-banner|ad-container|ad-unit|advertisement|advert|adsbygoogle|google_ads|sponsored-ad|doubleclick|taboola|outbrain|googletagmanager|google-analytics)(?:$|[\s_-])",
    re.IGNORECASE,
)
LOADING_PLACEHOLDER_RE = re.compile(
    r"(?:^|[\s_-])(?:skeleton(?:-loader|-box)?|loading-placeholder|shimmer(?:-box)?|loading-spinner)(?:$|[\s_-])",
    re.IGNORECASE,
)
ANALYTICS_URL_HINT_RE = re.compile(
    r"(?:googletagmanager\.com|google-analytics\.com|doubleclick\.net|connect\.facebook\.net|hotjar\.com|mixpanel\.com|segment\.com/analytics)",
    re.IGNORECASE,
)
VOLATILE_ATTR_RE = re.compile(
    r"^(?:nonce|data-csrf.*|data-session.*|data-token.*|data-nonce.*|data-timestamp.*|data-gtm.*|data-analytics.*|data-render-id|data-reactid|data-ad-.*)$",
    re.IGNORECASE,
)
VOLATILE_CAROUSEL_CLASS_RE = re.compile(
    r"^(?:(?:slick|swiper|owl|carousel|slider)[_-](?:active|current|center|prev|next|hidden|cloned)|carousel-item-(?:next|prev|start|end)|[A-Za-z0-9_]*[Cc]arousel[_-](?:active|current|prev|next|hidden)__[A-Za-z0-9_-]+)$"
)
CAROUSEL_CONTAINER_CLASS_RE = re.compile(r"\b(?:carousel|slick-|swiper-|slider)\b", re.IGNORECASE)
COMP_TOKEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pagination", re.compile(r"\b(?:pagination|pager|page-numbers|page-nav)\b", re.IGNORECASE)),
    ("filters", re.compile(r"\b(?:filters?|facets?|refine|sort-by)\b", re.IGNORECASE)),
    ("product_grid", re.compile(r"\b(?:product-grid|product-list|products-grid|catalog|catalogue|search-results|collection-grid)\b", re.IGNORECASE)),
    ("banner", re.compile(r"\b(?:hero|banner|carousel|jumbotron|promo-banner)\b", re.IGNORECASE)),
    ("sidebar", re.compile(r"\b(?:sidebar|side-rail|complementary)\b", re.IGNORECASE)),
    ("navigation", re.compile(r"\b(?:navbar|nav-menu|main-nav|navigation|breadcrumbs?|menu)\b", re.IGNORECASE)),
    ("footer", re.compile(r"\b(?:footer|site-footer|page-footer)\b", re.IGNORECASE)),
    ("header", re.compile(r"\b(?:header|site-header|topbar|masthead)\b", re.IGNORECASE)),
)
CATEGORY_HINT_RE = re.compile(r"\b(?:categor(?:y|ies)|dept|departments?)\b", re.IGNORECASE)
TAB_HINT_RE = re.compile(r"\b(?:tabs?|tab-item|tab-link|tablist)\b", re.IGNORECASE)


def _canonical_sha256(payload: Any) -> str:
    """Compute deterministic SHA-256 hex digest over canonical JSON."""
    serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _build_selector_hint(tag: str, attrs: dict[str, str], stable_id: str | None) -> str:
    """Build a generic, readable CSS selector hint without site-specific hardcoding."""
    if stable_id:
        if attrs.get("data-testid") == stable_id:
            return f"{tag}[data-testid='{stable_id}']"
        if attrs.get("data-product-id") == stable_id:
            return f"{tag}[data-product-id='{stable_id}']"
        if attrs.get("data-sku") == stable_id:
            return f"{tag}[data-sku='{stable_id}']"
        if attrs.get("id") == stable_id:
            return f"#{stable_id}"
        return f"{tag}[name='{stable_id}']"
    role = (attrs.get("role") or "").strip().lower()
    if role:
        return f"{tag}[role='{role}']"
    classes = [
        c
        for c in (attrs.get("class") or "").split()
        if c and not VOLATILE_ID_RE.match(c) and not VOLATILE_CAROUSEL_CLASS_RE.match(c)
    ]
    if classes:
        return f"{tag}.{'.'.join(classes[:2])}"
    return tag


def _classify_component_type(tag: str, attrs: dict[str, str]) -> str | None:
    """Classify an HTML element into one of the 9 major component types generically."""
    role = (attrs.get("role") or "").strip().lower()
    hint_blob = " ".join(
        filter(None, [attrs.get("class"), attrs.get("id"), attrs.get("aria-label"), attrs.get("data-testid")])
    )

    if tag == "footer" or role == "contentinfo":
        return "footer"
    if tag == "header":
        return "header"
    if tag == "nav" or role == "navigation":
        if COMP_TOKEN_PATTERNS[0][1].search(hint_blob):
            return "pagination"
        return "navigation"
    if tag == "aside" or role == "complementary":
        if COMP_TOKEN_PATTERNS[1][1].search(hint_blob):
            return "filters"
        return "sidebar"
    if role == "banner":
        return "header" if "header" in hint_blob.lower() else "banner"

    for comp_type, pattern in COMP_TOKEN_PATTERNS:
        if pattern.search(hint_blob):
            return comp_type

    if tag in {"main", "section", "article"} or role == "main":
        is_card_item = bool(
            attrs.get("data-product-id")
            or attrs.get("data-sku")
            or attrs.get("data-item-id")
            or CARD_HINT_RE.search(attrs.get("class") or "")
        )
        if tag in {"article", "section"} and is_card_item:
            return None
        return "main_section"
    return None


class _Phase3DOMParser(HTMLParser):
    """Single-pass DOM normalizer + component and structured entity extractor."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._noise_tags: list[str] = []
        self._node_stack: list[dict[str, Any]] = []
        self._component_stack: list[dict[str, Any]] = []
        self._form_stack: list[dict[str, Any]] = []

        self.normalized_tokens: list[str] = []
        self.components: list[dict[str, Any]] = []
        self.entities: dict[str, list[dict[str, Any]]] = {
            "products": [],
            "prices": [],
            "images": [],
            "buttons": [],
            "links": [],
            "tabs": [],
            "forms": [],
            "categories": [],
            "filters": [],
            "pagination": [],
        }
        self._component_text_chunks: dict[str, list[str]] = {}
        self._component_dom_tokens: dict[str, list[str]] = {}
        self._comp_seq = 0
        self._entity_seq = 0
        self._fallback_component_id = "main_section:root"
        self._seen_product_nodes: set[int] = set()

    def _ensure_component(self) -> dict[str, Any]:
        if self._component_stack:
            return self._component_stack[-1]
        for comp in self.components:
            if comp["component_id"] == self._fallback_component_id:
                return comp
        root_comp = {
            "component_id": self._fallback_component_id,
            "component_type": "main_section",
            "label": "main_content",
            "tag": "body",
            "selector_hint": "body",
            "order_index": 0,
            "parent_component_id": None,
            "entity_count": 0,
        }
        self.components.insert(0, root_comp)
        self._component_text_chunks.setdefault(self._fallback_component_id, [])
        self._component_dom_tokens.setdefault(self._fallback_component_id, [])
        return root_comp

    def _next_entity_id(self, prefix: str) -> str:
        self._entity_seq += 1
        return f"{prefix}:{self._entity_seq}"

    @staticmethod
    def _is_ad_noise(tag: str, attrs: dict[str, str]) -> bool:
        if tag == "ins" and "adsbygoogle" in (attrs.get("class") or "").lower():
            return True
        if attrs.get("aria-busy", "").lower() == "true":
            return True
        if tag in {"img", "iframe", "script"}:
            src_val = attrs.get("src") or attrs.get("data-src") or ""
            if src_val and ANALYTICS_URL_HINT_RE.search(src_val):
                return True
        blob = " ".join(
            filter(None, [attrs.get("id"), attrs.get("class"), attrs.get("aria-label"), attrs.get("data-testid")])
        )
        return bool(blob and (AD_NOISE_RE.search(blob) or LOADING_PLACEHOLDER_RE.search(blob)))

    @staticmethod
    def _clean_attrs(attrs: dict[str, str]) -> dict[str, str]:
        cleaned: dict[str, str] = {}
        raw_class = attrs.get("class") or ""
        is_carousel_el = bool(CAROUSEL_CONTAINER_CLASS_RE.search(raw_class))
        for k, v in sorted(attrs.items()):
            kl = k.lower()
            if VOLATILE_ATTR_RE.match(kl) or kl.startswith("on"):
                continue
            val = (v or "").strip()
            if kl == "id" and is_volatile_id(val):
                continue
            if is_carousel_el and kl in {"tabindex", "aria-hidden"}:
                continue
            if kl == "class":
                kept_classes = [
                    c for c in val.split() if c and not VOLATILE_CAROUSEL_CLASS_RE.match(c)
                ]
                val = normalize_text(" ".join(kept_classes))
            elif kl == "style" and is_carousel_el:
                decls = [
                    d.strip()
                    for d in val.split(";")
                    if d.strip()
                    and not d.strip().lower().startswith(("transition", "transform", "will-change"))
                ]
                val = normalize_text("; ".join(decls))
            elif kl in {"href", "src", "action", "data-src"}:
                val = normalize_url(val) or val
            else:
                val = normalize_text(val)
            if val or kl in {"disabled", "checked", "selected", "required"}:
                cleaned[kl] = val
        return cleaned

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()

        if tag in IGNORED_TAGS or tag == "svg":
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        if self._noise_tags:
            if tag not in VOID_HTML_TAGS:
                self._noise_tags.append(tag)
            return

        raw_attrs = {k.lower(): (v or "") for k, v in attrs_list}
        if self._is_ad_noise(tag, raw_attrs):
            if tag not in VOID_HTML_TAGS:
                self._noise_tags.append(tag)
            return

        cleaned_attrs = self._clean_attrs(raw_attrs)
        stable_id = _SemanticHTMLParser._extract_stable_id(raw_attrs)
        selector_hint = _build_selector_hint(tag, raw_attrs, stable_id)
        attr_str = "".join(f' {k}="{v}"' for k, v in cleaned_attrs.items())
        self.normalized_tokens.append(f"<{tag}{attr_str}>")

        # Component detection
        comp_type = _classify_component_type(tag, raw_attrs)
        pushed_component = False
        if comp_type is not None:
            self._comp_seq += 1
            parent_comp_id = self._component_stack[-1]["component_id"] if self._component_stack else None
            label = normalize_text(
                raw_attrs.get("aria-label") or stable_id or comp_type
            ) or comp_type
            comp_id = f"{comp_type}:{stable_id or self._comp_seq}"
            if any(c["component_id"] == comp_id for c in self.components):
                comp_id = f"{comp_type}:{self._comp_seq}"
            comp_obj = {
                "component_id": comp_id,
                "component_type": comp_type,
                "label": label,
                "tag": tag,
                "selector_hint": selector_hint,
                "order_index": self._comp_seq,
                "parent_component_id": parent_comp_id,
                "entity_count": 0,
            }
            self.components.append(comp_obj)
            self._component_text_chunks.setdefault(comp_id, [])
            self._component_dom_tokens.setdefault(comp_id, [])
            self._component_stack.append(comp_obj)
            pushed_component = True

        active_comp = self._ensure_component()
        if tag not in {"link", "meta"}:
            self._component_dom_tokens.setdefault(active_comp["component_id"], []).append(
                f"<{tag}{attr_str}>"
            )

        pushed_form = False
        if tag == "form":
            form_obj = {
                "entity_id": self._next_entity_id("form"),
                "component_id": active_comp["component_id"],
                "component_type": active_comp["component_type"],
                "action": normalize_url(raw_attrs.get("action")) or raw_attrs.get("action") or "",
                "method": (raw_attrs.get("method") or "get").lower(),
                "selector_hint": selector_hint,
                "fields": [],
            }
            self.entities["forms"].append(form_obj)
            active_comp["entity_count"] += 1
            self._form_stack.append(form_obj)
            pushed_form = True

        if tag in {"input", "select", "textarea"} and self._form_stack:
            self._form_stack[-1]["fields"].append(
                {
                    "tag": tag,
                    "type": (raw_attrs.get("type") or ("select" if tag == "select" else "text")).lower(),
                    "name": raw_attrs.get("name") or stable_id or "",
                }
            )

        node = {
            "tag": tag,
            "raw_attrs": raw_attrs,
            "cleaned_attrs": cleaned_attrs,
            "stable_id": stable_id,
            "selector_hint": selector_hint,
            "component": active_comp,
            "pushed_component": pushed_component,
            "pushed_form": pushed_form,
            "text_parts": [],
            "child_links": [],
            "child_images": [],
            "select_options": [],
            "in_category_ctx": bool(
                CATEGORY_HINT_RE.search(
                    " ".join(filter(None, [raw_attrs.get("class"), raw_attrs.get("id"), raw_attrs.get("aria-label")]))
                )
            )
            or any(n.get("in_category_ctx") for n in self._node_stack),
        }

        href = normalize_url(raw_attrs.get("href"))
        src = normalize_url(raw_attrs.get("src") or raw_attrs.get("data-src"))
        for ancestor in reversed(self._node_stack):
            if href and href not in ancestor["child_links"]:
                ancestor["child_links"].append(href)
            if src and src not in ancestor["child_images"]:
                ancestor["child_images"].append(src)

        if tag == "option" and self._node_stack and self._node_stack[-1]["tag"] == "select":
            node["option_parent"] = self._node_stack[-1]

        self._node_stack.append(node)
        if tag in VOID_HTML_TAGS:
            self._finalize_node(is_void=True)

    def handle_startendtag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs_list)
        if tag.lower() not in VOID_HTML_TAGS and tag.lower() not in IGNORED_TAGS and tag.lower() != "svg":
            self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or self._noise_tags:
            return
        cleaned = normalize_text(data)
        if not cleaned:
            return
        self.normalized_tokens.append(cleaned)
        active_comp = self._ensure_component()
        self._component_text_chunks.setdefault(active_comp["component_id"], []).append(cleaned)
        for node in self._node_stack:
            node["text_parts"].append(cleaned)

    def _add_entity(self, bucket: str, entity: dict[str, Any], comp: dict[str, Any]) -> None:
        self.entities[bucket].append(entity)
        comp["entity_count"] += 1

    def _finalize_node(self, *, is_void: bool = False) -> None:
        if not self._node_stack:
            return
        node = self._node_stack.pop()
        tag = node["tag"]
        comp = node["component"]
        if not is_void:
            self.normalized_tokens.append(f"</{tag}>")
            self._component_dom_tokens.setdefault(comp["component_id"], []).append(f"</{tag}>")

        attrs = node["raw_attrs"]
        comp_id = comp["component_id"]
        comp_type = comp["component_type"]
        selector_hint = node["selector_hint"]
        stable_id = node["stable_id"]
        text = normalize_text(" ".join(node["text_parts"]))
        aria_label = normalize_text(attrs.get("aria-label"))
        label_text = text or aria_label

        if tag == "option" and "option_parent" in node and text:
            node["option_parent"]["select_options"].append(text)

        role = (attrs.get("role") or "").strip().lower()
        classes = attrs.get("class") or ""
        input_type = (attrs.get("type") or "").strip().lower()
        rel = (attrs.get("rel") or "").strip().lower()

        # Images
        if tag == "img":
            src = normalize_url(attrs.get("src") or attrs.get("data-src"))
            alt = normalize_text(attrs.get("alt"))
            if src or alt:
                self._add_entity(
                    "images",
                    {
                        "entity_id": self._next_entity_id("img"),
                        "component_id": comp_id,
                        "component_type": comp_type,
                        "src": src,
                        "alt": alt,
                        "stable_id": stable_id,
                        "selector_hint": selector_hint,
                    },
                    comp,
                )

        # Buttons
        if tag == "button" or role == "button" or (tag == "input" and input_type in {"button", "submit", "reset"}):
            btn_text = label_text or normalize_text(attrs.get("value"))
            if btn_text or stable_id:
                self._add_entity(
                    "buttons",
                    {
                        "entity_id": self._next_entity_id("btn"),
                        "component_id": comp_id,
                        "component_type": comp_type,
                        "text": btn_text,
                        "disabled": "disabled" in attrs or attrs.get("aria-disabled", "").lower() == "true",
                        "stable_id": stable_id,
                        "selector_hint": selector_hint,
                    },
                    comp,
                )

        # Links
        if tag == "a" and attrs.get("href"):
            href = normalize_url(attrs.get("href"))
            if href:
                self._add_entity(
                    "links",
                    {
                        "entity_id": self._next_entity_id("link"),
                        "component_id": comp_id,
                        "component_type": comp_type,
                        "text": label_text,
                        "href": href,
                        "stable_id": stable_id,
                        "selector_hint": selector_hint,
                    },
                    comp,
                )
                if node["in_category_ctx"]:
                    self._add_entity(
                        "categories",
                        {
                            "entity_id": self._next_entity_id("cat"),
                            "component_id": comp_id,
                            "component_type": comp_type,
                            "name": label_text or href,
                            "href": href,
                            "stable_id": stable_id,
                            "selector_hint": selector_hint,
                        },
                        comp,
                    )

        # Tabs
        if role == "tab" or attrs.get("data-toggle", "").lower() == "tab" or TAB_HINT_RE.search(classes):
            if label_text or stable_id:
                self._add_entity(
                    "tabs",
                    {
                        "entity_id": self._next_entity_id("tab"),
                        "component_id": comp_id,
                        "component_type": comp_type,
                        "text": label_text,
                        "selected": attrs.get("aria-selected", "").lower() == "true" or "active" in classes.lower(),
                        "stable_id": stable_id,
                        "selector_hint": selector_hint,
                    },
                    comp,
                )

        # Filters
        is_filter_control = (
            tag == "select"
            or (tag == "input" and input_type in {"checkbox", "radio", "range"})
            or (
                comp_type == "filters"
                and (tag in {"button", "a"} or role == "button")
                and bool(label_text)
            )
            or (
                COMP_TOKEN_PATTERNS[1][1].search(f"{classes} {attrs.get('name') or ''} {aria_label}")
                and tag in {"select", "input", "button", "a"}
            )
        )
        if is_filter_control:
            self._add_entity(
                "filters",
                {
                    "entity_id": self._next_entity_id("filter"),
                    "component_id": comp_id,
                    "component_type": comp_type,
                    "label": label_text or normalize_text(attrs.get("name")),
                    "control_type": tag if tag == "select" else (input_type or tag),
                    "name": attrs.get("name") or "",
                    "value": attrs.get("value") or "",
                    "checked": "checked" in attrs,
                    "options": node["select_options"][:30],
                    "stable_id": stable_id,
                    "selector_hint": selector_hint,
                },
                comp,
            )

        # Pagination
        is_pagination_control = (
            rel in {"next", "prev", "previous"}
            or "next page" in aria_label.lower()
            or "previous page" in aria_label.lower()
            or (comp_type == "pagination" and (tag in {"a", "button"} or role == "button") and bool(label_text))
        )
        if is_pagination_control:
            self._add_entity(
                "pagination",
                {
                    "entity_id": self._next_entity_id("page"),
                    "component_id": comp_id,
                    "component_type": comp_type,
                    "label": label_text,
                    "href": normalize_url(attrs.get("href")),
                    "active": attrs.get("aria-current", "").lower() == "page" or "active" in classes.lower(),
                    "stable_id": stable_id,
                    "selector_hint": selector_hint,
                },
                comp,
            )

        # Prices
        is_price_node = (
            "price" in classes.lower()
            or "price" in (attrs.get("data-testid") or "").lower()
            or attrs.get("itemprop", "").lower() == "price"
        )
        if is_price_node and text:
            prices = extract_prices(text)
            if prices or text:
                self._add_entity(
                    "prices",
                    {
                        "entity_id": self._next_entity_id("price"),
                        "component_id": comp_id,
                        "component_type": comp_type,
                        "values": prices or [text],
                        "raw_text": text[:120],
                        "stable_id": stable_id,
                        "selector_hint": selector_hint,
                    },
                    comp,
                )

        # Products
        is_product = bool(
            attrs.get("data-product-id")
            or attrs.get("data-sku")
            or attrs.get("data-item-id")
            or (tag in {"article", "div", "li", "section"} and CARD_HINT_RE.search(classes))
        )
        if is_product and (text or node["child_links"] or node["child_images"]):
            prices = extract_prices(text)
            self._add_entity(
                "products",
                {
                    "entity_id": self._next_entity_id("prod"),
                    "component_id": comp_id,
                    "component_type": comp_type,
                    "title": text[:140],
                    "prices": prices,
                    "url": node["child_links"][0] if node["child_links"] else None,
                    "image_url": node["child_images"][0] if node["child_images"] else None,
                    "stable_id": stable_id,
                    "selector_hint": selector_hint,
                    "text": text[:400],
                },
                comp,
            )

        if node["pushed_form"] and self._form_stack:
            self._form_stack.pop()
        if node["pushed_component"] and self._component_stack:
            self._component_stack.pop()

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in IGNORED_TAGS or tag == "svg":
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if self._noise_tags:
            if tag in VOID_HTML_TAGS:
                return
            while self._noise_tags:
                if self._noise_tags.pop() == tag:
                    break
            return
        if tag in VOID_HTML_TAGS:
            return
        while self._node_stack:
            top_tag = self._node_stack[-1]["tag"]
            self._finalize_node()
            if top_tag == tag:
                break


def _promote_inferred_components(parser: _Phase3DOMParser) -> None:
    """Refine generic component types based on extracted child entities (layout-agnostic)."""
    products_by_comp: dict[str, int] = {}
    filters_by_comp: dict[str, int] = {}
    pagination_by_comp: dict[str, int] = {}
    for item in parser.entities["products"]:
        products_by_comp[item["component_id"]] = products_by_comp.get(item["component_id"], 0) + 1
    for item in parser.entities["filters"]:
        filters_by_comp[item["component_id"]] = filters_by_comp.get(item["component_id"], 0) + 1
    for item in parser.entities["pagination"]:
        pagination_by_comp[item["component_id"]] = pagination_by_comp.get(item["component_id"], 0) + 1

    reclassified: dict[str, str] = {}
    for comp in parser.components:
        cid = comp["component_id"]
        if comp["component_type"] == "main_section" and products_by_comp.get(cid, 0) >= 2:
            comp["component_type"] = "product_grid"
            reclassified[cid] = "product_grid"
        elif comp["component_type"] in {"sidebar", "main_section"} and filters_by_comp.get(cid, 0) >= 2:
            comp["component_type"] = "filters"
            reclassified[cid] = "filters"
        elif comp["component_type"] == "navigation" and pagination_by_comp.get(cid, 0) >= 2:
            comp["component_type"] = "pagination"
            reclassified[cid] = "pagination"

    if reclassified:
        for bucket in parser.entities.values():
            for entity in bucket:
                new_type = reclassified.get(entity["component_id"])
                if new_type:
                    entity["component_type"] = new_type


def extract_layout_metadata(
    components: list[dict[str, Any]],
    entities: dict[str, list[dict[str, Any]]],
    live_elements: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Combine live Playwright bounding boxes/visibility with extracted components and entities."""
    if not live_elements:
        return []

    comp_lookup: dict[str, str] = {}
    for comp in components:
        comp_lookup[comp["selector_hint"]] = comp["component_id"]
        comp_lookup[comp["label"].lower()] = comp["component_id"]

    layout_items: list[dict[str, Any]] = []
    seen: set[tuple[str, int, int, int, int]] = set()
    for el in live_elements:
        bbox = el.get("bbox")
        if not (isinstance(bbox, list) and len(bbox) == 4):
            continue
        x, y, w, h = (int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3]))
        selector = str(el.get("selector") or el.get("tag") or "element")
        dedup_key = (selector, x, y, w, h)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        raw_parent = str(el.get("parent_component") or "")
        parent_comp = comp_lookup.get(raw_parent) or comp_lookup.get(raw_parent.lower()) or (
            raw_parent or "main_section:root"
        )
        layout_items.append(
            {
                "selector": selector,
                "stable_id": el.get("stable_id") or None,
                "element_type": str(el.get("element_type") or el.get("kind") or el.get("tag") or "element"),
                "x": x,
                "y": y,
                "width": w,
                "height": h,
                "visible": bool(el.get("visible", w > 0 and h > 0)),
                "parent_component": parent_comp,
            }
        )
    return layout_items


def build_merkle_tree(
    *,
    page_title: str,
    components: list[dict[str, Any]],
    entities: dict[str, list[dict[str, Any]]],
    component_text_chunks: dict[str, list[str]],
    component_dom_tokens: dict[str, list[str]] | None = None,
) -> tuple[str, dict[str, str], list[dict[str, str]]]:
    """Build hierarchical element -> component/section -> page Merkle hashes."""
    element_hashes: list[dict[str, str]] = []
    hashes_by_component: dict[str, list[dict[str, str]]] = {
        comp["component_id"]: [] for comp in components
    }

    for entity_type in sorted(entities.keys()):
        for entity in entities[entity_type]:
            cid = str(entity.get("component_id") or "main_section:root")
            canonical_entity = {k: v for k, v in entity.items() if k != "entity_id"}
            ehash = _canonical_sha256({"entity_type": entity_type, "data": canonical_entity})
            entry = {
                "element_id": str(entity["entity_id"]),
                "component_id": cid,
                "element_type": entity_type,
                "hash": ehash,
            }
            element_hashes.append(entry)
            hashes_by_component.setdefault(cid, []).append(entry)

    section_hashes: dict[str, str] = {}
    section_nodes: list[dict[str, Any]] = []
    for comp in components:
        cid = comp["component_id"]
        child_entries = hashes_by_component.get(cid, [])
        text_sig = normalize_text(" ".join(component_text_chunks.get(cid, [])))
        dom_tokens_sig = "".join((component_dom_tokens or {}).get(cid, []))
        section_hash = _canonical_sha256(
            {
                "component_id": cid,
                "component_type": comp["component_type"],
                "tag": comp["tag"],
                "label": comp["label"],
                "text": text_sig,
                "dom_tokens": dom_tokens_sig,
                "children": [c["hash"] for c in child_entries],
            }
        )
        section_hashes[cid] = section_hash
        comp["section_hash"] = section_hash
        section_nodes.append(
            {
                "component_id": cid,
                "component_type": comp["component_type"],
                "hash": section_hash,
            }
        )

    page_hash = _canonical_sha256(
        {
            "page_title": normalize_text(page_title),
            "sections": section_nodes,
        }
    )
    return page_hash, section_hashes, element_hashes


_CSS_URL_RE = re.compile(r"url\(\s*['\"]?([^'\")\s]+)['\"]?\s*\)", re.IGNORECASE)
_STYLE_DECL_RE = re.compile(r"([a-zA-Z-]+)\s*:\s*([^;]+)")


class _ResourceStyleParser(HTMLParser):
    """Lightweight HTML parser extracting CSS stylesheets, inline styles, fonts/scripts/media, SVGs, and images."""

    def __init__(self, base_url: str = "") -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self._in_style = False
        self._style_buf: list[str] = []
        self._in_svg = 0
        self._svg_buf: list[str] = []
        self.stylesheets: list[str] = []
        self.inline_style_blocks: list[str] = []
        self.images: list[str] = []
        self.other_resources: list[str] = []
        self.svg_signatures: list[str] = []
        self.inline_styles: list[dict[str, str]] = []
        self._seen_stylesheets: set[str] = set()
        self._seen_images: set[str] = set()
        self._seen_other_resources: set[str] = set()

    def _norm_asset_url(self, raw: str | None) -> str | None:
        if not raw:
            return None
        cleaned = raw.strip()
        if not cleaned or cleaned.startswith(("javascript:")):
            return None
        if cleaned.startswith("data:"):
            return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:24]
        resolved = urljoin(self.base_url, cleaned) if self.base_url else cleaned
        if ANALYTICS_URL_HINT_RE.search(resolved):
            return None
        return normalize_url(resolved) or resolved

    def _add_other_resource(self, kind: str, raw_url: str | None) -> None:
        norm = self._norm_asset_url(raw_url)
        if not norm:
            return
        entry = f"{kind}:{norm}"
        if entry not in self._seen_other_resources:
            self._seen_other_resources.add(entry)
            self.other_resources.append(entry)

    def _collect_css_urls(self, css_text: str) -> None:
        for match in _CSS_URL_RE.finditer(css_text):
            raw = match.group(1)
            norm = self._norm_asset_url(raw)
            if not norm:
                continue
            low = norm.lower()
            if any(ext in low for ext in (".woff2", ".woff", ".ttf", ".otf", ".eot")):
                self._add_other_resource("font", norm)
            elif norm not in self._seen_images:
                self._seen_images.add(norm)
                self.images.append(norm)

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attrs = {k.lower(): (v or "") for k, v in attrs_list}
        if tag == "svg":
            self._in_svg += 1
            kept = " ".join(f"{k}={attrs[k]}" for k in sorted(attrs) if not VOLATILE_ATTR_RE.match(k))
            self._svg_buf.append(f"<svg {kept}>")
            return
        if self._in_svg > 0:
            kept = " ".join(f"{k}={attrs[k]}" for k in sorted(attrs))
            self._svg_buf.append(f"<{tag} {kept}>")
            return
        if tag == "style":
            self._in_style = True
            self._style_buf = []
        elif tag == "link":
            rel = attrs.get("rel", "").lower()
            as_attr = attrs.get("as", "").lower()
            if "stylesheet" in rel or as_attr == "style":
                norm = self._norm_asset_url(attrs.get("href"))
                if norm and norm not in self._seen_stylesheets:
                    self._seen_stylesheets.add(norm)
                    self.stylesheets.append(norm)
            elif "icon" in rel or as_attr in {"font", "image"} or "preload" in rel:
                self._add_other_resource(as_attr or "link", attrs.get("href"))
        elif tag == "script" and attrs.get("src"):
            self._add_other_resource("script", attrs.get("src"))
        elif tag == "video":
            for attr in ("src", "poster"):
                if attrs.get(attr):
                    self._add_other_resource(f"video_{attr}", attrs.get(attr))
        elif tag == "img":
            for attr in ("src", "data-src"):
                norm = self._norm_asset_url(attrs.get(attr))
                if norm and norm not in self._seen_images:
                    self._seen_images.add(norm)
                    self.images.append(norm)
            srcset = attrs.get("srcset", "")
            for part in srcset.split(","):
                cand = part.strip().split(" ")[0] if part.strip() else ""
                norm = self._norm_asset_url(cand)
                if norm and norm not in self._seen_images:
                    self._seen_images.add(norm)
                    self.images.append(norm)
        elif tag == "source":
            srcset = attrs.get("srcset") or attrs.get("src") or ""
            for part in srcset.split(","):
                cand = part.strip().split(" ")[0] if part.strip() else ""
                norm = self._norm_asset_url(cand)
                if norm and norm not in self._seen_images:
                    self._seen_images.add(norm)
                    self.images.append(norm)

        inline_style = attrs.get("style", "").strip()
        if inline_style:
            self._collect_css_urls(inline_style)
            decls: dict[str, str] = {}
            for prop, val in _STYLE_DECL_RE.findall(inline_style):
                decls[prop.strip().lower()] = " ".join(val.split()).lower()
            if decls:
                ident = attrs.get("id") or attrs.get("data-testid") or attrs.get("class") or tag
                self.inline_styles.append(
                    {
                        "selector": f"{tag}#{ident[:48]}" if ident != tag else tag,
                        "style": ";".join(f"{k}:{decls[k]}" for k in sorted(decls)),
                    }
                )

    def handle_data(self, data: str) -> None:
        if self._in_style:
            self._style_buf.append(data)
        elif self._in_svg > 0 and data.strip():
            self._svg_buf.append(" ".join(data.split()))

    def handle_endtag(self, tag: str) -> None:
        tl = tag.lower()
        if self._in_svg > 0:
            self._svg_buf.append(f"</{tl}>")
            if tl == "svg":
                self._in_svg = max(0, self._in_svg - 1)
                if self._in_svg == 0:
                    sig = hashlib.sha256("".join(self._svg_buf).encode("utf-8")).hexdigest()[:24]
                    self.svg_signatures.append(sig)
                    self._svg_buf = []
            return
        if tl == "style" and self._in_style:
            self._in_style = False
            css_text = " ".join("".join(self._style_buf).split())
            if css_text:
                self._collect_css_urls(css_text)
                self.inline_style_blocks.append(hashlib.sha256(css_text.encode("utf-8")).hexdigest())
            self._style_buf = []


_RGB_RE = re.compile(
    r"^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*([0-9.]+))?\s*\)$",
    re.IGNORECASE,
)


def _normalize_css_color(raw_val: str | None) -> str:
    """Normalize opaque rgb/rgba/hex CSS color values into lowercase #rrggbb hex strings."""
    val = (raw_val or "").strip()
    if not val:
        return ""
    m = _RGB_RE.match(val)
    if m:
        r, g, b = (max(0, min(255, int(m.group(i)))) for i in (1, 2, 3))
        alpha_raw = m.group(4)
        if alpha_raw is None or float(alpha_raw) >= 0.999:
            return f"#{r:02x}{g:02x}{b:02x}"
        return f"rgba({r}, {g}, {b}, {float(alpha_raw):g})"
    if re.fullmatch(r"#[0-9a-f]{3}", val, re.IGNORECASE):
        return "#" + "".join(ch * 2 for ch in val[1:]).lower()
    if re.fullmatch(r"#[0-9a-f]{6}", val, re.IGNORECASE):
        return val.lower()
    return val


def _color_channel_distance(color_a: str, color_b: str) -> int | None:
    """Return max per-channel (R/G/B) distance for two #rrggbb colors, or None if not opaque hex."""
    if not (re.fullmatch(r"#[0-9a-f]{6}", color_a) and re.fullmatch(r"#[0-9a-f]{6}", color_b)):
        return None
    return max(
        abs(int(color_a[1:3], 16) - int(color_b[1:3], 16)),
        abs(int(color_a[3:5], 16) - int(color_b[3:5], 16)),
        abs(int(color_a[5:7], 16) - int(color_b[5:7], 16)),
    )


def extract_resource_and_style_fingerprints(
    html: str,
    *,
    base_url: str = "",
    live_styles: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Extract normalized CSS, image, and computed style fingerprints independent of DOM text."""
    parser = _ResourceStyleParser(base_url=base_url)
    parser.feed(html or "")
    parser.close()

    normalized_live_styles: list[dict[str, str]] = []
    live_images: list[str] = []
    stylesheet_rules_hashes: list[str] = []
    seen_live_imgs = set(parser.images)
    for entry in (live_styles or [])[:350]:
        sel = str(entry.get("selector") or entry.get("tag") or "el")[:100]
        rules_hash = str(entry.get("stylesheetRulesHash") or "").strip()
        if rules_hash and rules_hash not in stylesheet_rules_hashes:
            stylesheet_rules_hashes.append(rules_hash)
        item = {
            "selector": sel,
            "color": _normalize_css_color(str(entry.get("color") or "")),
            "backgroundColor": _normalize_css_color(str(entry.get("backgroundColor") or "")),
            "borderColor": _normalize_css_color(str(entry.get("borderColor") or "")),
            "borderWidth": str(entry.get("borderWidth") or ""),
            "borderRadius": str(entry.get("borderRadius") or ""),
            "boxShadow": str(entry.get("boxShadow") or ""),
            "backgroundImage": str(entry.get("backgroundImage") or ""),
            "fontFamily": str(entry.get("fontFamily") or ""),
            "fontSize": str(entry.get("fontSize") or ""),
            "fontWeight": str(entry.get("fontWeight") or ""),
            "textAlign": str(entry.get("textAlign") or ""),
            "padding": str(entry.get("padding") or ""),
            "margin": str(entry.get("margin") or ""),
            "width": str(entry.get("width") or ""),
            "height": str(entry.get("height") or ""),
            "position": str(entry.get("position") or ""),
            "display": str(entry.get("display") or ""),
            "flexDirection": str(entry.get("flexDirection") or ""),
            "justifyContent": str(entry.get("justifyContent") or ""),
            "alignItems": str(entry.get("alignItems") or ""),
            "gap": str(entry.get("gap") or ""),
            "gridTemplateColumns": str(entry.get("gridTemplateColumns") or ""),
            "visibility": str(entry.get("visibility") or ""),
            "opacity": str(entry.get("opacity") or ""),
            "imgDimensions": str(entry.get("imgDimensions") or ""),
        }
        normalized_live_styles.append(item)
        current_src = str(entry.get("currentSrc") or "").strip()
        if current_src:
            norm_img = normalize_url(urljoin(base_url, current_src) if base_url else current_src) or current_src
            if norm_img and norm_img not in seen_live_imgs:
                seen_live_imgs.add(norm_img)
                live_images.append(norm_img)
        bg_img = item["backgroundImage"]
        if bg_img and bg_img != "none":
            for match in _CSS_URL_RE.finditer(bg_img):
                norm_bg = normalize_url(urljoin(base_url, match.group(1)) if base_url else match.group(1)) or match.group(1)
                if norm_bg and norm_bg not in seen_live_imgs:
                    seen_live_imgs.add(norm_bg)
                    live_images.append(norm_bg)

    all_images = sorted(set(parser.images) | set(live_images))
    stylesheets = sorted(parser.stylesheets)
    other_resources = sorted(parser.other_resources)
    svg_signatures = list(parser.svg_signatures)
    style_blocks = sorted(parser.inline_style_blocks)
    inline_styles = sorted(parser.inline_styles, key=lambda x: (x["selector"], x["style"]))[:200]
    stylesheet_rules_hashes.sort()

    css_hash = _canonical_sha256(
        {
            "stylesheets": stylesheets,
            "inline_style_blocks": style_blocks,
            "inline_styles": inline_styles,
            "stylesheet_rules_hashes": stylesheet_rules_hashes,
        }
    )
    image_hash = _canonical_sha256(
        {"images": all_images, "other_resources": other_resources, "svg_signatures": svg_signatures}
    )
    visual_style_hash = _canonical_sha256(
        {
            "inline_styles": inline_styles,
            "live_styles": normalized_live_styles,
            "stylesheet_rules_hashes": stylesheet_rules_hashes,
            "svg_signatures": svg_signatures,
        }
    )
    resources_hash = _canonical_sha256(
        {
            "css_hash": css_hash,
            "image_hash": image_hash,
            "visual_style_hash": visual_style_hash,
        }
    )

    return {
        "stylesheets": stylesheets,
        "inline_style_blocks": style_blocks,
        "inline_styles": inline_styles,
        "images": all_images,
        "other_resources": other_resources,
        "svg_signatures": svg_signatures,
        "live_styles": normalized_live_styles,
        "css_hash": css_hash,
        "image_hash": image_hash,
        "visual_style_hash": visual_style_hash,
        "resources_hash": resources_hash,
    }


API_SENSITIVE_KEYS: frozenset[str] = frozenset(
    {
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "secret",
        "client_secret",
        "password",
        "passwd",
        "api_key",
        "apikey",
        "authorization",
        "auth",
        "session",
        "session_id",
        "sessionid",
        "cookie",
        "cookies",
        "jwt",
        "bearer",
        "credential",
        "credentials",
        "private_key",
        "csrf",
        "csrftoken",
    }
)

API_VOLATILE_KEYS: frozenset[str] = frozenset(
    {
        "timestamp",
        "ts",
        "created_at",
        "updated_at",
        "server_time",
        "servertime",
        "request_id",
        "requestid",
        "trace_id",
        "traceid",
        "correlation_id",
        "nonce",
        "uuid",
        "etag",
        "expires_in",
        "cache_buster",
        "cb",
        "rendered_at",
        "generated_at",
        "uptime",
        "latency_ms",
        "elapsed_ms",
    }
)

API_PRICE_KEYS: frozenset[str] = frozenset(
    {"price", "amount", "cost", "mrp", "tariff", "fee", "discount", "monthly_price", "upfront_price", "sale_price"}
)
API_AVAILABILITY_KEYS: frozenset[str] = frozenset(
    {"availability", "available", "in_stock", "instock", "stock", "stock_status", "sold_out", "out_of_stock"}
)


def normalize_api_payload(payload: Any, *, depth: int = 0) -> Any:
    """Recursively normalize public JSON payloads, stripping credentials and volatile noise fields."""
    if depth > 8:
        return None
    if isinstance(payload, dict):
        cleaned: dict[str, Any] = {}
        for key in sorted(payload.keys(), key=lambda k: str(k)):
            key_str = str(key)
            key_low = key_str.strip().lower()
            if key_low in API_SENSITIVE_KEYS or key_low in API_VOLATILE_KEYS:
                continue
            if any(tok in key_low for tok in ("secret", "password", "token", "cookie", "credential")):
                continue
            cleaned[key_str] = normalize_api_payload(payload[key], depth=depth + 1)
        return cleaned
    if isinstance(payload, list):
        return [normalize_api_payload(item, depth=depth + 1) for item in payload[:100]]
    if isinstance(payload, str):
        return normalize_text(payload)
    if isinstance(payload, (int, float, bool)) or payload is None:
        return payload
    return normalize_text(str(payload))


def extract_api_snapshot(api_responses: list[dict[str, Any]] | None) -> tuple[list[dict[str, Any]], str]:
    """Normalize captured public JSON/API responses and compute a deterministic api_hash."""
    if not api_responses:
        return [], ""

    by_endpoint: dict[str, Any] = {}
    for entry in api_responses[:25]:
        raw_url = str(entry.get("url") or "").strip()
        norm_ep = normalize_url(raw_url) or raw_url
        if not norm_ep:
            continue
        if "data" in entry:
            raw_data = entry["data"]
        elif "body" in entry and isinstance(entry["body"], (dict, list)):
            raw_data = entry["body"]
        else:
            continue
        by_endpoint[norm_ep] = normalize_api_payload(raw_data)

    endpoints = [
        {
            "endpoint": ep,
            "payload_hash": _canonical_sha256(by_endpoint[ep]),
            "data": by_endpoint[ep],
        }
        for ep in sorted(by_endpoint.keys())
    ]
    api_hash = _canonical_sha256(
        [{"endpoint": e["endpoint"], "payload_hash": e["payload_hash"]} for e in endpoints]
    ) if endpoints else ""
    return endpoints, api_hash


def _diff_json_nodes(
    prev_val: Any,
    curr_val: Any,
    *,
    path: str,
    endpoint: str,
    out: list[dict[str, Any]],
) -> None:
    if len(out) >= 60 or prev_val == curr_val:
        return
    if isinstance(prev_val, dict) and isinstance(curr_val, dict):
        all_keys = sorted(set(prev_val.keys()) | set(curr_val.keys()))
        for key in all_keys:
            child_path = f"{path}.{key}" if path else str(key)
            if key not in prev_val:
                out.append({"endpoint": endpoint, "path": child_path, "kind": "added", "before": None, "after": curr_val[key]})
            elif key not in curr_val:
                out.append({"endpoint": endpoint, "path": child_path, "kind": "removed", "before": prev_val[key], "after": None})
            else:
                _diff_json_nodes(prev_val[key], curr_val[key], path=child_path, endpoint=endpoint, out=out)
        return
    if isinstance(prev_val, list) and isinstance(curr_val, list):
        common = min(len(prev_val), len(curr_val))
        for idx in range(common):
            _diff_json_nodes(prev_val[idx], curr_val[idx], path=f"{path}[{idx}]", endpoint=endpoint, out=out)
        for idx in range(common, min(len(curr_val), common + 10)):
            out.append({"endpoint": endpoint, "path": f"{path}[{idx}]", "kind": "added", "before": None, "after": curr_val[idx]})
        for idx in range(common, min(len(prev_val), common + 10)):
            out.append({"endpoint": endpoint, "path": f"{path}[{idx}]", "kind": "removed", "before": prev_val[idx], "after": None})
        return
    out.append({"endpoint": endpoint, "path": path or "$", "kind": "modified", "before": prev_val, "after": curr_val})


def compare_api_snapshots(previous_snapshot: Any, current_snapshot: Any) -> dict[str, Any]:
    """Compare normalized public JSON/API payloads between two snapshots."""
    prev_list = list(_snap_attr(previous_snapshot, "api_data", []) or [])
    curr_list = list(_snap_attr(current_snapshot, "api_data", []) or [])
    prev_hash = str(_snap_attr(previous_snapshot, "api_hash", "") or "")
    curr_hash = str(_snap_attr(current_snapshot, "api_hash", "") or "")

    if not prev_list and not curr_list:
        return {"has_api_changes": False, "changes": [], "previous_api_hash": prev_hash, "current_api_hash": curr_hash}

    prev_map = {str(item.get("endpoint") or ""): item for item in prev_list if item.get("endpoint")}
    curr_map = {str(item.get("endpoint") or ""): item for item in curr_list if item.get("endpoint")}
    changes: list[dict[str, Any]] = []

    for ep in sorted(set(prev_map) | set(curr_map)):
        if ep not in prev_map:
            changes.append({"endpoint": ep, "path": "$", "kind": "added", "before": None, "after": curr_map[ep].get("data")})
        elif ep not in curr_map:
            changes.append({"endpoint": ep, "path": "$", "kind": "removed", "before": prev_map[ep].get("data"), "after": None})
        elif prev_map[ep].get("payload_hash") != curr_map[ep].get("payload_hash"):
            _diff_json_nodes(prev_map[ep].get("data"), curr_map[ep].get("data"), path="", endpoint=ep, out=changes)

    return {
        "has_api_changes": bool(changes),
        "changes": changes[:60],
        "previous_api_hash": prev_hash,
        "current_api_hash": curr_hash,
    }


def process_dom_snapshot(
    html: str,
    *,
    url: str = "",
    page_title: str = "",
    live_elements: list[dict[str, Any]] | None = None,
    live_styles: list[dict[str, Any]] | None = None,
    api_responses: list[dict[str, Any]] | None = None,
    viewport_width: int = 1440,
    viewport_height: int = 900,
) -> dict[str, Any]:
    """Run Phase 3 pipeline: normalize DOM, extract components/entities/layout/resources/API, build Merkle hashes."""
    parser = _Phase3DOMParser()
    parser.feed(html or "")
    parser.close()
    _promote_inferred_components(parser)

    normalized_dom = " ".join(parser.normalized_tokens)
    layout_metadata = extract_layout_metadata(parser.components, parser.entities, live_elements)
    resources_metadata = extract_resource_and_style_fingerprints(
        html or "",
        base_url=url,
        live_styles=live_styles,
    )
    api_data, api_hash = extract_api_snapshot(api_responses)
    page_hash, section_hashes, element_hashes = build_merkle_tree(
        page_title=page_title,
        components=parser.components,
        entities=parser.entities,
        component_text_chunks=parser._component_text_chunks,
        component_dom_tokens=parser._component_dom_tokens,
    )

    legacy_snapshot = extract_dom_snapshot(
        html,
        url=url,
        page_title=page_title,
        live_elements=live_elements,
    )
    dom_content_hash, dom_structure_hash = compute_dom_fingerprints(legacy_snapshot)

    return {
        "url": normalize_url(url) or url,
        "page_title": normalize_text(page_title),
        "viewport": {"width": viewport_width, "height": viewport_height},
        "normalized_dom": normalized_dom,
        "components": parser.components,
        "entities": parser.entities,
        "layout": layout_metadata,
        "resources": resources_metadata,
        "resources_hash": resources_metadata["resources_hash"],
        "visual_hash": resources_metadata["visual_style_hash"],
        "api_data": api_data,
        "api_hash": api_hash,
        "page_hash": page_hash,
        "dom_content_hash": dom_content_hash,
        "dom_structure_hash": dom_structure_hash,
        "section_hashes": section_hashes,
        "element_hashes": element_hashes,
        "legacy_snapshot": legacy_snapshot,
    }


# ---------------------------------------------------------------------------
# Phase 4: Merkle Hash Comparison, Entity/Layout Diffing & Severity Classifier
# ---------------------------------------------------------------------------

AVAILABILITY_OUT_OF_STOCK_RE = re.compile(
    r"\b(?:out\s+of\s+stock|sold\s+out|currently\s+unavailable|unavailable|discontinued|backorder(?:ed)?)\b",
    re.IGNORECASE,
)
AVAILABILITY_IN_STOCK_RE = re.compile(
    r"\b(?:in\s+stock|available\s+now|ready\s+to\s+ship|add\s+to\s+(?:cart|bag|basket)|buy\s+now)\b",
    re.IGNORECASE,
)

SEVERITY_RANK: dict[str, int] = {
    "minor": 1,
    "moderate": 2,
    "major": 3,
    "critical": 4,
}

DEFAULT_SEVERITY_RULES: dict[str, str] = {
    "navigation_broken": "critical",
    "functionality_broken": "critical",
    "product_removed": "major",
    "section_changed": "major",
    "major_layout_shift": "major",
    "product_price_changed": "moderate",
    "product_availability_changed": "moderate",
    "product_added": "moderate",
    "product_modified": "moderate",
    "catalog_or_interactive_changed": "moderate",
    "layout_changed": "moderate",
    "image_replaced": "moderate",
    "visibility_changed": "moderate",
    "api_price_changed": "moderate",
    "api_availability_changed": "moderate",
    "api_data_changed": "minor",
    "css_or_visual_changed": "minor",
    "minor_content_change": "minor",
}


def _snap_attr(snapshot: Any, key: str, default: Any = None) -> Any:
    if isinstance(snapshot, dict):
        return snapshot.get(key, default)
    return getattr(snapshot, key, default)


def _extract_availability(text: str) -> str | None:
    if not text:
        return None
    if AVAILABILITY_OUT_OF_STOCK_RE.search(text):
        return "out_of_stock"
    if AVAILABILITY_IN_STOCK_RE.search(text):
        return "in_stock"
    return None


def compare_merkle_hashes(previous_snapshot: Any, current_snapshot: Any) -> dict[str, Any]:
    """Compare Merkle tree hashes (page -> section -> element) without scanning unchanged sections."""
    prev_page = str(_snap_attr(previous_snapshot, "page_hash", "") or "")
    curr_page = str(_snap_attr(current_snapshot, "page_hash", "") or "")
    if prev_page == curr_page:
        return {
            "page_changed": False,
            "previous_page_hash": prev_page,
            "current_page_hash": curr_page,
            "added_sections": [],
            "removed_sections": [],
            "changed_sections": [],
            "affected_sections": [],
            "added_elements": [],
            "removed_elements": [],
            "modified_elements": [],
        }

    prev_sections: dict[str, str] = dict(_snap_attr(previous_snapshot, "section_hashes", {}) or {})
    curr_sections: dict[str, str] = dict(_snap_attr(current_snapshot, "section_hashes", {}) or {})

    prev_keys = set(prev_sections.keys())
    curr_keys = set(curr_sections.keys())
    added_sections = sorted(curr_keys - prev_keys)
    removed_sections = sorted(prev_keys - curr_keys)
    changed_sections = sorted(
        cid for cid in (prev_keys & curr_keys) if prev_sections[cid] != curr_sections[cid]
    )
    affected = set(added_sections) | set(removed_sections) | set(changed_sections)

    prev_elems = [
        e for e in (_snap_attr(previous_snapshot, "element_hashes", []) or [])
        if str(e.get("component_id") or "") in affected
    ]
    curr_elems = [
        e for e in (_snap_attr(current_snapshot, "element_hashes", []) or [])
        if str(e.get("component_id") or "") in affected
    ]

    prev_by_id = {str(e.get("element_id")): e for e in prev_elems}
    curr_by_id = {str(e.get("element_id")): e for e in curr_elems}
    prev_hash_counts: dict[tuple[str, str, str], int] = {}
    for e in prev_elems:
        sig = (str(e.get("component_id")), str(e.get("element_type")), str(e.get("hash")))
        prev_hash_counts[sig] = prev_hash_counts.get(sig, 0) + 1

    curr_hash_counts: dict[tuple[str, str, str], int] = {}
    for e in curr_elems:
        sig = (str(e.get("component_id")), str(e.get("element_type")), str(e.get("hash")))
        curr_hash_counts[sig] = curr_hash_counts.get(sig, 0) + 1

    added_elements: list[dict[str, str]] = []
    removed_elements: list[dict[str, str]] = []
    modified_elements: list[dict[str, Any]] = []

    for eid, ce in curr_by_id.items():
        pe = prev_by_id.get(eid)
        sig = (str(ce.get("component_id")), str(ce.get("element_type")), str(ce.get("hash")))
        if pe is not None:
            if pe.get("hash") != ce.get("hash"):
                modified_elements.append(
                    {
                        "element_id": eid,
                        "component_id": str(ce.get("component_id")),
                        "element_type": str(ce.get("element_type")),
                        "previous_hash": str(pe.get("hash")),
                        "current_hash": str(ce.get("hash")),
                    }
                )
        elif sig not in prev_hash_counts:
            added_elements.append(ce)

    for eid, pe in prev_by_id.items():
        sig = (str(pe.get("component_id")), str(pe.get("element_type")), str(pe.get("hash")))
        if eid not in curr_by_id and sig not in curr_hash_counts:
            removed_elements.append(pe)

    return {
        "page_changed": True,
        "previous_page_hash": prev_page,
        "current_page_hash": curr_page,
        "added_sections": added_sections,
        "removed_sections": removed_sections,
        "changed_sections": changed_sections,
        "affected_sections": sorted(affected),
        "added_elements": added_elements,
        "removed_elements": removed_elements,
        "modified_elements": modified_elements,
    }


def _entity_identity_keys(bucket: str, entity: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    """Return (primary_stable_key, secondary_url_or_selector, label_key) for entity matching."""
    cid = str(entity.get("component_id") or "")
    sid = entity.get("stable_id")
    primary = f"{cid}::sid::{sid}" if sid else None
    url_ref = entity.get("url") or entity.get("href") or entity.get("src") or entity.get("action")
    selector = entity.get("selector_hint")
    secondary = f"{cid}::ref::{url_ref}" if url_ref else (f"{cid}::sel::{selector}" if selector else None)
    label = (
        entity.get("title")
        or entity.get("name")
        or entity.get("text")
        or entity.get("label")
        or entity.get("raw_text")
        or ""
    )
    label_key = f"{cid}::lbl::{str(label)[:80]}" if label else None
    return primary, secondary, label_key


def _entity_summary_value(bucket: str, entity: dict[str, Any]) -> dict[str, Any]:
    """Extract concise before/after summary fields for an entity."""
    if bucket == "products":
        return {
            "title": entity.get("title"),
            "prices": entity.get("prices"),
            "image_url": entity.get("image_url"),
            "url": entity.get("url"),
            "availability": _extract_availability(str(entity.get("text") or "")),
        }
    if bucket == "prices":
        return {"values": entity.get("values"), "raw_text": entity.get("raw_text")}
    if bucket in {"links", "categories", "pagination"}:
        return {
            "text": entity.get("text") or entity.get("name") or entity.get("label"),
            "href": entity.get("href"),
        }
    if bucket == "images":
        return {"src": entity.get("src"), "alt": entity.get("alt")}
    if bucket == "filters":
        return {
            "label": entity.get("label"),
            "control_type": entity.get("control_type"),
            "checked": entity.get("checked"),
            "options": entity.get("options"),
        }
    if bucket == "forms":
        return {"action": entity.get("action"), "method": entity.get("method"), "fields": entity.get("fields")}
    return {
        "text": entity.get("text") or entity.get("label") or entity.get("name"),
        "disabled": entity.get("disabled"),
        "selected": entity.get("selected"),
    }


def _match_bucket_entities(
    bucket: str,
    old_list: list[dict[str, Any]],
    new_list: list[dict[str, Any]],
) -> tuple[list[tuple[dict[str, Any], dict[str, Any]]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Match entities between snapshots using stable IDs, URLs/selectors, and labels."""
    matched_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    used_old: set[int] = set()
    used_new: set[int] = set()

    old_keys = [_entity_identity_keys(bucket, item) for item in old_list]
    new_keys = [_entity_identity_keys(bucket, item) for item in new_list]

    # Pass 1: primary stable ID, Pass 2: URL/selector ref, Pass 3: label match, Pass 4: singleton selector
    for key_idx in (0, 1, 2):
        lookup: dict[str, list[int]] = {}
        for ni, keys in enumerate(new_keys):
            if ni in used_new or not keys[key_idx]:
                continue
            lookup.setdefault(str(keys[key_idx]), []).append(ni)
        for oi, keys in enumerate(old_keys):
            if oi in used_old or not keys[key_idx]:
                continue
            candidates = lookup.get(str(keys[key_idx]))
            if candidates:
                ni = candidates.pop(0)
                used_old.add(oi)
                used_new.add(ni)
                matched_pairs.append((old_list[oi], new_list[ni]))

    # Pass 4: fallback matching by (component_id, selector_hint) for remaining singletons
    rem_old = [oi for oi in range(len(old_list)) if oi not in used_old]
    rem_new = [ni for ni in range(len(new_list)) if ni not in used_new]
    if rem_old and rem_new:
        new_by_sel: dict[tuple[str, str], list[int]] = {}
        for ni in rem_new:
            sel_key = (str(new_list[ni].get("component_id") or ""), str(new_list[ni].get("selector_hint") or ""))
            new_by_sel.setdefault(sel_key, []).append(ni)
        for oi in rem_old:
            sel_key = (str(old_list[oi].get("component_id") or ""), str(old_list[oi].get("selector_hint") or ""))
            cands = new_by_sel.get(sel_key)
            if cands and len(cands) == 1:
                ni = cands.pop(0)
                used_old.add(oi)
                used_new.add(ni)
                matched_pairs.append((old_list[oi], new_list[ni]))

    removed = [old_list[i] for i in range(len(old_list)) if i not in used_old]
    added = [new_list[i] for i in range(len(new_list)) if i not in used_new]
    return matched_pairs, removed, added


def compare_structured_entities(
    previous_snapshot: Any,
    current_snapshot: Any,
    *,
    target_sections: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Compare structured entities across changed sections to detect added, removed, and modified items."""
    if target_sections is not None and not target_sections:
        return []

    prev_entities: dict[str, list[dict[str, Any]]] = dict(_snap_attr(previous_snapshot, "entities", {}) or {})
    curr_entities: dict[str, list[dict[str, Any]]] = dict(_snap_attr(current_snapshot, "entities", {}) or {})
    all_buckets = sorted(set(prev_entities.keys()) | set(curr_entities.keys()))
    changes: list[dict[str, Any]] = []

    for bucket in all_buckets:
        old_items = [
            item for item in (prev_entities.get(bucket) or [])
            if target_sections is None or str(item.get("component_id") or "") in target_sections
        ]
        new_items = [
            item for item in (curr_entities.get(bucket) or [])
            if target_sections is None or str(item.get("component_id") or "") in target_sections
        ]
        if not old_items and not new_items:
            continue

        matched, removed, added = _match_bucket_entities(bucket, old_items, new_items)

        for item in removed:
            changes.append(
                {
                    "entity_type": bucket,
                    "change_kind": "removed",
                    "change_field": bucket,
                    "component_id": str(item.get("component_id") or "main_section:root"),
                    "component_type": str(item.get("component_type") or "main_section"),
                    "entity_key": str(
                        item.get("stable_id")
                        or item.get("title")
                        or item.get("text")
                        or item.get("href")
                        or item.get("selector_hint")
                        or bucket
                    ),
                    "before": _entity_summary_value(bucket, item),
                    "after": None,
                }
            )

        for item in added:
            changes.append(
                {
                    "entity_type": bucket,
                    "change_kind": "added",
                    "change_field": bucket,
                    "component_id": str(item.get("component_id") or "main_section:root"),
                    "component_type": str(item.get("component_type") or "main_section"),
                    "entity_key": str(
                        item.get("stable_id")
                        or item.get("title")
                        or item.get("text")
                        or item.get("href")
                        or item.get("selector_hint")
                        or bucket
                    ),
                    "before": None,
                    "after": _entity_summary_value(bucket, item),
                }
            )

        for old_item, new_item in matched:
            comp_id = str(new_item.get("component_id") or old_item.get("component_id") or "main_section:root")
            comp_type = str(new_item.get("component_type") or old_item.get("component_type") or "main_section")
            ekey = str(
                new_item.get("stable_id")
                or new_item.get("title")
                or new_item.get("text")
                or new_item.get("href")
                or new_item.get("selector_hint")
                or bucket
            )

            if bucket == "products":
                old_prices = old_item.get("prices") or []
                new_prices = new_item.get("prices") or []
                if old_prices != new_prices:
                    changes.append(
                        {
                            "entity_type": "products",
                            "change_kind": "modified",
                            "change_field": "product_price",
                            "component_id": comp_id,
                            "component_type": comp_type,
                            "entity_key": ekey,
                            "before": old_prices,
                            "after": new_prices,
                        }
                    )
                old_avail = _extract_availability(str(old_item.get("text") or ""))
                new_avail = _extract_availability(str(new_item.get("text") or ""))
                if old_avail != new_avail and (old_avail or new_avail):
                    changes.append(
                        {
                            "entity_type": "products",
                            "change_kind": "modified",
                            "change_field": "product_availability",
                            "component_id": comp_id,
                            "component_type": comp_type,
                            "entity_key": ekey,
                            "before": old_avail or "unknown",
                            "after": new_avail or "unknown",
                        }
                    )
                if old_item.get("image_url") != new_item.get("image_url"):
                    changes.append(
                        {
                            "entity_type": "products",
                            "change_kind": "modified",
                            "change_field": "product_image",
                            "component_id": comp_id,
                            "component_type": comp_type,
                            "entity_key": ekey,
                            "before": old_item.get("image_url"),
                            "after": new_item.get("image_url"),
                        }
                    )
                old_name = PRICE_TOKEN_RE.sub("", str(old_item.get("title") or "")).strip()
                new_name = PRICE_TOKEN_RE.sub("", str(new_item.get("title") or "")).strip()
                if old_name != new_name:
                    changes.append(
                        {
                            "entity_type": "products",
                            "change_kind": "modified",
                            "change_field": "product_name",
                            "component_id": comp_id,
                            "component_type": comp_type,
                            "entity_key": ekey,
                            "before": old_item.get("title"),
                            "after": new_item.get("title"),
                        }
                    )
            else:
                before_val = _entity_summary_value(bucket, old_item)
                after_val = _entity_summary_value(bucket, new_item)
                if before_val != after_val:
                    changes.append(
                        {
                            "entity_type": bucket,
                            "change_kind": "modified",
                            "change_field": bucket,
                            "component_id": comp_id,
                            "component_type": comp_type,
                            "entity_key": ekey,
                            "before": before_val,
                            "after": after_val,
                        }
                    )

    return changes


def _layout_key(item: dict[str, Any]) -> tuple[str, str]:
    sid = item.get("stable_id")
    etype = str(item.get("element_type") or "element")
    if sid:
        return (f"sid:{sid}", etype)
    return (f"sel:{item.get('selector') or etype}@{item.get('parent_component') or ''}", etype)


def detect_layout_changes(
    previous_snapshot: Any,
    current_snapshot: Any,
    *,
    position_threshold_px: int = 12,
    size_threshold_px: int = 12,
    major_shift_ratio: float = 0.35,
) -> dict[str, Any]:
    """Compare layout metadata across snapshots while ignoring sub-threshold pixel jitter."""
    prev_layout: list[dict[str, Any]] = list(_snap_attr(previous_snapshot, "layout", []) or [])
    curr_layout: list[dict[str, Any]] = list(_snap_attr(current_snapshot, "layout", []) or [])

    if not prev_layout and not curr_layout:
        return {
            "has_layout_changes": False,
            "position_changes": [],
            "size_changes": [],
            "visibility_changes": [],
            "added_elements": [],
            "removed_elements": [],
            "major_structural_change": False,
        }

    prev_buckets: dict[tuple[str, str], list[dict[str, Any]]] = {}
    curr_buckets: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in prev_layout:
        prev_buckets.setdefault(_layout_key(item), []).append(item)
    for item in curr_layout:
        curr_buckets.setdefault(_layout_key(item), []).append(item)

    position_changes: list[dict[str, Any]] = []
    size_changes: list[dict[str, Any]] = []
    visibility_changes: list[dict[str, Any]] = []
    added_elements: list[dict[str, Any]] = []
    removed_elements: list[dict[str, Any]] = []

    all_keys = sorted(set(prev_buckets.keys()) | set(curr_buckets.keys()))
    for key in all_keys:
        p_list = prev_buckets.get(key, [])
        c_list = curr_buckets.get(key, [])
        common = min(len(p_list), len(c_list))
        for idx in range(common):
            pe = p_list[idx]
            ce = c_list[idx]
            dx = int(ce.get("x", 0)) - int(pe.get("x", 0))
            dy = int(ce.get("y", 0)) - int(pe.get("y", 0))
            dw = int(ce.get("width", 0)) - int(pe.get("width", 0))
            dh = int(ce.get("height", 0)) - int(pe.get("height", 0))
            if abs(dx) > position_threshold_px or abs(dy) > position_threshold_px:
                position_changes.append(
                    {
                        "selector": ce.get("selector"),
                        "element_type": ce.get("element_type"),
                        "parent_component": ce.get("parent_component"),
                        "before": {"x": pe.get("x"), "y": pe.get("y")},
                        "after": {"x": ce.get("x"), "y": ce.get("y")},
                    }
                )
            if abs(dw) > size_threshold_px or abs(dh) > size_threshold_px:
                size_changes.append(
                    {
                        "selector": ce.get("selector"),
                        "element_type": ce.get("element_type"),
                        "parent_component": ce.get("parent_component"),
                        "before": {"width": pe.get("width"), "height": pe.get("height")},
                        "after": {"width": ce.get("width"), "height": ce.get("height")},
                    }
                )
            if bool(pe.get("visible", True)) != bool(ce.get("visible", True)):
                visibility_changes.append(
                    {
                        "selector": ce.get("selector"),
                        "element_type": ce.get("element_type"),
                        "parent_component": ce.get("parent_component"),
                        "before": bool(pe.get("visible", True)),
                        "after": bool(ce.get("visible", True)),
                    }
                )

        for pe in p_list[common:]:
            removed_elements.append(
                {
                    "selector": pe.get("selector"),
                    "element_type": pe.get("element_type"),
                    "parent_component": pe.get("parent_component"),
                }
            )
        for ce in c_list[common:]:
            added_elements.append(
                {
                    "selector": ce.get("selector"),
                    "element_type": ce.get("element_type"),
                    "parent_component": ce.get("parent_component"),
                }
            )

    affected_count = (
        len(position_changes)
        + len(size_changes)
        + len(visibility_changes)
        + len(added_elements)
        + len(removed_elements)
    )
    baseline_total = max(1, len(prev_layout))
    major_structural_change = (
        affected_count >= 3 and (affected_count / float(baseline_total)) >= major_shift_ratio
    )
    has_layout_changes = affected_count > 0

    return {
        "has_layout_changes": has_layout_changes,
        "position_changes": position_changes,
        "size_changes": size_changes,
        "visibility_changes": visibility_changes,
        "added_elements": added_elements,
        "removed_elements": removed_elements,
        "major_structural_change": major_structural_change,
    }


def compare_visual_resources_and_styles(
    previous_snapshot: Any,
    current_snapshot: Any,
    *,
    visual_diff: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare CSS stylesheets, inline/computed styles, image assets, and pixel diff summaries."""
    prev_res = dict(_snap_attr(previous_snapshot, "resources", {}) or {})
    curr_res = dict(_snap_attr(current_snapshot, "resources", {}) or {})

    changes: list[dict[str, Any]] = []
    if prev_res and curr_res:
        prev_sheets = set(prev_res.get("stylesheets") or [])
        curr_sheets = set(curr_res.get("stylesheets") or [])
        if prev_sheets != curr_sheets:
            changes.append(
                {
                    "kind": "css_changed",
                    "detail": "Stylesheet link(s) added, removed, or updated.",
                    "before": sorted(prev_sheets - curr_sheets)[:10],
                    "after": sorted(curr_sheets - prev_sheets)[:10],
                }
            )

        if (prev_res.get("inline_style_blocks") or []) != (curr_res.get("inline_style_blocks") or []) or (
            prev_res.get("css_hash") and curr_res.get("css_hash") and prev_res.get("css_hash") != curr_res.get("css_hash")
        ):
            changes.append(
                {
                    "kind": "css_changed",
                    "detail": "Stylesheet or CSS rules changed.",
                    "before": prev_res.get("css_hash"),
                    "after": curr_res.get("css_hash"),
                }
            )

        prev_inline = {x.get("selector", ""): x.get("style", "") for x in (prev_res.get("inline_styles") or [])}
        curr_inline = {x.get("selector", ""): x.get("style", "") for x in (curr_res.get("inline_styles") or [])}
        for sel in sorted(set(prev_inline) | set(curr_inline)):
            p_val = prev_inline.get(sel, "")
            c_val = curr_inline.get(sel, "")
            if p_val != c_val:
                combined = f"{p_val};{c_val}".lower()
                if any(tok in combined for tok in ("display", "visibility", "opacity")):
                    kind = "visibility_style_changed"
                elif any(tok in combined for tok in ("font-family", "font-size", "font-weight")):
                    kind = "font_changed"
                elif any(tok in combined for tok in ("background", "color")):
                    kind = "color_or_background_changed"
                else:
                    kind = "css_changed"
                changes.append({"kind": kind, "selector": sel, "before": p_val, "after": c_val})

        prev_imgs = set(prev_res.get("images") or [])
        curr_imgs = set(curr_res.get("images") or [])
        if prev_imgs != curr_imgs:
            changes.append(
                {
                    "kind": "image_replaced",
                    "detail": "Image or background-image asset URLs changed.",
                    "before": sorted(prev_imgs - curr_imgs)[:10],
                    "after": sorted(curr_imgs - prev_imgs)[:10],
                }
            )

        prev_other = set(prev_res.get("other_resources") or [])
        curr_other = set(curr_res.get("other_resources") or [])
        if prev_other != curr_other:
            changes.append(
                {
                    "kind": "resource_changed",
                    "detail": "Page font, icon, script, or media resource URL(s) changed.",
                    "before": sorted(prev_other - curr_other)[:10],
                    "after": sorted(curr_other - prev_other)[:10],
                }
            )

        if (prev_res.get("svg_signatures") or []) != (curr_res.get("svg_signatures") or []):
            changes.append(
                {
                    "kind": "image_replaced",
                    "detail": "Inline SVG graphic content or styling changed.",
                    "before": (prev_res.get("svg_signatures") or [])[:5],
                    "after": (curr_res.get("svg_signatures") or [])[:5],
                }
            )

        prev_live = {x.get("selector", ""): x for x in (prev_res.get("live_styles") or [])}
        curr_live = {x.get("selector", ""): x for x in (curr_res.get("live_styles") or [])}
        prop_specs: list[tuple[str, str, str, str]] = [
            ("backgroundColor", "background-color", "color_or_background_changed", "CSS property 'background-color' changed"),
            ("color", "color", "color_or_background_changed", "CSS property 'color' changed"),
            ("borderColor", "border-color", "color_or_background_changed", "CSS property 'border-color' changed"),
            ("borderWidth", "border-width", "css_changed", "CSS property 'border-width' changed"),
            ("borderRadius", "border-radius", "css_changed", "CSS property 'border-radius' changed"),
            ("boxShadow", "box-shadow", "css_changed", "CSS property 'box-shadow' changed"),
            ("fontSize", "font-size", "font_changed", "CSS property 'font-size' changed"),
            ("fontFamily", "font-family", "font_changed", "CSS property 'font-family' changed"),
            ("fontWeight", "font-weight", "font_changed", "CSS property 'font-weight' changed"),
            ("textAlign", "text-align", "css_changed", "CSS property 'text-align' changed"),
            ("padding", "padding", "css_changed", "CSS property 'padding' changed"),
            ("margin", "margin", "css_changed", "CSS property 'margin' changed"),
            ("width", "width", "css_changed", "CSS property 'width' changed"),
            ("height", "height", "css_changed", "CSS property 'height' changed"),
            ("position", "position", "css_changed", "CSS property 'position' changed"),
            ("display", "display", "visibility_style_changed", "CSS property 'display' changed"),
            ("flexDirection", "flex-direction", "css_changed", "CSS property 'flex-direction' changed"),
            ("justifyContent", "justify-content", "css_changed", "CSS property 'justify-content' changed"),
            ("alignItems", "align-items", "css_changed", "CSS property 'align-items' changed"),
            ("gap", "gap", "css_changed", "CSS property 'gap' changed"),
            ("gridTemplateColumns", "grid-template-columns", "css_changed", "CSS property 'grid-template-columns' changed"),
            ("visibility", "visibility", "visibility_style_changed", "CSS property 'visibility' changed"),
            ("opacity", "opacity", "visibility_style_changed", "CSS property 'opacity' changed"),
        ]
        for sel in sorted(set(prev_live) & set(curr_live)):
            p_st = prev_live[sel]
            c_st = curr_live[sel]
            for field_key, css_prop, kind, detail_msg in prop_specs:
                p_val = str(p_st.get(field_key) or "")
                c_val = str(c_st.get(field_key) or "")
                if field_key in {"backgroundColor", "color", "borderColor"}:
                    p_val = _normalize_css_color(p_val)
                    c_val = _normalize_css_color(c_val)
                    if p_val != c_val and not (visual_diff and visual_diff.get("has_pixel_changes")):
                        c_dist = _color_channel_distance(p_val, c_val)
                        if c_dist is not None and c_dist <= 2:
                            # Ignore sub-perceptual 1-2 unit transition/compositor rounding drift (e.g. #dceafe vs #dbeafe).
                            continue
                if p_val != c_val:
                    changes.append(
                        {
                            "kind": kind,
                            "property": css_prop,
                            "selector": sel,
                            "detail": f"{detail_msg} on '{sel}'",
                            "before": p_val,
                            "after": c_val,
                        }
                    )
            p_bg_img = str(p_st.get("backgroundImage") or "")
            c_bg_img = str(c_st.get("backgroundImage") or "")
            if p_bg_img != c_bg_img:
                bg_kind = (
                    "image_replaced"
                    if ("url(" in p_bg_img.lower() or "url(" in c_bg_img.lower())
                    else "color_or_background_changed"
                )
                changes.append(
                    {
                        "kind": bg_kind,
                        "property": "background-image",
                        "selector": sel,
                        "detail": f"CSS property 'background-image' changed on '{sel}'",
                        "before": p_bg_img,
                        "after": c_bg_img,
                    }
                )
            p_dim = str(p_st.get("imgDimensions") or "")
            c_dim = str(c_st.get("imgDimensions") or "")
            if p_dim != c_dim and (p_dim or c_dim):
                changes.append(
                    {
                        "kind": "image_dimensions_changed",
                        "property": "dimensions",
                        "selector": sel,
                        "detail": f"Image dimensions changed on '{sel}'",
                        "before": p_dim,
                        "after": c_dim,
                    }
                )

    if visual_diff and visual_diff.get("has_pixel_changes"):
        changes.append(
            {
                "kind": "visual_pixel_changed",
                "detail": visual_diff.get("summary_text") or "Screenshot pixel/SSIM difference detected.",
                "before": {"ssim_score": visual_diff.get("ssim_score")},
                "after": {
                    "visual_diff_ratio": visual_diff.get("visual_diff_ratio"),
                    "region_count": visual_diff.get("region_count", 0),
                },
            }
        )

    return {
        "has_visual_changes": bool(changes),
        "changes": changes[:120],
        "previous_resources_hash": prev_res.get("resources_hash", ""),
        "current_resources_hash": curr_res.get("resources_hash", ""),
    }


def classify_snapshot_changes(
    *,
    previous_snapshot: Any,
    current_snapshot: Any,
    merkle_diff: dict[str, Any],
    entity_changes: list[dict[str, Any]],
    layout_diff: dict[str, Any],
    resource_diff: dict[str, Any] | None = None,
    api_diff: dict[str, Any] | None = None,
    severity_rules: dict[str, str] | None = None,
) -> tuple[str, str, str, str, list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Classify detected changes into category, configurable severity, reason, and structured payloads."""
    rules = {**DEFAULT_SEVERITY_RULES, **(severity_rules or {})}
    prev_comps = {
        str(c.get("component_id")): c for c in (_snap_attr(previous_snapshot, "components", []) or [])
    }
    curr_comps = {
        str(c.get("component_id")): c for c in (_snap_attr(current_snapshot, "components", []) or [])
    }

    candidates: list[tuple[str, str, str, str]] = []  # (category, severity, reason, component)

    # Check critical navigation / core functionality breakage
    for cid in merkle_diff.get("removed_sections", []):
        comp = prev_comps.get(cid, {})
        ctype = str(comp.get("component_type") or "section")
        if ctype in {"navigation", "header"}:
            candidates.append(
                (
                    "navigation_broken",
                    rules["navigation_broken"],
                    f"Primary {ctype} component '{cid}' was removed.",
                    cid,
                )
            )
        elif ctype in {"main_section", "product_grid"}:
            candidates.append(
                (
                    "functionality_broken",
                    rules["functionality_broken"],
                    f"Core page component '{cid}' ({ctype}) was removed.",
                    cid,
                )
            )
        else:
            candidates.append(
                (
                    "section_changed",
                    rules["section_changed"],
                    f"Component '{cid}' ({ctype}) was removed.",
                    cid,
                )
            )

    for cid in merkle_diff.get("added_sections", []):
        comp = curr_comps.get(cid, {})
        ctype = str(comp.get("component_type") or "section")
        candidates.append(
            (
                "section_changed",
                rules["section_changed"],
                f"New {ctype} component '{cid}' was added.",
                cid,
            )
        )

    # Inspect entity-level changes
    for ch in entity_changes:
        etype = ch["entity_type"]
        kind = ch["change_kind"]
        field = ch["change_field"]
        cid = ch["component_id"]
        ctype = ch["component_type"]
        ekey = ch["entity_key"]

        if ctype == "navigation" and etype == "links" and kind == "removed":
            curr_nav_links = [
                e for e in ((_snap_attr(current_snapshot, "entities", {}) or {}).get("links") or [])
                if e.get("component_id") == cid
            ]
            if not curr_nav_links:
                candidates.append(
                    (
                        "navigation_broken",
                        rules["navigation_broken"],
                        f"All navigation links in '{cid}' were removed.",
                        cid,
                    )
                )
                continue

        if etype == "forms" and kind == "removed":
            candidates.append(
                (
                    "functionality_broken",
                    rules["functionality_broken"],
                    f"Interactive form '{ekey}' in '{cid}' was removed.",
                    cid,
                )
            )
        elif etype == "products" and kind == "removed":
            candidates.append(
                (
                    "product_removed",
                    rules["product_removed"],
                    f"Product '{ekey}' was removed from '{cid}'.",
                    cid,
                )
            )
        elif field == "product_price":
            candidates.append(
                (
                    "product_price_changed",
                    rules["product_price_changed"],
                    f"Product price changed for '{ekey}': {ch['before']} -> {ch['after']}.",
                    cid,
                )
            )
        elif field == "product_availability":
            candidates.append(
                (
                    "product_availability_changed",
                    rules["product_availability_changed"],
                    f"Product availability changed for '{ekey}': {ch['before']} -> {ch['after']}.",
                    cid,
                )
            )
        elif etype == "products" and kind == "added":
            candidates.append(
                (
                    "product_added",
                    rules["product_added"],
                    f"New product '{ekey}' was added in '{cid}'.",
                    cid,
                )
            )
        elif etype == "products":
            candidates.append(
                (
                    "product_modified",
                    rules["product_modified"],
                    f"Product field '{field}' changed for '{ekey}'.",
                    cid,
                )
            )
        elif etype in {"prices"}:
            candidates.append(
                (
                    "product_price_changed",
                    rules["product_price_changed"],
                    f"Price changed on '{ekey}' in '{cid}'.",
                    cid,
                )
            )
        elif etype in {"categories", "filters", "buttons", "tabs", "forms", "pagination", "links"}:
            if etype == "links" and kind == "modified" and ctype != "navigation":
                candidates.append(
                    (
                        "minor_content_change",
                        rules["minor_content_change"],
                        f"Link updated for '{ekey}' in '{cid}'.",
                        cid,
                    )
                )
            else:
                candidates.append(
                    (
                        "catalog_or_interactive_changed",
                        rules["catalog_or_interactive_changed"],
                        f"{etype.title()} entity '{ekey}' {kind} in '{cid}'.",
                        cid,
                    )
                )
        else:
            candidates.append(
                (
                    "minor_content_change",
                    rules["minor_content_change"],
                    f"Minor content change in '{cid}' ({etype}: {ekey}).",
                    cid,
                )
            )

    if layout_diff.get("major_structural_change"):
        candidates.append(
            (
                "major_layout_shift",
                rules["major_layout_shift"],
                "Major structural layout shift detected across multiple page elements.",
                "page",
            )
        )
    elif layout_diff.get("has_layout_changes"):
        first_loc = (
            (layout_diff.get("position_changes") or [])
            + (layout_diff.get("size_changes") or [])
            + (layout_diff.get("visibility_changes") or [])
            + (layout_diff.get("added_elements") or [])
            + (layout_diff.get("removed_elements") or [])
        )
        comp_hint = str(first_loc[0].get("parent_component") or "page") if first_loc else "page"
        if (layout_diff.get("visibility_changes") or []) and not (
            layout_diff.get("position_changes") or []
        ) and not (layout_diff.get("size_changes") or []):
            candidates.append(
                (
                    "visibility_changed",
                    rules.get("visibility_changed", "moderate"),
                    "Element visibility state changed without DOM structure modification.",
                    comp_hint,
                )
            )
        else:
            candidates.append(
                (
                    "layout_changed",
                    rules["layout_changed"],
                    "Significant element position, size, or visibility layout change detected.",
                    comp_hint,
                )
            )

    if resource_diff and resource_diff.get("has_visual_changes"):
        vis_changes = resource_diff.get("changes") or []
        kinds = {str(c.get("kind")) for c in vis_changes}
        first_sel = str(vis_changes[0].get("selector") or "page") if vis_changes else "page"
        if "image_replaced" in kinds or "image_dimensions_changed" in kinds:
            candidates.append(
                (
                    "image_replaced",
                    rules.get("image_replaced", "moderate"),
                    "Image resource or image dimensions changed.",
                    first_sel,
                )
            )
        if "visibility_style_changed" in kinds:
            candidates.append(
                (
                    "visibility_changed",
                    rules.get("visibility_changed", "moderate"),
                    f"CSS visibility/display/opacity changed on '{first_sel}'.",
                    first_sel,
                )
            )
        if kinds & {"css_changed", "color_or_background_changed", "font_changed", "visual_pixel_changed", "resource_changed"}:
            detail_parts = []
            if "color_or_background_changed" in kinds:
                detail_parts.append("color/background")
            if "font_changed" in kinds:
                detail_parts.append("font")
            if "css_changed" in kinds:
                detail_parts.append("CSS")
            if "resource_changed" in kinds:
                detail_parts.append("resources")
            if "visual_pixel_changed" in kinds:
                detail_parts.append("rendered pixels")
            candidates.append(
                (
                    "css_or_visual_changed",
                    rules.get("css_or_visual_changed", "minor"),
                    f"Visual-only change detected ({', '.join(detail_parts)}).",
                    first_sel,
                )
            )

    if api_diff and api_diff.get("has_api_changes"):
        api_changes = api_diff.get("changes") or []
        first_ep = str(api_changes[0].get("endpoint") or "api") if api_changes else "api"
        has_price_api = any(
            str(c.get("path") or "").split(".")[-1].split("[")[0].lower() in API_PRICE_KEYS
            for c in api_changes
        )
        has_avail_api = any(
            str(c.get("path") or "").split(".")[-1].split("[")[0].lower() in API_AVAILABILITY_KEYS
            for c in api_changes
        )
        if has_price_api:
            candidates.append(
                (
                    "api_price_changed",
                    rules.get("api_price_changed", "moderate"),
                    f"Public JSON/API price field changed on '{first_ep}'.",
                    first_ep,
                )
            )
        elif has_avail_api:
            candidates.append(
                (
                    "api_availability_changed",
                    rules.get("api_availability_changed", "moderate"),
                    f"Public JSON/API availability field changed on '{first_ep}'.",
                    first_ep,
                )
            )
        else:
            candidates.append(
                (
                    "api_data_changed",
                    rules.get("api_data_changed", "minor"),
                    f"Public JSON/API data changed ({len(api_changes)} field(s)) on '{first_ep}'.",
                    first_ep,
                )
            )

    has_non_api_candidate = any(
        not c[0].startswith("api_") for c in candidates
    )
    if not has_non_api_candidate and merkle_diff.get("page_changed"):
        changed_secs = merkle_diff.get("changed_sections") or []
        comp_hint = str(changed_secs[0]) if changed_secs else "main_section:root"
        prev_content_hash = str(_snap_attr(previous_snapshot, "dom_content_hash", "") or "")
        curr_content_hash = str(_snap_attr(current_snapshot, "dom_content_hash", "") or "")
        if prev_content_hash and curr_content_hash and prev_content_hash == curr_content_hash:
            candidates.append(
                (
                    "structure_change",
                    rules.get("section_changed", "moderate"),
                    f"HTML/DOM structure or element attributes changed in '{comp_hint}'.",
                    comp_hint,
                )
            )
        else:
            candidates.append(
                (
                    "minor_content_change",
                    rules["minor_content_change"],
                    f"Small text or structural content change detected in '{comp_hint}'.",
                    comp_hint,
                )
            )

    # Pick highest-severity candidate deterministically.
    best_category, best_severity, best_reason, best_component = max(
        candidates,
        key=lambda item: SEVERITY_RANK.get(item[1], 1),
    )

    changed_entities = list(entity_changes)
    if layout_diff.get("has_layout_changes"):
        for kind_key in ("position_changes", "size_changes", "visibility_changes", "added_elements", "removed_elements"):
            for litem in layout_diff.get(kind_key, []):
                changed_entities.append(
                    {
                        "entity_type": "layout",
                        "change_kind": kind_key,
                        "component_id": litem.get("parent_component"),
                        "selector": litem.get("selector"),
                        "before": litem.get("before"),
                        "after": litem.get("after"),
                    }
                )

    if resource_diff and resource_diff.get("has_visual_changes"):
        for ritem in resource_diff.get("changes", []):
            changed_entities.append(
                {
                    "entity_type": "visual_resource",
                    "change_kind": ritem.get("kind"),
                    "component_id": ritem.get("selector") or "page",
                    "selector": ritem.get("selector") or "page",
                    "before": ritem.get("before"),
                    "after": ritem.get("after"),
                }
            )

    if api_diff and api_diff.get("has_api_changes"):
        for aitem in api_diff.get("changes", []):
            changed_entities.append(
                {
                    "entity_type": "public_api",
                    "change_kind": aitem.get("kind"),
                    "component_id": aitem.get("endpoint") or "api",
                    "entity_key": aitem.get("path") or "$",
                    "change_field": aitem.get("path") or "$",
                    "before": aitem.get("before"),
                    "after": aitem.get("after"),
                }
            )

    before_values: dict[str, Any] = {
        "page_hash": merkle_diff.get("previous_page_hash"),
        "entities": [
            {"key": ch["entity_key"], "field": ch["change_field"], "value": ch["before"]}
            for ch in entity_changes[:20]
        ],
    }
    after_values: dict[str, Any] = {
        "page_hash": merkle_diff.get("current_page_hash"),
        "entities": [
            {"key": ch["entity_key"], "field": ch["change_field"], "value": ch["after"]}
            for ch in entity_changes[:20]
        ],
    }
    if resource_diff and resource_diff.get("has_visual_changes"):
        before_values["resources_hash"] = resource_diff.get("previous_resources_hash")
        after_values["resources_hash"] = resource_diff.get("current_resources_hash")
        before_values["visual"] = [
            {"kind": c.get("kind"), "selector": c.get("selector"), "value": c.get("before")}
            for c in resource_diff.get("changes", [])[:10]
        ]
        after_values["visual"] = [
            {"kind": c.get("kind"), "selector": c.get("selector"), "value": c.get("after")}
            for c in resource_diff.get("changes", [])[:10]
        ]
    if layout_diff.get("has_layout_changes"):
        layout_before: list[dict[str, Any]] = []
        layout_after: list[dict[str, Any]] = []
        for kind_key in ("position_changes", "size_changes", "visibility_changes"):
            for litem in layout_diff.get(kind_key, [])[:10]:
                layout_before.append(
                    {"selector": litem.get("selector"), "kind": kind_key, "value": litem.get("before")}
                )
                layout_after.append(
                    {"selector": litem.get("selector"), "kind": kind_key, "value": litem.get("after")}
                )
        before_values["layout"] = layout_before
        after_values["layout"] = layout_after
    if api_diff and api_diff.get("has_api_changes"):
        before_values["api_hash"] = api_diff.get("previous_api_hash")
        after_values["api_hash"] = api_diff.get("current_api_hash")
        before_values["api"] = [
            {"endpoint": c.get("endpoint"), "path": c.get("path"), "value": c.get("before")}
            for c in api_diff.get("changes", [])[:15]
        ]
        after_values["api"] = [
            {"endpoint": c.get("endpoint"), "path": c.get("path"), "value": c.get("after")}
            for c in api_diff.get("changes", [])[:15]
        ]

    return (
        best_category,
        best_severity,
        best_reason,
        best_component,
        changed_entities,
        before_values,
        after_values,
    )


def detect_snapshot_changes(
    previous_snapshot: Any,
    current_snapshot: Any,
    *,
    position_threshold_px: int = 12,
    size_threshold_px: int = 12,
    major_shift_ratio: float = 0.35,
    visual_diff: dict[str, Any] | None = None,
    severity_rules: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compare two Phase 3 snapshots via Merkle hashes, structured entities, layout, and visual resources."""
    merkle_diff = compare_merkle_hashes(previous_snapshot, current_snapshot)
    affected = set(merkle_diff.get("affected_sections", []))
    entity_changes = compare_structured_entities(
        previous_snapshot,
        current_snapshot,
        target_sections=affected if merkle_diff["page_changed"] else set(),
    )
    layout_diff = detect_layout_changes(
        previous_snapshot,
        current_snapshot,
        position_threshold_px=position_threshold_px,
        size_threshold_px=size_threshold_px,
        major_shift_ratio=major_shift_ratio,
    )
    resource_diff = compare_visual_resources_and_styles(
        previous_snapshot,
        current_snapshot,
        visual_diff=visual_diff,
    )
    api_diff = compare_api_snapshots(previous_snapshot, current_snapshot)

    has_changes = bool(
        merkle_diff["page_changed"]
        or entity_changes
        or layout_diff["has_layout_changes"]
        or resource_diff["has_visual_changes"]
        or api_diff["has_api_changes"]
    )
    if not has_changes:
        return {
            "has_changes": False,
            "merkle_diff": merkle_diff,
            "entity_changes": [],
            "layout_diff": layout_diff,
            "resource_diff": resource_diff,
            "api_diff": api_diff,
        }

    (
        change_category,
        severity,
        classification_reason,
        changed_component,
        changed_entities,
        before_values,
        after_values,
    ) = classify_snapshot_changes(
        previous_snapshot=previous_snapshot,
        current_snapshot=current_snapshot,
        merkle_diff=merkle_diff,
        entity_changes=entity_changes,
        layout_diff=layout_diff,
        resource_diff=resource_diff,
        api_diff=api_diff,
        severity_rules=severity_rules,
    )
    return {
        "has_changes": True,
        "merkle_diff": merkle_diff,
        "entity_changes": entity_changes,
        "layout_diff": layout_diff,
        "resource_diff": resource_diff,
        "api_diff": api_diff,
        "change_category": change_category,
        "severity": severity,
        "classification_reason": classification_reason,
        "changed_component": changed_component,
        "changed_entities": changed_entities,
        "before_values": before_values,
        "after_values": after_values,
    }


def generate_visual_diff_evidence(
    before_png: bytes,
    after_png: bytes,
    *,
    settings: MonitorSettings | None = None,
    visual_elements: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Generate highlighted diff PNG bytes, changed bounding boxes, and visual diff summary."""
    ssim_score, visual_diff_ratio, regions, _ = analyze_visual_diff(
        before_png,
        after_png,
        settings=settings,
        visual_elements=visual_elements,
        ocr_fn=lambda _: (None, "skipped"),
    )

    arr_a = np.frombuffer(before_png, dtype=np.uint8)
    arr_b = np.frombuffer(after_png, dtype=np.uint8)
    raw_a = cv2.imdecode(arr_a, cv2.IMREAD_COLOR)
    raw_b = cv2.imdecode(arr_b, cv2.IMREAD_COLOR)
    if raw_a is None or raw_b is None:
        raise ValueError("Could not decode before or after screenshot PNG.")

    aligned_a, aligned_b = _align_images(raw_a, raw_b)
    gray_a = cv2.cvtColor(aligned_a, cv2.COLOR_BGR2GRAY)
    gray_b = cv2.cvtColor(aligned_b, cv2.COLOR_BGR2GRAY)
    pixel_mask = (cv2.absdiff(gray_a, gray_b) > 18) | (
        np.max(cv2.absdiff(aligned_a, aligned_b), axis=2) > 18
    )

    diff_canvas = aligned_b.copy()
    if regions:
        overlay = diff_canvas.copy()
        region_mask = np.zeros(gray_b.shape, dtype=bool)
        for region in regions:
            x1 = max(0, region.x)
            y1 = max(0, region.y)
            x2 = min(diff_canvas.shape[1], region.x + region.width)
            y2 = min(diff_canvas.shape[0], region.y + region.height)
            if x2 > x1 and y2 > y1:
                region_mask[y1:y2, x1:x2] = True
        highlight = pixel_mask & region_mask
        overlay[highlight] = (40, 40, 235)
        diff_canvas = cv2.addWeighted(overlay, 0.38, diff_canvas, 0.62, 0)

        for idx, region in enumerate(regions, start=1):
            x1 = max(0, region.x)
            y1 = max(0, region.y)
            x2 = min(diff_canvas.shape[1] - 1, region.x + region.width)
            y2 = min(diff_canvas.shape[0] - 1, region.y + region.height)
            cv2.rectangle(diff_canvas, (x1, y1), (x2, y2), (0, 0, 240), 2)
            label_y = max(16, y1 - 6)
            cv2.putText(
                diff_canvas,
                f"#{idx}",
                (x1 + 2, label_y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                (0, 0, 220),
                2,
                cv2.LINE_AA,
            )

    ok, encoded = cv2.imencode(".png", diff_canvas)
    if not ok:
        raise ValueError("Failed to encode difference screenshot PNG.")

    diff_pct = round(visual_diff_ratio * 100.0, 4)
    largest = (
        [regions[0].x, regions[0].y, regions[0].width, regions[0].height]
        if regions
        else None
    )
    summary_text = (
        f"{diff_pct:.2f}% visual difference across {len(regions)} changed region(s)"
        if regions
        else "No significant visual pixel difference detected"
    )

    return {
        "diff_png_bytes": encoded.tobytes(),
        "difference_percentage": diff_pct,
        "ssim_score": round(float(ssim_score), 6),
        "changed_regions": [r.model_dump() for r in regions],
        "difference_summary": {
            "ssim_score": round(float(ssim_score), 6),
            "difference_percentage": diff_pct,
            "region_count": len(regions),
            "largest_region": largest,
            "summary_text": summary_text,
        },
    }
