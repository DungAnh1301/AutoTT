# -*- coding: utf-8 -*-
"""
Smart YouTube Channel Harvester for AutoTT (Upgraded post 3-AI Audit).
- Distinguishes transient network/cookie errors from genuine channel exhaustion (NEVER false-marks exhausted or swaps channel on network drop!).
- Verifies full `/watch?v=` access restrictions (`subscriber_only`, `age_limit >= 18`, `is_live`/`is_upcoming`, `private`) BEFORE locking `RESERVED`.
- Snapshots account/VPN binding at reservation time so mid-pipeline channel swaps never corrupt in-flight uploads.
"""

from __future__ import annotations

import os
import re
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from core.source_service import download_channel_avatar, normalize_youtube_input
from core.yt_downloader import ensure_deno_binary, get_active_youtube_cookie_file
from data.db_manager import db_manager


def _base_ydl_flat_opts(cookie_file: Optional[str] = None) -> Dict[str, Any]:
    opts: Dict[str, Any] = {
        "extract_flat": True,
        "skip_download": True,
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 12,
        "ignoreerrors": True,
        "headers": {"Accept-Language": "*"},
    }
    if cookie_file and os.path.isfile(cookie_file):
        opts["cookiefile"] = cookie_file
    return opts


def _get_max_video_duration_sec() -> int:
    try:
        from config.settings import load_render_config
        mins = int(load_render_config().get("max_video_duration_min", 120) or 0)
        return max(0, mins * 60)
    except Exception:
        return 120 * 60


def is_excluded_youtube_entry(entry: Dict[str, Any], max_duration_sec: Optional[int] = None) -> Tuple[bool, str]:
    url_str = str(entry.get("url") or entry.get("webpage_url") or "")
    dur = entry.get("duration") or 0

    availability = str(entry.get("availability") or "").lower()
    if availability in ("subscriber_only", "needs_auth", "premium_only", "private", "unlisted"):
        if availability != "unlisted":
            return True, f"Giới hạn ({availability})"
    if "/membership" in url_str.lower():
        return True, "Video hội viên"

    age_limit = int(entry.get("age_limit") or 0)
    if age_limit >= 18:
        return True, "Giới hạn độ tuổi 18+"

    live_status = str(entry.get("live_status") or "").lower()
    if live_status in ("is_upcoming", "is_live", "post_live"):
        return True, f"Live/Premiere ({live_status})"

    was_live = bool(entry.get("was_live"))
    if was_live and dur and float(dur) > 3600:
        return True, f"Livestream dài ({int(float(dur)//60)}p)"

    eff_max_dur = _get_max_video_duration_sec() if max_duration_sec is None else int(max_duration_sec)
    if eff_max_dur > 0 and dur and float(dur) > eff_max_dur:
        return True, f"Video quá dài ({int(float(dur)//60)}p > {eff_max_dur//60}p)"

    title = str(entry.get("title") or "").strip().lower()
    if title in ("[private video]", "[deleted video]", "private video", "deleted video"):
        return True, "Video ẩn/đã xóa"

    return False, ""


def classify_is_short(entry: Dict[str, Any]) -> bool:
    dur = float(entry.get("duration") or 0)
    title = str(entry.get("title") or entry.get("title_original") or "").lower()
    url_str = str(entry.get("url") or entry.get("video_url") or entry.get("webpage_url") or "").lower()
    return ("#shorts" in title) or ("/shorts/" in url_str) or (0 < dur <= 62)


