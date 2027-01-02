import unittest
import json
from decimal import Decimal
from unittest.mock import patch, MagicMock

from botocore.exceptions import ClientError

from test_product_schema import VALID_PRODUCTS

class TestGetProduct(unittest.TestCase):
    def setUp(self):
        """Set up test fixtures before each test method."""
        # A stored product: a valid product plus the id DynamoDB holds it under
        self.sample_product = {'id': 'prod_123', **VALID_PRODUCTS[0]}

        self.valid_event = {
            'httpMethod': 'GET',
            'pathParameters': {'id': 'prod_123'},
            'queryStringParameters': None,
            'body': None
        }

    @patch('products_db.get_product')
    def test_get_product_success(self, mock_get_product):
        """Test successful product retrieval."""
        # Arrange
        mock_get_product.return_value = self.sample_product
        
        # Act
        from get_product import handler
        response = handler(self.valid_event, None)
        
        # Assert
        self.assertEqual(response['statusCode'], 200)
        
        body = json.loads(response['body'])
        self.assertEqual(body['id'], 'prod_123')
        self.assertEqual(body['title'], self.sample_product['title'])
        
        # Verify database was called correctly
        mock_get_product.assert_called_once_with('prod_123')

    @patch('products_db.get_product')
    def test_get_product_success_includes_cors_headers(self, mock_get_product):
        """Successful responses carry JSON content type and CORS headers."""
        mock_get_product.return_value = self.sample_product

        from get_product import handler
        response = handler(self.valid_event, None)

        headers = response['headers']
        self.assertEqual(headers['Content-Type'], 'application/json')
        self.assertEqual(headers['Access-Control-Allow-Origin'], '*')

    @patch('products_db.get_product')
    def test_get_product_decimal_price_is_serializable(self, mock_get_product):
        """DynamoDB returns numbers as Decimal; the response must still serialize."""
        mock_get_product.return_value = {
            **self.sample_product,
            'price': Decimal(str(self.sample_product['price'])),
        }

        from get_product import handler
        response = handler(self.valid_event, None)

        self.assertEqual(response['statusCode'], 200)
        body = json.loads(response['body'])
        # response_utils uses json.dumps(default=str), so Decimals become strings
        self.assertEqual(body['price'], str(self.sample_product['price']))

    @patch('products_db.get_product')
    def test_get_product_not_found(self, mock_get_product):
        """A missing product returns 404."""
        mock_get_product.return_value = None

        from get_product import handler
        response = handler(self.valid_event, None)

        self.assertEqual(response['statusCode'], 404)
        self.assertEqual(json.loads(response['body']), 'Product not found')
        mock_get_product.assert_called_once_with('prod_123')

    @patch('products_db.get_product')
    def test_get_product_empty_item_treated_as_not_found(self, mock_get_product):
        """An empty dict from the DB layer is treated the same as no item."""
        mock_get_product.return_value = {}

        from get_product import handler
        response = handler(self.valid_event, None)

        self.assertEqual(response['statusCode'], 404)

    @patch('products_db.get_product')
    def test_get_product_missing_path_parameters(self, mock_get_product):
        """API Gateway sends pathParameters=None when there are none: 400."""
        event = {**self.valid_event, 'pathParameters': None}

        from get_product import handler
        response = handler(event, None)

        self.assertEqual(response['statusCode'], 400)
        self.assertEqual(json.loads(response['body']), 'Product id is required')
        mock_get_product.assert_not_called()

    @patch('products_db.get_product')
    def test_get_product_path_parameters_key_absent(self, mock_get_product):
        """An event with no pathParameters key at all returns 400."""
        event = {'httpMethod': 'GET'}

        from get_product import handler
        response = handler(event, None)

        self.assertEqual(response['statusCode'], 400)
        mock_get_product.assert_not_called()

    @patch('products_db.get_product')
    def test_get_product_path_parameters_without_id(self, mock_get_product):
        """pathParameters present but without 'id' returns 400."""
        event = {**self.valid_event, 'pathParameters': {'other': 'value'}}

        from get_product import handler
        response = handler(event, None)

        self.assertEqual(response['statusCode'], 400)
        mock_get_product.assert_not_called()

    @patch('products_db.get_product')
    def test_get_product_empty_id(self, mock_get_product):
        """An empty-string id is rejected with 400 without hitting the DB."""
        event = {**self.valid_event, 'pathParameters': {'id': ''}}

        from get_product import handler
        response = handler(event, None)

        self.assertEqual(response['statusCode'], 400)
        mock_get_product.assert_not_called()

    @patch('products_db.get_product')
    def test_get_product_database_error_returns_500(self, mock_get_product):
        """A DynamoDB ClientError is caught and returned as 500."""
        mock_get_product.side_effect = ClientError(
            {'Error': {'Code': 'ProvisionedThroughputExceededException',
                       'Message': 'Rate exceeded'}},
            'GetItem',
        )

        from get_product import handler
        response = handler(self.valid_event, None)

        self.assertEqual(response['statusCode'], 500)
        self.assertIn('Internal server error', json.loads(response['body']))

    @patch('products_db.get_product')
    def test_get_product_unexpected_exception_returns_500(self, mock_get_product):
        """Any other exception is also caught and returned as 500."""
        mock_get_product.side_effect = RuntimeError('boom')

        from get_product import handler
        response = handler(self.valid_event, None)

        self.assertEqual(response['statusCode'], 500)
        self.assertEqual(json.loads(response['body']),
                         'Internal server error - boom')
