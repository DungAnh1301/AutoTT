from PySide6.QtCore import Qt
from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)


class AutoYouTubeSwapDialog(QDialog):
    def __init__(self, account_count: int, parent=None, *, metric: str = "", threshold: int = 0, mixed: bool = False):
        super().__init__(parent)
        self.setWindowTitle("🎲 Tự đổi nguồn YouTube theo view")
        self.setMinimumWidth(440)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        self.chk_enabled = QCheckBox(f"Bật tự đổi nguồn cho {account_count} nick đã tích")
        self.chk_enabled.setChecked(metric in ("30d", "7d"))
        root.addWidget(self.chk_enabled)
        if mixed:
            self.chk_enabled.setCheckState(Qt.PartiallyChecked)
            warning = QLabel("Các nick có cấu hình khác nhau. Chọn bật hoặc tắt để áp dụng chung cho cả nhóm.")
            warning.setWordWrap(True)
            warning.setStyleSheet("color: #f59e0b;")
            root.addWidget(warning)

        form = QFormLayout()
        self.cbo_metric = QComboBox()
        self.cbo_metric.addItem("View 30D", "30d")
        self.cbo_metric.addItem("View 7D", "7d")
        self.cbo_metric.setCurrentIndex(1 if metric == "7d" else 0)
        form.addRow("Chỉ số TikTok Studio:", self.cbo_metric)
        self.txt_threshold = QLineEdit()
        self.txt_threshold.setPlaceholderText("Nhập số view")
        self.txt_threshold.setValidator(QIntValidator(1, 2_147_483_647, self.txt_threshold))
        if self.chk_enabled.checkState() == Qt.Checked and threshold > 0:
            self.txt_threshold.setText(str(threshold))
        form.addRow("Đổi khi lượt xem dưới:", self.txt_threshold)
        root.addLayout(form)

        details = QLabel(
            "Bạn tự đặt ngưỡng view chung cho các nick đã tích. Sau mỗi lần quét Studio, "
            "chỉ đổi nguồn nếu lượt xem của kỳ đã chọn thấp hơn số bạn nhập.\n\n"
            "Bỏ qua nick chưa gắn nguồn, đang nghỉ hoặc đã tốt nghiệp. "
            "AutoTT chờ render và đăng xong rồi mới chọn ngẫu nhiên kênh dự phòng cùng quốc gia. "
            "Tự đổi tối đa 1 lần/nick/ngày theo ngày trên máy."
        )
        details.setWordWrap(True)
        root.addWidget(details)

        actions = QHBoxLayout()
        actions.addStretch()
        cancel = QPushButton("Hủy")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.btn_apply = QPushButton("Áp dụng")
        self.btn_apply.setProperty("class", "btn-primary")
        self.btn_apply.setDefault(True)
        self.btn_apply.clicked.connect(self.accept)
        actions.addWidget(self.btn_apply)
        root.addLayout(actions)
        self.chk_enabled.stateChanged.connect(self._update_controls)
        self.txt_threshold.textChanged.connect(self._update_controls)
        self._update_controls()

    def _update_controls(self):
        state = self.chk_enabled.checkState()
        self.cbo_metric.setEnabled(state == Qt.Checked)
        self.txt_threshold.setEnabled(state == Qt.Checked)
        self.btn_apply.setEnabled(state == Qt.Unchecked or (state == Qt.Checked and self.txt_threshold.hasAcceptableInput()))
        if state != Qt.PartiallyChecked:
            self.chk_enabled.setTristate(False)

    def settings(self) -> tuple[str, int]:
        if self.chk_enabled.checkState() != Qt.Checked:
            return "", 0
        threshold, valid = self.txt_threshold.validator().locale().toInt(self.txt_threshold.text())
        if not valid or threshold < 1:
            raise ValueError("Hãy nhập ngưỡng view là số nguyên dương.")
        return self.cbo_metric.currentData(), threshold
