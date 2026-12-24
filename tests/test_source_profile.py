import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from data.db_manager import DatabaseManager


class TestSourceProfile(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = DatabaseManager(Path(folder.name) / "profiles.db")
        self.addCleanup(self.database.release_owner_lock)
        self.channel = self.database.upsert_youtube_channel("https://www.youtube.com/@France", country_code="FR")
        self.names = {"uuid-1": "US-1-1", "uuid-2": "US-2-1"}
        service = patch("core.gpm_service.gpm_service")
        self.gpm = service.start()
        self.addCleanup(service.stop)
        self.gpm.list_profiles.side_effect = lambda **kwargs: [
            {"id": key, "name": value} for key, value in self.names.items()
        ]
        self.gpm.rename_profile.side_effect = self.rename
        self.gpm.verify_profile_name.side_effect = lambda key, expected: {
            "verified": self.names[key] == expected, "actual_name": self.names[key],
        }

    def rename(self, profile_id, name, verify):
        self.assertTrue(verify)
        self.names[profile_id] = name
        return {"success": True, "verified": True}

    def add(self, note="US-1-1", profile_id="uuid-1", **kwargs):
        return self.database.add_tiktok_account(
            phone_note=kwargs.pop("phone_note", note), gpm_note=note, gpm_id=profile_id,
            pinned_vpn_slug="us-old", last_vpn_slug="us-last", **kwargs,
        )

    def test_existing_link_country_wins_and_uuid_is_preserved(self):
        account_id = self.add()
        result = self.database.assign_new_youtube_url_to_account(account_id, "https://www.youtube.com/@France", country_code="US")
        self.assertEqual(result["channel"]["country_code"], "FR")
        row = self.database.get_tiktok_account(account_id)
        self.assertEqual((row["gpm_note"], row["phone_note"], row["country_code"]), ("FR-1-1", "FR-1-1", "FR"))
        self.assertEqual((row["gpm_id"], row["pinned_vpn_slug"], row["last_vpn_slug"]), ("uuid-1", "", ""))
        self.assertEqual(self.names["uuid-1"], "FR-1-1")
        self.database.assign_youtube_channel_to_account(account_id, self.channel)
        self.database.assign_youtube_channel_to_account(account_id, None)
        self.gpm.rename_profile.assert_called_once_with("uuid-1", "FR-1-1", verify=True)

    def test_initial_assignment_resolves_name_and_preserves_custom_phone(self):
        account_id = self.add(profile_id="US-1-1", phone_note="Máy 01", youtube_channel_id=self.channel)
        row = self.database.get_tiktok_account(account_id)
        self.assertEqual((row["gpm_id"], row["gpm_note"], row["phone_note"]), ("uuid-1", "FR-1-1", "Máy 01"))

    def test_same_country_keeps_binding_and_does_not_require_gpm(self):
        channel = self.database.upsert_youtube_channel("https://www.youtube.com/@USA", country_code="US")
        account_id = self.add(youtube_channel_id=channel)
        self.assertEqual(self.database.get_tiktok_account(account_id)["pinned_vpn_slug"], "us-old")
        self.gpm.list_profiles.assert_not_called()

    def test_local_and_remote_collisions_roll_back(self):
        account_id = self.add()
        collision = self.add("FR-1-1", "uuid-3")
        with self.assertRaisesRegex(ValueError, "AutoTT"):
            self.database.assign_youtube_channel_to_account(account_id, self.channel)
        self.gpm.list_profiles.assert_not_called()
        self.database.delete_tiktok_account(collision)
        self.names["uuid-3"] = "fr-1-1"
        with self.assertRaisesRegex(ValueError, "GPM"):
            self.database.assign_youtube_channel_to_account(account_id, self.channel)
        self.gpm.rename_profile.assert_not_called()
        self.assertIsNone(self.database.get_tiktok_account(account_id)["youtube_channel_id"])
        self.assertEqual(self.database.get_youtube_channel(self.channel)["pool_status"], "reserve")

    def test_second_failure_restores_first_profile_and_history(self):
        accounts = [self.add(), self.add("US-2-1", "uuid-2")]
        original = self.names.copy()

        def fail_second(profile_id, name, verify):
            if name == "FR-2-1":
                return {"success": True, "verified": False, "message": "unverified"}
            return self.rename(profile_id, name, verify)

        self.gpm.rename_profile.side_effect = fail_second
        with self.assertRaisesRegex(RuntimeError, "unverified"):
            self.database.batch_assign_account_source(accounts, self.channel)
        self.assertEqual(self.names, original)
        for account_id in accounts:
            row = self.database.get_tiktok_account(account_id)
            self.assertIsNone(row["youtube_channel_id"])
            self.assertEqual(row["country_code"], "US")
            self.assertEqual(self.database.get_account_channel_history(account_id), [])

    def test_wrong_id_or_offline_does_not_create_account(self):
        with self.assertRaisesRegex(RuntimeError, "không khớp"):
            self.add(profile_id="uuid-2", youtube_channel_id=self.channel)
        self.gpm.list_profiles.side_effect = RuntimeError("offline")
        with self.assertRaisesRegex(RuntimeError, "offline"):
            self.add(youtube_channel_id=self.channel)
        self.assertEqual(self.database.get_all_tiktok_accounts(), [])
        self.gpm.rename_profile.assert_not_called()

    def test_active_job_prevents_change(self):
        account_id = self.add()
        self.database.reserve_video_job(account_id, "US-1-1", self.channel, {"video_id": "sample"})
        with self.assertRaisesRegex(ValueError, "chờ Up"):
            self.database.assign_youtube_channel_to_account(account_id, self.channel)
        self.gpm.list_profiles.assert_not_called()

    def test_editor_swap_and_return_to_original_country(self):
        channel = self.database.upsert_youtube_channel("https://www.youtube.com/@USA", country_code="US")
        account_id = self.add(youtube_channel_id=channel)
        self.database.update_tiktok_account(account_id, youtube_channel_id=self.channel, country_code="US")
        self.assertEqual(self.database.find_account_by_note("FR-1-1")["id"], account_id)
        self.assertIsNone(self.database.find_account_by_note("US-1-1"))
        self.database.assign_youtube_channel_to_account(account_id, channel)
        self.assertEqual(self.names["uuid-1"], "US-1-1")
        self.assertEqual(self.database.get_tiktok_account(account_id)["source_change_count"], 2)

    def test_random_rejects_foreign_channel_even_with_stale_selection(self):
        account_id = self.add()
        with self.assertRaisesRegex(ValueError, "US"):
            self.database.assign_youtube_channel_to_account(account_id, self.channel, reason="random_youtube_source")
        self.assertFalse(self.database.swap_account_to_reserve_channel(account_id)["success"])
        self.assertEqual(self.database.get_account_channel_history(account_id), [])
        self.gpm.list_profiles.assert_not_called()

    @patch("core.vpn_manager.load_country_map", return_value={"US": [], "FR": []})
    def test_manual_country_then_random_mixed_batch(self, country_map):
        from ui.tab_accounts import TabAccounts, QMessageBox

        old = self.database.upsert_youtube_channel("https://www.youtube.com/@USA", country_code="US")
        account_id = self.add(youtube_channel_id=old)
        second_id = self.add("US-2-1", "uuid-2")
        self.database.upsert_youtube_channel("https://www.youtube.com/@UK", country_code="UK")
        view = Mock()
        with (
            patch("ui.tab_accounts.db_manager", self.database),
            patch("ui.tab_accounts.load_country_map", country_map),
            patch("ui.tab_accounts.QInputDialog.getItem", return_value=("FR", True)) as picker,
            patch.object(QMessageBox, "question", return_value=QMessageBox.Yes),
            patch.object(QMessageBox, "information") as info,
        ):
            TabAccounts._change_account_country(view, self.database.get_tiktok_account(account_id))
            self.assertEqual(picker.call_args.args[3], ["FR", "US"])
            row = self.database.get_tiktok_account(account_id)
            self.assertEqual((row["group_country_code"], row["gpm_note"], row["phone_note"]), ("FR", "FR-1-1", "FR-1-1"))
            self.assertEqual((row["youtube_channel_id"], row["last_youtube_channel_id"]), (None, old))
            self.assertEqual((row["pinned_vpn_slug"], row["last_vpn_slug"]), ("", ""))
            self.assertEqual(self.names["uuid-1"], "FR-1-1")
            view._get_checked_accounts.return_value = self.database.get_backup_accounts()
            TabAccounts.on_random_assign_youtube(view)
            self.assertEqual(self.database.get_tiktok_account(account_id)["youtube_channel_id"], self.channel)
            self.assertEqual(self.database.get_tiktok_account(second_id)["youtube_channel_id"], old)
            view._get_checked_accounts.return_value = self.database.get_active_accounts()
            TabAccounts.on_random_assign_youtube(view)
            self.assertIn("0/2", info.call_args.args[2])
            self.assertIn("[FR]", info.call_args.args[2])
            self.assertIn("[US]", info.call_args.args[2])
            self.gpm.rename_profile.assert_called_once_with("uuid-1", "FR-1-1", verify=True)

    @patch("core.vpn_manager.load_country_map", return_value={"FR": []})
    def test_country_failure_preserves_old_source(self, country_map):
        old = self.database.upsert_youtube_channel("https://www.youtube.com/@USA", country_code="US")
        account_id = self.add(youtube_channel_id=old)
        with self.assertRaisesRegex(ValueError, "QG & VPN"):
            self.database.change_account_country(account_id, "UK")
        self.gpm.list_profiles.side_effect = RuntimeError("offline")
        with self.assertRaisesRegex(RuntimeError, "offline"):
            self.database.change_account_country(account_id, "FR")
        row = self.database.get_tiktok_account(account_id)
        self.assertEqual((row["country_code"], row["gpm_note"], row["youtube_channel_id"]), ("US", "US-1-1", old))
        self.assertEqual(self.database.get_youtube_channel(old)["pool_status"], "assigned")
        self.assertTrue(self.database.get_account_channel_history(account_id)[0]["is_active"])

    @patch("core.source_profile.time.sleep")
    def test_stale_gpm_list_rolls_back_after_detail_success(self, sleep):
        account_id = self.add()
        self.gpm.list_profiles.return_value = [{"id": "uuid-1", "name": "US-1-1"}]
        self.gpm.list_profiles.side_effect = None
        with self.assertRaisesRegex(RuntimeError, "Danh sách GPM chưa xác nhận"):
            self.database.assign_youtube_channel_to_account(account_id, self.channel)
        self.assertEqual(sleep.call_count, 5)
        self.assertEqual(self.names["uuid-1"], "US-1-1")
        self.assertEqual(self.database.get_tiktok_account(account_id)["gpm_note"], "US-1-1")
        self.assertIsNone(self.database.get_tiktok_account(account_id)["youtube_channel_id"])

    def test_manual_check_reports_mismatch_without_renaming(self):
        from ui.tab_accounts import TabAccounts, QMessageBox

        account_id = self.add()
        self.names["uuid-1"] = "FR-1-1"
        with (
            patch("ui.tab_accounts.db_manager", self.database),
            patch("ui.tab_accounts.gpm_service.verify_profile_name", return_value={"verified": False, "message": "Tên khác"}),
            patch.object(QMessageBox, "warning") as warning,
        ):
            TabAccounts._check_gpm_name(Mock(), account_id)
            self.assertIn("FR-1-1", warning.call_args.args[2])
            self.assertIn("US-1-1", warning.call_args.args[2])
            self.gpm.rename_profile.assert_not_called()

    @patch("core.gpm_service.time.sleep")
    def test_gpm_client_reads_back_new_name_by_id(self, sleep):
        from core.gpm_service import GPMService

        service = GPMService(base_url="http://localhost:19995")
        listing = Mock(status_code=200)
        listing.json.return_value = {"data": [{"id": "uuid-1", "name": "US-1-1"}], "pagination": {"total_page": 1}}
        verified = Mock(status_code=200)
        verified.json.return_value = {"data": {"id": "uuid-1", "name": "FR-1-1"}}
        stale = Mock(status_code=200)
        stale.json.return_value = {"data": {"id": "uuid-1", "name": "US-1-1"}}
        refreshed = Mock(status_code=200)
        refreshed.json.return_value = {"data": [{"id": "uuid-1", "name": "FR-1-1"}], "pagination": {"total_page": 1}}
        with (
            patch("core.gpm_service.gpm_service", service),
            patch.object(service, "ensure_gpm_running", return_value=(True, service.base_url)),
            patch("core.gpm_service.requests.get", side_effect=[listing, stale, verified, listing, refreshed]) as get,
            patch("core.gpm_service.requests.post", return_value=Mock(status_code=200)) as post,
        ):
            self.add(youtube_channel_id=self.channel)
            self.assertEqual(sleep.call_count, 2)
            self.assertEqual(post.call_count, 1)
            self.assertEqual(post.call_args.args[0], service.base_url + "/api/v3/profiles/update/uuid-1")
            self.assertEqual(post.call_args.kwargs["json"], {"profile_name": "FR-1-1"})
            self.assertEqual(get.call_args_list[1].args[0], service.base_url + "/api/v3/profiles/uuid-1")
            self.assertEqual(get.call_args.args[0], service.base_url + "/api/v3/profiles")
