"""Checks for the team's food database integration (data/team).

    .venv/bin/python tests/test_team_db.py
"""
import os
import re
import sys
import tempfile
import time
from pathlib import Path

os.environ["POSHAN_DB"] = str(Path(tempfile.mkdtemp()) / "test.db")
os.environ.pop("ANTHROPIC_API_KEY", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from poshanscan import bot, products, store, swaps, team  # noqa: E402
from poshanscan.model import Product  # noqa: E402
from poshanscan.scoring import SETTINGS, THRESHOLDS, score  # noqa: E402

products._open_food_facts = lambda code: None

failures = 0


def check(cond, what):
    global failures
    print(("  ✅ " if cond else "  ❌ ") + what)
    failures += not cond


def send(phone, text):
    out = "\n---\n".join(r.text for r in bot.handle(bot.Incoming(phone=phone, text=text)))
    print(f"\n👤 {text}\n🤖 {out}")
    return out


def item(sugar=None, added=None, sodium=None, satfat=None, form="solid"):
    return Product(name="Test", category="any", form=form, sugar_g=sugar, added_sugar_g=added,
                   sodium_mg=sodium, satfat_g=satfat, kcal=None, serving=30)


print("=== Data loaded from the spreadsheet import")
check(len(team.PRODUCTS) == 475, f"475 team products ({len(team.PRODUCTS)})")
check(len(team.ALTERNATIVES) > 300, f"healthy alternatives with nutrition ({len(team.ALTERNATIVES)})")
check(THRESHOLDS == SETTINGS["limits"] and THRESHOLDS["solid"]["sugar"] == 10, "limits come from the Read Me yellow cells")
bad = [p.name for p in team.PRODUCTS if any(w in p.name.lower() for w in ("slum", "not stated", "presumed", "street /"))]
check(not bad, f"no research notes in product names {bad[:3]}")

print("\n=== Scoring follows the team's rules")
check(not score(item(sugar=10, sodium=0, satfat=0)).is_high, "exactly at the limit: no warning (strictly greater)")
check(score(item(sugar=10.1, sodium=0, satfat=0)).highs == ["sugar"], "just over the limit: warning")
check(not score(item(sugar=30, added=2, sodium=0, satfat=0)).is_high, "added sugar is used when given (milk sugar isn't)")
check(score(item(sugar=30, sodium=0, satfat=0)).is_high, "total sugar is used when added sugar is blank")
grades = [score(item(sugar=s, sodium=0, satfat=0)).grade for s in (2.5, 5, 10, 20, 20.1)]
check(grades == list("ABCDE"), f"grade bands A..E at 0.25/0.5/1/2 of the limit ({''.join(grades)})")
check(score(item()).grade == "?", "no values: grade ?")
v = score(item(sugar=25, sodium=900, satfat=1))
check(v.highs == ["sugar", "salt"] and v.grade == "E", "every high nutrient listed, worst first")

print("\n=== Team product, team swaps and MORE")
A = "whatsapp:+910000000101"
send(A, "yes")
out = send(A, "good day")
check("Grade E" in out and "HIGH IN SUGAR" in out and "HIGH IN SATURATED FAT" in out, "grade + every HIGH label")
check("Amla (₹6 a serving, ₹1 less than yours, grade A)" in out and "Saves 1.7 tsp sugar" in out,
      "team's swap with price, comparison and saving")
marie = send(A, "marie gold")
check("usually about ₹3" in marie and "than a typical one" in marie, "typical price for this type when there's no MRP")
check("Reply *MORE*" in out, "offers MORE")
check("type 2 diabetes" in out and "heart disease" in out, "health cost for every HIGH nutrient (sugar, sat fat)")
check(out.index("cholesterol") < out.index("teaspoons of sugar") < out.index("diabetes"), "each right under its amount")
check("Cheaper:" in out and "Similar price:" in out and "Premium:" in out, "swaps at three prices")
out = send(A, "more")
check(out.count("•") >= 2 and "Amla" not in out, "MORE shows other options, not the ones already shown")
out = send(A, "pepsi")
check("added sugar" in out, "says 'added sugar' when the label gives it")

print("\n=== Price ladder relative to the product's price, and budget=x")
pepsi = team.search("pepsi", 1)[0][0]
ladder = swaps.ladder(score(pepsi))
yours = pepsi.price_per_serving
check([s.label for s in ladder] == ["Cheaper", "Similar price", "Premium"], "cheap, mid and expensive options")
check(ladder[0].price < yours < ladder[2].price, f"cheap below ₹{yours:.0f}, premium above it")
mid_gap = abs(ladder[1].price - yours)
check(all(abs(s.price - yours) >= mid_gap for s in swaps.candidates(score(pepsi)) if s.grade in "AB"),
      "mid-range is the healthy option closest to the product's price")
check(all(s.grade in "AB" and not score(s.product).is_high for s in ladder), "every option is healthy")
check("less than yours" in out and "more than yours" in out, "compares each price with the product's")
D = "whatsapp:+910000000104"
send(D, "yes")
send(D, "pepsi")
out = send(D, "budget=10")
prices = [float(x) for x in re.findall(r"₹(\d+) a serving", out)]
check(prices and all(x <= 10 for x in prices), f"budget=10 lists options at ₹10 or less ({prices})")
out = send(D, "kurkure")
check("under your ₹10 budget" in out, "the budget is remembered for the next scan")
out = send(D, "budget off")
check("cleared" in out, "budget off clears it")
out = send(D, "Budget = ₹5")
check("₹5 a serving" in out, "accepts 'Budget = ₹5'")

print("\n=== Fast-food chains: lighter pick on the same menu (QSR Swaps sheet)")
check(len(team.QSR) == 119 and sum(1 for r in team.QSR.values() if r["swap_id"]) == 74, "119 menu items, 74 with a swap")
E = "whatsapp:+910000000105"
send(E, "yes")
out = send(E, "maharaja mac")
check("Lighter on the same menu:* McDonald's India Veg Surprise Burger" in out and "73% lighter" in out,
      "same-menu swap with how much lighter it is")
check(out.index("same menu") < out.index("three prices"), "same-menu swap comes before the price options")
out = send(E, "veg mcmuffin")
check("already one of the lighter picks on the McDonald's breakfast menu" in out, "says when it's already a lighter pick")
out = send(E, "mcspicy paneer, maharaja mac")
check(out.count("Try instead:* McDonald's India Veg Surprise Burger") == 2, "shopping lists use the same-menu swap")
send(E, "hindi")
out = send(E, "maharaja mac")
check("उसी मेन्यू पर हल्का विकल्प" in out and "73% हल्का" in out, "Hindi same-menu swap")

print("\n=== Clean, partial and no-data products")
out = send(A, "diet coke")
check("Grade A" in out and "Nice pick" in out, "clean pick: grade + team praise")
out = send(A, "britannia english tea cake")
check("don't have its nutrition label" in out, "price-only product: honest no-data reply")
partial = next(p for p in team.PRODUCTS if p.barcode and not score(p).is_high
               and not score(p).no_data and len(score(p).grades) < 3)
out = send(A, partial.barcode)
check("check the pack" in out, f"clean but incomplete data says so ({partial.name})")

print("\n=== Daily reminders (team Nudge Messages)")
B = "whatsapp:+910000000102"
send(B, "yes")
send(B, "maaza")
out = send(B, "pepsi")
check("second high sugar item today" in out and "of 6 teaspoons" in out, "2nd sugary pick: running teaspoons")
uid = store.uid(B)
for days_ago in (1, 2):  # sugary picks on the two previous days
    store._db.execute("INSERT INTO intake VALUES (?,?,?,?,?,?,?,?,?)",
                      (time.time() - days_ago * 86400, uid, "Old pick", "salty", 0, 1, 0, 1.0, 0))
store._db.commit()
out = send(B, "kurkure")
check("3 days in a row with a salty pick" in out, "3-day streak message")
send(B, "hindi")
out = send(B, "frooti")
check("तीसरी" in out, "Hindi reminder uses the feminine ordinal")

print("\n=== Shopping lists")
C = "whatsapp:+910000000103"
send(C, "yes")
out = send(C, "oreo, diet coke, britannia english tea cake")
check("No label data yet: Britannia English Tea Cake" in out, "no-data item isn't called 'fine'")
check("Look fine: Coca-Cola Diet Coke" in out, "clean item listed as fine")
check("📅" not in out, "lists don't count as today's picks (no reminders)")

print(f"\n{'All checks passed' if not failures else f'{failures} check(s) FAILED'}")
sys.exit(1 if failures else 0)
