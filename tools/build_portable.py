"""Build a Windows x64 ZIP from committed source and versioned upstream artifacts."""

import argparse
import csv
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from email import message_from_bytes
from pathlib import Path, PurePosixPath, PureWindowsPath


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from auto_content.portable import (
    FFMPEG_VERSION, MEDIA_FOLDER, MODEL_REPO, MODEL_REVISION, NATIVE_WHEEL_MANIFEST,
    NATIVE_WHEEL_PACKAGES, PYAV_VERSION, SYSTEM_VC_RUNTIME, SYSTEM_VC_URL,
    check_native_wheels, fetch_verified, install_native_wheel, native_wheel_site,
)
from tools import build_ctranslate2, build_libsndfile
from tools.build_portable_launcher import build as build_portable_launcher


PYTHON_VERSION = "3.13.17"
PYTHON_ZIP = f"python-{PYTHON_VERSION}-embed-amd64.zip"
PYTHON_URL = f"https://www.python.org/ftp/python/{PYTHON_VERSION}/{PYTHON_ZIP}"
PYTHON_DIGEST = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"
PYTHON_RELEASE = "https://www.python.org/downloads/release/python-31317/"
DEPENDENCY_LOCK = "tools/portable-dependencies.json"
WHEELS_WITH_TESTS = frozenset({"certifi", "colorama", "fsspec", "joblib", "numba", "pooch", "scipy"})
APP_FOLDER = "App"
APP_ICON = "auto_content/web/app-icon.ico"
APP_LICENSE = "LICENSE"
LAUNCHER_FILENAME = "Auto Content.exe"
PORTABLE_GUIDE = "tools/portable/Start Here.txt"
PROXY_LICENSE = (
    "https://raw.githubusercontent.com/jtushman/proxy_tools/db43f1e35d4f90a65c5a4d56d9e9af88212ec6e6/LICENSE.txt",
    1436, "a428fb8a2e762af3eb0a6edbbb88e9b42ccfee80fd9b423958bcacf9b9abbfe4",
)
PACKAGE_LICENSES = {
    "flatbuffers": (
        "25.12.19", "Apache-2.0",
        "https://raw.githubusercontent.com/google/flatbuffers/v25.12.19/LICENSE",
        11358, "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
    ),
    "tokenizers": (
        "0.23.3", "Apache-2.0",
        "https://raw.githubusercontent.com/huggingface/tokenizers/v0.23.3/LICENSE",
        11357, "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4",
    ),
}
OPENSSL_LICENSE = (
    "https://raw.githubusercontent.com/openssl/openssl/openssl-3.5.9/LICENSE.txt",
    10175, "7d5450cb2d142651b8afa315b5f238efc805dad827d91ba367d8516bc9d49e7a",
)
SOXR_VERSION = "1.2.0"
SOXR_LIBSOXR_VERSION = "0.1.3-28-g88eeb1a"
SOXR_SOURCE_PATH = PurePosixPath("Third Party Sources") / f"soxr-{SOXR_VERSION}.tar.gz"
# PyPI records the Windows wheel and this source release against the same upstream build.
SOXR_SOURCE = (
    "https://files.pythonhosted.org/packages/e4/a7/cd99c520343c2e080704912d1cf3c94afcbc4ff1e7c6f3360b9a0d272641/soxr-1.2.0.tar.gz",
    175870, "e48aa895fe907029c83b0c3b3e711514d99fc70caf5cb30e85f932b797fefeef",
)
NATIVE_NOTICE_ARCHIVES = (
    (
        "microsoft.web.webview2.1.0.3856.49.nupkg", 9025251,
        "bc0f76eb911b569838dc4aa8f8d325269b966bedb592863d26211aef3a099f1a",
        "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.3856.49/",
        {
            "webview/lib/Microsoft.Web.WebView2.Core.dll": "lib/net462/Microsoft.Web.WebView2.Core.dll",
            "webview/lib/Microsoft.Web.WebView2.WinForms.dll": "lib/net462/Microsoft.Web.WebView2.WinForms.dll",
            **{
                f"webview/lib/runtimes/win-{arch}/native/WebView2Loader.dll":
                f"runtimes/win-{arch}/native/WebView2Loader.dll"
                for arch in ("arm64", "x64", "x86")
            },
        },
        {"WebView2-SDK-LICENSE.txt": "LICENSE.txt", "WebView2-SDK-NOTICE.txt": "NOTICE.txt"},
    ),
)


