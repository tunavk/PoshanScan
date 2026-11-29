# PoshanScan prototype

WhatsApp nutrition nudge: send a photo of a product's barcode (or type what you're buying), get **one warning**
and **one affordable swap**.

**Barcode-first (default, free).** Barcodes are read on our own server (zxing-cpp), and typed names and lists are
matched against the team's food database (475 products incl. McDonald's, KFC and street food, plus 380 healthy
alternatives) and ~7,300 more from Open Food Facts. No API key or paid service is needed. Photos of pack fronts, nutrition tables and
written lists are an optional extra (section 3). Without a key the bot never offers them.

```
WhatsApp → Twilio → /whatsapp webhook (server.py)
  → bot.py: consent / commands / route input (all photos in a message are read together)
      ├─ barcode            → zxing-cpp decodes → products.py lookup
      ├─ front of pack      → vision.py (Claude) reads brand/name/flavour → products.search → "Which one is it?" if unsure
      ├─ several packs      → every pack (or barcode) in the photo(s) is checked like a list, three-price swaps for each
      ├─ nutrition table    → vision.py reads the numbers → answer straight away + remember the product (contrib.py)
      ├─ list photo         → vision.py reads the items
      └─ typed text         → barcode digits, or fuzzy-matched shopping list
  → products.py lookup order: team database (team.py) → curated CSV → catalog.db (Open Food Facts India)
     → shoppers' contributions → live Open Food Facts (outside sources go through quality.py sanity checks)
  → scoring.py: the team's rules (limits, added sugar, A–E grades) → grade + every HIGH nutrient, worst first
  → swaps.py: the team's matched swap (Same craving; MORE shows Cheaper + Best for health),
     or the curated swap table for products the team hasn't covered
  → messages.py (English/Hindi) + label_image.py (black octagon PNG)
  → nudges.py: the team's daily reminders ("second high sugar item today, 8 of 6 teaspoons", streaks, praise)
  → reply sent via Twilio REST API; event logged to SQLite (hashed numbers)
```

## 1. Try it locally (no WhatsApp needed)

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```
Open **http://localhost:8000**: a chat that runs the same bot as WhatsApp. Click the examples on the left, type,
attach a barcode photo (📎, or drag it onto the chat) or snap one with the webcam (📷). "Start as a new shopper"
resets to the consent step. `.venv/bin/python simulate.py` is the same chat in the terminal.

Type `yes`, then things like `good day`, `pepsi`, `samosa`, `mcaloo tikki`, `oreo, lays, diet coke`, `8901058000290`,
or `/img path/to/barcode.jpg`. `more` (other swaps), `week` (last 7 days), `hindi`, `english`, `stop` also work.

**Swaps at three prices.** A flagged product gets three healthier swaps from the team's alternatives for the same
craving, priced per serving relative to the product: *Cheaper* (the healthiest option below its price), *Similar price*
(the healthy option closest to its price) and *Premium* (the healthiest option above it). When the product's price
isn't known, the middle of the options' prices stands in for it. `budget=20` (also `budget 20`, `Budget = ₹20`)
lists healthier swaps at ₹20 a serving or less, for the product just checked and for every scan after it, until
`budget off`. Typed and photographed shopping lists still get one swap per item, but a photo of several packs
(or several barcodes) gets the three price options, or the budget options, for every flagged pack.

**Fast-food chains.** For McDonald's, KFC, Burger King and Domino's items, the team's QSR Swaps sheet adds the
lighter pick on the same menu first ("🍔 Lighter on the same menu: Veg Surprise Burger, about 73% lighter on
saturated fat, salt and sugar"), or says the item is already one of the lighter picks. In shopping lists it is the
one swap shown.

## 2. Connect to real WhatsApp (Twilio sandbox, ~15 min)

1. Create a free account at twilio.com. In the console, open **Messaging → Try it out → Send a WhatsApp message**.
   From your phone, send the `join <code>` message it shows to **+1 415 523 8886**.
2. Start a public tunnel to your laptop (no account needed):
   ```bash
   brew install cloudflared
   cloudflared tunnel --url http://localhost:8000
   ```
   Copy the `https://….trycloudflare.com` URL it prints.
3. `cp .env.example .env` and fill in `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `PUBLIC_BASE_URL` (the tunnel URL)
   and a random `POSHAN_SALT`.
4. Run the server in a second terminal: `./run.sh`
5. In Twilio's **Sandbox settings**, set *When a message comes in* to `https://….trycloudflare.com/whatsapp` (POST). Save.
6. Message the sandbox number on WhatsApp: `hi`.

The quick-tunnel URL changes each time cloudflared restarts. When it does, update `.env` and the Twilio setting.
Each tester has to send the `join` message once.

## 3. Optional: photos of pack fronts, labels and lists

Off by default. Put an `ANTHROPIC_API_KEY` (from console.anthropic.com) in `.env` and restart to switch it on. Photos are
read by Claude Haiku 5.5, shrunk to at most 1568 px first: roughly $0.0005 (about 4 paise) a photo. In the web app the
📷 camera then reads the front of the pack or its nutrition label, not just the barcode. Without a key, the
bot runs barcode-first: its welcome/help messages only offer barcode photos and typing, an unknown barcode gets
"try typing the product name", and front-of-pack photos, nutrition tables, list photos and teaching new products are off. Claude only *reads* the photo (names and printed
numbers). It never estimates nutrients, and every health judgement stays in the rule-based `scoring.py`.

**Teaching the bot a product it doesn't know.** An unknown barcode or front photo makes the bot ask for the nutrition
table (and the front, for the name). The shopper gets their answer from their own photo straight away, and the numbers
are saved for everyone:

