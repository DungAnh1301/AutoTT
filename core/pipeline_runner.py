# -*- coding: utf-8 -*-
"""
Overlapped Streaming Pipeline Runner for AutoTT (`core/pipeline_runner.py`) — Upgraded post 3-AI Audit:
1. Async CLI Caption Prefetch triggered BEFORE `yt-dlp` download starts (0s wait at GPU render!).
2. SSD & Upload Queue Backpressure (`max_ready_backlog` + `min_free_disk_gb`): Prevents rendering 50+ folders ahead of GPM Upload!
3. Broken-video Auto-Exclusion after 2 failures (`record_video_job_failure`).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import shutil
import threading
import time
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QThread, Signal

from config.settings import DOWNLOADS_DIR, OUTPUTS_DIR, load_render_config
from core.ai_title_writer import prefetch_caption_async, reset_cli_circuit_breakers
from core.video_renderer import render_youtube_job
from core.yt_downloader import download_youtube_video
from core.yt_harvester import yt_harvester
from data.db_manager import db_manager


def _has_real_mp4(folder: Path) -> bool:
    """Kiểm tra thư mục thành phẩm có ít nhất 1 file .mp4 hoàn chỉnh (> 0 byte, không phải .tmp_)."""
    try:
        for f in folder.iterdir():
            if f.is_file() and f.suffix.lower() == ".mp4" and not f.name.startswith(".tmp_"):
                if f.stat().st_size > 0:
                    return True
    except Exception:
        return False
    return False


def _matches_render_account(folder: Path, account_id: int, note: str) -> bool:
    manifest = folder / "manifest.json"
    if not manifest.exists():
        return True
    try:
        info = json.loads(manifest.read_text(encoding="utf-8-sig"))
        owner = info.get("account_id")
        saved_note = str(info.get("account_note") or "").strip()
        return (owner is None or int(owner) == account_id) and (not saved_note or saved_note.casefold() == note.casefold())
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def find_ready_unuploaded_folder_for_note(outputs_root: Path, ma_note: str) -> Optional[Path]:
    """Tìm thư mục thành phẩm đã render xong (READY, có ít nhất 1 file .mp4 thật) chưa đăng của 1 nick."""
    target_note = str(ma_note or "").strip().upper()
    if not target_note or not outputs_root.is_dir():
        return None
    for note_dir in outputs_root.iterdir():
        if not note_dir.is_dir() or note_dir.name.strip().upper() != target_note:
            continue
        subs = sorted((s for s in note_dir.iterdir() if s.is_dir()), key=lambda p: p.stat().st_mtime, reverse=True)
        for sub in subs:
            if (sub / "uploaded.txt").exists():
                continue
            if any((sub / m).exists() for m in ("CAN_DANG_NHAP_LAI.txt", "MAT_GPM.txt", "LOG_LOI_DANG.txt")):
                continue
            if not _has_real_mp4(sub):
                continue
            st_f = sub / "render_state.json"
            if st_f.is_file():
                try:
                    st = json.loads(st_f.read_text(encoding="utf-8"))
                    if str(st.get("status") or "").lower() == "finished":
                        return sub
                except Exception:
                    pass
            else:
                return sub
    return None


def list_ready_unuploaded_notes(
    outputs_root: Path,
    allowed_notes: Optional[set[str]] = None,
) -> list[str]:
    """Trả về danh sách mã kênh đang có video thành phẩm chờ GPM đăng (dùng cho log dễ hiểu)."""
    if not outputs_root.is_dir():
        return []
    scope = {str(n).strip().upper() for n in allowed_notes if str(n).strip()} if allowed_notes is not None else None
    notes: list[str] = []
    for note_dir in outputs_root.iterdir():
        if not note_dir.is_dir() or note_dir.name.lower() in ("test_v32", "del_output", "blackbox_diagnostics"):
            continue
        note_key = note_dir.name.strip().upper()
        if scope is not None and note_key not in scope:
            continue
        for sub in note_dir.iterdir():
            if not sub.is_dir() or (sub / "uploaded.txt").exists():
                continue
            if any((sub / m).exists() for m in ("CAN_DANG_NHAP_LAI.txt", "MAT_GPM.txt", "LOG_LOI_DANG.txt")):
                continue
            if not _has_real_mp4(sub):
                continue
            st_f = sub / "render_state.json"
            ready = True
            if st_f.is_file():
                try:
                    st = json.loads(st_f.read_text(encoding="utf-8"))
                    ready = str(st.get("status") or "").lower() == "finished"
                except Exception:
                    ready = False
            if ready:
                notes.append(note_dir.name.strip())
                break
    return notes


def count_ready_unuploaded_folders(
    outputs_root: Path,
    allowed_notes: Optional[set[str]] = None,
) -> int:
    """Đếm số thư mục thành phẩm đã render xong (READY, có .mp4 thật) đang xếp hàng chờ GPM Upload."""
    if not outputs_root.is_dir():
        return 0
    scope = {str(n).strip().upper() for n in allowed_notes if str(n).strip()} if allowed_notes is not None else None
    cnt = 0
    for note_dir in outputs_root.iterdir():
        if not note_dir.is_dir() or note_dir.name.lower() in ("test_v32", "del_output", "blackbox_diagnostics"):
            continue
        if scope is not None and note_dir.name.strip().upper() not in scope:
            continue
        for sub in note_dir.iterdir():
            if not sub.is_dir() or (sub / "uploaded.txt").exists():
                continue
            if any((sub / m).exists() for m in ("CAN_DANG_NHAP_LAI.txt", "MAT_GPM.txt", "LOG_LOI_DANG.txt")):
                continue
            if not _has_real_mp4(sub):
                continue
            st_f = sub / "render_state.json"
            if st_f.is_file():
                try:
                    st = json.loads(st_f.read_text(encoding="utf-8"))
                    if str(st.get("status") or "").lower() == "finished":
                        cnt += 1
                except Exception:
                    pass
            else:
                cnt += 1
    return cnt


class AutoTTPipelineWorker(QThread):
    log_signal = Signal(str)
    progress_signal = Signal(int, int, str)
    channel_started_signal = Signal(str, str)
    channel_ready_signal = Signal(str, str)
    channel_exhausted_signal = Signal(int, str, str)
    finished_signal = Signal(int, int, int)
    backlog_stall_signal = Signal(int)

    def __init__(
        self,
        accounts: List[Dict[str, Any]],
        render_config: Optional[Dict[str, Any]] = None,
        auto_swap_on_exhausted: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self.accounts = list(accounts or [])
        self.render_config = dict(load_render_config())
        if render_config:
            self.render_config.update(render_config)
        self.auto_swap_on_exhausted = bool(auto_swap_on_exhausted)
        self.session_id = self.accounts[0].get("render_session_id") if self.accounts else None
        self._ready_folders = {}
        self._cancelled = False
        self._bp_lock = threading.Lock()

    def cancel(self):
        self._cancelled = True

    def is_cancelled(self) -> bool:
        return self._cancelled

    def _log(self, msg: str):
        self.log_signal.emit(msg)

    def _status(self, account_id, status):
        if not self.session_id:
            return True
        return db_manager.set_render_session_status(self.session_id, account_id, status)

    def _announce_ready(self, account_id, note, folder):
        if self.session_id:
            marked = db_manager.mark_render_folder_status(self.session_id, account_id, folder, "ready")
            if not marked:
                if account_id in db_manager.get_render_session_done_ids(self.session_id):
                    return
                if not db_manager.render_session_upload_matches(self.session_id, account_id, folder):
                    self._status(account_id, "failed")
                    self._log(f"⚠️ [{note}] Kiểm tra thư mục hoặc lỗi đăng của phiên trước khi chạy lại.")
                    return
            with self._bp_lock:
                self._ready_folders[account_id] = Path(folder)
        self.channel_ready_signal.emit(note, str(folder))

    def _render_started(self, job, folder):
        if self.session_id:
            db_manager.update_video_job_state(job["job_id"], "RENDERING", output_folder=folder)
        self.channel_started_signal.emit(job["account_note"], folder)

    def _wait_for_backpressure(self):
        """
        Điều tiết thông minh (Backpressure):
        - Khi chạy Cuốn Chiếu ('Render cái Đăng luôn'), nếu trong outputs/ đã có sẵn >= max_ready_backlog (mặc định 4)
          kênh thành phẩm chờ GPM đăng, tạm ghìm nhịp Render/Tải để không phình ổ SSD!
        - Đồng thời bảo vệ dung lượng trống ổ đĩa >= min_free_disk_gb (mặc định 10 GB).
        """
        auto_up = bool(self.render_config.get("auto_upload_after_render", True))
        max_backlog = max(2, int(self.render_config.get("max_ready_backlog", 4) or 4))
        min_free_bytes = max(3, int(self.render_config.get("min_free_disk_gb", 10) or 10)) * (1024 ** 3)
        active_notes = {
            str(a.get("gpm_note") or a.get("phone_note") or "").strip().upper()
            for a in self.accounts
            if str(a.get("gpm_note") or a.get("phone_note") or "").strip()
        }
        wait_start = 0.0
        last_ping = 0.0

        while not self._cancelled:
            with self._bp_lock:
                try:
                    free_b = shutil.disk_usage(OUTPUTS_DIR).free
                except Exception:
                    free_b = min_free_bytes + 1

                if self.session_id and auto_up:
                    terminal = (db_manager.get_render_session_terminal_ids(self.session_id)
                                if len(self._ready_folders) >= max_backlog else set())
                    self._ready_folders = {
                        aid: folder for aid, folder in self._ready_folders.items()
                        if aid not in terminal and folder.is_dir() and not (folder / "uploaded.txt").exists()
                        and _has_real_mp4(folder)
                    }
                    ready_notes = [folder.parent.name for folder in self._ready_folders.values()]
                else:
                    ready_notes = list_ready_unuploaded_notes(OUTPUTS_DIR, allowed_notes=active_notes) if auto_up else []
                ready_cnt = len(ready_notes)
                if free_b >= min_free_bytes and (not auto_up or ready_cnt < max_backlog):
                    if wait_start > 0:
                        waited = time.monotonic() - wait_start
                        self._log(f"▶️ [HẾT DELAY] Tiếp tục chạy sau {waited:.1f}s chờ giải phóng hàng đợi/ổ đĩa.")
                    return

            now = time.monotonic()
            if wait_start == 0.0:
                wait_start = now
                last_ping = now
                if free_b < min_free_bytes:
                    self._log(f"⏳ [DELAY Ổ CỨNG] Dung lượng trống còn {free_b / (1024**3):.1f}GB -> Tạm dừng đợi Upload xóa bớt file...")
                else:
                    names_txt = ", ".join(ready_notes[:8]) + ("..." if len(ready_notes) > 8 else "")
                    self._log(
                        f"⏳ [DELAY HÀNG ĐỢI] Đang có sẵn {ready_cnt}/{max_backlog} kênh thành phẩm chờ GPM đăng"
                        + (f" ({names_txt})" if names_txt else "")
                        + " -> Tạm nghỉ 2.5s/nhịp (mở tab Đăng video để xem tiến độ GPM)..."
                    )
                    self.backlog_stall_signal.emit(int(ready_cnt))
            elif now - last_ping >= 15.0:
                last_ping = now
                waited = now - wait_start
                names_txt = ", ".join(ready_notes[:8]) + ("..." if len(ready_notes) > 8 else "")
                self._log(
                    f"⏳ [DELAY] Vẫn đang chờ ({waited:.0f}s) — Hàng đợi: {ready_cnt}/{max_backlog}"
                    + (f" ({names_txt})" if names_txt else "")
                    + f", Trống SSD: {free_b / (1024**3):.1f}GB..."
                )
            time.sleep(2.5)

    def run(self):
        try:
            self._run_pipeline()
        except Exception as exc:
            self._cancelled = True
            self._log(f"❌ Dừng phiên để bảo toàn tiến độ: {exc}")
            self.finished_signal.emit(0, 1, 0)

    def _run_pipeline(self):
        reset_cli_circuit_breakers()
        eligible_accounts: List[Dict[str, Any]] = []
        seen = db_manager.get_render_session_done_ids(self.session_id) if self.session_id else set()
        for acc in self.accounts:
            if self._cancelled:
                break
            aid = int(acc["id"])
            if aid in seen:
                continue
            seen.add(aid)
            note = (acc.get("gpm_note") or acc.get("phone_note") or f"Acc_{acc.get('id')}").strip()
            st = (acc.get("status") or "running").lower()
            if st in ("paused", "graduated"):
                self._status(aid, "failed")
                self._log(f"⏸️ [{note}] Đang ở trạng thái '{st}' -> Bỏ qua.")
                continue
            if not acc.get("youtube_channel_id"):
                self._status(aid, "failed")
                self._log(f"⚠️ [{note}] Chưa gắn link Kênh YouTube -> Bỏ qua.")
                continue
            saved_folder = acc.get("render_session_folder")
            if saved_folder:
                existing_ready = Path(saved_folder).resolve()
                if (existing_ready.parent != (OUTPUTS_DIR / note).resolve()
                        or (existing_ready / "uploaded.txt").exists() or not _has_real_mp4(existing_ready)):
                    self._status(aid, "failed")
                    self._log(f"⚠️ [{note}] Không tìm thấy đúng thành phẩm của phiên. Kiểm tra kho trước khi chạy lại.")
                    continue
                state_file = existing_ready / "render_state.json"
                try:
                    finished = not state_file.exists() or json.loads(state_file.read_text(encoding="utf-8")).get("status") == "finished"
                except (OSError, ValueError, AttributeError):
                    finished = False
                if not finished:
                    self._status(aid, "failed")
                    self._log(f"⚠️ [{note}] Lô đăng dở chưa render đủ phần. Kiểm tra tiến độ trước khi chạy lại.")
                    continue
            else:
                existing_ready = find_ready_unuploaded_folder_for_note(OUTPUTS_DIR, note)
            if existing_ready is not None:
                if self.session_id and not _matches_render_account(existing_ready, aid, note):
                    self._status(aid, "failed")
                    self._log(f"⚠️ [{note}] Không xác minh được chủ thư mục {existing_ready.name}. Kiểm tra kho trước khi đăng.")
                    continue
                self._log(
                    f"📦 [{note}] Đã có sẵn video thành phẩm chưa đăng ({existing_ready.name}) "
                    f"-> Bỏ qua tải/render mới, đẩy thẳng sang hàng đợi Đăng!"
                )
                self._announce_ready(aid, note, str(existing_ready.resolve()))
                continue
            eligible_accounts.append(acc)

        total = len(eligible_accounts)
        if total == 0:
            self._log("ℹ️ Không có kênh nào cần chạy trong lượt này.")
            self.finished_signal.emit(0, 0, 0)
            return

        prefetch_workers = max(1, min(3, int(self.render_config.get("prefetch_workers", 2) or 2)))
        # Gối đầu tải 3-4 video sẵn sàng chờ render (không tải tràn hết cả danh sách!)
        ready_for_render_q: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue(maxsize=4)
        account_q: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        for acc in eligible_accounts:
            account_q.put(acc)

        stats_lock = threading.Lock()
        counts = {"ok": 0, "fail": 0, "exhausted": 0, "processed": 0}

        filter_mode = str(self.render_config.get("filter_mode") or "ONLY_LONG")
        global_dedupe = bool(self.render_config.get("global_dedupe", True))
        recycle_mode = bool(self.render_config.get("recycle_when_exhausted", False))
        ai_mode = str(self.render_config.get("ai_title_mode") or "keep_original")

        def _prefetch_worker_loop():
            while not self._cancelled:
                self._wait_for_backpressure()
                if self._cancelled:
                    return
                try:
                    acc = account_q.get_nowait()
                except queue.Empty:
                    return

                aid = int(acc["id"])
                note = (acc.get("gpm_note") or acc.get("phone_note") or f"Acc_{aid}").strip()
                job_id = None
                try:
                    if not self._status(aid, "running"):
                        continue
                    pick = yt_harvester.pick_and_reserve_video_for_account(
                        account_id=aid,
                        filter_mode_override=filter_mode,
                        global_dedupe=global_dedupe,
                        recycle_when_exhausted=recycle_mode,
                        auto_swap_reserve_on_exhausted=self.auto_swap_on_exhausted,
                        log_func=self._log,
                        is_cancelled=self.is_cancelled,
                    )
                    if not pick.get("success"):
                        self._status(aid, "pending" if pick.get("cancelled") else "failed")
                        with stats_lock:
                            counts["processed"] += 1
                            if pick.get("exhausted"):
                                counts["exhausted"] += 1
                            elif not pick.get("cancelled"):
                                counts["fail"] += 1
                            cur_p = counts["processed"]
                        if pick.get("exhausted"):
                            self._log(f"⚠️ {pick.get('message')}")
                            self.channel_exhausted_signal.emit(aid, note, pick.get("message") or "Cạn kênh")
                        elif not pick.get("cancelled"):
                            self._log(f"❌ [{note}] {pick.get('message')}")
                        self.progress_signal.emit(cur_p, total, f"Đã xử lý {cur_p}/{total} kênh")
                        continue

                    job_id = int(pick["job_id"])
                    if self.session_id and not db_manager.bind_render_session_job(self.session_id, aid, job_id):
                        raise RuntimeError("Không thể gắn video vào phiên. Kiểm tra tiến độ cũ.")
                    vid = pick["video_id"]

                    # KÍCH HOẠT NGAY CLI LOCAL VIẾT TIÊU ĐỀ SONG SONG LÚC ĐANG TẢI VIDEO!
                    prefetch_caption_async(
                        original_title=pick["title_original"],
                        country_code=pick.get("country_code") or "US",
                        custom_hashtags=pick.get("default_hashtags") or "",
                        ai_mode=ai_mode,
                        video_id=vid,
                        log_func=self._log,
                    )

                    db_manager.update_video_job_state(job_id, "DOWNLOADING")
                    self._log(f"📥 [{note}] Đang tải gối đầu video YouTube ({vid})...")
                    t_dl = time.monotonic()

                    dl_res = download_youtube_video(
                        video_id=vid,
                        video_url=pick["video_url"],
                        output_dir=DOWNLOADS_DIR,
                        log_func=self._log,
                        note_prefix=note,
                        is_cancelled=self.is_cancelled,
                        duration_sec=int(pick.get("duration") or 0),
                    )
                    if not dl_res.get("success"):
                        self._status(aid, "pending" if dl_res.get("cancelled") else "failed")
                        if dl_res.get("cancelled"):
                            db_manager.update_video_job_state(job_id, "FAILED", error_message="Đã hủy")
                        else:
                            db_manager.record_video_job_failure(
                                job_id, vid, dl_res.get("message") or "Lỗi tải YouTube"
                            )
                        with stats_lock:
                            counts["processed"] += 1
                            if not dl_res.get("cancelled"):
                                counts["fail"] += 1
                            cur_p = counts["processed"]
                        if not dl_res.get("cancelled"):
                            self._log(f"❌ [{note}] {dl_res.get('message')}")
                        self.progress_signal.emit(cur_p, total, f"Đã xử lý {cur_p}/{total} kênh")
                        continue

                    raw_file = dl_res["file_path"]
                    dl_sec = time.monotonic() - t_dl
                    try:
                        sz_mb = os.path.getsize(raw_file) / (1024 * 1024)
                    except Exception:
                        sz_mb = 0.0
                    if not dl_res.get("cached_disk"):
                        self._log(f"✅ [{note}] Tải xong {vid} ({sz_mb:.1f} MB trong {dl_sec:.1f}s)")
                    db_manager.update_video_job_state(job_id, "RENDERING", raw_path=raw_file)
                    pick["raw_path"] = raw_file

                    q_wait_t0 = 0.0
                    while not self._cancelled:
                        try:
                            ready_for_render_q.put(pick, timeout=0.5)
                            if q_wait_t0 > 0:
                                self._log(f"▶️ [{note}] GPU đã rảnh (chờ {time.monotonic() - q_wait_t0:.1f}s) -> Vào lượt render!")
                            break
                        except queue.Full:
                            if q_wait_t0 == 0.0:
                                q_wait_t0 = time.monotonic()
                                self._log(f"⏳ [{note}] Đã tải xong, đang xếp hàng chờ GPU render xong kênh trước...")
                            continue
                    else:
                        db_manager.update_video_job_state(job_id, "FAILED", error_message="Đã hủy")
                        self._status(aid, "pending")
                except Exception as exc:
                    if job_id:
                        db_manager.update_video_job_state(job_id, "FAILED", error_message=str(exc))
                    self._status(aid, "failed")
                    with stats_lock:
                        counts["processed"] += 1
                        counts["fail"] += 1
                        cur_p = counts["processed"]
                    self._log(f"❌ [{note}] Lỗi luồng tải gối đầu: {exc}")
                    self.progress_signal.emit(cur_p, total, f"Đã xử lý {cur_p}/{total} kênh")
                finally:
                    account_q.task_done()

        threads = [
            threading.Thread(target=_prefetch_worker_loop, name=f"YTPrefetch-{i+1}", daemon=True)
            for i in range(prefetch_workers)
        ]
        for t in threads:
            t.start()

        def _watch_prefetch_done():
            for t in threads:
                t.join()
            while not self._cancelled:
                try:
                    ready_for_render_q.put(None, timeout=0.5)
                    break
                except queue.Full:
                    continue

        threading.Thread(target=_watch_prefetch_done, daemon=True).start()

        while not self._cancelled:
            self._wait_for_backpressure()
            if self._cancelled:
                break
            try:
                item = ready_for_render_q.get(timeout=0.5)
            except queue.Empty:
                continue

            if item is None:
                break

            job_id = int(item["job_id"])
            aid = int(item["account_id"])
            vid = str(item["video_id"])
            note = item["account_note"]
            raw_path = item["raw_path"]

            t0 = time.monotonic()

            try:
                res = render_youtube_job(
                    job_info=item,
                    raw_video_path=raw_path,
                    render_cfg=self.render_config,
                    output_base_dir=OUTPUTS_DIR,
                    log_func=self._log,
                    is_cancelled=self.is_cancelled,
                    cleanup_raw_after=True,
                    on_render_started=lambda folder: self._render_started(item, folder),
                )
            except Exception as exc:
                res = {"success": False, "message": str(exc)}

            with stats_lock:
                counts["processed"] += 1
                cur_p = counts["processed"]
                if res.get("success"):
                    counts["ok"] += 1
                elif not res.get("cancelled"):
                    counts["fail"] += 1

            if res.get("success"):
                out_folder = res["output_folder"]
                parts = res["parts"]
                db_manager.update_video_job_state(
                    job_id,
                    "READY",
                    title_final=res.get("caption_final") or "",
                    output_folder=out_folder,
                    total_parts=res.get("total_parts") or len(parts),
                )
                db_manager.save_render_parts(job_id, parts)
                elapsed = time.monotonic() - t0
                self._log(
                    f"🏆 [{note}] Render hoàn tất {len(parts)} Part trong {elapsed:.1f}s -> Đẩy sang hàng đợi Đăng!"
                )
                self._announce_ready(aid, note, out_folder)
            else:
                if res.get("cancelled"):
                    db_manager.update_video_job_state(job_id, "FAILED", error_message="Đã hủy")
                    self._status(aid, "pending")
                else:
                    db_manager.record_video_job_failure(
                        job_id, vid, res.get("message") or "Render thất bại"
                    )
                    self._status(aid, "failed")
                    self._log(f"❌ [{note}] {res.get('message')}")

            with stats_lock:
                ok_snap = counts["ok"]
            self.progress_signal.emit(cur_p, total, f"Hoàn tất {cur_p}/{total} kênh (Xong: {ok_snap})")

        # Đảm bảo xả sạch các job còn nằm trong hàng đợi khi hủy để không kẹt RENDERING / sót raw
        if self._cancelled:
            for t in threads:
                t.join(timeout=3.0)
            while True:
                try:
                    leftover = ready_for_render_q.get_nowait()
                except queue.Empty:
                    break
                if isinstance(leftover, dict):
                    ljid = leftover.get("job_id")
                    if ljid:
                        try:
                            db_manager.update_video_job_state(int(ljid), "FAILED", error_message="Đã hủy")
                            self._status(leftover["account_id"], "pending")
                        except Exception:
                            pass
                    lrp = str(leftover.get("raw_path") or "").strip()
                    if lrp and os.path.isfile(lrp):
                        try:
                            os.remove(lrp)
                        except Exception:
                            pass
        else:
            for t in threads:
                t.join(timeout=5.0)

        with stats_lock:
            ok_tot, fail_tot, exh_tot = counts["ok"], counts["fail"], counts["exhausted"]
        self.finished_signal.emit(ok_tot, fail_tot, exh_tot)