def _write_member(source, root: Path, relative: PurePosixPath):
    if relative.is_absolute() or not relative.parts or any(
        part in {".", ".."} or ":" in part or "\\" in part for part in relative.parts
    ):
        raise ValueError(f"Invalid distribution archive member: {relative}.")
    destination = root.joinpath(*relative.parts)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("xb") as target:
        shutil.copyfileobj(source, target)


def _is_microsoft_crt(path: str) -> bool:
    return re.fullmatch(
        r"(?:vcruntime|msvcp|msvcr|vcomp|concrt|ucrtbase|api-ms-win-crt-).*\.dll",
        PurePosixPath(path).name, re.IGNORECASE,
    ) is not None


def _copy_source(revision: str, app: Path):
    content = subprocess.check_output(
        ["git", "archive", "--format=zip", revision, "--", "auto_content", APP_LICENSE,
         PORTABLE_GUIDE, DEPENDENCY_LOCK],
        cwd=ROOT,
    )
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        lock = json.loads(archive.read(DEPENDENCY_LOCK))
        for member in archive.infolist():
            if member.is_dir() or member.filename == DEPENDENCY_LOCK:
                continue
            path = PurePosixPath(member.filename)
            if member.filename == PORTABLE_GUIDE:
                path = PurePosixPath(path.name)
            with archive.open(member) as source:
                _write_member(source, app, path)
    return lock


def _download_dependency(item: dict, folder: Path) -> Path:
    filename = item["filename"]
    if Path(filename).name != filename or not item["url"].startswith("https://files.pythonhosted.org/"):
        raise ValueError(f"Invalid locked artifact for {item['name']}.")
    destination = folder / filename
    fetch_verified(item["url"], destination, item["size"], item["sha256"])
    return destination


def _wheel_without_tests(archive: zipfile.ZipFile, package: str):
    if package not in WHEELS_WITH_TESTS:
        return set(), None, b""
    omitted = set()
    records = []
    for member in archive.infolist():
        if member.is_dir():
            continue
        path = PurePosixPath(member.filename)
        if len(path.parts) == 2 and path.parts[0].endswith(".dist-info") and path.name == "RECORD":
            records.append(member)
        if path.parts[0] == package and {"test", "tests"}.intersection(path.parts[1:-1]):
            if not path.name.lower().startswith((
                "license", "licence", "copying", "notice", "copyright", "authors", "third_party", "third-party",
            )):
                omitted.add(member.filename)
    if not omitted:
        return omitted, None, b""
    if len(records) != 1:
        raise ValueError(f"Expected one wheel RECORD for {package}.")
    record = records[0]
    rows = list(csv.reader(io.StringIO(archive.read(record).decode("utf-8"))))
    if any(len(row) != 3 for row in rows):
        raise ValueError(f"Invalid wheel RECORD for {package}.")
    if not omitted.issubset(row[0] for row in rows):
        raise ValueError(f"Wheel RECORD for {package} is missing test files.")
    updated = io.StringIO()
    csv.writer(updated, lineterminator="\n").writerows(row for row in rows if row[0] not in omitted)
    return omitted, record.filename, updated.getvalue().encode("utf-8")