def fetch_and_verify_watch_metadata(
    video_id: str,
    fallback_title: str,
    cookie_file: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Truy vấn trực tiếp `/watch?v=<id>` để:
    1. Lấy tiêu đề gốc chuẩn ngôn ngữ của tác giả (không bị YouTube tự dịch).
    2. Kiểm tra chính xác quyền truy cập (chặn Hội viên ẩn, Age-gate 18+, Premiere/Live) TRƯỚC KHI khóa RESERVED!
    """
    import yt_dlp

    opts = _base_ydl_flat_opts(cookie_file)
    opts["extract_flat"] = False
    opts["socket_timeout"] = 9
    opts["ignoreerrors"] = False

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
        if not isinstance(info, dict):
            return {"ok": True, "restricted": False, "title": fallback_title, "duration": 0}

        excl, reason = is_excluded_youtube_entry(info)
        if excl:
            return {"ok": False, "restricted": True, "reason": reason, "title": fallback_title, "duration": 0}

        real_title = (
            info.get("original_title")
            or info.get("title")
            or info.get("fulltitle")
            or fallback_title
        )
        return {
            "ok": True,
            "restricted": False,
            "title": str(real_title or fallback_title).strip(),
            "duration": int(info.get("duration") or 0),
            "channel_id": str(info.get("channel_id") or "").strip(),
            "channel_name": str(info.get("channel") or info.get("uploader") or "").strip(),
            "upload_date": str(info.get("upload_date") or "").strip(),
        }
    except Exception as exc:
        err_low = str(exc).lower()
        restricted_markers = (
            "members-only", "join this channel", "sign in to confirm your age",
            "private video", "video unavailable", "premieres in", "this live event",
        )
        if any(m in err_low for m in restricted_markers):
            return {"ok": False, "restricted": True, "reason": str(exc)[:100], "title": fallback_title, "duration": 0}
        # Nếu chỉ là timeout nhẹ khi đọc metadata phụ -> vẫn cho phép dùng fallback_title
        return {"ok": True, "restricted": False, "title": fallback_title, "duration": 0}


class SmartYouTubeHarvester:
    def resolve_and_enrich_channel(
        self,
        channel_db_id: int,
        log_func: Optional[Callable[[str], None]] = None,
    ) -> Optional[Dict[str, Any]]:
        import yt_dlp

        ensure_deno_binary()
        ch = db_manager.get_youtube_channel(channel_db_id)
        if not ch:
            return None

        norm = normalize_youtube_input(ch.get("channel_url") or ch.get("channel_id") or "")
        cookie_file = get_active_youtube_cookie_file()

        if norm.get("video_id_hint"):
            vid_meta = fetch_and_verify_watch_metadata(norm["video_id_hint"], "", cookie_file=cookie_file)
            uc = vid_meta.get("channel_id") or ""
            cname = vid_meta.get("channel_name") or ""
            if uc:
                clean_url = f"https://www.youtube.com/channel/{uc}"
                db_manager.update_youtube_channel(
                    channel_db_id,
                    channel_id=uc,
                    channel_url=clean_url,
                    name=cname or ch.get("name") or uc,
                )
                ch = db_manager.get_youtube_channel(channel_db_id) or ch

        # Nếu kênh đã có đủ UC ID và Avatar hợp lệ thì không tốn thêm request enrich mỗi lượt chạy!
        if ch.get("channel_id") and ch.get("avatar_path") and os.path.isfile(str(ch.get("avatar_path"))):
            return ch

        scan_url = str(ch.get("channel_url") or "").rstrip("/")
        if not scan_url:
            return ch
        scan_url_probe = scan_url if ("/watch" in scan_url or scan_url.endswith(("/videos", "/shorts"))) else (scan_url + "/videos")

        opts = _base_ydl_flat_opts(cookie_file)
        opts["playlistend"] = 3
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(scan_url_probe, download=False)
            if isinstance(info, dict):
                uc = str(info.get("channel_id") or ch.get("channel_id") or "").strip()
                cname = str(info.get("channel") or info.get("uploader") or info.get("title") or "").strip()
                cname = re.sub(r"\s*-\s*(Videos|Shorts)$", "", cname, flags=re.IGNORECASE).strip()
                av_url = str(ch.get("avatar_url") or "").strip()
                thumbs = info.get("thumbnails") or []
                if thumbs and isinstance(thumbs, list):
                    av_url = str(thumbs[-1].get("url") or av_url).strip()

                local_av = str(ch.get("avatar_path") or "").strip()
                if av_url and (not local_av or not os.path.isfile(local_av)):
                    local_av = download_channel_avatar(av_url, channel_db_id) or local_av

                updates: Dict[str, Any] = {}
                if uc and uc.startswith("UC"):
                    updates["channel_id"] = uc
                if cname and cname != ch.get("name"):
                    updates["name"] = cname
                if av_url:
                    updates["avatar_url"] = av_url
                if local_av:
                    updates["avatar_path"] = local_av
                if updates:
                    db_manager.update_youtube_channel(channel_db_id, **updates)
                    if log_func:
                        log_func(f"✅ Đã đồng bộ kênh YouTube: {updates.get('name') or ch.get('name')} ({uc or 'OK'})")
        except Exception:
            pass

        return db_manager.get_youtube_channel(channel_db_id)

    def _convert_raw_entries(self, raw_entries: List[Dict[str, Any]], base_offset: int = 0) -> List[Dict[str, Any]]:
        converted: List[Dict[str, Any]] = []
        for idx, e in enumerate(raw_entries):
            if not isinstance(e, dict):
                continue
            vid = str(e.get("id") or "").strip()
            if not vid or len(vid) > 20:
                continue
            excl, reason = is_excluded_youtube_entry(e)
            is_sh = classify_is_short(e)
            thumbs = e.get("thumbnails") or []
            thumb_u = str(thumbs[-1].get("url") or "") if (isinstance(thumbs, list) and thumbs) else ""
            converted.append({
                "video_id": vid,
                "title_original": str(e.get("original_title") or e.get("title") or vid).strip(),
                "duration": int(e.get("duration") or 0),
                "is_short": is_sh,
                "upload_date": str(e.get("upload_date") or ""),
                "video_url": f"https://www.youtube.com/watch?v={vid}",
                "thumbnail_url": thumb_u,
                "is_excluded": excl,
                "exclude_reason": reason,
                "position_idx": base_offset + idx,
            })
        return converted

    def _select_best_candidate(
        self,
        candidates: List[Dict[str, Any]],
        used_ids: Set[str],
        filter_mode: str,
    ) -> Optional[Dict[str, Any]]:
        fresh_long: List[Dict[str, Any]] = []
        fresh_short: List[Dict[str, Any]] = []
        max_dur_sec = _get_max_video_duration_sec()

        for c in candidates:
            vid = str(c.get("video_id") or "").strip().lower()
            if not vid or vid in used_ids:
                continue
            if c.get("is_excluded"):
                continue
            c_dur = float(c.get("duration") or 0)
            if max_dur_sec > 0 and c_dur > max_dur_sec:
                continue
            if bool(c.get("is_short")):
                fresh_short.append(c)
            else:
                fresh_long.append(c)

        mode = (filter_mode or "ONLY_LONG").upper()
        if mode == "ONLY_LONG":
            return fresh_long[0] if fresh_long else None
        if mode == "ONLY_SHORT":
            return fresh_short[0] if fresh_short else None
        if mode == "PRIORITY_LONG":
            return fresh_long[0] if fresh_long else (fresh_short[0] if fresh_short else None)
        combined = fresh_long + fresh_short
        return combined[0] if combined else None

    def pick_and_reserve_video_for_account(
        self,
        account_id: int,
        filter_mode_override: Optional[str] = None,
        global_dedupe: bool = True,
        recycle_when_exhausted: bool = False,
        auto_swap_reserve_on_exhausted: bool = False,
        log_func: Optional[Callable[[str], None]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        import yt_dlp

        ensure_deno_binary()
        acc = db_manager.get_tiktok_account(account_id)
        if not acc:
            return {"success": False, "message": f"Không tìm thấy Nick ID #{account_id}"}

        ma_note = (acc.get("gpm_note") or acc.get("phone_note") or f"Acc_{account_id}").strip()
        yt_db_id = acc.get("youtube_channel_id")
        if not yt_db_id:
            return {"success": False, "message": f"Nick [{ma_note}] chưa gắn link Kênh YouTube!"}

        ch = self.resolve_and_enrich_channel(int(yt_db_id), log_func=log_func)
        if not ch:
            return {"success": False, "message": f"Kênh YouTube gắn với [{ma_note}] không tồn tại!"}

        eff_filter = (filter_mode_override or ch.get("filter_mode") or "ONLY_LONG").upper()
        cookie_file = get_active_youtube_cookie_file()

        base_url = str(ch.get("channel_url") or "").rstrip("/")
        if ch.get("channel_id") and ("/watch" in base_url or "youtu.be/" in base_url):
            base_url = f"https://www.youtube.com/channel/{ch['channel_id']}"

        tab_suffix = "/shorts" if eff_filter == "ONLY_SHORT" else "/videos"
        scan_url = base_url if base_url.endswith(("/videos", "/shorts")) else (base_url + tab_suffix)

        used_ids = db_manager.get_used_video_ids(account_id=account_id, global_dedupe=global_dedupe)

        def _try_lock_verified(pool_list: List[Dict[str, Any]], is_recycled: bool = False) -> Optional[Dict[str, Any]]:
            # Thử tối đa 5 ứng viên liên tiếp phòng trường hợp ứng viên đầu là Hội viên / 18+ ẩn trên trang /watch
            for _ in range(5):
                cand = self._select_best_candidate(pool_list, used_ids, eff_filter) if not is_recycled else (pool_list[0] if pool_list else None)
                if not cand:
                    return None
                vid = str(cand["video_id"]).strip()
                watch_meta = fetch_and_verify_watch_metadata(
                    vid, cand.get("title_original") or vid, cookie_file=cookie_file
                )
                if watch_meta.get("restricted"):
                    cand["is_excluded"] = True
                    used_ids.add(vid.lower())
                    db_manager.mark_youtube_video_excluded(vid, watch_meta.get("reason") or "restricted")
                    if log_func:
                        log_func(f"⏭️ [{ma_note}] Bỏ qua video giới hạn ({vid}: {watch_meta.get('reason')}), chọn bài kế...")
                    if is_recycled:
                        return None
                    continue

                cand_enriched = dict(cand)
                if watch_meta.get("title"):
                    cand_enriched["title_original"] = watch_meta["title"]
                if watch_meta.get("duration"):
                    cand_enriched["duration"] = watch_meta["duration"]

                job_id = db_manager.reserve_video_job(
                    account_id=account_id,
                    account_note=ma_note,
                    youtube_channel_id=int(yt_db_id),
                    video_info=cand_enriched,
                    is_recycled=is_recycled,
                    global_dedupe=global_dedupe,
                )
                if not job_id:
                    used_ids.add(vid.lower())
                    if is_recycled:
                        return None
                    continue

                # Chụp cố định (Snapshot) cấu hình Nick & Nguồn tại thời điểm chốt Job!
                return {
                    "success": True,
                    "job_id": job_id,
                    "account_id": account_id,
                    "account_note": ma_note,
                    "gpm_id": acc.get("gpm_id") or "",
                    "pinned_vpn_slug": acc.get("pinned_vpn_slug") or "",
                    "youtube_channel_id": int(yt_db_id),
                    "youtube_channel_name": ch.get("name") or "",
                    "country_code": ch.get("country_code") or acc.get("group_country_code") or "US",
                    "default_hashtags": ch.get("default_hashtags") or "",
                    "video_id": vid,
                    "video_url": cand_enriched["video_url"],
                    "title_original": cand_enriched["title_original"],
                    "duration": cand_enriched.get("duration") or 0,
                    "is_short": bool(cand_enriched.get("is_short")),
                    "is_recycled": is_recycled,
                }
            return None

        # =====================================================================
        # TẦNG 1: QUÉT NHANH 35 VIDEO ĐẦU KÊNH
        # =====================================================================
        if log_func:
            log_func(f"🔍 [{ma_note}] Tầng 1: Quét video mới trên kênh '{ch.get('name')}'...")

        opts_t1 = _base_ydl_flat_opts(cookie_file)
        opts_t1["playlistend"] = 35
        opts_t1["ignoreerrors"] = False
        entries_t1: List[Dict[str, Any]] = []
        t1_network_error = ""
        try:
            with yt_dlp.YoutubeDL(opts_t1) as ydl:
                res = ydl.extract_info(scan_url, download=False)
                if isinstance(res, dict) and res.get("entries"):
                    entries_t1 = self._convert_raw_entries([e for e in res["entries"] if e], base_offset=0)
        except Exception as exc:
            t1_network_error = str(exc)
            if log_func:
                log_func(f"⚠️ [{ma_note}] Quét Tầng 1 gặp lỗi mạng/YouTube: {t1_network_error[:100]}")

        if entries_t1:
            db_manager.cache_youtube_videos(int(yt_db_id), entries_t1, deep_scan_offset=len(entries_t1))
            locked = _try_lock_verified(entries_t1, is_recycled=False)
            if locked:
                db_manager.update_youtube_channel(int(yt_db_id), is_exhausted=0, consecutive_empty_scans=0)
                if log_func:
                    log_func(f"✅ [{ma_note}] Bốc video Tầng 1: {locked['title_original'][:60]} ({locked['video_id']})")
                return locked

        if is_cancelled and is_cancelled():
            return {"success": False, "cancelled": True, "message": "Đã dừng quét."}

        # =====================================================================
        # TẦNG 2A: TRA CỨU CACHE SQLITE TỨC THÌ
        # =====================================================================
        cached_pool = db_manager.get_cached_youtube_videos(int(yt_db_id))
        if cached_pool:
            locked = _try_lock_verified(cached_pool, is_recycled=False)
            if locked:
                if log_func:
                    log_func(f"⚡ [{ma_note}] Bốc từ Cache DB: {locked['title_original'][:60]} ({locked['video_id']})")
                return locked

        # Nếu Tầng 1 gặp lỗi mạng/429/cookie mà Cache cũng rỗng -> TUYỆT ĐỐI KHÔNG ĐÁNH DẤU CẠN KÊNH HAY ĐỔI KÊNH OAN!
        if t1_network_error and not entries_t1:
            return {
                "success": False,
                "network_error": True,
                "message": f"Không thể kết nối YouTube cho kênh '{ch.get('name')}' (Kiểm tra mạng hoặc Cookie YT): {t1_network_error[:110]}",
            }

        # =====================================================================
        # TẦNG 2B: ĐÀO SÂU CUỐN CHIẾU TỪ MỐC CŨ (CHUNK 50 VIDEO)
        # =====================================================================
        prev_offset = int(ch.get("deep_scan_offset") or 0)
        current_start = max(36, prev_offset + 1)
        chunk_size = 50
        max_scan_limit = 1200

        if len(entries_t1) >= 25 or prev_offset >= 35:
            while current_start <= max_scan_limit:
                if is_cancelled and is_cancelled():
                    return {"success": False, "cancelled": True, "message": "Đã dừng quét."}
                current_end = current_start + chunk_size - 1
                if log_func:
                    log_func(f"⛏️ [{ma_note}] Tầng 2: Đào sâu vị trí #{current_start}..#{current_end}...")

                opts_t2 = _base_ydl_flat_opts(cookie_file)
                opts_t2["ignoreerrors"] = "only_download"
                opts_t2["playliststart"] = current_start
                opts_t2["playlistend"] = current_end
                try:
                    with yt_dlp.YoutubeDL(opts_t2) as ydl:
                        res_t2 = ydl.extract_info(scan_url, download=False)
                    if not isinstance(res_t2, dict):
                        return {
                            "success": False,
                            "network_error": True,
                            "message": f"YouTube không phản hồi khi đào sâu kênh '{ch.get('name')}' -> Không đánh dấu cạn kênh.",
                        }
                    raw_chunk = [e for e in (res_t2.get("entries") or []) if e]
                except Exception as exc:
                    return {
                        "success": False,
                        "network_error": True,
                        "message": f"Gián đoạn mạng khi đào sâu kênh '{ch.get('name')}': {str(exc)[:100]}",
                    }

                if not raw_chunk:
                    break

                chunk_converted = self._convert_raw_entries(raw_chunk, base_offset=current_start - 1)
                db_manager.cache_youtube_videos(
                    int(yt_db_id),
                    chunk_converted,
                    deep_scan_offset=current_start + len(raw_chunk) - 1,
                )

                locked = _try_lock_verified(chunk_converted, is_recycled=False)
                if locked:
                    if log_func:
                        log_func(f"✅ [{ma_note}] Đào thấy video chưa up: {locked['title_original'][:60]} ({locked['video_id']})")
                    return locked

                if len(raw_chunk) < chunk_size:
                    break
                current_start += chunk_size
                time.sleep(0.2)

        # =====================================================================
        # TẦNG 3: KÊNH THỰC SỰ ĐÃ CẠN SẠCH VIDEO MỚI (KHÔNG PHẢI LỖI MẠNG)
        # =====================================================================
        db_manager.update_youtube_channel(
            int(yt_db_id),
            is_exhausted=1,
            consecutive_empty_scans=int(ch.get("consecutive_empty_scans") or 0) + 1,
        )

        if auto_swap_reserve_on_exhausted:
            swap_res = db_manager.swap_account_to_reserve_channel(
                account_id, reason="channel_exhausted", expected_source_id=int(yt_db_id),
            )
            if swap_res.get("success"):
                if log_func:
                    log_func(f"🔄 [{ma_note}] Kênh cũ đã cạn sạch -> Tự động đổi sang kênh dự bị '{swap_res['channel_name']}'!")
                return self.pick_and_reserve_video_for_account(
                    account_id=account_id,
                    filter_mode_override=filter_mode_override,
                    global_dedupe=global_dedupe,
                    recycle_when_exhausted=recycle_when_exhausted,
                    auto_swap_reserve_on_exhausted=False,
                    log_func=log_func,
                    is_cancelled=is_cancelled,
                )

        if recycle_when_exhausted:
            recycled_cand = db_manager.get_oldest_recyclable_video(int(yt_db_id), filter_mode=eff_filter)
            if recycled_cand:
                locked = _try_lock_verified([recycled_cand], is_recycled=True)
                if locked:
                    if log_func:
                        log_func(f"♻️ [{ma_note}] Xoay vòng bài cũ nhất: {locked['title_original'][:60]}")
                    return locked

        return {
            "success": False,
            "exhausted": True,
            "message": f"Kênh YouTube '{ch.get('name')}' của nick [{ma_note}] đã hết sạch video chưa đăng!",
        }


yt_harvester = SmartYouTubeHarvester()
