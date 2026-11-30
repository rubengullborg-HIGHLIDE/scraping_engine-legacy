"""One journaled Kaufmann/Weekday catalog batch, called under the shared lock."""
from __future__ import annotations
import argparse
import json
import logging
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts.catalog_manifest import save_state
from scripts.import_outcomes import EXIT_OK, EXIT_PARTIAL, is_gone
from scrapers.source_http import StoreRateLimited
from scripts import special_store_batches as special
from scripts.run_inventory_batches import BatchInventoryClient, StagedClient, now
from scripts import sync_store_catalogs as sync
from scripts import refresh_store_inventory as refresh
from scripts.refresh_kaufmann_inventory import refresh_store as refresh_kaufmann

LOG = logging.getLogger(__name__)


def available_catalog_rows(scraper, variation_client, product_url):
    """Only browser-hydrate Kaufmann candidates with explicit available colours."""
    from scrapers.stores.kaufmann_variations import variation_rows_from_payload
    parent = variation_client.resolve_source_parent_id(product_url)
    probe = variation_rows_from_payload(variation_client.fetch_payload(parent, product_url=product_url), parent, product_url)
    if not any(row['source_available'] for row in probe):
        LOG.info('HTTP check: Kaufmann candidate unavailable; browser skipped: %s', product_url)
        return []
    rows = scraper.parse_product_variants_with_js(product_url, allow_unavailable=True, available_only=True)
    if not rows:
        raise RuntimeError('Available catalogue candidate returned no product variants; retry next run')
    if any(row['source_parent_id'] != parent or row.get('source_available') is not True for row in rows):
        raise ValueError('Kaufmann candidate identity/availability changed during hydration')
    return rows


def report_path(manifest, offset):
    return manifest.with_name(f'{manifest.stem}-batch-{offset}.json')


def discover(store, rows):
    known = {row['canonical_url'] for row in rows}
    if store == 'kaufmann':
        from scrapers.full_import.kaufmann import KaufmanScraper
        scraper = KaufmanScraper(launch_browser=False)
        try:
            urls = set(scraper.discover_product_links_from_sitemap('https://www.kaufmann.dk/sitemap.xml'))
            if not urls or (len(known) >= 10 and len(urls) < len(known) * .5):
                raise ValueError('Kaufmann sitemap coverage guard failed')
            return sorted(urls | known)
        finally:
            scraper.close()
    from scrapers.full_import.weekday import Client, discover_catalog, canonical_url, in_scope
    client = Client(delay=3)
    try:
        discovery = discover_catalog(client)
        if not discovery.get('complete'):
            raise ValueError('Incomplete Weekday discovery')
        products = [p for p in discovery['products'] if in_scope(p)]
        urls = {canonical_url(p) for p in products}
        urls.update(canonical_url(v) for p in products for v in p.get('colorVariants', []))
        if not urls:
            raise ValueError('Empty Weekday discovery')
        return sorted(urls | (known - moved_weekday_urls(products, rows, canonical_url)))
    finally:
        client.close()


def moved_weekday_urls(products, rows, canonical_url):
    """Saved URLs whose SKU the listing now publishes under another URL.

    Weekday renames slugs (verified November 2026: SKU 1222604002 moved from
    `...-grey-melange-002` to `...-dark_-brown`, and the old URL returns 404).
    Leaving the old URL out of the manifest stops the sweep from re-failing
    on it; the new URL is in the manifest and `prepare` moves the row there.
    """
    current = {product['sku']: canonical_url(product) for product in products if product.get('sku')}
    return {row['canonical_url'] for row in rows
            if row['source_color_id'] in current and row['canonical_url'] != current[row['source_color_id']]}


