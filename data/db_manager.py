# -*- coding: utf-8 -*-
"""
Unified SQLite Database Manager for AutoTT (`data/autott.db`).
Combines:
- High-speed WAL + Persistent Thread-Local Connections + Sticky VPN + TikTok Account Lifecycle (from Tool_up_xao)
- YouTube Channel Management + Hot Channel Swap + Reserve Pool + Video Catalog Cache + Ironclad Deduplication (from Mercedes_short_deno)
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from config.settings import AVATARS_DIR, BACKUPS_DIR, DB_PATH, load_app_settings
from core.source_service import extract_country_from_note, get_country_flag, normalize_youtube_input
from core.source_profile import rename_source_profiles, source_note
from data.account_groups import AccountGroupsMixin
from data.render_sessions import RenderSessionsMixin

_MAIN_DB_RESOLVED = str(Path(DB_PATH).resolve()).lower()


class DatabaseManager(AccountGroupsMixin, RenderSessionsMixin):
    def __init__(self, db_path: Optional[str | Path] = None):
        self.db_path = str(db_path or DB_PATH)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._resolved_path = str(Path(self.db_path).resolve()).lower()
        self._use_persistent_tls = self._resolved_path == _MAIN_DB_RESOLVED
        self._tls = threading.local()
        self._profile_changes = {}
        self._write_lock = threading.RLock()
        self._owner_lock_fh = None
        self._owns_db_lock = self._try_acquire_db_owner_lock()
        self.init_db()
        if self._use_persistent_tls:
            if self._owns_db_lock:
                self.recover_orphan_jobs()
                self.auto_daily_backup()

    def _try_acquire_db_owner_lock(self) -> bool:
        """Giữ khóa OS-level (Windows Named Mutex / POSIX flock) để chặn phiên 2 dọn nhầm job phiên 1 đang chạy."""
        if os.name == "nt":
            try:
                import ctypes
                import hashlib

                ERROR_ALREADY_EXISTS = 183
                digest = hashlib.sha1(self._resolved_path.encode("utf-8", errors="ignore")).hexdigest()[:20]
                mutex_name = f"Local\\AutoTT_DB_Owner_{digest}"
                handle = ctypes.windll.kernel32.CreateMutexW(None, False, mutex_name)
                if not handle:
                    return False
                if ctypes.windll.kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
                    ctypes.windll.kernel32.CloseHandle(handle)
                    return False
                self._owner_lock_fh = handle
                return True
            except Exception:
                return False

        lock_path = Path(f"{self.db_path}.owner.lock")
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(lock_path, "a+b")
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._owner_lock_fh = fh
            return True
        except Exception:
            try:
                fh.close()  # type: ignore[name-defined]
            except Exception:
                pass
            return False

    def release_owner_lock(self):
        """Giải phóng khóa sở hữu DB (Windows Mutex handle hoặc POSIX lock file)."""
        fh = getattr(self, "_owner_lock_fh", None)
        if fh is None:
            return
        if os.name == "nt":
            try:
                import ctypes
                ctypes.windll.kernel32.CloseHandle(fh)
            except Exception:
                pass
        else:
            try:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                fh.close()
            except Exception:
                pass
        self._owner_lock_fh = None
        self._owns_db_lock = False

    def __del__(self):
        try:
            self.release_owner_lock()
        except Exception:
            pass

    # =========================================================================
    # CONNECTION & TRANSACTION ENGINE
    # =========================================================================

    def _get_or_create_tls_conn(self) -> sqlite3.Connection:
        conn = getattr(self._tls, "conn", None)
        if conn is not None:
            try:
                conn.execute("SELECT 1;")
                return conn
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass
                self._tls.conn = None

        conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 15000;")
        try:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.execute("PRAGMA cache_size = -16000;")
            conn.execute("PRAGMA mmap_size = 67108864;")
            conn.execute("PRAGMA temp_store = MEMORY;")
        except Exception:
            pass
        self._tls.conn = conn
        return conn

    def close_thread_connection(self):
        conn = getattr(self._tls, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self._tls.conn = None

    def _commit(self, conn):
        changes = self._profile_changes.pop(conn, [])
        if changes:
            rename_source_profiles(conn, changes)
        else:
            conn.commit()

    @contextmanager
    def get_connection(self):
        if self._use_persistent_tls:
            conn = self._get_or_create_tls_conn()
            in_nested = bool(getattr(self._tls, "in_tx", False))
            if not in_nested:
                self._tls.in_tx = True
            try:
                yield conn
                if not in_nested:
                    self._commit(conn)
            except Exception:
                if not in_nested:
                    self._profile_changes.pop(conn, None)
                    conn.rollback()
                raise
            finally:
                if not in_nested:
                    self._tls.in_tx = False
        else:
            conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA busy_timeout = 15000;")
            try:
                yield conn
                self._commit(conn)
            except Exception:
                self._profile_changes.pop(conn, None)
                conn.rollback()
                raise
            finally:
                conn.close()

    def init_db(self):
        with self._write_lock, self.get_connection() as conn:
            c = conn.cursor()
            try:
                c.execute("PRAGMA journal_mode = WAL;")
                c.execute("PRAGMA synchronous = NORMAL;")
            except Exception:
                pass

            # 1. countries (Quốc gia & VPN Tag)
            c.execute("""
                CREATE TABLE IF NOT EXISTS countries (
                    code TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    flag TEXT DEFAULT '',
                    vpn_tag TEXT DEFAULT '',
                    is_active INTEGER DEFAULT 1,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)

            # 2. youtube_channels (Danh bạ Kênh YouTube Đang Gắn + Kho Dự Bị)
            c.execute("""
                CREATE TABLE IF NOT EXISTS youtube_channels (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    channel_id TEXT DEFAULT '' COLLATE NOCASE,
                    channel_url TEXT NOT NULL,
                    handle TEXT DEFAULT '' COLLATE NOCASE,
                    name TEXT NOT NULL,
                    avatar_url TEXT DEFAULT '',
                    avatar_path TEXT DEFAULT '',
                    country_code TEXT DEFAULT 'US',
                    filter_mode TEXT DEFAULT 'ONLY_LONG',
                    default_hashtags TEXT DEFAULT '',
                    pool_status TEXT DEFAULT 'reserve',
                    cycle_count INTEGER DEFAULT 0,
                    deep_scan_offset INTEGER DEFAULT 0,
                    total_cached_videos INTEGER DEFAULT 0,
                    is_exhausted INTEGER DEFAULT 0,
                    consecutive_empty_scans INTEGER DEFAULT 0,
                    note TEXT DEFAULT '',
                    last_scanned_at TIMESTAMP,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            c.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS uq_yt_channel_uc
                ON youtube_channels(channel_id)
                WHERE channel_id IS NOT NULL AND TRIM(channel_id) <> '';
            """)
            c.execute("CREATE INDEX IF NOT EXISTS idx_yt_pool_country ON youtube_channels(pool_status, country_code);")

            # 3. tiktok_accounts (Dàn Kênh TikTok & GPM Profile — chuẩn Tool_up_xao)
            c.execute("""
                CREATE TABLE IF NOT EXISTS tiktok_accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    phone_note TEXT DEFAULT '',
                    gpm_note TEXT DEFAULT '',
                    gpm_id TEXT NOT NULL,
                    tiktok_url TEXT DEFAULT '',
                    avatar_path TEXT DEFAULT '',
                    youtube_channel_id INTEGER DEFAULT NULL,
                    last_youtube_channel_id INTEGER DEFAULT NULL,
                    country_code TEXT DEFAULT 'US',
                    cookies TEXT DEFAULT '',
                    followers INTEGER DEFAULT 0,
                    views_7d INTEGER DEFAULT 0,
                    video_count INTEGER DEFAULT 0,
                    prev_followers INTEGER DEFAULT 0,
                    prev_views_7d INTEGER DEFAULT 0,
                    followers_delta INTEGER DEFAULT 0,
                    views_7d_delta INTEGER DEFAULT 0,
                    metrics_baseline_date TEXT DEFAULT '',
                    last_uploaded_date TEXT DEFAULT '',
                    status TEXT DEFAULT 'idle',
                    pinned_vpn_slug TEXT DEFAULT '',
                    last_vpn_slug TEXT DEFAULT '',
                    source_change_count INTEGER DEFAULT 0,
                    source_change_history TEXT DEFAULT '',
                    last_sync TIMESTAMP,
                    updated_at TEXT DEFAULT '',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (youtube_channel_id) REFERENCES youtube_channels(id) ON DELETE SET NULL,
                    FOREIGN KEY (last_youtube_channel_id) REFERENCES youtube_channels(id) ON DELETE SET NULL
                );
            """)
            c.execute("CREATE INDEX IF NOT EXISTS idx_tt_acc_yt ON tiktok_accounts(youtube_channel_id);")
            c.execute("CREATE INDEX IF NOT EXISTS idx_tt_acc_gpm_note ON tiktok_accounts(gpm_note);")
            c.execute("CREATE INDEX IF NOT EXISTS idx_tt_acc_phone_note ON tiktok_accounts(phone_note);")

            # 4. account_channel_links (Lịch sử Gán & Đổi Kênh YouTube — chống gán lại kênh xịt)
            c.execute("""
                CREATE TABLE IF NOT EXISTS account_channel_links (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER NOT NULL,
                    youtube_channel_id INTEGER NOT NULL,
                    is_active INTEGER DEFAULT 1,
                    assigned_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    unassigned_at TIMESTAMP,
                    unassign_reason TEXT DEFAULT '',
                    snapshot_followers INTEGER DEFAULT 0,
                    snapshot_views_7d INTEGER DEFAULT 0,
                    FOREIGN KEY (account_id) REFERENCES tiktok_accounts(id) ON DELETE CASCADE,
                    FOREIGN KEY (youtube_channel_id) REFERENCES youtube_channels(id) ON DELETE CASCADE,
                    UNIQUE(account_id, youtube_channel_id)
                );
            """)
            c.execute("CREATE INDEX IF NOT EXISTS idx_acl_active ON account_channel_links(account_id, is_active);")

            # 5. youtube_videos (Bộ nhớ đệm Catalog Video của từng Kênh YouTube)
            c.execute("""
                CREATE TABLE IF NOT EXISTS youtube_videos (
                    video_id TEXT PRIMARY KEY COLLATE NOCASE,
                    youtube_channel_id INTEGER NOT NULL,
                    title_original TEXT DEFAULT '',
                    duration INTEGER DEFAULT 0,
                    is_short INTEGER DEFAULT 0,
                    upload_date TEXT DEFAULT '',
                    video_url TEXT NOT NULL,
                    thumbnail_url TEXT DEFAULT '',
                    is_excluded INTEGER DEFAULT 0,
                    exclude_reason TEXT DEFAULT '',
                    position_idx INTEGER DEFAULT 0,
                    discovered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (youtube_channel_id) REFERENCES youtube_channels(id) ON DELETE CASCADE
                );
            """)
            c.execute("CREATE INDEX IF NOT EXISTS idx_yv_channel_pos ON youtube_videos(youtube_channel_id, position_idx);")

            # 6. video_jobs (Sổ cái Chống Trùng Vĩnh Viễn & Trạng Thái Render/Upload)
            c.execute("""
                CREATE TABLE IF NOT EXISTS video_jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER DEFAULT NULL,
                    account_note TEXT DEFAULT '',
                    youtube_channel_id INTEGER DEFAULT NULL,
                    video_id TEXT NOT NULL COLLATE NOCASE,
                    video_url TEXT DEFAULT '',
                    title_original TEXT DEFAULT '',
                    title_final TEXT DEFAULT '',
                    hashtags TEXT DEFAULT '',
                    state TEXT NOT NULL DEFAULT 'RESERVED',
                    is_recycled INTEGER DEFAULT 0,
                    raw_path TEXT DEFAULT '',
                    output_folder TEXT DEFAULT '',
                    total_parts INTEGER DEFAULT 0,
                    uploaded_parts INTEGER DEFAULT 0,
                    error_message TEXT DEFAULT '',
                    worker_pid INTEGER DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    completed_at TIMESTAMP,
                    FOREIGN KEY (account_id) REFERENCES tiktok_accounts(id) ON DELETE SET NULL,
                    FOREIGN KEY (youtube_channel_id) REFERENCES youtube_channels(id) ON DELETE SET NULL
                );
            """)
            c.execute("CREATE INDEX IF NOT EXISTS idx_vj_video_id ON video_jobs(video_id);")
            c.execute("CREATE INDEX IF NOT EXISTS idx_vj_acc_vid ON video_jobs(account_id, video_id);")
            c.execute("CREATE INDEX IF NOT EXISTS idx_vj_state ON video_jobs(state);")
            c.execute("CREATE INDEX IF NOT EXISTS idx_vj_note ON video_jobs(account_note);")

            # 7. render_parts (Chi tiết từng Part video thành phẩm)
            c.execute("""
                CREATE TABLE IF NOT EXISTS render_parts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id INTEGER NOT NULL,
                    part_index INTEGER NOT NULL,
                    file_path TEXT NOT NULL,
                    duration REAL DEFAULT 0.0,
                    upload_status TEXT DEFAULT 'pending',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (job_id) REFERENCES video_jobs(id) ON DELETE CASCADE,
                    UNIQUE(job_id, part_index)
                );
            """)

            # 8. app_meta (Metadata hệ thống: mốc backup, migration...)
            c.execute("""
                CREATE TABLE IF NOT EXISTS app_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
            """)

            # 9. Safe auto-migration: AI Niche & Viral Key-Pivot columns
            def _ensure_cols(table: str, cols_spec: List[tuple]):
                existing = {r["name"] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
                for col_name, col_def in cols_spec:
                    if col_name not in existing:
                        c.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def};")

            _ensure_cols("youtube_channels", [
                ("ai_niche", "TEXT DEFAULT ''"),
                ("ai_summary", "TEXT DEFAULT ''"),
                ("ai_keywords", "TEXT DEFAULT ''"),
                ("ai_analyzed_at", "TEXT DEFAULT ''"),
            ])
            _ensure_cols("tiktok_accounts", [
                ("views_30d_checked_at", "TEXT DEFAULT ''"),
                ("studio_views_7d", "INTEGER"),
                ("studio_views_7d_checked_at", "TEXT DEFAULT ''"),
                ("auto_swap_metric", "TEXT DEFAULT ''"),
                ("auto_swap_threshold", "INTEGER DEFAULT 0"),
                ("auto_swap_pending_at", "TEXT DEFAULT ''"),
                ("auto_swap_last_day", "TEXT DEFAULT ''"),
                ("ai_content_fit", "TEXT DEFAULT ''"),
                ("ai_key_suggestions", "TEXT DEFAULT ''"),
                ("ai_analyzed_at", "TEXT DEFAULT ''"),
                ("updated_at", "TEXT DEFAULT ''"),
            ])

            self._init_account_groups(c)
            self._init_render_sessions(c)

        self.seed_default_countries_if_empty()

    # =========================================================================
    # STARTUP RECOVERY & AUTO DAILY BACKUP
    # =========================================================================

    def recover_orphan_jobs(self) -> int:
        """
        Khi mở lại ứng dụng sau khi tắt đột ngột:
        - Chỉ chạy nếu tiến trình hiện tại giữ độc quyền khóa OS .owner.lock của database.
        - Các job đang lỡ dở ở RESERVED / DOWNLOADING / RENDERING (chưa thành phẩm) sẽ được dọn sạch
          để không khóa chết video_id mà chưa được đăng!
        - Các job ở trạng thái READY (đã render đủ Part trong outputs/) và COMPLETED / UNKNOWN được giữ nguyên 100%!
        """
        if not getattr(self, "_owns_db_lock", False):
            return 0
        with self._write_lock, self.get_connection() as conn:
            c = conn.cursor()
            rows = c.execute(
                "SELECT id, raw_path, output_folder FROM video_jobs WHERE state IN ('RESERVED', 'DOWNLOADING', 'RENDERING')"
            ).fetchall()
            if not rows:
                return 0
            for r in rows:
                rp = str(r["raw_path"] or "").strip()
                if rp and os.path.isfile(rp):
                    try:
                        os.remove(rp)
                    except Exception:
                        pass
                out_f = str(r["output_folder"] or "").strip()
                if out_f and os.path.isdir(out_f):
                    try:
                        for tmp_f in Path(out_f).glob(".tmp_*"):
                            tmp_f.unlink(missing_ok=True)
                    except Exception:
                        pass
            ids = [int(r["id"]) for r in rows]
            placeholders = ",".join("?" for _ in ids)
            c.execute(f"DELETE FROM video_jobs WHERE id IN ({placeholders})", ids)
            return len(ids)

    def auto_daily_backup(self, keep_days: int = 7) -> Optional[str]:
        """Sao lưu tự động mỗi ngày 1 bản nén sạch bằng VACUUM INTO (giữ tối đa 7 bản)."""
        today = datetime.now().strftime("%Y-%m-%d")
        try:
            with self.get_connection() as conn:
                row = conn.execute("SELECT value FROM app_meta WHERE key = 'last_backup_date'").fetchone()
                if row and row["value"] == today:
                    return None
            BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
            dst = BACKUPS_DIR / f"autott_backup_{today}.db"
            if dst.exists():
                dst.unlink(missing_ok=True)
            with self._write_lock, self.get_connection() as conn:
                esc_dst = str(dst.resolve()).replace("'", "''")
                conn.execute(f"VACUUM INTO '{esc_dst}';")
                conn.execute(
                    "INSERT INTO app_meta(key, value) VALUES('last_backup_date', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (today,),
                )
            backups = sorted(BACKUPS_DIR.glob("autott_backup_*.db"))
            while len(backups) > max(1, keep_days):
                old = backups.pop(0)
                old.unlink(missing_ok=True)
            return str(dst)
        except Exception:
            return None

    def get_meta(self, key: str, default: str = "") -> str:
        if not key:
            return default
        with self.get_connection() as conn:
            row = conn.execute("SELECT value FROM app_meta WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        if not key:
            return
        with self._write_lock, self.get_connection() as conn:
            conn.execute(
                "INSERT INTO app_meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value or "")),
            )

    # =========================================================================
    # COUNTRIES & VPN TAGS
    # =========================================================================

    @staticmethod
    def code_to_flag(code: str) -> str:
        return get_country_flag(code)

    def seed_default_countries_if_empty(self):
        with self._write_lock, self.get_connection() as conn:
            c = conn.cursor()
            if c.execute("SELECT COUNT(*) FROM countries").fetchone()[0] > 0:
                return
            defaults = [
                ("VN", "Việt Nam", "🇻🇳", "Vietnam"),
                ("US", "Hoa Kỳ (Mỹ)", "🇺🇸", "United States"),
                ("GB", "Vương Quốc Anh", "🇬🇧", "United Kingdom"),
                ("PL", "Ba Lan (PL)", "🇵🇱", "Poland"),
                ("BL", "Ba Lan (Mã BL)", "🇵🇱", "Poland"),
                ("RU", "Nga", "🇷🇺", "Russia"),
                ("DE", "Đức", "🇩🇪", "Germany"),
                ("FR", "Pháp", "🇫🇷", "France"),
                ("ES", "Tây Ban Nha", "🇪🇸", "Spain"),
                ("IT", "Ý", "🇮🇹", "Italy"),
                ("ID", "Indonesia", "🇮🇩", "Indonesia"),
                ("TH", "Thái Lan", "🇹🇭", "Thailand"),
                ("PH", "Philippines", "🇵🇭", "Philippines"),
                ("PK", "Pakistan", "🇵🇰", "Pakistan"),
                ("BR", "Brazil", "🇧🇷", "Brazil"),
                ("MX", "Mexico", "🇲🇽", "Mexico"),
                ("JP", "Nhật Bản", "🇯🇵", "Japan"),
                ("KR", "Hàn Quốc", "🇰🇷", "Korea"),
                ("SG", "Singapore", "🇸🇬", "Singapore"),
                ("CA", "Canada", "🇨🇦", "Canada"),
                ("AU", "Úc", "🇦🇺", "Australia"),
                ("TR", "Thổ Nhĩ Kỳ", "🇹🇷", "Turkey"),
                ("SA", "Ả Rập Xê Út", "🇸🇦", "Saudi Arabia"),
            ]
            c.executemany(
                "INSERT OR IGNORE INTO countries (code, name, flag, vpn_tag) VALUES (?, ?, ?, ?)",
                defaults,
            )

    def get_all_countries(self, active_only: bool = True) -> List[Dict[str, Any]]:
        with self.get_connection() as conn:
            sql = "SELECT * FROM countries WHERE is_active = 1 ORDER BY code ASC" if active_only else "SELECT * FROM countries ORDER BY code ASC"
            return [dict(r) for r in conn.execute(sql).fetchall()]

    def get_country(self, code: str) -> Optional[Dict[str, Any]]:
        if not code:
            return None
        with self.get_connection() as conn:
            row = conn.execute("SELECT * FROM countries WHERE UPPER(code) = ?", (code.strip().upper(),)).fetchone()
            return dict(row) if row else None

    def add_country(self, code: str, name: str, flag: str = "", vpn_tag: str = "") -> bool:
        code = (code or "").strip().upper()
        name = (name or "").strip()
        if not code or not name:
            return False
        if not flag:
            flag = self.code_to_flag(code)
        with self._write_lock, self.get_connection() as conn:
            conn.execute(
                """
                INSERT INTO countries (code, name, flag, vpn_tag, is_active)
                VALUES (?, ?, ?, ?, 1)
                ON CONFLICT(code) DO UPDATE SET name=excluded.name, flag=excluded.flag, vpn_tag=excluded.vpn_tag, is_active=1
                """,
                (code, name, flag, (vpn_tag or name).strip()),
            )
            return True

    def update_country(self, code: str, name: str, flag: str = "", vpn_tag: str = "") -> bool:
        return self.add_country(code=code, name=name, flag=flag, vpn_tag=vpn_tag)

    def delete_country(self, code: str) -> bool:
        with self._write_lock, self.get_connection() as conn:
            cur = conn.execute("DELETE FROM countries WHERE UPPER(code) = ?", ((code or "").strip().upper(),))
            return cur.rowcount > 0

    # =========================================================================
    # YOUTUBE CHANNELS & RESERVE POOL MANAGEMENT
    # =========================================================================

    def find_youtube_channel_by_url_or_uc(self, channel_url: str = "", channel_id: str = "") -> Optional[Dict[str, Any]]:
        uc = (channel_id or "").strip()
        norm = normalize_youtube_input(channel_url) if channel_url else {"channel_url": "", "channel_id": "", "handle": ""}
        uc = uc or norm.get("channel_id", "")
        url_clean = (norm.get("channel_url") or channel_url or "").strip().rstrip("/")
        handle = (norm.get("handle") or "").strip()

        with self.get_connection() as conn:
            if uc:
                row = conn.execute("SELECT * FROM youtube_channels WHERE channel_id = ? COLLATE NOCASE LIMIT 1", (uc,)).fetchone()
                if row:
                    return dict(row)
            if handle:
                row = conn.execute("SELECT * FROM youtube_channels WHERE handle = ? COLLATE NOCASE LIMIT 1", (handle,)).fetchone()
                if row:
                    return dict(row)
            if url_clean:
                row = conn.execute(
                    "SELECT * FROM youtube_channels WHERE RTRIM(channel_url, '/') = ? COLLATE NOCASE LIMIT 1",
                    (url_clean,),
                ).fetchone()
                if row:
                    return dict(row)
        return None

    def upsert_youtube_channel(
        self,
        channel_url: str,
        name: str = "",
        channel_id: str = "",
        handle: str = "",
        avatar_url: str = "",
        avatar_path: str = "",
        country_code: str = "US",
        filter_mode: str = "ONLY_LONG",
        default_hashtags: str = "",
        pool_status: str = "reserve",
        note: str = "",
    ) -> int:
        norm = normalize_youtube_input(channel_url or channel_id)
        eff_url = norm["channel_url"] or (channel_url or "").strip()
        if not eff_url:
            raise ValueError("Link kênh YouTube không hợp lệ!")
        eff_uc = (channel_id or norm["channel_id"] or "").strip()
        eff_hd = (handle or norm["handle"] or "").strip()
        eff_name = (name or eff_hd or eff_uc or eff_url).strip()
        eff_cc = (country_code or "US").strip().upper()

        existing = self.find_youtube_channel_by_url_or_uc(eff_url, eff_uc)
        with self._write_lock, self.get_connection() as conn:
            c = conn.cursor()
            if existing:
                cid = int(existing["id"])
                if pool_status == "assigned":
                    eff_cc = existing.get("country_code") or eff_cc
                c.execute(
                    """
                    UPDATE youtube_channels
                    SET channel_id = COALESCE(NULLIF(?, ''), channel_id),
                        channel_url = ?,
                        handle = COALESCE(NULLIF(?, ''), handle),
                        name = COALESCE(NULLIF(?, ''), name),
                        avatar_url = COALESCE(NULLIF(?, ''), avatar_url),
                        avatar_path = COALESCE(NULLIF(?, ''), avatar_path),
                        country_code = COALESCE(NULLIF(?, ''), country_code),
                        filter_mode = COALESCE(NULLIF(?, ''), filter_mode),
                        default_hashtags = CASE WHEN ? <> '' THEN ? ELSE default_hashtags END,
                        note = CASE WHEN ? <> '' THEN ? ELSE note END,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (
                        eff_uc,
                        eff_url,
                        eff_hd,
                        eff_name if name else "",
                        avatar_url.strip(),
                        avatar_path.strip(),
                        eff_cc,
                        filter_mode,
                        default_hashtags.strip(),
                        default_hashtags.strip(),
                        note.strip(),
                        note.strip(),
                        cid,
                    ),
                )
                return cid

            c.execute(
                """
                INSERT INTO youtube_channels (
                    channel_id, channel_url, handle, name, avatar_url, avatar_path,
                    country_code, filter_mode, default_hashtags, pool_status, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eff_uc,
                    eff_url,
                    eff_hd,
                    eff_name,
                    avatar_url.strip(),
                    avatar_path.strip(),
                    eff_cc,
                    filter_mode or "ONLY_LONG",
                    default_hashtags.strip(),
                    "reserve" if pool_status == "assigned" else (pool_status or "reserve"),
                    note.strip(),
                ),
            )
            return int(c.lastrowid)

    def get_youtube_channel(self, channel_db_id: int) -> Optional[Dict[str, Any]]:
        if not channel_db_id:
            return None
        with self.get_connection() as conn:
            row = conn.execute(
                """
                SELECT yc.*,
                       (SELECT COUNT(*) FROM tiktok_accounts a WHERE a.youtube_channel_id = yc.id) AS active_accounts_count,
                       (SELECT COUNT(*) FROM video_jobs vj WHERE vj.youtube_channel_id = yc.id AND vj.state IN ('READY', 'UPLOADING', 'COMPLETED')) AS used_videos_count
                FROM youtube_channels yc
                WHERE yc.id = ?
                """,
                (int(channel_db_id),),
            ).fetchone()
            return dict(row) if row else None

    def list_youtube_channels(
        self,
        pool_status: Optional[str] = None,
        country_code: Optional[str] = None,
        search_keyword: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        with self.get_connection() as conn:
            sql = """
                SELECT yc.*,
                       (SELECT COUNT(*) FROM tiktok_accounts a WHERE a.youtube_channel_id = yc.id) AS active_accounts_count,
                       (SELECT GROUP_CONCAT(COALESCE(NULLIF(a.gpm_note, ''), a.phone_note), ', ')
                        FROM tiktok_accounts a WHERE a.youtube_channel_id = yc.id) AS assigned_notes,
                       (SELECT COUNT(*) FROM video_jobs vj WHERE vj.youtube_channel_id = yc.id AND vj.state IN ('READY', 'UPLOADING', 'COMPLETED')) AS used_videos_count,
                       (SELECT COUNT(*) FROM youtube_videos yv WHERE yv.youtube_channel_id = yc.id AND yv.is_excluded = 0) AS cached_valid_count
                FROM youtube_channels yc
                WHERE 1=1
            """
            params: List[Any] = []
            if pool_status:
                if pool_status == "assigned":
                    sql += " AND EXISTS (SELECT 1 FROM tiktok_accounts a WHERE a.youtube_channel_id = yc.id)"
                elif pool_status == "reserve":
                    sql += " AND NOT EXISTS (SELECT 1 FROM tiktok_accounts a WHERE a.youtube_channel_id = yc.id) AND yc.pool_status <> 'discarded'"
                else:
                    sql += " AND yc.pool_status = ?"
                    params.append(pool_status)
            if country_code and country_code.upper() != "ALL":
                sql += " AND UPPER(yc.country_code) = ?"
                params.append(country_code.strip().upper())
            if search_keyword:
                kw = f"%{search_keyword.strip()}%"
                sql += " AND (yc.name LIKE ? OR yc.channel_url LIKE ? OR yc.channel_id LIKE ? OR yc.handle LIKE ? OR yc.note LIKE ? OR yc.ai_niche LIKE ? OR yc.ai_keywords LIKE ?)"
                params.extend([kw, kw, kw, kw, kw, kw, kw])
            sql += " ORDER BY yc.id DESC"
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def update_youtube_channel_ai_analysis(
        self,
        yt_id: int,
        ai_niche: str,
        ai_summary: str,
        ai_keywords: str,
    ) -> bool:
        now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._write_lock, self.get_connection() as conn:
            cur = conn.execute(
                """
                UPDATE youtube_channels
                SET ai_niche = ?, ai_summary = ?, ai_keywords = ?, ai_analyzed_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    (ai_niche or "").strip(),
                    (ai_summary or "").strip(),
                    (ai_keywords or "").strip(),
                    now_s,
                    now_s,
                    int(yt_id),
                ),
            )
            return cur.rowcount > 0

    def update_tiktok_account_ai_analysis(
        self,
        account_id: int,
        ai_content_fit: str,
        ai_key_suggestions: str,
    ) -> bool:
        now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._write_lock, self.get_connection() as conn:
            cur = conn.execute(
                """
                UPDATE tiktok_accounts
                SET ai_content_fit = ?, ai_key_suggestions = ?, ai_analyzed_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    (ai_content_fit or "").strip(),
                    (ai_key_suggestions or "").strip(),
                    now_s,
                    now_s,
                    int(account_id),
                ),
            )
            return cur.rowcount > 0

    def update_youtube_channel(self, channel_db_id: int, **kwargs) -> bool:
        allowed = {
            "channel_id", "channel_url", "handle", "name", "avatar_url", "avatar_path",
            "country_code", "filter_mode", "default_hashtags", "pool_status",
            "cycle_count", "deep_scan_offset", "total_cached_videos",
            "is_exhausted", "consecutive_empty_scans", "note", "last_scanned_at",
        }
        updates = ["updated_at = CURRENT_TIMESTAMP"]
        params: List[Any] = []
        for k, v in kwargs.items():
            if k in allowed and v is not None:
                updates.append(f"{k} = ?")
                params.append(v)
        if len(updates) == 1:
            return False
        params.append(int(channel_db_id))
        with self._write_lock, self.get_connection() as conn:
            cur = conn.execute(f"UPDATE youtube_channels SET {', '.join(updates)} WHERE id = ?", params)
            return cur.rowcount > 0

    def delete_youtube_channel(self, channel_db_id: int) -> bool:
        with self._write_lock, self.get_connection() as conn:
            cur = conn.execute("DELETE FROM youtube_channels WHERE id = ?", (int(channel_db_id),))
            return cur.rowcount > 0

    # Compatibility aliases for TabUpload / v32 modules
    def get_all_source_groups(self) -> List[Dict[str, Any]]:
        rows = self.list_youtube_channels()
        for r in rows:
            r.setdefault("avatar_path", r.get("avatar_path") or "")
        return rows

    def get_source_group(self, group_id: int) -> Optional[Dict[str, Any]]:
        return self.get_youtube_channel(group_id)

    # =========================================================================
    # HOT CHANNEL SWAP ("ĐỔI LINK KHI KÊNH YOUTUBE KHÔNG NỔ")
    # =========================================================================

    def _align_source_note(self, cursor, account, country):
        old = (account["gpm_note"] or account["phone_note"] or "").strip()
        previous = (account["country_code"] or "").strip().upper()
        if previous == country and extract_country_from_note(old, previous) == country:
            return
        new = source_note(old, country)
        account_id = account["id"]
        if new != old:
            if cursor.execute(
                "SELECT 1 FROM tiktok_accounts WHERE id <> ? AND (UPPER(TRIM(gpm_note)) = ? OR UPPER(TRIM(phone_note)) = ?)",
                (account_id, new.upper(), new.upper()),
            ).fetchone():
                raise ValueError(f"AutoTT đã có mã {new}. Không thể đổi {old}.")
            if cursor.execute(
                "SELECT 1 FROM video_jobs WHERE account_id = ? AND state IN ('RESERVED','DOWNLOADING','RENDERING','READY','UPLOADING')",
                (account_id,),
            ).fetchone():
                raise ValueError(f"{old} còn video đang xử lý hoặc chờ Up. Hãy hoàn tất trước khi đổi quốc gia.")
            self._profile_changes.setdefault(cursor.connection, []).append(
                (account_id, (account["gpm_id"] or "").strip(), old, new)
            )
        phone = account["phone_note"] or ""
        if phone.strip().casefold() == old.casefold():
            phone = new
        cursor.execute(
            "UPDATE tiktok_accounts SET gpm_note = ?, phone_note = ?, pinned_vpn_slug = '', last_vpn_slug = '' WHERE id = ?",
            (new, phone, account_id),
        )

    def change_account_country(self, account_id: int, country: str):
        from core.vpn_manager import load_country_map

        country = country.strip().upper()
        if country not in load_country_map():
            raise ValueError(f"Chưa cấu hình [{country}] trong QG & VPN.")
        with self._write_lock, self.get_connection() as conn:
            cursor = conn.cursor()
            account = cursor.execute(self._account_select_sql("a.id = ?"), (account_id,)).fetchone()
            if not account:
                raise ValueError("Không tìm thấy nick TikTok.")
            self._align_source_note(cursor, account, country)
            if account["youtube_channel_id"] and account["group_country_code"].strip().upper() != country:
                self._apply_youtube_channel_transition(cursor, [account_id], None, reason="manual_country_change")
            cursor.execute("UPDATE tiktok_accounts SET country_code = ? WHERE id = ?", (country, account_id))

    def _apply_youtube_channel_transition(
        self,
        cursor: sqlite3.Cursor,
        account_ids: List[int],
        new_yt_id: Optional[int],
        reason: str = "manual_swap",
        *,
        same_country_only: bool = False,
    ) -> int:
        if not account_ids:
            return 0
        clean_ids = list(dict.fromkeys(int(item) for item in account_ids if item))
        if not clean_ids:
            return 0

        val = int(new_yt_id) if (new_yt_id and int(new_yt_id) > 0) else None
        today_str = datetime.now().strftime("%Y-%m-%d")
        stamp = datetime.now().strftime("%d/%m")

        # Gỡ nguồn -> chuyển về Kho Dự Phòng (nhưng vẫn nhớ last_youtube_channel_id & lịch sử)
        if val is None:
            for aid in clean_ids:
                acc_row = cursor.execute(
                    "SELECT youtube_channel_id, followers, views_7d FROM tiktok_accounts WHERE id = ?",
                    (aid,),
                ).fetchone()
                if not acc_row:
                    continue
                old_yt = acc_row["youtube_channel_id"]
                if old_yt:
                    cursor.execute(
                        """
                        UPDATE account_channel_links
                        SET is_active = 0, unassigned_at = CURRENT_TIMESTAMP, unassign_reason = ?,
                            snapshot_followers = ?, snapshot_views_7d = ?
                        WHERE account_id = ? AND youtube_channel_id = ? AND is_active = 1
                        """,
                        (reason, int(acc_row["followers"] or 0), int(acc_row["views_7d"] or 0), aid, int(old_yt)),
                    )
                cursor.execute(
                    """
                    UPDATE tiktok_accounts
                    SET last_youtube_channel_id = COALESCE(youtube_channel_id, last_youtube_channel_id),
                        auto_swap_pending_at = '',
                        youtube_channel_id = NULL
                    WHERE id = ?
                    """,
                    (aid,),
                )
                if old_yt:
                    rem = cursor.execute(
                        "SELECT COUNT(*) FROM tiktok_accounts WHERE youtube_channel_id = ?",
                        (int(old_yt),),
                    ).fetchone()[0]
                    if rem == 0:
                        cursor.execute(
                            "UPDATE youtube_channels SET pool_status = 'reserve' WHERE id = ? AND pool_status = 'assigned'",
                            (int(old_yt),),
                        )
            return len(clean_ids)

        new_ch = cursor.execute("SELECT id, name, country_code FROM youtube_channels WHERE id = ?", (val,)).fetchone()
        if not new_ch:
            raise ValueError("Nguồn YouTube không còn tồn tại. Hãy chọn lại nguồn.")
        new_name = str(new_ch["name"] or f"YT #{val}")
        new_cc = str(new_ch["country_code"] or "").strip().upper()

        updated = 0
        for aid in clean_ids:
            r = cursor.execute(
                """
                SELECT id, youtube_channel_id, last_youtube_channel_id, country_code,
                       gpm_note, phone_note, gpm_id,
                       followers, views_7d, status,
                       COALESCE(source_change_count, 0) AS source_change_count,
                       COALESCE(source_change_history, '') AS source_change_history
                FROM tiktok_accounts WHERE id = ?
                """,
                (aid,),
            ).fetchone()
            if not r:
                continue

            cur_yt = r["youtube_channel_id"]
            if same_country_only or reason == "random_youtube_source":
                current = cursor.execute("SELECT country_code FROM youtube_channels WHERE id = ?", (cur_yt,)).fetchone()
                country = ((current and current[0]) or r["country_code"] or "").strip().upper()
                if not country or country != new_cc:
                    raise ValueError(f"Chỉ được tự đổi sang nguồn [{country}]. Muốn đổi nước, nhấp phải → Đổi quốc gia.")
            last_yt = r["last_youtube_channel_id"]
            prev_yt = int(cur_yt) if cur_yt else (int(last_yt) if last_yt else None)
            fl_now = int(r["followers"] or 0)
            v7_now = int(r["views_7d"] or 0)
            cur_cnt = int(r["source_change_count"] or 0)
            hist_raw = str(r["source_change_history"] or "").strip()

            # Đóng liên kết kênh cũ nếu đang gắn kênh khác
            if cur_yt and int(cur_yt) != val:
                cursor.execute(
                    """
                    UPDATE account_channel_links
                    SET is_active = 0, unassigned_at = CURRENT_TIMESTAMP, unassign_reason = ?,
                        snapshot_followers = ?, snapshot_views_7d = ?
                    WHERE account_id = ? AND youtube_channel_id = ? AND is_active = 1
                    """,
                    (reason, fl_now, v7_now, aid, int(cur_yt)),
                )

            # Kiểm tra xem nick này đã từng dùng kênh mới chưa
            seen_before = cursor.execute(
                "SELECT id FROM account_channel_links WHERE account_id = ? AND youtube_channel_id = ?",
                (aid, val),
            ).fetchone()

            cursor.execute(
                """
                INSERT INTO account_channel_links (account_id, youtube_channel_id, is_active, assigned_at, unassign_reason)
                VALUES (?, ?, 1, CURRENT_TIMESTAMP, '')
                ON CONFLICT(account_id, youtube_channel_id) DO UPDATE SET
                    is_active = 1,
                    assigned_at = CURRENT_TIMESTAMP,
                    unassigned_at = NULL
                """,
                (aid, val),
            )

            if not seen_before:
                cursor.execute(
                    "UPDATE youtube_channels SET pool_status = 'assigned', cycle_count = COALESCE(cycle_count, 0) + 1 WHERE id = ?",
                    (val,),
                )
            else:
                cursor.execute("UPDATE youtube_channels SET pool_status = 'assigned' WHERE id = ?", (val,))

            eff_status = r["status"] if r["status"] in ("running", "paused", "graduated") else "running"
            eff_cc = new_cc or str(r["country_code"] or "US").strip().upper()
            self._align_source_note(cursor, r, eff_cc)

            if prev_yt is not None and prev_yt != val:
                old_row = cursor.execute("SELECT name FROM youtube_channels WHERE id = ?", (prev_yt,)).fetchone()
                old_name = str(old_row["name"]) if old_row else f"YT #{prev_yt}"
                hist_lines = [ln for ln in hist_raw.splitlines() if ln.strip()]
                hist_lines.append(f"{old_name} ➔ {new_name} ({stamp})")
                new_hist = "\n".join(hist_lines[-12:])

                # Đổi kênh mới -> Reset mốc đo tăng trưởng (baseline) về số hiện tại để theo dõi kênh mới nổ hay xịt!
                cursor.execute(
                    """
                    UPDATE tiktok_accounts
                    SET youtube_channel_id = ?,
                        last_youtube_channel_id = ?,
                        auto_swap_pending_at = '',
                        country_code = ?,
                        status = ?,
                        source_change_count = ?,
                        source_change_history = ?,
                        prev_followers = ?,
                        prev_views_7d = ?,
                        followers_delta = 0,
                        views_7d_delta = 0,
                        metrics_baseline_date = ?
                    WHERE id = ?
                    """,
                    (val, val, eff_cc, eff_status, cur_cnt + 1, new_hist, fl_now, v7_now, today_str, aid),
                )
                # Giải phóng trạng thái kênh cũ nếu không còn nick nào gắn
                rem = cursor.execute(
                    "SELECT COUNT(*) FROM tiktok_accounts WHERE youtube_channel_id = ?",
                    (prev_yt,),
                ).fetchone()[0]
                if rem == 0:
                    cursor.execute(
                        "UPDATE youtube_channels SET pool_status = 'reserve' WHERE id = ? AND pool_status = 'assigned'",
                        (prev_yt,),
                    )
            else:
                cursor.execute(
                    """
                    UPDATE tiktok_accounts
                    SET youtube_channel_id = ?,
                        last_youtube_channel_id = ?,
                        auto_swap_pending_at = CASE WHEN youtube_channel_id IS NULL THEN '' ELSE auto_swap_pending_at END,
                        country_code = ?,
                        status = ?
                    WHERE id = ?
                    """,
                    (val, val, eff_cc, eff_status, aid),
                )
            updated += 1
        return updated

    def assign_youtube_channel_to_account(
        self,
        account_id: int,
        youtube_channel_id: Optional[int],
        reason: str = "manual_swap",
    ) -> bool:
        with self._write_lock, self.get_connection() as conn:
            return self._apply_youtube_channel_transition(conn.cursor(), [account_id], youtube_channel_id, reason=reason) > 0

    def batch_assign_account_source(
        self,
        account_ids: List[int],
        youtube_channel_id: Optional[int],
        reason: str = "batch_assign",
    ) -> int:
        with self._write_lock, self.get_connection() as conn:
            return self._apply_youtube_channel_transition(conn.cursor(), account_ids, youtube_channel_id, reason=reason)

    def assign_new_youtube_url_to_account(
        self,
        account_id: int,
        raw_youtube_url: str,
        name: str = "",
        country_code: str = "",
        filter_mode: str = "ONLY_LONG",
        default_hashtags: str = "",
        reason: str = "low_views_swap",
    ) -> Dict[str, Any]:
        """
        Đổi nóng Link Kênh YouTube trực tiếp cho 1 Nick TikTok (khi kênh cũ không nổ view hoặc cạn video).
        Tự động tạo/cập nhật bản ghi youtube_channels, lưu lịch sử kênh cũ và reset mốc đo view 7 ngày.
        """
        acc = self.get_tiktok_account(account_id)
        if not acc:
            raise ValueError(f"Không tìm thấy Nick ID #{account_id}")
        eff_cc = (
            country_code
            or acc.get("group_country_code")
            or acc.get("country_code")
            or extract_country_from_note(acc.get("gpm_note") or acc.get("phone_note") or "", "US")
        ).strip().upper()

        yt_id = self.upsert_youtube_channel(
            channel_url=raw_youtube_url,
            name=name,
            country_code=eff_cc,
            filter_mode=filter_mode,
            default_hashtags=default_hashtags,
            pool_status="assigned",
        )
        ok = self.assign_youtube_channel_to_account(account_id, yt_id, reason=reason)
        return {
            "success": ok,
            "youtube_channel_id": yt_id,
            "channel": self.get_youtube_channel(yt_id),
        }

    def swap_account_to_reserve_channel(
        self, account_id: int, reason: str = "low_views_auto_swap", *, expected_source_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        1-Click tự bốc 1 Kênh YouTube từ Kho Dự Bị cùng Quốc gia (chưa từng dùng cho nick này, chưa cạn video)
        để thay thế ngay cho kênh đang không nổ view!
        """
        acc = self.get_tiktok_account(account_id)
        if not acc:
            return {"success": False, "message": "Không tìm thấy tài khoản TikTok."}

        cc = (
            acc.get("group_country_code")
            or acc.get("country_code")
            or extract_country_from_note(acc.get("gpm_note") or acc.get("phone_note") or "", "US")
        ).strip().upper()
        max_cycles = int(load_app_settings().get("max_channel_cycles", 3) or 3)

        with self._write_lock, self.get_connection() as conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            source_id = expected_source_id if expected_source_id is not None else acc.get("youtube_channel_id")
            if not conn.execute(
                "SELECT 1 FROM tiktok_accounts WHERE id = ? AND youtube_channel_id IS ?", (account_id, source_id),
            ).fetchone():
                return {"success": False, "message": "Nguồn YouTube đã thay đổi. Giữ nguyên nguồn mới."}
            return self._swap_to_reserve(conn.cursor(), account_id, cc, max_cycles, reason)

    def _swap_to_reserve(self, cursor, account_id, country, max_cycles, reason, *, randomize=False):
        ordering = "RANDOM()" if randomize else "COALESCE(yc.cycle_count, 0) ASC, yc.id ASC"
        candidate = cursor.execute(
            f"""
            SELECT yc.id, yc.name, yc.channel_url FROM youtube_channels yc
            WHERE UPPER(yc.country_code) = ?
              AND yc.pool_status <> 'discarded'
              AND yc.is_exhausted = 0
              AND COALESCE(yc.cycle_count, 0) < ?
              AND NOT EXISTS (SELECT 1 FROM tiktok_accounts a WHERE a.youtube_channel_id = yc.id)
              AND NOT EXISTS (
                  SELECT 1 FROM account_channel_links acl
                  WHERE acl.account_id = ? AND acl.youtube_channel_id = yc.id
              )
            ORDER BY {ordering} LIMIT 1
            """,
            (country, max_cycles, account_id),
        ).fetchone()
        if not candidate:
            return {
                "success": False,
                "message": f"Kho Dự Bị quốc gia [{country}] đã hết kênh mới chưa từng dùng cho nick này! Hãy nạp thêm link YouTube dự bị.",
            }
        new_yt_id = int(candidate["id"])
        self._apply_youtube_channel_transition(cursor, [account_id], new_yt_id, reason=reason, same_country_only=True)
        return {
            "success": True,
            "youtube_channel_id": new_yt_id,
            "channel_name": candidate["name"],
            "channel_url": candidate["channel_url"],
            "message": f"Đã đổi sang kênh dự bị: {candidate['name']} ({country})",
        }

    def configure_auto_youtube_swap(self, account_ids: List[int], metric: str, threshold: int) -> int:
        if metric not in ("", "7d", "30d"):
            raise ValueError("Chỉ được chọn View 30D hoặc View 7D.")
        if metric and (type(threshold) is not int or not 1 <= threshold <= 2_147_483_647):
            raise ValueError("Ngưỡng view phải là số nguyên dương.")
        selected = list(dict.fromkeys(int(account_id) for account_id in account_ids if account_id))
        if not selected:
            return 0
        with self._write_lock, self.get_connection() as conn:
            return conn.executemany(
                "UPDATE tiktok_accounts SET auto_swap_metric = ?, auto_swap_threshold = ?, "
                "auto_swap_pending_at = '' WHERE id = ?",
                [(metric, threshold if metric else 0, account_id) for account_id in selected],
            ).rowcount

    def auto_swap_low_views_account(self, account_id: int) -> Dict[str, Any]:
        with self._write_lock, self.get_connection() as conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            cursor = conn.cursor()
            now = datetime.now()
            today = now.date().isoformat()
            account = cursor.execute(
                """
                SELECT a.auto_swap_metric, a.auto_swap_threshold, a.auto_swap_last_day, a.auto_swap_pending_at,
                       a.views_7d, a.studio_views_7d, a.views_30d_checked_at, a.studio_views_7d_checked_at,
                       a.status, a.followers, yc.country_code
                FROM tiktok_accounts a JOIN youtube_channels yc ON yc.id = a.youtube_channel_id
                WHERE a.id = ? AND a.auto_swap_pending_at <> ''
                """, (account_id,),
            ).fetchone()
            if not account:
                return {"success": False}
            metric = account["auto_swap_metric"]
            views = account["studio_views_7d"] if metric == "7d" else account["views_7d"]
            verified_at = account["studio_views_7d_checked_at"] if metric == "7d" else account["views_30d_checked_at"]
            threshold = account["auto_swap_threshold"]
            country = (account["country_code"] or "").strip().upper()
            eligible = (
                metric in ("7d", "30d") and views is not None and 0 <= views < threshold
                and verified_at == account["auto_swap_pending_at"]
                and (now - timedelta(days=1)).isoformat() < account["auto_swap_pending_at"] <= now.isoformat()
                and account["auto_swap_last_day"] != today and country
                and account["status"] in ("ready", "running") and account["followers"] < 10000
            )
            if eligible and cursor.execute(
                "SELECT 1 FROM video_jobs WHERE account_id = ? "
                "AND state IN ('RESERVED','DOWNLOADING','RENDERING','READY','UPLOADING') LIMIT 1",
                (account_id,),
            ).fetchone():
                return {"success": False, "deferred": True, "message": "Chờ render và đăng xong để đổi nguồn."}
            cursor.execute("UPDATE tiktok_accounts SET auto_swap_pending_at = '' WHERE id = ?", (account_id,))
            if not eligible:
                return {"success": False}
            max_cycles = int(load_app_settings().get("max_channel_cycles", 3) or 3)
            result = self._swap_to_reserve(
                cursor, account_id, country, max_cycles, f"auto_low_views_{metric}", randomize=True,
            )
            if result["success"]:
                cursor.execute("UPDATE tiktok_accounts SET auto_swap_last_day = ? WHERE id = ?", (today, account_id))
            result["message"] = f"View {metric.upper()}: {views:,} < {threshold:,}. {result['message']}"
            return result

    def get_account_channel_history(self, account_id: int) -> List[Dict[str, Any]]:
        with self.get_connection() as conn:
            rows = conn.execute(
                """
                SELECT acl.*, yc.name AS channel_name, yc.channel_url, yc.country_code
                FROM account_channel_links acl
                JOIN youtube_channels yc ON yc.id = acl.youtube_channel_id
                WHERE acl.account_id = ?
                ORDER BY acl.is_active DESC, acl.assigned_at DESC
                """,
                (int(account_id),),
            ).fetchall()
            return [dict(r) for r in rows]

    # =========================================================================
    # TIKTOK ACCOUNTS CRUD & METRICS
    # =========================================================================

    def _account_select_sql(self, where_clause: str = "1=1") -> str:
        return f"""
            SELECT a.*,
                   CASE WHEN a.views_30d_checked_at <> '' THEN a.views_7d END AS views_30d,
                   a.youtube_channel_id AS source_group_id,
                   yc.name AS source_group_name,
                   yc.channel_url AS youtube_channel_url,
                   yc.channel_id AS youtube_uc_id,
                   yc.filter_mode AS youtube_filter_mode,
                   yc.is_exhausted AS youtube_is_exhausted,
                   yc.avatar_path AS group_avatar_path,
                   yc.avatar_url AS group_avatar_url,
                   COALESCE(yc.ai_niche, '') AS youtube_ai_niche,
                   COALESCE(yc.ai_keywords, '') AS youtube_ai_keywords,
                   COALESCE(NULLIF(yc.country_code, ''), NULLIF(a.country_code, ''), 'US') AS group_country_code,
                   COALESCE(yc.default_hashtags, '') AS group_default_hashtags,
                   prev_yc.name AS last_source_group_name,
                   (SELECT MAX(acl.assigned_at)
                      FROM account_channel_links acl
                     WHERE acl.account_id = a.id
                       AND a.youtube_channel_id IS NOT NULL
                       AND acl.youtube_channel_id = a.youtube_channel_id
                       AND acl.is_active = 1
                   ) AS key_assigned_at,
                   (SELECT COUNT(*) FROM video_jobs vj WHERE vj.account_id = a.id AND vj.state = 'COMPLETED') AS uploaded_videos_total
            FROM tiktok_accounts a
            LEFT JOIN youtube_channels yc ON a.youtube_channel_id = yc.id
            LEFT JOIN youtube_channels prev_yc ON a.last_youtube_channel_id = prev_yc.id
            WHERE {where_clause}
        """

    def add_tiktok_account(
        self,
        phone_note: str,
        gpm_id: str,
        youtube_channel_id: Optional[int] = None,
        tiktok_url: str = "",
        cookies: str = "",
        followers: int = 0,
        views_7d: int = 0,
        status: str = "running",
        gpm_note: str = "",
        country_code: str = "",
        pinned_vpn_slug: str = "",
        last_vpn_slug: str = "",
        **kwargs,
    ) -> int:
        # Backward compat if caller passes source_group_id
        if youtube_channel_id is None and kwargs.get("source_group_id"):
            youtube_channel_id = int(kwargs["source_group_id"])
        eff_yt = int(youtube_channel_id) if (youtube_channel_id and int(youtube_channel_id) > 0) else None
        note_ref = gpm_note or phone_note
        eff_cc = (country_code or extract_country_from_note(note_ref, "US")).strip().upper()
        eff_status = status if eff_yt else ("soaking" if status == "soaking" else "reserve")

        with self._write_lock, self.get_connection() as conn:
            c = conn.cursor()
            c.execute(
                """
                INSERT INTO tiktok_accounts (
                    phone_note, gpm_note, gpm_id, tiktok_url, youtube_channel_id, last_youtube_channel_id,
                    country_code, cookies, followers, views_7d, status,
                    pinned_vpn_slug, last_vpn_slug, last_sync
                ) VALUES (?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                """,
                (
                    (phone_note or "").strip(),
                    (gpm_note or "").strip(),
                    (gpm_id or "").strip(),
                    (tiktok_url or "").strip(),
                    eff_cc,
                    (cookies or "").strip(),
                    int(followers or 0),
                    int(views_7d or 0),
                    eff_status,
                    (pinned_vpn_slug or "").strip().lower(),
                    (last_vpn_slug or "").strip().lower(),
                ),
            )
            new_id = int(c.lastrowid)
            if eff_yt:
                self._apply_youtube_channel_transition(c, [new_id], eff_yt, reason="initial_assign")
            return new_id

    def batch_add_tiktok_accounts(self, accounts_list: List[Dict[str, Any]]) -> int:
        if not accounts_list:
            return 0
        inserted = 0
        with self._write_lock, self.get_connection() as conn:
            c = conn.cursor()
            for acc in accounts_list:
                gpm_id = (acc.get("gpm_id") or "").strip()
                if not gpm_id:
                    continue
                exists = c.execute("SELECT id FROM tiktok_accounts WHERE gpm_id = ? LIMIT 1", (gpm_id,)).fetchone()
                if exists:
                    continue
                phone_note = (acc.get("phone_note") or "").strip()
                gpm_note = (acc.get("gpm_note") or "").strip()
                tiktok_url = (acc.get("tiktok_url") or "").strip()
                yt_id = acc.get("youtube_channel_id") or acc.get("source_group_id")
                eff_yt = int(yt_id) if (yt_id and int(yt_id) > 0) else None
                cc = (acc.get("country_code") or extract_country_from_note(gpm_note or phone_note, "US")).strip().upper()
                status = acc.get("status") or ("running" if eff_yt else "reserve")
                pinned = (acc.get("pinned_vpn_slug") or "").strip().lower()

                c.execute(
                    """
                    INSERT INTO tiktok_accounts (
                        phone_note, gpm_note, gpm_id, tiktok_url, country_code,
                        status, pinned_vpn_slug, last_sync
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """,
                    (phone_note, gpm_note, gpm_id, tiktok_url, cc, status, pinned),
                )
                aid = int(c.lastrowid)
                if eff_yt:
                    self._apply_youtube_channel_transition(c, [aid], eff_yt, reason="batch_import")
                inserted += 1
        return inserted

    def update_tiktok_account(
        self,
        account_id: int,
        phone_note: Optional[str] = None,
        gpm_id: Optional[str] = None,
        tiktok_url: Optional[str] = None,
        youtube_channel_id: Any = "NO_CHANGE",
        source_group_id: Any = "NO_CHANGE",
        cookies: Optional[str] = None,
        followers: Optional[int] = None,
        views_7d: Optional[int] = None,
        status: Optional[str] = None,
        gpm_note: Optional[str] = None,
        country_code: Optional[str] = None,
        pinned_vpn_slug: Optional[str] = None,
        last_vpn_slug: Optional[str] = None,
        **kwargs,
    ) -> bool:
        if youtube_channel_id == "NO_CHANGE" and source_group_id != "NO_CHANGE":
            youtube_channel_id = source_group_id

        updates: List[str] = []
        params: List[Any] = []
        for col, val in [
            ("phone_note", phone_note.strip() if phone_note is not None else None),
            ("gpm_note", gpm_note.strip() if gpm_note is not None else None),
            ("gpm_id", gpm_id.strip() if gpm_id is not None else None),
            ("tiktok_url", tiktok_url.strip() if tiktok_url is not None else None),
            ("cookies", cookies.strip() if cookies is not None else None),
            ("followers", int(followers) if followers is not None else None),
            ("views_7d", int(views_7d) if views_7d is not None else None),
            ("views_30d_checked_at", "" if views_7d is not None else None),
            ("auto_swap_pending_at", "" if views_7d is not None or status in ("paused", "graduated", "soaking", "reserve") else None),
            ("status", status if status is not None else None),
            ("country_code", country_code.strip().upper() if country_code is not None else None),
            ("pinned_vpn_slug", pinned_vpn_slug.strip().lower() if pinned_vpn_slug is not None else None),
            ("last_vpn_slug", last_vpn_slug.strip().lower() if last_vpn_slug is not None else None),
        ]:
            if val is not None:
                updates.append(f"{col} = ?")
                params.append(val)

        if not updates and youtube_channel_id == "NO_CHANGE":
            return False

        with self._write_lock, self.get_connection() as conn:
            c = conn.cursor()
            changed = False
            if updates:
                params.append(int(account_id))
                c.execute(f"UPDATE tiktok_accounts SET {', '.join(updates)} WHERE id = ?", params)
                changed = (c.rowcount > 0) or changed
            if youtube_channel_id != "NO_CHANGE":
                changed = self._apply_youtube_channel_transition(c, [int(account_id)], youtube_channel_id) > 0 or changed
            return changed

    def set_accounts_source_change_count(self, account_ids: List[int], count: int) -> int:
        if not account_ids:
            return 0
        val = max(0, int(count))
        clean_ids = [int(x) for x in account_ids if x]
        if not clean_ids:
            return 0
        placeholders = ",".join("?" for _ in clean_ids)
        with self._write_lock, self.get_connection() as conn:
            if val == 0:
                cur = conn.execute(
                    f"UPDATE tiktok_accounts SET source_change_count = 0, source_change_history = '' WHERE id IN ({placeholders})",
                    clean_ids,
                )
            else:
                cur = conn.execute(
                    f"UPDATE tiktok_accounts SET source_change_count = ? WHERE id IN ({placeholders})",
                    [val] + clean_ids,
                )
            return cur.rowcount

    def delete_tiktok_account(self, account_id: int) -> bool:
        return self.delete_tiktok_accounts([account_id]) > 0

    def delete_tiktok_accounts(self, account_ids: List[int]) -> int:
        if not account_ids:
            return 0
        clean = [int(x) for x in account_ids if x]
        if not clean:
            return 0
        placeholders = ",".join("?" for _ in clean)
        with self._write_lock, self.get_connection() as conn:
            cur = conn.execute(f"DELETE FROM tiktok_accounts WHERE id IN ({placeholders})", clean)
            return cur.rowcount

    def get_tiktok_account(self, account_id: int) -> Optional[Dict[str, Any]]:
        with self.get_connection() as conn:
            row = conn.execute(self._account_select_sql("a.id = ?"), (int(account_id),)).fetchone()
            return dict(row) if row else None

    def get_active_accounts(
        self,
        search_keyword: Optional[str] = None,
        youtube_channel_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        where = ["a.youtube_channel_id IS NOT NULL"]
        params: List[Any] = []
        if youtube_channel_id:
            where.append("a.youtube_channel_id = ?")
            params.append(int(youtube_channel_id))
        if search_keyword:
            kw = f"%{search_keyword.strip()}%"
            where.append(
                "(a.phone_note LIKE ? OR a.gpm_note LIKE ? OR a.gpm_id LIKE ? "
                "OR a.tiktok_url LIKE ? OR yc.name LIKE ? OR yc.channel_url LIKE ? "
                "OR a.pinned_vpn_slug LIKE ?)"
            )
            params.extend([kw] * 7)
        sql = self._account_select_sql(" AND ".join(where)) + " ORDER BY a.id DESC"
        with self.get_connection() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def get_backup_accounts(self, search_keyword: Optional[str] = None) -> List[Dict[str, Any]]:
        where = ["a.youtube_channel_id IS NULL"]
        params: List[Any] = []
        if search_keyword:
            kw = f"%{search_keyword.strip()}%"
            where.append(
                "(a.phone_note LIKE ? OR a.gpm_note LIKE ? OR a.gpm_id LIKE ? "
                "OR a.tiktok_url LIKE ? OR a.pinned_vpn_slug LIKE ?)"
            )
            params.extend([kw] * 5)
        sql = self._account_select_sql(" AND ".join(where)) + " ORDER BY a.id DESC"
        with self.get_connection() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def get_all_tiktok_accounts(
        self,
        search_keyword: Optional[str] = None,
        youtube_channel_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        where = ["1=1"]
        params: List[Any] = []
        if youtube_channel_id:
            where.append("a.youtube_channel_id = ?")
            params.append(int(youtube_channel_id))
        if search_keyword:
            kw = f"%{search_keyword.strip()}%"
            where.append(
                "(a.phone_note LIKE ? OR a.gpm_note LIKE ? OR a.gpm_id LIKE ? "
                "OR a.tiktok_url LIKE ? OR COALESCE(yc.name, '') LIKE ? OR a.pinned_vpn_slug LIKE ?)"
            )
            params.extend([kw] * 6)
        sql = self._account_select_sql(" AND ".join(where)) + " ORDER BY a.id DESC"
        with self.get_connection() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def get_all_accounts(self) -> List[Dict[str, Any]]:
        return self.get_all_tiktok_accounts()

    def get_account_summary(self) -> Dict[str, int]:
        all_rows = self.get_all_tiktok_accounts()
        res = {
            "total": len(all_rows),
            "operating": 0,
            "running": 0,
            "paused": 0,
            "graduated": 0,
            "backup": 0,
            "reserve": 0,
            "soaking": 0,
        }
        for a in all_rows:
            st = (a.get("status") or "idle").lower()
            fl = int(a.get("followers") or 0)
            if a.get("youtube_channel_id"):
                res["operating"] += 1
                if st == "graduated" or (fl >= 10000 and st != "paused"):
                    res["graduated"] += 1
                elif st == "paused":
                    res["paused"] += 1
                else:
                    res["running"] += 1
            else:
                res["backup"] += 1
                if st == "graduated" or fl >= 10000:
                    res["graduated"] += 1
                elif st == "soaking":
                    res["soaking"] += 1
                else:
                    res["reserve"] += 1
        return res

    # =========================================================================
    # STICKY VPN & METRICS HELPERS (100% COMPATIBLE WITH V32_UPLOAD)
    # =========================================================================

    def find_account_by_note(self, ma_note: str) -> Optional[Dict[str, Any]]:
        target = (ma_note or "").strip().upper()
        if not target:
            return None
        with self.get_connection() as conn:
            row = conn.execute(
                self._account_select_sql("UPPER(TRIM(COALESCE(a.gpm_note, ''))) = ?") + " LIMIT 1",
                (target,),
            ).fetchone()
            if row:
                return dict(row)
            row2 = conn.execute(
                self._account_select_sql("UPPER(TRIM(COALESCE(a.phone_note, ''))) = ?") + " LIMIT 1",
                (target,),
            ).fetchone()
            return dict(row2) if row2 else None

    def get_account_vpn_binding(self, ma_note: str) -> Dict[str, Any]:
        acc = self.find_account_by_note(ma_note)
        if not acc:
            return {"account_id": None, "pinned_vpn_slug": "", "last_vpn_slug": ""}
        return {
            "account_id": acc["id"],
            "pinned_vpn_slug": (acc.get("pinned_vpn_slug") or "").strip().lower(),
            "last_vpn_slug": (acc.get("last_vpn_slug") or "").strip().lower(),
        }

    def save_account_vpn_usage(
        self,
        ma_note: str,
        connected_slug: str,
        pin_if_empty: bool = True,
    ) -> Dict[str, Any]:
        slug = (connected_slug or "").strip().lower()
        acc = self.find_account_by_note(ma_note)
        if not acc or not slug:
            return {"updated": False, "newly_pinned": False, "pinned_vpn_slug": "", "last_vpn_slug": slug}

        acc_id = int(acc["id"])
        cur_pinned = (acc.get("pinned_vpn_slug") or "").strip().lower()
        newly_pinned = False
        with self._write_lock, self.get_connection() as conn:
            if not cur_pinned and pin_if_empty:
                cur_pinned = slug
                newly_pinned = True
                conn.execute(
                    "UPDATE tiktok_accounts SET pinned_vpn_slug = ?, last_vpn_slug = ? WHERE id = ?",
                    (cur_pinned, slug, acc_id),
                )
            else:
                conn.execute(
                    "UPDATE tiktok_accounts SET last_vpn_slug = ? WHERE id = ?",
                    (slug, acc_id),
                )
        return {
            "updated": True,
            "newly_pinned": newly_pinned,
            "pinned_vpn_slug": cur_pinned,
            "last_vpn_slug": slug,
        }

    def set_accounts_pinned_vpn(self, account_ids: List[int], pinned_slug: str) -> int:
        if not account_ids:
            return 0
        clean_slug = (pinned_slug or "").strip().lower()
        clean_ids = [int(x) for x in account_ids if x]
        if not clean_ids:
            return 0
        placeholders = ",".join("?" for _ in clean_ids)
        with self._write_lock, self.get_connection() as conn:
            if not clean_slug:
                cur = conn.execute(
                    f"UPDATE tiktok_accounts SET pinned_vpn_slug = '', last_vpn_slug = '' WHERE id IN ({placeholders})",
                    clean_ids,
                )
            else:
                cur = conn.execute(
                    f"UPDATE tiktok_accounts SET pinned_vpn_slug = ? WHERE id IN ({placeholders})",
                    [clean_slug] + clean_ids,
                )
            return cur.rowcount

    def rank_balanced_initial_vpn_slugs(self, candidate_slugs: List[str]) -> List[str]:
        cleaned: List[str] = []
        seen = set()
        for raw in candidate_slugs or []:
            s = (raw or "").strip().lower()
            if s and s not in seen:
                seen.add(s)
                cleaned.append(s)
        if len(cleaned) <= 1:
            return cleaned
        counts = {s: 0 for s in cleaned}
        placeholders = ",".join("?" for _ in cleaned)
        with self.get_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT LOWER(TRIM(pinned_vpn_slug)) AS slug, COUNT(*) AS cnt
                FROM tiktok_accounts
                WHERE LOWER(TRIM(COALESCE(pinned_vpn_slug, ''))) IN ({placeholders})
                GROUP BY LOWER(TRIM(pinned_vpn_slug))
                """,
                cleaned,
            ).fetchall()
            for r in rows:
                sl = (r["slug"] or "").strip().lower()
                if sl in counts:
                    counts[sl] = int(r["cnt"] or 0)
        return sorted(cleaned, key=lambda s: counts[s])

    def pick_balanced_initial_vpn_slug(self, candidate_slugs: List[str]) -> str:
        ranked = self.rank_balanced_initial_vpn_slugs(candidate_slugs)
        return ranked[0] if ranked else ""

    def update_account_gpm_uuid(self, ma_note: str, gpm_uuid: str) -> bool:
        """Lưu vĩnh viễn UUID thật của GPM-Login song song với Note (chống mất định danh khi đổi tên Note)."""
        note_clean = str(ma_note or "").strip().upper()
        uid_clean = str(gpm_uuid or "").strip()
        if not note_clean or not uid_clean or len(uid_clean) < 20 or "-" not in uid_clean:
            return False
        with self._write_lock, self.get_connection() as conn:
            conn.execute(
                """
                UPDATE tiktok_accounts
                SET gpm_id = ?
                WHERE UPPER(TRIM(COALESCE(gpm_note, ''))) = ? OR UPPER(TRIM(COALESCE(phone_note, ''))) = ?
                """,
                (uid_clean, note_clean, note_clean),
            )
            return True

    def mark_account_uploaded_today(
        self,
        ma_note: str,
        date_str: Optional[str] = None,
        output_folder: Optional[str] = None,
    ) -> bool:
        note_clean = str(ma_note or "").strip().upper()
        if not note_clean:
            return False
        d_str = str(date_str or datetime.now().strftime("%Y-%m-%d")).strip()
        folder_norm = str(Path(output_folder).resolve()).lower() if output_folder else ""
        with self._write_lock, self.get_connection() as conn:
            conn.execute(
                """
                UPDATE tiktok_accounts
                SET last_uploaded_date = ?
                WHERE UPPER(TRIM(COALESCE(gpm_note, ''))) = ? OR UPPER(TRIM(COALESCE(phone_note, ''))) = ?
                """,
                (d_str, note_clean, note_clean),
            )
            if folder_norm:
                # Chỉ chốt COMPLETED đúng video_job khớp output_folder vừa đăng (không ghi đè lô READY khác!)
                rows = conn.execute(
                    """
                    SELECT id, output_folder FROM video_jobs
                    WHERE UPPER(TRIM(account_note)) = ? AND state IN ('READY', 'UPLOADING')
                    """,
                    (note_clean,),
                ).fetchall()
                folder_prefix = folder_norm + os.sep
                matched_ids = []
                for r in rows:
                    if not r["output_folder"]:
                        continue
                    r_norm = str(Path(r["output_folder"]).resolve()).lower()
                    if r_norm == folder_norm or r_norm.startswith(folder_prefix):
                        matched_ids.append(int(r["id"]))
                for jid in matched_ids:
                    conn.execute(
                        """
                        UPDATE video_jobs
                        SET state = 'COMPLETED',
                            uploaded_parts = total_parts,
                            updated_at = CURRENT_TIMESTAMP,
                            completed_at = CURRENT_TIMESTAMP
                        WHERE id = ?
                        """,
                        (jid,),
                    )
            else:
                conn.execute(
                    """
                    UPDATE video_jobs
                    SET state = 'COMPLETED',
                        uploaded_parts = total_parts,
                        updated_at = CURRENT_TIMESTAMP,
                        completed_at = CURRENT_TIMESTAMP
                    WHERE UPPER(TRIM(account_note)) = ? AND state IN ('READY', 'UPLOADING')
                    """,
                    (note_clean,),
                )
            return True

    def is_account_uploaded_today(self, ma_note: str, date_str: Optional[str] = None) -> bool:
        note_clean = str(ma_note or "").strip().upper()
        if not note_clean:
            return False
        d_str = str(date_str or datetime.now().strftime("%Y-%m-%d")).strip()
        with self.get_connection() as conn:
            row = conn.execute(
                """
                SELECT last_uploaded_date FROM tiktok_accounts
                WHERE UPPER(TRIM(COALESCE(gpm_note, ''))) = ? OR UPPER(TRIM(COALESCE(phone_note, ''))) = ?
                LIMIT 1
                """,
                (note_clean, note_clean),
            ).fetchone()
            return bool(row and str(row["last_uploaded_date"] or "").strip() == d_str)

    def update_account_avatar(self, account_id: int, avatar_path: str) -> bool:
        if not account_id:
            return False
        with self._write_lock, self.get_connection() as conn:
            conn.execute(
                "UPDATE tiktok_accounts SET avatar_path = ? WHERE id = ?",
                (str(avatar_path or "").strip(), int(account_id)),
            )
            return True

    def update_account_metrics(
        self,
        account_id: int,
        followers: Optional[int] = None,
        views_7d: Optional[int] = None,
        cookies: Optional[str] = None,
        status: Optional[str] = None,
        tiktok_url: Optional[str] = None,
        video_count: Optional[int] = None,
        views_30d: Optional[int] = None,
        studio_views_7d: Optional[int] = None,
        expected_source_id: Any = "NO_CHANGE",
    ) -> bool:
        if any(value is not None and (type(value) is not int or value < 0) for value in (views_30d, studio_views_7d)):
            raise ValueError("Số lượt xem Studio không hợp lệ.")
        if views_30d is not None:
            views_7d = views_30d
        now = datetime.now()
        today_str = now.date().isoformat()
        checked_at = now.isoformat(timespec="seconds")
        with self._write_lock, self.get_connection() as conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            c = conn.cursor()
            cur = c.execute(
                "SELECT followers, views_7d, prev_followers, prev_views_7d, metrics_baseline_date, views_30d_checked_at, "
                "youtube_channel_id, auto_swap_metric, auto_swap_threshold, auto_swap_last_day, status "
                "FROM tiktok_accounts WHERE id = ?",
                (int(account_id),),
            ).fetchone()
            if cur is None:
                return False

            updates = ["last_sync = CURRENT_TIMESTAMP"]
            params: List[Any] = []

            if followers is not None or views_7d is not None:
                old_fl = int(cur["followers"] or 0)
                old_v7 = int(cur["views_7d"] or 0)
                base_fl = int(cur["prev_followers"] or 0)
                base_v7 = int(cur["prev_views_7d"] or 0)
                base_date = (cur["metrics_baseline_date"] or "").strip()

                new_fl = int(followers) if followers is not None else old_fl
                new_v7 = int(views_7d) if views_7d is not None else old_v7

                if not base_date:
                    base_fl, base_v7 = (new_fl, new_v7) if (old_fl == 0 and old_v7 == 0) else (old_fl, old_v7)
                elif base_date != today_str:
                    base_fl, base_v7 = old_fl, old_v7
                if views_30d is not None and not cur["views_30d_checked_at"]:
                    base_v7 = new_v7

                updates.extend([
                    "prev_followers = ?",
                    "prev_views_7d = ?",
                    "followers_delta = ?",
                    "views_7d_delta = ?",
                    "metrics_baseline_date = ?",
                ])
                params.extend([base_fl, base_v7, new_fl - base_fl, new_v7 - base_v7, today_str])

            if views_7d is not None:
                updates.append("views_30d_checked_at = ?")
                params.append(checked_at if views_30d is not None else "")
            if studio_views_7d is not None:
                updates.extend(["studio_views_7d = ?", "studio_views_7d_checked_at = ?"])
                params.extend([studio_views_7d, checked_at])
            metric = cur["auto_swap_metric"]
            selected = {"30d": views_30d, "7d": studio_views_7d}.get(metric)
            active = (status or cur["status"]) in ("running", "ready")
            if selected is not None or (metric == "30d" and views_7d is not None) or not active:
                pending = (
                    selected is not None and selected < cur["auto_swap_threshold"]
                    and cur["youtube_channel_id"] and expected_source_id in ("NO_CHANGE", cur["youtube_channel_id"])
                    and cur["auto_swap_last_day"] != today_str and cur["status"] not in ("paused", "graduated", "soaking")
                    and active
                )
                updates.append("auto_swap_pending_at = ?")
                params.append(checked_at if pending else "")

            for col, val in [
                ("followers", int(followers) if followers is not None else None),
                ("views_7d", int(views_7d) if views_7d is not None else None),
                ("video_count", int(video_count) if video_count is not None else None),
                ("cookies", cookies if cookies is not None else None),
                ("status", status if status is not None else None),
                ("tiktok_url", tiktok_url.strip() if tiktok_url is not None else None),
            ]:
                if val is not None:
                    updates.append(f"{col} = ?")
                    params.append(val)

            params.append(int(account_id))
            cur_res = c.execute(f"UPDATE tiktok_accounts SET {', '.join(updates)} WHERE id = ?", params)
            return cur_res.rowcount > 0

    # =========================================================================
    # YOUTUBE VIDEO CACHE & ATOMIC DEDUPLICATION / JOB LIFECYCLE
    # =========================================================================

    def cache_youtube_videos(
        self,
        youtube_channel_id: int,
        entries: List[Dict[str, Any]],
        deep_scan_offset: Optional[int] = None,
    ) -> int:
        if not youtube_channel_id or not entries:
            return 0
        saved = 0
        with self._write_lock, self.get_connection() as conn:
            c = conn.cursor()
            for idx, e in enumerate(entries):
                vid = str(e.get("video_id") or e.get("id") or "").strip()
                if not vid:
                    continue
                title = str(e.get("title_original") or e.get("title") or "").strip()
                dur = int(e.get("duration") or 0)
                is_short = 1 if e.get("is_short") else 0
                up_date = str(e.get("upload_date") or "").strip()
                v_url = str(e.get("video_url") or f"https://www.youtube.com/watch?v={vid}").strip()
                thumb = str(e.get("thumbnail_url") or "").strip()
                excl = 1 if e.get("is_excluded") else 0
                excl_reason = str(e.get("exclude_reason") or "").strip()
                pos = int(e.get("position_idx", idx))

                c.execute(
                    """
                    INSERT INTO youtube_videos (
                        video_id, youtube_channel_id, title_original, duration, is_short,
                        upload_date, video_url, thumbnail_url, is_excluded, exclude_reason, position_idx
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(video_id) DO UPDATE SET
                        youtube_channel_id = excluded.youtube_channel_id,
                        title_original = CASE WHEN excluded.title_original <> '' THEN excluded.title_original ELSE youtube_videos.title_original END,
                        duration = CASE WHEN excluded.duration > 0 THEN excluded.duration ELSE youtube_videos.duration END,
                        is_short = excluded.is_short,
                        is_excluded = CASE
                            WHEN youtube_videos.is_excluded = 1
                                 AND youtube_videos.exclude_reason LIKE 'Lỗi tải/render%'
                            THEN 1
                            ELSE excluded.is_excluded
                        END,
                        exclude_reason = CASE
                            WHEN youtube_videos.is_excluded = 1
                                 AND youtube_videos.exclude_reason LIKE 'Lỗi tải/render%'
                            THEN youtube_videos.exclude_reason
                            ELSE excluded.exclude_reason
                        END,
                        position_idx = excluded.position_idx
                    """,
                    (vid, int(youtube_channel_id), title, dur, is_short, up_date, v_url, thumb, excl, excl_reason, pos),
                )
                saved += 1

            total_cached = c.execute(
                "SELECT COUNT(*) FROM youtube_videos WHERE youtube_channel_id = ? AND is_excluded = 0",
                (int(youtube_channel_id),),
            ).fetchone()[0]

            if deep_scan_offset is not None:
                c.execute(
                    """
                    UPDATE youtube_channels
                    SET total_cached_videos = ?,
                        deep_scan_offset = MAX(COALESCE(deep_scan_offset, 0), ?),
                        last_scanned_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (int(total_cached), int(deep_scan_offset), int(youtube_channel_id)),
                )
            else:
                c.execute(
                    """
                    UPDATE youtube_channels
                    SET total_cached_videos = ?,
                        last_scanned_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (int(total_cached), int(youtube_channel_id)),
                )
        return saved

    def get_cached_youtube_videos(self, youtube_channel_id: int) -> List[Dict[str, Any]]:
        with self.get_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM youtube_videos
                WHERE youtube_channel_id = ? AND is_excluded = 0
                ORDER BY position_idx ASC, discovered_at DESC
                """,
                (int(youtube_channel_id),),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_used_video_ids(self, account_id: Optional[int] = None, global_dedupe: bool = True) -> Set[str]:
        """
        Trả về tập O(1) tất cả video_id đã hoặc đang được xử lý/render/đăng (trừ FAILED)
        để Harvester loại trừ tức thì, đảm bảo 100% KHÔNG ĐĂNG LẠI video cũ!
        """
        active_states = ("RESERVED", "DOWNLOADING", "RENDERING", "READY", "UPLOADING", "COMPLETED", "UNKNOWN")
        placeholders = ",".join("?" for _ in active_states)
        with self.get_connection() as conn:
            if global_dedupe or not account_id:
                rows = conn.execute(
                    f"SELECT LOWER(TRIM(video_id)) AS vid FROM video_jobs WHERE state IN ({placeholders})",
                    active_states,
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT LOWER(TRIM(video_id)) AS vid FROM video_jobs WHERE account_id = ? AND state IN ({placeholders})",
                    (int(account_id), *active_states),
                ).fetchall()
            return {r["vid"] for r in rows if r["vid"]}

    def reserve_video_job(
        self,
        account_id: int,
        account_note: str,
        youtube_channel_id: int,
        video_info: Dict[str, Any],
        is_recycled: bool = False,
        global_dedupe: bool = True,
    ) -> Optional[int]:
        """
        Khóa nguyên tử (Atomic Claim) video_id vào bảng video_jobs với trạng thái RESERVED.
        Nếu một luồng khác vừa khóa cùng video_id này trước đó 1ms -> trả về None để chọn video kế tiếp.
        """
        vid = str(video_info.get("video_id") or video_info.get("id") or "").strip()
        if not vid:
            return None
        v_url = str(video_info.get("video_url") or video_info.get("url") or f"https://www.youtube.com/watch?v={vid}").strip()
        title = str(video_info.get("title_original") or video_info.get("title") or vid).strip()

        with self._write_lock, self.get_connection() as conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            c = conn.cursor()
            current = c.execute("SELECT youtube_channel_id FROM tiktok_accounts WHERE id = ?", (account_id,)).fetchone()
            if current and current["youtube_channel_id"] not in (None, int(youtube_channel_id)):
                raise ValueError(f"Nguồn YouTube của [{account_note}] đã thay đổi. Bỏ qua video từ nguồn cũ.")
            if not is_recycled:
                if global_dedupe:
                    dup = c.execute(
                        """
                        SELECT id FROM video_jobs
                        WHERE LOWER(video_id) = LOWER(?)
                          AND state IN ('RESERVED', 'DOWNLOADING', 'RENDERING', 'READY', 'UPLOADING', 'COMPLETED', 'UNKNOWN')
                        LIMIT 1
                        """,
                        (vid,),
                    ).fetchone()
                else:
                    dup = c.execute(
                        """
                        SELECT id FROM video_jobs
                        WHERE account_id = ? AND LOWER(video_id) = LOWER(?)
                          AND state IN ('RESERVED', 'DOWNLOADING', 'RENDERING', 'READY', 'UPLOADING', 'COMPLETED', 'UNKNOWN')
                        LIMIT 1
                        """,
                        (int(account_id), vid),
                    ).fetchone()
                if dup:
                    return None

            c.execute(
                """
                INSERT INTO video_jobs (
                    account_id, account_note, youtube_channel_id, video_id, video_url,
                    title_original, title_final, state, is_recycled, worker_pid
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'RESERVED', ?, ?)
                """,
                (
                    int(account_id),
                    (account_note or "").strip(),
                    int(youtube_channel_id),
                    vid,
                    v_url,
                    title,
                    title,
                    1 if is_recycled else 0,
                    os.getpid(),
                ),
            )
            return int(c.lastrowid)

    def get_oldest_recyclable_video(
        self,
        youtube_channel_id: int,
        filter_mode: str = "ONLY_LONG",
    ) -> Optional[Dict[str, Any]]:
        """Tầng 3: Khi kênh cạn sạch 100% video mới và bật chế độ Xoay vòng -> lấy video đã đăng lâu nhất."""
        with self.get_connection() as conn:
            short_clause = "AND yv.is_short = 0" if filter_mode == "ONLY_LONG" else (
                "AND yv.is_short = 1" if filter_mode == "ONLY_SHORT" else ""
            )
            row = conn.execute(
                f"""
                SELECT yv.*,
                       (SELECT MAX(COALESCE(vj.completed_at, vj.created_at))
                        FROM video_jobs vj WHERE LOWER(vj.video_id) = LOWER(yv.video_id)) AS last_used_at
                FROM youtube_videos yv
                WHERE yv.youtube_channel_id = ? AND yv.is_excluded = 0 {short_clause}
                ORDER BY COALESCE(last_used_at, '1970-01-01') ASC
                LIMIT 1
                """,
                (int(youtube_channel_id),),
            ).fetchone()
            return dict(row) if row else None

    def update_video_job_state(self, job_id: int, state: str, **fields) -> bool:
        allowed = {
            "title_original", "title_final", "hashtags", "raw_path",
            "output_folder", "total_parts", "uploaded_parts", "error_message",
        }
        updates = ["state = ?", "updated_at = CURRENT_TIMESTAMP"]
        params: List[Any] = [state]
        if state == "COMPLETED":
            updates.append("completed_at = CURRENT_TIMESTAMP")
        for k, v in fields.items():
            if k in allowed and v is not None:
                updates.append(f"{k} = ?")
                params.append(v)
        params.append(int(job_id))
        with self._write_lock, self.get_connection() as conn:
            cur = conn.execute(f"UPDATE video_jobs SET {', '.join(updates)} WHERE id = ? AND state != 'COMPLETED'", params)
            return cur.rowcount > 0

    def save_render_parts(self, job_id: int, parts: List[Dict[str, Any]]):
        with self._write_lock, self.get_connection() as conn:
            c = conn.cursor()
            c.execute("DELETE FROM render_parts WHERE job_id = ?", (int(job_id),))
            for p in parts:
                c.execute(
                    """
                    INSERT INTO render_parts (job_id, part_index, file_path, duration, upload_status)
                    VALUES (?, ?, ?, ?, 'pending')
                    """,
                    (
                        int(job_id),
                        int(p.get("part_index", 1)),
                        str(p.get("file_path") or ""),
                        float(p.get("duration") or 0.0),
                    ),
                )

    def mark_youtube_video_excluded(self, video_id: str, reason: str = "restricted") -> bool:
        vid = (video_id or "").strip()
        if not vid:
            return False
        with self._write_lock, self.get_connection() as conn:
            cur = conn.execute(
                "UPDATE youtube_videos SET is_excluded = 1, exclude_reason = ? WHERE LOWER(video_id) = LOWER(?)",
                ((reason or "restricted")[:120], vid),
            )
            return cur.rowcount > 0

    def record_video_job_failure(self, job_id: int, video_id: str, error_message: str) -> bool:
        """
        Đánh dấu job FAILED; nếu cùng 1 video_id đã lỗi >= 2 lần liên tiếp thì khóa is_excluded=1
        trong bảng youtube_videos để lần sau Harvester không bốc lại video hỏng gây lặp vô tận!
        """
        self.update_video_job_state(job_id, "FAILED", error_message=(error_message or "")[:240])
        vid = (video_id or "").strip()
        if not vid:
            return False
        with self._write_lock, self.get_connection() as conn:
            fail_cnt = conn.execute(
                "SELECT COUNT(*) FROM video_jobs WHERE LOWER(video_id) = LOWER(?) AND state = 'FAILED'",
                (vid,),
            ).fetchone()[0]
            if int(fail_cnt or 0) >= 2:
                conn.execute(
                    "UPDATE youtube_videos SET is_excluded = 1, exclude_reason = ? WHERE LOWER(video_id) = LOWER(?)",
                    (f"Lỗi tải/render {fail_cnt} lần: {(error_message or '')[:60]}", vid),
                )
                return True
        return False

    def mark_job_completed_by_folder(self, folder_path: str, ma_note: str = "") -> bool:
        """Ghi nhận vĩnh viễn video_job đã đăng thành công sau khi đối chiếu chặt job_id / video_id / account_note / folder."""
        manifest_file = Path(folder_path) / "manifest.json" if folder_path else None
        if manifest_file and not manifest_file.is_file() and Path(folder_path).is_dir():
            sub_manifests = list(Path(folder_path).glob("*/manifest.json"))
            if sub_manifests:
                manifest_file = sub_manifests[0]
        job_id = None
        vid_from_manifest = ""
        note_from_manifest = ""
        if manifest_file and manifest_file.is_file():
            try:
                m_data = json.loads(manifest_file.read_text(encoding="utf-8"))
                job_id = m_data.get("job_id")
                vid_from_manifest = str(m_data.get("video_id") or "").strip()
                note_from_manifest = str(m_data.get("account_note") or "").strip()
            except Exception:
                pass
        note_clean = str(ma_note or note_from_manifest or "").strip().upper()
        folder_norm = str(Path(folder_path).resolve()).lower() if folder_path else ""
        folder_prefix = (folder_norm + os.sep) if folder_norm else ""

        def _folder_matches(row_folder: Any) -> bool:
            if not folder_norm or not row_folder:
                return False
            r_norm = str(Path(str(row_folder)).resolve()).lower()
            return r_norm == folder_norm or r_norm.startswith(folder_prefix)

        updated_ids: List[int] = []
        already_completed = False
        with self._write_lock, self.get_connection() as conn:
            c = conn.cursor()
            if job_id is not None:
                try:
                    jid_int = int(job_id)
                except Exception:
                    jid_int = 0
                if jid_int > 0:
                    row = c.execute(
                        "SELECT id, account_note, video_id, output_folder, state FROM video_jobs WHERE id = ?",
                        (jid_int,),
                    ).fetchone()
                    if row:
                        row_note = str(row["account_note"] or "").strip().upper()
                        row_vid = str(row["video_id"] or "").strip().lower()
                        note_ok = (not note_clean) or (not row_note) or (row_note == note_clean)
                        vid_ok = (not vid_from_manifest) or (not row_vid) or (row_vid == vid_from_manifest.lower())
                        folder_ok = (not folder_norm) or (not row["output_folder"]) or _folder_matches(row["output_folder"])
                        if note_ok and vid_ok and folder_ok:
                            if str(row["state"] or "").upper() == "COMPLETED":
                                already_completed = True
                            else:
                                c.execute(
                                    """
                                    UPDATE video_jobs
                                    SET state = 'COMPLETED',
                                        uploaded_parts = total_parts,
                                        updated_at = CURRENT_TIMESTAMP,
                                        completed_at = CURRENT_TIMESTAMP
                                    WHERE id = ?
                                    """,
                                    (jid_int,),
                                )
                                if c.rowcount > 0:
                                    updated_ids.append(jid_int)
                                    c.execute("UPDATE render_parts SET upload_status = 'uploaded' WHERE job_id = ?", (jid_int,))

            if not updated_ids and not already_completed and vid_from_manifest:
                if note_clean:
                    rows = c.execute(
                        """
                        SELECT id, output_folder, state FROM video_jobs
                        WHERE LOWER(video_id) = LOWER(?) AND UPPER(TRIM(account_note)) = ?
                          AND state IN ('READY', 'UPLOADING', 'COMPLETED')
                        """,
                        (vid_from_manifest, note_clean),
                    ).fetchall()
                else:
                    rows = c.execute(
                        """
                        SELECT id, output_folder, state FROM video_jobs
                        WHERE LOWER(video_id) = LOWER(?)
                          AND state IN ('READY', 'UPLOADING', 'COMPLETED')
                        """,
                        (vid_from_manifest,),
                    ).fetchall()
                scoped_rows = [r for r in rows if (not folder_norm) or (not r["output_folder"]) or _folder_matches(r["output_folder"])]
                for r in scoped_rows:
                    if str(r["state"] or "").upper() == "COMPLETED":
                        already_completed = True
                        continue
                    c.execute(
                        """
                        UPDATE video_jobs
                        SET state = 'COMPLETED',
                            uploaded_parts = total_parts,
                            updated_at = CURRENT_TIMESTAMP,
                            completed_at = CURRENT_TIMESTAMP
                        WHERE id = ?
                        """,
                        (int(r["id"]),),
                    )
                    if c.rowcount > 0:
                        updated_ids.append(int(r["id"]))
                        c.execute("UPDATE render_parts SET upload_status = 'uploaded' WHERE job_id = ?", (int(r["id"]),))

            if not updated_ids and not already_completed and folder_norm:
                if note_clean:
                    rows = c.execute(
                        """
                        SELECT id, output_folder, state FROM video_jobs
                        WHERE UPPER(TRIM(account_note)) = ? AND state IN ('READY', 'UPLOADING', 'COMPLETED')
                        """,
                        (note_clean,),
                    ).fetchall()
                else:
                    rows = c.execute(
                        "SELECT id, output_folder, state FROM video_jobs WHERE state IN ('READY', 'UPLOADING', 'COMPLETED')"
                    ).fetchall()
                for r in rows:
                    if not _folder_matches(r["output_folder"]):
                        continue
                    if str(r["state"] or "").upper() == "COMPLETED":
                        already_completed = True
                        continue
                    c.execute(
                        """
                        UPDATE video_jobs
                        SET state = 'COMPLETED',
                            uploaded_parts = total_parts,
                            updated_at = CURRENT_TIMESTAMP,
                            completed_at = CURRENT_TIMESTAMP
                        WHERE id = ?
                        """,
                        (int(r["id"]),),
                    )
                    if c.rowcount > 0:
                        updated_ids.append(int(r["id"]))
                        c.execute("UPDATE render_parts SET upload_status = 'uploaded' WHERE job_id = ?", (int(r["id"]),))

            committed = bool(updated_ids or already_completed)
            if committed and note_clean:
                d_str = datetime.now().strftime("%Y-%m-%d")
                c.execute(
                    """
                    UPDATE tiktok_accounts
                    SET last_uploaded_date = ?
                    WHERE UPPER(TRIM(COALESCE(gpm_note, ''))) = ? OR UPPER(TRIM(COALESCE(phone_note, ''))) = ?
                    """,
                    (d_str, note_clean, note_clean),
                )
        return committed

    def get_recent_video_jobs(
        self,
        limit: int = 200,
        account_id: Optional[int] = None,
        state: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        where = ["1=1"]
        params: List[Any] = []
        if account_id:
            where.append("vj.account_id = ?")
            params.append(int(account_id))
        if state:
            where.append("vj.state = ?")
            params.append(state)
        params.append(int(limit))
        with self.get_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT vj.*, yc.name AS youtube_channel_name, yc.channel_url AS youtube_channel_url
                FROM video_jobs vj
                LEFT JOIN youtube_channels yc ON vj.youtube_channel_id = yc.id
                WHERE {' AND '.join(where)}
                ORDER BY vj.id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    # =========================================================================
    # 1-CLICK LEGACY IMPORTERS (TOOL_UP_XAO & MERCEDES_SHORT_DENO)
    # =========================================================================

    def import_from_tool_up_xao(self, source_db_path: str | Path) -> Dict[str, int]:
        """Nhập dàn Nick TikTok GPM, Cookie, Follow/View 7D, Sticky VPN & Link YouTube (nếu có) từ tool_up_xao.db."""
        src_p = Path(source_db_path)
        if not src_p.is_file():
            raise FileNotFoundError(f"Không tìm thấy file DB: {src_p}")

        stats = {"accounts": 0, "youtube_channels": 0}
        src = sqlite3.connect(str(src_p))
        src.row_factory = sqlite3.Row
        try:
            tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            grp_yt_map: Dict[int, int] = {}

            if "source_links" in tables and "source_groups" in tables:
                grp_rows = {
                    int(g["id"]): dict(g)
                    for g in src.execute("SELECT * FROM source_groups").fetchall()
                }
                for lk in src.execute("SELECT * FROM source_links WHERE LOWER(platform) = 'youtube'").fetchall():
                    gid = int(lk["group_id"])
                    if gid in grp_yt_map:
                        continue
                    g_info = grp_rows.get(gid, {})
                    yt_id = self.upsert_youtube_channel(
                        channel_url=lk["url"],
                        name=lk["note"] or g_info.get("name") or "",
                        country_code=g_info.get("country_code") or "US",
                        default_hashtags=g_info.get("default_hashtags") or "",
                        pool_status="reserve",
                    )
                    grp_yt_map[gid] = yt_id
                    stats["youtube_channels"] += 1

            if "tiktok_accounts" in tables:
                for row in src.execute("SELECT * FROM tiktok_accounts").fetchall():
                    rk = dict(row)
                    gpm_id = str(rk.get("gpm_id") or "").strip()
                    if not gpm_id:
                        continue
                    with self.get_connection() as conn:
                        ex = conn.execute("SELECT id FROM tiktok_accounts WHERE gpm_id = ? LIMIT 1", (gpm_id,)).fetchone()
                        if ex:
                            continue
                    old_gid = rk.get("source_group_id")
                    mapped_yt = grp_yt_map.get(int(old_gid)) if old_gid else None
                    gpm_note = str(rk.get("gpm_note") or "").strip()
                    phone_note = str(rk.get("phone_note") or "").strip()
                    cc = extract_country_from_note(gpm_note or phone_note, "US")

                    self.add_tiktok_account(
                        phone_note=phone_note,
                        gpm_note=gpm_note,
                        gpm_id=gpm_id,
                        youtube_channel_id=mapped_yt,
                        tiktok_url=str(rk.get("tiktok_url") or ""),
                        cookies=str(rk.get("cookies") or ""),
                        followers=int(rk.get("followers") or 0),
                        views_7d=int(rk.get("views_7d") or 0),
                        status=str(rk.get("status") or ("running" if mapped_yt else "reserve")),
                        country_code=cc,
                        pinned_vpn_slug=str(rk.get("pinned_vpn_slug") or ""),
                        last_vpn_slug=str(rk.get("last_vpn_slug") or ""),
                    )
                    stats["accounts"] += 1
            return stats
        finally:
            src.close()

    def import_from_mercedes_db(self, source_db_path: str | Path) -> Dict[str, int]:
        """
        Nhập Kênh YouTube đang chạy, Kho Kênh Dự Bị (reserve_pool) và toàn bộ Lịch sử video đã render (rendered_videos)
        từ bất kỳ file SQLite Slot nào của Mercedes_short_deno -> chống đăng trùng 100% các video cũ!
        """
        src_p = Path(source_db_path)
        if not src_p.is_file():
            raise FileNotFoundError(f"Không tìm thấy file DB: {src_p}")

        stats = {"youtube_channels": 0, "reserve_channels": 0, "linked_accounts": 0, "history_videos": 0}
        src = sqlite3.connect(str(src_p))
        src.row_factory = sqlite3.Row
        try:
            tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}

            # 1. Nhập Kho Kênh Dự Bị (reserve_pool)
            if "reserve_pool" in tables:
                for rp in src.execute("SELECT * FROM reserve_pool").fetchall():
                    d = dict(rp)
                    url = str(d.get("channel_url") or "").strip()
                    uc = str(d.get("channel_id") or "").strip()
                    if not url and uc:
                        url = f"https://www.youtube.com/channel/{uc}"
                    if not url:
                        continue
                    self.upsert_youtube_channel(
                        channel_url=url,
                        name=str(d.get("name") or uc),
                        channel_id=uc,
                        avatar_url=str(d.get("avatar_url") or ""),
                        country_code=str(d.get("country_code") or "US"),
                        pool_status="discarded" if d.get("status") == "discarded" else "reserve",
                    )
                    stats["reserve_channels"] += 1

            # 2. Nhập Kênh YouTube đang chạy & tự động khớp với Nick TikTok theo Mã Note (nếu Nick đã có trong AutoTT)
            uc_to_local_yt: Dict[str, int] = {}
            if "channels" in tables:
                for ch in src.execute("SELECT * FROM channels WHERE COALESCE(active, 1) = 1").fetchall():
                    d = dict(ch)
                    url = str(d.get("channel_url") or "").strip()
                    uc = str(d.get("channel_id") or "").strip()
                    if not url and uc:
                        url = f"https://www.youtube.com/channel/{uc}"
                    if not url:
                        continue
                    note = str(d.get("note") or "").strip()
                    cc = str(d.get("country_code") or extract_country_from_note(note, "US")).strip().upper()
                    yt_id = self.upsert_youtube_channel(
                        channel_url=url,
                        name=str(d.get("name") or uc),
                        channel_id=uc,
                        avatar_url=str(d.get("avatar_url") or ""),
                        country_code=cc,
                        pool_status="reserve",
                        note=note,
                    )
                    if uc:
                        uc_to_local_yt[uc.lower()] = yt_id
                    stats["youtube_channels"] += 1

                    if note:
                        matched_acc = self.find_account_by_note(note)
                        if matched_acc and not matched_acc.get("youtube_channel_id"):
                            self.assign_youtube_channel_to_account(matched_acc["id"], yt_id, reason="mercedes_import")
                            stats["linked_accounts"] += 1

            # 3. Nhập toàn bộ Lịch sử video đã render (rendered_videos) -> khóa COMPLETED vĩnh viễn!
            if "rendered_videos" in tables:
                existing_vids = self.get_used_video_ids(global_dedupe=True)
                with self._write_lock, self.get_connection() as conn:
                    c = conn.cursor()
                    for rv in src.execute("SELECT * FROM rendered_videos").fetchall():
                        d = dict(rv)
                        vid = str(d.get("video_id") or "").strip()
                        if not vid or vid.lower() in existing_vids:
                            continue
                        existing_vids.add(vid.lower())
                        ch_note = str(d.get("channel_note") or "").strip()
                        uc_low = str(d.get("channel_id") or "").strip().lower()
                        yt_fk = uc_to_local_yt.get(uc_low)
                        acc = self.find_account_by_note(ch_note) if ch_note else None
                        c.execute(
                            """
                            INSERT INTO video_jobs (
                                account_id, account_note, youtube_channel_id, video_id, video_url,
                                title_original, title_final, state, completed_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'COMPLETED', COALESCE(NULLIF(?, ''), CURRENT_TIMESTAMP))
                            """,
                            (
                                acc["id"] if acc else None,
                                ch_note,
                                yt_fk,
                                vid,
                                str(d.get("video_url") or f"https://www.youtube.com/watch?v={vid}"),
                                str(d.get("title") or vid),
                                str(d.get("title") or vid),
                                str(d.get("rendered_at") or ""),
                            ),
                        )
                        stats["history_videos"] += 1
            return stats
        finally:
            src.close()


db_manager = DatabaseManager()
