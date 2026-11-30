"""Single PC-side control center for settings stored in ESP32 NVS.

Device configuration is read back over USB. Secret fields remain blank after
save and are never copied to QSettings or log history. Commands are applied
one at a time with firmware acknowledgements and a fresh readback, not
optimistic "Saved!" alerts on a successful OS write.
"""
from __future__ import annotations

from collections import deque
import json

try:
    from .profile_state import Readbacks, snapshot_rgb, channel_restore_commands
    from .brightness_widgets import BrightnessSlider
    from .fan_groups_ui import FanGroupsDialog
except ImportError:
    from profile_state import Readbacks, snapshot_rgb, channel_restore_commands
    from brightness_widgets import BrightnessSlider
    from fan_groups_ui import FanGroupsDialog

from PySide6.QtCore import QEvent, QSize, QTimer, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
    QLineEdit, QMessageBox, QPushButton, QSpinBox, QVBoxLayout, QWidget, QTabWidget, QSizePolicy, QFrame, QStackedWidget, QGridLayout, QScrollArea,
)

try:
    from .device_config_protocol import (
        FAN_PWM_INT_MAX, FanPwmConfig, decode_value,
        fan_pwm_command, fields, mqtt_commands, mqtt_transaction_commands,
        parse_fan_pwm_config, wifi_command,
    )
    from .gpio_settings_ui import GpioSettingsDialog
    from .cooling_assist_ui import CoolingAssistDialog
    from .advanced_controls_ui import WebControlPanel, PcStandbyPanel
except ImportError:
    from device_config_protocol import (
        FAN_PWM_INT_MAX, FanPwmConfig, decode_value,
        fan_pwm_command, fields, mqtt_commands, mqtt_transaction_commands,
        parse_fan_pwm_config, wifi_command,
    )
    from gpio_settings_ui import GpioSettingsDialog
    from cooling_assist_ui import CoolingAssistDialog
    from advanced_controls_ui import WebControlPanel, PcStandbyPanel


class _ChannelTableScroll(QScrollArea):
    """Horizontal-only table viewport. The page owns vertical scrolling.

    Refit after style, font and layout changes instead of freezing a height
    measured before the dashboard stylesheet and eight rows are laid out.
    """
    def __init__(self, table):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWidget(table)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self._fit_timer=QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.timeout.connect(self.fit_rows)
        table.installEventFilter(self)
        self.horizontalScrollBar().rangeChanged.connect(self._schedule_fit)
        self.fit_rows()

    def _schedule_fit(self,*_args):
        if hasattr(self,"_fit_timer") and not self._fit_timer.isActive():
            self._fit_timer.start(0)

    def eventFilter(self,watched,event):
        if watched is self.widget() and event.type() in (
                QEvent.Type.LayoutRequest,QEvent.Type.StyleChange,QEvent.Type.FontChange):
            self._schedule_fit()
        return super().eventFilter(watched,event)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self._schedule_fit()

    def showEvent(self,event):
        super().showEvent(event)
        self._schedule_fit()

    def fit_rows(self):
        table=self.widget()
        if table is None:return
        table.ensurePolished()
        layout=table.layout()
        layout.activate()
        width=max(table.minimumSizeHint().width(),self.viewport().width())
        height=max(table.minimumSizeHint().height(),table.sizeHint().height())
        if layout.hasHeightForWidth():
            height=max(height,layout.totalHeightForWidth(width))
        extra=self.horizontalScrollBar().sizeHint().height()
        height+=2*self.frameWidth()+extra+2
        if self.minimumHeight()!=height or self.maximumHeight()!=height:
            self.setFixedHeight(height)
            self.updateGeometry()

    def minimumSizeHint(self):
        return QSize(0,self.minimumHeight())


class NetworkDiagram(QFrame):
    """Configuration topology; endpoint text comes only from ESP32 readback."""

    def __init__(self, nodes):
        super().__init__()
        self.setObjectName("networkDiagram")
        row = QHBoxLayout(self)
        row.setContentsMargins(10,9,10,9)
        row.setSpacing(8)
        self.icons = []
        self.details = []
        for index, (icon, title, initial) in enumerate(nodes):
            if index:
                arrow = QLabel()
                arrow.setFixedSize(18,18)
                arrow.setAccessibleName("→")
                row.addWidget(arrow)
                self.icons.append((arrow,"arrow"))
            node = QWidget()
            node.setMinimumWidth(0)
            column = QVBoxLayout(node)
            column.setContentsMargins(0,0,0,0)
            column.setSpacing(3)
            heading = QHBoxLayout()
            image = QLabel()
            image.setFixedSize(18,18)
            heading.addWidget(image)
            self.icons.append((image,icon))
            label = QLabel(title)
            label.setProperty("role","labelTitle")
            label.setWordWrap(True)
            heading.addWidget(label,1)
            column.addLayout(heading)
            detail = QLabel(initial)
            detail.setTextFormat(Qt.TextFormat.PlainText)
            detail.setWordWrap(True)
            detail.setMinimumWidth(0)
            detail.setProperty("role","minor")
            column.addWidget(detail)
            self.details.append(detail)
            row.addWidget(node,1)

    def update_details(self, *details):
        for label, value in zip(self.details, details):
            label.setText(value)


