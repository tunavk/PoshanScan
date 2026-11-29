"""Conversation logic, independent of WhatsApp. Takes a message in, returns replies out."""
import io
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import zxingcpp
from PIL import Image

from . import contrib, label_image, nudges, products, quality, store, swaps, team, vision
from .messages import choose_list, ladder_head, more_swaps, options, swap_text, t, warning, week_summary
from .model import match_score, tokens
from .products import Product
from .scoring import score, Verdict

FLOW_TIMEOUT = 10 * 60      # "teach me this product" / "which one is it?" expire after 10 minutes
MATCH_SURE = 0.8            # front-of-pack match score needed to answer without asking
MATCH_MARGIN = 0.15         # ...and how far ahead of the runner-up it must be
MATCH_MAYBE = 0.5           # below this a candidate isn't worth offering
BUDGET = re.compile(r"(?:budget|बजट)\s*[=:]?\s*(?:rs\.?|inr|₹)?\s*(\d+(?:\.\d+)?|off|none|clear|0)?\s*(?:rs|rupees|₹)?",
                    re.IGNORECASE)


@dataclass
class Reply:
    text: str
    image: Path | None = None


@dataclass
class Incoming:
    phone: str
    text: str = ""
    images: list[tuple[bytes, str]] = field(default_factory=list)  # (bytes, mime type)


def intro(lang: str, key: str) -> str:
    """Welcome / ready / help text. Without photo reading, the barcode-only version, so the bot
    never invites photos of fronts, labels or lists that it can't read."""
    return t(lang, key if vision.available() else f"{key}_barcode")


YES = {"yes", "y", "haan", "ha", "han", "हाँ", "हां", "ok", "okay", "agree"}
GREETINGS = {"hi", "hello", "hey", "start", "namaste", "hii"}


def handle(msg: Incoming) -> list[Reply]:
    u = store.uid(msg.phone)
    user = store.get_user(u)
    lang = user["lang"]
    text = msg.text.strip()
    cmd = text.lower().strip(" .!")

    if cmd in {"stop", "delete", "unsubscribe"}:
        contrib.anonymise(u)
        store.delete_user(u)
        return [Reply(t(lang, "stopped"))]
    if cmd in {"hindi", "हिंदी"}:
        store.update_user(u, lang="hi")
        return [Reply(intro("hi", "ready" if user["consented"] else "welcome"))]
    if cmd == "english":
        store.update_user(u, lang="en")
        return [Reply(intro("en", "ready" if user["consented"] else "welcome"))]

    if not user["consented"]:
        if cmd in YES:
            store.update_user(u, consented=1)
            store.log(u, "consent")
            return [Reply(intro(lang, "ready"))]
        if user["new"] or cmd in GREETINGS:
            return [Reply(intro(lang, "welcome"))]
        return [Reply(t(lang, "need_consent"))]

    if cmd in YES:
        return [Reply(intro(lang, "ready"))]
    if cmd in {"help", "?", "menu"} or cmd in GREETINGS:
        return [Reply(intro(lang, "help"))]
    if cmd in {"week", "hafta", "हफ़्ता", "हफ्ता"}:
        return [Reply(week_summary(store.week_summary(u), lang))]

    state = user["state"]
    for flow in ("teach", "choose"):
        if state.get(flow) and state[flow].get("expires", 0) < time.time():
            state.pop(flow)
    if cmd in {"skip", "cancel"} and (state.get("teach") or state.get("choose")):
        state.pop("teach", None), state.pop("choose", None)
        store.update_user(u, state=state)
        return [Reply(t(lang, "skipped"))]
    if state.get("choose") and cmd.isdigit():
        return _handle_choice(u, lang, state, int(cmd))
    if cmd in {"1", "2"} and state.get("last"):
        store.log(u, "feedback", state.pop("last"), detail="switch" if cmd == "1" else "keep")
        store.update_user(u, state=state)
        return [Reply(t(lang, "thanks_switch" if cmd == "1" else "thanks_keep"))]
    if cmd in {"more", "aur", "और"}:
        p = _last_product(state)
        if not p:
            return [Reply(t(lang, "more_none"))]
        store.log(u, "more_swaps", p.name)
        return [Reply(more_swaps(p.name, swaps.more(score(p), state.get("shown", [])), lang))]
    budget = BUDGET.fullmatch(cmd)
    if budget:
        return _handle_budget(u, lang, state, budget.group(1))

    if msg.images:
        return _handle_images(u, lang, state, msg.images)

    if re.fullmatch(r"\d{8,14}", text.replace(" ", "")):
        return _handle_barcode(u, lang, text.replace(" ", ""))

    items = [x.strip() for x in re.split(r"[\n,;]+", text) if x.strip()]
    if not items:
        return [Reply(intro(lang, "help"))]
    return _handle_list(u, lang, items)


