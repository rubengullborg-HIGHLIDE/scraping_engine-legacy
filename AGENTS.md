# HIGHLIDE Scraping Engine

This repository contains the Python scraping and data-ingestion jobs for HIGHLIDE, a platform for showing clothing products available in smaller local fashion stores, starting in Aarhus, Denmark.

## Current Purpose

The scraper project has two separate ingestion concerns:

- Full catalog import: initial or occasional broad product imports.
- Inventory refresh: frequent dynamic refresh of price and size availability for already-known products.

Do not mix these two paths. Full import can collect names, descriptions, images, brand, category, materials, color, fit, and broad metadata. Refresh jobs should stay narrow and deterministic: current price and size availability for existing database rows.

## Project Structure

```text
.
├── AGENTS.md
├── requirements.txt
├── deployment/
│   ├── digitalocean.md
│   └── systemd/
│       ├── highlide-store-catalog-sync.service
│       ├── highlide-store-catalog-sync.timer
│       ├── highlide-store-refresh.service
│       └── highlide-store-refresh.timer
├── migrations/
│   ├── 001_product_inventory_snapshots.sql
│   ├── 002_simplify_product_inventory_snapshots.sql
│   ├── 003_kaufmann_products.sql
│   ├── 004_kaufmann_aarhus_inventory.sql
│   ├── 005_clean_aarhus_inventory_interface.sql
│   ├── 006_kaufmann_inventory_snapshots.sql
│   ├── 007_romerhus_products.sql
│   ├── 008_lakor_products.sql
│   ├── 009_rains_products.sql
│   ├── 010_stoy_products.sql
│   ├── 011_stoy_remove_unpublished_fields.sql
│   ├── 012_shoechapter_products.sql
│   ├── 013_shoechapter_nullable_aarhus_total_stock.sql
│   ├── 014_skagen_clothing_products.sql
│   ├── 015_suitclub_products.sql
│   └── 016_cejf_products.sql
├── scrapers/
│   ├── base.py
│   ├── inventory.py        # shared SourcePayloadError completeness checks
│   ├── shopify.py          # shared Shopify helpers (variant_prices)
│   ├── full_import/
│   │   ├── cejf.py
│   │   ├── kaufmann.py
│   │   ├── lakor.py
│   │   ├── rains.py
│   │   ├── romerhus.py
│   │   ├── shoechapter.py
│   │   ├── skagen_clothing.py
│   │   ├── stoy.py
│   │   └── suitclub.py
│   └── stores/
│       ├── kaufmann.py
│       └── st_valentin.py
└── scripts/
    ├── import_cejf_products.py
    ├── import_kaufmann_products.py
    ├── import_lakor_products.py
    ├── import_rains_products.py
    ├── import_romerhus_products.py
    ├── import_shoechapter_products.py
    ├── import_skagen_clothing_products.py
    ├── import_stoy_products.py
    ├── import_suitclub_products.py
    ├── refresh_kaufmann_inventory.py
    └── refresh_inventory.py
```

## Scraper Boundaries

### Full Import

Location: `scrapers/full_import/`

These are store-specific catalog scrapers. They are allowed to parse broad product data:

- product URL
- name
- brand
- price at import time
- images
- description
- materials, color, fit, category
- size availability if visible
- store/source info

Kaufmann full import is currently wired through `scripts/import_kaufmann_products.py`. Other full-import scrapers are still saved implementations until dedicated runners are added.

### LAKOR Full Import

Location:

- `scripts/import_lakor_products.py`
- `scrapers/full_import/lakor.py`
- `migrations/008_lakor_products.sql`

LAKOR is a Shopify storefront. Import `all-clothing` catalogue products into
the dedicated `lakor_products` table. Shopify's collection feed omits product
type, so it is discovery only: hydrate each product from its `.js` feed and
keep only established clothing types. Do not import accessories, headwear,
posters, or gift cards.

Each Shopify product represents one colour and its Shopify variants represent
sizes. The stable row key is `source_parent_id + source_color_id`: the first
component of LAKOR's SKU (for example `L1015`) is `source_parent_id` and the
Shopify product id is `source_color_id`. Keep the exact SKU colour as `color`.
Follow every product-page colour-swatch link during import so a direct URL or
limited batch still imports all linked colours of a style. Derive
`color_group` deterministically from LAKOR's displayed swatch hex value and
retain that exact hex value in `raw` for debugging or future remapping.

LAKOR product pages expose product-specific sections. Store them without
mixing in LAKOR's generic brand marketing blocks:

- `Historien` is `description`.
- `Highlights` is a list in `highlights`.
- `Specifikationer` is retained in `specifications`; map colour, material,
  fit, wash instruction, and country of origin into dedicated fields.
- Preserve model notes and size-guide measurements in `model_info` and
  `size_guide`.

Shopify supplies the live online `available` flag per size, and
`compare_at_price` supplies the former price during a sale. It does not expose
online-stock counts.

LAKOR's public variant endpoint is:

```text
GET /variants/{shopify_variant_id}?section_id=store-availability
```

It provides per-size local availability notices for LAKOR's own stores:

```text
lakor-aarhus       LAKOR Shop Aarhus
lakor-copenhagen   LAKOR Shop KBH
lakor-aalborg      LAKOR Shop Aalborg
```

It never provides local quantities. Use `local_inventory` with
`stock_known: false`, `total_stock: null`, and `stock: null`. When a notice
only says "vores butikker", retain that positive overall signal in
`local_available` and `raw`. LAKOR uses its generic “i vores butikker” wording
for availability in all three tracked shops; map that size to all store keys.
When availability is restricted, the endpoint explicitly names the remaining
shops instead. It never provides local quantities.

