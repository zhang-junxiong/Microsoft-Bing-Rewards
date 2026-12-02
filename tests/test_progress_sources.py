import threading
import unittest
from unittest.mock import Mock

from playwright.sync_api import sync_playwright

from app.browser import BrowserController, preferred_chrome
from app.manual_reader import HEADER_JS
from app.balance import BalanceReading
from app.rewards_api import DOM_CARDS_JS, LISTING_STATE_JS, QUEST_CARDS_JS, REWARDS_BASE, RewardsAPI
from app.selectors import SELECTORS_PATH, Selectors


class TestBalanceDOM(unittest.TestCase):
    @unittest.skipUnless(preferred_chrome(), "需要本机 Chrome/Edge 以验证离线 DOM")
    def test_account_balance_is_separate_from_card_rewards_and_daily_progress(self):
        api = RewardsAPI(Mock())
        controller = BrowserController(Mock())
        api.selectors = controller.selectors = Selectors(path=SELECTORS_PATH)
        card = "<main><span class='rewards-points task-points'>21</span></main>"
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=controller.browser_path, headless=True)
            try:
                page = browser.new_page(offline=True)
                for header, expected in [
                    ("<b id='availablePoints' hidden>500</b><span class='daily-points'>7</span>", None),
                    ("<button aria-label='样例用户。19,299 分。'>账号</button>", 19299),
                    ("<b id='availablePoints'>0</b>", 0),
                    ("<b data-bi-id='available-points'>21</b>", 21),
                    # Real 2026 label carries trailing text after the unit.
                    ("<button aria-label='俊雄 张。566 分。查看个人资料'>账号</button>", 566),
                    ("<button aria-label='Zhang Junxiong. 1,234 points. View profile'>x</button>", 1234),
                ]:
                    with self.subTest(header=header):
                        page.set_content(card + "<header>" + header + "</header>")
                        self.assertEqual(api.get_points(page), expected)
                        self.assertEqual(controller.read_points(page), expected)
                        self.assertEqual(page.evaluate(HEADER_JS)["balance"], expected)

                api.selectors.data["points"] = ["[class*='points']", "#custom-balance"]
                page.set_content(card + "<span id='custom-balance'>12,345</span>")
                self.assertEqual(api.get_points(page), 12345)
                page.set_content(card)
                self.assertIsNone(api.get_points(page))

                page.set_content(
                    "<header><button aria-label='俊雄 张。566 分。查看个人资料'>x</button></header>"
                )
                self.assertEqual(controller.read_account_name(page), "俊雄 张")
                page.set_content(
                    "<header><button aria-label='Zhang Junxiong. 1,234 points. View profile'>x</button></header>"
                )
                self.assertEqual(controller.read_account_name(page), "Zhang Junxiong")
            finally:
                browser.close()


class OfflinePage:
    """Allow only reads from the two source pages in these offline scenarios."""

    def __init__(self):
        # Start away from the dashboard so read_today still navigates to it.
        self.url = "https://www.bing.com/"
        self.visited = []
        self.cards = {"dashboard": [], "earn": []}
        self.quests = []
        self.layout = {"daily": "empty", "earn": "empty"}
        self.fail_open = set()

    def goto(self, url, **kwargs):
        self.visited.append(url)
        if url not in (f"{REWARDS_BASE}/dashboard", f"{REWARDS_BASE}/earn"):
            raise AssertionError(f"unexpected navigation: {url}")
        if url in self.fail_open:
            raise TimeoutError("offline fixture")
        self.url = url

    def wait_for_timeout(self, millis):
        pass

    def evaluate(self, script, args=None):
        if script == DOM_CARDS_JS:
            result = self.cards[self.url.rsplit("/", 1)[-1]]
        elif script == QUEST_CARDS_JS:
            result = self.quests
        elif script == LISTING_STATE_JS:
            result = self.layout[args[0]]
        else:
            return {"__error__": "offline"}
        if isinstance(result, Exception):
            raise result
        return result