# ---------- images ----------

def _decode_barcodes(image: bytes) -> list[str]:
    """Every product barcode in the photo (a shopper may photograph several packs at once)."""
    try:
        img = Image.open(io.BytesIO(image))
    except Exception:
        return []
    for candidate in (img, img.convert("L")):
        codes = list(dict.fromkeys(r.text for r in zxingcpp.read_barcodes(candidate) if r.text and r.text.isdigit()))
        if codes:
            return codes
    return []


def _handle_images(u, lang, state, images: list[tuple[bytes, str]]) -> list[Reply]:
    """Read every photo in the message (a shopper may send barcode + front + label together),
    merge with any "teach me this product" flow in progress, then decide what to answer.
    Several products (in one photo or across photos) are checked like a shopping list."""
    teach = state.get("teach") or {}
    codes, fronts, front, label, listed, label_unreadable = [], [], teach.get("front"), None, [], False
    for image, mime in images[:4]:
        found = _decode_barcodes(image)
        if found:
            if not codes and found[0] != teach.get("barcode"):  # a different product: drop the flow in progress
                teach, front = {}, None
            codes += [c for c in found if c not in codes]
            continue
        seen = vision.read_photo(image, mime)
        if not seen:
            continue
        if seen["kind"] == "nutrition_label":
            if seen["label"]["per"] in ("100g", "100ml"):
                label = seen["label"]
            else:
                label_unreadable = True
        elif seen["kind"] == "product_photo":
            packs = [x for x in seen.get("products") or [] if x["brand"] or x["name"]]
            main = seen["product"] if seen["product"]["brand"] or seen["product"]["name"] else None
            fronts += packs or ([main] if main else [])
            front = main or (packs[0] if packs else front)
        elif seen["kind"] == "shopping_list" and seen["items"]:
            listed = seen["items"]

    names = list(dict.fromkeys(_front_name(f) for f in fronts))
    if not label and (len(codes) > 1 or len(names) > 1):
        items = [products.by_barcode(c) or f"barcode {c}" for c in codes] + names
        return _handle_list(u, lang, items, priced=True)
    new_code = codes[0] if codes else ""
    if label:
        return _from_label(u, lang, state, teach, label, new_code or teach.get("barcode", ""), front)
    if label_unreadable:
        return [Reply(t(lang, "label_unreadable"))]
    if new_code:
        return _handle_barcode(u, lang, new_code, front=front)
    if front:
        return _from_front(u, lang, state, teach, front)
    if listed:
        return _handle_list(u, lang, listed)
    return [Reply(t(lang, "photo_unreadable" if vision.available() else "no_barcode"))]


def _front_name(front: dict | None) -> str:
    if not front:
        return ""
    return " ".join(x for x in (front["brand"], front["name"], front["variant"]) if x).strip()


def _save_flow(u, state, flow: str, data: dict) -> None:
    state.pop("teach", None), state.pop("choose", None)
    if data:
        state[flow] = {**data, "expires": time.time() + FLOW_TIMEOUT}
    store.update_user(u, state=state)


def _from_label(u, lang, state, teach, label: dict, barcode: str, front: dict | None) -> list[Reply]:
    """A nutrition table was read: answer from it, and remember the product for everyone else."""
    sodium = label["sodium_mg"]
    if sodium is None and label["salt_g"] is not None:
        sodium = label["salt_g"] * 400  # 1 g salt = 400 mg sodium
    if quality.problems(label["sugar_g"], sodium, label["satfat_g"], label["kcal"],
                        label["fat_g"], label["carbs_g"], label["protein_g"]):
        return [Reply(t(lang, "label_unreadable"))]
    known = products.by_barcode(barcode) if barcode else None
    name = _front_name(front) or label["product_name"] or (known.name if known else "")
    category = (front or {}).get("category") or (known.category if known else "any")
    p = Product(
        name=name or t(lang, "this_product"), category=category,
        form="liquid" if label["per"] == "100ml" else "solid",
        sugar_g=label["sugar_g"], sodium_mg=sodium, satfat_g=label["satfat_g"], kcal=label["kcal"],
        serving=label["serving_size"], pack=(front or {}).get("pack_size"),
        barcode=barcode, source="label photo",
    )
    saved_key = None
    if (barcode or name) and not (known and known.source in ("curated", "imported")):
        saved = Product(**{**p.__dict__, "name": name})
        saved_key = contrib.save(u, saved)
        store.log(u, "contribution", name or barcode, detail=saved_key)

    replies = _verdict_replies(u, lang, p, kind="label_scan")
    if saved_key and not name:
        replies[-1].text += "\n\n" + t(lang, "saved") + "\n" + t(lang, "need_front")
        _save_flow(u, store.get_user(u)["state"], "teach", {"barcode": barcode, "key": saved_key})
    else:
        if saved_key:
            replies[-1].text += "\n\n" + t(lang, "saved")
        _save_flow(u, store.get_user(u)["state"], "teach", {})
    return replies