Useful commands:

```bash
python scripts/import_lakor_products.py --discover-only --preview 10
python scripts/import_lakor_products.py --dry-run --limit 1 --no-delay
python scripts/import_lakor_products.py --url https://www.lakor.dk/products/sport-cola-stripe-short-sleeve-shirt-harbor-blue --dry-run --no-delay
```

### Rains Full Import

Location:

- `scripts/import_rains_products.py`
- `scrapers/full_import/rains.py`
- `migrations/009_rains_products.sql`

Rains is a Shopify storefront where each product is a style, the first variant
option is colour, and the second is size. Import one `rains_products` row per
colour. Use the Rains style number as `source_parent_id` and the normalized
style-colour SKU prefix as `source_color_id`, for example `19030 + 19030-177`.

Do not rely only on the broad `mens-clothing` and `mens-outerwear`
collections. The default discovery set combines and deduplicates all men's
clothing navigation subcollections, including knitwear, woven, fleece,
bottoms, and every outerwear subtype. Collection feeds are discovery only;
hydrate each style from its product `.js` feed and product HTML.

The public inventory endpoint returns all Danish stores in one request:

```text
GET https://rains-locations-api.vercel.app/api/get-inventory?locale=dk
```

Normalize Shopify SKUs such as `19030\\177\\L` to the inventory endpoint's
`19030-177-L` form. Missing SKUs in a warehouse mean zero stock. Store exact
quantities for all sizes in `local_inventory` under these stable keys:

```text
rains-aarhus         Rains Aarhus, Klostertorv
rains-copenhagen     Rains København, Amagertorv
rains-frederiksberg  Rains Frederiksberg, Gammel Kongevej
```

Keep source warehouse identifiers and addresses under `raw`. Use
`local_total_stock`, `local_available`, `aarhus_total_stock`, and
`aarhus_available` as query-friendly summaries. Shopify's `available` flag is
webshop availability only and belongs in `webshop_sizes`.

Rains product HTML also exposes descriptions, materials, functional details,
features, care instructions, the full category path, model measurements, and
size-guide measurements. Preserve compare-at prices as `list_price` only when
they exceed the current price. Full imports write incrementally in bounded
Supabase batches instead of waiting until the entire catalogue is hydrated.

Useful commands:

```bash
python scripts/import_rains_products.py --discover-only --preview 10
python scripts/import_rains_products.py --dry-run --limit 1 --no-delay
python scripts/import_rains_products.py --url https://www.dk.rains.com/products/fleece-zip-jacket-male --dry-run --no-delay
python scripts/import_rains_products.py
```

### STOY Full Import

Location:

- `scripts/import_stoy_products.py`
- `scrapers/full_import/stoy.py`
- `migrations/010_stoy_products.sql`
- `migrations/011_stoy_remove_unpublished_fields.sql` (only for databases
  that already applied the original STOY migration)

STOY is a Shopify storefront. Import the union of its canonical men's
`all-clothing-for-men` and `footwear-for-men` collections into the dedicated
`stoy_products` table, deduplicating any overlap. This intentionally includes
shoes but excludes accessories, home, fragrance, and other non-product categories.

Each Shopify product is one colour and its Shopify variants are sizes. The
stable row key is `source_parent_id + source_color_id`: use STOY's manufacturer
style reference as `source_parent_id` when it is available, and the Shopify
product id as `source_color_id`. Keep the full manufacturer style code and
other Shopify identifiers in `source_product_number`, `webshop_sizes`, and
`raw`, not in the clean inventory object.

STOY server-renders the **"Se tilgængelighed i vores butikker"** panel in each
product page. It exposes size-level availability for these two stores but no
quantities:

```text
stoy-aarhus       STOY Aarhus, Store Torv 4
stoy-copenhagen   STOY København, Landemærket 8
```

Use `local_inventory` with `stock_known: false`, `total_stock: null`, and
`stock: null`. Do not infer stock counts from a positive availability dot or
from Shopify's online `available` flag. The latter belongs only in
`webshop_sizes`. Store the rendered source labels and addresses under `raw`.
Use `local_available` and `aarhus_available` as query-friendly summaries;
the total-stock columns remain zero because quantities are unknown.

Require both tracked stores and an explicit available/unavailable marker for
every Shopify size. Missing stores, missing sizes, duplicate sizes, or absent
availability markers are source errors: retain the previous observation rather
than writing an empty or unavailable inventory.

Product pages include STOY's color swatch, composition, country of origin,
fit guidance, category taxonomy, related colours, collection membership, and
images. Store the source product metafields in `specifications`; STOY does not
publish a separate highlights or care-instructions field, so do not create
placeholder columns for those. When present, parse the product-specific
`Størrelse & Pasform` accordion into `model_info` and `size_guide`.

Useful commands:

```bash
python scripts/import_stoy_products.py --discover-only --preview 10
python scripts/import_stoy_products.py --dry-run --limit 1 --no-delay
python scripts/import_stoy_products.py --url https://stoy.com/da/products/example --dry-run --no-delay
python scripts/import_stoy_products.py
```

### Shoe Chapter Full Import

Location:

- `scripts/import_shoechapter_products.py`
- `scrapers/full_import/shoechapter.py`
- `migrations/012_shoechapter_products.sql`
- `migrations/013_shoechapter_nullable_aarhus_total_stock.sql` (only for
  databases that already applied the original Shoe Chapter migration)

