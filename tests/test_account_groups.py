import os
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from data.account_groups import AccountGroupsMixin


class MemoryGroups(AccountGroupsMixin):
    def __init__(self):
        self._write_lock = threading.RLock()
        self.connection = sqlite3.connect(":memory:")
        self.connection.execute("CREATE TABLE tiktok_accounts (id INTEGER PRIMARY KEY, gpm_note TEXT)")
        self.connection.executemany("INSERT INTO tiktok_accounts VALUES (?, ?)", [(1, "US-1"), (2, "FR-2"), (3, "US-3")])
        self._init_account_groups(self.connection.cursor())
        self.connection.commit()

    def get_connection(self):
        return self.connection


class TestAccountGroups(unittest.TestCase):
    def setUp(self):
        self.groups = MemoryGroups()
        self.conn = self.groups.connection
        self.addCleanup(self.conn.close)

    def rows(self):
        return self.conn.execute("SELECT gpm_note, render_group FROM tiktok_accounts ORDER BY id").fetchall()

    def test_migration_defaults_and_repeated_startup_preserve_assignments(self):
        self.assertEqual(self.groups.list_render_groups(), ["T1"])
        self.groups.create_render_group(" T2 ")
        self.assertEqual(self.groups.assign_render_group([1, 3, 1], "t2"), 2)
        self.conn.execute("INSERT INTO tiktok_accounts(gpm_note) VALUES ('US-4')")
        self.groups._init_account_groups(self.conn.cursor())
        self.assertEqual(self.groups.list_render_groups(), ["T1", "T2"])
        self.assertEqual(self.rows(), [("US-1", "T2"), ("FR-2", "T1"), ("US-3", "T2"), ("US-4", "T1")])

    def test_rename_and_delete_keep_accounts_and_other_sessions(self):
        self.conn.execute("CREATE TABLE render_sessions (group_name TEXT UNIQUE)")
        self.conn.executemany("INSERT INTO render_sessions VALUES (?)", [("",), ("T1",), ("T2",)])
        self.groups.create_render_group("T2")
        self.groups.assign_render_group([1, 2], "T2")
        self.groups.rename_render_group("T2", "Ca đêm")
        self.assertEqual(self.rows(), [("US-1", "Ca đêm"), ("FR-2", "Ca đêm"), ("US-3", "T1")])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM render_sessions WHERE group_name='Ca đêm'").fetchone()[0], 1)
        self.assertEqual(self.groups.delete_render_group("CA ĐÊM"), 2)
        self.assertEqual(self.groups.list_render_groups(), ["T1"])
        self.assertEqual(self.rows(), [("US-1", "T1"), ("FR-2", "T1"), ("US-3", "T1")])
        self.assertEqual(self.conn.execute("SELECT group_name FROM render_sessions ORDER BY group_name").fetchall(), [("",), ("T1",)])

    def test_reject_invalid_names_and_protect_default_group(self):
        self.groups.create_render_group("Tổ 2")
        for name in (" ", "t1", " TỔ 2 ", "TẤT CẢ", "line\nbreak", "X" * 49):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.groups.create_render_group(name)
        with self.assertRaises(ValueError):
            self.groups.rename_render_group(" t1 ", "T3")
        with self.assertRaises(ValueError):
            self.groups.delete_render_group("t1")
        with self.assertRaises(ValueError):
            self.groups.rename_render_group("Tổ 2", "T1")
        with self.assertRaises(ValueError):
            self.groups.assign_render_group([1], "Missing")
        self.assertEqual(self.groups.list_render_groups(), ["T1", "Tổ 2"])
        self.assertEqual(self.rows()[0], ("US-1", "T1"))

    def test_rename_rolls_back_if_session_conflicts(self):
        self.conn.execute("CREATE TABLE render_sessions (group_name TEXT UNIQUE)")
        self.conn.executemany("INSERT INTO render_sessions VALUES (?)", [("T2",), ("T3",)])
        self.groups.create_render_group("T2")
        self.groups.assign_render_group([1], "T2")
        with self.assertRaises(sqlite3.IntegrityError):
            self.groups.rename_render_group("T2", "T3")
        self.assertEqual(self.groups.list_render_groups(), ["T1", "T2"])
        self.assertEqual(self.rows()[0], ("US-1", "T2"))