def _from_front(u, lang, state, teach, front: dict) -> list[Reply]:
    """A photo of the front of a pack: find which product it is."""
    name = _front_name(front)
    if teach.get("key"):  # label already saved, this photo names it
        contrib.rename(teach["key"], u, name, front["category"])
        _save_flow(u, state, "teach", {})
        return [Reply(t(lang, "named", name=name))]
    if teach.get("barcode"):  # unknown barcode: front first, label still to come
        _save_flow(u, state, "teach", {"barcode": teach["barcode"], "front": front})
        return [Reply(t(lang, "got_front", name=name))]

    brand = tokens(front["brand"])
    # Another brand's product is a different product, whatever the name says.
    hits = [(p, s) for p, s in products.search(name, limit=6)
            if s >= MATCH_MAYBE and (not brand or match_score(brand, tokens(" ".join([p.name] + p.aliases))) >= 0.75)][:3]
    must_ask = False
    if brand and not front["variant"]:
        # Flavour not visible: if we know several products of this brand, ask rather than guess
        # (Lay's Classic and Lay's Cream & Onion differ a lot in salt).
        same_brand = [(p, s) for p, s in products.search(front["brand"] + " " + name, limit=6)
                      if brand <= tokens(" ".join([p.name] + p.aliases))]
        if len(same_brand) > 1:
            hits, must_ask = same_brand[:3], True
    store.log(u, "front_photo", name, detail=f"{len(hits)} candidates, top {hits[0][1]:.2f}" if hits else "no match")
    close = [p for p, s in hits if hits and s >= hits[0][1] - MATCH_MARGIN]
    # Several close matches are usually the same product entered more than once; asking only
    # helps if they'd get different warnings.
    same_answer = len({score(p).nutrient for p in close}) == 1
    if hits and hits[0][1] >= MATCH_SURE and not must_ask and (len(close) == 1 or same_answer):
        replies = _verdict_replies(u, lang, hits[0][0], kind="front_scan")
        replies[-1].text += "\n\n" + t(lang, "matched_hint")
        return replies
    if hits:
        _save_flow(u, state, "choose", {"options": [{"barcode": p.barcode, "name": p.name} for p, _ in hits],
                                        "front": front})
        return [Reply(choose_list([p.name for p, _ in hits], lang))]
    _save_flow(u, state, "teach", {"barcode": "", "front": front})
    return [Reply(t(lang, "unknown_front", name=name))]


def _handle_choice(u, lang, state, n: int) -> list[Reply]:
    """Answer to "Which one is it?"."""
    choose = state["choose"]
    if n == 0 or n > len(choose["options"]):
        _save_flow(u, state, "teach", {"barcode": "", "front": choose["front"]})
        return [Reply(t(lang, "unknown_front", name=_front_name(choose["front"])))]
    picked = choose["options"][n - 1]
    p = (products.by_barcode(picked["barcode"]) if picked["barcode"]
         else contrib.product_for(contrib.key_for("", picked["name"])))
    _save_flow(u, state, "choose", {})
    if not p:
        return [Reply(t(lang, "photo_unreadable"))]
    return _verdict_replies(u, lang, p, kind="front_scan")


# ---------- barcode / list ----------

def _handle_barcode(u, lang, code: str, front: dict | None = None) -> list[Reply]:
    p = products.by_barcode(code)
    if p:
        _save_flow(u, store.get_user(u)["state"], "teach", {})
        return _verdict_replies(u, lang, p, kind="barcode_scan")
    store.log(u, "unknown_barcode", detail=code)
    _save_flow(u, store.get_user(u)["state"], "teach", {"barcode": code, "front": front})
    if not vision.available():
        return [Reply(t(lang, "barcode_unknown_novision", code=code))]
    if front:
        return [Reply(t(lang, "got_front", name=_front_name(front)))]
    return [Reply(t(lang, "teach_ask", code=code))]


MAX_LIST_WARNINGS = 5  # beyond this, extra flagged items are just named, so the chat isn't flooded


