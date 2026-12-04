"""Launch the local editing window or its headless server."""

import argparse
import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import Future
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from ntpath import isreserved
from pathlib import Path, PureWindowsPath
from queue import Empty, Queue

from .server import AppSession, LocalServer
from .worker import AUDIO_SUFFIXES, VIDEO_SUFFIXES


_LOG = logging.getLogger(__name__)
_MACOS = sys.platform == "darwin"
_DRAFT_CLOSE_TIMEOUT = 4
_PROJECT_CLOSE_TIMEOUT = 15
_FLUSH_DRAFT = "Promise.resolve().then(() => window.flushAutoContentDraft()).catch(() => false)"
_PROJECT_CLOSE_STATE = "Promise.resolve().then(() => window.projectCloseState()).catch(() => null)"
_SAVE_PROJECT_FOR_CLOSE = "Promise.resolve().then(() => window.saveProjectForClose()).catch(() => false)"


class _StartupProblem(RuntimeError):
    """A launch failure with a message suitable for the desktop dialog."""


_DESKTOP_RUNTIME = (
    "Auto Content couldn’t initialize Microsoft Edge WebView2. "
    "Install or repair the Microsoft Edge WebView2 Runtime, then open Auto Content again."
)
_LAUNCH_MESSAGES = {
    "application data": "Review access to the local data and output folders, then open Auto Content again.",
    "desktop runtime": _DESKTOP_RUNTIME,
    "local connection": "Check that Windows permits connections on localhost. "
                        "If you chose a port, try a different one or omit it.",
    "editor window": "Repair Microsoft Edge WebView2, then open the app again.",
    "shutdown": "Auto Content could not finish closing its local session. Close any remaining app window and retry.",
}
_MAC_LAUNCH_MESSAGES = {
    **_LAUNCH_MESSAGES,
    "desktop runtime": "Reinstall Auto Content to restore its macOS desktop components.",
    "local connection": "Check that macOS permits connections on localhost. "
                        "If you chose a port, try a different one or omit it.",
    "editor window": "Install any available macOS updates, then open Auto Content again.",
}


def _desktop_webview(*, portable=False):
    mac = _MACOS
    try:
        import webview
        from webview.guilib import initialize
    except ImportError as error:
        if mac:
            raise _StartupProblem(_MAC_LAUNCH_MESSAGES["desktop runtime"]) from error
        if portable:
            raise _StartupProblem(
                "A portable desktop component is missing. Extract the complete Auto Content ZIP into a new folder."
            ) from error
        raise _StartupProblem(
            "Install the desktop dependencies listed in requirements.txt, then open Auto Content again."
        ) from error

    # The pinned pywebview release can otherwise select MSHTML even with an explicit GUI preference.
    engine = initialize("cocoa" if mac else "edgechromium")
    if getattr(engine, "renderer", None) != ("wkwebview" if mac else "edgechromium"):
        raise _StartupProblem(_MAC_LAUNCH_MESSAGES["desktop runtime"] if mac else _DESKTOP_RUNTIME)
    return webview


def _mac_support_folder():
    return Path.home() / "Library" / "Application Support" / "Auto Content"


@contextmanager
def _mac_project_events(requests):
    import objc
    from AppKit import NSApplicationDelegateReplyFailure, NSApplicationDelegateReplySuccess
    from webview.platforms.cocoa import BrowserView

    def application_openFiles_(delegate, application, filenames):
        accepted = False
        if requests is not None:
            for filename in filenames:
                if isinstance(filename, str):
                    path = Path(filename)
                    if path.is_absolute() and path.suffix.lower() == ".acproject":
                        requests.put_nowait(path)
                        accepted = True
        reply = NSApplicationDelegateReplySuccess if accepted else NSApplicationDelegateReplyFailure
        application.replyToOpenOrPrint_(reply)

    # AppKit dispatches Finder's open-files event to the delegate that pywebview installs.
    objc.classAddMethods(BrowserView.AppDelegate, [objc.selector(application_openFiles_, signature=b"v@:@@")])
    try:
        yield
    finally:
        requests = None