class TestAccountGroupsUI(unittest.TestCase):
    def test_context_menu_assigns_checked_rows_and_protects_running_session(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QMenu, QMessageBox
        from config import settings

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with patch.object(settings, "DB_PATH", root / "bootstrap.db"), patch.object(settings, "BACKUPS_DIR", root / "backups"):
            from data.db_manager import DatabaseManager, db_manager
            from ui import tab_accounts
        if Path(db_manager.db_path) == root / "bootstrap.db":
            self.addCleanup(db_manager.release_owner_lock)
            self.addCleanup(db_manager.close_thread_connection)
        database = DatabaseManager(root / "groups.db")
        self.addCleanup(database.release_owner_lock)
        ids = [database.add_tiktok_account(f"US-{number}", f"test-{number}") for number in range(3)]
        database.create_render_group("T2")
        app = QApplication.instance() or QApplication([])
        self.enterContext(patch.object(tab_accounts, "db_manager", database))
        warning = self.enterContext(patch.object(QMessageBox, "warning"))
        confirm = self.enterContext(patch.object(QMessageBox, "question", return_value=QMessageBox.Yes))
        tab = tab_accounts.TabAccounts()
        self.addCleanup(app.processEvents)
        self.addCleanup(tab.deleteLater)
        self.addCleanup(tab.close)
        changed = Mock()
        tab.accounts_updated_signal.connect(changed)
        for table in (tab.tbl_op, tab.tbl_bk):
            header = table.horizontalHeader()
            self.assertEqual(header.logicalIndex(2), 15)
            self.assertEqual(header.logicalIndex(10), 13)
            for column, label in ((1, "Mã Note"), (2, "Cụm VPN"), (11, "Đổi YT"), (12, "GPM"), (15, "Nhóm")):
                self.assertEqual(table.horizontalHeaderItem(column).text(), label)

        tab._switch_pool_view(1)
        table = tab.tbl_bk
        table.sortItems(1, Qt.DescendingOrder)
        for row in range(table.rowCount()):
            checkbox = table.item(row, 0)
            if checkbox.data(Qt.UserRole)["id"] in ids[:2]:
                checkbox.setCheckState(Qt.Checked)

        def group_menu():
            menu = QMenu(tab)
            row = next(index for index in range(table.rowCount()) if table.item(index, 0).checkState() == Qt.Checked)
            tab._add_group_menu(menu, table, row)
            return menu.actions()[0].menu()

        def action(menu, title):
            return next(item for item in menu.actions() if item.text() == title)

        action(group_menu(), "T2").trigger()
        self.assertEqual([database.get_tiktok_account(account_id)["render_group"] for account_id in ids], ["T2", "T2", "T1"])
        self.assertEqual({account["id"] for account in tab._get_checked_accounts()}, set(ids[:2]))
        session = database.create_render_session("T2", ids[:2], auto_upload=True)
        with patch.object(tab, "_has_active_jobs", return_value=True, create=True):
            action(action(group_menu(), "Xóa nhóm").menu(), "T2").trigger()
        warning.assert_called_once()
        confirm.assert_not_called()
        self.assertEqual(database.get_render_session("T2")["id"], session)
        with patch.object(tab_accounts.QInputDialog, "getText", return_value=("Ca đêm", True)):
            action(action(group_menu(), "Đổi tên nhóm").menu(), "T2").trigger()
        self.assertEqual(database.get_render_session("Ca đêm")["id"], session)
        self.assertEqual([table.item(row, 15).text() for row in range(3)].count("Ca đêm"), 2)
        action(action(group_menu(), "Xóa nhóm").menu(), "Ca đêm").trigger()
        self.assertIn("tiến độ phiên", confirm.call_args.args[2])
        self.assertIsNone(database.get_render_session("Ca đêm"))
        self.assertEqual([database.get_tiktok_account(account_id)["render_group"] for account_id in ids], ["T1"] * 3)
        self.assertEqual(changed.call_count, 3)