def _handle_list(u, lang, items: list[str | Product], priced: bool = False) -> list[Reply]:
    """Check several products at once: a typed or photographed list (one swap each), or several packs
    photographed together (priced=True: swaps at three prices, or under the budget, for each)."""
    found, unknown = [], []
    for it in items:
        p = it if isinstance(it, Product) else products.by_name(it)
        (found if p else unknown).append(p or it)
    # de-duplicate (same product written twice)
    found = list({p.name: p for p in found}.values())
    if not found:
        return [Reply(t(lang, "nothing_found"))]

    if len(found) == 1 and len(items) == 1:
        return _verdict_replies(u, lang, found[0], kind="name_lookup")

    verdicts = [score(p) for p in found]
    # Worst first by how far over its "high in" threshold each item is, so salt and fat
    # problems aren't drowned out by sugar's tighter daily limit.
    high = sorted((v for v in verdicts if v.is_high), key=lambda v: v.ratio, reverse=True)
    fine = [v.product.name for v in verdicts if not v.is_high and not v.no_data]
    no_label = [v.product.name for v in verdicts if v.no_data]
    store.log(u, "list", detail=f"{len(found)} found, {len(high)} high, {len(unknown)} unknown")
    for name in fine:
        store.log(u, "list_item", name, detail="ok")

    extras = []
    if fine:
        extras.append(t(lang, "list_fine", items=", ".join(fine)))
    if no_label:
        extras.append(t(lang, "list_nodata", items=", ".join(no_label)))
    if unknown:
        extras.append(t(lang, "unknown_items", items=", ".join(unknown[:5])))
    if not high:
        return [Reply("\n\n".join([t(lang, "list_all_ok", n=len(found))] + extras))]

    replies = [Reply("\n\n".join([t(lang, "list_head", n=len(found), high=len(high))] + extras))]
    shown, rest = high[:MAX_LIST_WARNINGS], high[MAX_LIST_WARNINGS:]
    keep = {k: x for k, x in store.get_user(u)["state"].items() if k == "budget"}
    for v in shown:
        replies.append(_warning_reply(u, lang, v, kind="list_item", priced=priced, budget=keep.get("budget"))[0])
    for v in rest:
        store.log(u, "list_item", v.product.name, v.nutrient)
    if rest:
        replies[-1].text += "\n\n" + t(lang, "list_more", items=", ".join(v.product.name for v in rest))
    replies[-1].text += "\n\n" + t(lang, "list_feedback")
    store.update_user(u, state={**keep, "last": ", ".join(v.product.name for v in shown)})
    return replies


NUTRIENT_WORDS = {"en": {"sugar": "sugar", "salt": "sodium", "satfat": "saturated fat"},
                  "hi": {"sugar": "चीनी", "salt": "सोडियम", "satfat": "सैचुरेटेड फैट"}}


def _ok_text(v: Verdict, lang: str, praise: str = "") -> str:
    if v.no_data:
        return t(lang, "no_data_product", name=v.product.name)
    missing = [n for n in ("sugar", "salt", "satfat") if n not in v.grades]
    if missing:
        words = NUTRIENT_WORDS.get(lang, NUTRIENT_WORDS["en"])
        text = t(lang, "ok_partial", name=v.product.name, grade=v.grade, missing=", ".join(words[n] for n in missing))
        return text + (f"\n\n{praise}" if praise else "")
    return t(lang, "ok", name=v.product.name, grade=v.grade, praise=praise or t(lang, "ok_default"))


def _verdict_replies(u, lang, p: Product, kind: str) -> list[Reply]:
    """A single product check: warning (or "nothing high"), plus today's reminder from the team's nudges."""
    v = score(p)
    state = store.get_user(u)["state"]
    state.pop("last", None), state.pop("last_product", None), state.pop("shown", None)
    if not v.is_high:
        store.log(u, kind, p.name, detail="no data" if v.no_data else "ok")
        nudge = "" if v.no_data else nudges.record_and_nudge(u, v, lang)  # praise, or "this one is fried"
        store.update_user(u, state=state)
        return [Reply(_ok_text(v, lang, praise=nudge))]
    reply, shown = _warning_reply(u, lang, v, kind, show_nudge=True, budget=state.get("budget"))
    reply.text += "\n\n" + t(lang, "feedback")
    state["last"] = p.name
    state["last_product"], state["shown"] = asdict(p), shown
    if len(swaps.candidates(v)) > len(shown):
        reply.text += "\n" + t(lang, "more_hint")
    store.update_user(u, state=state)
    return [reply]


