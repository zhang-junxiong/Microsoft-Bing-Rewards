import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from app.accounts import Account
from app.browser import BrowserController
from app.config import Config
from app.engine import AutomationEngine
from app.logger import Logger
from app.profiles import LEGACY_LABEL, AccountBindings, AccountIdentity, ProfileNames, profile_key
from app.state import RunSummary


def saved_result(points):
    return RunSummary(status="已完成", detail="", finished_at=100, final_points=points,
                      search_ok=1, search_failed=0, task_confirmed=0, task_attempted=0,
                      log_file="run.log", log_start=0, log_end=10)


class TestAccountBindings(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        engine_data = patch("app.engine.DATA_DIR", self.root)
        engine_data.start()
        self.addCleanup(engine_data.stop)
        self.profile = self.root / "browser-profile"
        self.config = Config(profile_dir=str(self.profile))
        self.logger = Logger(log_dir=self.root / "logs")
        self.engine = AutomationEngine(self.config, self.logger)
        self.a = AccountIdentity("同名", "a@example.test")
        self.b = AccountIdentity("同名", "b@example.test")

    def bind(self, identity, choice, *, manual=True):
        chooser = Mock(return_value=choice)
        key = self.engine.verify_account(self.profile, identity, chooser, manual=manual)
        return key, chooser

    def test_same_directory_same_name_separate_history_and_switch_back_after_restart(self):
        key_a, _ = self.bind(self.a, "我的 A")
        state_a = self.engine.state_for_profile(self.profile)
        state_a.record_search(2)
        state_a.record_run(saved_result(85))
        self.config.profile_tokens[key_a] = "fixture-A-only"
        key_b, chooser_b = self.bind(self.b, "我的 B")
        self.assertNotEqual(key_a, key_b)
        self.assertNotIn("我的 A", chooser_b.call_args.args[1].labels)
        self.assertNotIn(key_b, self.config.profile_tokens)
        state_b = self.engine.state_for_profile(self.profile)
        self.assertIsNone(state_b.last_run)
        self.assertEqual(state_b.searches_done(), 0)
        state_b.record_search(7)
        self.engine = AutomationEngine(self.config, self.logger)
        restored, verify = self.bind(AccountIdentity("新昵称", "A@EXAMPLE.TEST"), None, manual=False)
        verify.assert_not_called()
        self.assertEqual(restored, key_a)
        self.assertEqual(self.engine.state_for_profile(self.profile).searches_done(), 2)
        self.assertEqual(self.engine.state_for_profile(self.profile).last_run.final_points, 85)
        self.assertEqual(self.bind(self.a, None, manual=False)[0], key_a)
        self.assertEqual(self.bind(self.b, None, manual=False)[0], key_b)
        self.assertEqual(self.engine.state_for_profile(self.profile).searches_done(), 7)

    def test_auto_selects_fresh_and_single_record_manual_override_still_available(self):
        unknown = AccountIdentity("同名")
        key_a, chooser = self.bind(unknown, None, manual=False)
        self.assertIsNotNone(key_a)
        chooser.assert_not_called()
        selected, chooser = self.bind(unknown, None, manual=False)
        self.assertEqual(selected, key_a)
        chooser.assert_not_called()
        key_b, _ = self.bind(unknown, "记录 B")
        self.assertNotEqual(key_a, key_b)
        cancelled, chooser = self.bind(unknown, None, manual=False)
        self.assertIsNone(cancelled)
        self.assertCountEqual(chooser.call_args.args[1].labels, ["同名", "记录 B"])
        self.assertIn(self.profile, self.engine.identity_pending)

    def test_older_bindings_resume_last_active_record_from_saved_display_name(self):
        unknown = AccountIdentity("最近的昵称")
        self.bind(unknown, "较早记录")
        key, _ = self.bind(unknown, "最近记录")
        path = self.root / "account-bindings.json"
        old = json.loads(path.read_text(encoding="utf-8"))
        for record in old[profile_key(self.profile)]["records"].values():
            del record["display_name"]
        path.write_text(json.dumps(old), encoding="utf-8")
        self.engine = AutomationEngine(self.config, self.logger)
        selected, chooser = self.bind(unknown, None, manual=False)
        self.assertEqual(selected, key)
        chooser.assert_not_called()
        changed, chooser = self.bind(AccountIdentity("其他昵称"), None, manual=False)
        self.assertIsNone(changed)
        chooser.assert_called_once()

    def test_unverified_name_does_not_reuse_token_or_email_bound_record(self):
        unknown = AccountIdentity("同名")
        key, _ = self.bind(unknown, "有手动凭据的记录")
        self.config.profile_tokens[key] = "fixture"
        self.assertIsNone(self.bind(unknown, None, manual=False)[0])
        self.assertEqual(self.bind(self.a, "有手动凭据的记录")[0], key)
        self.config.profile_tokens.clear()
        self.assertIsNone(self.bind(unknown, None, manual=False)[0])

    def test_unique_observed_name_restores_the_correct_record(self):
        first, _ = self.bind(AccountIdentity("甲"), "私人记录")
        self.bind(AccountIdentity("乙"), "工作记录")
        selected, chooser = self.bind(AccountIdentity("甲"), None, manual=False)
        self.assertEqual(selected, first)
        chooser.assert_not_called()

    def test_two_open_instances_switch_using_latest_bindings(self):
        other = AutomationEngine(self.config, self.logger)
        first, _ = self.bind(self.a, "A")
        second = other.verify_account(self.profile, self.b, lambda *_: "B")
        self.assertNotEqual(second, first)
        restored, chooser = self.bind(self.b, None, manual=False)
        self.assertEqual(restored, second)
        chooser.assert_not_called()
        self.assertEqual(other.verify_account(self.profile, self.a, None), first)

    def test_competing_change_during_chooser_never_overwrites_same_profile(self):
        self.bind(self.a, "A")
        other = AutomationEngine(self.config, self.logger)

        def choose(*_):
            other.verify_account(self.profile, self.b, lambda *_: "B")
            return "C"

        with self.assertRaisesRegex(ValueError, "绑定已变化"):
            self.engine.verify_account(self.profile, AccountIdentity("C"), choose, manual=True)
        self.assertEqual(AutomationEngine(self.config, self.logger).account_label(self.profile), "B")

    def test_simultaneous_writes_merge_different_profiles_and_display_names(self):
        barrier = threading.Barrier(2)
        bindings_path = self.root / "account-bindings.json"
        names_path = self.root / "profile-names.json"

        def register(name):
            directory = self.root / name
            bindings = AccountBindings(bindings_path)
            names = ProfileNames(names_path)

            def choose(*_):
                barrier.wait(timeout=5)
                return name

            bindings.resolve(directory, AccountIdentity(name), choose, False, manual=True)
            names.set(directory, name)

        with ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(register, ("A", "B")))
        for name in ("A", "B"):
            self.assertEqual(AccountBindings(bindings_path).active_label(self.root / name), name)
            self.assertEqual(ProfileNames(names_path).get(self.root / name), name)

    def test_existing_record_cannot_be_selected_for_another_known_identity(self):
        key, _ = self.bind(self.a, "A")
        with self.assertRaisesRegex(ValueError, "其他账号"):
            self.bind(self.b, "A")
        self.assertEqual(self.engine.account_key(self.profile), key)
        self.assertIn(self.profile, self.engine.identity_pending)

    def test_legacy_data_requires_explicit_ownership_even_with_matching_display_name(self):
        legacy_key = profile_key(self.profile)
        self.engine.state_store.record_search(9)
        self.config.profile_tokens[legacy_key] = "legacy-fixture"
        self.config.profile_account_names[legacy_key] = self.b.display_name
        fresh, choose = self.bind(self.b, "B")
        self.assertIn(LEGACY_LABEL, choose.call_args.args[1].labels)
        self.assertNotEqual(fresh, legacy_key)
        self.assertNotIn(fresh, self.config.profile_tokens)
        self.assertEqual(self.engine.state_for_profile(self.profile).searches_done(), 0)
        self.assertEqual(self.bind(self.a, LEGACY_LABEL)[0], legacy_key)
        self.assertEqual(self.engine.state_for_profile(self.profile).searches_done(), 9)

    def test_failed_binding_write_preserves_original_owner_and_pending_state(self):
        first, _ = self.bind(self.a, "A")
        with patch.object(Path, "replace", side_effect=OSError("fixture write failure")):
            with self.assertRaises(OSError):
                self.bind(self.b, "B")
        self.assertEqual(self.engine.account_key(self.profile), first)
        self.assertIn(self.profile, self.engine.identity_pending)
        reopened = AutomationEngine(self.config, self.logger)
        self.assertEqual(reopened.account_key(self.profile), first)

    def test_cancelled_switch_at_run_entry_never_records_against_previous_owner(self):
        self.bind(self.a, "A")
        original = self.engine.state_for_profile(self.profile)
        original.record_run(saved_result(60))
        known_summary = original.last_run
        self.engine.identity_callback = Mock(return_value=None)
        with patch("app.engine.BrowserController") as browser, patch("app.engine.RewardsAPI") as api:
            controller = browser.return_value
            controller.check_login.return_value = (True, "offline fixture")
            controller.read_account_identity.return_value = self.b
            self.engine._run_account(Account("fixture", str(self.profile)), 9222)
            controller.search.assert_not_called()
            api.return_value.get_snapshot.assert_not_called()
            controller.shutdown.assert_called_once()
        self.assertIn(self.profile, self.engine.identity_pending)
        self.assertEqual(original.last_run, known_summary)

    def test_launch_and_sign_in_failures_do_not_overwrite_last_verified_run(self):
        self.bind(self.a, "A")
        state = self.engine.state_for_profile(self.profile)
        result = saved_result(60)
        state.record_run(result)
        for failure in ("launch", "sign-in"):
            with self.subTest(failure=failure), patch("app.engine.BrowserController") as browser, \
                    patch.object(self.engine.stop_event, "wait", return_value=False):
                controller = browser.return_value
                if failure == "launch":
                    controller.start.side_effect = OSError("fixture launch failure")
                else:
                    controller.check_login.return_value = False, "fixture signed out"
                self.engine._run_account(Account("fixture", str(self.profile)), 9222)
                controller.read_account_identity.assert_not_called()
                self.assertIn(self.profile, self.engine.identity_pending)
                self.assertEqual(state.last_run, result)
                self.assertEqual(AutomationEngine(self.config, self.logger).state_store.last_run, result)

    def test_only_unambiguous_explicit_current_account_email_is_accepted(self):
        controller = BrowserController(self.logger, profile_dir=str(self.profile))
        page = Mock(url="https://rewards.bing.com/")
        with patch.object(controller, "read_account_name", return_value="nickname@example.test"):
            for text, expected in (
                (["A@example.test", "a@example.test"], self.a.email),
                (["a@example.test", "b@example.test"], ""),
                ([], ""),
                (["同名", "a***@example.test", "a…b@example.test"], ""),
            ):
                page.locator.return_value.all_inner_texts.return_value = text
                self.assertEqual(controller.read_account_identity(page).email, expected)
                page.locator.assert_called_with("#mectrl_currentAccount_secondary:visible")
            page.url = "https://fixture.invalid/"
            page.locator.reset_mock()
            self.assertEqual(controller.read_account_identity(page), AccountIdentity("nickname@example.test"))
            page.locator.assert_not_called()