def _write_startup_log(stage, error):
    if _MACOS:
        folder = _mac_support_folder()
    else:
        local_data = os.environ.get("LOCALAPPDATA")
        if not local_data:
            return False
        folder = Path(local_data) / "Auto Content"
    cause = error.__cause__ or error
    details = {
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "stage": stage,
        "error": type(cause).__name__,
        "python": ".".join(map(str, sys.version_info[:3])),
    }
    for name in ("errno", "winerror", "sqlite_errorname"):
        value = getattr(cause, name, None)
        if value is not None:
            details[name] = value
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "startup.log").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(details, ensure_ascii=False) + "\n")
    except OSError:
        return False
    return True


def _show_startup_failure(stage, error, *, headless):
    mac = _MACOS
    if headless or (os.name != "nt" and not mac):
        print(f"Could not start Auto Content. {error}", file=sys.stderr)
        return
    if isinstance(error, _StartupProblem):
        advice = str(error)
    elif isinstance(error, sqlite3.Error):
        advice = ("Auto Content couldn’t open its project database. Close any other Auto Content windows and try "
                  "again. If this continues, keep the data folder so your saved projects can be recovered.")
    else:
        advice = (_MAC_LAUNCH_MESSAGES if mac else _LAUNCH_MESSAGES)[stage]
    heading = "Auto Content couldn’t close cleanly." if stage == "shutdown" else "Auto Content couldn’t start."
    if _write_startup_log(stage, error):
        log = ("~/Library/Application Support/Auto Content/startup.log" if mac
               else r"%LOCALAPPDATA%\Auto Content\startup.log")
        advice += f"\n\nSee {log} for diagnostic details."
    message = f"{heading}\n\n{advice}"
    if mac:
        try:
            from AppKit import NSApplication

            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            _mac_alert(heading, advice, ("OK",))
        except Exception:
            print(message, file=sys.stderr)
        return
    import ctypes

    ctypes.windll.user32.MessageBoxW(None, message, "Auto Content", 0x10010)


def _on_window_thread(window, callback):
    native = window.native
    if native.InvokeRequired:
        from System import Action

        native.Invoke(Action(callback))
    else:
        callback()


def _on_mac_main_thread(callback):
    from Foundation import NSThread
    from PyObjCTools import AppHelper

    if NSThread.isMainThread():
        return callback()
    result = Future()

    def invoke():
        try:
            result.set_result(callback())
        except BaseException as error:
            result.set_exception(error)

    AppHelper.callAfter(invoke)
    return result.result()


def _mac_save_file(directory, filename, suffix, title):
    def choose():
        from AppKit import NSModalResponseOK, NSSavePanel
        from Foundation import NSURL

        panel = NSSavePanel.savePanel()
        panel.setTitle_(title)
        panel.setAllowedFileTypes_([suffix])
        panel.setAllowsOtherFileTypes_(False)
        panel.setCanCreateDirectories_(True)
        if directory and directory.is_dir():
            panel.setDirectoryURL_(NSURL.fileURLWithPath_(str(directory)))
        panel.setNameFieldStringValue_(filename)
        if panel.runModal() == NSModalResponseOK:
            return Path(panel.URL().path())
        return None

    return _on_mac_main_thread(choose)


def _mac_alert(title, message, buttons):
    from AppKit import NSAlert, NSAlertFirstButtonReturn, NSAlertStyleWarning

    dialog = NSAlert.alloc().init()
    dialog.setMessageText_(title)
    dialog.setInformativeText_(message)
    dialog.setAlertStyle_(NSAlertStyleWarning)
    for title in buttons:
        button = dialog.addButtonWithTitle_(title)
        if title == "Cancel":
            button.setKeyEquivalent_("\x1b")
    return dialog.runModal() - NSAlertFirstButtonReturn


def _close_mac_editor(window):
    def close():
        from AppKit import NSApplication, NSEvent, NSEventTypeApplicationDefined
        from Foundation import NSMakePoint

        window.native.close()
        # Cocoa's last-window callback stops the run loop. Wake it in case close ran outside an event.
        wake = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            NSEventTypeApplicationDefined, NSMakePoint(0, 0), 0, 0, 0, None, 0, 0, 0,
        )
        NSApplication.sharedApplication().postEvent_atStart_(wake, False)

    _on_mac_main_thread(close)


def _export_filename(hint):
    name = hint.strip() if isinstance(hint, str) else ""
    path = PureWindowsPath(name)
    if not name or len(name) > 251 or path.name != name or isreserved(name):
        return "Auto Content.mp4"
    return name if path.suffix.lower() == ".mp4" else name + ".mp4"


