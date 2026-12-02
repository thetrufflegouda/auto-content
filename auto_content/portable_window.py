"""Show and cancel the portable app's first media setup on Windows."""

from queue import Empty, SimpleQueue
from threading import Event, Thread


class SetupCancelled(RuntimeError):
    pass


def run_setup_window(provision):
    import clr

    clr.AddReference("System.Drawing")
    clr.AddReference("System.Windows.Forms")
    from System.Drawing import Point, Size
    from System.Windows.Forms import (
        Application, Button, Form, FormBorderStyle, FormStartPosition, Keys, Label, ProgressBar, ProgressBarStyle, Timer,
    )

    updates = SimpleQueue()
    cancelled = Event()
    finished = False
    result = None
    error = None

    def check_cancelled():
        if cancelled.is_set():
            raise SetupCancelled("Setup cancelled.")

    def install():
        try:
            value = provision(lambda text: updates.put(("progress", text)), check_cancelled)
            check_cancelled()
            updates.put(("done", value))
        except Exception as problem:
            updates.put(("error", problem))

    Application.EnableVisualStyles()
    window = Form()
    window.Text = "Auto Content setup"
    window.StartPosition = FormStartPosition.CenterScreen
    window.FormBorderStyle = FormBorderStyle.FixedDialog
    window.ClientSize = Size(510, 155)
    window.MaximizeBox = False
    window.MinimizeBox = False
    window.KeyPreview = True

    status = Label()
    status.Text = "Preparing media tools…"
    status.Location = Point(17, 16)
    status.Size = Size(476, 52)
    progress = ProgressBar()
    progress.Location = Point(17, 70)
    progress.Size = Size(476, 19)
    progress.Style = ProgressBarStyle.Marquee
    cancel = Button()
    cancel.Text = "Cancel setup"
    cancel.Location = Point(381, 104)
    cancel.Size = Size(112, 31)
    window.Controls.Add(status)
    window.Controls.Add(progress)
    window.Controls.Add(cancel)

    def request_cancel(*_):
        cancelled.set()
        cancel.Enabled = False
        status.Text = "Cancelling setup…"

    def close(sender, event):
        if not finished:
            event.Cancel = True
            request_cancel()

    def cancel_key(sender, event):
        if event.KeyCode == Keys.Escape:
            event.Handled = True
            request_cancel()

    def tick(*_):
        nonlocal finished, result, error
        while True:
            try:
                kind, value = updates.get_nowait()
            except Empty:
                return
            if kind == "progress":
                if not cancelled.is_set():
                    status.Text = value
                continue
            if kind == "error":
                error = value
            elif cancelled.is_set():
                error = SetupCancelled("Setup cancelled.")
            else:
                result = value
            finished = True
            window.Close()
            return

    worker = Thread(target=install, name="portable-setup")
    timer = Timer()
    timer.Interval = 100
    timer.Tick += tick
    try:
        cancel.Click += request_cancel
        window.FormClosing += close
        window.KeyDown += cancel_key
        window.Shown += lambda *_: worker.start()
        timer.Start()
        window.ShowDialog()
    finally:
        cancelled.set()
        timer.Dispose()
        window.Dispose()
        if worker.ident is not None:
            worker.join()
    if error:
        raise error
    if not finished:
        raise SetupCancelled("Setup cancelled.")
    return result