def _install_wheel(path: Path, runtime: Path, site: Path):
    with zipfile.ZipFile(path) as archive:
        omitted, record, updated = _wheel_without_tests(archive, path.name.partition("-")[0])
        for member in archive.infolist():
            if member.is_dir() or member.filename in omitted:
                continue
            relative = PurePosixPath(member.filename)
            if member.filename == record:
                _write_member(io.BytesIO(updated), site, relative)
                continue
            if path.name == build_libsndfile.SOUNDFILE_WHEEL and relative == build_libsndfile.DLL:
                continue
            destination = site
            if relative.parts[0].endswith(".data"):
                kind = relative.parts[1]
                if kind == "scripts":
                    continue
                if kind in {"headers", "data"}:
                    destination = runtime / "include" if kind == "headers" else runtime
                elif kind not in {"purelib", "platlib"}:
                    raise ValueError(f"Unknown wheel data category in {path.name}: {kind}.")
                relative = PurePosixPath(*relative.parts[2:])
            with archive.open(member) as source:
                _write_member(source, destination, relative)


def _install_proxy_tools(path: Path, site: Path, folder: Path):
    # Proxy Tools is published only as source. Its runtime consists of a single module.
    base = "proxy_tools-0.1.0"
    metadata = PurePosixPath(f"{base}.dist-info")
    with tarfile.open(path, "r:gz") as archive:
        for name, target in {
            "proxy_tools/__init__.py": PurePosixPath("proxy_tools/__init__.py"),
            "PKG-INFO": metadata / "METADATA",
        }.items():
            member = archive.getmember(f"{base}/{name}")
            if not member.isfile():
                raise ValueError(f"Invalid Proxy Tools artifact member: {name}.")
            with archive.extractfile(member) as source:
                _write_member(source, site, target)
    license_path = folder / "proxy_tools-LICENSE.txt"
    fetch_verified(PROXY_LICENSE[0], license_path, *PROXY_LICENSE[1:])
    with license_path.open("rb") as source:
        _write_member(source, site, metadata / "licenses" / "LICENSE.txt")


def _install_native_notices(destination: Path, site: Path, folder: Path):
    for filename, size, digest, base_url, binary_members, text_members in NATIVE_NOTICE_ARCHIVES:
        path = folder / filename
        fetch_verified(base_url + filename, path, size, digest)
        with zipfile.ZipFile(path) as archive:
            # Match the upstream notices to the actual binaries copied from each wheel.
            for installed, upstream in binary_members.items():
                with (site / installed).open("rb") as left, archive.open(upstream) as right:
                    if hashlib.file_digest(left, "sha256").digest() != hashlib.file_digest(right, "sha256").digest():
                        raise RuntimeError(f"Bundled {installed} does not match the verified notice archive.")
            for notice_name, upstream in text_members.items():
                with archive.open(upstream) as source:
                    _write_member(source, destination, PurePosixPath(notice_name))


def _install_soxr_source(root: Path, site: Path, folder: Path):
    path = folder / SOXR_SOURCE_PATH.name
    url, size, digest = SOXR_SOURCE
    fetch_verified(url, path, size, digest)
    source_root = f"soxr-{SOXR_VERSION}"
    version_source = "src/csoxr_ver_vcs.cpp"
    with tarfile.open(path, "r:gz") as archive:
        for required in (
            "COPYING.LGPL", "pyproject.toml", "CMakeLists.txt", "src/soxr_ext.cpp", version_source,
            "libsoxr/CMakeLists.txt", "libsoxr/LICENCE", "libsoxr/src/pffft.c",
        ):
            try:
                member = archive.getmember(f"{source_root}/{required}")
            except KeyError as error:
                raise RuntimeError(f"SoXR source archive is missing {required}.") from error
            if not member.isfile():
                raise RuntimeError(f"Invalid SoXR source archive member: {required}.")
        with archive.extractfile(f"{source_root}/{version_source}") as source:
            declared_version = source.read()
    version = SOXR_LIBSOXR_VERSION.encode("ascii")
    extension = (site / "soxr" / "soxr_ext.pyd").read_bytes()
    if b'return "' + version + b'";' not in declared_version or version + b"\0" not in extension:
        raise RuntimeError("SoXR source revision does not match the verified upstream extension.")
    with path.open("rb") as source:
        _write_member(source, root, SOXR_SOURCE_PATH)