class DeviceSettingsPanel(QWidget):
    def __init__(self, controller):
        super().__init__()
        self.controller = controller
        self.version = 0
        self.serial_version = 5
        self.connected = False
        self.wifi_config: dict[str, object] = {}
        self.mqtt_config: dict[str, object] = {}
        self._wifi_dirty = False
        self._mqtt_dirty = False
        self._loading = False
        self._wifi_known = False
        self._mqtt_known = False
        self._rgb_known = False
        self._fan_known = False
        self._fan_pwm_supported = False
        self._fan_pwm_known = False
        self._fan_pwm_dirty = False
        self._fan_pwm_saved: FanPwmConfig | None = None
        self._argb_verified: set[str] = set()
        self._strip_snapshot: dict[int, dict[str, object]] = {}
        self._fan_snapshot: dict[int, dict[str, int]] = {}
        self._budget_current: int | None = None
        self._budget_reload = False
        self._operations: deque[tuple[str, str]] = deque()
        self._active: tuple[str, str] | None = None
        self._verify: str | None = None
        self._expected: dict[str, object] = {}
        self.ack_timer = QTimer(self)
        self.ack_timer.setSingleShot(True)
        self.ack_timer.timeout.connect(self._timeout)

        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(13)
        self.header = QLabel("Підключи ESP32-S3 через USB, щоб прочитати конфігурацію.")
        self.header.setWordWrap(True)
        # Tab navigation remains in a fixed position on every page.
        refresh_row = QHBoxLayout()
        self.refresh_button = QPushButton("↻  Прочитати все з ESP32")
        self.refresh_button.clicked.connect(self.refresh_all)
        refresh_row.addWidget(self.refresh_button)
        self.result = QLabel("Немає з’єднання")
        self.result.setWordWrap(True)
        refresh_row.addWidget(self.result, 1)
        # One settings category at a time, without the long dense scrolling form.
        self._tab_keys = ("wifi", "mqtt", "gpio", "assist", "channels", "groups")
        self.tabs = QTabWidget(self)
        self.tabs.setObjectName("esp32ConfigTabs")
        self.tabs.setDocumentMode(True)
        self.tabs.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.tabs.tabBar().setDrawBase(False)
        self.tabs.tabBar().setExpanding(False)
        root.addWidget(self.tabs)
        root.addWidget(self.header)
        root.addLayout(refresh_row)

        # Wi-Fi is persisted to ESP32 NVS, not to Windows QSettings.
        wifi_box = QFrame()
        wifi_box.setObjectName("settingsForm")
        wifi_form = QFormLayout(wifi_box)
        wifi_form.setContentsMargins(19, 18, 19, 17)
        wifi_form.setSpacing(11)
        wifi_form.setHorizontalSpacing(18)
        wifi_form.setLabelAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        wifi_form.setFieldGrowthPolicy(
            QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow
        )
        self.wifi_diagram = NetworkDiagram((
            ("esp32","ESP32","Немає даних"),
            ("wifi","Wi-Fi","Стан не зчитано"),
        ))
        wifi_form.addRow(self.wifi_diagram)
        self.wifi_status = QLabel("Немає даних")
        self.wifi_status.setWordWrap(False)
        self.wifi_status.setMinimumWidth(0)
        self.wifi_status.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        wifi_form.addRow("Стан:", self.wifi_status)
        self.wifi_ssid = QLineEdit()
        self.wifi_ssid.setPlaceholderText("Назва мережі, включно з пробілами")
        self.wifi_ssid.setMaxLength(32)
        wifi_form.addRow("SSID:", self.wifi_ssid)
        self.wifi_password = QLineEdit()
        self.wifi_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.wifi_password.setPlaceholderText("Порожній — зберегти пароль лише при незмінному SSID")
        wifi_form.addRow("Пароль:", self.wifi_password)
        self.wifi_reveal = QCheckBox("Показати пароль")
        self.wifi_reveal.toggled.connect(
            lambda visible: self.wifi_password.setEchoMode(
                QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password
            )
        )
        wifi_form.addRow("", self.wifi_reveal)
        self.wifi_open = QCheckBox("Мережа без пароля (відкрита)")
        wifi_form.addRow("", self.wifi_open)
        wifi_actions = QHBoxLayout()
        self.wifi_save = QPushButton("Зберегти Wi-Fi у ESP32")
        self.wifi_save.setProperty("role", "primary")
        self.wifi_save.clicked.connect(self.save_wifi)
        wifi_actions.addWidget(self.wifi_save)
        self.wifi_disable = QPushButton("Вимкнути й очистити Wi-Fi")
        self.wifi_disable.setProperty("role", "danger")
        self.wifi_disable.clicked.connect(self.disable_wifi)
        wifi_actions.addWidget(self.wifi_disable)
        # Actions live in one consistent footer, not inside each form.
        self.wifi_ssid.textEdited.connect(self._mark_wifi_dirty)
        self.wifi_password.textEdited.connect(self._mark_wifi_dirty)
        self.wifi_open.toggled.connect(self._toggle_open_wifi)
        # The real authenticated LAN setup belongs with Wi-Fi, not OTA.
        self.lan_settings_button = QPushButton("Налаштування LAN…")
        self.lan_settings_button.clicked.connect(self.controller.open_lan_settings)
        wifi_form.addRow("", self.lan_settings_button)
        self.web_control=WebControlPanel(self.controller,self)
        wifi_form.addRow(self.web_control)
        self.pc_standby=PcStandbyPanel(self.controller,self)
        self.tabs.addTab(wifi_box, "Wi-Fi")

        mqtt_box = QFrame()
        mqtt_box.setObjectName("settingsForm")
        mqtt_form = QFormLayout(mqtt_box)
        mqtt_form.setContentsMargins(19, 18, 19, 17)
        mqtt_form.setSpacing(11)
        mqtt_form.setHorizontalSpacing(18)
        mqtt_form.setLabelAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        mqtt_form.setFieldGrowthPolicy(
            QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow
        )
        self.mqtt_diagram = NetworkDiagram((
            ("esp32","ESP32","Немає даних"),
            ("link","MQTT broker","Стан не зчитано"),
            ("home","Home Assistant","Discovery · —"),
        ))
        mqtt_form.addRow(self.mqtt_diagram)
        self.mqtt_status = QLabel("Немає даних")
        self.mqtt_status.setWordWrap(False)
        self.mqtt_status.setMinimumWidth(0)
        self.mqtt_status.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        mqtt_form.addRow("Стан:", self.mqtt_status)
        self.mqtt_host = QLineEdit()
        self.mqtt_host.setPlaceholderText("Наприклад 192.168.1.15 або homeassistant.local")
        self.mqtt_host.setMaxLength(63)
        mqtt_form.addRow("Broker:", self.mqtt_host)
        self.mqtt_port = QSpinBox()
        self.mqtt_port.setRange(1, 65535)
        self.mqtt_port.setValue(1883)
        mqtt_form.addRow("Порт:", self.mqtt_port)
        self.mqtt_user = QLineEdit()
        self.mqtt_user.setPlaceholderText("Порожній — анонімне підключення")
        self.mqtt_user.setMaxLength(31)
        mqtt_form.addRow("Користувач:", self.mqtt_user)
        self.mqtt_password = QLineEdit()
        self.mqtt_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.mqtt_password.setPlaceholderText("Порожній — зберегти пароль, якщо користувач той самий")
        mqtt_form.addRow("Пароль:", self.mqtt_password)
        self.mqtt_reveal = QCheckBox("Показати пароль")
        self.mqtt_reveal.toggled.connect(
            lambda visible: self.mqtt_password.setEchoMode(
                QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password
            )
        )
        mqtt_form.addRow("", self.mqtt_reveal)
        self.mqtt_enabled = QCheckBox("Увімкнути MQTT на ESP32")
        self.mqtt_discovery = QCheckBox("Публікувати Home Assistant MQTT Discovery")
        mqtt_form.addRow("", self.mqtt_enabled)
        mqtt_form.addRow("", self.mqtt_discovery)
        self.mqtt_temperature = QCheckBox("Дозволити зовнішні MQTT-температури як резервні")
        mqtt_form.addRow("", self.mqtt_temperature)
        mqtt_actions = QHBoxLayout()
        self.mqtt_save = QPushButton("Записати MQTT / HA у ESP32")
        self.mqtt_save.setProperty("role", "primary")
        self.mqtt_save.clicked.connect(self.save_mqtt)
        mqtt_actions.addWidget(self.mqtt_save)
        self.mqtt_reset = QPushButton("Очистити MQTT у ESP32")
        self.mqtt_reset.setProperty("role", "danger")
        self.mqtt_reset.clicked.connect(self.reset_mqtt)
        mqtt_actions.addWidget(self.mqtt_reset)
        # Actions live in one consistent footer, not inside each form.
        note = QLabel("MQTT працює напряму з ESP32 після налаштування. "
                      "TCP/1883 без TLS — лише довірена локальна мережа. "
                      "Вимкнення Discovery очищує retained-записи після зв’язку з MQTT.")
        note.setWordWrap(True)
        note.setMinimumWidth(0)
        note.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        mqtt_form.addRow(note)
        self.ha_group_status=QLabel("Групові ARGB: очікуємо можливості ESP32")
        self.ha_group_status.setWordWrap(True)
        mqtt_form.addRow(self.ha_group_status)
        self.mqtt_host.textEdited.connect(self._mark_mqtt_dirty)
        self.mqtt_user.textEdited.connect(self._mark_mqtt_dirty)
        self.mqtt_password.textEdited.connect(self._mark_mqtt_dirty)
        self.mqtt_port.valueChanged.connect(self._mark_mqtt_dirty)
        self.mqtt_enabled.toggled.connect(self._mark_mqtt_dirty)
        self.mqtt_discovery.toggled.connect(self._mark_mqtt_dirty)
        self.mqtt_temperature.toggled.connect(self._mark_mqtt_dirty)
        self.tabs.addTab(mqtt_box, "MQTT / HA")

        # Per-zone ARGB hardware settings, fetched from the actual controller.
        rgb_box = QWidget()
        self.rgb_box = rgb_box  # embedded under ARGB's selected channel
        rgb_form = QFormLayout(rgb_box)
        rgb_form.setContentsMargins(19, 18, 19, 17)
        rgb_form.setSpacing(11)
        rgb_form.setHorizontalSpacing(18)
        rgb_form.setLabelAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        rgb_form.setFieldGrowthPolicy(
            QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow
        )
        self.argb_status = QLabel("Немає даних")
        rgb_form.addRow("Ліміт струму:", self.argb_status)
        self.rgb_zone = QComboBox(rgb_box)
        for ch in range(1, 9):
            self.rgb_zone.addItem(f"ARGB {ch}", ch)
        self.rgb_zone.currentIndexChanged.connect(self.request_strip)
        self.rgb_zone.hide()  # selection comes from ARGB 01-08 buttons
        self.rgb_count = QSpinBox()
        self.rgb_count.setRange(1, 170)
        self.rgb_count.setValue(30)
        rgb_form.addRow("LED:", self.rgb_count)
        self.rgb_reverse = QCheckBox("Зворотний напрямок стрічки")
        rgb_form.addRow("", self.rgb_reverse)
        self.rgb_brightness = BrightnessSlider()
        self.rgb_brightness.setValue(255)
        rgb_form.addRow("Яскравість:", self.rgb_brightness)
        self.rgb_budget = QSpinBox()
        self.rgb_budget.setRange(100, 20000)
        self.rgb_budget.setSingleStep(1)
        self.rgb_budget.setValue(2000)
        rgb_form.addRow("Бюджет 5 В, мА (усі зони):", self.rgb_budget)
        rgb_actions = QHBoxLayout()
        self.rgb_save = QPushButton("Зберегти ARGB")
        self.rgb_save.setProperty("role", "primary")
        self.rgb_save.clicked.connect(self.save_argb)
        rgb_actions.addWidget(self.rgb_save)
        rgb_actions.addStretch(1)
        rgb_form.addRow(rgb_actions)
        self.rgb_action_status = QLabel("")
        self.rgb_action_status.setWordWrap(True)
        self.rgb_action_status.setProperty("role", "minor")
        rgb_form.addRow(self.rgb_action_status)
        # The save button follows its per-channel form in the ARGB page.
        rgb_note = QLabel("Кількість LED, напрямок і бюджет зберігаються в NVS. "
                          "Яскравість зберігається в ESP32. "
                          "Бюджет струму — програмна оцінка, не заміна запобіжника.")
        rgb_note.setWordWrap(True)
        rgb_note.setMinimumWidth(0)
        rgb_note.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        rgb_form.addRow(rgb_note)
        fan_box = QWidget()
        self.fan_box = fan_box  # embedded under cooling's selected FAN
        fan_form = QFormLayout(fan_box)
        fan_form.setContentsMargins(19, 18, 19, 17)
        fan_form.setSpacing(11)
        fan_form.setHorizontalSpacing(18)
        fan_form.setLabelAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        fan_form.setFieldGrowthPolicy(
            QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow
        )
        self.fan_zone = QComboBox(fan_box)
        for ch in range(1, 9):
            self.fan_zone.addItem(f"Fan {ch}", ch)
        self.fan_zone.currentIndexChanged.connect(self.request_fan)
        self.fan_zone.hide()  # selection comes from FAN 01-08 buttons
        self.fan_ppr = QSpinBox()
        self.fan_ppr.setRange(1, 12)
        self.fan_ppr.setValue(2)
        fan_form.addRow("Імпульсів TACH / оберт:", self.fan_ppr)
        self.fan_critical = QSpinBox()
        self.fan_critical.setRange(40, 120)
        self.fan_critical.setValue(90)
        fan_form.addRow("Критична температура, °C:", self.fan_critical)
        self.fan_stall = QSpinBox()
        self.fan_stall.setRange(0, 3000)
        self.fan_stall.setValue(0)
        fan_form.addRow("Поріг зупинки, RPM:", self.fan_stall)
        self.fan_info = QLabel("Параметри з ESP ще не прочитано")
        self.fan_info.setWordWrap(True)
        fan_form.addRow("Статус:", self.fan_info)
        fan_actions = QHBoxLayout()
        self.fan_save = QPushButton("Зберегти пороги в ESP32")
        self.fan_save.setProperty("role", "primary")
        self.fan_save.clicked.connect(self.save_fan)
        fan_actions.addWidget(self.fan_save)
        fan_actions.addStretch(1)
        fan_form.addRow(fan_actions)
        self.fan_action_status = QLabel("")
        self.fan_action_status.setWordWrap(True)
        self.fan_action_status.setProperty("role", "minor")
        fan_form.addRow(self.fan_action_status)
        safety_note = QLabel(
            "Це пороги безпеки саме вибраного FAN. Неправильний PPR "
            "спотворює RPM, а критичний поріг впливає на захист."
        )
        safety_note.setWordWrap(True)
        safety_note.setProperty("role", "minor")
        fan_form.addRow(safety_note)

        # A global setting displayed in Cooling / FAN / TACH; not per-channel.
        self.fan_pwm_box = QGroupBox("Частота PWM живлення · усі вентилятори")
        pwm_layout = QVBoxLayout(self.fan_pwm_box)
        pwm_layout.setContentsMargins(13, 12, 13, 12)
        pwm_layout.setSpacing(8)
        pwm_note = QLabel(
            "Одна частота для FAN 01–08; доступний діапазон читається з ESP32. "
            "Зміна частоти скидає "
            "RPM-калібрування та вимикає PID; температурні криві зберігаються. "
            "Під час калібрування зміну заблоковано."
        )
        pwm_note.setWordWrap(True)
        pwm_note.setProperty("role", "minor")
        pwm_layout.addWidget(pwm_note)
        pwm_actions = QHBoxLayout()
        pwm_actions.addWidget(QLabel("Частота:"))
        self.fan_pwm_frequency = QSpinBox()
        self.fan_pwm_frequency.setRange(1, FAN_PWM_INT_MAX)
        self.fan_pwm_frequency.setSuffix(" Гц")
        self.fan_pwm_frequency.setKeyboardTracking(False)
        self.fan_pwm_frequency.setAccessibleName("Частота PWM живлення всіх вентиляторів")
        self.fan_pwm_frequency.valueChanged.connect(self._mark_fan_pwm_dirty)
        pwm_actions.addWidget(self.fan_pwm_frequency)
        self.fan_pwm_save = QPushButton("Застосувати й зберегти в ESP32")
        self.fan_pwm_save.setProperty("role", "primary")
        self.fan_pwm_save.clicked.connect(self.save_fan_pwm)
        pwm_layout.addLayout(pwm_actions)
        pwm_layout.addWidget(self.fan_pwm_save)
        self.fan_pwm_refresh = QPushButton("Прочитати частоту")
        self.fan_pwm_refresh.clicked.connect(self.refresh_fan_pwm)
        pwm_layout.addWidget(self.fan_pwm_refresh)
        self.fan_pwm_current = QLabel("Поточну частоту ще не прочитано")
        self.fan_pwm_current.setWordWrap(True)
        pwm_layout.addWidget(self.fan_pwm_current)
        self.fan_pwm_status = QLabel("")
        self.fan_pwm_status.setWordWrap(True)
        self.fan_pwm_status.setProperty("role", "minor")
        pwm_layout.addWidget(self.fan_pwm_status)

        self.gpio_dialog = GpioSettingsDialog(self.controller, self)
        self.gpio_dialog.layout().addWidget(self.pc_standby)
        self.assist_dialog = CoolingAssistDialog(self.controller, self)
        # The sensors and PC-power pages already have dedicated navigation.
        # Embed the two remaining configuration editors, rather than opening
        # separate dialogs via duplicate footer links.
        self.gpio_dialog.setWindowFlags(Qt.WindowType.Widget)
        self.assist_dialog.setWindowFlags(Qt.WindowType.Widget)
        self.tabs.addTab(self.gpio_dialog, "GPIO")
        self.tabs.addTab(self.assist_dialog, "CPU/GPU Power")
        self.channel_page = QWidget()
        channel_layout = QVBoxLayout(self.channel_page)
        channel_layout.setContentsMargins(12, 12, 12, 12)
        self.channel_checks={}
        self.argb_channel_checks={}
        self.channel_name_fields={}
        self.output_status={}
        self.rgb_output_status={}
        self._output_hardware=0
        self._argb_output_hardware=0
        self.fallback_supported=False
        self.fan_floor_supported=False
        self.rgb_channel_page=QWidget()
        rgb_layout=QVBoxLayout(self.rgb_channel_page)
        rgb_layout.setContentsMargins(12,12,12,12)
        self.channel_row_buttons=[]
        self.power_buttons={}
        self._power_pending=None
        self._power_hidden={"FAN":0,"ARGB":0}
        self._power_saved={}
        try:
            saved=json.loads(str(controller.settings.value("channelPowerV28","{}")))
            for k in self._power_hidden:
                mask=saved.get(k,0)
                if type(mask) is int and 0<=mask<=255:self._power_hidden[k]=mask
            self._power_saved={str(ch):row for ch,row in saved.get("restore",{}).items() if str(ch) in tuple(map(str,range(1,9)))}
        except (ValueError,TypeError,AttributeError):pass
        self._power_timer=QTimer(self);self._power_timer.setSingleShot(True)
        self._power_timer.timeout.connect(lambda:self._power_fail("Немає підтвердження ESP32; видимість не змінено"))
        self.channel_rows={"FAN":{},"ARGB":{}}
        self.channel_tables={}
        self.channel_table_scrolls={}
        self.channel_cards={}
        self.channel_header_counts={}
        self.channel_icon_labels={}
        self.fan_calibration_status={}
        self.channel_save_buttons={}
        self.channel_read_buttons={}
        self.channel_batch_status={}
        self._row_batch=deque()
        self._row_batch_kind=None
        self._row_budget=None
        self._row_refresh=set()
        for kind,target,checks,statuses in (
                ("FAN",channel_layout,self.channel_checks,self.output_status),
                ("ARGB",rgb_layout,self.argb_channel_checks,self.rgb_output_status)):
            card=QFrame()
            card.setObjectName("channelConfigCard")
            card.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Maximum)
            card_layout=QVBoxLayout(card)
            card_layout.setContentsMargins(12,12,12,12)
            card_layout.setSpacing(8)
            self.channel_cards[kind]=card
            target.addWidget(card)
            heading=QHBoxLayout()
            title_icon=QLabel()
            title_icon.setFixedSize(18,18)
            self.channel_icon_labels[kind,0]=title_icon
            heading.addWidget(title_icon)
            title=QLabel("Канали "+kind)
            title.setProperty("role","labelTitle")
            heading.addWidget(title,1)
            count=QLabel("8 / 8 показано · 8 дозволено")
            count.setProperty("role","minor")
            count.setWordWrap(True)
            count.setToolTip("Локальна видимість і дозвіл виходу; фактичний PWM або світіння визначаються станом ESP32 та захистом.")
            self.channel_header_counts[kind]=count
            heading.addWidget(count)
            card_layout.addLayout(heading)
            table=QWidget()
            table.setObjectName("channelConfigTable")
            self.channel_tables[kind]=table
            grid=QGridLayout(table)
            grid.setContentsMargins(2,2,2,2)
            grid.setHorizontalSpacing(5)
            grid.setVerticalSpacing(4)
            keys=("type","ppr","crit","stall","pwm_start","pwm_run","fallback") if kind=="FAN" else ("leds","reverse","brightness")
            labels=("Тип FAN","TACH PPR","Критична °C","Поріг TACH RPM","Пуск PWM, %","Мін. PWM, %","Резерв %") if kind=="FAN" else ("LED, шт.","Реверс","Яскравість, %")
            state_col=3+len(keys)
            state_labels=("Стан / PID","Вихід") if kind=="FAN" else ("Стан виходу","Керування")
            for col,caption in enumerate(("Канал","Назва","Видимість",*labels,*state_labels)):
                header=QLabel(caption)
                header.setProperty("role", "sectionLabel")
                header.setWordWrap(True)
                grid.addWidget(header,0,col)
            for ch in range(1,9):
                channel_label=QHBoxLayout()
                channel_label.setSpacing(5)
                icon=QLabel()
                icon.setFixedSize(16,16)
                self.channel_icon_labels[kind,ch]=icon
                channel_label.addWidget(icon)
                number=QLabel(f"{ch:02d}" if kind=="FAN" else f"ARGB {ch:02d}")
                number.setProperty("role","labelTitle")
                channel_label.addWidget(number)
                channel_label.addStretch(1)
                grid.addLayout(channel_label,ch,0)
                field=QLineEdit()
                field.setMaxLength(32)
                field.setMinimumWidth(0)
                field.setPlaceholderText(f"{kind} {ch:02d}")
                field.setAccessibleName(f"Назва {kind} {ch:02d}")
                field.editingFinished.connect(lambda k=kind,c=ch:self._save_channel_name(k,c))
                self.channel_name_fields[kind,ch]=field
                grid.addWidget(field,ch,1)
                check=QCheckBox("Показано" if kind=="ARGB" else "")
                check.setAccessibleName(f"Показувати {kind} {ch:02d}")
                check.setChecked(True)
                check.toggled.connect(lambda _=False,k=kind:self._save_channels(kind=k))
                checks[ch]=check
                grid.addWidget(check,ch,2)
                editors={}
                for col,key in enumerate(keys,3):
                    if key=="type":
                        editor=QComboBox()
                        editor.addItem("2-pin",2);editor.addItem("3-pin",3)
                        editor.setCurrentIndex(1)
                    elif key=="reverse":
                        editor=QCheckBox()
                    elif key=="brightness":
                        editor=BrightnessSlider()
                        editor.setValue(64)
                    else:
                        editor=QSpinBox()
                        lo,hi,default={"ppr":(1,12,2),"crit":(40,120,90),
                            "stall":(0,3000,0),"leds":(1,170,30),"fallback":(0,100,100),
                            "pwm_start":(-1,100,-1),"pwm_run":(-1,100,-1)}[key]
                        editor.setRange(lo,hi);editor.setValue(default)
                        if key in ("pwm_start","pwm_run"):
                            editor.setSpecialValueText("Авто")
                            editor.setSuffix("%")
                            editor.setToolTip("Потрібна прошивка з FAN_FLOOR=1.")
                        if key=="fallback":
                            editor.setSuffix("%")
                            editor.setToolTip("Індивідуальний резерв 0–100%. Захист ESP32 може підвищити фактичний PWM.")
                    editor.setAccessibleName(f"{kind} {ch:02d} · {key}")
                    editor.setEnabled(False)
                    editors[key]=editor
                    grid.addWidget(editor,ch,col)
                self.channel_rows[kind][ch]=editors
                label=QLabel("—");label.setMinimumWidth(0);label.setWordWrap(True)
                statuses[ch]=label
                if kind=="FAN":
                    state=QVBoxLayout()
                    state.setContentsMargins(0,0,0,0)
                    state.setSpacing(1)
                    state.addWidget(label)
                    calibration=QLabel("Калібр. / PID: —")
                    calibration.setProperty("role","minor")
                    calibration.setWordWrap(True)
                    calibration.setMinimumWidth(0)
                    self.fan_calibration_status[ch]=calibration
                    state.addWidget(calibration)
                    grid.addLayout(state,ch,state_col)
                else:
                    grid.addWidget(label,ch,state_col)
                actions=QHBoxLayout()
                actions.setSpacing(4)
                button=QPushButton(self._power_caption(kind,bool(self._power_hidden[kind]&(1<<(ch-1)))))
                button.clicked.connect(lambda _=False,k=kind,c=ch:self._toggle_channel_power(k,c))
                button.setEnabled(False)
                self.power_buttons[kind,ch]=button
                self.channel_row_buttons.append((kind,ch,button))
                actions.addWidget(button)
                grid.addLayout(actions,ch,state_col+1)
            grid.setColumnStretch(1,2);grid.setColumnStretch(state_col,1)
            # All eight rows are present even if FAN visibility is disabled.
            # Only horizontal overflow may scroll inside the table.
            scroll=_ChannelTableScroll(table)
            self.channel_table_scrolls[kind]=scroll
            card_layout.addWidget(scroll)
            buttons=QHBoxLayout()
            status=QLabel("Зчитай параметри ESP32 перед редагуванням.")
            status.setProperty("role","minor")
            status.setWordWrap(True)
            status.setMinimumWidth(0)
            self.channel_batch_status[kind]=status
            buttons.addWidget(status,1)
            if kind=="ARGB":
                self.argb_names_save=QPushButton("Зберегти назви")
                self.argb_names_save.clicked.connect(self._save_argb_names)
                buttons.addWidget(self.argb_names_save)
            read=QPushButton("Зчитати всі")
            read.clicked.connect(lambda _=False,k=kind:self._read_channel_rows(k))
            self.channel_read_buttons[kind]=read
            buttons.addWidget(read)
            save=QPushButton("Зберегти FAN у ESP32" if kind=="FAN" else "Зберегти ARGB у ESP32")
            save.setProperty("role","primary")
            save.clicked.connect(lambda _=False,k=kind:self._save_channel_rows(k))
            self.channel_save_buttons[kind]=save
            buttons.addWidget(save)
            if kind=="FAN":
                grid.addLayout(buttons,12,0,1,state_col+2)
            else:
                # One shared current-limit editor in the ARGB table.
                self.rgb_budget.setParent(table)
                self.rgb_budget.setAccessibleName("Бюджет 5 В, мА · усі ARGB")
                self.rgb_budget.setToolTip(
                    "Спільний програмний ліміт струму для 8 ARGB; не замінює запобіжник.")
                budget_row = QHBoxLayout()
                budget_title=QLabel("Бюджет 5 В, мА")
                budget_title.setProperty("role","labelTitle")
                budget_row.addWidget(budget_title)
                self.rgb_budget.setFixedWidth(108)
                budget_row.addWidget(self.rgb_budget)
                budget_scope=QLabel("Усі 8 ARGB")
                budget_scope.setProperty("role","minor")
                budget_row.addWidget(budget_scope)
                budget_row.addStretch(1)
                grid.addLayout(budget_row,9,0,1,state_col+2)
                grid.addLayout(buttons,10,0,1,state_col+2)
                self.rgb_budget.show()
                scroll.fit_rows()
        self.output_channel=QComboBox(self)
        for ch in range(1,9):
            self.output_channel.addItem(f"FAN / ARGB {ch:02d}",ch)
        self.output_channel.hide()
        self.output_buttons=[]
        self.output_channel.currentIndexChanged.connect(self._update_output_buttons)
        self._mount_fan_shared_row(pwm_note)
        channel_layout.addStretch(1)
        self.tabs.addTab(self.channel_page, "Канали")
        self.fan_groups = FanGroupsDialog(
            controller.settings, lambda message: controller.send(message), controller,
            controller._disable_auto_for_manual_change, embedded=True)
        self.tabs.addTab(self.fan_groups, "Групи FAN")
        self._tab_policies = [self.tabs.widget(i).sizePolicy() for i in range(self.tabs.count())]
        limitations = QLabel(
            "GPIO 8 PWM / 8 TACH / 8 ARGB налаштовуються у вкладці GPIO. "
            "Нова розкладка зберігається в ESP32 NVS і працює після перезапуску. "
            "Фізична схема плати, fail-ON, DC PWM interlock та PWR_SW "
            "залишаються апаратними обмеженнями."
        )
        limitations.setWordWrap(True)
        limitations.setProperty("role", "minor")

        self.action_footer = QFrame()
        self.action_footer.setObjectName("settingsActionFooter")
        footer_layout = QVBoxLayout(self.action_footer)
        footer_layout.setContentsMargins(16, 11, 16, 11)
        footer_layout.setSpacing(6)
        footer_layout.addWidget(QLabel("ЗАСТОСУВАТИ НАЛАШТУВАННЯ"))
        self.action_stack = QStackedWidget()
        self.action_stack.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )
        for action_layout in (wifi_actions, mqtt_actions):
            pane = QWidget()
            pane_layout = QHBoxLayout(pane)
            pane_layout.setContentsMargins(0, 0, 0, 0)
            pane_layout.setSpacing(10)
            while action_layout.count():
                item = action_layout.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    pane_layout.addWidget(widget)
            pane_layout.addStretch(1)
            self.action_stack.addWidget(pane)
        footer_layout.addWidget(self.action_stack)
        # Put the important action immediately below the active form.
        # Related navigation and hardware disclaimer remain secondary.
        root.addWidget(self.action_footer)
        self.limitations = limitations
        root.addWidget(limitations)
        root.addStretch(1)
        self._action_buttons = (
            self.refresh_button, self.wifi_save, self.wifi_disable,
            self.mqtt_save, self.mqtt_reset, self.rgb_save, self.fan_save,
            self.fan_pwm_save, self.fan_pwm_refresh,
        )
        self._editors = {
            "wifi": (self.wifi_ssid, self.wifi_password, self.wifi_reveal, self.wifi_open),
            "mqtt": (self.mqtt_host, self.mqtt_port, self.mqtt_user,
                     self.mqtt_password, self.mqtt_reveal, self.mqtt_enabled,
                     self.mqtt_discovery, self.mqtt_temperature),
            "argb": (self.rgb_count, self.rgb_reverse, self.rgb_brightness, self.rgb_budget),
            "fan": (self.fan_ppr, self.fan_critical, self.fan_stall),
            "fan_pwm": (self.fan_pwm_frequency,),
        }
        previous_tab = str(controller.settings.value("esp32SettingsTab", "wifi"))
        self.select_tab(previous_tab)
        self.tabs.currentChanged.connect(self._remember_tab)
        self.tabs.currentChanged.connect(self._fit_active_tab)
        self.tabs.currentChanged.connect(self._show_tab_actions)
        self._show_tab_actions(self.tabs.currentIndex())
        self._fit_active_tab()
        self.set_connected(False)

    def _mount_fan_shared_row(self,pwm_note):
        """Frequency is controller-wide; reserve PWM is in each FAN row."""
        table=self.channel_tables["FAN"]
        grid=table.layout()
        self.fan_pwm_box.setParent(self.channel_page)
        self.fan_pwm_box.hide()
        for widget in (self.fan_pwm_frequency,self.fan_pwm_save,self.fan_pwm_refresh,
                       self.fan_pwm_current,self.fan_pwm_status):
            widget.setParent(table)
            widget.show()
        # Keep the warning in the tooltip and confirmation/error handlers.
        pwm_note.hide()
        self.fan_pwm_frequency.setToolTip(pwm_note.text())
        heading=QLabel("Спільна частота PWM")
        heading.setProperty("role","labelTitle")
        grid.addWidget(heading,9,0,1,2)
        frequency=QHBoxLayout()
        frequency.setContentsMargins(0,0,0,0)
        frequency.setSpacing(5)
        frequency.addWidget(QLabel("PWM, Гц"))
        frequency.addWidget(self.fan_pwm_frequency,1)
        self.fan_pwm_refresh.setText("Зчитати")
        self.fan_pwm_refresh.setAccessibleName("Прочитати частоту PWM")
        self.fan_pwm_save.setText("Записати")
        self.fan_pwm_save.setAccessibleName("Застосувати й зберегти частоту PWM в ESP32")
        frequency.addWidget(self.fan_pwm_refresh)
        self.fan_pwm_save.setProperty("role","primary")
        frequency.addWidget(self.fan_pwm_save)
        columns=grid.columnCount()
        grid.addLayout(frequency,9,2,1,columns-2)
        frequency_status=QVBoxLayout()
        frequency_status.setSpacing(2)
        for widget in (self.fan_pwm_current,self.fan_pwm_status):
            widget.setWordWrap(True)
            widget.setMinimumWidth(0)
            frequency_status.addWidget(widget)
        grid.addLayout(frequency_status,10,0,2,columns)
        self.channel_table_scrolls["FAN"].fit_rows()

    def set_fallback_supported(self, enabled: bool) -> None:
        self.fallback_supported = bool(enabled)
        for ch,row in self.channel_rows["FAN"].items():
            editor=row["fallback"]
            if not enabled:
                self._fan_snapshot.get(ch,{}).pop("fallback",None)
            editor.setToolTip(
                "Індивідуальний резерв 0–100%. Аварійні режими ESP32 можуть підвищувати PWM."
                if enabled else "Для індивідуального резерву потрібна прошивка з FALLBACK_CH=1.")
        self._update_channel_row_buttons()

    def set_fan_floor_supported(self,enabled: bool) -> None:
        self.fan_floor_supported=bool(enabled)
        for ch,row in self.channel_rows["FAN"].items():
            for key in ("pwm_start","pwm_run"):
                if not enabled:self._fan_snapshot.get(ch,{}).pop(key,None)
                row[key].setToolTip(("0–100% або Авто (за калібруванням, якщо воно є). "
                    "Пусковий PWM має бути не нижчим за мінімальний хід. "
                    "Працює без TACH; нульовий запит дозволяє зупинку.") if enabled
                    else "Для ручних порогів потрібна прошивка з FAN_FLOOR=1.")
        self._update_channel_row_buttons()

    def _row_keys(self,kind,row):
        return tuple(k for k in row if (k!="fallback" or self.fallback_supported)
                     and (k not in ("pwm_start","pwm_run") or self.fan_floor_supported))

    def _hardware_for(self, kind):
        return self._argb_output_hardware if kind == "ARGB" else self._output_hardware

    def _update_output_buttons(self, *_args) -> None:
        ch = self.output_channel.currentData()
        idle = self._active is None and self._verify is None and self._row_batch_kind is None and self._power_pending is None
        ready = idle and self.connected and ch is not None and bool(self._output_hardware & (1 << (ch-1)))
        for button in self.output_buttons:
            button.setEnabled(ready)
        for kind,channel,button in self.channel_row_buttons:
            button.setEnabled(idle and self.connected and bool(self._hardware_for(kind) & (1 << (channel-1))))

    def _power_fail(self,message):
        pending=self._power_pending
        self._power_pending=None;self._power_timer.stop()
        if pending:self.channel_batch_status[pending["kind"]].setText("⚠ "+message)
        self._update_buttons()

    def _power_query(self,*commands):
        for command in commands:
            if not self.controller.send(command):
                self._power_fail("Команду не надіслано; перечитай стан")
                return False
        self._power_timer.start(6000)
        return True

    def _toggle_channel_power(self,kind,ch):
        c=self.controller;s=c.dashboard
        if not self.connected or not s._channel_mask_known or not self._hardware_for(kind)&(1<<(ch-1)):return
        if self._power_pending or self._active is not None or self._verify is not None or self._row_batch_kind:return
        if s.profile_operation.busy or s.case_layout.pending or s.temperature_argb._busy() or self.assist_dialog._busy:return
        if kind=="FAN" and any(x.mode=="cal" for x in c.fan_status.values()):return
        enable=bool(self._power_hidden[kind]&(1<<(ch-1)))
        if kind=="FAN" and not enable:
            if QMessageBox.warning(self,"Фізичний FAN",
                f"Запросити PWM 0% для FAN {ch:02d}? Перевір достатнє охолодження. Захист ESP32 може відхилити зупинку.",
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:return
        if kind=="ARGB":
            if not c.argb_state_supported or not c.argb_rgb_supported:
                self.channel_batch_status[kind].setText("Потрібна прошивка з повним ARGBSTATE. Видимість можна змінити окремо.")
                return
            host=s.profile_operation.host()
            if host.get("kind")!="none":
                self.channel_batch_status[kind].setText("Спочатку зупини зовнішній потік, щоб не змінити інші зони.")
                return
        self._power_pending=dict(kind=kind,ch=ch,enable=enable,phase="verify" if kind=="FAN" else "before",wire=Readbacks(),row=None)
        self.channel_batch_status[kind].setText(f"Очікуємо підтвердження {kind} {ch:02d}…")
        self._update_buttons()
        if kind=="FAN":
            c._disable_auto_for_manual_change()
            self._power_query(f"AUTO {ch}" if enable else f"FAN {ch} 0","STATUS")
        else:self._power_query("ARGBSTATE?")

    def _power_confirm(self):
        p=self._power_pending
        if not p:return
        kind,ch,enable=p["kind"],p["ch"],p["enable"];bit=1<<(ch-1)
        if enable:
            self._power_hidden[kind]&=~bit
            if kind=="ARGB":self._power_saved.pop(str(ch),None)
        else:
            self._power_hidden[kind]|=bit
            if kind=="ARGB":self._power_saved[str(ch)]=p["row"]
        self.controller.settings.setValue("channelPowerV28",json.dumps(dict(self._power_hidden,restore=self._power_saved),ensure_ascii=False))
        self._power_pending=None;self._power_timer.stop()
        s=self.controller.dashboard
        mask=s.installed_channel_mask if kind=="FAN" else s.argb_installed_mask
        self._set_visibility(kind,mask|bit if enable else mask&~bit)
        self.controller.settings.sync()
        msg="Увімкнено" if enable else "Вимкнено та приховано"
        if enable and kind=="ARGB" and (not p["row"] or p["row"]["mode"]=="off"):msg="Зону повернуто; вибери ефект"
        self.channel_batch_status[kind].setText(f"✓ {kind} {ch:02d}: {msg}.")
        self._update_buttons()

    def observe_power_line(self,line):
        p=self._power_pending
        if not p:return
        ch,enable,wire,phase=p["ch"],p["enable"],p["wire"],p["phase"]
        if line.startswith("ERR "):
            self._power_fail("ESP32 відхилив операцію: "+line);return
        wire.feed(line)
        if p["kind"]=="FAN":
            state=wire.values.get(("status",ch))
            if state and ((enable and state["mode"]=="auto") or
                    (not enable and state["mode"]=="manual" and state["pwm"]==0 and state["fresh"] and
                     state["failsafe"]=="none" and not state["fault"])):
                self._power_confirm()
            return
        state=wire.values.get(("rgb",ch))
        if not state or not wire.values.get(("rgb_end",0)):return
        try:
            if state["group"] or state["mode"]==3:
                raise ValueError("Спочатку зупини групу або зовнішній потік ARGB")
            if phase in ("before","verify") and state["mode"] in (4,5,6):
                key,cmd={4:("fx","FX?"),5:("rfx","RFX?"),6:("audio","AUDIOCFG?")}[state["mode"]]
                if (key,ch) not in wire.values:
                    p["phase"]=phase+"_effect"
                    self._power_query(f"{cmd} {ch}");return
            if phase.endswith("_effect"):
                key={4:"fx",5:"rfx",6:"audio"}.get(state["mode"])
                if key and (key,ch) not in wire.values:return
                phase=phase.removesuffix("_effect")
            row=snapshot_rgb(wire,[ch],{"kind":"none"},[""]*8,False,[""]*8,False,False,False)["channels"][ch-1]
            if phase=="before":
                if enable:
                    saved=self._power_saved.get(str(ch))
                    if saved is None:saved={"mode":"off","brightness":row["brightness"]}
                    commands=channel_restore_commands(ch,saved)
                    p["row"]=saved
                else:
                    p["row"]=row
                    commands=[f"OFF {ch}"]
                p["phase"]="verify";p["wire"]=Readbacks()
                self._power_query(*commands,"ARGBSTATE?")
            elif phase=="verify":
                if not enable and row["mode"]=="off":self._power_confirm()
                elif enable and (row==p["row"] or row["mode"]==p["row"]["mode"]=="off"):self._power_confirm()
                else:self._power_fail("Фактичний режим або параметри не збігаються; видимість не змінено")
        except (ValueError,KeyError,TypeError,AttributeError) as exc:self._power_fail(str(exc))

    def _control_output(self, action: str, *, channel=None) -> None:
        ch=self.output_channel.currentData() if channel is None else channel
        if (not self.connected or ch is None or not self._output_hardware & (1 << (ch-1))
                or self._active is not None or self._verify is not None or self._row_batch_kind is not None):
            return
        if action == "stop":
            if QMessageBox.warning(self, "Фізичний FAN",
                    f"Запросити PWM 0% для FAN {ch:02d}? Перевір достатнє охолодження. Захист ESP32 може відхилити зупинку.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
            self.controller._disable_auto_for_manual_change()
        command = {"stop": f"FAN {ch} 0", "auto": f"AUTO {ch}", "off": f"OFF {ch}"}[action]
        if self.controller.send(command):
            self.controller.send("STATUS")

    def update_output_status(self, status) -> None:
        if not self.connected:
            return
        text = f"{status.pwm}% · {status.rpm} RPM" if status.rpm_feedback else f"{status.pwm}%"
        if status.failsafe not in ("none", "unknown"):
            text += " · захист"
        self.output_status[status.channel].setText(text)

    def _set_visibility(self,kind,mask):
        shell=getattr(self.controller,"dashboard",None)
        if shell is not None:
            (shell.set_fan_installed_mask if kind=="FAN" else shell.set_argb_installed_mask)(mask & ~self._power_hidden[kind])

    def _save_channels(self,*_args,kind="FAN"):
        checks=self.channel_checks if kind=="FAN" else self.argb_channel_checks
        self._set_visibility(kind,sum(1 << (ch-1) for ch,box in checks.items() if box.isChecked()))

    def _select_channel(self,kind,ch):
        shell=self.controller.dashboard
        if kind=="FAN":
            self.controller.fan_box.setCurrentIndex(ch-1)
            self.fan_zone.setCurrentIndex(ch-1)
            shell.stack.currentWidget().ensureWidgetVisible(self.channel_rows["FAN"][ch]["ppr"])
        else:
            shell.sync_zone(ch-1)
            self.rgb_zone.setCurrentIndex(ch-1)
            shell.stack.currentWidget().ensureWidgetVisible(self.channel_rows["ARGB"][ch]["leds"])

    @staticmethod
    def _row_value(editor,key):
        if key=="type":return editor.currentData()
        if key=="reverse":return editor.isChecked()
        return editor.value()

    @staticmethod
    def _set_row_value(editor,key,value):
        if key=="type":
            index=editor.findData(value)
            if index>=0:editor.setCurrentIndex(index)
        elif key=="reverse":editor.setChecked(value)
        else:editor.setValue(value)

    def _sync_row_readback(self,kind,ch,previous,values):
        row=self.channel_rows[kind].get(ch)
        if row is None:return
        force=(kind,ch) in self._row_refresh
        self._row_refresh.discard((kind,ch))
        if force and not any(k==kind for k,_ in self._row_refresh):
            self.channel_batch_status[kind].setText("Параметри прочитано.")
        for key,editor in row.items():
            if key in values and (force or key not in previous or self._row_value(editor,key)==previous[key]):
                self._set_row_value(editor,key,values[key])

    def _update_channel_row_buttons(self):
        if not hasattr(self,"channel_rows"):return
        busy=self._active is not None or self._verify is not None or bool(self._operations) or self._row_batch_kind is not None or self._power_pending is not None
        ready=self.connected and self.version>=8 and not busy
        for kind,snapshots in (("FAN",self._fan_snapshot),("ARGB",self._strip_snapshot)):
            loaded=False
            for ch,row in self.channel_rows[kind].items():
                available=ready and bool(self._hardware_for(kind) & (1 << (ch-1)))
                known=snapshots.get(ch,{})
                keys=self._row_keys(kind,row)
                for key,editor in row.items():
                    editor.setEnabled(available and key in known and key in keys)
                loaded|=available and all(key in known for key in keys)
            self.channel_read_buttons[kind].setEnabled(ready)
            self.channel_save_buttons[kind].setEnabled(ready and loaded and (kind=="FAN" or self._budget_current is not None))
        self.rgb_budget.setEnabled(ready and self._budget_current is not None)

    def _read_channel_rows(self,kind):
        if not self.connected or self.version<8 or self._active is not None or self._verify is not None or self._row_batch_kind or self._power_pending:
            return
        self._row_refresh={(kind,ch) for ch in range(1,9) if self._hardware_for(kind)&(1<<(ch-1))}
        self.channel_batch_status[kind].setText("Читаємо всі доступні канали…")
        for _,ch in sorted(self._row_refresh):
            if not self.controller.send(f"CONFIG {ch}" if kind=="FAN" else f"STRIPCFG? {ch}"):
                self.channel_batch_status[kind].setText("Зчитування перервано.")
                self._row_refresh.clear()
                return
        if kind=="ARGB":
            self._budget_reload = True
            if not self.controller.send("ARGBSTATUS"):
                self._budget_reload = False

    def _save_channel_rows(self,kind):
        if not self.connected or self.version<8 or self._active is not None or self._verify is not None or self._row_batch_kind or self._power_pending:
            return
        snapshots=self._fan_snapshot if kind=="FAN" else self._strip_snapshot
        pending=[]
        changed_types=[]
        for ch,row in self.channel_rows[kind].items():
            old=snapshots.get(ch,{})
            keys=self._row_keys(kind,row)
            if not self._hardware_for(kind)&(1<<(ch-1)) or not all(key in old for key in keys):
                continue
            values={key:self._row_value(row[key],key) for key in keys}
            if kind=="FAN" and "pwm_start" in values and values["pwm_start"]>=0 and values["pwm_run"]>=0 and values["pwm_start"]<values["pwm_run"]:
                self.channel_batch_status[kind].setText(f"FAN {ch:02d}: пусковий PWM не може бути нижчим за мінімальний PWM.")
                return
            if any(old[k]!=v for k,v in values.items()):
                pending.append((ch,values))
                if kind=="FAN" and values["type"]!=old["type"]:changed_types.append(ch)
        budget_changed = False
        if kind == "ARGB":
            if self._budget_current is None:
                return
            budget_changed = self.rgb_budget.value() != self._budget_current
            if budget_changed and not pending:
                # Use a verified unchanged channel for a budget-only update.
                for ch, old in snapshots.items():
                    if (self._hardware_for(kind) & (1 << (ch - 1))
                            and all(k in old for k in ("leds", "reverse", "brightness"))):
                        pending.append((ch, dict(old)))
                        break
                if not pending:
                    self.channel_batch_status[kind].setText("Спочатку зчитай канали ARGB.")
                    return
        if not pending:
            self.channel_batch_status[kind].setText("Змін немає.")
            return
        warning=(" Зміна типу FAN потребує перевірки фізичного підключення / перемички: "
                 +", ".join(map(str,changed_types))) if changed_types else ""
        if kind=="FAN" and any("fallback" in v and v["fallback"]<100 and
                              v["fallback"]!=snapshots[ch].get("fallback") for ch,v in pending):
            warning += (" Резерв нижче 100% може знизити охолодження при втраті температури. "
                        "Перевір його під навантаженням; аварійні обмеження залишаються активними.")
        if kind=="FAN" and any(any(k in v and v[k]!=snapshots[ch].get(k) for k in ("pwm_start","pwm_run")) for ch,v in pending):
            warning += (" Перевір пуск та стабільне обертання на заданих відсотках. "
                        "Без TACH контролер не може підтвердити обертання; аварійний захист не змінюється.")
        if budget_changed:
            warning += f" Спільний бюджет усіх ARGB: {self.rgb_budget.value()} мА."
        if QMessageBox.question(self,"Налаштування каналів",
            f"Зберегти {kind} для каналів "+", ".join(str(ch) for ch,_ in pending)+" в ESP32 NVS?"+warning,
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:
            return
        self._row_batch_kind=kind
        self._row_budget = self.rgb_budget.value() if kind == "ARGB" else None
        self._row_batch=deque(pending)
        self._next_channel_row()

    def _next_channel_row(self):
        kind=self._row_batch_kind
        if not kind:return
        if not self._row_batch:
            self.channel_batch_status[kind].setText("✓ Усі змінені канали підтверджено зчитуванням ESP32.")
            self._row_batch_kind=None
            self._row_budget=None
            self._update_buttons()
            return
        ch,values=self._row_batch.popleft()
        if (not self.connected or self.version < 8 or
                not self._hardware_for(kind) & (1 << (ch-1)) or
                self._active is not None or self._verify is not None):
            self._finish_channel_rows(False)
            return
        self.channel_batch_status[kind].setText(f"Запис {kind} {ch:02d}…")
        if kind=="FAN":
            old=self._fan_snapshot[ch]
            ops=[]
            if values["type"]!=old["type"]:
                ops.append((f"TYPE {ch} {values['type']}","OK TYPE_SAVED"))
            ppr,crit,stall=values["ppr"],values["crit"],values["stall"]
            if self.serial_version>=6:
                if any(values[k]!=old[k] for k in ("ppr","crit","stall")):
                    ops.append((f"FANCFG {ch} {ppr} {crit} {stall}","OK FANCFG_SAVED"))
            else:
                for key,command in (("ppr","PPR"),("crit","CRIT"),("stall","STALL")):
                    if values[key]!=old[key]:ops.append((f"{command} {ch} {values[key]}","OK CONFIG"))
            if self.fallback_supported and "fallback" in values and values["fallback"]!=old.get("fallback"):
                ops.append((f"FALLBACKCH {ch} {values['fallback']}","OK FALLBACKCH_SAVED"))
            if self.fan_floor_supported and "pwm_start" in values and any(values[k]!=old.get(k) for k in ("pwm_start","pwm_run")):
                start,run=("AUTO" if values[k]==-1 else str(values[k]) for k in ("pwm_start","pwm_run"))
                ops.append((f"FANFLOOR {ch} {start} {run}","OK FANFLOOR_SAVED"))
            if not ops:
                self._finish_channel_rows(True)
                return
            self._start(ops,"fan",dict(channel=ch,**values))
        else:
            budget=self._row_budget
            old=self._strip_snapshot[ch]
            count,reverse,bright=values["leds"],values["reverse"],values["brightness"]
            if self.serial_version>=6:
                ops=[(f"ARGBCFG {ch} {count} {int(reverse)} {budget} {bright}","OK ARGBCFG_SAVED")]
            else:
                ops=[]
                if count!=old["leds"]:ops.append((f"STRIP {ch} {count}","OK STRIP_SAVED"))
                if reverse!=old["reverse"]:ops.append((f"REVERSE {ch} {int(reverse)}","OK STRIP_SAVED"))
                if bright!=old["brightness"]:ops.append((f"BRIGHT {ch} {bright}","OK"))
                if budget!=self._budget_current:ops.append((f"RGBBUDGET {budget}","OK BUDGET_SAVED"))
            if not ops:
                self._finish_channel_rows(True)
                return
            self._start(ops,"argb",dict(channel=ch,budget=budget,**values))

    def _finish_channel_rows(self,success):
        kind=self._row_batch_kind
        if not kind:return
        if success:
            # Continue only after matching readback of the preceding channel.
            QTimer.singleShot(0,self,self._next_channel_row)
        else:
            self._row_batch.clear()
            self._row_batch_kind=None
            self._row_budget=None
            self.channel_batch_status[kind].setText("⚠ Запис зупинено: перечитай всі канали. Попередні записи можуть бути застосовані.")
            self._update_buttons()

    def _save_channel_name(self, kind: str, channel: int) -> None:
        shell = getattr(self.controller, "dashboard", None)
        if shell is not None:
            field = self.channel_name_fields[kind, channel]
            if shell.channel_names.set_name(kind, channel, field.text()):
                shell.refresh_channel_names()
            field.setText(shell.channel_names.names[kind, channel])

    @staticmethod
    def _power_caption(kind,hidden):
        if kind=="FAN":
            return "Увімкнути" if hidden else "Вимкнути"
        return "Увімкнути й показати" if hidden else "Вимкнути й приховати"

    def _save_argb_names(self):
        # Names are local PC settings, never an ESP32 write.
        shell=getattr(self.controller,"dashboard",None)
        if shell is None:
            return
        drafts={ch:self.channel_name_fields["ARGB",ch].text() for ch in range(1,9)}
        changed=False
        for ch,value in drafts.items():
            changed=shell.channel_names.set_name("ARGB",ch,value) or changed
        if changed:
            shell.refresh_channel_names()
        for ch in drafts:
            self.channel_name_fields["ARGB",ch].setText(shell.channel_names.names["ARGB",ch])
        self.channel_batch_status["ARGB"].setText("Назви ARGB збережено на ПК.")

    def sync_installed_channels(self,mask,hardware,names=None,argb_mask=None,*,argb_hardware=None):
        argb_hardware=hardware if argb_hardware is None else argb_hardware
        self._output_hardware=hardware if self.connected else 0
        self._argb_output_hardware=argb_hardware if self.connected else 0
        self._update_output_buttons()
        self._update_channel_row_buttons()
        argb_mask=mask if argb_mask is None else argb_mask
        for kind,checks,visible,available_hw in (
                ("FAN",self.channel_checks,mask,hardware),
                ("ARGB",self.argb_channel_checks,argb_mask,argb_hardware)):
            for ch,box in checks.items():
                blocked=box.blockSignals(True)
                hidden=bool(self._power_hidden[kind] & (1<<(ch-1)))
                box.setChecked(bool(visible & (1 << (ch-1))) and not hidden)
                box.setEnabled(not hidden)
                if kind=="ARGB":
                    box.setText("Показано" if box.isChecked() else "Приховано")
                self.power_buttons[kind,ch].setText(self._power_caption(kind,hidden))
                if names is not None:
                    field=self.channel_name_fields[kind,ch]
                    if not field.hasFocus():
                        field.setText(names.names[kind,ch])
                box.setToolTip("Доступний фізичний канал" if available_hw & (1 << (ch-1)) else "Фізичний канал недоступний")
                box.blockSignals(blocked)
            shown=sum(box.isChecked() for box in checks.values())
            allowed=(available_hw & ~self._power_hidden[kind] & 255).bit_count()
            count=self.channel_header_counts[kind]
            if kind=="FAN":
                count.setText(f"8 каналів · {shown} відображаються · {allowed} дозволено")
            else:
                count.setText(f"{shown} / 8 показано · {allowed} дозволено")
        if names is not None:
            self.fan_groups.sync_channels(mask,hardware,names)

    def detach_operational_tabs(self) -> None:
        """Move the actual editors to the v28 operational workspaces."""
        self.tabs.blockSignals(True)
        self.tabs.setCurrentIndex(0)
        policies = {self.tabs.widget(i): self._tab_policies[i]
                    for i in range(self.tabs.count())}
        for widget in (self.fan_groups, self.channel_page, self.assist_dialog):
            index = self.tabs.indexOf(widget)
            if index >= 0:
                self.tabs.removeTab(index)
        self._tab_keys = ("wifi", "mqtt", "gpio")
        self._tab_policies = [policies[self.tabs.widget(i)] for i in range(self.tabs.count())]
        self.tabs.blockSignals(False)
        self._fit_active_tab()
        self._show_tab_actions(0)

    def merge_workspace_tabs(self, extra_pages) -> None:
        """Mount the v57 Windows and controller pages into one native tab bar."""
        existing = {
            key: (self.tabs.tabText(index), self.tabs.widget(index),
                  self._tab_policies[index])
            for index, key in enumerate(self._tab_keys)
        }
        for key, title, widget in extra_pages:
            existing[key] = (title, widget, widget.sizePolicy())
        order = ("windows", "firmware", "wifi", "mqtt", "gpio", "console", "charts")
        previous = str(self.controller.settings.value("settingsWorkspaceTabV57", "windows"))
        if previous == "local":
            previous = "gpio"
        self.tabs.blockSignals(True)
        try:
            while self.tabs.count():
                self.tabs.removeTab(0)
            self._tab_keys = order
            self._tab_policies = []
            for key in order:
                title, widget, policy = existing[key]
                widget.setSizePolicy(policy)
                self._tab_policies.append(policy)
                self.tabs.addTab(widget, title)
            self.tabs.tabBar().setUsesScrollButtons(True)
            self.tabs.tabBar().setElideMode(Qt.TextElideMode.ElideRight)
            self.tabs.setCurrentIndex(order.index(previous) if previous in order else 0)
        finally:
            self.tabs.blockSignals(False)
        self._remember_tab(self.tabs.currentIndex())
        self._refresh_dirty_tabs()
        self._show_tab_actions(self.tabs.currentIndex())
        self._fit_active_tab()

    def _remember_tab(self, index: int) -> None:
        if 0 <= index < len(self._tab_keys):
            key = self._tab_keys[index]
            self.controller.settings.setValue(
                "settingsWorkspaceTabV57" if "windows" in self._tab_keys else "esp32SettingsTab",
                key)

    def _show_tab_actions(self, index: int) -> None:
        key = self._tab_keys[index] if 0 <= index < len(self._tab_keys) else ""
        controller_page = key in ("wifi", "mqtt", "gpio")
        self.header.setVisible(controller_page)
        self.refresh_button.setVisible(controller_page)
        self.result.setVisible(controller_page)
        self.limitations.setVisible(controller_page)
        action_index = {"wifi": 0, "mqtt": 1}.get(key)
        self.action_footer.setVisible(action_index is not None)
        if action_index is not None:
            self.action_stack.setCurrentIndex(action_index)

    def select_tab(self, key: str) -> bool:
        if key == "local":  # Legacy saved navigation / callers.
            key = "gpio"
        if key not in self._tab_keys:
            return False
        self.tabs.setCurrentIndex(self._tab_keys.index(key))
        self._fit_active_tab()
        return True

    def _fit_active_tab(self, *_args) -> None:
        page = self.tabs.currentWidget()
        if page is None:
            return
        for i, original in enumerate(self._tab_policies):
            widget = self.tabs.widget(i)
            if hasattr(widget, "set_active_for_layout"):
                widget.set_active_for_layout(widget is page)
            policy = QSizePolicy(original)
            if widget is not page:
                policy.setVerticalPolicy(QSizePolicy.Policy.Ignored)
                policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
            widget.setSizePolicy(policy)
            widget.updateGeometry()
        if self._tab_keys[self.tabs.currentIndex()] in ("gpio", "windows", "firmware", "console", "charts"):
            self.tabs.setMaximumHeight(16777215)
        else:
            self.tabs.setMaximumHeight(max(page.sizeHint().height(), page.minimumSizeHint().height())
                                       + self.tabs.tabBar().sizeHint().height() + 28)
        self.tabs.updateGeometry()
        self.updateGeometry()

    def _refresh_dirty_tabs(self) -> None:
        for key, title, dirty in (
            ("wifi", "Wi-Fi", self._wifi_dirty), ("mqtt", "MQTT / HA", self._mqtt_dirty)
        ):
            self.tabs.setTabText(self._tab_keys.index(key), title + (" •" if dirty else ""))

    def _mark_wifi_dirty(self, *_args) -> None:
        if not self._loading:
            self._wifi_dirty = True
            self._refresh_dirty_tabs()

    def _toggle_open_wifi(self, checked: bool) -> None:
        self._update_buttons()
        self._mark_wifi_dirty()

    def _mark_mqtt_dirty(self, *_args) -> None:
        if not self._loading:
            self._mqtt_dirty = True
            self._refresh_dirty_tabs()

    def _mark_ready_if_initial_read(self) -> None:
        if (self._wifi_known and self._mqtt_known and
                self.result.text().startswith("ESP32 підключено ·")):
            self._state_label("✓ Конфігурацію ESP32 зчитано")

    def _state_label(self, message: str, group: str | None = None) -> None:
        self.result.setText(message)
        role = "negative" if message.startswith("⚠") else (
            "positive" if message.startswith("✓") else "minor"
        )
        target = group or self._verify or ""
        if target.startswith("pending_"):
            target = target.removeprefix("pending_")
        widget = {"fan": self.fan_action_status,
                  "argb": self.rgb_action_status,
                  "fan_pwm": self.fan_pwm_status,
                  "reading_fan_pwm": self.fan_pwm_status}.get(target)
        for label in (self.result, widget):
            if label is None:
                continue
            label.setText(message)
            label.setProperty("role", role)
            label.style().unpolish(label)
            label.style().polish(label)

    def set_connected(self, connected: bool) -> None:
        self.connected = bool(connected)
        if not connected:
            self._power_pending=None;self._power_timer.stop()
        self._update_output_buttons()
        if not connected:
            self.set_fallback_supported(False)
            self.set_fan_floor_supported(False)
            for label in (*self.output_status.values(), *self.rgb_output_status.values()):
                label.setText("—")
            for label in self.fan_calibration_status.values():
                label.setText("Калібр. / PID: —")
                label.setToolTip("")
        self.gpio_dialog.set_connected(connected)
        self.assist_dialog.set_connected(connected)
        self.web_control.set_connected(connected)
        self.pc_standby.set_connected(connected)
        if not connected:self.ha_group_status.setText("Групові ARGB: ESP32 не підключено")
        if connected:
            self._state_label("ESP32 підключено · зчитування налаштувань…")
        else:
            self.ack_timer.stop()
            self._operations.clear()
            self._active = None
            self._verify = None
            self.version = 0
            self.serial_version = 5
            self._row_batch.clear()
            self._row_batch_kind=None
            self._row_budget=None
            self._row_refresh.clear()
            self._strip_snapshot.clear()
            self._fan_snapshot.clear()
            self._budget_current = None
            self._budget_reload = False
            self.wifi_config.clear()
            shell=getattr(self.controller,"dashboard",None)
            if shell is not None:
                shell.set_network_wifi_state(None)
            self.mqtt_config.clear()
            self._wifi_dirty = False
            self._mqtt_dirty = False
            self._wifi_known = self._mqtt_known = False
            self._rgb_known = self._fan_known = False
            self._fan_pwm_supported = self._fan_pwm_known = False
            self._fan_pwm_dirty = False
            self._fan_pwm_saved = None
            self._expected = {}
            self.fan_pwm_frequency.clear()
            self.fan_pwm_current.setText("Поточну частоту ще не прочитано")
            self.fan_pwm_status.setText("Підключи ESP32 для налаштування частоти")
            self.wifi_password.clear()
            self.mqtt_password.clear()
            self._loading = True
            self.wifi_ssid.clear()
            self.wifi_open.setChecked(False)
            self.mqtt_host.clear()
            self.mqtt_user.clear()
            self.mqtt_port.setValue(1883)
            self.mqtt_enabled.setChecked(False)
            self.mqtt_discovery.setChecked(False)
            self.mqtt_temperature.setChecked(False)
            self.wifi_reveal.setChecked(False)
            self.mqtt_reveal.setChecked(False)
            self._loading = False
            self._refresh_dirty_tabs()
            self._state_label("ESP32 не підключено · зміни недоступні")
            self.fan_action_status.setText("Підключи ESP32 для зміни порогів")
            self.rgb_action_status.setText("Підключи ESP32 для зміни параметрів")
            self.wifi_status.setText("ESP32 не підключено")
            self.mqtt_status.setText("ESP32 не підключено")
            self.wifi_diagram.update_details("Не підключено","Стан не зчитано")
            self.mqtt_diagram.update_details("Не підключено","Стан не зчитано","Discovery · —")
        self._update_buttons()

    def set_version(self, version: int, serial_version: int = 5) -> None:
        self.version = version
        self.serial_version = serial_version
        self.header.setText(
            f"ESP32 firmware v{version} · конфігурація через USB · NVS"
            if version >= 8 else
            f"ESP32 firmware v{version}: для повного налаштування потрібна прошивка v8+"
        )
        self._update_buttons()
        if version >= 8:
            self.refresh_all()

    def _update_buttons(self) -> None:
        ready = self.connected and self.version >= 8
        working = (self._active is not None or bool(self._operations) or
                   self._verify is not None or self._row_batch_kind is not None or self._power_pending is not None)
        self.tabs.setEnabled(not working)
        known = {"wifi": self._wifi_known, "mqtt": self._mqtt_known,
                 "argb": self._rgb_known, "fan": self._fan_known,
                 "fan_pwm": self._fan_pwm_supported and self._fan_pwm_known}
        for group, editors in self._editors.items():
            for editor in editors:
                editor.setEnabled(ready and known[group] and not working)
        self.wifi_password.setEnabled(
            ready and self._wifi_known and not working and not self.wifi_open.isChecked()
        )
        self.refresh_button.setEnabled(ready and not working)
        self.rgb_zone.setEnabled(ready and not working)
        self.fan_zone.setEnabled(ready and not working)
        for button, known in (
            (self.wifi_save, self._wifi_known),
            (self.wifi_disable, self._wifi_known),
            (self.mqtt_save, self._mqtt_known),
            (self.mqtt_reset, self._mqtt_known),
            (self.rgb_save, self._rgb_known),
            (self.fan_save, self._fan_known),
        ):
            button.setEnabled(ready and not working and known)
        self.fan_pwm_refresh.setEnabled(ready and self._fan_pwm_supported and not working)
        self.fan_pwm_save.setEnabled(
            ready and self._fan_pwm_supported and self._fan_pwm_known
            and self._fan_pwm_dirty and not working
        )
        self._update_channel_row_buttons()
        self._update_output_buttons()

    def refresh_all(self) -> None:
        if (not self.connected or self.version < 8 or
                self._active is not None or self._verify is not None):
            return
        for cmd in (
            "WIFI CONFIG?", "MQTT CONFIG?", "ARGBSTATUS",
            f"STRIPCFG? {self.rgb_zone.currentData()}",
            f"CONFIG {self.fan_zone.currentData()}",
        ):
            self.controller.send(cmd)
        self.refresh_fan_pwm()

    def set_fan_pwm_supported(self, supported: bool) -> None:
        self._fan_pwm_supported = bool(supported) and self.connected
        if not self._fan_pwm_supported:
            if self._verify in ("fan_pwm", "pending_fan_pwm", "reading_fan_pwm"):
                self._fail("Підтримка зміни частоти PWM більше недоступна")
            self._fan_pwm_known = False
            self._fan_pwm_saved = None
            self.fan_pwm_status.setText(
                "Онови прошивку ESP32 для зміни частоти PWM з програми"
                if self.connected else "Підключи ESP32 для налаштування частоти"
            )
        elif not self._fan_pwm_known:
            self.refresh_fan_pwm()
        self._update_buttons()

    def _mark_fan_pwm_dirty(self, *_args) -> None:
        if self._loading:
            return
        self._fan_pwm_dirty = (
            self._fan_pwm_saved is None or
            self.fan_pwm_frequency.value() != self._fan_pwm_saved.hz
        )
        if self._fan_pwm_known and self._fan_pwm_dirty:
            self._state_label("Частоту змінено лише у формі · натисни «Застосувати»",
                              group="fan_pwm")
        elif self._fan_pwm_known:
            self._state_label("Частота відповідає збереженій в ESP32", group="fan_pwm")
        self._update_buttons()

    def refresh_fan_pwm(self) -> None:
        if (not self.connected or self.version < 8 or not self._fan_pwm_supported or
                self._active is not None or self._verify is not None):
            return
        self._fan_pwm_known = False
        self._verify = "reading_fan_pwm"
        self._expected = {}
        self._state_label("Читаємо частоту PWM з ESP32…")
        self._update_buttons()
        if not self.controller.send("FANPWM?"):
            self._fail("Не вдалося прочитати частоту через USB; перечитай налаштування")
        elif self._verify == "reading_fan_pwm":
            self.ack_timer.start(5000)

    def save_fan_pwm(self) -> None:
        if (not self.connected or not self._fan_pwm_supported or
                not self._fan_pwm_known or self._fan_pwm_saved is None or
                self._active is not None or self._verify is not None):
            return
        hz = self.fan_pwm_frequency.value()
        if hz == self._fan_pwm_saved.hz:
            self._state_label("Частота не змінилась · повторний запис не потрібний",
                              group="fan_pwm")
            return
        command = fan_pwm_command(
            hz, min_hz=self._fan_pwm_saved.min_hz, max_hz=self._fan_pwm_saved.max_hz)
        self._start([(command, "OK FANPWM")], "fan_pwm", {"hz": hz})

    def _on_fan_pwm_config(self, line: str) -> None:
        # Unsolicited, disconnected or pre-ACK replies cannot confirm a save.
        if (not self.connected or not self._fan_pwm_supported or
                self._verify not in ("reading_fan_pwm", "pending_fan_pwm")):
            return
        verifying = self._verify == "pending_fan_pwm"
        try:
            actual = parse_fan_pwm_config(line)
            if verifying and actual.hz != self._expected.get("hz"):
                raise ValueError("ESP32 повернув іншу частоту після запису")
        except ValueError as exc:
            self._fail(str(exc) + "; перечитай частоту перед повтором")
            return
        self._fan_pwm_saved = actual
        self._fan_pwm_known = True
        draft_hz = self.fan_pwm_frequency.value()
        reset_draft = (self._fan_pwm_dirty and not verifying and
                       not actual.min_hz <= draft_hz <= actual.max_hz)
        self._loading = True
        try:
            self.fan_pwm_frequency.setRange(actual.min_hz, actual.max_hz)
            if verifying or not self._fan_pwm_dirty or reset_draft:
                self.fan_pwm_frequency.setValue(actual.hz)
        finally:
            self._loading = False
        self._fan_pwm_dirty = self.fan_pwm_frequency.value() != actual.hz
        self.fan_pwm_current.setText(
            f"Задано в ESP32: {actual.hz} Гц · діапазон: {actual.min_hz}–{actual.max_hz} Гц · "
            f"заводська частота цієї прошивки: "
            f"{actual.default_hz} Гц"
        )
        self._complete(True)
        read_status = "Частоту прочитано з ESP32" + (
            " · незастосоване значення у формі збережено" if self._fan_pwm_dirty else "")
        if reset_draft:
            read_status = (
                f"Чернетка {draft_hz} Гц поза новим діапазоном ESP32 "
                f"{actual.min_hz}–{actual.max_hz} Гц; її не застосовано. "
                f"У формі відновлено поточне значення {actual.hz} Гц."
            )
        self._state_label(
            "✓ ESP32 підтвердив збереження частоти · RPM-калібрування та PID скинуто"
            if verifying else read_status,
            group="fan_pwm",
        )
        if verifying:
            self.controller.refresh_after_fan_pwm_change()

    def refresh_online(self) -> None:
        if not self.connected or self.version < 8:
            return
        self.controller.send("WIFI CONFIG?")
        self.controller.send("MQTT CONFIG?")

    def request_strip(self, *_args) -> None:
        self._rgb_known = False
        self.rgb_action_status.setText("Читаємо параметри вибраної ARGB-зони…")
        self._update_buttons()
        if self.connected and self.version >= 8:
            self.controller.send(f"STRIPCFG? {self.rgb_zone.currentData()}")

    def request_fan(self, *_args) -> None:
        self._fan_known = False
        self.fan_action_status.setText("Читаємо параметри вибраного FAN…")
        self._update_buttons()
        if self.connected and self.version >= 8:
            self.controller.send(f"CONFIG {self.fan_zone.currentData()}")

    def _start(self, operations: list[tuple[str, str]],
               verify: str, expected: dict[str, object]) -> None:
        if not self.connected or self.version < 8:
            QMessageBox.warning(self, "Налаштування ESP32", "Спочатку підключи ESP32 з прошивкою v8+.")
            return
        if self._active is not None or self._verify is not None:
            return
        if not operations:
            # Preserve unsaved input in other tabs while refreshing this one.
            if verify == "wifi":
                self._wifi_dirty = False
            elif verify == "mqtt":
                self._mqtt_dirty = False
            self._refresh_dirty_tabs()
            self._state_label("Зміни не потрібні · зчитую поточний стан",
                              group=verify)
            self.refresh_all()
            return
        self._verify = verify
        self._expected = expected
        self._argb_verified.clear()
        self._operations = deque(operations)
        self._state_label("Запис налаштувань в ESP32…")
        self._send_next()

    def _send_next(self) -> None:
        self.ack_timer.stop()
        self._active = None
        if not self._operations:
            kind = self._verify
            self._state_label("ESP32 підтвердив запис · перевіряю налаштування…")
            if kind == "fan_pwm":
                # Arm verification before requesting it, including synchronous
                # serial test doubles and failures reported during send().
                self._verify = "pending_fan_pwm"
                self._update_buttons()
                if not self.controller.send("FANPWM?"):
                    self._fail("USB-запит перевірки не вдався; перечитай частоту")
                elif self._verify == "pending_fan_pwm":
                    self.ack_timer.start(5000)
                return
            if kind == "wifi":
                self.controller.send("WIFI CONFIG?")
            elif kind == "mqtt":
                self.controller.send("MQTT CONFIG?")
            elif kind == "argb":
                self.controller.send(f"STRIPCFG? {self._expected['channel']}")
                self.controller.send("ARGBSTATUS")
                self.controller.send("LEDS")
            elif kind == "fan":
                self.controller.send(f"CONFIG {self._expected['channel']}")
            self._verify = "pending_" + str(kind)
            self.ack_timer.start(5000)
            self._update_buttons()
            return
        command, ack = self._operations.popleft()
        self._active = (command.split(" ", 1)[0], ack)
        self._update_buttons()
        if not self.controller.send(command):
            self._fail("USB-запис не вдався; налаштування можуть бути застосовані частково.")
            return
        self.ack_timer.start(5000)

    def _timeout(self) -> None:
        self._fail("ESP32 не відповів на запис. Перевір COM-порт і перечитай налаштування.")

    def _fail(self, message: str, *, refresh_fan_state: bool = True) -> None:
        group = self._verify
        if self._verify == "mqtt" and self.serial_version >= 7 and self.connected:
            self.controller.send("MQTT TX CANCEL")
        self.ack_timer.stop()
        self._active = None
        self._operations.clear()
        self._verify = None
        if group in ("fan_pwm", "pending_fan_pwm", "reading_fan_pwm"):
            self._fan_pwm_known = False
            self._fan_pwm_saved = None
            self._expected = {}
            self.fan_pwm_current.setText("Поточна частота невідома · перечитай з ESP32")
        self._state_label("⚠ " + message, group=group)
        self._finish_channel_rows(False)
        self._update_buttons()
        if (group in ("fan_pwm", "pending_fan_pwm") and self.connected
                and refresh_fan_state):
            # The ESP may have invalidated calibration before a later NVS or
            # hardware step failed. Never retain calibration from old frequency.
            self.controller.refresh_after_fan_pwm_change()

    def _complete(self, success: bool) -> None:
        group = self._verify
        self.ack_timer.stop()
        self._active = None
        self._operations.clear()
        self._verify = None
        self._expected = {}
        self._state_label(
            "✓ ESP32 підтвердив і повернув збережені параметри"
            if success else
            "⚠ Параметри ESP32 відрізняються — перечитай стан перед повтором",
            group=group,
        )
        self._update_buttons()
        self._finish_channel_rows(success)

    def save_wifi(self) -> None:
        try:
            ssid = self.wifi_ssid.text()
            command = wifi_command(
                ssid, self.wifi_password.text(),
                previous_ssid=str(self.wifi_config.get("ssid", "")),
                configured=bool(self.wifi_config.get("enabled", False)),
                open_network=self.wifi_open.isChecked(),
            )
        except ValueError as exc:
            QMessageBox.warning(self, "Wi-Fi", str(exc))
            return
        self.wifi_password.clear()
        self.wifi_reveal.setChecked(False)
        self._start([(command, "OK WIFI_SET")], "wifi", {"ssid": ssid, "enabled": True})

    def disable_wifi(self) -> None:
        if QMessageBox.question(
            self, "Вимкнути Wi-Fi",
            "Видалити SSID і пароль із ESP32 NVS? MQTT та Wi-Fi ARGB від'єднаються.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self.wifi_password.clear()
        self._start([("WIFI OFF", "OK WIFI_OFF")], "wifi", {"enabled": False})

    def save_mqtt(self) -> None:
        username = self.mqtt_user.text()
        try:
            builder = mqtt_transaction_commands if self.serial_version >= 7 else mqtt_commands
            commands = builder(
                host=self.mqtt_host.text(), port=self.mqtt_port.value(),
                username=username, password=self.mqtt_password.text(),
                enabled=self.mqtt_enabled.isChecked(),
                discovery=self.mqtt_discovery.isChecked(),
                allow_temperatures=self.mqtt_temperature.isChecked(),
                current=self.mqtt_config,
            )
        except ValueError as exc:
            QMessageBox.warning(self, "MQTT", str(exc))
            return
        expected = {
            "host": self.mqtt_host.text().strip(),
            "port": self.mqtt_port.value(),
            "username": username,
            "enabled": self.mqtt_enabled.isChecked(),
            "discovery": self.mqtt_discovery.isChecked(),
            "allow_temperatures": self.mqtt_temperature.isChecked(),
        }
        self.mqtt_password.clear()
        self.mqtt_reveal.setChecked(False)
        ack = "OK MQTT_TX" if self.serial_version >= 7 else "OK MQTT_SAVED"
        self._start([(cmd, ack) for cmd in commands], "mqtt", expected)

    def reset_mqtt(self) -> None:
        if QMessageBox.question(
            self, "Очистити MQTT",
            "Видалити broker, логін та пароль MQTT із NVS ESP32?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self.mqtt_password.clear()
        operations = (
            [("MQTT TX START", "OK MQTT_TX"), ("MQTT TX CLEAR", "OK MQTT_TX"),
             ("MQTT TX COMMIT", "OK MQTT_TX")]
            if self.serial_version >= 7 else [("MQTT CLEAR", "OK MQTT_SAVED")]
        )
        expected = {"host": "", "username": "", "enabled": False, "port": 1883}
        if self.serial_version >= 7:
            expected.update({"allow_temperatures": False, "discovery": True})
        self._start(operations, "mqtt", expected)

    def save_argb(self) -> None:
        ch = self.rgb_zone.currentData()
        count = self.rgb_count.value()
        reverse = self.rgb_reverse.isChecked()
        budget = self.rgb_budget.value()
        bright = self.rgb_brightness.value()
        previous = self._strip_snapshot.get(ch, {})
        geometry_changed = (previous.get("leds") != count or
                            previous.get("reverse") != reverse)
        brightness_changed = previous.get("brightness") != bright
        budget_changed = self._budget_current != budget
        if self.serial_version >= 6 and (geometry_changed or brightness_changed or budget_changed):
            ops = [(f"ARGBCFG {ch} {count} {int(reverse)} {budget} {bright}",
                    "OK ARGBCFG_SAVED")]
        else:
            ops = []
            if previous.get("leds") != count:
                ops.append((f"STRIP {ch} {count}", "OK STRIP_SAVED"))
            if previous.get("reverse") != reverse:
                ops.append((f"REVERSE {ch} {int(reverse)}", "OK STRIP_SAVED"))
            if budget_changed:
                ops.append((f"RGBBUDGET {budget}", "OK BUDGET_SAVED"))
            if brightness_changed:
                ops.append((f"BRIGHT {ch} {bright}", "OK"))
        self._start(ops, "argb", {
            "channel": ch, "leds": count, "reverse": reverse,
            "budget": budget, "brightness": bright,
        })

    def save_fan(self) -> None:
        ch = self.fan_zone.currentData()
        # Explicit "Зберегти пороги" is the confirmation. Keep warnings inline,
        # not as a recurring modal dialog for every edit.
        ppr = self.fan_ppr.value()
        critical = self.fan_critical.value()
        stall = self.fan_stall.value()
        previous = self._fan_snapshot.get(ch, {})
        if self.serial_version >= 6:
            operations = [] if (previous.get("ppr") == ppr and
                                previous.get("crit") == critical and
                                previous.get("stall") == stall) else [
                (f"FANCFG {ch} {ppr} {critical} {stall}", "OK FANCFG_SAVED")
            ]
        else:
            operations = []
            for key, command, value in (
                ("ppr", "PPR", ppr), ("crit", "CRIT", critical),
                ("stall", "STALL", stall),
            ):
                if previous.get(key) != value:
                    operations.append((f"{command} {ch} {value}", "OK CONFIG"))
        self._start(operations, "fan",
                    {"channel": ch, "ppr": ppr, "crit": critical, "stall": stall})

    def handle_line(self, line: str) -> bool:
        if self.web_control.handle_line(line) or self.pc_standby.handle_line(line):return True
        # Legacy common reserve replies are not a per-channel readback.
        if line.startswith("FALLBACK PWM="):
            return True
        if line == "ERR calibration missing":
            # CAL GET can still be returning the expected empty calibration
            # after a frequency change. It belongs to the calibration view,
            # never to this panel's current acknowledged settings write.
            return False
        if line == "FANPWM" or line.startswith("FANPWM "):
            self._on_fan_pwm_config(line)
            return True
        if line == "ERR FANPWM" or line.startswith("ERR FANPWM "):
            if self._verify in ("fan_pwm", "pending_fan_pwm", "reading_fan_pwm"):
                calibration_busy = line == "ERR FANPWM calibration busy"
                unsupported = line == "ERR FANPWM unsupported frequency"
                if calibration_busy:
                    message = ("Триває калібрування: дочекайся завершення або скасуй його, "
                               "потім перечитай частоту")
                elif unsupported:
                    message = "Частота не підтримується апаратно; перечитай діапазон з ESP32"
                else:
                    message = f"Контролер відхилив зміну частоти: {line}; перечитай частоту"
                # These explicit rejections happen before any state changes;
                # preserve the running calibration and all prior RPM samples.
                self._fail(message, refresh_fan_state=not (calibration_busy or unsupported))
            return True
        if self.assist_dialog.handle_line(line):
            return True
        if self.gpio_dialog.handle_line(line):
            return True
        if line.startswith("WIFI_CONFIG "):
            self._on_wifi_config(fields(line, "WIFI_CONFIG"))
            return True
        if line.startswith("MQTT_CONFIG "):
            self._on_mqtt_config(fields(line, "MQTT_CONFIG"))
            return True
        if line.startswith("STRIPCFG "):
            self._on_strip_config(fields(line, "STRIPCFG"))
            return True
        if line.startswith("ARGBSTATUS "):
            self._on_argb_status(fields(line, "ARGBSTATUS"))
            return True
        if self._active is not None:
            if line == self._active[1]:
                self._send_next()
                return True
            if line.startswith("ERR "):
                self._fail(f"Контролер відхилив операцію: {line}")
                return True
        return False

    def _on_wifi_config(self, data: dict[str, str]) -> None:
        try:
            ssid = decode_value(data["SSID_HEX"], 32)
            new = {"ssid": ssid, "enabled": data["ENABLED"] == "1",
                   "connected": data["CONNECTED"] == "1",
                   "password_set": data["PASSWORD_SET"] == "1",
                   "ip": data.get("IP", "-")}
        except (ValueError, KeyError):
            self._fail("Некоректна відповідь Wi-Fi від ESP32")
            return
        self.wifi_config = new
        network_text=(ssid + " · " + str(new["ip"]) if new["connected"] else
                      ssid + " · очікує мережу" if new["enabled"] else "Вимкнено")
        self.wifi_diagram.update_details("Остання відповідь ESP32",network_text)
        shell=getattr(self.controller,"dashboard",None)
        if shell is not None:
            shell.set_network_wifi_state(new)
        self._wifi_known = True
        self._update_buttons()
        self._mark_ready_if_initial_read()
        self.wifi_status.setText(
            ("Підключено · " + str(new["ip"]) if new["connected"] else
             "Збережено, очікує мережу" if new["enabled"] else
             "Вимкнено") + (" · пароль встановлено" if new["password_set"] else "")
        )
        if not self._wifi_dirty:
            self._loading = True
            self.wifi_ssid.setText(ssid)
            self.wifi_open.setChecked(new["enabled"] and not new["password_set"])
            self._loading = False
        if self._verify == "pending_wifi":
            good = all(new.get(k) == v for k, v in self._expected.items())
            self._wifi_dirty = False
            self._refresh_dirty_tabs()
            self._complete(good)

    def _on_mqtt_config(self, data: dict[str, str]) -> None:
        try:
            new = {
                "host": decode_value(data["HOST_HEX"], 63),
                "username": decode_value(data["USER_HEX"], 31),
                "enabled": data["ENABLED"] == "1",
                "connected": data["CONNECTED"] == "1",
                "port": int(data["PORT"]),
                "discovery": data["DISCOVERY"] == "1",
                "allow_temperatures": data.get("TEMP_ALLOW", "0") == "1",
                "topic": data.get("TOPIC", ""),
            }
        except (ValueError, KeyError):
            self._fail("Некоректна відповідь MQTT від ESP32")
            return
        self.mqtt_config = new
        broker=f"{new['host']}:{new['port']}" if new["host"] else "Не задано"
        state="підключено" if new["connected"] else "офлайн" if new["enabled"] else "вимкнено"
        self.mqtt_diagram.update_details("Остання відповідь ESP32",f"{broker} · {state}",
            ("Discovery · увімкнено" if new["discovery"] else "Discovery · вимкнено") + "\nСтан HA не перевірено")
        self._mqtt_known = True
        self._update_buttons()
        self._mark_ready_if_initial_read()
        self.mqtt_status.setText(
            ("Підключено до брокера" if new["connected"] else
             "Налаштовано, офлайн" if new["enabled"] else "Вимкнено")
            + " · " + str(new["topic"])
        )
        if not self._mqtt_dirty:
            self._loading = True
            self.mqtt_host.setText(str(new["host"]))
            self.mqtt_port.setValue(int(new["port"]))
            self.mqtt_user.setText(str(new["username"]))
            self.mqtt_enabled.setChecked(bool(new["enabled"]))
            self.mqtt_discovery.setChecked(bool(new["discovery"]))
            self.mqtt_temperature.setChecked(bool(new["allow_temperatures"]))
            self._loading = False
        if self._verify == "pending_mqtt":
            good = all(new.get(k) == v for k, v in self._expected.items())
            self._mqtt_dirty = False
            self._refresh_dirty_tabs()
            self._complete(good)

    def _on_strip_config(self, data: dict[str, str]) -> None:
        try:
            ch = int(data["CH"])
            pixels = int(data["LEDS"])
            reverse = data["REVERSE"] == "1"
            brightness = int(data["BRIGHT"])
        except (ValueError, KeyError):
            return
        if not (1 <= ch <= 8 and 1 <= pixels <= 170 and 0 <= brightness <= 255):
            return
        previous=self._strip_snapshot.get(ch,{})
        self._strip_snapshot[ch] = {"leds": pixels, "reverse": reverse, "brightness": brightness}
        self._sync_row_readback("ARGB",ch,previous,self._strip_snapshot[ch])
        self._update_channel_row_buttons()
        if self.controller.led_counts is not None:
            counts = list(self.controller.led_counts)
            if counts[ch - 1] != pixels:
                counts[ch - 1] = pixels
                self.controller.set_led_counts(counts)
        if ch == self.rgb_zone.currentData():
            self._rgb_known = True
            self._update_buttons()
            self.rgb_count.setValue(pixels)
            self.rgb_reverse.setChecked(reverse)
            self.rgb_brightness.setValue(brightness)
            if self._verify != "pending_argb":
                self.rgb_action_status.setText(f"ARGB {ch:02d} · параметри прочитано")
        if self._verify == "pending_argb" and ch == self._expected.get("channel"):
            if (pixels != self._expected.get("leds") or
                    reverse != self._expected.get("reverse") or
                    brightness != self._expected.get("brightness")):
                self._complete(False)
            else:
                self._argb_verified.add("strip")
                if "budget" in self._argb_verified:
                    self._complete(True)

    def _on_argb_status(self, data: dict[str, str]) -> None:
        try:
            budget = int(data["LIMIT_MA"])
            requested = int(data["REQUESTED_MA"])
        except (ValueError, KeyError):
            return
        previous = self._budget_current
        self._budget_current = budget
        if (previous is None or self.rgb_budget.value() == previous
                or self._budget_reload or self._verify == "pending_argb"):
            self.rgb_budget.setValue(budget)
        self._budget_reload = False
        self._update_channel_row_buttons()
        limited = data.get("LIMITED_MA")
        self.argb_status.setText(
            f"{budget} мА · запит {requested} мА" +
            (f" · після обмеження {limited} мА" if limited is not None else "")
        )
        if self._verify == "pending_argb":
            if budget != self._expected.get("budget"):
                self._complete(False)
            else:
                self._argb_verified.add("budget")
                if "strip" in self._argb_verified:
                    self._complete(True)

    def on_fan_config(self, line: str) -> None:
        parts = line.split()
        if len(parts) < 3 or parts[0] != "CONFIG":
            return
        try:
            ch = int(parts[1])
            data = dict(x.split("=", 1) for x in parts[2:] if "=" in x)
            ppr = int(data["PPR"])
            crit = int(data["CRIT"])
            stall = int(data["STALL"])
        except (ValueError, KeyError):
            return
        if not (1<=ch<=8 and 1<=ppr<=12 and 40<=crit<=120 and 0<=stall<=3000):return
        previous=self._fan_snapshot.get(ch,{})
        self._fan_snapshot[ch] = {"ppr": ppr, "crit": crit, "stall": stall}
        if data.get("TYPE") in ("2","3"):
            self._fan_snapshot[ch]["type"]=int(data["TYPE"])
        if self.fallback_supported:
            try:
                value=int(data.get("FALLBACK",""))
                if 0<=value<=100:
                    self._fan_snapshot[ch]["fallback"]=value
            except ValueError:
                pass
        effective=None
        if self.fan_floor_supported:
            try:
                start,run=int(data["PWMSTART"]),int(data["PWMRUN"])
                if -1<=start<=100 and -1<=run<=100 and (start==-1 or run==-1 or start>=run):
                    self._fan_snapshot[ch].update(pwm_start=start,pwm_run=run)
                e_start,e_run=int(data["EFFECTIVE_START"]),int(data["EFFECTIVE_RUN"])
                if 0<=e_run<=e_start<=100:effective=(e_start,e_run)
            except (ValueError,KeyError):
                pass
        self._sync_row_readback("FAN",ch,previous,self._fan_snapshot[ch])
        calibration=self.fan_calibration_status[ch]
        if data.get("CALIBRATED")=="0":
            threshold="Без TACH" if data.get("TYPE")=="2" else "RPM не калібровано" if effective is not None else "Потрібне калібрування"
        elif "START" in data and "RUN" in data:
            threshold=f"Пуск {data['START']}% · хід {data['RUN']}%"
        else:
            threshold="Калібр.: —"
        caption=threshold+" · PID "+data.get("PID","—")
        if effective is not None:
            caption+=f"\nPWM: пуск {effective[0]}% / мін. {effective[1]}%"
        calibration.setText(caption)
        calibration.setToolTip(caption)
        self._update_channel_row_buttons()
        shell = getattr(self.controller, "dashboard", None)
        if shell is not None and ch == self.controller.current_fan:
            shell._refresh_curve_operating_point()
        if ch == self.fan_zone.currentData():
            self._fan_known = True
            self._update_buttons()
            self.fan_ppr.setValue(ppr)
            self.fan_critical.setValue(crit)
            self.fan_stall.setValue(stall)
            thresholds = (
                "Поріг запуску: " + data.get("START", "?") + "% · мін. хід: " +
                data.get("RUN", "?") + "%"
                if data.get("CALIBRATED") != "0"
                else "Пороги запуску/ходу: потрібне калібрування"
            )
            self.fan_info.setText(
                "Тип " + data.get("TYPE", "?") + "-pin · " + thresholds +
                " · PID " + data.get("PID", "?")
            )
            if self._verify != "pending_fan":
                self.fan_action_status.setText(f"FAN {ch:02d} · параметри прочитано")
        if self._verify == "pending_fan" and ch == self._expected.get("channel"):
            self._complete(
                ppr == self._expected.get("ppr") and
                crit == self._expected.get("crit") and
                stall == self._expected.get("stall") and
                ("type" not in self._expected or self._fan_snapshot[ch].get("type")==self._expected["type"]) and
                ("fallback" not in self._expected or self._fan_snapshot[ch].get("fallback")==self._expected["fallback"]) and
                all(k not in self._expected or self._fan_snapshot[ch].get(k)==self._expected[k] for k in ("pwm_start","pwm_run"))
            )