class _DesktopBridge:
    def __init__(self, webview, session, project_requests=None):
        self._webview = webview
        self._session = session
        self._window = None
        self._project_path = None
        self._pending_project = None
        self._project_requests = project_requests
        self._project_picker_open = threading.Event()
        self._export_directory = None
        self._lyric_directory = None

    def pick(self, kind):
        if self._window is None or not isinstance(kind, str) or kind not in {"audio", "footage", "folder"}:
            return []
        dialog = self._webview.FileDialog
        if kind == "folder":
            return list(self._window.create_file_dialog(dialog.FOLDER) or ())
        suffixes = AUDIO_SUFFIXES | VIDEO_SUFFIXES if kind == "audio" else VIDEO_SUFFIXES
        patterns = ";".join("*" + suffix for suffix in sorted(suffixes))
        paths = self._window.create_file_dialog(
            dialog.OPEN, allow_multiple=kind == "footage", file_types=(f"Media files ({patterns})", "All files (*.*)"),
        )
        return list(paths or ())

    def _choose_project_path(self, mode):
        previous = self._project_path
        directory = previous.parent if previous else None
        name = previous.name if previous else "Untitled.acproject"
        return self._choose_document_path(mode, directory, name, "acproject", "Auto Content projects", "Save Project")

    def _choose_document_path(self, mode, directory, name, suffix, label, save_title):
        mac = _MACOS
        path = None

        def choose():
            nonlocal path
            self._project_picker_open.set()
            try:
                if mac and mode == self._webview.FileDialog.SAVE:
                    path = _mac_save_file(directory, name, suffix, save_title)
                    return
                paths = self._window.create_file_dialog(
                    mode,
                    directory=str(directory) if directory else "",
                    save_filename=name,
                    file_types=(f"{label} (*.{suffix})",),
                )
                if paths:
                    path = Path(paths[0])
            finally:
                self._project_picker_open.clear()

        if mac:
            # The Cocoa backend dispatches its own open panel to the main thread.
            choose()
        else:
            _on_window_thread(self._window, choose)
        if path is not None and path.suffix.lower() != f".{suffix}":
            raise ValueError(f"Choose an .{suffix} file.")
        return path

    def export_lyric_group(self, identifier, fallback_style=None):
        if self._window is None:
            return None
        name = self._session.lyric_group_export_name(identifier)
        directory = self._lyric_directory or (self._project_path.parent if self._project_path else None)
        path = self._choose_document_path(self._webview.FileDialog.SAVE, directory, name, "aclyrics",
                                          "Auto Content lyrics", "Export Saved Lyrics")
        if path is None:
            return None
        self._session.export_lyric_group_file(path, identifier, fallback_style)
        self._lyric_directory = path.parent
        return path.name

    def import_lyric_group(self):
        if self._window is None:
            return None
        directory = self._lyric_directory or (self._project_path.parent if self._project_path else None)
        path = self._choose_document_path(self._webview.FileDialog.OPEN, directory, "", "aclyrics",
                                          "Auto Content lyrics", "Import Saved Lyrics")
        if path is None:
            return None
        result = self._session.import_lyric_group_file(path)
        self._lyric_directory = path.parent
        return result

    def project_name(self):
        return self._project_path.name if self._project_path else None

    def _set_open_project(self, path):
        self._project_path = path
        try:
            self._window.set_title(f"{path.stem} · Auto Content" if path is not None else "Auto Content")
        except Exception:
            _LOG.warning("Could not update the editor window title")
        return self.project_name()

    def confirm_new_project(self):
        if self._window is None:
            return "cancel"
        return _ask_save_project(self._window, "Save changes before starting a new project?")

    def new_project(self, revision):
        if self._window is None:
            return False
        self._session.new_project(revision)
        self._pending_project = None
        self._set_open_project(None)
        return True

    def project_request_waiting(self):
        if self._project_requests is not None:
            return not self._project_requests.empty()
        return None

    def choose_project(self, requested=False):
        self._pending_project = None
        if self._window is None:
            return None
        if requested:
            if self._project_requests is None:
                return None
            try:
                self._pending_project = self._project_requests.get_nowait()
            except Empty:
                return None
            if sys.platform == "win32":
                def activate():
                    from System.Windows.Forms import FormWindowState

                    native = self._window.native
                    if native.WindowState == FormWindowState.Minimized:
                        native.WindowState = FormWindowState.Normal
                    native.Activate()

                _on_window_thread(self._window, activate)
        else:
            self._pending_project = self._choose_project_path(self._webview.FileDialog.OPEN)
        return self._pending_project.name if self._pending_project else None

    def save_project(self, revision, save_as=False):
        if self._window is None:
            return None
        path = self._project_path
        if path is None or save_as:
            path = self._choose_project_path(self._webview.FileDialog.SAVE)
        if path is None:
            return None
        self._session.save_project_file(path, revision)
        return self._set_open_project(path)

    def open_project(self, revision):
        path, self._pending_project = self._pending_project, None
        if path is None:
            return None
        self._session.open_project_file(path, revision)
        return self._set_open_project(path)

    def choose_export(self, filename=None):
        if self._window is None:
            return None
        directory = self._export_directory
        if directory is None or not directory.is_dir():
            directory = self._session.output_dir
        path = None

        def choose():
            from System.Windows.Forms import DialogResult, SaveFileDialog

            nonlocal path
            dialog = SaveFileDialog()
            try:
                dialog.Title = "Export MP4"
                dialog.Filter = "MP4 video (*.mp4)|*.mp4"
                dialog.DefaultExt = "mp4"
                dialog.AddExtension = True
                dialog.OverwritePrompt = True
                dialog.CheckPathExists = True
                dialog.RestoreDirectory = True
                dialog.InitialDirectory = str(directory)
                dialog.FileName = _export_filename(filename)
                if dialog.ShowDialog(self._window.native) == DialogResult.OK:
                    path = Path(dialog.FileName)
            finally:
                dialog.Dispose()

        if _MACOS:
            path = _mac_save_file(directory, _export_filename(filename), "mp4", "Export MP4")
        else:
            _on_window_thread(self._window, choose)
        if path is None:
            return None
        if path.suffix.lower() != ".mp4":
            raise ValueError("Choose an .mp4 file for the export.")
        token = self._session.register_export_destination(path)
        self._export_directory = path.parent
        return token

    def choose_batch_export_folder(self):
        if self._window is None:
            return None
        directory = self._export_directory or self._session.output_dir
        paths = self._window.create_file_dialog(self._webview.FileDialog.FOLDER, directory=str(directory))
        if not paths:
            return None
        folder = Path(paths[0])
        project_name = self._project_path.stem if self._project_path else "Untitled"
        token = self._session.register_batch_export_folder(folder, project_name)
        self._export_directory = folder
        return token

    def reveal(self, identifier):
        mac = _MACOS
        if (os.name != "nt" and not mac) or not isinstance(identifier, str):
            return False
        path = self._session.output(identifier)
        if path is None or not path.is_file():
            return False
        if mac:
            command = ["/usr/bin/open", "-R", str(path)]
        else:
            explorer = Path(os.environ["WINDIR"]) / "explorer.exe"
            command = [str(explorer), "/select,", str(path)]
        subprocess.Popen(command, close_fds=True)
        return True

    def register_media_drops(self):
        from webview.dom import DOMEventHandler

        def register(selector, name, *, version_row=False):
            target = self._window.dom.get_element(selector)
            if target is None:
                return

            def accept_drop(event):
                files = event.get("dataTransfer", {}).get("files", [])
                paths = [entry.get("pywebviewFullPath") for entry in files]
                detail = paths
                if version_row:
                    number = event.get("autoContentVersionNumber")
                    if type(number) is not int or number < 1:
                        return
                    detail = {"paths": paths, "versionNumber": number}
                self._window.run_js(
                    f"window.dispatchEvent(new CustomEvent({json.dumps(name)}, "
                    f"{{detail: {json.dumps(detail)}}}));"
                )

            target.events.drop += DOMEventHandler(accept_drop, prevent_default=True)

        register("#song-drop", "auto-content-song-drop")
        register("#clips-drop", "auto-content-clips-drop")
        register("#versions-list", "auto-content-version-drop", version_row=True)