def prepare(store, urls, rows):
    selected = [row for row in rows if row['canonical_url'] in urls]
    staged = StagedClient(store, selected)
    args = SimpleNamespace(**{**vars(refresh.parse_args([])), 'no_delay': False})
    known = {row['canonical_url'] for row in rows}
    new_urls = set(urls) - known
    new_rows = []
    moves = []
    failed = []
    if store == 'kaufmann':
        # The selected rows include sold-out and unpublished colours, so the
        # shared adapter rechecks them and reports unknown available colours.
        candidates = set()
        stats = refresh_kaufmann(staged, args, candidates=candidates)
        # Failed rows staged no patch, so their saved data and miss counters
        # stay as they were; successful observations are still applied.
        failed.extend(['kaufmann-sweep-row'] * stats.failed)
        from scrapers.full_import.kaufmann import KaufmanScraper
        from scrapers.stores.kaufmann_variations import KaufmannVariationClient, KaufmannVariationUnavailable
        scraper = KaufmanScraper(launch_browser=False)
        variations = KaufmannVariationClient()
        keys = {(row['source_parent_id'], row['source_color_id']) for row in rows}
        try:
            for index, url in enumerate(sorted(new_urls | set(candidates))):
                if index:
                    time.sleep(3)
                try:
                    imported = available_catalog_rows(scraper, variations, url)
                except StoreRateLimited:
                    raise
                except KaufmannVariationUnavailable:
                    # A confirmed 404/410 has no row to import; known products
                    # were handled by the sweep above.
                    continue
                except Exception:
                    LOG.exception('Kaufmann catalog product %s failed; skipped for this batch.', url)
                    failed.append(url)
                    continue
                new_rows.extend(row for row in imported
                                if (row['source_parent_id'], row['source_color_id']) not in keys)
        finally:
            scraper.close()
            variations.close()
    else:
        stats = special.run(staged, args)
        failed.extend(['weekday-sweep-row'] * (stats.failed + stats.skipped))
        from scrapers.full_import.weekday import Client, in_scope, catalog_row
        from scripts.weekday_database import database_row, exclusion_reasons
        by_key = {(row['source_parent_id'], row['source_color_id']): row for row in rows}
        client = Client(delay=3)
        try:
            for url in sorted(new_urls):
                try:
                    product = client.fetch_detail(url)
                    existing = by_key.get((product['productSku'], product['sku']))
                    if existing and existing['canonical_url'] != url:
                        # A known colour under a renamed slug: keep the row, move its URL.
                        moves.append({'id': existing['id'], 'previous_url': existing['canonical_url'],
                                      'canonical_url': url})
                    if not in_scope(product):
                        continue
                    inventory = client.fetch_inventory(product)
                    checked = now()
                    row, flags = catalog_row(product, inventory, url, checked)
                    if flags:
                        raise ValueError(f'Incomplete Weekday catalog inventory: {flags}')
                except StoreRateLimited:
                    raise
                except Exception as exc:
                    if is_gone(exc):
                        continue
                    LOG.exception('Weekday catalog product %s failed; skipped for this batch.', url)
                    failed.append(url)
                    continue
                row.update(price_observed_at=checked, inventory_observed_at=checked,
                           inventory_complete=True, inventory_warnings=[])
                if row['aarhus_available'] is True:
                    reasons = exclusion_reasons(row)
                    if reasons:
                        LOG.warning('Weekday catalog product %s not imported: %s', url, ', '.join(reasons))
                        continue
                    new_rows.append(database_row(row))
        finally:
            client.close()
    # Linked source URLs can resolve to the same colour.
    unique = {(row['source_parent_id'], row['source_color_id']): row for row in new_rows}
    return dict(patches=staged.patches, history=staged.history, new_rows=list(unique.values()),
                moves=moves, failed=len(failed), done=False)


