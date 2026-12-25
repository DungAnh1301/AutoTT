from __future__ import annotations

import os
import sqlite3
from typing import Iterable


_STATUSES = {"pending", "running", "ready", "uploading", "failed", "done"}


def _folder_key(folder) -> str:
    return os.path.normcase(os.path.abspath(folder)) if folder else ""


class RenderSessionsMixin:
    @staticmethod
    def _init_render_sessions(cursor: sqlite3.Cursor):
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS render_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                auto_upload INTEGER NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS render_session_items (
                session_id INTEGER NOT NULL REFERENCES render_sessions(id) ON DELETE CASCADE,
                account_id INTEGER NOT NULL,
                position INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                job_id INTEGER REFERENCES video_jobs(id) ON DELETE SET NULL,
                output_folder TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (session_id, account_id)
            )
        """)

    def create_render_session(self, group_name: str, account_ids: Iterable[int], auto_upload: bool) -> int:
        group_name = group_name.strip()
        accounts = dict.fromkeys(int(account_id) for account_id in account_ids)
        with self._write_lock, self.get_connection() as conn:
            conn.execute("DELETE FROM render_sessions WHERE group_name = ?", (group_name,))
            cursor = conn.execute(
                "INSERT INTO render_sessions (group_name, auto_upload) VALUES (?, ?)",
                (group_name, int(bool(auto_upload))),
            )
            session_id = int(cursor.lastrowid)
            conn.executemany(
                "INSERT INTO render_session_items (session_id, account_id, position) VALUES (?, ?, ?)",
                ((session_id, account_id, position) for position, account_id in enumerate(accounts)),
            )
            return session_id

    def get_render_session(self, group_name: str) -> dict | None:
        return self._read_render_session(group_name=group_name.strip())

    def get_render_session_done_ids(self, session_id: int) -> set[int]:
        session = self._read_render_session(session_id=session_id)
        if not session:
            return set()
        return {account_id for account_id, status in session["items"].items() if status == "done"}

    def get_render_session_terminal_ids(self, session_id: int) -> set[int]:
        with self.get_connection() as conn:
            return {row[0] for row in conn.execute(
                "SELECT account_id FROM render_session_items WHERE session_id = ? AND status IN ('done', 'failed')",
                (session_id,),
            )}

    def _read_render_session(self, *, group_name=None, session_id=None) -> dict | None:
        with self._write_lock, self.get_connection() as conn:
            session = conn.execute(
                "SELECT * FROM render_sessions WHERE group_name = ? OR id = ?", (group_name, session_id)
            ).fetchone()
            if session is None:
                return None
            session_id = session["id"]
            auto_upload = bool(session["auto_upload"])
            rows = conn.execute("""
                SELECT item.account_id, item.status, item.output_folder,
                       job.state, job.output_folder AS job_folder
                FROM render_session_items item
                LEFT JOIN video_jobs job ON job.id = item.job_id AND job.account_id = item.account_id
                WHERE item.session_id = ? ORDER BY item.position
            """, (session_id,)).fetchall()
            items, folders = {}, {}
            for row in rows:
                account_id = row["account_id"]
                status = row["status"]
                folder = row["output_folder"]
                if row["state"] == "COMPLETED" or (not auto_upload and row["state"] == "READY"):
                    status = "done"
                elif status != "done" and row["state"] in ("READY", "UPLOADING"):
                    folder = folder or row["job_folder"] or ""
                    if status in ("pending", "running"):
                        status = "ready"
                if status != row["status"] or folder != row["output_folder"]:
                    conn.execute("""
                        UPDATE render_session_items SET status = ?, output_folder = ?
                        WHERE session_id = ? AND account_id = ? AND status = ?
                    """, (status, folder or "", session_id, account_id, row["status"]))
                items[account_id] = status
                if folder and status != "done":
                    folders[account_id] = folder
            return {"id": session_id, "group_name": session["group_name"], "auto_upload": auto_upload,
                    "items": items, "folders": folders}

    def bind_render_session_job(self, session_id: int, account_id: int, job_id: int) -> bool:
        with self._write_lock, self.get_connection() as conn:
            cursor = conn.execute("""
                UPDATE render_session_items SET job_id = ?
                WHERE session_id = ? AND account_id = ? AND status != 'done'
                  AND EXISTS (SELECT 1 FROM video_jobs WHERE id = ? AND account_id = ?)
                  AND (job_id = ? OR (output_folder = '' AND (
                      job_id IS NULL OR EXISTS (
                          SELECT 1 FROM video_jobs WHERE id = render_session_items.job_id AND state = 'FAILED'
                      )
                  )))
            """, (job_id, session_id, account_id, job_id, account_id, job_id))
            return cursor.rowcount > 0

    @staticmethod
    def _set_render_status(conn, session_id, account_id, status, job_id=None, folder=None) -> bool:
        if status not in _STATUSES:
            return False
        cursor = conn.execute("""
            UPDATE render_session_items
            SET status = ?, job_id = COALESCE(?, job_id), output_folder = COALESCE(?, output_folder)
            WHERE session_id = ? AND account_id = ?
              AND (status != 'done' OR ? = 'done')
              AND (status != 'uploading' OR ? NOT IN ('ready', 'running', 'pending'))
              AND (status != 'ready' OR ? != 'running')
              AND (status != 'failed' OR ? NOT IN ('running', 'ready'))
        """, (status, job_id, folder, session_id, account_id, status, status, status, status))
        return cursor.rowcount > 0

    def set_render_session_status(self, session_id: int, account_id: int, status: str) -> bool:
        with self._write_lock, self.get_connection() as conn:
            return self._set_render_status(conn, session_id, account_id, status)

    def render_session_upload_matches(self, session_id: int, account_id: int, folder) -> bool:
        if not folder:
            return False
        with self.get_connection() as conn:
            row = conn.execute("""
                SELECT output_folder FROM render_session_items
                WHERE session_id = ? AND account_id = ? AND status = 'uploading'
            """, (session_id, account_id)).fetchone()
            return row is not None and _folder_key(row["output_folder"]) == _folder_key(folder)

    def mark_render_folder_status(self, session_id: int, account_id: int, folder, status: str) -> bool:
        if not folder or status not in ("ready", "uploading", "failed", "done"):
            return False
        path = os.path.abspath(folder)
        with self._write_lock, self.get_connection() as conn:
            item = conn.execute("""
                SELECT item.job_id, item.output_folder, job.output_folder AS job_folder, session.auto_upload
                FROM render_session_items item JOIN render_sessions session ON session.id = item.session_id
                LEFT JOIN video_jobs job ON job.id = item.job_id AND job.account_id = item.account_id
                WHERE item.session_id = ? AND item.account_id = ?
            """, (session_id, account_id)).fetchone()
            if item is None:
                return False
            job_id = item["job_id"]
            expected = item["output_folder"] or item["job_folder"]
            if expected:
                if _folder_key(expected) != _folder_key(path):
                    return False
            elif job_id or status == "failed" or (status == "done" and item["auto_upload"]):
                return False
            else:
                job = conn.execute("""
                    SELECT id, account_id, state FROM video_jobs
                    WHERE output_folder = ? COLLATE NOCASE ORDER BY id DESC LIMIT 1
                """, (path,)).fetchone()
                if job:
                    if job["account_id"] != account_id or job["state"] not in ("READY", "UPLOADING", "RENDERING"):
                        return False
                    job_id = job["id"]
            if status == "ready" and not item["auto_upload"]:
                status = "done"
            return self._set_render_status(conn, session_id, account_id, status, job_id, path)