Shoe Chapter is a Shopify storefront. Import men's footwear from the
`collections/men` collection into the dedicated `shoechapter_products` table.
The collection includes non-footwear lifestyle items such as socks and
magazines, so the importer keeps Shopify `Sneakers` products only.

Each Shopify product is one colour and its Shopify variants are sizes. The
stable row key is `source_parent_id + source_color_id`: derive
`source_parent_id` from the variant SKU with the size suffix removed, and use
the Shopify product id as `source_color_id`. Product pages link other colours
under `Andre farver`; follow those links during direct URL imports so a single
test URL imports the full colour family.

Shoe Chapter product pages render exact Aarhus shop stock in the product main
section:

```text
shoechapter-aarhus   Shoe Chapter Aarhus, Store Torv 6
```

The rendered inventory text exposes per-size counts such as `Kun 1 enhed
tilbage`. Store this as known stock in `local_inventory` with
`stock_known: true` and exact `stock` values when every available size has a
count. Some available sizes render only as `På lager`; when this happens, keep
that size available with `stock: null`, set the store-level exact
`total_stock` and `aarhus_total_stock` to null, and set `local_total_stock` to
the sum of known exact size counts as a lower bound. Shopify's `available`
flag is webshop availability only and belongs in `webshop_sizes`.

Product pages expose description, feature bullets, related colours, tags,
images, colour text, fit guidance, and brand-specific size-guide tables. Store
the feature bullets in `highlights`, size tables in `size_guide`, and source
debug metadata in `raw`. Do not create placeholder `model_info`,
`care_instructions`, or `collections` columns unless the site starts exposing
real data for them.

Useful commands:

```bash
python scripts/import_shoechapter_products.py --discover-only --preview 10
python scripts/import_shoechapter_products.py --dry-run --limit 1 --no-delay
python scripts/import_shoechapter_products.py --url https://shoechapter.com/products/new-balance-u991ac2-wind-chime-brilliant-white --dry-run --no-delay
python scripts/import_shoechapter_products.py
```

### Skagen Clothing Full Import

Location:

- `scripts/import_skagen_clothing_products.py`
- `scrapers/full_import/skagen_clothing.py`
- `migrations/014_skagen_clothing_products.sql`

Skagen Clothing is a Shopify storefront. Discover products from the broad
`alt` collection and import them into the dedicated
`skagen_clothing_products` table. Verified on October 19, 2026: the former
`alt-toj-til-maend` discovery returned no candidates; the current men's `alt`
collection contains 214 products, of which 198 are clothing after excluding
Mystery Box, Accessories, Beanie, Caps, and Gavekort. Require the explicit
`ALT TØJ TIL MÆND` tag during discovery. Filter exclusions on product type rather
than the `ACCESSORIES` tag or collection because Skagen also classifies three
real tank tops as accessories.

Each Shopify product represents one colour and its variants represent sizes.
Follow the product-page colour swatches so a direct URL or limited discovery
batch imports all linked colours. Use the common stable swatch-handle prefix as
`source_parent_id` because Skagen's SKU prefixes are inconsistent across some
linked colours; fall back to the normalized SKU style prefix for products with
no linked colours. Use the Shopify product id as `source_color_id`, and retain
the normalized SKU reference, all variant SKUs, and colour-link source data in
`raw`.

The product page server-renders exact, size-level inventory in its
`data-variant-inventories` JSON. The "Se butik" drawer reads this same JSON and
does not make a separate stock request. Fetch product HTML with cache-busting
and no-cache request headers, and store exact quantities for:

```text
skagen-aarhus       Skagen Clothing Aarhus, Store Torv 14
skagen-copenhagen   Skagen Clothing Copenhagen, Klosterstræde 10
```

Do not count the internal Viby J warehouse (`8260`) or `Fiktiv location`
(`8240`) in clean local inventory or summary totals. Preserve all original
locations in `raw`. `local_total_stock` is the sum of known exact stock across
the two tracked shops. Require a complete inventory payload with both tracked
shops for every Shopify variant, including explicit zero quantities. Missing,
malformed, or partial inventory is a source error and must not overwrite saved
stock. Unknown quantities remain nullable in the schema for historical rows.

Skagen product pages expose description paragraphs, bullet highlights,
material compositions, fit language, a three-point fit indicator, model text,
an image-based Size Guide, tags, images, and product type. Store these fields
without adding placeholder fields such as country of origin, which Skagen does
not publish consistently.

Useful commands:

```bash
python scripts/import_skagen_clothing_products.py --discover-only --preview 10
python scripts/import_skagen_clothing_products.py --dry-run --limit 1 --no-delay
python scripts/import_skagen_clothing_products.py --url https://skagen-clothing.dk/products/example --dry-run --no-delay
python scripts/import_skagen_clothing_products.py
```

### SuitClub Full Import

Location:

- `scripts/import_suitclub_products.py`
- `scrapers/full_import/suitclub.py`
- `migrations/015_suitclub_products.sql`

SuitClub's complete-suit pages are Shopify bundle shells whose real inventory
belongs to separate blazer, trouser, and vest products. Import the union of
the public `enkelte-dele`, `toej`, and `sko-til-jakkesaet` collections into the
dedicated `suitclub_products` table. This covers atomic suit parts, shirts,
knitwear, T-shirts, and shoes. Deduplicate on Shopify product id and filter on
the allowed product types so accessories remain excluded. Do not import
`Two-piece suit`, `Three-piece suit`, or `MTM` parent products as ordinary
inventory rows.