def apply(database, store, plan):
    spec = special.CATALOG_SPECS[store]
    for patch in plan['patches']:
        database.patch_row(spec, patch['id'], patch['payload'])
    for entry in plan['history']:
        database.queue_history_observation(entry)
    database.flush_history()
    for move in plan.get('moves', []):
        # Only move a row still at its old URL, so a journal replay is a no-op.
        # updated_at is left alone: it guards in-flight inventory journals.
        response = database.session.patch(
            database._table_url(spec.table),
            params={'id': f"eq.{move['id']}", 'canonical_url': f"eq.{move['previous_url']}", 'select': 'id'},
            headers={'Prefer': 'return=representation'}, json={'canonical_url': move['canonical_url']},
            timeout=database.timeout_seconds)
        response.raise_for_status()
        if response.json():
            LOG.info('%s row %s moved from %s to %s', store, move['id'], move['previous_url'], move['canonical_url'])
    current = special.read_rows(database, store, include_unavailable=True)
    by_key = {(row['source_parent_id'], row['source_color_id']): row for row in current}
    for row in plan['new_rows']:
        existing = by_key.get((row['source_parent_id'], row['source_color_id']))
        fields = ('updated_at',)
        if existing and any(sync.parse_timestamp(existing.get(field)) > sync.parse_timestamp(row.get(field)) for field in fields):
            raise ValueError('Newer catalog row blocks stale import replay')
        response = database.session.post(database._table_url(spec.table),
            params={'on_conflict':'source_parent_id,source_color_id'},
            headers={'Prefer':'resolution=merge-duplicates,return=minimal'}, json=row,
            timeout=database.timeout_seconds)
        response.raise_for_status()
    touched = {patch['id'] for patch in plan['patches']}
    new_keys = {(row['source_parent_id'], row['source_color_id']) for row in plan['new_rows']}
    observed = {}
    for row in special.read_rows(database, store, include_unavailable=True):
        if row['id'] in touched or (row['source_parent_id'], row['source_color_id']) in new_keys:
            observed[str(row['id'])] = row['updated_at']
    return observed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--store', required=True, choices=list(special.CATALOG_SPECS))
    parser.add_argument('--catalog-manifest', required=True, type=Path)
    parser.add_argument('--offset', type=int, required=True)
    parser.add_argument('--limit', type=int, required=True)
    args = parser.parse_args(argv)
    if args.offset < 0 or args.limit < 1:
        parser.error('Invalid batch bounds')
    sync.load_dotenv(ROOT / '.env')
    url, key = sync.env('SUPABASE_URL'), sync.env('SUPABASE_SECRET_KEY') or sync.env('SUPABASE_SERVICE_ROLE_KEY')
    if not url or not key:
        raise ValueError('Supabase server credentials required')
    database = BatchInventoryClient(url, key,
        history_table=sync.env('STORE_INVENTORY_HISTORY_TABLE', 'store_inventory_history'),
        runs_table=sync.env('STORE_INVENTORY_REFRESH_RUNS_TABLE', 'store_inventory_refresh_runs'))
    path = report_path(args.catalog_manifest, args.offset)
    try:
        if path.exists():
            plan = json.loads(path.read_text())
            if plan['store'] != args.store or plan['limit'] != args.limit:
                raise ValueError('Catalog journal configuration mismatch')
            if plan['done']:
                return EXIT_PARTIAL if plan.get('failed') else EXIT_OK
        else:
            rows = special.read_rows(database, args.store, include_unavailable=True)
            if args.catalog_manifest.exists():
                manifest = json.loads(args.catalog_manifest.read_text())
            else:
                manifest = dict(version=1, store=args.store, items=discover(args.store, rows))
                save_state(args.catalog_manifest, manifest)
            if manifest.get('version') != 1 or manifest.get('store') != args.store or not manifest['items']:
                raise ValueError('Invalid catalog discovery manifest')
            plan = prepare(args.store, manifest['items'][args.offset:args.offset + args.limit], rows)
            plan.update(store=args.store, limit=args.limit)
            save_state(path, plan)
        plan['observed'] = apply(database, args.store, plan)
        plan['done'] = True
        save_state(path, plan)
        return EXIT_PARTIAL if plan.get('failed') else EXIT_OK
    finally:
        database.close()


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    raise SystemExit(main())
