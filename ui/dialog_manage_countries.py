# -*- coding: utf-8 -*-
"""
Module Quản Lý Mã Quốc Gia & Cấu Hình ExpressVPN cho AutoTT
Kế thừa nguyên bản từ Tool Up Xào (`v32_pro`):
Quét trực tiếp server ExpressVPN trên máy (`expressvpnctl get regions`), gom nhóm theo quốc gia,
gán mã viết tắt (US, BL, VN, JP, KR, DE, SG...) và đồng bộ 2 chiều với `countries.txt` & SQLite.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
)

from core.vpn_manager import (
    delete_country_mapping,
    get_countries_file_path,
    get_expressvpn_regions,
    group_expressvpn_regions,
    is_expressvpn_installed,
    load_country_map,
    save_country_mapping,
)
from data.db_manager import db_manager


COMMON_COUNTRY_SUGGESTIONS = {
    "US": "usa",
    "USA": "usa",
    "BL": "poland",
    "PL": "poland",
    "FR": "france",
    "JP": "japan",
    "KR": "korea",
    "DE": "germany",
    "UK": "uk",
    "GB": "uk",
    "VN": "vietnam",
    "ID": "indonesia",
    "TH": "thailand",
    "TL": "thailand",
    "PH": "philippines",
    "MY": "malaysia",
    "SG": "singapore",
    "AU": "australia",
    "CA": "canada",
    "BR": "brazil",
    "MX": "mexico",
    "ES": "spain",
    "IT": "italy",
    "RU": "belarus",
    "PK": "pakistan",
    "TW": "taiwan",
    "IN": "india",
    "NL": "netherlands",
}


class ManageCountriesDialog(QDialog):
    """Giao diện Quản Lý & Thêm Mới Mã Quốc Gia ExpressVPN (Chuẩn Tool Up Xào)."""

    def __init__(self, parent=None, select_code: Optional[str] = None):
        super().__init__(parent)
        self.setWindowTitle("🌍 Quản Lý Mã Quốc Gia & Server ExpressVPN (Chuẩn Tool Up Xào)")
        self.resize(860, 560)
        self.region_groups: Dict[str, List[str]] = {}
        self.selected_countries: List[str] = []
        self.last_added_code: Optional[str] = None
        self.initial_prefix = (select_code or "").strip().upper()

        self.build_ui()
        self.reload_regions()
        self.refresh_saved_codes()

        if self.initial_prefix:
            self.select_or_create_code(self.initial_prefix)
        elif self.codes_list.count() > 0:
            self.codes_list.setCurrentRow(0)
            self.on_code_clicked(self.codes_list.item(0))

    def build_ui(self):
        root_layout = QVBoxLayout(self)
        root_layout.setSpacing(8)
        root_layout.setContentsMargins(10, 10, 10, 10)

        header_frame = QFrame()
        header_frame.setStyleSheet("background: #111820; border: 1px solid #22303f; border-radius: 6px; padding: 4px;")
        h_layout = QHBoxLayout(header_frame)
        h_layout.setContentsMargins(8, 4, 8, 4)
        h_title = QLabel("🌍 CẤU HÌNH MÃ QUỐC GIA & CỤM SERVER EXPRESSVPN")
        h_title.setStyleSheet("color: #10b981; font-size: 13px; font-weight: 800; border: none;")
        self.lbl_cli_status = QLabel()
        if is_expressvpn_installed():
            self.lbl_cli_status.setText("🟢 ExpressVPN CLI: Đã nhận diện")
            self.lbl_cli_status.setStyleSheet("color: #34d399; font-size: 11px; font-weight: 700; border: none;")
        else:
            self.lbl_cli_status.setText("🟡 ExpressVPN CLI: Đọc từ countries.txt")
            self.lbl_cli_status.setStyleSheet("color: #fbbf24; font-size: 11px; border: none;")
        h_layout.addWidget(h_title)
        h_layout.addStretch()
        h_layout.addWidget(self.lbl_cli_status)
        root_layout.addWidget(header_frame)

        splitter = QSplitter(Qt.Horizontal)

        # LEFT COLUMN: SAVED CODES
        left_widget = QFrame()
        left_widget.setStyleSheet("background: #111820; border: 1px solid #22303f; border-radius: 6px;")
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(8, 8, 8, 8)
        left_layout.setSpacing(6)

        left_title = QLabel("📋 Mã Quốc Gia Đã Lưu:")
        left_title.setStyleSheet("color: #38bdf8; font-weight: 700; font-size: 12px; border: none;")
        left_layout.addWidget(left_title)

        self.codes_list = QListWidget()
        self.codes_list.setStyleSheet(
            "QListWidget { background: #0b1015; border: 1px solid #22303f; border-radius: 4px; color: #e2e8f0; font-size: 12px; }"
            "QListWidget::item { padding: 6px 8px; border-bottom: 1px solid #141e28; }"
            "QListWidget::item:selected { background: #0f2922; color: #34d399; border-left: 3px solid #10b981; font-weight: bold; }"
        )
        self.codes_list.itemClicked.connect(self.on_code_clicked)
        left_layout.addWidget(self.codes_list, 1)

        left_btn_layout = QHBoxLayout()
        self.btn_new_code = QPushButton("➕ Thêm Mã")
        self.btn_new_code.setProperty("class", "btn-primary")
        self.btn_new_code.clicked.connect(self.prompt_new_code)

        self.btn_delete_code = QPushButton("🗑️ Xóa")
        self.btn_delete_code.setProperty("class", "btn-danger")
        self.btn_delete_code.clicked.connect(self.delete_current_code)

        left_btn_layout.addWidget(self.btn_new_code, 2)
        left_btn_layout.addWidget(self.btn_delete_code, 1)
        left_layout.addLayout(left_btn_layout)
        splitter.addWidget(left_widget)

        # RIGHT COLUMN: SERVER CLUSTER MAPPING
        right_widget = QFrame()
        right_widget.setStyleSheet("background: #111820; border: 1px solid #22303f; border-radius: 6px;")
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(8, 8, 8, 8)
        right_layout.setSpacing(6)

        code_input_row = QHBoxLayout()
        self.lbl_editing = QLabel("Mã QG:")
        self.lbl_editing.setStyleSheet("color: #38bdf8; font-weight: bold; font-size: 12px; border: none;")

        self.prefix_input = QLineEdit()
        self.prefix_input.setPlaceholderText("VD: US, BL, JP, KR, DE, SG, VN...")
        self.prefix_input.setMaxLength(10)
        self.prefix_input.setStyleSheet(
            "background: #0b1015; color: #34d399; font-size: 13px; font-weight: bold; padding: 4px 8px; border: 1px solid #10b981; border-radius: 4px;"
        )
        self.prefix_input.textChanged.connect(self.on_prefix_text_changed)

        self.btn_save = QPushButton("💾 LƯU MÃ & SERVER")
        self.btn_save.setProperty("class", "btn-success")
        self.btn_save.clicked.connect(self.save_mapping)

        code_input_row.addWidget(self.lbl_editing)
        code_input_row.addWidget(self.prefix_input, 1)
        code_input_row.addWidget(self.btn_save)
        right_layout.addLayout(code_input_row)

        # Dual side-by-side server lists so height stays super compact!
        lists_row = QHBoxLayout()
        lists_row.setSpacing(8)

        pick_group = QGroupBox("1. Cụm Server ExpressVPN Trên Máy")
        pick_layout = QVBoxLayout(pick_group)
        pick_layout.setSpacing(5)

        filter_row = QHBoxLayout()
        self.country_filter = QLineEdit()
        self.country_filter.setPlaceholderText("🔍 Tìm (usa, poland, japan, germany...)")
        self.country_filter.textChanged.connect(self.render_country_list)

        btn_reload = QPushButton("🔄 Quét CLI")
        btn_reload.clicked.connect(self.reload_regions)
        filter_row.addWidget(self.country_filter, 1)
        filter_row.addWidget(btn_reload)
        pick_layout.addLayout(filter_row)

        self.country_list = QListWidget()
        self.country_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.country_list.setStyleSheet("background: #0b1015; color: #e2e8f0; font-size: 11px; border: 1px solid #22303f;")
        self.country_list.itemDoubleClicked.connect(lambda _: self.add_selected_countries())
        pick_layout.addWidget(self.country_list, 1)

        btn_add = QPushButton("➕ Gán Sang Mã Này ➔")
        btn_add.setProperty("class", "btn-primary")
        btn_add.clicked.connect(self.add_selected_countries)
        pick_layout.addWidget(btn_add)
        lists_row.addWidget(pick_group, 1)

        chosen_group = QGroupBox("2. Cụm Server Đã Gán (Xoay Khi Upload)")
        chosen_layout = QVBoxLayout(chosen_group)
        chosen_layout.setSpacing(5)

        lbl_hint = QLabel("Nhấp đúp hoặc chọn rồi bấm Bỏ Chọn:")
        lbl_hint.setStyleSheet("color: #94a3b8; font-size: 11px; border: none;")
        chosen_layout.addWidget(lbl_hint)

        self.chosen_list = QListWidget()
        self.chosen_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.chosen_list.setStyleSheet("background: #0b1015; color: #34d399; font-size: 11px; border: 1px solid #22303f;")
        self.chosen_list.itemDoubleClicked.connect(lambda _: self.remove_selected_countries())
        chosen_layout.addWidget(self.chosen_list, 1)

        btn_remove = QPushButton("➖ Bỏ Cụm Server Đang Chọn")
        btn_remove.clicked.connect(self.remove_selected_countries)
        chosen_layout.addWidget(btn_remove)
        lists_row.addWidget(chosen_group, 1)

        right_layout.addLayout(lists_row, 1)

        self.preview_label = QLabel("Chưa chọn server nào")
        self.preview_label.setStyleSheet("color: #fbbf24; font-size: 11px; border: none;")
        self.preview_label.setWordWrap(True)
        right_layout.addWidget(self.preview_label)

        splitter.addWidget(right_widget)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 5)
        root_layout.addWidget(splitter, 1)

        footer_layout = QHBoxLayout()
        self.status_file_lbl = QLabel(f"📁 Đồng bộ 2 chiều SQLite & {get_countries_file_path()}")
        self.status_file_lbl.setStyleSheet("color: #64748b; font-size: 11px;")
        footer_layout.addWidget(self.status_file_lbl, 1)

        btn_close = QPushButton("Đóng")
        btn_close.setMinimumWidth(90)
        btn_close.clicked.connect(self.accept)
        footer_layout.addWidget(btn_close)
        root_layout.addLayout(footer_layout)

    def refresh_saved_codes(self):
        current_code = self.prefix_input.text().strip().upper()
        country_map = load_country_map()
        self.codes_list.clear()

        for code in sorted(country_map.keys()):
            slugs = country_map.get(code, [])
            count = len(slugs)
            item = QListWidgetItem(f"[{code}]  •  {count} server{'s' if count > 1 else ''}")
            item.setData(Qt.UserRole, code)
            self.codes_list.addItem(item)

        if current_code:
            for i in range(self.codes_list.count()):
                it = self.codes_list.item(i)
                if it.data(Qt.UserRole) == current_code:
                    self.codes_list.setCurrentItem(it)
                    break

    def on_code_clicked(self, item):
        if not item:
            return
        code = item.data(Qt.UserRole)
        if code:
            self.prefix_input.setText(code)
            self.load_code_into_detail(code)

    def select_or_create_code(self, code: str):
        code = str(code or "").strip().upper()
        if not code:
            return
        self.prefix_input.setText(code)
        for i in range(self.codes_list.count()):
            it = self.codes_list.item(i)
            if it.data(Qt.UserRole) == code:
                self.codes_list.setCurrentItem(it)
                self.load_code_into_detail(code)
                return
        self.load_code_into_detail(code)

    def prompt_new_code(self):
        code, ok = QInputDialog.getText(
            self,
            "➕ Thêm Mã Quốc Gia Mới",
            "Nhập mã viết tắt quốc gia mới (VD: US, BL, JP, KR, DE, ID, VN, SG):",
        )
        if ok and code.strip():
            clean_code = code.strip().upper()
            if not re.fullmatch(r"[A-Z0-9_]{1,10}", clean_code):
                QMessageBox.warning(self, "Mã không hợp lệ", "Mã quốc gia chỉ gồm chữ cái hoặc số (1-10 ký tự).")
                return
            self.prefix_input.setText(clean_code)
            self.selected_countries = []
            self.render_chosen()
            sug = COMMON_COUNTRY_SUGGESTIONS.get(clean_code, clean_code.lower())
            self.country_filter.setText(sug)
            self.preview_label.setText(f"💡 Đang tạo mã '{clean_code}'. Chọn cụm server ở cột 1 rồi bấm '💾 LƯU MÃ & SERVER'.")

    def delete_current_code(self):
        code = self.prefix_input.text().strip().upper()
        if not code:
            QMessageBox.information(self, "Chưa chọn", "Vui lòng chọn một mã quốc gia ở danh sách bên trái để xóa.")
            return
        ans = QMessageBox.question(
            self,
            "Xác nhận xóa",
            f"Xóa mã quốc gia '{code}' khỏi countries.txt & SQLite?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if ans == QMessageBox.Yes:
            delete_country_mapping(code)
            self.prefix_input.clear()
            self.selected_countries = []
            self.render_chosen()
            self.refresh_saved_codes()

    def on_prefix_text_changed(self, text: str):
        code = text.strip().upper()
        self.lbl_editing.setText(f"Mã: [{code or '...'}]")

    def load_code_into_detail(self, prefix: str):
        country_map = load_country_map()
        saved = set(country_map.get(prefix, []))
        self.selected_countries = []
        for country, slugs in self.region_groups.items():
            if slugs and saved.intersection(slugs):
                self.selected_countries.append(country)
        self.render_chosen()

        sug = COMMON_COUNTRY_SUGGESTIONS.get(prefix, prefix.lower())
        self.country_filter.setText(sug)
        if not saved:
            self.preview_label.setText(f"💡 Mã '{prefix}' chưa có server nào. Chọn server ở cột 1 rồi bấm '💾 LƯU MÃ & SERVER'.")
        else:
            self.update_preview()

    def reload_regions(self):
        all_slugs: List[str] = []
        try:
            all_slugs = get_expressvpn_regions(timeout=8)
        except Exception:
            # Fallback nạp các location sẵn có từ countries.txt nếu ExpressVPN service đang tắt
            cmap = load_country_map()
            for sl_list in cmap.values():
                all_slugs.extend(sl_list)
        if all_slugs:
            self.region_groups = group_expressvpn_regions(list(dict.fromkeys(all_slugs)))
        self.render_country_list()
        cur = self.prefix_input.text().strip().upper()
        if cur:
            self.load_code_into_detail(cur)

    def render_country_list(self):
        if not hasattr(self, "country_list"):
            return
        text = self.country_filter.text().strip().lower()
        self.country_list.clear()
        for country, slugs in self.region_groups.items():
            if text and text not in country and not any(text in slug for slug in slugs):
                continue
            item = QListWidgetItem(f"{country.upper()} ({len(slugs)} locations)")
            item.setData(Qt.UserRole, country)
            self.country_list.addItem(item)

    def add_selected_countries(self):
        for item in self.country_list.selectedItems():
            country = item.data(Qt.UserRole)
            if country not in self.selected_countries:
                self.selected_countries.append(country)
        self.render_chosen()

    def remove_selected_countries(self):
        removing = {item.data(Qt.UserRole) for item in self.chosen_list.selectedItems()}
        self.selected_countries = [c for c in self.selected_countries if c not in removing]
        self.render_chosen()

    def render_chosen(self):
        self.chosen_list.clear()
        for country in self.selected_countries:
            slugs = self.region_groups.get(country, [])
            item = QListWidgetItem(f"✅ {country.upper()} ({len(slugs)} locations)")
            item.setData(Qt.UserRole, country)
            self.chosen_list.addItem(item)
        self.update_preview()

    def selected_slugs(self) -> List[str]:
        slugs: List[str] = []
        for country in self.selected_countries:
            slugs.extend(self.region_groups.get(country, []))
        return list(dict.fromkeys(slugs))

    def update_preview(self):
        slugs = self.selected_slugs()
        code = self.prefix_input.text().strip().upper() or "NÀY"
        if not slugs:
            self.preview_label.setText("⚠️ Chưa gán server nào cho mã này.")
            return
        sample = ", ".join(slugs[:6])
        if len(slugs) > 6:
            sample += f", ... (+{len(slugs) - 6} locations)"
        self.preview_label.setText(f"🌐 [{code}] ({len(slugs)} locations): {sample}")

    def save_mapping(self):
        try:
            prefix = self.prefix_input.text().strip().upper()
            if not prefix:
                QMessageBox.warning(self, "Thiếu mã", "Vui lòng nhập Mã quốc gia (VD: US, BL, JP, DE, SG) trước khi lưu.")
                return
            slugs = self.selected_slugs()
            if not slugs:
                QMessageBox.warning(self, "Chưa chọn server", f"Vui lòng chọn ít nhất 1 cụm server ExpressVPN cho mã '{prefix}'.")
                return

            file_path = save_country_mapping(prefix, slugs)
            self.last_added_code = prefix
            self.refresh_saved_codes()
            QMessageBox.information(
                self,
                "Đã lưu thành công",
                f"✅ Đã lưu mã '{prefix}' ({len(slugs)} locations) vào SQLite & đồng bộ:\n{file_path}",
            )
        except Exception as exc:
            QMessageBox.warning(self, "Không thể lưu", str(exc))

    def get_selected_code(self) -> str:
        return self.last_added_code or self.prefix_input.text().strip().upper() or self.initial_prefix