def _close_with_last_saved_draft(owner):
    if _MACOS:
        return _on_mac_main_thread(lambda: _mac_alert(
            "Draft save not confirmed",
            "Auto Content couldn't confirm that your latest changes were saved.",
            ("Cancel", "Close with Last Saved Draft"),
        )) == 1
    import ctypes

    # Yes/No, warning icon, default to No, and bring the owned dialog forward.
    flags = 0x04 | 0x30 | 0x100 | 0x10000
    return ctypes.windll.user32.MessageBoxW(
        ctypes.c_void_p(owner),
        "Auto Content couldn't confirm that your latest changes were saved.\n\n"
        "Close with the last saved draft? Choose No to keep editing.",
        "Draft save not confirmed",
        flags,
    ) == 6  # IDYES


def _ask_save_project(window, prompt="Save changes to this project before closing?"):
    if _MACOS:
        choice = _on_mac_main_thread(lambda: _mac_alert(
            prompt,
            "",
            ("Save Project", "Don’t Save", "Cancel"),
        ))
        return {0: "save", 1: "discard"}.get(choice, "cancel")
    from System.Drawing import Point, Size
    from System.Windows.Forms import (
        AutoScaleMode, Button, DialogResult, Form, FormBorderStyle, FormStartPosition, Label,
    )

    choice = DialogResult.Cancel

    def show():
        nonlocal choice
        dialog = Form()
        try:
            dialog.Text = "Auto Content"
            dialog.FormBorderStyle = FormBorderStyle.FixedDialog
            dialog.StartPosition = FormStartPosition.CenterParent
            dialog.AutoScaleMode = AutoScaleMode.Font
            dialog.ClientSize = Size(420, 104)
            dialog.MaximizeBox = dialog.MinimizeBox = dialog.ShowInTaskbar = False
            message = Label()
            message.Text = prompt
            message.Location = Point(16, 18)
            message.AutoSize = True
            dialog.Controls.Add(message)
            for index, (label, result) in enumerate((
                ("Save Project", DialogResult.Yes), ("Don’t Save", DialogResult.No), ("Cancel", DialogResult.Cancel),
            )):
                button = Button()
                button.Text = label
                button.DialogResult = result
                button.Size = Size(108, 28)
                button.Location = Point(64 + index * 116, 60)
                dialog.Controls.Add(button)
                if result == DialogResult.Yes:
                    dialog.AcceptButton = button
                if result == DialogResult.Cancel:
                    dialog.CancelButton = button
            choice = dialog.ShowDialog(window.native)
        finally:
            dialog.Dispose()

    _on_window_thread(window, show)
    return {DialogResult.Yes: "save", DialogResult.No: "discard"}.get(choice, "cancel")


