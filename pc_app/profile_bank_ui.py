"""Independent, persisted global profile selectors for the v28 sidebar.

The UI never infers an LED colour from fan telemetry. Saved lighting snapshots
are supported for known locally requested static/rainbow/off scenes only;
advanced effects remain in their verified device editors.
"""
from __future__ import annotations
import json
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QLabel, QComboBox,
                               QInputDialog, QMessageBox)
try:
    from .profiles import PRESETS
    from .protocol import validate_curve, make_curve_command
except ImportError:
    from profiles import PRESETS
    from protocol import validate_curve, make_curve_command

FAN_LABELS = {"Silent":"Тиша", "Quiet":"Тихий", "Balanced":"Баланс",
              "Performance":"Продуктивність", "Maximum":"Максимум"}
RGB_LABELS = {"Rainbow":"Rainbow", "Static white":"Білий", "Off":"Без підсвітки",
              "Static warm":"Теплий", "Static cool":"Холодний"}


def validate_snapshot(kind, snapshot):
    if not isinstance(snapshot, list) or len(snapshot) != 8:
        raise ValueError("Профіль повинен містити 8 каналів")
    if kind == "fan":
        if not all(validate_curve(curve) for curve in snapshot):
            raise ValueError("Некоректна крива FAN")
    elif kind == "rgb":
        for entry in snapshot:
            if entry is None:
                continue
            if not isinstance(entry, dict) or entry.get("mode") not in ("off", "solid", "rainbow"):
                raise ValueError("Некоректна сцена ARGB")
            if type(entry.get("brightness")) is not int or not 0 <= entry["brightness"] <= 255:
                raise ValueError("Некоректна яскравість ARGB")
            if entry["mode"] == "solid":
                color = entry.get("rgb")
                if not isinstance(color, list) or len(color) != 3 or any(type(x) is not int or not 0 <= x <= 255 for x in color):
                    raise ValueError("Некоректний колір ARGB")
    else:
        raise ValueError("Невідомий тип профілю")
    return snapshot