def _package_metadata(site: Path, location: PurePosixPath) -> dict:
    metadata = {}
    for distribution in site.glob("*.dist-info"):
        info = message_from_bytes((distribution / "METADATA").read_bytes())
        metadata[re.sub(r"[-_.]+", "-", info["Name"]).lower()] = (info, location / distribution.name)
    return metadata


def _write_notices(
    root: Path, revision: str, lock: list, site: Path, folder: Path,
    native_site: Path, native_location: PurePosixPath,
):
    notice_dir = root / "Third Party Licenses"
    notice_dir.mkdir()
    url, size, digest = OPENSSL_LICENSE
    fetch_verified(url, notice_dir / "OpenSSL-3.5.9-LICENSE.txt", size, digest)
    _install_native_notices(notice_dir, site, folder)
    lines = [
        "Auto Content Portable", f"Source revision {revision}", "",
        f"Python {PYTHON_VERSION} Windows x64 embedded distribution", PYTHON_RELEASE,
        "See .runtime/LICENSE.txt.",
        "The embedded runtime includes OpenSSL 3.5.9 (Apache-2.0).",
        "See Third Party Licenses/OpenSSL-3.5.9-LICENSE.txt.",
        "https://github.com/openssl/openssl/tree/openssl-3.5.9", "",
        "Bundled Python packages", "",
    ]
    metadata = _package_metadata(site, PurePosixPath(".runtime/Lib/site-packages"))
    cpu_location = build_ctranslate2.SITE_LOCATION
    metadata.update(_package_metadata(root / cpu_location, cpu_location))
    download_metadata = _package_metadata(native_site, native_location)
    soxr_info, soxr_folder = download_metadata["soxr"]
    if soxr_info["Version"] != SOXR_VERSION:
        raise RuntimeError(f"Update the pinned SoXR source for version {soxr_info['Version']}.")
    _install_soxr_source(root, native_site, folder)
    download_lines = []
    for package in lock:
        key = re.sub(r"[-_.]+", "-", package["name"]).lower()
        downloaded = key in NATIVE_WHEEL_PACKAGES
        info, distribution = (download_metadata if downloaded else metadata)[key]
        if info["Version"] != package["version"]:
            raise RuntimeError(f"Dependency version mismatch for {package['name']}.")
        extra_license = None
        supplemental = PACKAGE_LICENSES.get(key)
        project_url = f"https://pypi.org/project/{info['Name']}/{info['Version']}/"
        description = "BSD-2-Clause (upstream license file)" if key == "proxy-tools" else (
            info.get("License-Expression") or ", ".join(
                value.rsplit(" :: ", 1)[-1] for value in info.get_all("Classifier", [])
                if value.startswith("License ::")
            ) or "See upstream package metadata"
        )
        if supplemental:
            version, description, url, size, digest = supplemental
            if version != info["Version"]:
                raise RuntimeError(f"Update the pinned license for {info['Name']} {info['Version']}.")
            extra_license = f"{key}-{version}-LICENSE.txt"
            fetch_verified(url, notice_dir / extra_license, size, digest)
        if key == "ctranslate2":
            description = "MIT (CPU-only build from pinned release source)"
            project_url = build_ctranslate2.SOURCE_URL
        entry = download_lines if downloaded else lines
        entry.extend([
            f"{info['Name']} {info['Version']} - {description}",
            f"  {project_url}",
            f"  {distribution.as_posix()}/",
        ])
        if extra_license:
            entry.append(f"  Third Party Licenses/{extra_license}")
        entry.append("")
    lines.extend([
        "Native libraries inside the bundled packages", "",
        f"CPU CTranslate2 uses oneDNN {build_ctranslate2.ONEDNN_VERSION} (Apache-2.0).",
        build_ctranslate2.ONEDNN_URL,
        f"See {(cpu_location / build_ctranslate2.METADATA / 'licenses').as_posix()}/",
        "for the CTranslate2, oneDNN, cpu_features, spdlog, fmt, pybind11, half-float",
        "and JSON for Modern C++ licenses and third-party notices.",
        "Microsoft Visual C++ supplies OpenMP through the separately installed system runtime.", "",
        "Microsoft WebView2 SDK 1.0.3856.49 assemblies and loader, bundled with pywebview.",
        "See Third Party Licenses/WebView2-SDK-LICENSE.txt and WebView2-SDK-NOTICE.txt.",
        "https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3856.49", "",
        f"SoundFile uses libsndfile {build_libsndfile.VERSION} (LGPL-2.1 or later), built as a replaceable DLL.",
        "See .runtime/Lib/site-packages/_soundfile_data/COPYING.",
        f"See {build_libsndfile.SOURCE_PATH.as_posix()} for the corresponding source.",
        f"See {build_libsndfile.INSTRUCTIONS_PATH.as_posix()} for build and replacement instructions.",
        "https://github.com/libsndfile/libsndfile/releases/tag/1.2.2", "",
        "Downloaded by the user during setup", "",
        *download_lines,
        f"Python soxr {SOXR_VERSION} and libsoxr {SOXR_LIBSOXR_VERSION} use LGPL-2.1 or later.",
        f"See {soxr_folder.as_posix()}/licenses/ for the licenses, including PFFFT.",
        f"See {SOXR_SOURCE_PATH.as_posix()} for the corresponding source and build files.",
        f"https://pypi.org/project/soxr/{SOXR_VERSION}/#files",
        "To rebuild with local changes, extract the source to a path without spaces and run",
        "'py -3.13 -m pip wheel --no-deps .' from its root using x64 Python and a C++17 build toolchain.",
        "With Auto Content closed,",
        f"replace {native_location.as_posix()}/soxr/soxr_ext.pyd with soxr/soxr_ext.pyd from that wheel.", "",
        f"Gyan FFmpeg {FFMPEG_VERSION} Essentials for Windows (GPLv3).",
        "Its upstream license and attribution are installed with the tools.",
        f"https://github.com/GyanD/codexffmpeg/releases/tag/{FFMPEG_VERSION}", "https://ffmpeg.org/legal.html", "",
        "PyAV and the FFmpeg libraries in its upstream PyPI wheel are downloaded on the user's PC.",
        f"https://pypi.org/project/av/{PYAV_VERSION}/", "https://github.com/PyAV-Org/pyav-ffmpeg", "",
        "Whisper Large V3 Turbo (MIT), converted to CTranslate2 by Dropbox.",
        f"https://huggingface.co/{MODEL_REPO}/tree/{MODEL_REVISION}", "",
        f"Microsoft supplies the x64 Visual C++ Redistributable {SYSTEM_VC_RUNTIME} or newer as a separate prerequisite.",
        SYSTEM_VC_URL, "",
        "Microsoft supplies the separate Edge WebView2 Evergreen runtime.",
        "https://developer.microsoft.com/microsoft-edge/webview2/",
    ])
    (root / "Third Party Notices.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _runtime_search_path(native_location: PurePosixPath) -> str:
    cpu = PureWindowsPath(build_ctranslate2.SITE_LOCATION.relative_to(".runtime"))
    native = PureWindowsPath("..", native_location)
    # Updated deployments can still have older packages in Lib/site-packages.
    return (
        f"python313.zip\n.\n{cpu}\n{native}\nLib\\site-packages\n"
        f"..\\media-tools\\{MEDIA_FOLDER}\\python\n..\nimport site\n"
    )


def _check_portable_archive(archive: zipfile.ZipFile, root: PurePosixPath, native_wheels: list):
    if archive.testzip():
        raise RuntimeError("The portable archive failed its integrity check.")
    launcher = root / LAUNCHER_FILENAME
    app = root / APP_FOLDER
    required = {launcher} | {
        app / path for path in (
            ".runtime/python.exe", ".runtime/pythonw.exe", ".runtime/python313._pth", ".runtime/LICENSE.txt",
            NATIVE_WHEEL_MANIFEST, "auto_content/portable.py", "auto_content/web/index.html",
            APP_ICON, APP_LICENSE, PurePosixPath(PORTABLE_GUIDE).name, "Third Party Notices.txt",
            SOXR_SOURCE_PATH, build_libsndfile.SOURCE_PATH, build_libsndfile.INSTRUCTIONS_PATH,
        )
    }
    members = {PurePosixPath(entry.filename) for entry in archive.infolist() if not entry.is_dir()}
    missing = required - members
    if missing:
        paths = ", ".join(path.relative_to(root).as_posix() for path in sorted(missing))
        raise RuntimeError(f"The portable archive is missing required files: {paths}.")
    vendor_wheels = {item["filename"] for item in native_wheels}
    expected_cpu = {
        app / build_ctranslate2.SITE_LOCATION / name
        for name in build_ctranslate2.NATIVE_FILES
    }
    actual_cpu = set()
    for path in sorted(members):
        if path != launcher and not path.is_relative_to(app):
            raise RuntimeError(f"The portable archive contains an unexpected file outside {APP_FOLDER}: {path}.")
        if _is_microsoft_crt(path.as_posix()) or path.name in vendor_wheels:
            raise RuntimeError(f"The portable archive contains a direct-download dependency: {path}.")
        if build_ctranslate2.FORBIDDEN_RUNTIME.fullmatch(path.name):
            raise RuntimeError(f"The portable archive contains a non-CPU dependency: {path}.")
        if path.suffix.lower() in {".dll", ".pyd", ".exe"} and "ctranslate2" in path.as_posix().lower().split("/"):
            actual_cpu.add(path)
    if actual_cpu != expected_cpu:
        raise RuntimeError("The portable archive does not contain only the isolated CPU CTranslate2 runtime.")


def _build(revision: str, output: Path, cmake: Path):
    output.mkdir(parents=True, exist_ok=True)
    release_name = f"Auto-Content-{revision[:8]}-Windows-x64-Portable"
    release_folder = output / release_name
    if release_folder.exists():
        raise FileExistsError("This revision is already present in the delivery folder.")
    with tempfile.TemporaryDirectory(prefix=".auto-content-build-", dir=output) as temporary:
        workspace = Path(temporary)
        release = workspace / "release"
        release.mkdir()
        root = workspace / "Auto Content Portable"
        app = root / APP_FOLDER
        downloads = workspace / "downloads"
        downloads.mkdir()
        runtime = app / ".runtime"
        runtime.mkdir(parents=True)
        site = runtime / "Lib" / "site-packages"
        lock = [item for item in _copy_source(revision, app) if item["name"] != "av"]
        if [item for item in lock if item["name"] == "ctranslate2"] != [build_ctranslate2.PINNED_DEPENDENCY]:
            raise RuntimeError("The portable dependency lock must pin the CTranslate2 CPU source build.")
        wheel_lock = [item for item in lock if item["name"] != "ctranslate2"]
        native_wheels = [item for item in wheel_lock if item["name"] in NATIVE_WHEEL_PACKAGES]
        native_location = native_wheel_site(native_wheels)
        # The exact wheels are also checked at build time in staging outside the release tree.
        native_site = workspace / native_location
        (app / NATIVE_WHEEL_MANIFEST).write_text(json.dumps(native_wheels, indent=2) + "\n", encoding="ascii")

        print("Building the Windows launcher.", flush=True)
        build_portable_launcher(workspace, root / LAUNCHER_FILENAME, app / APP_ICON)

        print(f"Downloading the pinned Python {PYTHON_VERSION} embedded runtime.", flush=True)
        python_zip = downloads / PYTHON_ZIP
        # The archive length and digest both come from Python.org's release artifact.
        fetch_verified(PYTHON_URL, python_zip, 11441267, PYTHON_DIGEST)
        with zipfile.ZipFile(python_zip) as archive:
            for member in archive.infolist():
                if not member.is_dir() and not _is_microsoft_crt(member.filename):
                    with archive.open(member) as source:
                        _write_member(source, runtime, PurePosixPath(member.filename))
        (runtime / "python313._pth").write_text(_runtime_search_path(native_location), encoding="ascii")

        print(f"Downloading and verifying {len(wheel_lock)} locked dependency artifacts.", flush=True)
        with ThreadPoolExecutor(max_workers=8) as pool:
            artifacts = list(pool.map(lambda item: _download_dependency(item, downloads), wheel_lock))
        for wheel, artifact in zip(wheel_lock, artifacts, strict=True):
            if wheel["name"] in NATIVE_WHEEL_PACKAGES:
                install_native_wheel(artifact, wheel, native_site)
            elif artifact.suffix == ".whl":
                _install_wheel(artifact, runtime, site)
            elif artifact.name == "proxy_tools-0.1.0.tar.gz":
                _install_proxy_tools(artifact, site, downloads)
            else:
                raise ValueError(f"Unsupported dependency artifact: {artifact.name}.")
        cpu_wheel = build_ctranslate2.build(workspace, cmake)
        _install_wheel(cpu_wheel, runtime, app / build_ctranslate2.SITE_LOCATION)
        build_libsndfile.install(app, site, workspace, cmake)
        _write_notices(app, revision, lock, site, downloads, native_site, native_location)

        print("Verifying the bundled interpreter and native libraries.", flush=True)
        executable = runtime / "python.exe"
        check_native_wheels(native_site, executable, workspace)
        subprocess.run([
            str(executable), "-B", "-c",
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "import auto_content.launcher, ctranslate2, librosa, soundfile, sqlite3, webview; "
            "from pathlib import Path; "
            f"assert ctranslate2.__version__ == {build_ctranslate2.VERSION!r}; "
            f"assert Path(ctranslate2.__file__).parents[1].name == {build_ctranslate2.SITE_LOCATION.name!r}; "
            "assert ctranslate2.get_cuda_device_count() == 0; "
            "assert 'int8' in ctranslate2.get_supported_compute_types('cpu'); "
            f"assert soundfile.__libsndfile_version__ == '{build_libsndfile.VERSION}'; "
            "assert 'WAV' in soundfile.available_formats() and 'MP3' not in soundfile.available_formats()",
            str(native_site),
        ], cwd=workspace, check=True, timeout=90)
        candidate = release / f"{release_name}.zip"
        print("Creating and checking the portable archive.", flush=True)
        with zipfile.ZipFile(candidate, "x", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(workspace))
        with zipfile.ZipFile(candidate) as archive:
            _check_portable_archive(archive, PurePosixPath(root.name), native_wheels)
        with candidate.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        candidate.with_suffix(".zip.sha256").write_text(f"{digest}  {candidate.name}\n", encoding="ascii")
        release.rename(release_folder)
    print(release_folder / candidate.name)
    print(f"SHA-256 {digest}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, epilog=f"Native build requires {build_libsndfile.TOOLCHAIN}.")
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--revision", default="HEAD")
    parser.add_argument("--cmake", help=f"path to CMake {build_libsndfile.CMAKE_VERSION} (defaults to cmake on PATH)")
    args = parser.parse_args()
    if os.name != "nt" or platform.machine().lower() != "amd64":
        parser.error("Build with 64-bit Python on x64 Windows.")
    revision = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", args.revision + "^{commit}"],
        cwd=ROOT, text=True,
    ).strip()
    recipe = [
        "tools/build_portable.py", "tools/build_libsndfile.py", "tools/build_ctranslate2.py",
        "tools/build_portable_launcher.py", "tools/portable-launcher.cpp", "auto_content/portable.py",
    ]
    if subprocess.run(["git", "diff", "--quiet", revision, "--", *recipe], cwd=ROOT).returncode:
        parser.error("The selected revision must use the same build recipe and portable runtime as this checkout.")
    try:
        build_ctranslate2.require_build_python()
        cmake = build_libsndfile.find_cmake(args.cmake)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        parser.error(str(error))
    _build(revision, args.output_dir.resolve(), cmake)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
