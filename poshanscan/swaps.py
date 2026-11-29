"""Healthier alternatives for a flagged product.

ladder(): three swaps at different prices, relative to the scanned product's price per serving:
  Cheaper (healthiest option below it), Similar price (closest to it), Premium (healthiest option above it).
  Candidates are the team's healthy alternatives for the same craving, plus the swaps the team matched to
  this product, that score better than it and aren't high in anything.
under_budget(): the healthiest candidates at or under a shopper's budget (per serving).
pick(): ONE swap, used in shopping lists and when there aren't enough priced candidates for a ladder.
  Team products use their "Same craving" swap; everything else uses the curated swap table.
"""
import csv
from dataclasses import dataclass
from statistics import median

from . import team
from .products import BY_BARCODE, DATA, Product
from .scoring import GRADE_ORDER, THRESHOLDS, TSP_G, Verdict, amount_of, per_serving, score

MIN_IMPROVEMENT = 0.25  # a product swap must be at least 25% lower in the flagged nutrient


@dataclass
class Swap:
    text: str
    cost_note: str
    product: Product | None = None
    pct_less: int | None = None
    # Team swaps only:
    label: str = ""                 # Same craving / Cheaper / Best for health
    reason: str = ""                # "Still sweet and crunchy, with no added sugar and plenty of fibre."
    grade: str = ""
    sugar_saved_tsp: float | None = None
    salt_saved_g: float | None = None
    in_moderation: bool = False
    price: float | None = None      # ₹ per serving (price-ladder / budget / MORE options)
    yours: float | None = None      # the scanned product's ₹ per serving, when known
    typical: bool = False           # ...and that price is the typical one for its type, not its own


def team_swap(s: dict) -> Swap:
    pps = s["price_per_serving"]
    return Swap(
        text=s["name"], cost_note=f"₹{pps:.0f} a serving" if pps is not None else "",
        label=s["label"], reason=s["reason"], grade=s["grade"],
        sugar_saved_tsp=s["sugar_saved_tsp"], salt_saved_g=s["salt_saved_g"],
        in_moderation=s["use_note"] == "in moderation",
    )


# ---------- swaps at different prices ----------

CHEAPER, SIMILAR, PREMIUM = "Cheaper", "Similar price", "Premium"


def _saved(v: Verdict, alt: Product, nutrient: str) -> float | None:
    """How much less sugar (tsp) / salt (g) a serving of the alternative has, for nutrients flagged high."""
    if nutrient not in v.highs:
        return None
    mine, theirs = per_serving(v.product, nutrient), per_serving(alt, nutrient)
    if mine is None or theirs is None or mine <= theirs:
        return None
    diff = mine - theirs
    return round(diff / TSP_G, 1) if nutrient == "sugar" else round(diff, 1)


def candidates(v: Verdict) -> list[Swap]:
    """Priced healthy alternatives for this product, healthiest first."""
    p = v.product
    mine = GRADE_ORDER.index(v.grade) if v.grade in GRADE_ORDER else len(GRADE_ORDER)
    linked = {s["alt_id"]: s for s in p.swaps}
    out, seen = [], set()
    for alt in team.ALTERNATIVES:
        same_craving = alt.craving == p.craving if p.craving else (p.category != "any" and alt.category == p.category)
        if not (same_craving or alt.team_id in linked) or alt.price_per_serving is None:
            continue
        a = score(alt)
        if a.is_high or a.no_data or GRADE_ORDER.index(a.grade) >= mine or _new_problems(p, alt):
            continue
        if alt.name.lower() in seen or alt.name == p.name:
            continue
        seen.add(alt.name.lower())
        team_card = linked.get(alt.team_id)
        out.append(Swap(
            text=alt.name, cost_note="", product=alt, label="", grade=a.grade,
            reason=(team_card["reason"] if team_card else alt.reason),
            sugar_saved_tsp=team_card["sugar_saved_tsp"] if team_card else _saved(v, alt, "sugar"),
            salt_saved_g=team_card["salt_saved_g"] if team_card else _saved(v, alt, "salt"),
            in_moderation=alt.use_note == "in moderation", price=alt.price_per_serving,
        ))
    out.sort(key=lambda s: (GRADE_ORDER.index(s.grade), score(s.product).ratio, s.price))
    return out


def reference_price(p: Product) -> tuple[float | None, bool]:
    """(₹ per serving to compare swaps with, whether it's the typical price for this type rather than its own).
    The team's sheet gives one for most products; otherwise it's worked out from MRP, pack and serving."""
    if p.ref_price is not None:
        return p.ref_price, p.price_basis.startswith("typical")
    return p.price_per_serving, False


def same_menu(p: Product) -> tuple["Swap | None", dict | None]:
    """At a fast-food chain: the team's lighter pick on the same menu (QSR Swaps sheet).
    Returns (swap, sheet row); swap is None when the item is already one of the lighter picks
    or there isn't enough data; row is None when the product isn't a chain menu item."""
    row = team.QSR.get(p.team_id)
    if not row or not row["swap_id"]:
        return None, row
    alt = team.BY_ID.get(row["swap_id"])
    yours, typical = reference_price(p)
    price = reference_price(alt)[0] if alt else None
    return Swap(text=alt.name if alt else row["swap_name"], cost_note="", product=alt, label="Same menu",
                grade=row["swap_grade"], price=price, yours=yours if price is not None else None,
                typical=typical), row


