import unittest
from integrations.friendly_errors import provider_error, google_refresh_error, reconnect_message

class Response:
    def __init__(self, status, error):
        self.status_code = status
        self.error = error
    def json(self):
        return {'error': self.error}

class Failure(Exception):
    def __init__(self, status, error):
        self.response = Response(status, error)

class FriendlyErrorTests(unittest.TestCase):
    def test_meta_expiry(self):
        self.assertEqual(provider_error('Meta Ads', Failure(400, {'code':190, 'message':'sensitive raw text'})), reconnect_message('Meta Ads'))
    def test_google_nested_auth(self):
        self.assertEqual(provider_error('Google Ads', Failure(400, {'details':[{'errors':[{'errorCode':{'authenticationError':'OAUTH_TOKEN_REVOKED'}}]}]})), reconnect_message('Google Ads'))
    def test_google_refresh(self):
        self.assertEqual(google_refresh_error(Exception('invalid_grant', {'error':'invalid_grant'})), reconnect_message('Google Ads'))
    def test_refresh_configuration(self):
        self.assertNotEqual(google_refresh_error(Exception('invalid_client')), reconnect_message('Google Ads'))
    def test_throttle(self):
        self.assertIn('limiting requests', provider_error('Meta Ads', Failure(400, {'code':17})))
    def test_permission(self):
        self.assertIn('permissions', provider_error('Google Ads', Failure(403, {})))
    def test_developer_token(self):
        self.assertIn('support', provider_error('Google Ads', Failure(403, {'details':[{'errors':[{'errorCode':{'authorizationError':'DEVELOPER_TOKEN_PROHIBITED'}}]}]})))
    def test_generic_not_raw(self):
        self.assertNotIn('sensitive', provider_error('Google Ads', Failure(400, {'message':'sensitive'})))
