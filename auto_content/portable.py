"""Provision and launch an extracted Windows distribution."""

import argparse
import base64
import csv
import ctypes
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from contextlib import nullcontext
from http.client import IncompleteRead
from ntpath import isreserved
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .portable_window import SetupCancelled, run_setup_window


FFMPEG_VERSION = "8.1.1"
FFMPEG_ARCHIVE = f"ffmpeg-{FFMPEG_VERSION}-essentials_build"
FFMPEG_URL = f"https://github.com/GyanD/codexffmpeg/releases/download/{FFMPEG_VERSION}/{FFMPEG_ARCHIVE}.zip"
FFMPEG_SIZE = 109282242
FFMPEG_DIGEST = "6f58ce889f59c311410f7d2b18895b33c03456463486f3b1ebc93d97a0f54541"
FFMPEG_FILES = {
    "bin/ffmpeg.exe": (101457920, "228d7a8556258de907fdb55f36850078ebc7680b84ec30d84ea02e99bec1d1eb"),
    "bin/ffprobe.exe": (101251072, "0fde260f5abd35c9cafd96f594cc76365a780c1b73a90e35b6a3409ea1db1bf0"),
    "LICENSE": (35147, "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903"),
    "README.txt": (41429, "af90ccd9d705c74cadb9c36918664353de0533eade19f7ccd5cbe6081c262001"),
}
PYAV_VERSION = "19.0.2"
PYAV_WHEEL = f"av-{PYAV_VERSION}-cp312-abi3-win_amd64.whl"
PYAV_URL = f"https://files.pythonhosted.org/packages/32/5a/743a83666ded197df8b9957e2800bef9a39d52b23be2ca211bbd14b5fb22/{PYAV_WHEEL}"
PYAV_SIZE = 28150949
PYAV_DIGEST = "3ce5a1d7b916d13c16ac58f1756f0fee4af2d53f02bc1403e18550b50d375a22"
PYAV_RECORD = f"av-{PYAV_VERSION}.dist-info/RECORD"
PYAV_RECORD_DIGEST = "8fcb2ed5dd38cd12ff15bdde005ac5949867240e6abb49afbc21b73e6e5ac6e3"
MEDIA_FOLDER = f"ffmpeg-{FFMPEG_VERSION}_pyav-{PYAV_VERSION}"
NATIVE_WHEEL_PACKAGES = {
    "llvmlite": ("llvmlite", "llvmlite/binding/llvmlite.dll"),
    "numpy": ("numpy", "numpy/_core/_multiarray_umath.cp313-win_amd64.pyd"),
    "scikit-learn": ("sklearn", "sklearn/.libs/vcomp140.dll"),
    "soxr": ("soxr", "soxr/soxr_ext.pyd"),
}
NATIVE_WHEEL_MANIFEST = PurePosixPath(".runtime/native-wheels.json")
NATIVE_WHEEL_PARENT = "native-tools"
SYSTEM_VC_RUNTIME = "14.51.36247.0"
SYSTEM_VC_URL = "https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist?view=msvc-170"
MODEL_REPO = "dropbox-dash/faster-whisper-large-v3-turbo"
MODEL_REVISION = "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf"
MODEL_FILES = {
    "config.json": (2263, "b0253ea6c0d3bea6b1e19e91a02acfd3b53f4467362efcb5a3e6b16c9b3a9b7e"),
    "model.bin": (1617884929, "e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da"),
    "preprocessor_config.json": (340, "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711"),
    "tokenizer.json": (2710337, "297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd"),
    "vocabulary.json": (1068114, "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1"),
}


def file_matches(path: Path, size: int, digest: str) -> bool:
    try:
        if not path.is_file() or path.stat().st_size != size:
            return False
        with path.open("rb") as source:
            return hashlib.file_digest(source, "sha256").hexdigest() == digest
    except OSError:
        return False


