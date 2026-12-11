import unittest
from unittest.mock import Mock, patch

import requests

from services.whatsapp_service import WhatsappService


class WhatsappServiceTest(unittest.TestCase):
    @patch('services.whatsapp_service.requests.post')
    def test_send_message_posts_payload_and_returns_response(self, post):
        response = Mock()
        response.json.return_value = {
            'key': {'id': 'wamid.123'},
            'status': 'PENDING',
        }
        post.return_value = response

        data = WhatsappService().send_message('123456789@g.us', 'hello')

        self.assertEqual(data['key']['id'], 'wamid.123')
        post.assert_called_once()
        url = post.call_args.args[0]
        self.assertEqual(
            url,
            'http://evolution.test/message/sendText/test-instance',
        )
        self.assertEqual(
            post.call_args.kwargs['json'],
            {
                'number': '123456789@g.us',
                'text': 'hello',
                'linkPreview': False,
            },
        )
        self.assertEqual(post.call_args.kwargs['timeout'], (5, 30))
        response.raise_for_status.assert_called_once()

    @patch('services.whatsapp_service.requests.post')
    def test_send_message_propagates_http_errors(self, post):
        response = Mock()
        response.raise_for_status.side_effect = requests.HTTPError('bad request')
        post.return_value = response

        with self.assertRaises(requests.HTTPError):
            WhatsappService().send_message('123456789@g.us', 'hello')
