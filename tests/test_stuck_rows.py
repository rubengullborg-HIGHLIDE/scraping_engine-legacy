"""Rows that kept failing the daily cycle in November 2026, and the retry cap."""
from argparse import Namespace
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from scrapers.full_import.skagen_clothing import SkagenClothingScraper
from scrapers.full_import.stoy import StoyScraper
from scrapers.full_import.weekday import (
    ObservationError, canonical_url, catalog_row, slug_from_url, voucher_active, voucher_time,
)
from scrapers.source_http import SourcePayloadError
from scripts import refresh_store_inventory as refresh
from scripts import refresh_weekday_database as daily
from scripts import run_inventory_batches as runner

BLACK_FRIDAY = {'voucherStart': '26 November 2026 00:01 AM GMT+0100',
                'voucherStop': '30 November 2026 00:01 AM GMT+0100',
                'voucherPercentage': 25, 'voucherLabel': 'extra25',
                'voucherEligibleMarkets': ['dk', 'se']}


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


class WeekdayVoucherTests(unittest.TestCase):
    def test_parses_weekday_voucher_times(self):
        self.assertEqual(voucher_time('26 November 2026 00:01 AM GMT+0100'), utc(2026, 11, 25, 23, 1))
        self.assertEqual(voucher_time('26 November 2026 12:01 AM GMT+0100'), utc(2026, 11, 25, 23, 1))
        self.assertEqual(voucher_time('3 August 2026 11:59 PM GMT+0100'), utc(2026, 8, 3, 22, 59))
        for text in (None, '', '31 Smarch 2026 00:01 AM GMT+0100', '26 November 2026 13:01 PM GMT+0100'):
            self.assertIsNone(voucher_time(text))

    def test_voucher_counts_only_inside_its_window_and_market(self):
        self.assertTrue(voucher_active(BLACK_FRIDAY, utc(2026, 11, 28)))
        self.assertFalse(voucher_active(BLACK_FRIDAY, utc(2026, 11, 30)))  # API still sends it after stop
        self.assertFalse(voucher_active(BLACK_FRIDAY, utc(2026, 11, 20)))
        self.assertFalse(voucher_active({**BLACK_FRIDAY, 'voucherEligibleMarkets': ['se']}, utc(2026, 11, 28)))
        self.assertFalse(voucher_active({**BLACK_FRIDAY, 'voucherPercentage': None}, utc(2026, 11, 28)))
        # Unreadable dates never let an unverified voucher price through.
        self.assertTrue(voucher_active({**BLACK_FRIDAY, 'voucherStop': 'soon'}, utc(2026, 12, 30)))


class WeekdaySlugTests(unittest.TestCase):
    def test_underscore_slugs_are_accepted_and_unsafe_ones_rejected(self):
        base = 'https://www.weekday.com/en-dk/p/men/basics/hoodies/'
        self.assertEqual(slug_from_url(base + 'simon-scuba-zip-hoodie-dark_-brown'),
                         'simon-scuba-zip-hoodie-dark_-brown')
        for slug in ('Simon-hoodie', 'hoodie%2Fother', 'hoodie.json', 'hoodie+brown'):
            with self.subTest(slug=slug), self.assertRaises(ObservationError):
                slug_from_url(base + slug)


class WeekdayKeptPriceTests(unittest.TestCase):
    def setUp(self):
        fixture = json.loads((Path(__file__).parent / 'fixtures/weekday_api.json').read_text())
        self.product = fixture['detail']['data']['product']
        self.product.update(categoryUri='men/trousers/chino',
                            url='/en-dk/p/men/trousers/chino/' + self.product['uri'])
        self.inventory = fixture['inventory']
        self.row, _ = catalog_row(self.product, self.inventory, canonical_url(self.product),
                                  '2026-10-07T10:00:00+00:00')
        self.row.update(id=42, inventory_complete=True, current_price=999)
        self.db = Mock()
        self.client = Mock(diagnostics=[], detail_observed_at=None)
        self.client.fetch_detail.return_value = self.product
        self.client.fetch_inventory.return_value = self.inventory

    def run_refresh(self):
        with patch.object(daily, 'list_rows', return_value=[self.row]), \
             patch.object(daily, 'Client', return_value=self.client):
            return daily.refresh_store(self.db, Namespace(offset=0, limit=None, dry_run=False, no_history=False))

    def test_active_voucher_keeps_price_but_saves_stock(self):
        self.product['voucher'] = {**BLACK_FRIDAY, 'voucherStop': '1 January 2099 00:01 AM GMT+0100'}
        stats = self.run_refresh()
        self.assertEqual((stats.failed, stats.updated, stats.history_observations), (0, 1, 1))
        _, row_id, payload = self.db.patch_row.call_args.args
        self.assertEqual(row_id, 42)
        self.assertNotIn('current_price', payload)
        self.assertEqual(payload['aarhus_total_stock'], 18)
        self.assertEqual(payload['inventory_checked_at'], payload['updated_at'])
        self.assertEqual(self.db.queue_history_observation.call_args.args[0]['current_price'], 999)

    def test_other_errors_still_fail_the_row(self):
        self.product['voucher'] = {**BLACK_FRIDAY, 'voucherStop': '1 January 2099 00:01 AM GMT+0100'}
        self.client.fetch_inventory.return_value = 'not a list'
        stats = self.run_refresh()
        self.assertEqual(stats.failed, 1)
        self.db.patch_row.assert_not_called()


class RetryCapTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'state.json'
        self.state = {'stores': ['cejf'], 'next_store': 0, 'journal': None, 'cycle_id': 'c',
                      'started_at': runner.now(), 'batches': [], 'active_batch': None,
                      'totals': dict.fromkeys(runner.COUNTERS, 0), 'retry_seconds': 3600,
                      'jobs': {'cejf': [{'id': 'j', 'rows': [{'id': 1, 'canonical_url': 'https://x/1'}],
                                         'retry_at': 0}]}}

    def run_until_idle(self, adapter):
        with patch.dict(refresh.STORE_REFRESHERS, cejf=adapter), patch.object(runner, 'put_run') as put:
            for _ in range(10):
                for job in self.state['jobs']['cejf']:
                    job['retry_at'] = 0  # skip the hour between retries
                runner.run_cycle(Mock(), self.path, self.state, refresh.parse_args([]), 1)
            return put

    def test_row_is_given_up_after_three_failed_attempts_and_cycle_finishes(self):
        adapter = Mock(return_value=refresh.RefreshStats(failed=1))
        put = self.run_until_idle(adapter)
        self.assertEqual(adapter.call_count, runner.MAX_ROW_ATTEMPTS)
        self.assertEqual(self.state['jobs']['cejf'], [])
        self.assertEqual(self.state['given_up'], ['cejf:1'])
        self.assertEqual(self.state['totals']['failed_products'], runner.MAX_ROW_ATTEMPTS)
        self.assertIsNotNone(put.call_args.args[1]['finished_at'])
        self.assertEqual(put.call_args.args[1]['status'], 'partial')

    def test_adapter_failures_do_not_use_up_row_attempts(self):
        adapter = Mock(side_effect=RuntimeError('source down'))
        self.run_until_idle(adapter)
        self.assertEqual(adapter.call_count, 10)
        self.assertEqual(len(self.state['jobs']['cejf']), 1)
        self.assertNotIn('cejf:1', self.state.get('row_attempts', {}))

    def test_rollover_starts_given_up_rows_afresh(self):
        self.run_until_idle(Mock(return_value=refresh.RefreshStats(failed=1)))
        self.state.update(version=3, url='https://example.com', history_table='h', runs_table='r',
                          batch_pages=20, source_transport='system-curl')
        database = Mock()
        database.list_rows.return_value = [{'id': 1, 'canonical_url': 'https://x/1'}]
        with patch.object(runner, 'put_run'):
            runner.rollover(database, self.path, self.state)
        self.assertEqual([r['id'] for j in self.state['jobs']['cejf'] for r in j['rows']], [1])
        self.assertNotIn('row_attempts', self.state)
        self.assertNotIn('given_up', self.state)


class StoySizeLabelTests(unittest.TestCase):
    def test_drawer_short_labels_map_to_shopify_labels(self):
        drawer = {'S': {'available': True}, 'M': {'available': False}}
        self.assertEqual(StoyScraper._match_drawer_sizes(drawer, ['46/S', '48/M']),
                         {'46/S': {'available': True}, '48/M': {'available': False}})
        self.assertEqual(set(StoyScraper._match_drawer_sizes(drawer, ['S/S - REGULAR', 'M/M - REGULAR'])),
                         {'S/S - REGULAR', 'M/M - REGULAR'})

    def test_ambiguous_or_incomplete_labels_are_left_for_the_completeness_check(self):
        drawer = {'S': {}, 'M': {}}
        for expected in (['46/S', '48/M', '50/L'], ['S/M', 'M/L'], ['41', '42'], ['46/S', '46/S - SLIM']):
            self.assertEqual(StoyScraper._match_drawer_sizes(drawer, expected), drawer)