class _DraftClose:
    def __init__(self, window, project_picker_open):
        self._window = window
        self._project_picker_open = project_picker_open
        self._lock = threading.Lock()
        self._pending = False
        self._approved = False
        self._evaluation = None

    def on_closing(self):
        # Native close delegates run on the UI thread. Return before calling into the editor.
        mac = _MACOS
        with self._lock:
            if not mac and (self._approved or not self._window.events.loaded.is_set()):
                return True
            if not self._pending and not (mac and self._project_picker_open.is_set()):
                owner = None if mac else self._window.native.Handle.ToInt64()
                self._pending = True
                threading.Thread(target=self._finish, args=(owner,), daemon=True).start()
        # For Cmd+Q, let Python close the window and unwind the local session.
        return False

    def _wait_for_hook(self, script, *, wait_for_picker=False):
        if self._evaluation is not None and self._evaluation.is_alive():
            return None
        arrived = threading.Event()
        result = None

        def receive(value):
            nonlocal result
            result = value
            arrived.set()

        def evaluate():
            try:
                self._window.evaluate_js(script, callback=receive)
            except Exception:
                receive(None)

        # WebView2 evaluation itself can stall. Keep the deadline independent and avoid piling up requests.
        timeout = _PROJECT_CLOSE_TIMEOUT if wait_for_picker else _DRAFT_CLOSE_TIMEOUT
        deadline = time.monotonic() + timeout
        self._evaluation = threading.Thread(target=evaluate, daemon=True)
        self._evaluation.start()
        while True:
            remaining = max(0, deadline - time.monotonic())
            if arrived.wait(min(0.1, remaining) if wait_for_picker else remaining):
                break
            if wait_for_picker and self._project_picker_open.is_set():
                deadline = time.monotonic() + timeout
            elif time.monotonic() >= deadline:
                return None
        self._evaluation.join(max(0, deadline - time.monotonic()))
        return result

    def _finish(self, owner):
        try:
            mac = _MACOS
            if mac and not self._window.events.loaded.is_set():
                _close_mac_editor(self._window)
                return
            state = self._wait_for_hook(_PROJECT_CLOSE_STATE)
            choice = _ask_save_project(self._window) if state == "dirty" else "discard"
            if choice == "cancel":
                return
            if choice == "save":
                # The user can leave Save As open. A cancellation or failed project write keeps the editor open.
                if self._wait_for_hook(_SAVE_PROJECT_FOR_CLOSE, wait_for_picker=True) is not True:
                    return
            elif (self._wait_for_hook(_FLUSH_DRAFT) is not True
                  and not _close_with_last_saved_draft(owner)):
                return
            if mac:
                _close_mac_editor(self._window)
            else:
                with self._lock:
                    self._approved = True
                self._window.destroy()
        except Exception:
            _LOG.exception("Could not complete the editor close request")
        finally:
            with self._lock:
                self._approved = False
                self._pending = False


