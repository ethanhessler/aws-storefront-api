import unittest
import json
from decimal import Decimal
from unittest.mock import patch

from botocore.exceptions import ClientError

from test_product_schema import VALID_PRODUCTS, INVALID_PRODUCTS

# update_product.py does `from products_db import update_product`, so the name
# to patch is the one bound inside the handler module.
PATCH_TARGET = 'update_product.update_product'


def _echo_update(product_id, fields, user_arn):
    """Stand-in for products_db.update_product: return the updated item."""
    return {'id': product_id, **fields, 'updated_by': user_arn}


class TestUpdateProduct(unittest.TestCase):
    def setUp(self):
        """Set up test fixtures before each test method."""
        self.valid_update = {**VALID_PRODUCTS[0]}

        self.valid_event = {
            'httpMethod': 'PUT',
            'pathParameters': {'id': 'prod_123'},
            'body': json.dumps(self.valid_update),
            'requestContext': {
                'identity': {'userArn': 'arn:aws:iam::123456789012:user/editor'}
            }
        }

    def _event_with(self, **overrides):
        """Build an event whose body is valid_update with some fields changed."""
        body = {**self.valid_update, **overrides}
        return {**self.valid_event, 'body': json.dumps(body)}

    def _event_without(self, field):
        body = {k: v for k, v in self.valid_update.items() if k != field}
        return {**self.valid_event, 'body': json.dumps(body)}

    # ---- Success path -------------------------------------------------------

    @patch(PATCH_TARGET)
    def test_update_product_success(self, mock_update):
        """A valid update returns 200 with the updated product."""
        mock_update.side_effect = _echo_update

        from update_product import handler
        response = handler(self.valid_event, None)

        self.assertEqual(response['statusCode'], 200)
        body = json.loads(response['body'])
        self.assertEqual(body['id'], 'prod_123')
        self.assertEqual(body['title'], self.valid_update['title'])

    @patch(PATCH_TARGET)
    def test_update_product_passes_id_fields_and_user_arn(self, mock_update):
        """The DB layer gets the path id, validated fields and caller ARN."""
        mock_update.side_effect = _echo_update

        from update_product import handler
        handler(self.valid_event, None)

        product_id, fields, user_arn = mock_update.call_args.args
        self.assertEqual(product_id, 'prod_123')
        self.assertEqual(fields['category'], self.valid_update['category'])
        self.assertEqual(user_arn, 'arn:aws:iam::123456789012:user/editor')

    @patch(PATCH_TARGET)
    def test_update_product_price_converted_to_decimal(self, mock_update):
        """Prices reach DynamoDB as Decimal (boto3 rejects floats)."""
        mock_update.side_effect = _echo_update

        from update_product import handler
        handler(self.valid_event, None)

        fields = mock_update.call_args.args[1]
        self.assertIsInstance(fields['price'], Decimal)
        self.assertEqual(fields['price'], Decimal(str(self.valid_update['price'])))

    @patch(PATCH_TARGET)
    def test_update_product_accepts_price_as_string(self, mock_update):
        """A numeric string price is coerced to Decimal."""
        mock_update.side_effect = _echo_update

        from update_product import handler
        response = handler(self._event_with(price='19.99'), None)

        self.assertEqual(response['statusCode'], 200)
        self.assertEqual(mock_update.call_args.args[1]['price'], Decimal('19.99'))

    @patch(PATCH_TARGET)
    def test_update_product_ignores_extra_fields(self, mock_update):
        """Fields outside the schema (like id) never reach the DB layer."""
        mock_update.side_effect = _echo_update

        from update_product import handler
        response = handler(self._event_with(id='hijack', inventory_count=5), None)

        self.assertEqual(response['statusCode'], 200)
        fields = mock_update.call_args.args[1]
        self.assertEqual(set(fields), {'title', 'category', 'description', 'price'})
        self.assertEqual(mock_update.call_args.args[0], 'prod_123')

    @patch(PATCH_TARGET)
    def test_update_product_defaults_user_arn_to_unknown(self, mock_update):
        """Without a request context, the user ARN falls back to 'unknown'."""
        mock_update.side_effect = _echo_update
        event = {k: v for k, v in self.valid_event.items() if k != 'requestContext'}

        from update_product import handler
        handler(event, None)

        self.assertEqual(mock_update.call_args.args[2], 'unknown')

    @patch(PATCH_TARGET)
    def test_update_product_boundary_lengths_accepted(self, mock_update):
        """Titles of 200 chars and descriptions of 1000 chars are allowed."""
        mock_update.side_effect = _echo_update

        from update_product import handler
        response = handler(
            self._event_with(title='t' * 200, description='d' * 1000), None)

        self.assertEqual(response['statusCode'], 200)

    # ---- Missing id ---------------------------------------------------------

    @patch(PATCH_TARGET)
    def test_update_product_missing_id_returns_400(self, mock_update):
        """pathParameters without an id returns 400."""
        event = {**self.valid_event, 'pathParameters': {}}

        from update_product import handler
        response = handler(event, None)

        self.assertEqual(response['statusCode'], 400)
        self.assertEqual(json.loads(response['body']), 'Product id is required')
        mock_update.assert_not_called()

    @patch(PATCH_TARGET)
    def test_update_product_empty_id_returns_400(self, mock_update):
        """An empty-string id returns 400."""
        event = {**self.valid_event, 'pathParameters': {'id': ''}}

        from update_product import handler
        response = handler(event, None)

        self.assertEqual(response['statusCode'], 400)
        mock_update.assert_not_called()

    # ---- Validation errors (Pydantic) ---------------------------------------

    def _assert_validation_error(self, event, field):
        with patch(PATCH_TARGET) as mock_update:
            from update_product import handler
            response = handler(event, None)

        self.assertEqual(response['statusCode'], 400)
        message = json.loads(response['body'])
        self.assertTrue(message.startswith('Validation failed'), message)
        self.assertIn(field, message)
        mock_update.assert_not_called()

    def test_update_product_invalid_products_return_400(self):
        """Every product the schema tests treat as invalid is rejected here too."""
        for product in INVALID_PRODUCTS:
            with self.subTest(product=product):
                event = {**self.valid_event, 'body': json.dumps(product)}
                with patch(PATCH_TARGET) as mock_update:
                    from update_product import handler
                    response = handler(event, None)

                self.assertEqual(response['statusCode'], 400)
                mock_update.assert_not_called()

    def test_update_product_missing_fields_returns_400(self):
        """Each required field missing returns 400 naming that field."""
        for field in ('title', 'category', 'description', 'price'):
            with self.subTest(field=field):
                self._assert_validation_error(self._event_without(field), field)

    def test_update_product_invalid_category_returns_400(self):
        self._assert_validation_error(self._event_with(category='Toys'), 'category')

    def test_update_product_category_is_case_sensitive(self):
        self._assert_validation_error(
            self._event_with(category=self.valid_update['category'].lower()), 'category')

    def test_update_product_zero_price_returns_400(self):
        self._assert_validation_error(self._event_with(price=0), 'price')

    def test_update_product_negative_price_returns_400(self):
        self._assert_validation_error(self._event_with(price=-5), 'price')

    def test_update_product_too_many_decimal_places_returns_400(self):
        self._assert_validation_error(self._event_with(price='9.999'), 'price')

    def test_update_product_non_numeric_price_returns_400(self):
        self._assert_validation_error(self._event_with(price='free'), 'price')

    def test_update_product_empty_title_returns_400(self):
        self._assert_validation_error(self._event_with(title=''), 'title')

    def test_update_product_title_too_long_returns_400(self):
        self._assert_validation_error(self._event_with(title='t' * 201), 'title')

    def test_update_product_description_too_long_returns_400(self):
        self._assert_validation_error(
            self._event_with(description='d' * 1001), 'description')

    def test_update_product_multiple_errors_all_reported(self):
        """All invalid fields are listed in a single response."""
        event = self._event_with(title='', price=-1)
        with patch(PATCH_TARGET):
            from update_product import handler
            message = json.loads(handler(event, None)['body'])

        self.assertIn('title', message)
        self.assertIn('price', message)

    # ---- Database errors ----------------------------------------------------

    @patch(PATCH_TARGET)
    def test_update_product_not_found_returns_404(self, mock_update):
        """A ValueError from the DB layer (product missing) becomes 404."""
        mock_update.side_effect = ValueError('Product with id prod_123 does not exist')

        from update_product import handler
        response = handler(self.valid_event, None)

        self.assertEqual(response['statusCode'], 404)
        self.assertEqual(json.loads(response['body']),
                         'Product with id prod_123 does not exist')

    @patch(PATCH_TARGET)
    def test_update_product_database_error_returns_500(self, mock_update):
        """Other DynamoDB errors return 500."""
        mock_update.side_effect = ClientError(
            {'Error': {'Code': 'InternalServerError', 'Message': 'oops'}},
            'UpdateItem',
        )

        from update_product import handler
        response = handler(self.valid_event, None)

        self.assertEqual(response['statusCode'], 500)

    # ---- Known bugs ---------------------------------------------------------
    # These describe the intended behaviour (400 Bad Request) but the handler
    # currently gets them wrong, so they are marked expectedFailure.

    @unittest.expectedFailure
    @patch(PATCH_TARGET)
    def test_update_product_null_path_parameters_returns_400(self, mock_update):
        """API Gateway sends pathParameters=None when there are none.

        Currently 500: event.get('pathParameters', {}) returns None (the key
        exists), and None.get('id') raises AttributeError.
        """
        event = {**self.valid_event, 'pathParameters': None}

        from update_product import handler
        response = handler(event, None)

        self.assertEqual(response['statusCode'], 400)

    @unittest.expectedFailure
    @patch(PATCH_TARGET)
    def test_update_product_invalid_json_returns_400(self, mock_update):
        """Malformed JSON should be a 400.

        Currently 404: json.JSONDecodeError is a ValueError, so it hits the
        'product does not exist' branch.
        """
        event = {**self.valid_event, 'body': '{not valid json'}

        from update_product import handler
        response = handler(event, None)

        self.assertEqual(response['statusCode'], 400)
        mock_update.assert_not_called()

    @unittest.expectedFailure
    @patch(PATCH_TARGET)
    def test_update_product_missing_body_returns_400(self, mock_update):
        """A request with no body should be a 400 (currently 404, as above)."""
        event = {**self.valid_event, 'body': None}

        from update_product import handler
        response = handler(event, None)

        self.assertEqual(response['statusCode'], 400)

    @unittest.expectedFailure
    @patch(PATCH_TARGET)
    def test_update_product_non_object_body_returns_400(self, mock_update):
        """A JSON array body should be a 400.

        Currently 500: ProductInput(**[...]) raises TypeError.
        """
        event = {**self.valid_event, 'body': json.dumps([self.valid_update])}

        from update_product import handler
        response = handler(event, None)

        self.assertEqual(response['statusCode'], 400)


if __name__ == '__main__':
    unittest.main()
