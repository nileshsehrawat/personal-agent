import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import httpx
from groq import RateLimitError

from app import llm_service as llm


def limited(seconds):
    response = httpx.Response(429, headers={"retry-after": str(seconds)}, request=httpx.Request("POST", "http://x"))
    return RateLimitError("limit", response=response, body=None)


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

        fake = NS(chat=NS(completions=NS(create=create)))
        with patch.object(llm, "client", NS(with_options=lambda **_: fake)), patch.object(llm.time, "sleep", sleeps.append):
            return llm.complete(models=["best", "mid", "weak"]), calls, sleeps

    def test_short_wait_beats_the_weakest_model(self):
        result, calls, sleeps = self.run_with({"best": [limited(20), limited(18)], "mid": [limited(2), "ok"], "weak": []})
        self.assertEqual((result, calls, sleeps), ("ok", ["best", "mid", "best", "mid"], [2.5]))

    def test_long_wait_uses_the_weakest_model(self):
        result, calls, sleeps = self.run_with({"best": [limited(20)], "mid": [limited(30)], "weak": ["ok"]})
        self.assertEqual((result, calls, sleeps), ("ok", ["best", "mid", "weak"], []))


if __name__ == "__main__":
    unittest.main()