class SkagenNeverStockedTests(unittest.TestCase):
    STORES = [{'available': 2, 'location': {'name': 'Aarhus Butik - Skagen Clothing'}},
              {'available': 0, 'location': {'name': 'Skagen Clothing Copenhagen', 'zip': '1157'}}]

    def page(self, payload):
        return f"<div data-variant-inventories='{json.dumps(payload)}'></div>"

    def entry(self, variant_id):
        return {'inventory': {'variant_id': f'gid://shopify/ProductVariant/{variant_id}',
                              'inventoryLevels': self.STORES}}

    def test_null_entries_in_sold_out_positions_are_zero_stock(self):
        variants = [{'id': 1, 'title': 'XXS', 'available': False}, {'id': 2, 'title': 'S', 'available': True}]
        inventory, by_variant, raw = SkagenClothingScraper._inventory_from_page(
            self.page([{'inventory': None}, self.entry(2)]), variants)
        aarhus = inventory['stores']['skagen-aarhus']
        self.assertEqual(aarhus['sizes']['XXS'], {'available': False, 'stock': 0})
        self.assertEqual((aarhus['total_stock'], aarhus['sizes']['S']['stock']), (2, 2))
        self.assertTrue(raw[0]['never_stocked'])

    def test_null_entries_that_cannot_be_placed_are_rejected(self):
        sold_out = [{'id': 1, 'title': 'XXS', 'available': False}, {'id': 2, 'title': 'S', 'available': True}]
        cases = [
            ([{'inventory': None}, self.entry(2)], [{**sold_out[0], 'available': True}, sold_out[1]]),
            ([self.entry(2), {'inventory': None}], sold_out),  # positions do not line up
            ([{'inventory': None}], sold_out),  # list shorter than the variants
        ]
        for payload, variants in cases:
            with self.subTest(payload=payload), self.assertRaises(SourcePayloadError):
                SkagenClothingScraper._inventory_from_page(self.page(payload), variants)


if __name__ == '__main__':
    unittest.main()


class WeekdayMovedUrlTests(unittest.TestCase):
    OLD = 'https://www.weekday.com/en-dk/p/men/hoodies/oversized/simon-scuba-zip-hoodie-grey-melange-002/'
    NEW = 'https://www.weekday.com/en-dk/p/men/basics/hoodies/simon-scuba-zip-hoodie-dark_-brown/'

    def setUp(self):
        self.row = {'id': 7, 'source_parent_id': '1222604', 'source_color_id': '1222604002',
                    'canonical_url': self.OLD}

    def test_manifest_drops_a_saved_url_whose_sku_moved(self):
        from scripts.run_special_catalog_batch import moved_weekday_urls
        products = [{'sku': '1222604002', 'url': '/en-dk/p/men/basics/hoodies/simon-scuba-zip-hoodie-dark_-brown'}]
        unchanged = {**self.row, 'id': 8, 'source_color_id': '9', 'canonical_url': 'https://x/other/'}
        self.assertEqual(moved_weekday_urls(products, [self.row, unchanged], canonical_url), {self.OLD})
        self.assertEqual(moved_weekday_urls([{'sku': '1222604002', 'url': self.OLD}], [self.row], canonical_url), set())

    def test_prepare_moves_a_known_colour_even_when_not_importable(self):
        from scripts import run_special_catalog_batch as batch
        from scripts import special_store_batches as special
        client = Mock()
        client.fetch_detail.return_value = {'sku': '1222604002', 'productSku': '1222604', 'categoryNames': []}
        with patch.object(special, 'run', return_value=refresh.RefreshStats()), \
             patch('scrapers.full_import.weekday.Client', return_value=client):
            plan = batch.prepare('weekday', [self.NEW], [self.row])
        self.assertEqual(plan['moves'], [{'id': 7, 'previous_url': self.OLD, 'canonical_url': self.NEW}])
        self.assertEqual((plan['new_rows'], plan['failed']), ([], 0))

    def test_apply_moves_only_a_row_still_at_its_old_url(self):
        from scripts import run_special_catalog_batch as batch
        from scripts import special_store_batches as special
        database = Mock(timeout_seconds=5)
        database._table_url.return_value = 'https://db/weekday_products'
        database.session.patch.return_value.json.return_value = [{'id': 7}]
        plan = {'patches': [], 'history': [], 'new_rows': [],
                'moves': [{'id': 7, 'previous_url': self.OLD, 'canonical_url': self.NEW}]}
        with patch.object(special, 'read_rows', return_value=[]):
            batch.apply(database, 'weekday', plan)
        kwargs = database.session.patch.call_args.kwargs
        self.assertEqual(kwargs['params']['canonical_url'], 'eq.' + self.OLD)
        self.assertEqual(kwargs['json'], {'canonical_url': self.NEW})
