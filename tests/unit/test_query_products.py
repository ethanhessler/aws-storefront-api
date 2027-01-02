import unittest
import json
from decimal import Decimal
from unittest.mock import patch

from botocore.exceptions import ClientError

from test_product_schema import VALID_PRODUCTS

# query_products.py imports these names directly from products_db, so patch
# them where the handler looks them up.
PATCH_ALL = 'query_products.get_all_products'
PATCH_BY_CATEGORY = 'query_products.get_products_by_category'


class TestQueryProducts(unittest.TestCase):
    def setUp(self):
        """Set up test fixtures before each test method."""
        # Stored products as DynamoDB returns them: each valid product gets an
        # id, and numbers come back as Decimal.
        self.products = [
            {**product, 'id': f'prod_{i}', 'price': Decimal(str(product['price']))}
            for i, product in enumerate(VALID_PRODUCTS, start=1)
        ]

        self.base_event = {
            'httpMethod': 'GET',
            'pathParameters': None,
            'queryStringParameters': None,
        }

    def _event_with_query(self, params):
        return {**self.base_event, 'queryStringParameters': params}

    # ---- All products -------------------------------------------------------

    @patch(PATCH_BY_CATEGORY)
    @patch(PATCH_ALL)
    def test_query_all_products_when_no_query_string(self, mock_all, mock_by_cat):
        """queryStringParameters=None (API Gateway's default) lists everything."""
        mock_all.return_value = self.products

        from query_products import handler
        response = handler(self.base_event, None)

        self.assertEqual(response['statusCode'], 200)
        body = json.loads(response['body'])
        self.assertEqual([p['id'] for p in body], [p['id'] for p in self.products])
        mock_all.assert_called_once_with()
        mock_by_cat.assert_not_called()

    @patch(PATCH_BY_CATEGORY)
    @patch(PATCH_ALL)
    def test_query_all_products_when_query_key_absent(self, mock_all, mock_by_cat):
        """An event with no queryStringParameters key at all lists everything."""
        mock_all.return_value = self.products

        from query_products import handler
        response = handler({'httpMethod': 'GET'}, None)

        self.assertEqual(response['statusCode'], 200)
        mock_all.assert_called_once()
        mock_by_cat.assert_not_called()

    @patch(PATCH_BY_CATEGORY)
    @patch(PATCH_ALL)
    def test_query_ignores_unrelated_query_params(self, mock_all, mock_by_cat):
        """Query params other than category don't trigger filtering."""
        mock_all.return_value = self.products

        from query_products import handler
        handler(self._event_with_query({'sort': 'price'}), None)

        mock_all.assert_called_once()
        mock_by_cat.assert_not_called()

    @patch(PATCH_BY_CATEGORY)
    @patch(PATCH_ALL)
    def test_query_empty_category_lists_all(self, mock_all, mock_by_cat):
        """?category= (empty string) is treated as no filter."""
        mock_all.return_value = self.products

        from query_products import handler
        handler(self._event_with_query({'category': ''}), None)

        mock_all.assert_called_once()
        mock_by_cat.assert_not_called()

    # ---- By category --------------------------------------------------------

    @patch(PATCH_BY_CATEGORY)
    @patch(PATCH_ALL)
    def test_query_by_category(self, mock_all, mock_by_cat):
        """?category=Audio queries the GSI with that category."""
        mock_by_cat.return_value = [self.products[0]]

        from query_products import handler
        category = self.products[0]['category']
        response = handler(self._event_with_query({'category': category}), None)

        self.assertEqual(response['statusCode'], 200)
        body = json.loads(response['body'])
        self.assertEqual([p['id'] for p in body], [self.products[0]['id']])
        mock_by_cat.assert_called_once_with(category)
        mock_all.assert_not_called()

    @patch(PATCH_BY_CATEGORY)
    @patch(PATCH_ALL)
    def test_query_category_passed_through_unchanged(self, mock_all, mock_by_cat):
        """The category value is not normalised (DynamoDB keys are case-sensitive)."""
        mock_by_cat.return_value = [self.products[0]]

        from query_products import handler
        lowercase = self.products[0]['category'].lower()
        handler(self._event_with_query({'category': lowercase}), None)

        mock_by_cat.assert_called_once_with(lowercase)

    # ---- Response format ----------------------------------------------------

    @patch(PATCH_ALL)
    def test_query_decimal_prices_are_serializable(self, mock_all):
        """DynamoDB Decimals serialize (as strings, via default=str)."""
        mock_all.return_value = self.products

        from query_products import handler
        response = handler(self.base_event, None)

        body = json.loads(response['body'])
        self.assertEqual(body[0]['price'], str(self.products[0]['price']))

    @patch(PATCH_ALL)
    def test_query_includes_cors_headers(self, mock_all):
        mock_all.return_value = self.products

        from query_products import handler
        response = handler(self.base_event, None)

        self.assertEqual(response['headers']['Content-Type'], 'application/json')
        self.assertEqual(response['headers']['Access-Control-Allow-Origin'], '*')

    # ---- Errors -------------------------------------------------------------

    @patch(PATCH_ALL)
    def test_query_all_database_error_returns_500(self, mock_all):
        """A DynamoDB error during scan returns 500."""
        mock_all.side_effect = ClientError(
            {'Error': {'Code': 'ResourceNotFoundException',
                       'Message': 'Requested resource not found'}},
            'Scan',
        )

        from query_products import handler
        response = handler(self.base_event, None)

        self.assertEqual(response['statusCode'], 500)
        self.assertIn('Internal server error', json.loads(response['body']))

    @patch(PATCH_BY_CATEGORY)
    def test_query_by_category_database_error_returns_500(self, mock_by_cat):
        """A DynamoDB error during the GSI query returns 500."""
        mock_by_cat.side_effect = ClientError(
            {'Error': {'Code': 'ValidationException',
                       'Message': 'The table does not have the specified index'}},
            'Query',
        )

        from query_products import handler
        response = handler(
            self._event_with_query({'category': self.products[0]['category']}), None)

        self.assertEqual(response['statusCode'], 500)

    @patch(PATCH_ALL)
    def test_query_unexpected_exception_returns_500(self, mock_all):
        mock_all.side_effect = RuntimeError('boom')

        from query_products import handler
        response = handler(self.base_event, None)

        self.assertEqual(response['statusCode'], 500)
        self.assertEqual(json.loads(response['body']), 'Internal server error - boom')

    # ---- Known bugs ---------------------------------------------------------

    @unittest.expectedFailure
    @patch(PATCH_ALL)
    def test_query_no_products_returns_empty_json_array(self, mock_all):
        """An empty table should return the JSON body '[]'.

        Currently the body is '' because response_utils uses
        `json.dumps(body) if body else ""`, and [] is falsy. Clients calling
        JSON.parse('') will throw.
        """
        mock_all.return_value = []

        from query_products import handler
        response = handler(self.base_event, None)

        self.assertEqual(response['statusCode'], 200)
        self.assertEqual(json.loads(response['body']), [])

    @unittest.expectedFailure
    @patch(PATCH_BY_CATEGORY)
    def test_query_unknown_category_returns_empty_json_array(self, mock_by_cat):
        """A category with no products should also return '[]' (same bug)."""
        mock_by_cat.return_value = []

        from query_products import handler
        response = handler(self._event_with_query({'category': 'Home'}), None)

        self.assertEqual(json.loads(response['body']), [])


if __name__ == '__main__':
    unittest.main()