class TestTodaySources(unittest.TestCase):
    def setUp(self):
        self.page = OfflinePage()
        self.api = RewardsAPI(Mock())
        self.api.read_balance = Mock(return_value=BalanceReading(100, "fixture"))

    def test_verified_empty_sources_are_successful_and_zero_balance_is_valid(self):
        self.api.read_balance.return_value = BalanceReading(0, "fixture")
        result = self.api.read_today(self.page)
        self.assertEqual((result.points, result.daily.error, result.earn.error), (0, "", ""))
        self.assertEqual(result.daily.tasks, [])
        self.assertEqual(result.earn.tasks, [])
        self.assertGreater(result.balance_checked_at, 0)
        self.assertGreaterEqual(result.earn.checked_at, result.daily.checked_at)
        self.assertEqual(self.page.visited, [f"{REWARDS_BASE}/dashboard", f"{REWARDS_BASE}/earn"])

    def test_earn_timeout_preserves_dashboard_and_is_distinct_from_empty(self):
        self.page.fail_open.add(f"{REWARDS_BASE}/earn")
        self.page.cards["dashboard"] = [{"title": "可见任务", "href": "/sample/daily"}]
        result = self.api.read_today(self.page)
        self.assertEqual((result.points, result.daily.error), (100, ""))
        self.assertEqual([task.title for task in result.daily.tasks], ["可见任务"])
        self.assertTrue(result.earn.error)
        self.assertEqual(result.earn.tasks, [])

    def test_visible_disabled_card_keeps_only_explicit_completion_evidence(self):
        cards = [
            {"title": "已完成活动", "href": "/finished", "complete": True, "disabled": True},
            {"title": "不可用活动", "href": "/disabled", "complete": False, "disabled": True},
        ]
        self.page.cards["dashboard"] = self.page.cards["earn"] = cards
        result = self.api.read_today(self.page)
        for listing in (result.daily, result.earn):
            self.assertEqual([(task.title, task.complete) for task in listing.tasks], [("已完成活动", True)])

    def test_dashboard_error_still_reads_earn_page_without_visiting_card(self):
        self.page.fail_open.add(f"{REWARDS_BASE}/dashboard")
        self.api.read_balance.return_value = BalanceReading(None, error="offline")
        self.page.cards["earn"] = [{"title": "活动一", "href": "https://fixture.invalid/never-open"}]
        result = self.api.read_today(self.page)
        self.assertIsNone(result.points)
        self.assertTrue(result.daily.error)
        self.assertEqual(result.earn.error, "")
        self.assertEqual([task.title for task in result.earn.tasks], ["活动一"])
        self.assertEqual(self.page.visited, [f"{REWARDS_BASE}/dashboard", f"{REWARDS_BASE}/earn"])

    def test_card_extraction_failure_is_not_covered_up_by_balance_or_empty_message(self):
        self.page.cards["dashboard"] = RuntimeError("changed markup")
        result = self.api.read_today(self.page)
        self.assertEqual(result.points, 100)
        self.assertTrue(result.daily.error)
        self.assertEqual(result.earn.error, "")

    def test_unknown_layout_does_not_report_no_tasks(self):
        self.page.layout = {"daily": "ready", "earn": "ready"}
        result = self.api.read_today(self.page)
        self.assertTrue(result.daily.error)
        self.assertTrue(result.earn.error)

    def test_loading_pages_keep_visible_cards_but_cannot_claim_full_list(self):
        self.page.layout = {"daily": "loading", "earn": "loading"}
        for source in self.page.cards:
            self.page.cards[source] = [{"title": "已看到的一项", "href": "/sample/partial"}]
        result = self.api.read_today(self.page)
        for listing in (result.daily, result.earn):
            self.assertIn("仍在加载", listing.error)
            self.assertEqual(len(listing.tasks), 1)

    def test_partial_earn_read_keeps_observed_cards(self):
        self.page.quests = RuntimeError("changed markup")
        self.page.cards["earn"] = [{"title": "活动一", "href": "/sample/activity", "complete": True}]
        result = self.api.read_today(self.page)
        self.assertTrue(result.earn.error)
        self.assertEqual([(task.title, task.complete) for task in result.earn.tasks], [("活动一", True)])

    def test_wrong_destination_does_not_establish_a_source(self):
        self.page.goto = lambda *args, **kwargs: setattr(self.page, "url", "https://example.invalid/earn")
        self.api.read_balance.return_value = BalanceReading(None, error="offline")
        result = self.api.read_today(self.page)
        self.assertIsNone(result.points)
        self.assertTrue(result.daily.error)
        self.assertTrue(result.earn.error)

    def test_legacy_data_requires_explicit_daily_list(self):
        snapshot = self.api.parse_snapshot({"dashboard": {"userStatus": {"availablePoints": 10}}})
        self.assertEqual(snapshot.points, 10)
        self.assertTrue(snapshot.daily_error)
        snapshot = self.api.parse_snapshot({"dashboard": {"userStatus": {"availablePoints": "unknown"},
                                                         "dailySetPromotions": {}}})
        self.assertEqual(snapshot.daily_error, "")
        self.assertIsNone(snapshot.points)
        snapshot = self.api.parse_snapshot({"dashboard": {"dailySetPromotions": {"01/01/2000": []}}})
        self.assertTrue(snapshot.daily_error)

    def test_cancelled_refresh_makes_no_requests(self):
        stop = threading.Event()
        stop.set()
        result = RewardsAPI(Mock(), stop).read_today(self.page)
        self.assertTrue(result.daily.error)
        self.assertTrue(result.earn.error)
        self.assertEqual(self.page.visited, [])