Each atomic Shopify product represents one independently purchasable colour.
Use its Shopify product id as the stable `source_product_id`; do not derive a
style id from SuitClub SKUs because SKU prefixes can change between sizes of
the same product. Blazers and vests generally expose size variants, while
trousers can expose both `Pasform` and `Størrelse`. Preserve a trouser's full
variant label, for example `Regular fit / 48 (M)`, so fit variants never
overwrite each other.

Product pages publish product-specific descriptions, material and detail
sections, fit guidance, model measurements, collections, colour relations,
and matching blazer/trouser/vest references in `#stape-product-data`. Prefer
the visible `Materiale` section over conflicting legacy metafields. Retain
matching parts and related colours as relationships; they do not change row
identity.

Keep Shopify's merchant-defined product type in `product_type`, for example
`Suit pants`, `Strik`, or `Sko`. Map `category` and `category_path` to a stable
HIGHLIDE taxonomy such as `Clothing / Suits / Trousers`, `Clothing / Knitwear`,
or `Footwear / Shoes`. Shopify `vendor` remains the clean `brand`: SuitClub
uses vendor labels such as MBO, ERKON, Shirtmakers, HVIID, and Ahler. Prestige,
Premium, Exclusive, and Heritage are collections, not brands; retain them in
`specifications.collection`, tags, and the complete `collections` metadata.

SuitClub embeds a public Shopify Storefront API endpoint and public storefront
token in its theme. Discover and validate this configuration from the product
page rather than committing the token. Query `StoreAvailability.quantityAvailable`
for exact size-level inventory. Keep the internal `Lager Aarhus` location
separate as exact webshop stock in `webshop_sizes`, and store only the four
physical shops in clean `local_inventory`:

```text
suitclub-aarhus       SuitClub Aarhus, Guldsmedgade 42
suitclub-copenhagen   SuitClub Copenhagen, Bredgade 21
suitclub-odense       SuitClub Odense, Kongensgade 2
suitclub-aalborg      SuitClub Aalborg, Slotsgade 2
```

`local_total_stock` is the exact sum across the four physical shops and
`aarhus_total_stock` is the exact physical Aarhus total. Leave quantities and
availability null when the Storefront product or required location data is
missing; never convert incomplete API data to zero. Batch Storefront queries
and retain the default polite delays for a full import.

Useful commands:

```bash
python scripts/import_suitclub_products.py --discover-only --preview 10
python scripts/import_suitclub_products.py --dry-run --limit 1 --no-delay
python scripts/import_suitclub_products.py --url https://suitclub.dk/products/prestige-navy-blazer --dry-run --no-delay
python scripts/import_suitclub_products.py
```

### CEJF Full Import

Location:

- `scripts/import_cejf_products.py`
- `scrapers/full_import/cejf.py`
- `migrations/016_cejf_products.sql`

CEJF is a small Shopify storefront. Import the public `men` collection into
the dedicated `cejf_products` table. The collection currently contains only
men's clothing and every product carries the `men` tag; retain that explicit
tag check so women's products are never imported through a future feed error
or direct URL. Shopify product type and SKU are currently empty for every
product, so do not create top-level placeholder columns for them. Use the
stable Shopify product id as `source_product_id`.

Each Shopify product represents one colour and has six size variants from XS
through 2XL. The collection feed already contains the complete descriptions,
images, prices, tags, and live Shopify webshop `available` flag, so a normal
full import needs only the paginated collection request. Product descriptions
publish fabric descriptions, fit language, and country of origin. Preserve
their full source text, extract exact material phrases rather than guessing a
composition, and map title-based product categories to Shirts, Overshirts,
Jackets, or Pants. CEJF does not publish separate highlights, model info,
size-guide, or care fields, so do not add placeholder columns for them.

CEJF lists one physical shop at Graven 3B in Aarhus, but its storefront does
not publish local pickup inventory. The public Shopify Storefront API returns
empty `storeAvailability` and `locations`, while exact `quantityAvailable`
requires a scope the storefront has not exposed. CEJF-specific verification
established that its Shopify size availability is the usable boolean signal
for its single Aarhus shop. Map each variant's online `available` flag to the
Aarhus size's `available` field, but never infer a quantity. Keep exact online
counts unknown in `webshop_sizes`, and represent the physical shop as:

```text
cejf-aarhus    Ćejf Aarhus, Graven 3B
```

Use `stock_known: false`, `stock: null`, and `total_stock: null` for local
inventory. Set store-, local-, and Aarhus-level `available` summaries from
the per-size booleans. Keep `local_total_stock` and `aarhus_total_stock` null
until the store exposes reliable counts.

Useful commands:

```bash
python scripts/import_cejf_products.py --discover-only --preview 10
python scripts/import_cejf_products.py --dry-run --limit 1 --no-delay
python scripts/import_cejf_products.py --url https://cejf.dk/products/classic-men-s-shirt-4-way-stretch-navy --dry-run --no-delay
python scripts/import_cejf_products.py
```

### Shared Shopify layer (use for every new Shopify store)

New Shopify stores are built on `scrapers/shopify.py` (storefront client with
guarded collection pagination, `money` for both øre `.js` and kroner
`products.json` prices, `variant_prices`, `option_value`, `images`,
`plain_text`, shared `color_group` vocabulary) and imported through
`scripts/shopify_import.py`. A store module supplies discovery scope and a
`product_to_row`; its import script is a `ShopifyStore` definition plus a
`hydrate` function. Rows key on the Shopify product id
(`source_product_id`), never on a derived style id.

### Takeoff Copenhagen Full Import (parked)

