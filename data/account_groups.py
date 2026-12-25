from __future__ import annotations

import unicodedata
from typing import Iterable


def _group_name(name: str) -> str:
    value = unicodedata.normalize("NFC", str(name or "").strip())
    if not value or len(value) > 48 or not value.isprintable():
        raise ValueError("Tên nhóm phải có từ 1 đến 48 ký tự, không chứa ký tự điều khiển.")
    if value.casefold() == "tất cả":
        raise ValueError("Tên Tất cả dành riêng cho danh sách mọi nhóm.")
    return value


def _existing_group(conn, name: str) -> str:
    key = _group_name(name).casefold()
    for row in conn.execute("SELECT name FROM render_groups"):
        if row[0].casefold() == key:
            return row[0]
    raise ValueError("Nhóm không tồn tại.")


class AccountGroupsMixin:
    def _init_account_groups(self, cursor):
        cursor.execute("CREATE TABLE IF NOT EXISTS render_groups (name TEXT PRIMARY KEY COLLATE NOCASE NOT NULL)")
        cursor.execute("INSERT OR IGNORE INTO render_groups(name) VALUES ('T1')")
        columns = {row[1] for row in cursor.execute("PRAGMA table_info(tiktok_accounts)")}
        if "render_group" not in columns:
            cursor.execute("ALTER TABLE tiktok_accounts ADD COLUMN render_group TEXT NOT NULL DEFAULT 'T1'")
        else:
            cursor.execute("UPDATE tiktok_accounts SET render_group='T1' WHERE COALESCE(TRIM(render_group), '')=''")
            cursor.execute("INSERT OR IGNORE INTO render_groups(name) SELECT DISTINCT render_group FROM tiktok_accounts")

    def list_render_groups(self) -> list[str]:
        with self.get_connection() as conn:
            return [row[0] for row in conn.execute("SELECT name FROM render_groups ORDER BY name <> 'T1', rowid")]

    def create_render_group(self, name: str) -> str:
        name = _group_name(name)
        with self._write_lock, self.get_connection() as conn:
            if any(row[0].casefold() == name.casefold() for row in conn.execute("SELECT name FROM render_groups")):
                raise ValueError("Tên nhóm đã tồn tại.")
            conn.execute("INSERT INTO render_groups(name) VALUES (?)", (name,))
        return name

    def rename_render_group(self, old: str, new: str) -> str:
        new = _group_name(new)
        with self._write_lock, self.get_connection() as conn:
            old = _existing_group(conn, old)
            if old == "T1":
                raise ValueError("Không thể đổi tên nhóm mặc định T1.")
            if any(row[0] != old and row[0].casefold() == new.casefold() for row in conn.execute("SELECT name FROM render_groups")):
                raise ValueError("Tên nhóm đã tồn tại.")
            conn.execute("UPDATE render_groups SET name=? WHERE name=?", (new, old))
            conn.execute("UPDATE tiktok_accounts SET render_group=? WHERE render_group=?", (new, old))
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='render_sessions'").fetchone():
                conn.execute("UPDATE render_sessions SET group_name=? WHERE group_name=?", (new, old))
        return new

    def delete_render_group(self, name: str) -> int:
        with self._write_lock, self.get_connection() as conn:
            name = _existing_group(conn, name)
            if name == "T1":
                raise ValueError("Không thể xóa nhóm mặc định T1.")
            moved = conn.execute("UPDATE tiktok_accounts SET render_group='T1' WHERE render_group=?", (name,))
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='render_sessions'").fetchone():
                conn.execute("DELETE FROM render_sessions WHERE group_name=?", (name,))
            conn.execute("DELETE FROM render_groups WHERE name=?", (name,))
            return moved.rowcount

    def assign_render_group(self, account_ids: Iterable[int], name: str) -> int:
        ids = {int(account_id) for account_id in account_ids}
        with self._write_lock, self.get_connection() as conn:
            name = _existing_group(conn, name)
            updated = conn.executemany(
                "UPDATE tiktok_accounts SET render_group=? WHERE id=?",
                ((name, account_id) for account_id in ids),
            )
            return updated.rowcount