def _varied(swaps: list[Swap], limit: int, avoid: set[str] = frozenset()) -> list[Swap]:
    """Up to `limit` swaps in the given order, different kinds of food first (three sodas aren't three options).
    The team's reason line ("Keeps the fizz, ...") stands for the kind."""
    seen, first, rest = set(avoid), [], []
    for s in swaps:
        (rest if s.reason in seen else first).append(s)
        seen.add(s.reason)
    return (first + rest)[:limit]


def ladder(v: Verdict) -> list[Swap]:
    """Cheaper / Similar price / Premium, relative to the product's price per serving
    (or to the middle of the candidates' prices when the product's price isn't known)."""
    pool = candidates(v)
    if len(pool) < 2:
        return []
    yours, typical = reference_price(v.product)
    ref = yours if yours is not None else median(s.price for s in pool)
    good = [s for s in pool if s.grade in "AB"] or pool
    similar = min(good, key=lambda s: (round(abs(s.price - ref), 1), GRADE_ORDER.index(s.grade)))
    low, high = min(ref, similar.price), max(ref, similar.price)
    # pool is healthiest first, so the first match is the healthiest; ties go to the closer price
    below = sorted((s for s in pool if s.price < low - 0.5), key=lambda s: (GRADE_ORDER.index(s.grade), -s.price))
    above = sorted((s for s in pool if s.price > high + 0.5), key=lambda s: (GRADE_ORDER.index(s.grade), s.price))
    cheaper = next(iter(_varied(below, 1, {similar.reason})), None)
    premium = next(iter(_varied(above, 1, {similar.reason} | ({cheaper.reason} if cheaper else set()))), None)
    out = []
    for label, s in ((CHEAPER, cheaper), (SIMILAR, similar), (PREMIUM, premium)):
        if s:
            s.label, s.yours, s.typical = label, yours, typical
            out.append(s)
    return out


def under_budget(v: Verdict, budget: float, limit: int = 3) -> list[Swap]:
    yours, typical = reference_price(v.product)
    fits = _varied([s for s in candidates(v) if s.price <= budget + 0.01], limit)
    for s in fits:
        s.yours, s.typical = yours, typical
    return fits


def more(v: Verdict, shown: list[str], limit: int = 4) -> list[Swap]:
    """Other healthy options not already shown, cheapest first."""
    rest = _varied([s for s in candidates(v) if s.text not in shown], limit)
    rest.sort(key=lambda s: s.price)
    yours, typical = reference_price(v.product)
    for s in rest:
        s.yours, s.typical = yours, typical
    return rest


def _load():
    with open(DATA / "swaps.csv", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


SWAPS = _load()


def pick(v: Verdict) -> Swap | None:
    if v.product.swaps:
        return team_swap(v.product.swaps[0])
    cat, nut = v.product.category, v.nutrient
    for want_cat, want_nut in [(cat, nut), (cat, "any"), ("any", "any")]:
        for row in SWAPS:
            if row["category"] != want_cat or row["nutrient"] != want_nut:
                continue
            s = _build(row, v)
            if s:
                return s
    return None


def _build(row, v: Verdict) -> Swap | None:
    ref = row["swap"]
    if ref.startswith("text:"):
        return Swap(ref[5:], row["cost_note"])
    alt = BY_BARCODE.get(ref)
    if not alt or alt.barcode == v.product.barcode:
        return None
    mine, theirs = amount_of(v.product, v.nutrient), amount_of(alt, v.nutrient)
    if mine is None or theirs is None or mine <= 0:
        return None
    if _new_problems(v.product, alt):
        return None
    improvement = 1 - theirs / mine
    if improvement < MIN_IMPROVEMENT:
        return None
    cost_note = _cost_note(v.product, alt)
    if cost_note is None:  # costs more per serving: a lecture, not a nudge
        return None
    return Swap(alt.name, cost_note or row["cost_note"], alt, round(improvement * 100))


def _cost_note(original: Product, alt: Product) -> str | None:
    """Compare price per serving. None = swap costs more; "" = prices not known yet."""
    mine, theirs = original.price_per_serving, alt.price_per_serving
    if mine is None or theirs is None:
        return ""
    if theirs > mine + 0.5:
        return None
    if mine - theirs >= 1:
        return f"₹{mine - theirs:.0f} cheaper per serving"
    return "about the same price"


def _new_problems(original: Product, alt: Product) -> bool:
    """True if the swap is high in something the original wasn't (e.g. cola -> salty chaas)."""
    for nutrient in ("sugar", "salt", "satfat"):
        a, o = amount_of(alt, nutrient), amount_of(original, nutrient)
        alt_high = a is not None and a >= THRESHOLDS[alt.form][nutrient]
        orig_high = o is not None and o >= THRESHOLDS[original.form][nutrient]
        if alt_high and not orig_high:
            return True
    return False
