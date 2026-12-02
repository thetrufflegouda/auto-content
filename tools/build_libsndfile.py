"""Build the portable SoundFile runtime DLL and retain its corresponding source."""

import base64
import csv
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path, PurePosixPath

from auto_content.portable import fetch_verified, file_matches


VERSION = "1.2.2"
REVISION = "72f6af15e8f85157bd622ed45b979025828b7001"
SOURCE = (
    f"https://codeload.github.com/libsndfile/libsndfile/zip/{REVISION}",
    950314, "4776a102ef6d1e4e9ee884691875f47bcbb6b17713c5ca71ef9f79ad8de264ed",
)
SOURCE_PATH = PurePosixPath("Third Party Sources") / f"libsndfile-{VERSION}.zip"
INSTRUCTIONS_PATH = SOURCE_PATH.with_name("Build libsndfile.txt")
SOURCE_FOLDER = f"libsndfile-{REVISION}"
SOUNDFILE_WHEEL = "soundfile-0.14.0-py2.py3-none-win_amd64.whl"
RECORD = PurePosixPath("soundfile-0.14.0.dist-info/RECORD")
DLL = PurePosixPath("_soundfile_data/libsndfile_x64.dll")
DLL_SIZE = 484864
DLL_DIGEST = "131dedf67383ecd42039f663923d06d5705e19262f25f9f099ee710ee03757a2"
CMAKE_VERSION = "3.31.12"
MSVC_VERSION = "14.38.33130"
WINDOWS_SDK_VERSION = "10.0.22621.0"
TOOLCHAIN = f"MSVC v143 toolset {MSVC_VERSION} and Windows SDK {WINDOWS_SDK_VERSION}"
CMAKE_FLAGS = (
    "-G", "Visual Studio 17 2022", "-A", "x64", "-T", f"v143,host=x64,version={MSVC_VERSION}",
    f"-DCMAKE_SYSTEM_VERSION={WINDOWS_SDK_VERSION}", "-DBUILD_SHARED_LIBS=ON", "-DENABLE_EXTERNAL_LIBS=OFF",
    "-DENABLE_MPEG=OFF", "-DBUILD_TESTING=OFF", "-DBUILD_PROGRAMS=OFF", "-DBUILD_EXAMPLES=OFF",
    "-DENABLE_CPACK=OFF", "-DENABLE_PACKAGE_CONFIG=OFF", "-DENABLE_STATIC_RUNTIME=OFF",
    "-DCMAKE_SHARED_LINKER_FLAGS=/Brepro",
)
BUILD_FLAGS = ("--config", "Release", "--target", "sndfile", "--parallel", "6")


def find_cmake(executable=None) -> Path:
    found = shutil.which(executable or "cmake")
    if not found:
        raise ValueError(f"Provide CMake {CMAKE_VERSION} with --cmake or on PATH.")
    path = Path(found).resolve()
    version = subprocess.check_output([str(path), "--version"], text=True, timeout=15).splitlines()
    if not version or version[0] != f"cmake version {CMAKE_VERSION}":
        raise ValueError(f"Building the bundled libsndfile DLL requires CMake {CMAKE_VERSION} and {TOOLCHAIN}.")
    return path


def _run_cmake(command, cwd: Path):
    result = subprocess.run(command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace", timeout=240)
    if result.returncode:
        raise RuntimeError(f"Could not build libsndfile. Use {TOOLCHAIN}.\n{result.stdout[-6000:]}")


def _install_dll(site: Path, built: Path):
    record = site / RECORD
    with record.open(encoding="utf-8", newline="") as source:
        rows = list(csv.reader(source))
    entries = [row for row in rows if row and row[0] == DLL.as_posix()]
    if len(entries) != 1 or len(entries[0]) != 3 or (site / DLL).exists():
        raise RuntimeError("SoundFile wheel does not have the expected replaceable libsndfile member.")
    checksum = base64.urlsafe_b64encode(bytes.fromhex(DLL_DIGEST)).decode("ascii").rstrip("=")
    entries[0][1:] = [f"sha256={checksum}", str(DLL_SIZE)]
    # The destination is staging owned by the ZIP build. Any failure aborts the entire build.
    shutil.copyfile(built, site / DLL)
    with record.open("w", encoding="utf-8", newline="") as target:
        csv.writer(target, lineterminator="\n").writerows(rows)


def _instructions():
    configure = subprocess.list2cmdline(["cmake", "-S", SOURCE_FOLDER, "-B", "build", *CMAKE_FLAGS])
    build = subprocess.list2cmdline(["cmake", "--build", "build", *BUILD_FLAGS])
    return "\n".join((
        f"Rebuilding the libsndfile {VERSION} shared library for Auto Content", "",
        f"This archive contains the corresponding source from commit {REVISION}.",
        f"Source URL {SOURCE[0]}", f"Source SHA-256 {SOURCE[2]}", "",
        f"Use x64 Windows, CMake {CMAKE_VERSION}, {TOOLCHAIN}, and Python 3.13.",
        f"Extract {SOURCE_PATH.name}. From the parent of {SOURCE_FOLDER}, run these commands in Command Prompt.",
        'Set SNDFILE_PYTHON to the full path of your Python executable before configuring.',
        configure + ' -DPYTHON_EXECUTABLE="%SNDFILE_PYTHON%"', build, "",
        f"The distributed DLL SHA-256 is {DLL_DIGEST}.",
        "To use a rebuilt, ABI-compatible DLL, close Auto Content and replace",
        f".runtime/Lib/site-packages/{DLL.as_posix()} with build/Release/sndfile.dll.",
        "See COPYING in the source archive for the license terms.", "",
    ))


def install(root: Path, site: Path, workspace: Path, cmake: Path):
    print(f"Building libsndfile {VERSION} from its verified source.", flush=True)
    sources = root / SOURCE_PATH
    sources.parent.mkdir(parents=True, exist_ok=True)
    fetch_verified(SOURCE[0], sources, *SOURCE[1:])
    with zipfile.ZipFile(sources) as archive:
        archive.extractall(workspace)
    source = workspace / SOURCE_FOLDER
    build = workspace / "libsndfile-build"
    _run_cmake([str(cmake), "-S", str(source), "-B", str(build), *CMAKE_FLAGS,
                f"-DPYTHON_EXECUTABLE={sys.executable}"], workspace)
    _run_cmake([str(cmake), "--build", str(build), *BUILD_FLAGS], workspace)
    built = build / "Release" / "sndfile.dll"
    if not file_matches(built, DLL_SIZE, DLL_DIGEST):
        raise RuntimeError(f"The libsndfile DLL did not match the pinned build. Use CMake {CMAKE_VERSION} and {TOOLCHAIN}.")
    _install_dll(site, built)
    (root / INSTRUCTIONS_PATH).write_text(_instructions(), encoding="utf-8")
