import unittest
import json
import uuid
from unittest.mock import patch

from botocore.exceptions import ClientError

from test_product_schema import VALID_PRODUCTS


def _echo_item(item, user_arn):
    """Stand-in for products_db.insert_product: return what the handler sends."""
    return item


class TestInsertProduct(unittest.TestCase):
    def setUp(self):
        """Set up test fixtures before each test method."""
        self.new_product_data = {**VALID_PRODUCTS[0]}

        self.valid_event = {
            'httpMethod': 'POST',
            'body': json.dumps(self.new_product_data),
            'requestContext': {
                'identity': {'userArn': 'arn:aws:iam::123456789012:user/tester'}
            }
        }

    # ---- Success path -------------------------------------------------------

    @patch('products_db.insert_product')
    def test_insert_product_success(self, mock_insert_product):
        """Test successful product creation."""
        # Arrange
        mock_insert_product.side_effect = _echo_item

        # Act
        from insert_product import handler
        response = handler(self.valid_event, None)

        # Assert
        self.assertEqual(response['statusCode'], 201)

        body = json.loads(response['body'])
        self.assertEqual(body['title'], self.new_product_data['title'])
        self.assertEqual(body['category'], self.new_product_data['category'])
        self.assertIn('id', body)
        mock_insert_product.assert_called_once()

    @patch('products_db.insert_product')
    def test_insert_product_generates_uuid_id(self, mock_insert_product):
        """The handler assigns a valid UUID and returns the same id it stored."""
        mock_insert_product.side_effect = _echo_item

        from insert_product import handler
        response = handler(self.valid_event, None)

        stored_item = mock_insert_product.call_args.args[0]
        uuid.UUID(stored_item['id'])  # raises if not a valid UUID
        self.assertEqual(json.loads(response['body'])['id'], stored_item['id'])

    @patch('products_db.insert_product')
    def test_insert_product_ids_are_unique(self, mock_insert_product):
        """Two inserts of the same payload get different ids."""
        mock_insert_product.side_effect = _echo_item

        from insert_product import handler
        first = json.loads(handler(self.valid_event, None)['body'])['id']
        second = json.loads(handler(self.valid_event, None)['body'])['id']

        self.assertNotEqual(first, second)

    @patch('products_db.insert_product')
    def test_insert_product_passes_user_arn(self, mock_insert_product):
        """The caller's ARN from the request context is passed to the DB layer."""
        mock_insert_product.side_effect = _echo_item

        from insert_product import handler
        handler(self.valid_event, None)

        user_arn = mock_insert_product.call_args.args[1]
        self.assertEqual(user_arn, 'arn:aws:iam::123456789012:user/tester')

    @patch('products_db.insert_product')
    def test_insert_product_defaults_user_arn_to_unknown(self, mock_insert_product):
        """Without a request context, the user ARN falls back to 'unknown'."""
        mock_insert_product.side_effect = _echo_item
        event = {'body': json.dumps(self.new_product_data)}

        from insert_product import handler
        response = handler(event, None)

        self.assertEqual(response['statusCode'], 201)
        self.assertEqual(mock_insert_product.call_args.args[1], 'unknown')

    @patch('products_db.insert_product')
    def test_insert_product_includes_cors_headers(self, mock_insert_product):
        """Responses carry JSON content type and CORS headers."""
        mock_insert_product.side_effect = _echo_item

        from insert_product import handler
        response = handler(self.valid_event, None)

        self.assertEqual(response['headers']['Content-Type'], 'application/json')
        self.assertEqual(response['headers']['Access-Control-Allow-Origin'], '*')

    # ---- Client errors ------------------------------------------------------

    @patch('products_db.insert_product')
    def test_insert_product_rejects_client_id(self, mock_insert_product):
        """Clients may not choose their own product id."""
        event = {**self.valid_event,
                 'body': json.dumps({**self.new_product_data, 'id': 'prod_999'})}

        from insert_product import handler
        response = handler(event, None)

        self.assertEqual(response['statusCode'], 400)
        self.assertEqual(json.loads(response['body']), 'Product id is not allowed')
        mock_insert_product.assert_not_called()

    @patch('products_db.insert_product')
    def test_insert_product_rejects_null_id(self, mock_insert_product):
        """Even an explicit null id is rejected."""
        event = {**self.valid_event,
                 'body': json.dumps({**self.new_product_data, 'id': None})}

        from insert_product import handler
        response = handler(event, None)

        self.assertEqual(response['statusCode'], 400)
        mock_insert_product.assert_not_called()

    # The next tests describe the intended behaviour (400 Bad Request) but the
    # handler currently gets them wrong, so they are marked expectedFailure.
    # Remove the decorator once insert_product.py validates its input.

    @unittest.expectedFailure
    @patch('products_db.insert_product')
    def test_insert_product_invalid_json_returns_400(self, mock_insert_product):
        """Malformed JSON should be a 400.

        Currently 409: json.JSONDecodeError is a subclass of ValueError, so it
        is caught by the handler's duplicate-id branch.
        """
        event = {**self.valid_event, 'body': '{not valid json'}

        from insert_product import handler
        response = handler(event, None)

        self.assertEqual(response['statusCode'], 400)
        mock_insert_product.assert_not_called()

    @unittest.expectedFailure
    @patch('products_db.insert_product')
    def test_insert_product_missing_body_returns_400(self, mock_insert_product):
        """A request with no body should be a 400 (currently 409, as above)."""
        event = {**self.valid_event, 'body': None}

        from insert_product import handler
        response = handler(event, None)

        self.assertEqual(response['statusCode'], 400)
        mock_insert_product.assert_not_called()

    @unittest.expectedFailure
    @patch('products_db.insert_product')
    def test_insert_product_non_object_body_returns_400(self, mock_insert_product):
        """A JSON body that isn't an object should be a 400.

        Currently 500: `'id' in 123` raises TypeError.
        """
        event = {**self.valid_event, 'body': '123'}

        from insert_product import handler
        response = handler(event, None)

        self.assertEqual(response['statusCode'], 400)
        mock_insert_product.assert_not_called()

    # ---- Database errors ----------------------------------------------------

    @patch('products_db.insert_product')
    def test_insert_product_duplicate_returns_409(self, mock_insert_product):
        """A ValueError from the DB layer (id already exists) becomes a 409."""
        mock_insert_product.side_effect = ValueError('Product with id x already exists')

        from insert_product import handler
        response = handler(self.valid_event, None)

        self.assertEqual(response['statusCode'], 409)
        self.assertEqual(json.loads(response['body']),
                         'Product with id x already exists')

    @patch('products_db.insert_product')
    def test_insert_product_database_error_returns_500(self, mock_insert_product):
        """Other DynamoDB errors are caught and returned as 500."""
        mock_insert_product.side_effect = ClientError(
            {'Error': {'Code': 'ProvisionedThroughputExceededException',
                       'Message': 'Rate exceeded'}},
            'PutItem',
        )

        from insert_product import handler
        response = handler(self.valid_event, None)

        self.assertEqual(response['statusCode'], 500)
        self.assertIn('Internal server error', json.loads(response['body']))

    @patch('products_db.insert_product')
    def test_insert_product_unexpected_exception_returns_500(self, mock_insert_product):
        """Any other exception is caught and returned as 500."""
        mock_insert_product.side_effect = RuntimeError('boom')

        from insert_product import handler
        response = handler(self.valid_event, None)

        self.assertEqual(response['statusCode'], 500)
        self.assertEqual(json.loads(response['body']),
                         'Internal server error - boom')


if __name__ == '__main__':
    unittest.main()