class GlobalProfileSelector(QWidget):
    def __init__(self, shell, kind):
        super().__init__()
        self.shell, self.kind = shell, kind
        self.controller = shell.controller
        self.key = "globalProfilesV28/" + kind
        self.current = None
        self._profiles = {}
        try:
            raw = json.loads(str(self.controller.settings.value(self.key, "{}")))
            if isinstance(raw, dict):
                for name, value in raw.items():
                    if isinstance(name, str) and name.strip() and len(name) <= 48:
                        self._profiles[name] = validate_snapshot(kind, value)
        except (ValueError, TypeError, KeyError):
            self._profiles = {}
        self.builtins = FAN_LABELS if kind == "fan" else RGB_LABELS
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        title = QLabel("Охолодження" if kind == "fan" else "Підсвітка")
        title.setProperty("role", "labelTitle")
        layout.addWidget(title)
        self.combo = QComboBox()
        self.combo.setAccessibleName("Профіль " + title.text().lower())
        self.combo.setToolTip("Застосування — лише після явного вибору та підтвердження")
        layout.addWidget(self.combo)
        self.combo.activated.connect(self._choose)
        self.refresh()

    def refresh(self):
        previous = self.combo.blockSignals(True)
        self.combo.clear()
        self.combo.addItem("Вибрати профіль", None)
        for name, caption in self.builtins.items():
            self.combo.addItem(caption, ("builtin", name))
        for name in self._profiles:
            self.combo.addItem(name, ("user", name))
        self.combo.insertSeparator(self.combo.count())
        for caption, action in (("Зберегти новий…", "new"), ("Оновити поточний…", "update"),
                                ("Перейменувати…", "rename"), ("Видалити…", "delete")):
            self.combo.addItem(caption, ("action", action))
        self.combo.setCurrentIndex(max(0, self.combo.findData(self.current)))
        self.combo.blockSignals(previous)

    def _store(self):
        self.controller.settings.setValue(self.key, json.dumps(self._profiles, ensure_ascii=False))
        self.controller.settings.sync()

    def _targets(self):
        predicate = (self.shell.is_channel_available if self.kind == "fan" else
                     getattr(self.shell, "is_argb_available", self.shell.is_channel_available))
        return [ch for ch in range(1, 9) if predicate(ch)]

    def _snapshot(self):
        if self.kind == "fan":
            return validate_snapshot("fan", [[list(p) for p in self.controller.curves[ch]]
                                              for ch in range(1, 9)])
        from ui_dashboard import ARGB_RAINBOW
        colors = self.shell._argb_colors
        targets = set(self._targets())
        snapshot = []
        for ch in range(1, 9):
            if ch not in targets:
                snapshot.append(None)
                continue
            value = colors.get(ch)
            brightness = self.shell._argb_brightness.get(ch)
            if not value or brightness is None:
                raise ValueError("Спочатку застосуй відому статичну / Rainbow / Off сцену на кожній активній зоні. Реактивні та групові ефекти зберігай у їхніх редакторах.")
            if value == ARGB_RAINBOW:
                entry = {"mode":"rainbow", "brightness":brightness}
            elif len(value) == 1:
                entry = {"mode":"off" if value[0] == (0,0,0) else "solid",
                         "brightness":brightness, "rgb":list(value[0])}
            else:
                raise ValueError("Цей ефект не підтримує збереження у простий світловий профіль")
            snapshot.append(entry)
        return validate_snapshot("rgb", snapshot)

    def _name(self, old=""):
        name, ok = QInputDialog.getText(self, "Назва профілю", "Назва:", text=old)
        name = name.strip()
        if not ok:
            return None
        if not name or len(name) > 48 or (name != old and (name in self._profiles or name in self.builtins.values())):
            QMessageBox.warning(self, "Профілі", "Введи унікальну назву (1–48 символів).")
            return None
        return name

    def _apply(self, category, name):
        c = self.controller
        targets = self._targets()
        if not c.port or not targets or not self.shell._channel_mask_known or self.shell._demo:
            QMessageBox.information(self, "Профілі", "Підключи ESP32 та дочекайся визначення доступних каналів.")
            return False
        if self.kind == "fan":
            return bool(c.apply_profile(channels=targets, profile_name=name,
                       curves_override=self._profiles[name] if category == "user" else None))
        if QMessageBox.question(self, "Профіль підсвітки", f"Застосувати {name} до доступних ARGB?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return False
        if category == "builtin":
            return bool(c.apply_argb_scene(name, True))
        entries = self._profiles[name]
        if any(entries[ch-1] is None for ch in targets):
            QMessageBox.warning(self, "Профілі", "У профілі немає всіх активних ARGB-зон.")
            return False
        c.stop_host_argb()
        if self.shell.temperature_argb.active:
            self.shell.temperature_argb.stop()
        for ch in targets:
            entry = entries[ch-1]
            if entry["mode"] == "off":
                commands = [f"OFF {ch}"]
            else:
                commands = [f"BRIGHT {ch} {entry['brightness']}"]
                commands.append(f"RAINBOW {ch}" if entry["mode"] == "rainbow" else
                                f"LED {ch} " + " ".join(map(str, entry["rgb"])))
            for command in commands:
                if not c.send(command):
                    QMessageBox.warning(self, "Профілі", "З’єднання втрачено; можливе часткове застосування.")
                    return False
        return True

    def _choose(self, index):
        choice = self.combo.itemData(index)
        if not choice:
            self.refresh()
            return
        category, name = choice
        try:
            if category != "action":
                if self._apply(category, name):
                    self.current = (category, name)
            elif name == "new":
                new = self._name()
                if new:
                    self._profiles[new] = self._snapshot()
                    self.current = ("user", new)
                    self._store()
            elif self.current and self.current[0] == "user":
                old = self.current[1]
                if name == "update":
                    if QMessageBox.question(self, "Профілі", f"Оновити {old}?") == QMessageBox.StandardButton.Yes:
                        self._profiles[old] = self._snapshot()
                        self._store()
                elif name == "rename":
                    new = self._name(old)
                    if new and new != old:
                        self._profiles[new] = self._profiles.pop(old)
                        self.current = ("user", new)
                        self._store()
                elif name == "delete":
                    if QMessageBox.question(self, "Профілі", f"Видалити {old}?") == QMessageBox.StandardButton.Yes:
                        del self._profiles[old]
                        self.current = None
                        self._store()
            else:
                QMessageBox.information(self, "Профілі", "Спочатку вибери власний профіль.")
        except (ValueError, TypeError, KeyError) as exc:
            QMessageBox.warning(self, "Профілі", str(exc))
        finally:
            self.refresh()
