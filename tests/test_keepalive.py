import unittest
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import patch

import requests

from app import keepalive as ka


class KeepAlive(unittest.TestCase):
    def beat(self, hour, url="https://x", **get):
        with patch.object(ka, "now_local", return_value=datetime(2026, 12, 24, hour, 5)), \
             patch.object(ka, "PUBLIC_URL", url), patch.object(ka.scheduler, "tick") as tick, \
             patch.object(ka.requests, "get", **(get or {"return_value": NS(status_code=200)})) as request:
            ka.beat()
        return tick.call_count, request.call_count

    def test_requests_itself_only_in_active_hours(self):
        self.assertEqual([self.beat(h) for h in (8, 23, 0, 7)], [(1, 1), (1, 1), (1, 0), (1, 0)])

    def test_no_public_url_means_no_request(self):
        self.assertEqual(self.beat(12, url=""), (1, 0))

    def test_failed_request_does_not_stop_it(self):
        self.assertEqual(self.beat(12, side_effect=requests.ConnectionError()), (1, 1))


if __name__ == "__main__":
    unittest.main()
