"""Read photos that have no barcode: product fronts, nutrition tables and shopping lists (Claude vision).

Needs ANTHROPIC_API_KEY (Claude Haiku 5.5). Without it, the bot still handles barcodes and typed lists.
The model only *transcribes*; all health judgements stay in scoring.py.
"""
import base64
import io
import json
import os

import anthropic
from PIL import Image, ImageOps

MODEL = "claude-haiku-5-5"  # reads text off packs well and costs ~$0.0005 a photo
MAX_SIDE = 1568            # bigger photos cost more tokens without reading any better

CATEGORIES = ["biscuit", "chips", "noodles", "soft_drink", "juice_drink", "energy_drink", "malt_drink",
              "chocolate", "spread", "cereal", "condiment", "dairy_drink", "fat", "bread", "breakfast",
              "healthy_snack", "any"]
_num = {"type": ["number", "null"]}

SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["shopping_list", "nutrition_label", "product_photo", "other"]},
        "items": {"type": "array", "items": {"type": "string"},
                  "description": "shopping_list only: each item as written (brand/product name, no quantities)."},
        "product": {
            "type": "object",
            "description": "product_photo: what is printed on the front of the pack.",
            "properties": {
                "brand": {"type": "string"},
                "name": {"type": "string"},
                "variant": {"type": "string", "description": "flavour or variant, e.g. 'Cream & Onion', 'Atta'"},
                "pack_size": _num,
                "category": {"type": "string", "enum": CATEGORIES},
                "is_liquid": {"type": "boolean"},
            },
            "required": ["brand", "name", "variant", "pack_size", "category", "is_liquid"],
            "additionalProperties": False,
        },
        "products": {
            "type": "array",
            "description": "product_photo: every distinct pack visible in the photo (one entry each).",
            "items": {
                "type": "object",
                "properties": {"brand": {"type": "string"}, "name": {"type": "string"},
                               "variant": {"type": "string"}},
                "required": ["brand", "name", "variant"],
                "additionalProperties": False,
            },
        },
        "label": {
            "type": "object",
            "properties": {
                "product_name": {"type": "string"},
                "per": {"type": "string", "enum": ["100g", "100ml", "unknown"]},
                "sugar_g": _num, "sodium_mg": _num, "salt_g": _num, "satfat_g": _num,
                "fat_g": _num, "carbs_g": _num, "protein_g": _num, "kcal": _num,
                "serving_size": _num,
            },
            "required": ["product_name", "per", "sugar_g", "sodium_mg", "salt_g", "satfat_g",
                         "fat_g", "carbs_g", "protein_g", "kcal", "serving_size"],
            "additionalProperties": False,
        },
    },
    "required": ["kind", "items", "product", "products", "label"],
    "additionalProperties": False,
}

PROMPT = """This photo was sent to an Indian grocery nutrition assistant. Classify it and transcribe it.
- shopping_list: a handwritten or typed list (any language/script; write items in English letters, e.g. "मैगी" -> "maggi").
- nutrition_label: a nutrition information table. Copy the per-100g or per-100ml column values exactly.
  If only per-serving values exist, set per to "unknown". Use null for anything not printed.
  sugar_g is total sugars. pack/serving sizes are in g or ml.
- product_photo: the front of one or more packaged products. In product, copy the most prominent pack's
  brand, product name and flavour/variant exactly as printed (in English letters), its pack size in g or ml
  if printed, and pick the closest category. In products, list every distinct pack you can read
  (brand, name, variant), the main one included; skip repeats of the same pack and packs you can't read.
- other: anything else.
Fill unused fields with empty values (empty lists, empty strings, "any", false, "unknown", nulls).
Do not guess numbers or names that are not printed."""


def available() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY"))


def _shrink(image: bytes, media_type: str) -> tuple[bytes, str]:
    """Phone and webcam photos are often 4000+ px; send at most MAX_SIDE px, upright."""
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(image)))
    except Exception:
        return image, media_type
    if max(img.size) <= MAX_SIDE and media_type in ("image/jpeg", "image/png", "image/webp"):
        return image, media_type
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    out = io.BytesIO()
    img.convert("RGB").save(out, "JPEG", quality=90)
    return out.getvalue(), "image/jpeg"


_client = None


def read_photo(image: bytes, media_type: str) -> dict | None:
    global _client
    if not available():
        return None
    image, media_type = _shrink(image, media_type)
    if media_type not in ("image/jpeg", "image/png", "image/gif", "image/webp"):
        media_type = "image/jpeg"
    _client = _client or anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    try:
        response = _client.messages.create(
            model=MODEL,
            max_tokens=4000,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                             "data": base64.standard_b64encode(image).decode()}},
                {"type": "text", "text": PROMPT},
            ]}],
        )
    except anthropic.APIStatusError as e:
        print(f"[vision] API error {e.status_code}: {e.message}")
        return None
    except anthropic.APIConnectionError as e:
        print(f"[vision] connection error: {e}")
        return None
    if response.stop_reason == "refusal":
        return None
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None
