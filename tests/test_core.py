from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.accounts import load_accounts
from app.config import Config
from app.rewards_api import DapiClient, RewardsAPI, RewardsTask
from app.sanitize import sanitize_text
from app.selectors import Selectors
from app.state import DailyState
from app.word_provider import WordProvider


class TestConfig(unittest.TestCase):
    def test_defaults_valid(self) -> None:
        Config().validate()

    def test_invalid_retries(self) -> None:
        cfg = Config()
        cfg.search_retries = 99
        with self.assertRaises(ValueError):
            cfg.validate()

    def test_invalid_language(self) -> None:
        cfg = Config()
        cfg.word_language = "fr"
        with self.assertRaises(ValueError):
            cfg.validate()


class TestDailyState(unittest.TestCase):
    def test_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            state = DailyState(None, path)
            state.record_search()
            state.record_task("task-1")
            reloaded = DailyState(None, path)
            self.assertEqual(reloaded.searches_done(), 1)
            self.assertTrue(reloaded.is_task_done("task-1"))
            reloaded.reset()
            self.assertEqual(reloaded.searches_done(), 0)


class TestWordProvider(unittest.TestCase):
    def test_local_chinese(self) -> None:
        words = WordProvider().generate(7, "local", "zh")
        self.assertEqual(len(words), 7)
        self.assertTrue(all(words))

    def test_local_english(self) -> None:
        words = WordProvider().generate(5, "local", "en")
        self.assertEqual(len(words), 5)
        self.assertTrue(all(any(c.isalpha() for c in w) for w in words))


class TestRewardsParsing(unittest.TestCase):
    def test_parse_task(self) -> None:
        api = RewardsAPI(None)
        task = api._parse_task(
            {
                "offerId": "offer-1",
                "title": "Daily quiz",
                "promotionType": "urlreward",
                "complete": "False",
                "destination": "https://www.bing.com/search?q=test",
                "pointProgressMax": 10,
                "hash": "abc",
            },
            "daily",
            "11/29/2026",
        )
        self.assertIsNotNone(task)
        self.assertEqual(task.offer_id, "offer-1")
        self.assertEqual(task.task_type, "urlreward")
        self.assertFalse(task.complete)
        self.assertEqual(task.point_max, 10)
        self.assertTrue(DapiClient.is_claimable(task))

    def test_parse_snapshot(self) -> None:
        api = RewardsAPI(None)
        snapshot = api.parse_snapshot(
            {
                "dashboard": {
                    "userStatus": {"availablePoints": "1,234", "country": "cn"},
                    "dailySetPromotions": {
                        "11/29/2026": [
                            {
                                "offerId": "d1",
                                "title": "Daily one",
                                "promotionType": "urlreward",
                                "complete": "False",
                                "pointProgressMax": 10,
                            }
                        ]
                    },
                    "morePromotions": [
                        {
                            "offerId": "m1",
                            "title": "More one",
                            "promotionType": "urlreward",
                            "complete": "True",
                        }
                    ],
                }
            }
        )
        self.assertEqual(snapshot.points, 1234)
        self.assertEqual(snapshot.country, "cn")
        self.assertEqual(len(snapshot.tasks), 2)
        self.assertEqual(snapshot.tasks[0].title, "Daily one")

    def test_claimable_rules(self) -> None:
        base = RewardsTask("o", "t", "urlreward", False, point_max=10)
        self.assertTrue(DapiClient.is_claimable(base))
        self.assertFalse(DapiClient.is_claimable(RewardsTask("o", "t", "search", False)))
        self.assertFalse(
            DapiClient.is_claimable(RewardsTask("o", "t", "urlreward", True, point_max=10))
        )
        self.assertFalse(
            DapiClient.is_claimable(RewardsTask("o", "t", "urlreward", False, hidden=True))
        )


class TestSanitize(unittest.TestCase):
    def test_redacts_secrets(self) -> None:
        text = "mail a@b.com Bearer abc.def.ghi access_token=secret123"
        cleaned = sanitize_text(text)
        self.assertNotIn("a@b.com", cleaned)
        self.assertNotIn("secret123", cleaned)
        self.assertIn("[email]", cleaned)


class TestAccounts(unittest.TestCase):
    def test_load_accounts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "accounts.json"
            path.write_text(
                '[{"name":"a","profile_dir":"p1","enabled":true},'
                '{"name":"b","profile_dir":"p2","enabled":false}]',
                encoding="utf-8",
            )
            accounts = load_accounts(str(path))
            self.assertEqual(len(accounts), 1)
            self.assertEqual(accounts[0].name, "a")


class TestSelectors(unittest.TestCase):
    def test_custom_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "selectors.json"
            path.write_text('{"task_keywords": ["custom"]}', encoding="utf-8")
            selectors = Selectors(None, path)
            self.assertEqual(selectors.task_keywords, ["custom"])
            self.assertIn("a[href*='quest']", selectors.candidate_selector)


if __name__ == "__main__":
    unittest.main()
