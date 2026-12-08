"""One bundled RGB fan identity for the application, tray and browser."""
from pathlib import Path

STATIC = Path(__file__).with_name('static')


def application_icon():
    from PySide6.QtGui import QIcon

    icon = QIcon(str(STATIC / 'favicon.ico'))
    return QIcon(str(STATIC / 'fanargb-light.png')) if icon.isNull() else icon


def configure_application(app):
    app.setApplicationName('FanARGB Light')
    app.setApplicationDisplayName('FanARGB Light')
    app.setWindowIcon(application_icon())
