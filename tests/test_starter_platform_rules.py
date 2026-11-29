import unittest
from fastapi import HTTPException
from integrations.platform_rules import blocked, allowed_filter

class StarterPlatformRulesTests(unittest.TestCase):
    def test_empty_allows_either_connection(self):
        for platform in ('google_ads', 'meta_ads'):
            self.assertFalse(blocked(platform, []))
    def test_google_blocks_meta_not_google(self):
        self.assertTrue(blocked('meta_ads', ['google_ads']))
        self.assertFalse(blocked('google_ads', ['google_ads']))
    def test_meta_blocks_google_not_meta(self):
        self.assertTrue(blocked('google_ads', ['meta_ads']))
        self.assertFalse(blocked('meta_ads', ['meta_ads']))
    def test_dual_connection_blocks_both(self):
        for platform in ('google_ads', 'meta_ads'):
            self.assertTrue(blocked(platform, ['google_ads', 'meta_ads']))
    def test_all_resolves_to_only_connected_platform(self):
        for platform in ('google_ads', 'meta_ads'):
            self.assertEqual(allowed_filter('all', [platform]), platform)
            self.assertEqual(allowed_filter(platform, [platform]), platform)
    def test_unconnected_platform_denied(self):
        with self.assertRaises(HTTPException) as cm:
            allowed_filter('meta_ads', ['google_ads'])
        self.assertEqual(cm.exception.status_code, 403)
    def test_no_platform_denied(self):
        with self.assertRaises(HTTPException) as cm:
            allowed_filter('all', [])
        self.assertEqual(cm.exception.status_code, 409)
    def test_dual_connection_analysis_denied(self):
        for requested in ('all', 'google_ads', 'meta_ads'):
            with self.assertRaises(HTTPException) as cm:
                allowed_filter(requested, ['google_ads', 'meta_ads'])
            self.assertEqual(cm.exception.status_code, 409)
    def test_switch_after_disconnect(self):
        self.assertFalse(blocked('meta_ads', []))
        self.assertEqual(allowed_filter('all', ['meta_ads']), 'meta_ads')
