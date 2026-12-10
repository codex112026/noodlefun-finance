"""只允许运行一个 NFF 实例：再次启动时，把已经在运行的那个窗口带到前台，然后自己退出。
实现：QLocalServer / QLocalSocket（Windows 上是命名管道，程序崩溃后会自动消失，不会留下「假占用」）。"""
import getpass
import re

from PySide6.QtCore import QObject
from PySide6.QtNetwork import QLocalServer, QLocalSocket

try:
    _USER = re.sub(r"[^A-Za-z0-9_-]", "_", getpass.getuser())
except Exception:  # noqa: BLE001
    _USER = "user"
KEY = f"NoodleFunFinance-{_USER}"      # 每个 Windows 用户各一个


class SingleInstance(QObject):
    def __init__(self, key: str = KEY):
        super().__init__()
        self.key = key
        self.server = None
        self.on_activate = None        # 有第二次启动时调用（把窗口带到前台）

    def already_running(self) -> bool:
        """已有实例在运行 → 通知它「显示窗口」并返回 True。"""
        for _ in range(2):             # 对方刚好在退出时给一次重试机会
            sock = QLocalSocket()
            sock.connectToServer(self.key)
            if sock.waitForConnected(700):
                sock.write(b"show")
                sock.flush()
                sock.waitForBytesWritten(700)
                sock.disconnectFromServer()
                return True
        return False

    def listen(self) -> bool:
        """成为主实例（开始监听）。同时启动的两个实例里，只有一个能监听成功。"""
        QLocalServer.removeServer(self.key)     # 清理上次异常退出留下的残留（Windows 上无影响）
        self.server = QLocalServer(self)
        ok = self.server.listen(self.key)
        if ok:
            self.server.newConnection.connect(self._new_connection)
        return ok

    def _new_connection(self):
        sock = self.server.nextPendingConnection()
        if sock is None:
            return
        sock.readyRead.connect(lambda s=sock: (s.readAll(), s.disconnectFromServer()))
        if self.on_activate:
            self.on_activate()


def bring_to_front(window):
    """把主窗口显示出来（最小化的还原，被挡住的提到最前）。"""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    if window is None:
        return
    window.setWindowState((window.windowState() & ~Qt.WindowMinimized) | Qt.WindowActive)
    window.show()
    window.raise_()
    window.activateWindow()
    QApplication.alert(window)