def _same_menu(v: Verdict, lang: str) -> tuple[str, swaps.Swap | None]:
    """At a fast-food chain: the lighter pick on the same menu, or a note that this already is one."""
    swap, row = swaps.same_menu(v.product)
    if swap:
        swap.reason = t(lang, "qsr_reason", pct=row["load_cut_pct"]) if row["load_cut_pct"] else ""
        return t(lang, "qsr_try", swap=swap_text(swap, None, lang)), swap
    if row and row["message"].startswith("Already"):
        return t(lang, "qsr_lighter", chain=row["chain"], group=row["menu_group"]), None
    return "", None


def _choices(v: Verdict, lang: str, budget: float | None) -> tuple[str, list[swaps.Swap]]:
    """The lighter pick on the same menu (fast-food chains), then swaps under the shopper's budget
    if they set one, else three swaps at different prices."""
    menu_text, menu_swap = _same_menu(v, lang)
    text, offered = _priced_choices(v, lang, budget)
    if menu_swap:
        offered = [menu_swap] + offered
    return "\n\n".join(x for x in (menu_text, text) if x), offered


def _priced_choices(v: Verdict, lang: str, budget: float | None) -> tuple[str, list[swaps.Swap]]:
    if budget is not None:
        fits = swaps.under_budget(v, budget)
        if fits:
            text = options(fits, lang, t(lang, "budget_head", b=f"{budget:g}"))
            return text + "\n" + t(lang, "budget_footer", b=f"{budget:g}"), fits
    ladder = swaps.ladder(v)
    if not ladder:
        return "", []
    head = t(lang, "budget_none", b=f"{budget:g}") if budget is not None else ladder_head(ladder, lang)
    return options(ladder, lang, head), ladder


def _warning_reply(u, lang, v: Verdict, kind: str, show_nudge: bool = False,
                   budget: float | None = None, priced: bool = False) -> tuple[Reply, list[str]]:
    """One warning for one product, logged for the weekly summary. A single check (or a pack in a photo of
    several, priced=True) gets swap options (three prices, or the shopper's budget) and returns the names
    shown; a list item gets one swap. Only single checks count as today's picks for the reminders
    (show_nudge): a shopping list is a plan, not what was eaten."""
    with_options = show_nudge or priced
    choices, offered = _choices(v, lang, budget) if with_options else ("", [])
    menu_swap = None if with_options else _same_menu(v, lang)[1]  # shopping lists: the same-menu pick is the one swap
    swap = offered[0] if offered else menu_swap or swaps.pick(v)
    store.log(u, kind, v.product.name, v.nutrient, " / ".join(s.text for s in offered) or (swap.text if swap else ""))
    body = warning(v, swap, lang, choices)
    nudge = show_nudge and nudges.record_and_nudge(u, v, lang, swap_name=swap.text if swap else "")
    if nudge:
        body += "\n\n📅 " + nudge
    reply = Reply(body, image=label_image.render(v))
    return reply, [s.text for s in offered] or ([swap.text] if swap else [])


def _last_product(state: dict) -> Product | None:
    d = state.get("last_product")
    return Product(**d) if d else None


def _handle_budget(u, lang, state, value: str | None) -> list[Reply]:
    """budget=20: remember it, and show what fits for the product just checked (if it was flagged)."""
    if value in ("off", "none", "clear", "0"):
        state.pop("budget", None)
        store.update_user(u, state=state)
        return [Reply(t(lang, "budget_off"))]
    if not value:
        return [Reply(t(lang, "budget_bad"))]
    budget = float(value)
    state["budget"] = budget
    store.update_user(u, state=state)
    store.log(u, "budget", detail=f"{budget:g}")
    p = _last_product(state)
    v = score(p) if p else None
    if not v or not v.is_high:
        return [Reply(t(lang, "budget_set", b=f"{budget:g}"))]
    fits = swaps.under_budget(v, budget)
    if not fits:
        cheapest = min(swaps.candidates(v), key=lambda s: s.price, default=None)
        if not cheapest:
            return [Reply(t(lang, "budget_set", b=f"{budget:g}"))]
        return [Reply(t(lang, "budget_for_none", b=f"{budget:g}", name=p.name, cheapest=swap_text(cheapest, None, lang)))]
    state["shown"] = state.get("shown", []) + [s.text for s in fits]
    store.update_user(u, state=state)
    text = options(fits, lang, t(lang, "budget_for", b=f"{budget:g}", name=p.name))
    return [Reply(text + "\n" + t(lang, "budget_footer", b=f"{budget:g}"))]