def fetch_verified(url: str, destination: Path, size: int, digest: str, *,
                   show_progress=False, on_progress=None, check_cancelled=None):
    if urlsplit(url).scheme != "https":
        raise ValueError("Asset downloads require HTTPS.")
    request = Request(url, headers={"User-Agent": "Auto Content Portable"})
    checksum = hashlib.sha256()
    received = 0
    next_progress = 5
    if check_cancelled:
        check_cancelled()
    try:
        with urlopen(request, timeout=15 if check_cancelled else 45) as source, destination.open("xb") as target:
            if urlsplit(source.geturl()).scheme != "https":
                raise RuntimeError("The download was redirected to an insecure address.")
            while chunk := source.read(1024 * 1024):
                if check_cancelled:
                    check_cancelled()
                received += len(chunk)
                if received > size:
                    raise RuntimeError(f"The download was larger than expected for {destination.name}.")
                checksum.update(chunk)
                target.write(chunk)
                if show_progress or on_progress:
                    percent = received * 100 // size
                    if next_progress <= percent < 100:
                        if on_progress:
                            on_progress(f"{destination.name} · {percent}% downloaded")
                        else:
                            print(f"    {percent}% downloaded", flush=True)
                        next_progress = 5 * (percent // 5 + 1)
    except IncompleteRead as error:
        raise RuntimeError(f"The download stopped early for {destination.name}. Run setup again.") from error
    if check_cancelled:
        check_cancelled()
    if received != size or checksum.hexdigest() != digest:
        raise RuntimeError(f"The download did not match the published size and SHA-256 for {destination.name}.")
    if on_progress:
        on_progress(f"{destination.name} · 100% downloaded and verified")
    elif show_progress:
        print("    100% downloaded and verified", flush=True)


def _tool_env(bin_dir: Path) -> dict:
    bin_dir = bin_dir.resolve()
    return {
        **os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", ""),
        "AUTO_CONTENT_MEDIA_BIN": str(bin_dir),
        "HF_HUB_DISABLE_TELEMETRY": "1", "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
        "HF_HUB_DISABLE_UPDATE_CHECK": "1", "HF_HUB_OFFLINE": "1",
    }


def _installed_files(folder: Path, files: dict) -> bool:
    return all(file_matches(folder / name, size, checksum) for name, (size, checksum) in files.items())


def native_wheel_key(wheels: list) -> str:
    if not isinstance(wheels, list) or not all(isinstance(item, dict) for item in wheels):
        raise ValueError("Invalid portable native wheel manifest.")
    names = [item.get("name") for item in wheels]
    if len(names) != len(NATIVE_WHEEL_PACKAGES) or not all(isinstance(name, str) for name in names) or (
        set(names) != NATIVE_WHEEL_PACKAGES.keys()
    ):
        raise ValueError("The portable native wheel manifest is incomplete.")
    for wheel in wheels:
        version, filename, url = (wheel.get(field) for field in ("version", "filename", "url"))
        digest, size = (wheel.get(field) for field in ("sha256", "size"))
        dist = wheel["name"].replace("-", "_")
        if not all(isinstance(value, str) for value in (version, filename, url, digest)) or not (
            re.fullmatch(r"[0-9.]+", version)
            and re.fullmatch(r"[a-f0-9]{64}", digest)
            and re.fullmatch(re.escape(f"{dist}-{version}") + r"-(cp313-cp313|cp312-abi3)-win_amd64\.whl", filename)
            and url.startswith("https://files.pythonhosted.org/")
            and urlsplit(url).path.endswith("/" + filename)
            and type(size) is int and size > 0
        ):
            raise ValueError(f"Invalid pin for the {wheel['name']} portable wheel.")
    pins = sorted((item["name"], item["sha256"]) for item in wheels)
    return hashlib.sha256(json.dumps(pins, separators=(",", ":")).encode("ascii")).hexdigest()


def native_wheel_site(wheels: list) -> PurePosixPath:
    """Return the same relative import path used by setup and the embedded interpreter."""
    return PurePosixPath(NATIVE_WHEEL_PARENT, f"cp313-{native_wheel_key(wheels)[:16]}", "python")


def _native_wheel_member(name: str, roots: set[str]) -> PurePosixPath:
    parts = name.split("/")
    if parts[0] not in roots or any(
        not part or part in {".", ".."} or "\\" in part or isreserved(part)
        for part in parts
    ):
        raise ValueError(f"Unexpected path in the portable native wheel: {name}.")
    return PurePosixPath(*parts)


def install_native_wheel(path: Path, wheel: dict, site: Path) -> None:
    package, _ = NATIVE_WHEEL_PACKAGES[wheel["name"]]
    metadata = f"{wheel['name'].replace('-', '_')}-{wheel['version']}.dist-info"
    record = f"{metadata}/RECORD"
    # NumPy's current upstream wheel includes a recorded, empty marker with its own filename.
    roots = {package, f"{package}.libs", metadata, wheel["filename"]}
    with zipfile.ZipFile(path) as archive:
        members = {}
        seen_names = set()
        for member in archive.infolist():
            name = member.filename.removesuffix("/") if member.is_dir() else member.filename
            _native_wheel_member(name, roots)
            if name.casefold() in seen_names or stat.S_ISLNK(member.external_attr >> 16):
                raise ValueError(f"Duplicate or symbolic link in the portable native wheel: {name}.")
            seen_names.add(name.casefold())
            if not member.is_dir():
                members[name] = member
        if record not in members:
            raise ValueError(f"Missing RECORD in {path.name}.")
        checksums = {}
        for row in csv.reader(archive.read(record).decode("utf-8").splitlines()):
            if len(row) != 3 or row[0] in checksums:
                raise ValueError(f"Invalid RECORD in {path.name}.")
            name, checksum, size = row
            relative = _native_wheel_member(name, roots)
            if name == record and not checksum and not size:
                checksums[name] = (relative, None, members[record].file_size)
                continue
            if not re.fullmatch(r"sha256=[A-Za-z0-9_-]{43}", checksum) or not size.isascii() or not size.isdecimal():
                raise ValueError(f"Invalid RECORD digest or size for {name}.")
            checksums[name] = (relative, base64.urlsafe_b64decode(checksum[7:] + "=").hex(), int(size))
        if set(checksums) != set(members):
            raise ValueError(f"RECORD does not match the archive contents of {path.name}.")
        for name, (relative, digest, size) in checksums.items():
            member = members[name]
            if size != member.file_size:
                raise ValueError(f"RECORD size does not match {name}.")
            destination = site / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, destination.open("xb") as target:
                shutil.copyfileobj(source, target)
            if digest and not file_matches(destination, size, digest):
                raise ValueError(f"RECORD checksum does not match {name}.")


def check_native_wheels(site: Path, executable: Path, scratch: Path) -> None:
    subprocess.run([
        str(executable), "-B", "-c",
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "import llvmlite.binding, numpy, sklearn, soxr; from librosa import beat; "
        "assert soxr.resample(numpy.ones(480), 48000, 16000).size == 160; "
        "onsets = numpy.zeros(192); onsets[::21] = 1; "
        "assert beat.beat_track(onset_envelope=onsets)[1].size > 0",
        str(site),
    ], check=True, timeout=180, env={**os.environ, "NUMBA_CACHE_DIR": str(scratch / "numba-cache")})


def prepare_native_wheels(root: Path, *, on_progress=None, check_cancelled=None) -> Path:
    from filelock import FileLock

    wheels = json.loads((root / NATIVE_WHEEL_MANIFEST).read_text(encoding="utf-8"))
    cache_key = native_wheel_key(wheels)
    site = root / native_wheel_site(wheels)
    folder = site.parent
    folder.parent.mkdir(parents=True, exist_ok=True)
    report = on_progress or _console_progress
    with FileLock(folder.parent / ".native-setup.lock", timeout=0):
        if folder.exists():
            receipt = folder / "verified.txt"
            if receipt.is_file() and receipt.read_text(encoding="ascii").strip() == cache_key and all(
                (site / module_path).is_file() for _, module_path in NATIVE_WHEEL_PACKAGES.values()
            ):
                # SoXR permits replacing just its extension with a user-built compatible version.
                return site
            raise RuntimeError(
                f"Move '{folder.name}' out of '{NATIVE_WHEEL_PARENT}' and reopen to repair the native runtime."
            )
        total_mb = (sum(item["size"] for item in wheels) + 999_999) // 1_000_000
        report(f"Downloading verified analysis libraries from PyPI (~{total_mb} MB).")
        with tempfile.TemporaryDirectory(prefix=".native-setup-", dir=folder.parent) as temporary:
            scratch = Path(temporary)
            payload = scratch / "native"
            for wheel in wheels:
                destination = scratch / wheel["filename"]
                report(f"Downloading {wheel['name']} {wheel['version']}…")
                fetch_verified(wheel["url"], destination, wheel["size"], wheel["sha256"],
                               on_progress=on_progress, check_cancelled=check_cancelled)
                install_native_wheel(destination, wheel, payload / "python")
            if check_cancelled:
                check_cancelled()
            report("Checking the analysis libraries…")
            check_native_wheels(payload / "python", Path(sys.executable), scratch)
            if check_cancelled:
                check_cancelled()
            (payload / "verified.txt").write_text(cache_key + "\n", encoding="ascii")
            payload.rename(folder)
    return site


def _pyav_member(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if not path.parts or path.parts[0] not in {"av", "av.libs", f"av-{PYAV_VERSION}.dist-info"} or any(
        part in {".", ".."} or ":" in part or "\\" in part for part in path.parts
    ):
        raise ValueError(f"Unexpected path in the PyAV wheel: {name}.")
    return path


def _installed_media(folder: Path) -> bool:
    site = folder / "python"
    record = site / PYAV_RECORD
    if not _installed_files(folder, FFMPEG_FILES) or not file_matches(record, 19989, PYAV_RECORD_DIGEST):
        return False
    for name, checksum, size in csv.reader(record.read_text(encoding="utf-8").splitlines()):
        if name == PYAV_RECORD:
            continue
        digest = base64.urlsafe_b64decode(checksum.removeprefix("sha256=") + "=").hex()
        if not file_matches(site / _pyav_member(name), int(size), digest):
            return False
    return True


def _prepare_pyav(scratch: Path, payload: Path, on_progress, check_cancelled):
    wheel = scratch / PYAV_WHEEL
    fetch_verified(PYAV_URL, wheel, PYAV_SIZE, PYAV_DIGEST,
                   on_progress=on_progress, check_cancelled=check_cancelled)
    with zipfile.ZipFile(wheel) as archive:
        for member in archive.infolist():
            if check_cancelled:
                check_cancelled()
            if member.is_dir():
                continue
            destination = payload / "python" / _pyav_member(member.filename)
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, destination.open("xb") as target:
                shutil.copyfileobj(source, target)


def prepare_media(folder: Path, *, on_progress=None, check_cancelled=None) -> Path:
    from filelock import FileLock

    folder.parent.mkdir(parents=True, exist_ok=True)
    report = on_progress or _console_progress
    with FileLock(folder.parent / ".media-setup.lock", timeout=0):
        if _installed_media(folder):
            return folder / "bin"
        if folder.exists():
            raise RuntimeError(f"The portable media tools did not pass validation. Move '{folder.name}' out of 'media-tools' and reopen the app.")
        report("Downloading the verified FFmpeg media tools from Gyan.dev (~109 MB).")
        with tempfile.TemporaryDirectory(prefix=".media-setup-", dir=folder.parent) as scratch:
            scratch = Path(scratch)
            download = scratch / f"{FFMPEG_ARCHIVE}.zip"
            payload = scratch / "media"
            fetch_verified(FFMPEG_URL, download, FFMPEG_SIZE, FFMPEG_DIGEST,
                           on_progress=on_progress, check_cancelled=check_cancelled)
            report("Extracting the media tools…")
            with zipfile.ZipFile(download) as archive:
                for name in FFMPEG_FILES:
                    if check_cancelled:
                        check_cancelled()
                    destination = payload / name
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(f"{FFMPEG_ARCHIVE}/{name}") as source, destination.open("xb") as target:
                        shutil.copyfileobj(source, target)
            report("Downloading the verified PyAV audio runtime from PyPI (~28 MB).")
            _prepare_pyav(scratch, payload, on_progress, check_cancelled)
            if check_cancelled:
                check_cancelled()
            report("Checking the media tools…")
            if not _installed_media(payload):
                raise RuntimeError("The extracted media tools did not pass validation.")
            subprocess.run(
                [sys.executable, "-B", "-m", "auto_content.setup_check"],
                env=_tool_env(payload / "bin"), check=True, timeout=60,
                cwd=payload / "bin",
            )
            subprocess.run([
                sys.executable, "-B", "-c",
                "import sys; sys.path.insert(0, sys.argv[1]); import av, faster_whisper",
                str(payload / "python"),
            ], env=_tool_env(payload / "bin"), check=True, timeout=75)
            if check_cancelled:
                check_cancelled()
            payload.rename(folder)
    return folder / "bin"


def _console_progress(message):
    print(message, flush=True)


def prepare_model(folder: Path, *, staging: Path | None = None, on_progress=None):
    """Publish pinned model files from a staging directory on the same drive."""
    from filelock import FileLock

    report = on_progress or _console_progress
    folder.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(folder.parent / ".model-setup.lock", timeout=0):
        if _installed_files(folder, MODEL_FILES):
            report("The local lyric model is ready.")
            return
        if folder.exists():
            raise RuntimeError(f"The local lyric model did not pass validation. Move '{folder.name}' out of its models folder and try again.")
        required_bytes = sum(size for size, _digest in MODEL_FILES.values())
        if shutil.disk_usage(folder.parent).free < required_bytes:
            required_mb = (required_bytes + 999_999) // 1_000_000
            raise RuntimeError(f"Free at least {required_mb:,} MB on the drive that holds Auto Content, then run setup again.")
        report("Downloading the local Whisper lyric model (~1.62 GB).")
        workspace = (tempfile.TemporaryDirectory(prefix=".model-setup-", dir=folder.parent)
                     if staging is None else nullcontext(staging))
        with workspace as scratch:
            payload = Path(scratch) / "model"
            payload.mkdir()
            for name, (size, checksum) in MODEL_FILES.items():
                report(f"Downloading {name}…")
                fetch_verified(
                    f"https://huggingface.co/{MODEL_REPO}/resolve/{MODEL_REVISION}/{name}",
                    payload / name, size, checksum,
                    show_progress=on_progress is None and name == "model.bin",
                    on_progress=on_progress if name == "model.bin" else None,
                )
            payload.rename(folder)
    report("The local lyric model is ready.")


def _editor_paths(root, data_dir, model_dir, installed):
    data = data_dir or (root.parent / "Data" if installed else root / "data")
    model = model_dir or ((data if installed else root) / "models" / "whisper")
    return data.resolve(), model.resolve()


def launch(root: Path, bin_dir: Path, *, headless=False, installed=False,
           data_dir=None, model_dir=None, port=None, project=None) -> int:
    executable = Path(sys.executable)
    if not headless:
        executable = executable.with_name("pythonw.exe")
    data, model = _editor_paths(root, data_dir, model_dir, installed)
    command = [
        str(executable), "-B", "-m", "auto_content.launcher",
        "--data-dir", str(data), "--model-dir", str(model),
    ]
    environment = _tool_env(bin_dir)
    if port is not None:
        command.extend(("--port", str(port)))
    if project is not None:
        command.extend(("--project", str(project.absolute())))
    if headless:
        command.append("--headless")
    if installed:
        environment["AUTO_CONTENT_INSTALLED"] = "1"
    if headless or installed:
        return subprocess.call(command, cwd=root, env=environment)
    subprocess.Popen(command, cwd=root, env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return 0


def _require_vc_runtime():
    try:
        for name in ("msvcp140.dll", "msvcp140_1.dll", "vcruntime140.dll", "vcruntime140_1.dll", "vcomp140.dll"):
            ctypes.WinDLL(name, winmode=0x00000800)
    except OSError as error:
        raise RuntimeError(
            f"Install the x64 Microsoft Visual C++ Redistributable {SYSTEM_VC_RUNTIME} or newer and retry.\n"
            f"{SYSTEM_VC_URL}"
        ) from error


def _setup_error(message, *, installed, headless):
    if installed and not headless and os.name == "nt":
        ctypes.windll.user32.MessageBoxW(None, message, "Auto Content setup", 0x10010)
    else:
        print(message, file=sys.stderr)


def _stale_project_handler(command, executable):
    # Repair the conventional Open With command when an older local copy was moved.
    match = re.fullmatch(r'"([^"]+)"\s+"%1"', command)
    if not match:
        return False
    previous = Path(match[1])
    if (not previous.is_absolute() or len(previous.drive) != 2
            or previous.name.casefold() != executable.name.casefold()
            or ctypes.windll.kernel32.GetDriveTypeW(previous.anchor) != 3):  # DRIVE_FIXED
        return False
    try:
        previous.stat()
    except FileNotFoundError:
        return True
    return False


def _register_project_association(executable):
    import winreg

    classes = "Software\\Classes\\"
    extension = ".acproject"
    progid = "AutoContent.Project"
    application = rf"Applications\{executable.name}\shell\open\command"
    command = f'"{executable}" "%1"'
    changed = False

    def get_value(hive, key, name=""):
        try:
            with winreg.OpenKey(hive, key) as registration:
                return winreg.QueryValueEx(registration, name)
        except FileNotFoundError:
            return None

    def set_value(key, name, value):
        nonlocal changed
        key = classes + key
        if get_value(winreg.HKEY_CURRENT_USER, key, name) != (value, winreg.REG_SZ):
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key) as registration:
                winreg.SetValueEx(registration, name, 0, winreg.REG_SZ, value)
                changed = True

    try:
        if not executable.is_file():
            return
        default = get_value(winreg.HKEY_CLASSES_ROOT, extension)
        set_value(progid, "", "Auto Content Project")
        set_value(progid + r"\DefaultIcon", "", f'"{executable}",0')
        set_value(progid + r"\shell\open\command", "", command)
        set_value(extension + r"\OpenWithProgids", progid, "")
        legacy = get_value(winreg.HKEY_CLASSES_ROOT, application)
        if legacy is None or (legacy[1] == winreg.REG_SZ and _stale_project_handler(legacy[0], executable)):
            set_value(application, "", command)
        # Explorer manages UserChoice. Supply a fallback only for an unclaimed extension.
        if default in (None, ("", winreg.REG_SZ)):
            set_value(extension, "", progid)
    except OSError:
        pass  # Association registration is optional when Windows blocks registry access.
    if changed:
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # SHCNE_ASSOCCHANGED


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run Auto Content Portable.")
    parser.add_argument("action", choices=("open", "setup-lyrics"))
    parser.add_argument("--headless", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--installed", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--data-dir", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--model-dir", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--project", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.project is not None:
        if args.action != "open":
            parser.error("Use a project path only when opening the editor.")
        if args.headless and args.data_dir is None:
            parser.error("A headless project open requires an explicit --data-dir.")
    root = Path(__file__).resolve().parents[1]
    if os.name != "nt" or not (root / ".runtime" / "pythonw.exe").is_file():
        _setup_error("Open the extracted Windows portable folder.",
                     installed=args.installed, headless=args.headless)
        return 1

    try:
        from filelock import Timeout
    except ImportError as error:
        _setup_error(f"Portable setup could not finish. {error}", installed=args.installed, headless=args.headless)
        return 1

    try:
        _require_vc_runtime()
        if args.action == "setup-lyrics":
            _, model = _editor_paths(root, args.data_dir, args.model_dir, args.installed)
            prepare_model(model)
            return 0
        if not args.headless:
            from .launcher import _desktop_webview

            _desktop_webview(portable=True)
        media = root / "media-tools" / MEDIA_FOLDER
        if args.installed and not args.headless and (
            not media.is_dir() or not (root / native_wheel_site(
                json.loads((root / NATIVE_WHEEL_MANIFEST).read_text(encoding="utf-8"))
            )).is_dir()
        ):
            def provision(on_progress, check_cancelled):
                prepare_native_wheels(root, on_progress=on_progress, check_cancelled=check_cancelled)
                check_cancelled()
                return prepare_media(media, on_progress=on_progress, check_cancelled=check_cancelled)

            bin_dir = run_setup_window(provision)
        else:
            prepare_native_wheels(root)
            bin_dir = prepare_media(media)
        if (args.installed and not args.headless and args.data_dir is None
                and args.model_dir is None and args.port is None):
            _register_project_association(root.parent / "Auto Content.exe")
        return launch(root, bin_dir, headless=args.headless, installed=args.installed,
                      data_dir=args.data_dir, model_dir=args.model_dir, port=args.port, project=args.project)
    except SetupCancelled:
        return 0
    except Timeout:
        _setup_error("Portable setup is already running. Wait for the other setup window to finish.",
                     installed=args.installed, headless=args.headless)
    except Exception as error:
        _setup_error(f"Portable setup could not finish. {error}", installed=args.installed, headless=args.headless)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