**Status, November 9, 2026: parked; do not run or register.** The inventory
endpoint below answers `401 Unauthorized` to anything but Takeoff's own
website, and Shopify's public pickup-availability fragment reports "Pickup
available" at both shops even for sizes with zero shop stock (Takeoff keeps
sourceable sizes open), so there is no usable public Aarhus stock source. Do
not imitate the website's origin to get past the 401. Resume only if Takeoff
installs the HIGHLIDE Shopify app or grants access to the endpoint; the code
and the empty `takeoff_products` table are kept for that.

Location: `scrapers/full_import/takeoff.py`, `scripts/import_takeoff_products.py`,
`supabase/migrations/20261109103103_takeoff_kingsqueens_products.sql`.

Discover from the `all` collection and keep product types `Sneakers`,
`T-shirts`, `Hoodies & Sweatshirts`, `Jackets`, `Pants & Shorts` and
`Preloved`; collectibles, accessories, headwear, watches and bags stay out.
Preloved rows get `condition = 'preloved'`.

Exact per-size stock for both shops comes from Takeoff's own endpoint,
which its product page uses for the store-availability drawer:

```text
GET https://sell.takeoffcph.dk/api/shopify/inventorylevels?q=<shopify product id>

takeoff-aarhus       Takeoff Aarhus, Guldsmedgade 24A
takeoff-copenhagen   Takeoff Copenhagen, Vingårdstræde 20
```

A size is in a shop when pickup is available and `quantityAvailable > 0`.
Shopify's online `available` flag is not stock: Takeoff sells most sizes on
5–10 day sourcing. Prices differ per size; `current_price` is the lowest.

```bash
python scripts/import_takeoff_products.py --discover-only --preview 10
python scripts/import_takeoff_products.py --url https://takeoffcph.dk/products/air-max-1-white-pure-platinum-black-leather --dry-run --no-delay
python scripts/import_takeoff_products.py
```

### Kings & Queens Full Import

Location: `scrapers/full_import/kings_queens.py`,
`scripts/import_kingsqueens_products.py`, same migration as Takeoff.

Import the `herre` collection except `Accessories til herre`,
`Halstørklæder til herre` and gift cards. Underwear, socks and swimwear are
in scope. Untyped products in `herre` are clothing and are kept.

Aarhus availability is Shopify's pickup-availability fragment, one request
per size (`/variants/<id>/?section_id=pickup-availability`). Every size
lists all shops, sold-out sizes included, as
`li.pickup-availability-list__item.is-available|is-unavailable`. Track only:

```text
kingsqueens-aarhus   Kings & Queens Aarhus, Bruun's Galleri (source name "K&Q Århus Bruuns")
```

No quantities are published: `stock_known: false`, size `stock: null`, and
`aarhus_total_stock`/`local_total_stock` null. A fragment without the Aarhus
entry or its marker is a source error.

```bash
python scripts/import_kingsqueens_products.py --discover-only --preview 10
python scripts/import_kingsqueens_products.py --url https://kingsqueens.dk/products/dk0a8cckblk1-black --dry-run --no-delay
python scripts/import_kingsqueens_products.py
```

Neither store is registered in `STORE_SPECS`/`CATALOG_SPECS` yet: adding a
store changes the checkpointed store list of the running daily/weekly cycles,
so registration is its own step after the initial local import.

### Rømerhus Full Import

Location:

- `scripts/import_romerhus_products.py`
- `scrapers/full_import/romerhus.py`
- `migrations/007_romerhus_products.sql`

Rømerhus is the BESTSELLER Stores Shopify storefront. Import men's products
into the dedicated `romerhus_products` table. Each Shopify product is one
colour and its Shopify variants are sizes. Its unique key is
`source_parent_id + source_color_id`, using the BESTSELLER style reference
when available and the Shopify product id respectively.

Do not infer local stock from Shopify's online `available` flag. Exact Click &
Collect quantities are available through the public storefront endpoints:

```text
GET  /apps/bestseller-functions/locations
POST /apps/bestseller-functions/variant-stock
```

Store both locations in `local_inventory` using stable keys:

```text
romerhus-aarhus       BESTSELLER Aarhus - Rømerhus
gammeltorv-copenhagen BESTSELLER København – Gammeltorv
```

`local_inventory` follows the clean `{"stores": {...}}` interface. Keep source
location ids and raw variant-stock data in `raw`; use `local_total_stock`,
`local_available`, `aarhus_total_stock`, and `aarhus_available` for summaries.
The default discovery set combines the men's clothing-category collections
with `nyheder-test`. The mixed news feed is filtered to products tagged
`News-mænd` whose BESTSELLER taxonomy identifies clothing, socks, or footwear;
accessory groups such as bags, belts, headwear, scarves, ties, and mittens stay
excluded. Catalogue collection feeds are used only for discovery; the importer
then reads each product's Shopify product feed to retain the full description,
price, type, colour, and material data. Keep the default polite delay enabled
for a full import.

Useful commands:

```bash
python scripts/import_romerhus_products.py --discover-only --preview 10
python scripts/import_romerhus_products.py --dry-run --limit 1 --no-delay
python scripts/import_romerhus_products.py --url https://bestseller-stores.dk/products/t-shirts-tops_t-shirt_relaxed-fit_black_16104335_5221603 --dry-run --no-delay
```

### Kaufmann Full Import

Location:

- `scripts/import_kaufmann_products.py`
- `scrapers/full_import/kaufmann.py`
- `migrations/003_kaufmann_products.sql`

Kaufmann products should be imported into the dedicated `kaufmann_products` table, not the frontend-facing `products` table.

The Kaufmann importer discovers product URLs from:

```text
https://www.kaufmann.dk/sitemap.xml
```

