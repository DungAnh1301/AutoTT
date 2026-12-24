import re
import time


def source_note(note, country):
    match = re.fullmatch(r"[A-Za-z]{2}([-_].+)", note)
    if not match or not re.fullmatch(r"[A-Z]{2}", country):
        raise ValueError(f"Không thể đổi mã '{note}' sang [{country}]. Cần tên dạng US-1-1.")
    return country + match.group(1)


def read_profile_names():
    from core.gpm_service import gpm_service

    profiles = gpm_service.list_profiles(strict=True)
    names = {}
    for profile in profiles:
        if not isinstance(profile, dict):
            raise RuntimeError("GPM trả về profile không hợp lệ")
        profile_id = str(profile.get("id") or "").strip()
        name = str(profile.get("name") or profile.get("profile_name") or "").strip()
        if not profile_id or not name or profile_id in names:
            raise RuntimeError("Danh sách GPM thiếu tên hoặc ID không hợp lệ")
        names[profile_id] = name
    return names


def rename_source_profiles(conn, changes):
    from core.gpm_service import gpm_service

    names = read_profile_names()
    planned = []
    for account_id, stored_id, old, new in changes:
        if not stored_id or stored_id.casefold() == old.casefold():
            matches = [key for key, name in names.items() if name.casefold() == old.casefold()]
            if len(matches) != 1:
                raise RuntimeError(f"Không xác định được duy nhất một profile GPM cho {old}")
            stored_id = matches[0]
        current = names.get(stored_id)
        if not current or current.casefold() not in (old.casefold(), new.casefold()):
            raise RuntimeError(f"ID GPM không khớp với tên {old}. Hãy kiểm tra lại profile.")
        if any(key != stored_id and name.casefold() == new.casefold() for key, name in names.items()):
            raise ValueError(f"GPM đã có profile {new}. Không thể đổi {old}.")
        if conn.execute("SELECT 1 FROM tiktok_accounts WHERE id <> ? AND gpm_id = ?", (account_id, stored_id)).fetchone():
            raise ValueError(f"Profile GPM của {old} đang được một nick khác sử dụng")
        conn.execute("UPDATE tiktok_accounts SET gpm_id = ? WHERE id = ?", (stored_id, account_id))
        if current != new:
            planned.append((stored_id, current, new))

    attempted = []
    try:
        for profile_id, old, new in planned:
            attempted.append((profile_id, old, new))
            result = gpm_service.rename_profile(profile_id, new, verify=True)
            if not result.get("success") or not result.get("verified"):
                raise RuntimeError(result.get("message") or f"GPM chưa xác nhận đổi {old} thành {new}")
        if planned:
            for attempt in range(6):
                if attempt:
                    time.sleep(0.4)
                refreshed = read_profile_names()
                mismatches = [
                    f"{old} → {new}. Thực tế: {refreshed.get(profile_id, 'không tìm thấy ID')}"
                    for profile_id, old, new in planned if refreshed.get(profile_id) != new
                ]
                if not mismatches:
                    break
            else:
                raise RuntimeError("Danh sách GPM chưa xác nhận " + "; ".join(mismatches))
        conn.commit()
    except Exception as exc:
        unresolved = []
        for profile_id, old, new in reversed(attempted):
            try:
                check = gpm_service.verify_profile_name(profile_id, old)
                if check.get("verified"):
                    continue
                if check.get("actual_name") == new and gpm_service.rename_profile(profile_id, old, verify=True).get("verified"):
                    continue
            except Exception:
                pass
            unresolved.append(f"{old} → {new}")
        if unresolved:
            raise RuntimeError(f"{exc}. Cần kiểm tra lại tên trên GPM: {', '.join(unresolved)}") from exc
        raise
