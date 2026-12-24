import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import httpx
from groq import APIConnectionError, APIStatusError, BadRequestError, InternalServerError, RateLimitError

from app import llm_service as llm

REQUEST = httpx.Request("POST", "http://x")


def limited(seconds):
    return RateLimitError("limit", response=httpx.Response(429, headers={"retry-after": str(seconds)}, request=REQUEST), body=None)


class Fallback(unittest.TestCase):
    def run_with(self, script):
        """script: model -> list of outcomes, one per call. Returns (result, models called, sleeps)."""
        calls, sleeps = [], []

        def create(model, **_):
            calls.append(model)
            outcome = script[model].pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        with patch.object(llm, "client", NS(chat=NS(completions=NS(create=create)))), patch.object(llm.time, "sleep", sleeps.append):
            return llm.complete(models=["best", "mid", "weak"]), calls, sleeps

    def test_short_wait_beats_the_weakest_model(self):
        result, calls, sleeps = self.run_with({"best": [limited(20), limited(18)], "mid": [limited(2), "ok"], "weak": []})
        self.assertEqual((result, calls, sleeps), ("ok", ["best", "mid", "best", "mid"], [2.5]))

    def test_long_wait_uses_the_weakest_model(self):
        result, calls, sleeps = self.run_with({"best": [limited(20)], "mid": [limited(30)], "weak": ["ok"]})
        self.assertEqual((result, calls, sleeps), ("ok", ["best", "mid", "weak"], []))

    def test_outages_fall_back_too(self):
        down = InternalServerError("x", response=httpx.Response(503, request=REQUEST), body=None)
        self.assertEqual(self.run_with({"best": [down], "mid": ["ok"], "weak": []})[:2], ("ok", ["best", "mid"]))
        self.assertEqual(self.run_with({"best": [APIConnectionError(request=REQUEST)], "mid": ["ok"], "weak": []})[0], "ok")

    def test_a_model_that_cannot_take_it_is_skipped(self):
        def refused(code):
            return APIStatusError("x", response=httpx.Response(code, request=REQUEST), body=None)
        self.assertEqual(self.run_with({"best": [limited(99)], "mid": [refused(413)], "weak": ["ok"]})[0], "ok")
        self.assertEqual(self.run_with({"best": [refused(404)], "mid": ["ok"], "weak": []})[0], "ok")
        with self.assertRaises(APIStatusError):
            self.run_with({m: [refused(413)] for m in ("best", "mid", "weak")})

    def test_a_bad_request_is_not_retried(self):
        bad = BadRequestError("x", response=httpx.Response(400, request=REQUEST), body=None)
        with self.assertRaises(BadRequestError):
            self.run_with({"best": [bad], "mid": ["ok"], "weak": []})