That sitemap points to a compressed child sitemap ending in `.xml.gz`; the importer follows and decompresses it. As of July 8, 2026 it discovers 4,878 Kaufmann product URLs.

The importer uses Playwright to read Kaufmann's live Alpine state:

```js
Alpine.store('productStore')
```

Kaufmann color variants are keyed by `colorId`. The stable unique key for rows in `kaufmann_products` is:

```text
source_parent_id + source_color_id
```

For each color variant, the importer stores:

- product/style metadata: URL, name, brand, description, materials, fit, images, price
- top-level `source_product_number` is currently null for Kaufmann variant rows; Kaufmann exposes product numbers at size level, so keep those source refs in `webshop_sizes` or `raw`, not in the frontend-facing inventory shape
- `category` is currently null unless a future scraper revision extracts a reliable Kaufmann category/breadcrumb
- `color`: the exact Kaufmann color name, for example `SORT`, `HVID`, `NAVY`
- `color_group`: Kaufmann's grouped color family, for example `Sort`, `Hvid`, `Blå`
- `webshop_sizes`: online-shop stock, kept only as reference
- `local_inventory`: clean reusable Aarhus store inventory for product detail pages
- `local_total_stock`, `local_available`, `aarhus_total_stock`, `aarhus_available`: equal summaries, because every tracked Kaufmann shop is in Aarhus
- `inventory_checked_at`

`local_inventory` is a store-agnostic JSON interface, shared with every other store table. Keep source-specific ids such as Kaufmann `warehouse_id`, `productNumber`, and size variant ids out of this object; put them in `raw` if they are useful for debugging or future scraper work.

```json
{
  "stores": {
    "bruuns-galleri": {
      "name": "KAUFMANN Aarhus, Bruuns Galleri",
      "stock_known": true,
      "available": true,
      "total_stock": 4,
      "sizes": {
        "S": { "available": false, "stock": 0 },
        "M": { "available": false, "stock": 0 },
        "L": { "available": true, "stock": 2 }
      }
    }
  }
}
```

Use stable ASCII slugs as store keys, for example `aarhus-c`, `bruuns-galleri`, or `storcenter-nord`. Put the display label in `name`. If a future store only exposes whether a size is available but not exact counts, use `stock_known: false` and `stock: null`.

Keep `aarhus_total_stock` and `aarhus_available` as query-friendly summary columns. Do not recreate split top-level JSON columns such as `aarhus_sizes` or `aarhus_store_stock`.

The Aarhus stores currently tracked are:

```text
bruuns-galleri    KAUFMANN Aarhus, Bruuns Galleri
storcenter-nord   KAUFMANN Aarhus, Storcenter Nord
aarhus-c          KAUFMANN Aarhus, Strøget - Regina
```

Do not treat Kaufmann's top-level `availability` as local stock. That field is webshop availability. Local store inventory is under each size option's `stock` object, keyed by store/warehouse.

Useful commands:

```bash
python scripts/import_kaufmann_products.py --discover-only --preview 10
python scripts/import_kaufmann_products.py --dry-run --limit 1 --no-delay
python scripts/import_kaufmann_products.py --limit 100
python scripts/import_kaufmann_products.py --offset 100 --limit 100
```

Run large imports in batches with polite delays. A full Kaufmann import can involve thousands of product pages and multiple color variants per page.

Current Kaufmann import status as of July 8, 2026:

- The initial full Kaufmann import has completed.
- `kaufmann_products` contains 8,023 color-variant rows from 4,878 distinct product pages.
- 1,258 color variants have `aarhus_available = true`.
- 828 distinct product pages have at least one Aarhus-available color variant.
- The table contains 103 brands.
- Summed local Aarhus stock across all imported color variants is 20,297 units.
- The inventory JSON (now `local_inventory`) uses the clean `{"stores": {...}}` interface on all rows.
- No persisted import log is guaranteed unless the script was run with shell redirection into `logs/`.

Useful status SQL:

```sql
select
  count(*) as total_variant_rows,
  count(distinct canonical_url) as total_product_pages,
  count(*) filter (where aarhus_available) as aarhus_available_variant_rows,
  count(distinct canonical_url) filter (where aarhus_available) as product_pages_with_any_aarhus_available_variant,
  max(scraped_at) as newest_scraped_at
from public.kaufmann_products;
```

### Inventory Refresh

Location:

- `scripts/refresh_inventory.py`
- `scripts/refresh_kaufmann_inventory.py`
- `scrapers/base.py`
- `scrapers/stores/`

This path reads existing product rows from Supabase and updates only dynamic fields. It must not create duplicate product rows.

The stable update key is the database product row `id`, because the job first reads products and then patches the same row. For long-term product identity across tables, prefer `store + source_variant_id` or `store + normalized variant URL` once full import captures those fields.

The legacy generic refresh path (`scripts/refresh_inventory.py`) is still oriented around the frontend-facing `products` table.

Kaufmann refreshes through the shared store path like every other store.
`scripts/refresh_kaufmann_inventory.py` is its adapter in
`refresh_store_inventory.STORE_REFRESHERS`:

- Fetch Kaufmann's public variation JSON once per `source_parent_id`; no Playwright.
- Patch existing rows by database `id` through the shared patch and history code; never insert rows. Unknown colours are left to the weekly catalog batch.
- A known colour missing from a successful response increments `consecutive_source_misses` without a history observation; the second consecutive miss marks it unavailable (`color_missing_from_variation_twice`).
- A confirmed 404/410 product page or variation endpoint marks the style's known rows unavailable with zeroed inventory; prices are kept.
- `source_available` and `publication_status` follow Kaufmann's colour `available` flag and are part of the Kaufmann history fingerprint.