- one shopper's reading is shown to others as *"from one shopper's photo, not yet confirmed"*
- once two different shoppers' readings agree (within 10%), it is shown as *"from shoppers' photos"*
- readings that fail the sanity checks (impossible values, calories not matching fat/carbs/protein) are rejected
- photos are never stored, only the numbers; `STOP` keeps a user's contributions but removes the link to them

Tests (no API key needed):

- `.venv/bin/python tests/test_team_db.py`: the team database: rules, grades, swaps, MORE, reminders
- `.venv/bin/python tests/test_barcode_only.py`: barcode-first mode, real barcode decoding on generated photos
- `.venv/bin/python tests/test_photo_flows.py`: the optional photo flows, with canned photo readings

## 4. The product catalogue

`poshanscan/data/catalog.db` holds the Open Food Facts products sold in India that passed `quality.py`.
`catalog_report.txt` lists how many were kept and why the rest were rejected (useful for the report). To rebuild it with
newer data:

```bash
.venv/bin/pip install -r scripts/requirements-import.txt
.venv/bin/python scripts/import_off.py
```

## Editing the data (no coding needed)

**The team's food database is the main source.** Edit the spreadsheet (`PoshanScan_food_database_v3.xlsx`), then:

```bash
.venv/bin/pip install -r scripts/requirements-import.txt
.venv/bin/python scripts/import_team_db.py "path/to/PoshanScan_food_database_v3.xlsx"
```

This rewrites `poshanscan/data/team/` and the bot uses it on its next start. What the bot takes from the sheet:

- **Products**: nutrition, added sugar, serving size, fried, confidence, and the three swaps (`s1_`–`s3_` columns:
  change a swap by typing another alternative ID in the sheet, as its Read Me explains)
- **Healthy Alternatives**: the swap names, prices and reasons. Alternatives can also be scanned or typed themselves
- **Read Me** yellow cells: warning limits, daily limits, teaspoon size, grade bands. Change the limits there the day
  FSSAI notifies its own numbers
- **Nudge Messages**: the English reminder wording (Hindi versions are in `poshanscan/nudges.py`)

Names shown to shoppers are built from brand + product + variant, with research notes such as "flavour not stated" or
the study site of a street-food sample left out. The sheet's `display_name` is still searchable.

**Older data (used for products the team sheet doesn't have):**

- `poshanscan/data/products.csv` has 50 common Indian products. Values are per 100 g/ml and come from Open Food Facts,
  which is crowd-sourced, so **check each row against the real pack before any pilot**. To add a product, scan its
  barcode with any phone barcode app and copy the nutrition table. `serving` is how much is usually eaten at once.
  `aliases` lists the names people type, separated by `|`. `price_inr` is the pack's MRP. It's blank for now: fill it
  from real packs, and swaps that cost more per serving are then skipped automatically.
- `poshanscan/data/swaps.csv` maps category + nutrient to one swap, either a product barcode or `text:…`. Rows are tried
  in order. A product swap is skipped unless it is ≥25% lower, doesn't add a new problem, and doesn't cost more per
  serving. For product swaps the price note is calculated from `price_inr`. For `text:` swaps, `cost_note` is shown as written.

## Rules used (cite these in the report)

Read from the team spreadsheet's Read Me sheet (`poshanscan/data/team/settings.json`):

| | Solid (per 100 g) | Liquid (per 100 ml) | Daily limit (ICMR-NIN 2024) |
|---|---|---|---|
| Sugar | 10 g | 5 g | 25 g added sugar (about 6 teaspoons) |
| Sodium | 400 mg | 100 mg | 5 g salt |
| Saturated fat | 4 g | 3 g | ~22 g (10% of 2000 kcal; not in the team sheet) |

- Thresholds are from Chile's Ley 20.606 (final stage). A warning fires only when a value is **strictly greater**
  than its limit.
- Sugar uses **added sugar** when the label gives it, otherwise total sugar ("total sugar basis"), so naturally sweet
  foods without an added-sugar figure (lassi, juice) are judged on total sugar. Note this as a limitation.
- Grades: each nutrient's value ÷ its limit gives A (≤ 0.25), B (≤ 0.5), C (≤ 1), D (≤ 2) or E (> 2). The overall grade
  is the worst letter, so D and E always mean a warning and A–C never do.
- Reminders count single product checks only, not shopping-list items (a list is a plan, not what was eaten).
- Every HIGH line is followed by its long-term health cost, worded from the WHO guidelines behind the limits:
  sugar: weight gain, type 2 diabetes and tooth decay (WHO, *Guideline: Sugars intake for adults and children*, 2015);
  salt: raised blood pressure, heart disease and stroke (WHO, *Guideline: Sodium intake for adults and children*,
  2012); saturated fat: LDL cholesterol and heart disease (WHO, *Saturated fatty acid and trans-fatty acid intake for
  adults and children*, 2023). ICMR-NIN's *Dietary Guidelines for Indians* (2024) make the same links. The wording is in
  `poshanscan/messages.py` ("risk").

## Data collected (for the ethics section)

`poshanscan.db` stores a salted hash of the phone number (never the number itself), consent, language, and each
scan/warning/swap/feedback event, plus the label numbers shoppers contribute. `STOP` deletes all of a user's rows and
unlinks their contributions. Photos are sent to Anthropic's API to be read and are not stored by the bot. Barcodes
not in our data are looked up on Open Food Facts. Contributed label numbers are shown to other users, never who sent them.

To see results: `sqlite3 poshanscan.db "select kind, product, nutrient, detail from events"`.