def _window(webview, server, session, project_requests=None):
    webview.settings["ALLOW_DOWNLOADS"] = True
    bridge = _DesktopBridge(webview, session, project_requests)
    bridge._window = webview.create_window(
        "Auto Content", server.origin, width=1400, height=920, min_size=(1054, 680), js_api=bridge,
    )
    bridge._window.events.loaded += bridge.register_media_drops
    bridge._window.events.closing += _DraftClose(bridge._window, bridge._project_picker_open).on_closing
    if _MACOS:
        webview.start(gui="cocoa")
    else:
        icon = Path(__file__).resolve().with_name("web") / "app-icon.ico"
        webview.start(gui="edgechromium", icon=str(icon))


def _stop_server(server, thread):
    if thread.is_alive():
        server.shutdown()
        thread.join()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the local Auto Content editor.")
    parser.add_argument("--headless", action="store_true", help="serve the editor without creating a desktop window")
    parser.add_argument("--port", type=int, default=0, help="request a loopback port, or use an available port with 0")
    parser.add_argument("--data-dir", type=Path, help="use isolated local state and place exports inside it")
    parser.add_argument("--model-dir", type=Path, help="use a local Whisper model directory")
    parser.add_argument("--project", type=Path, help="open an Auto Content project")
    args = parser.parse_args(argv)
    if args.project is not None:
        if args.project.suffix.lower() != ".acproject":
            parser.error("Choose an .acproject file.")
        if args.headless and args.data_dir is None:
            parser.error("A headless project open requires an explicit --data-dir.")
        args.project = args.project.absolute()
    stage = "desktop runtime"
    try:
        with ExitStack() as cleanup:
            stage = "application data"
            data_dir, model_dir = args.data_dir, args.model_dir
            requests = None
            if (not args.headless and sys.platform == "win32" and data_dir is not None
                    and os.environ.get("AUTO_CONTENT_INSTALLED") == "1"):
                from .desktop_projects import WindowsEditorRequests

                try:
                    channel = WindowsEditorRequests.open(data_dir, args.project)
                except OSError as error:
                    raise _StartupProblem("Auto Content could not reach its current editor. "
                                          "Close other Auto Content windows and try again.") from error
                if channel is None:
                    return 0
                cleanup.callback(channel.close)
                requests = channel.queue
            elif not args.headless and (_MACOS or args.project is not None):
                requests = Queue()
                if args.project is not None:
                    requests.put_nowait(args.project)
            stage = "desktop runtime"
            webview = None if args.headless else _desktop_webview()
            if _MACOS and requests is not None:
                cleanup.enter_context(_mac_project_events(requests))
            stage = "application data"
            if _MACOS:
                data_dir = data_dir or _mac_support_folder()
                if model_dir is None and not os.environ.get("AUTO_CONTENT_MODEL_DIR"):
                    model_dir = data_dir / "models" / "whisper"
            session = AppSession(data_dir, data_dir / "outputs" if data_dir else None, model_dir)
            cleanup.callback(session.close)
            if args.headless and args.project is not None:
                session.open_project_file(args.project, session.draft()["revision"])
            stage = "local connection"
            server = LocalServer(session, args.port, cocoa_bridge=_MACOS and not args.headless)
            cleanup.callback(server.server_close)
            server_thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
            cleanup.callback(_stop_server, server, server_thread)
            server_thread.start()
            if args.headless:
                print(server.origin, flush=True)
                while server_thread.is_alive():
                    server_thread.join(timeout=0.25)
            else:
                stage = "editor window"
                _window(webview, server, session, requests)
            stage = "shutdown"
    except KeyboardInterrupt:
        pass
    except Exception as error:
        _show_startup_failure(stage, error, headless=args.headless)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