Kaufmann history is `store_inventory_history` with `store = 'kaufmann'`;
operational runs are the shared `store_inventory_refresh_runs`. The
`kaufmann_inventory_history` view and the archived snapshot tables are gone.
`kaufmann_inventory_refresh_runs` and the read-only `aarhus_inventory` /
`last_inventory_checked_at` aliases remain only until the website and
Backstage read the shared names; then apply
`maintenance/drop_kaufmann_compatibility.sql`.

The sequential store refresh is handled by
`scripts/refresh_store_inventory.py`. It refreshes every store table in a fixed sequence and
patches existing product rows by database `id` only. It must not create catalog
rows or rewrite stable metadata.

History for every store is stored in the shared `store_inventory_history` table.
It stores one interval per consecutive dynamic state. The database trigger
fingerprints each incoming observation: an unchanged state extends the current
interval and increments `observation_count` at most once per UTC day; a changed
state inserts a new interval. Keep prices, clean local inventory, summary totals,
availability, and refresh status. Webshop sizes, URLs, and source identifiers
remain on live product rows and are intentionally not duplicated in history.
`store_inventory_refresh_runs` records one operational row per sequential
refresh invocation. A failed fetch that does not update the product row must not
create a misleading inventory-history observation.

Weekly non-Kaufmann catalog reconciliation is handled by
`scripts/sync_store_catalogs.py` and
`migrations/019_store_product_lifecycle.sql`. It invokes the existing eight
full import scripts sequentially. Use each importer's `updated_at` written
after the orchestration start time as the successful seen-set: seen rows are
activated and have their catalog miss counter reset, while absent rows advance
one miss. Confirm a product as `missing` only after two consecutive successful
weekly imports omit it. On confirmation, clear its inventory, retain it as a
soft tombstone, and write a `catalog_missing` dynamic snapshot. Never advance
catalog misses after a failed importer, a limited test import, a dry run, or
when fewer than 50% of previously publishable rows were refreshed. Reappearing
rows become active again automatically.

Useful Kaufmann refresh commands:

```bash
python scripts/refresh_store_inventory.py --store kaufmann --dry-run --limit 5 --no-delay
python scripts/refresh_store_inventory.py --store kaufmann --limit 1 --no-delay
```

Scheduled runs go through `scripts/run_inventory_batches.py` and
`highlide-store-refresh.timer`; see `deployment/digitalocean.md`.

Parallel refresh guidance:

- It is okay to run different store refresh scripts in parallel later if they touch separate store tables/rows and the droplet has enough CPU and memory.
- Do not run multiple Kaufmann refreshes at the same time. The shared batch runner uses `flock` to prevent overlap.
- If Kaufmann ever needs parallelization, partition deliberately with `--offset` and `--limit`, use separate service names and lock files, and monitor Supabase/API load. Do not let two workers refresh the same `kaufmann_product_id` set for the same `checked_bucket`.
- With the current observed load, keep Kaufmann at one worker unless runtime becomes a real problem.

## Current Database Assumptions

The current production shape is a single `products` table with fields similar to:

- `id`
- `url`
- `navn`
- `pris`
- `brand`
- `description`
- `materials`
- `color`
- `fit`
- `sizes`
- `images`
- `store`
- `category`

The refresh job is configured through environment variables so it can map to this Danish/current schema.

There is also a dedicated Kaufmann import table:

```text
kaufmann_products
├── source_parent_id
├── source_color_id
├── source_url
├── canonical_url
├── source_product_number
├── name
├── brand
├── color
├── color_group
├── current_price
├── list_price
├── description
├── materials
├── fit
├── category
├── images
├── webshop_sizes
├── local_inventory
├── local_total_stock
├── local_available
├── aarhus_total_stock
├── aarhus_available
├── inventory_checked_at
└── raw
```

`kaufmann_products` has RLS enabled. Do not add broad public policies without checking frontend access requirements.

Recommended current `.env` mappings:

```bash
SUPABASE_PRODUCTS_TABLE=products
SUPABASE_PRODUCT_ID_COLUMN=id
SUPABASE_PRODUCT_URL_COLUMN=url
SUPABASE_ACTIVE_COLUMN=skip
SUPABASE_CURRENT_PRICE_COLUMN=pris
SUPABASE_SIZE_STATUS_COLUMN=sizes
SUPABASE_JSON_TEXT_COLUMNS=sizes
SUPABASE_INVENTORY_HISTORY_TABLE=product_inventory_snapshots
SUPABASE_HISTORY_BUCKET_MINUTES=120
```

Do not commit `.env`. Use `.env.example` for non-secret examples.

## Supabase Credentials

Use the Supabase project URL and the server-side secret key:

```bash
SUPABASE_URL=https://your-project-ref.supabase.co
SUPABASE_SECRET_KEY=your-sb-secret-key
```

Do not use the publishable key for cron/server refresh jobs. Do not expose the secret key to frontend code.

## History Table

The current history table is intentionally simple:

```text
product_inventory_snapshots
├── product_id
├── store
├── product_url
├── checked_at
├── checked_bucket
├── price
└── sizes
```

`checked_at` is stored in UTC. Denmark time should be handled in the frontend or reporting layer.

The refresh job upserts one row per product per `checked_bucket`, currently defaulting to 120 minutes. This makes cron retries idempotent inside the same two-hour window.

