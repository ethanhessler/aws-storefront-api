import unittest
from decimal import Decimal
from unittest.mock import patch

import boto3
from botocore.config import Config
from botocore.exceptions import (
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)
from moto import mock_aws

import products_db
from test_product_schema import VALID_PRODUCTS


def _stored(product, product_id):
    """A valid product as DynamoDB stores it: with an id, numbers as Decimal."""
    return {**product, 'id': product_id, 'price': Decimal(str(product['price']))}


class TestProductsDb(unittest.TestCase):
    """products_db functions against an in-memory DynamoDB table (moto)."""

    def setUp(self):
        """Create a fresh mocked Products table for each test."""
        mock = mock_aws()
        mock.start()
        self.addCleanup(mock.stop)

        dynamodb = boto3.resource('dynamodb', region_name='us-east-1')
        self.table = dynamodb.create_table(
            TableName='Products',
            KeySchema=[{'AttributeName': 'id', 'KeyType': 'HASH'}],
            AttributeDefinitions=[
                {'AttributeName': 'id', 'AttributeType': 'S'},
                {'AttributeName': 'category', 'AttributeType': 'S'},
            ],
            # Same index as ProductApiStack; used by get_products_by_category
            GlobalSecondaryIndexes=[{
                'IndexName': 'category-index',
                'KeySchema': [{'AttributeName': 'category', 'KeyType': 'HASH'}],
                'Projection': {'ProjectionType': 'ALL'},
            }],
            BillingMode='PAY_PER_REQUEST',
        )

        # products_db creates its table object when imported, before moto
        # starts, so that object would talk to real AWS. Point it at the mock.
        original_table = products_db.table
        products_db.table = self.table
        self.addCleanup(setattr, products_db, 'table', original_table)

        # Seed the table with the shared valid products
        self.seeded = [_stored(p, f'prod_{i:03d}')
                       for i, p in enumerate(VALID_PRODUCTS, start=1)]
        for item in self.seeded:
            self.table.put_item(Item=item)

        self.update_fields = {
            'title': 'Updated Title',
            'category': 'Accessories',
            'description': 'Updated description',
            'price': Decimal('5.00'),
        }

    def _get_stored(self, product_id):
        """Read straight from the table, bypassing products_db."""
        return self.table.get_item(Key={'id': product_id}).get('Item')

    # ---- get_product --------------------------------------------------------

    def test_get_product_returns_item(self):
        product = products_db.get_product(self.seeded[0]['id'])

        self.assertEqual(product, self.seeded[0])

    def test_get_product_missing_returns_none(self):
        self.assertIsNone(products_db.get_product('nonexistent'))

    def test_get_product_returns_decimal_numbers(self):
        """DynamoDB gives numbers back as Decimal (which handlers must serialize)."""
        product = products_db.get_product(self.seeded[0]['id'])

        self.assertIsInstance(product['price'], Decimal)

    # ---- get_all_products ---------------------------------------------------

    def test_get_all_products_returns_every_item(self):
        products = products_db.get_all_products()

        # Scan order isn't guaranteed, so compare ids as sets
        self.assertEqual({p['id'] for p in products},
                         {p['id'] for p in self.seeded})

    def test_get_all_products_empty_table(self):
        for item in self.seeded:
            self.table.delete_item(Key={'id': item['id']})

        self.assertEqual(products_db.get_all_products(), [])

    # ---- get_products_by_category -------------------------------------------

    def test_get_products_by_category_filters(self):
        for item in self.seeded:
            with self.subTest(category=item['category']):
                products = products_db.get_products_by_category(item['category'])

                self.assertEqual([p['id'] for p in products], [item['id']])

    def test_get_products_by_category_returns_all_matches(self):
        extra = {**self.seeded[0], 'id': 'prod_extra'}
        self.table.put_item(Item=extra)

        products = products_db.get_products_by_category(extra['category'])

        self.assertEqual({p['id'] for p in products},
                         {self.seeded[0]['id'], 'prod_extra'})

    def test_get_products_by_category_no_matches(self):
        self.assertEqual(products_db.get_products_by_category('Accessories'), [])

    def test_get_products_by_category_is_case_sensitive(self):
        lowercase = self.seeded[0]['category'].lower()

        self.assertEqual(products_db.get_products_by_category(lowercase), [])

    # ---- insert_product -----------------------------------------------------

    def test_insert_product_stores_item(self):
        new_item = _stored(VALID_PRODUCTS[0], 'prod_new')

        products_db.insert_product(new_item, 'arn:test')

        stored = self._get_stored('prod_new')
        self.assertEqual(stored['title'], VALID_PRODUCTS[0]['title'])
        self.assertEqual(stored['price'], new_item['price'])

    def test_insert_product_adds_audit_fields(self):
        new_item = _stored(VALID_PRODUCTS[0], 'prod_new')

        returned = products_db.insert_product(new_item, 'arn:test')

        stored = self._get_stored('prod_new')
        for item in (returned, stored):
            self.assertEqual(item['created_by'], 'arn:test')
            self.assertEqual(item['updated_by'], 'arn:test')
            self.assertEqual(item['created_at'], item['updated_at'])

    def test_insert_product_duplicate_id_raises(self):
        duplicate = {**self.seeded[0], 'title': 'Overwrite attempt'}

        with self.assertRaises(ValueError) as ctx:
            products_db.insert_product(duplicate, 'arn:test')

        self.assertIn(self.seeded[0]['id'], str(ctx.exception))
        # The original item is not overwritten
        self.assertEqual(self._get_stored(self.seeded[0]['id']), self.seeded[0])

    def test_insert_product_rejects_float(self):
        """boto3 refuses Python floats, so callers must convert to Decimal."""
        new_item = {**VALID_PRODUCTS[0], 'id': 'prod_float'}  # price is a float

        with self.assertRaises(TypeError):
            products_db.insert_product(new_item, 'arn:test')

        self.assertIsNone(self._get_stored('prod_float'))

    # ---- update_product -----------------------------------------------------

    def test_update_product_changes_fields(self):
        target = self.seeded[0]

        returned = products_db.update_product(target['id'], self.update_fields, 'arn:editor')

        stored = self._get_stored(target['id'])
        for item in (returned, stored):
            for field, value in self.update_fields.items():
                self.assertEqual(item[field], value)
            self.assertEqual(item['updated_by'], 'arn:editor')
            self.assertIn('updated_at', item)

    def test_update_product_keeps_other_attributes(self):
        target = self.seeded[0]
        self.table.put_item(Item={**target, 'inventory_count': 50, 'created_by': 'arn:creator'})

        products_db.update_product(target['id'], self.update_fields, 'arn:editor')

        stored = self._get_stored(target['id'])
        self.assertEqual(stored['inventory_count'], 50)
        self.assertEqual(stored['created_by'], 'arn:creator')

    def test_update_product_moves_item_between_categories(self):
        """After a category change the index returns the item under the new one."""
        target = self.seeded[0]

        products_db.update_product(target['id'], self.update_fields, 'arn:editor')

        self.assertEqual(products_db.get_products_by_category(target['category']), [])
        self.assertEqual(
            [p['id'] for p in products_db.get_products_by_category('Accessories')],
            [target['id']])

    def test_update_product_leaves_other_items_alone(self):
        products_db.update_product(self.seeded[0]['id'], self.update_fields, 'arn:editor')

        self.assertEqual(self._get_stored(self.seeded[1]['id']), self.seeded[1])

    def test_update_product_missing_raises_and_creates_nothing(self):
        with self.assertRaises(ValueError) as ctx:
            products_db.update_product('nonexistent', self.update_fields, 'arn:editor')

        self.assertIn('nonexistent', str(ctx.exception))
        self.assertIsNone(self._get_stored('nonexistent'))

    # ---- DynamoDB errors ----------------------------------------------------

    def test_other_client_errors_propagate(self):
        """Errors other than the conditional check are re-raised unchanged."""
        from botocore.exceptions import ClientError
        self.table.delete()

        for name, call in [
            ('get_product', lambda: products_db.get_product('prod_001')),
            ('get_all_products', products_db.get_all_products),
            ('insert_product', lambda: products_db.insert_product(
                _stored(VALID_PRODUCTS[0], 'prod_new'), 'arn:test')),
            ('update_product', lambda: products_db.update_product(
                'prod_001', self.update_fields, 'arn:editor')),
        ]:
            with self.subTest(function=name):
                with self.assertRaises(ClientError) as ctx:
                    call()
                self.assertEqual(ctx.exception.response['Error']['Code'],
                                 'ResourceNotFoundException')

    # ---- Connection errors --------------------------------------------------

    def _point_at_unreachable_dynamodb(self):
        """Swap products_db.table for one whose endpoint refuses connections.

        Port 1 on localhost has nothing listening, and moto only intercepts
        AWS URLs, so this produces a real EndpointConnectionError immediately.
        Retries are disabled so the test doesn't wait through backoff.
        """
        unreachable = boto3.resource(
            'dynamodb',
            region_name='us-east-1',
            endpoint_url='http://127.0.0.1:1',
            config=Config(connect_timeout=1, read_timeout=1,
                          retries={'total_max_attempts': 1}),
        )
        products_db.table = unreachable.Table('Products')

    def _all_calls(self):
        """One call to each products_db function, with valid arguments."""
        return [
            ('get_product', lambda: products_db.get_product('prod_001')),
            ('get_all_products', products_db.get_all_products),
            ('get_products_by_category',
             lambda: products_db.get_products_by_category('Electronics')),
            ('insert_product', lambda: products_db.insert_product(
                _stored(VALID_PRODUCTS[0], 'prod_new'), 'arn:test')),
            ('update_product', lambda: products_db.update_product(
                'prod_001', self.update_fields, 'arn:editor')),
        ]

    def test_connection_refused_propagates(self):
        """If DynamoDB can't be reached, every function raises
        EndpointConnectionError rather than returning empty or None."""
        self._point_at_unreachable_dynamodb()

        for name, call in self._all_calls():
            with self.subTest(function=name):
                with self.assertRaises(EndpointConnectionError):
                    call()

    def test_connection_error_is_not_reported_as_duplicate_or_missing(self):
        """insert/update turn ValueError into 409/404 in the handlers, so a
        connection failure must not come out as a ValueError."""
        self._point_at_unreachable_dynamodb()

        for name, call in self._all_calls():
            if name not in ('insert_product', 'update_product'):
                continue
            with self.subTest(function=name):
                with self.assertRaises(Exception) as ctx:
                    call()
                self.assertNotIsInstance(ctx.exception, ValueError)

    def test_get_product_connection_error_is_not_none(self):
        """A connection failure must not look like 'product not found'."""
        self._point_at_unreachable_dynamodb()

        with self.assertRaises(EndpointConnectionError):
            products_db.get_product(self.seeded[0]['id'])

    def test_timeouts_propagate(self):
        """Connect and read timeouts are re-raised, not swallowed."""
        timeouts = [
            ConnectTimeoutError(endpoint_url='https://dynamodb.us-east-1.amazonaws.com'),
            ReadTimeoutError(endpoint_url='https://dynamodb.us-east-1.amazonaws.com'),
        ]
        for error in timeouts:
            for name, call in self._all_calls():
                with self.subTest(error=type(error).__name__, function=name):
                    with patch.object(self.table.meta.client, '_make_api_call',
                                      side_effect=error):
                        with self.assertRaises(type(error)):
                            call()

    def test_failed_write_leaves_table_unchanged(self):
        """A connection error during insert/update changes nothing in the table."""
        error = EndpointConnectionError(
            endpoint_url='https://dynamodb.us-east-1.amazonaws.com')

        with patch.object(self.table.meta.client, '_make_api_call',
                          side_effect=error):
            with self.assertRaises(EndpointConnectionError):
                products_db.insert_product(
                    _stored(VALID_PRODUCTS[0], 'prod_new'), 'arn:test')
            with self.assertRaises(EndpointConnectionError):
                products_db.update_product(
                    self.seeded[0]['id'], self.update_fields, 'arn:editor')

        self.assertIsNone(self._get_stored('prod_new'))
        self.assertEqual(self._get_stored(self.seeded[0]['id']), self.seeded[0])

    def test_works_again_after_connection_recovers(self):
        """Nothing is cached from a failure: once DynamoDB is reachable again,
        calls succeed."""
        mocked_table = products_db.table
        self._point_at_unreachable_dynamodb()
        with self.assertRaises(EndpointConnectionError):
            products_db.get_product(self.seeded[0]['id'])

        products_db.table = mocked_table

        self.assertEqual(products_db.get_product(self.seeded[0]['id']),
                         self.seeded[0])


if __name__ == '__main__':
    unittest.main()
