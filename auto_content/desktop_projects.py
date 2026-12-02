"""Send Windows Explorer project opens to the editor that owns the data folder."""

import ctypes
import os
from ctypes import wintypes
from hashlib import sha256
from multiprocessing.connection import Client, Listener
from pathlib import Path
from queue import Full, Queue
from threading import Event, Thread


_REQUEST_LIMIT = 4 * 32768
_REPLY_TIMEOUT = 3


def _current_session():
    session = wintypes.DWORD()
    if not ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
        raise OSError("Auto Content could not identify the current Windows session.")
    return session.value


def _pipe_id(connection, function):
    value = wintypes.DWORD()
    if function(wintypes.HANDLE(connection.fileno()), ctypes.byref(value)):
        return value.value
    return None


def _forward(address, session, project):
    with Client(address, family="AF_PIPE") as connection:
        kernel = ctypes.windll.kernel32
        if _pipe_id(connection, kernel.GetNamedPipeServerSessionId) != session:
            raise OSError("Auto Content could not reach the editor in this Windows session.")
        if process := _pipe_id(connection, kernel.GetNamedPipeServerProcessId):
            ctypes.windll.user32.AllowSetForegroundWindow(process)
        connection.send_bytes(os.fsencode(project) if project is not None else b"")
        if not connection.poll(_REPLY_TIMEOUT) or connection.recv_bytes(2) != b"ok":
            raise OSError("The open editor could not accept the request. Open the project again.")


class WindowsEditorRequests:
    """A single desktop editor per data folder, with a local pipe for launch requests."""

    @classmethod
    def open(cls, data_dir, project):
        session = _current_session()
        identity = sha256(os.fsencode(os.path.normcase(Path(data_dir).resolve()))).hexdigest()[:32]
        address = rf"\\.\pipe\AutoContent.Editor.{session}.{identity}"
        try:
            # On Windows the listener reserves the first instance of this pipe atomically.
            listener = Listener(address, family="AF_PIPE")
        except PermissionError:
            _forward(address, session, project)
            return None
        return cls(listener, session, project)

    def __init__(self, listener, session, project):
        self.queue = Queue(maxsize=16)
        self._listener = listener
        self._session = session
        self._stopped = Event()
        if project is not None:
            self.queue.put_nowait(project)
        self._thread = Thread(target=self._receive, name="explorer-projects", daemon=True)
        self._thread.start()

    def _receive(self):
        client_session = ctypes.windll.kernel32.GetNamedPipeClientSessionId
        while not self._stopped.is_set():
            try:
                connection = self._listener.accept()
            except OSError:
                return
            try:
                with connection:
                    if (self._stopped.is_set() or _pipe_id(connection, client_session) != self._session
                            or not connection.poll(_REPLY_TIMEOUT)):
                        continue
                    message = os.fsdecode(connection.recv_bytes(_REQUEST_LIMIT))
                    path = Path(message) if message else None
                    if path is not None and (
                        "\0" in message or not path.is_absolute() or path.suffix.lower() != ".acproject"
                    ):
                        continue
                    self.queue.put_nowait(path)
                    connection.send_bytes(b"ok")
            except (EOFError, Full, OSError, ValueError):
                continue

    def close(self):
        self._stopped.set()
        try:
            # Wake accept so its overlapped handle closes before the session exits.
            with Client(self._listener.address, family="AF_PIPE"):
                pass
        except OSError:
            pass
        finally:
            self._thread.join(_REPLY_TIMEOUT + 1)
            self._listener.close()