## Local Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m playwright install chromium
```

Dry run:

```bash
python scripts/refresh_inventory.py --dry-run --limit 3 --no-delay
```

Limited write test:

```bash
python scripts/refresh_inventory.py --limit 3 --no-delay
```

Production-style run:

```bash
python scripts/refresh_inventory.py
```

## Cron Deployment

Recommended DigitalOcean cron entry:

```cron
0 */2 * * * cd /opt/highlide/scraping_engine && .venv/bin/python scripts/refresh_inventory.py >> logs/refresh_inventory.log 2>&1
```

Make sure the server has:

- Python virtualenv installed
- `requirements.txt` installed
- Playwright Chromium installed
- `.env` present with Supabase secret credentials
- `logs/` directory created

Prefer the shared systemd timer files in `deployment/systemd/` on DigitalOcean. See `deployment/digitalocean.md` for the full server runbook.

## Known Limitation: Color Variants

Many fashion store pages represent one clothing style with multiple color variants. Each color can have different size availability.

The current `products` table stores product rows with a `color` field, but not a stable source variant id. Kaufmann refresh currently tries to select the matching color using the row color text before extracting sizes. This is a heuristic and can be wrong when the store page exposes only family-level product data or image-only color swatches.

For Kaufmann, the full-import path now solves this by importing one row per color variant into `kaufmann_products`, using Kaufmann's `colorId` as `source_color_id`. Prefer this table for Kaufmann catalog experiments and local Aarhus inventory modeling.

The better future model is:

```text
products
  shared style/catalog fields

product_variants
  product_id
  store
  color
  source_variant_id
  variant_url
  images
  current_price

variant_inventory_snapshots
  variant_id
  checked_at
  checked_bucket
  price
  sizes
```

Until then, treat size availability on multi-color products as best-effort.

## Engineering Notes

- Keep refresh deterministic. Do not use AI for price or stock refresh.
- Prefer explicit store-specific selectors over a generic parser until there are enough stores to justify abstraction.
- Keep delays polite. Small local stores should not be hit aggressively.
- Store raw/debug data only when actively debugging; keep long-term history narrow.
- Use UTC timestamps in the database.
- Avoid schema churn in the frontend-facing `products` table unless the frontend is updated with it.

### Resumable weekly catalog cycles

`run_catalog_batches.py` is the systemd catalog entry point. It freezes discovery
with `catalog_manifest.py`, advances only successful batches, and releases the
shared inventory lock between them. Twelve stores use generic catalog
reconciliation; Kaufmann and Weekday use journaled special batches (below). Do not add an outer flock to this
service. Do not reconcile absence from a partial manifest or count intervening
daily inventory timestamps as catalog observations. Keep the checkpoint and its
manifest directory together. Refer to the October 19 follow-up in
`deployment/digitalocean.md` for scheduling, retries and recovery limits.

### Incomplete source data and per-product failures

Every store parser raises `SourcePayloadError` (`scrapers/source_http.py`)
when a source answers but omits data needed to describe stock: a missing
variant, a tracked store or warehouse that is absent or empty, unrecognised
availability wording, missing inventory markup, or duplicate size labels.
Never translate such a response into zero stock or "unavailable". The daily
refresh counts the row as failed and keeps the saved observation. Shared
checks live in `scrapers/inventory.py`; reuse them for new stores.

The daily batch runner retries a failed row at most `MAX_ROW_ATTEMPTS` (3)
times per cycle, an hour apart; then it is dropped until the next cycle so
the cycle can finish. Adapter-wide exceptions and rate limits do not use up a
row's attempts. `failed_products` still counts attempts, not distinct rows.

Weekday keeps the saved price while a Danish voucher is inside its published
window (the API keeps sending it after `voucherStop`), but a complete stock
observation is still saved.

Know each source's real "nothing in stock" shape before adding a check:
LAKOR renders an empty `.product-availability` for sizes no shop holds, and
Rømerhus omits Gammeltorv (never Aarhus) for sizes Gammeltorv never stocked.

Catalogue importers wrap each product in `ItemOutcomes.item()`
(`scripts/import_outcomes.py`) and keep database writes outside that block:

- 404/410: the product is gone; skip it (reconciliation counts it as unseen).
- Other per-product errors: skip it and exit `EXIT_PARTIAL` (3). The runner
  advances the batch but does not advance catalogue misses for that store in
  this cycle.
- `StoreRateLimited`, or every product in the batch failing: exit 1 and retry.

A weekly cycle still unfinished at its next scheduled Sunday is superseded:
unfinished stores are closed as `partial` without reconciliation and a new
cycle starts, so one blocked store cannot stop every other catalogue.
Catalogue sightings come only from the runner's per-batch observations; a
daily inventory write to `updated_at` is never a sighting and never shields
a row from a miss.

### Unified store batches (supersedes separate Kaufmann scheduling)

Both batch runners now include Kaufmann and Weekday, for 14 stores including
Magasin. After `20261019134922_unify_inventory_observations.sql`, Kaufmann and
Weekday write shared `store_inventory_history`. Weekday saves price and stock
together using `inventory_checked_at`, `scraped_at`, and `updated_at`. `run_special_catalog_batch.py`
provides journaled catalog batches for both; do not apply generic catalog-miss
reconciliation to them. Daily operational cycles use the shared run table,
with Kaufmann history copied into the shared table without losing interval
counts or lifecycle fields. Since October 26 Kaufmann's daily refresh is an
ordinary shared adapter; only its weekly catalog sweep remains special.
The shared timers replaced the legacy Kaufmann timers, which are removed. Weekday catalog tracking
requires `20261019133636_weekday_catalog_batch_runs.sql` before deployment.
