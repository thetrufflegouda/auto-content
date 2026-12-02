"""Build the Windows x64 CPU-only CTranslate2 wheel from pinned publisher inputs."""

import base64
import csv
import hashlib
import io
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import zipfile
from email import message_from_bytes
from ntpath import isreserved
from pathlib import Path, PurePosixPath

from auto_content.portable import fetch_verified
from tools.build_libsndfile import MSVC_VERSION, WINDOWS_SDK_VERSION, TOOLCHAIN


VERSION = "4.9.1"
ONEDNN_VERSION = "3.14.2"
SOURCE_REVISION = "88e735ac42a2a97c7c10daec4e7ce9db49edf562"
ONEDNN_REVISION = "4db284662a37cf46401655b5ee99391d9de52c00"
CPU_FEATURES_REVISION = "8a494eb1e158ec2050e5f699a504fbc9b896a43b"
SPDLOG_REVISION = "76fb40d95455f249bd70824ecfcae7a8f0930fa3"
SOURCE_DATE_EPOCH = "1795331699"
SOURCE_URL = f"https://github.com/OpenNMT/CTranslate2/tree/{SOURCE_REVISION}"
ONEDNN_URL = f"https://github.com/uxlfoundation/oneDNN/tree/{ONEDNN_REVISION}"
WHEEL = f"ctranslate2-{VERSION}-1cpu-cp313-cp313-win_amd64.whl"
SITE_LOCATION = PurePosixPath(".runtime") / f"ctranslate2-{VERSION}-cpu-onednn-{ONEDNN_VERSION}"
METADATA = PurePosixPath(f"ctranslate2-{VERSION}.dist-info")
NATIVE_FILES = ("ctranslate2/ctranslate2.dll", "ctranslate2/_ext.cp313-win_amd64.pyd")
PINNED_DEPENDENCY = {"name": "ctranslate2", "version": VERSION, "build": "cpu-source"}
MAPPED_PATH = r"Q:\AutoContentRuntime"

SOURCE_ARCHIVES = (
    (
        "OpenNMT/CTranslate2", f"CTranslate2-{SOURCE_REVISION}", SOURCE_REVISION, "ctranslate2", 4066666,
        "d43f2b460ee2cbe410e173b1287d9654650c513c56eac4875321771b50242a67",
    ),
    (
        "uxlfoundation/oneDNN", f"oneDNN-{ONEDNN_REVISION}", ONEDNN_REVISION, "onednn", 20461741,
        "ce4f2b2bfc47291f5a788e05a80a0056e78a9e37b230f5250139571221168079",
    ),
    (
        "google/cpu_features", f"cpu_features-{CPU_FEATURES_REVISION}", CPU_FEATURES_REVISION,
        "ctranslate2/third_party/cpu_features", 136506,
        "4ccded88992089effa9852740b192e404e7ba26541b185ad2a4a0e8aa95a109c",
    ),
    (
        "gabime/spdlog", f"spdlog-{SPDLOG_REVISION}", SPDLOG_REVISION, "ctranslate2/third_party/spdlog", 459107,
        "9a00dd50318b9467148adc5e822e55221c65d8d8794c6890ba034eed222dcf64",
    ),
)
BUILD_WHEELS = (
    (
        "https://files.pythonhosted.org/packages/29/45/c0adfbfb0b5895aa18cec400c535b4f7ff3e52536e0403602fc1a23f7de9/ninja-1.13.0-py3-none-win_amd64.whl",
        309975, "fb8ee8719f8af47fed145cced4a85f0755dd55d45b2bddaf7431fa89803c5f3e",
    ),
    (
        "https://files.pythonhosted.org/packages/13/2f/0f24b288e2ce56f51c920137620b4434a38fd80583dbbe24fc2a1656c388/pybind11-2.13.6-py3-none-any.whl",
        243282, "237c41e29157b962835d356b370ededd57594a26d5894a795960f0047cb5caf5",
    ),
    (
        "https://files.pythonhosted.org/packages/a3/dc/17031897dae0efacfea57dfd3a82fdd2a2aeb58e0ff71b77b87e44edc772/setuptools-80.9.0-py3-none-any.whl",
        1201486, "062d34222ad13e0cc312a4c02d73f059e86a4acbfbdea8f8f76b28c99f306922",
    ),
    (
        "https://files.pythonhosted.org/packages/0b/2c/87f3254fd8ffd29e4c02732eee68a83a1d3c346ae39bc6822dcbcb697f2b/wheel-0.45.1-py3-none-any.whl",
        72494, "708e7481cc80179af0e556bbf0cc00b8444c7321e2700b8d8580231d13017248",
    ),
)
NLOHMANN_LICENSE = (
    "https://raw.githubusercontent.com/nlohmann/json/v3.11.2/LICENSE.MIT",
    1076, "86b998c792894ccb911a1cb7994f7a9652894e7a094c0b5e45be2f553f45cf14",
)
LICENSE_SOURCES = {
    "LICENSE.ctranslate2": "ctranslate2/LICENSE",
    "LICENSE.oneDNN": "onednn/LICENSE",
    "LICENSE.oneDNN-third-party": "onednn/THIRD-PARTY-PROGRAMS",
    "LICENSE.cpu-features": "ctranslate2/third_party/cpu_features/LICENSE",
    "LICENSE.spdlog": "ctranslate2/third_party/spdlog/LICENSE",
    "LICENSE.fmt": "ctranslate2/third_party/spdlog/include/spdlog/fmt/bundled/fmt.license.rst",
    "LICENSE.pybind11": "build-tools/pybind11-2.13.6.dist-info/LICENSE",
}
LICENSE_NAMES = (*LICENSE_SOURCES, "LICENSE.half-float", "LICENSE.nlohmann-json")
ONEDNN_FLAGS = (
    "-DONEDNN_LIBRARY_TYPE=STATIC", "-DONEDNN_BUILD_GRAPH=OFF", "-DONEDNN_BUILD_TESTS=OFF",
    "-DONEDNN_BUILD_EXAMPLES=OFF", "-DONEDNN_ENABLE_WORKLOAD=INFERENCE",
    "-DONEDNN_ENABLE_PRIMITIVE=CONVOLUTION;REORDER", "-DONEDNN_ENABLE_JIT_PROFILING=OFF",
    "-DONEDNN_GPU_RUNTIME=NONE", "-DONEDNN_CPU_RUNTIME=OMP",
)
CTRANSLATE2_FLAGS = (
    "-DBUILD_CLI=OFF", "-DBUILD_TESTS=OFF", "-DBUILD_SHARED_LIBS=ON", "-DENABLE_CPU_DISPATCH=ON",
    "-DWITH_DNNL=ON", "-DWITH_MKL=OFF", "-DWITH_CUDA=OFF", "-DWITH_CUDNN=OFF", "-DWITH_HIP=OFF",
    "-DWITH_TENSOR_PARALLEL=OFF", "-DOPENMP_RUNTIME=COMP", "-DCMAKE_SHARED_LINKER_FLAGS=/Brepro",
)
PRIVATE_PATH = re.compile(rb"(?<![a-z])[a-z]:[\\/](?![\\/])[\\/:a-z 0-9.\-_,!]{6,240}")
PRIVATE_PATH_UTF16 = re.compile(rb"[a-z]\x00:\x00[\\/]\x00(?![\\/]\x00)(?:[\\/:a-z 0-9.\-_,!]\x00){6,240}")
FORBIDDEN_RUNTIME = re.compile(
    r"(?:cudnn|cublas|cudart|cufft|curand|nvrtc|nvjitlink|nvcuda|mkl|libiomp).*\.(?:dll|pyd)",
    re.IGNORECASE,
)


def require_build_python():
    if (
        platform.python_implementation() != "CPython" or sys.version_info[:2] != (3, 13)
        or sys.maxsize <= 2**32
    ):
        raise ValueError("Use a full 64-bit CPython 3.13 installation to build the CTranslate2 wheel.")


def _member_name(member: zipfile.ZipInfo) -> str:
    name = member.filename.rstrip("/")
    if any(not part or part in {".", ".."} or isreserved(part) for part in name.split("/")):
        raise ValueError(f"Invalid CTranslate2 build archive member {name!r}.")
    if "\\" in name or stat.S_ISLNK(member.external_attr >> 16):
        raise ValueError(f"Unsupported CTranslate2 build archive member {name!r}.")
    return name


def _extract(path: Path, destination: Path, prefix=""):
    with zipfile.ZipFile(path) as archive:
        for member in archive.infolist():
            name = _member_name(member)
            if prefix and name != prefix and not name.startswith(f"{prefix}/"):
                raise ValueError(f"CTranslate2 build source is outside its pinned source root: {name!r}.")
            if member.is_dir():
                continue
            relative = name[len(prefix) + 1:] if prefix else name
            target = destination.joinpath(*PurePosixPath(relative).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output)


def _prepare_sources(workspace: Path):
    inputs = workspace / "inputs"
    inputs.mkdir()
    for repository, prefix, revision, destination, size, digest in SOURCE_ARCHIVES:
        path = inputs / f"{prefix}.zip"
        fetch_verified(f"https://codeload.github.com/{repository}/zip/{revision}", path, size, digest)
        _extract(path, workspace / destination, prefix)
    for url, size, digest in BUILD_WHEELS:
        path = inputs / url.rsplit("/", 1)[-1]
        fetch_verified(url, path, size, digest)
        _extract(path, workspace / "build-tools")


def _msvc_environment(workspace: Path) -> tuple[dict, Path]:
    installer = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if not installer.is_file():
        raise ValueError(f"Install Visual Studio 2022 Build Tools with {TOOLCHAIN}.")
    location = subprocess.check_output(
        [str(installer), "-latest", "-products", "*", "-version", "[17.0,18.0)", "-requires",
         "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"],
        text=True, timeout=15,
    ).strip()
    if not location:
        raise ValueError(f"Install Visual Studio 2022 Build Tools with {TOOLCHAIN}.")
    vs = Path(location)
    toolchain = vs / "VC" / "Tools" / "MSVC" / MSVC_VERSION
    compiler = toolchain / "bin" / "Hostx64" / "x64"
    devcmd = vs / "Common7" / "Tools" / "VsDevCmd.bat"
    if not devcmd.is_file() or not (compiler / "dumpbin.exe").is_file():
        raise ValueError(f"Visual Studio must provide {TOOLCHAIN}.")
    script = workspace / "msvc-env.cmd"
    script.write_text(
        f'@echo off\ncall "{devcmd}" -no_logo -arch=x64 -host_arch=x64 '
        f'-vcvars_ver={MSVC_VERSION} -winsdk={WINDOWS_SDK_VERSION} >nul 2>&1\n'
        "if errorlevel 1 exit /b 1\nset\n",
        encoding="mbcs",
    )
    names = {"PATH", "INCLUDE", "LIB", "LIBPATH", "VCTOOLSINSTALLDIR", "WINDOWSSDKVERSION"}
    overridden = names | {
        "CC", "CXX", "CL", "_CL_", "LINK", "_LINK_", "PYTHONPATH", "PYTHONHOME", "VCPKG_ROOT",
        "CMAKE_TOOLCHAIN_FILE", "DISTUTILS_USE_SDK", "MSSDK",
    }
    base = {key: value for key, value in os.environ.items() if key.upper() not in overridden}
    base["PATH"] = os.environ.get("PATH", "")
    dev_env = subprocess.run(
        [os.environ["ComSpec"], "/d", "/s", "/c", script.name], cwd=workspace, env=base,
        capture_output=True, text=True, encoding="mbcs", errors="replace", timeout=30,
    )
    values = {}
    for line in dev_env.stdout.splitlines():
        key, separator, value = line.partition("=")
        if separator and key.upper() in names:
            values[key.upper()] = value
    if (
        dev_env.returncode or values.keys() != names
        or Path(values["VCTOOLSINSTALLDIR"]) != toolchain
        or values["WINDOWSSDKVERSION"].rstrip("\\/") != WINDOWS_SDK_VERSION
        or Path(shutil.which("cl.exe", path=values["PATH"]) or "") != compiler / "cl.exe"
    ):
        raise ValueError(f"The Windows CPU wheel build requires {TOOLCHAIN}.")
    return {
        **base, **values, "SOURCE_DATE_EPOCH": SOURCE_DATE_EPOCH,
        "DISTUTILS_USE_SDK": "1", "MSSdk": "1", "VSLANG": "1033",
    }, compiler / "dumpbin.exe"


def _run(command, cwd: Path, env: dict, description: str, *, timeout=1800) -> str:
    result = subprocess.run(
        command, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )
    if result.returncode:
        raise RuntimeError(f"Could not {description}.\n{result.stdout[-6000:]}")
    return result.stdout


def _build_cmake(workspace: Path, cmake: Path, name: str, flags: tuple, env: dict):
    path_map = f'/experimental:deterministic /pathmap:"{workspace}"={MAPPED_PATH}'
    ninja = workspace / "build-tools/ninja-1.13.0.data/scripts/ninja.exe"
    build = workspace / f"{name}-build"
    _run([
        str(cmake), "-S", str(workspace / name), "-B", str(build), "-G", "Ninja",
        f"-DCMAKE_MAKE_PROGRAM={ninja}", "-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_OBJECT_PATH_MAX=200",
        f"-DCMAKE_C_FLAGS={path_map}", f"-DCMAKE_CXX_FLAGS={path_map}",
        f"-DCMAKE_INSTALL_PREFIX={workspace / f'{name}-stage'}", *flags,
    ], workspace, env, f"configure {name}")
    _run(
        [str(cmake), "--build", str(build), "--target", "install", "--parallel", "8"],
        workspace, env, f"build {name}",
    )


def _stage_licenses(workspace: Path, python_source: Path) -> dict[str, bytes]:
    licenses = {name: (workspace / relative).read_bytes() for name, relative in LICENSE_SOURCES.items()}
    header = (workspace / "ctranslate2/include/half_float/half.hpp").read_bytes()
    license_text, version, _ = header.partition(b"// Version 2.2.0")
    if not version or b"THE SOFTWARE IS PROVIDED" not in license_text:
        raise RuntimeError("The pinned half-float license did not match the source header.")
    licenses["LICENSE.half-float"] = license_text
    nlohmann = workspace / "inputs/nlohmann-LICENSE"
    fetch_verified(NLOHMANN_LICENSE[0], nlohmann, *NLOHMANN_LICENSE[1:])
    licenses["LICENSE.nlohmann-json"] = nlohmann.read_bytes()
    for name, text in licenses.items():
        with (python_source / name).open("xb") as target:
            target.write(text)
    return licenses


def _verify_binary(path: Path, dumpbin: Path, env: dict):
    data = path.read_bytes()
    if len(data) < 64 or data[:2] != b"MZ":
        raise RuntimeError(f"Expected an x64 Windows binary for {path.name}.")
    header = int.from_bytes(data[60:64], "little")
    if data[header:header + 6] != b"PE\0\0\x64\x86":
        raise RuntimeError(f"Expected an x64 Windows binary for {path.name}.")
    contents = data.lower()
    for pattern, encoding in ((PRIVATE_PATH, "ascii"), (PRIVATE_PATH_UTF16, "utf-16le")):
        prefix = MAPPED_PATH.lower().encode(encoding)
        if any(not match.group().startswith(prefix) for match in pattern.finditer(contents)):
            raise RuntimeError(f"The CTranslate2 build embeds an unmapped absolute path in {path.name}.")

    headers = _run([str(dumpbin), "/HEADERS", str(path)], path.parent, env, "audit PE headers", timeout=30)
    if re.search(r"\b(?:RSDS|NB10|CodeView)\b|^\s+[0-9a-fA-F]{8}\s+cv\s", headers, re.MULTILINE):
        raise RuntimeError(f"The CTranslate2 build embeds a CodeView record in {path.name}.")
    imports = _run([str(dumpbin), "/DEPENDENTS", str(path)], path.parent, env, "audit PE imports", timeout=30)
    names = set(re.findall(r"^[ \t]{4}([\w.-]+\.dll)[ \t]*$", imports.casefold(), re.MULTILINE))
    linked = {"kernel32.dll", "msvcp140.dll", "vcruntime140.dll"}
    expected = ({"ctranslate2.dll", "python313.dll"} if path.suffix == ".pyd" else {"vcomp140.dll"})
    allowed = linked | expected | {"vcruntime140_1.dll"}
    if not expected <= names or names - allowed - {name for name in names if name.startswith("api-ms-win-crt-")}:
        raise RuntimeError(f"Unexpected PE imports in the CPU-only {path.name}: {', '.join(sorted(names))}.")


def _verify_wheel(wheel: Path, workspace: Path, licenses: dict, dumpbin: Path, env: dict):
    with zipfile.ZipFile(wheel) as archive:
        names = [_member_name(member) for member in archive.infolist()]
        if len(set(name.casefold() for name in names)) != len(names) or archive.testzip():
            raise RuntimeError("The CTranslate2 wheel is corrupt or contains duplicate files.")
        native = {name for name in names if Path(name).suffix.lower() in {".dll", ".pyd", ".exe"}}
        if native != set(NATIVE_FILES):
            raise RuntimeError("The CTranslate2 wheel has unexpected native payloads.")
        metadata = message_from_bytes(archive.read(str(METADATA / "METADATA")))
        wheel_info = message_from_bytes(archive.read(str(METADATA / "WHEEL")))
        if metadata["Name"] != "ctranslate2" or metadata["Version"] != VERSION:
            raise RuntimeError("The CTranslate2 wheel does not match the pinned version.")
        if wheel_info.get_all("Tag") != ["cp313-cp313-win_amd64"]:
            raise RuntimeError("The CTranslate2 wheel must target CPython 3.13 on Windows x64.")
        license_root = METADATA / "licenses"
        expected_licenses = {(license_root / name).as_posix() for name in LICENSE_NAMES}
        actual_licenses = {name for name in names if PurePosixPath(name).is_relative_to(license_root)}
        if actual_licenses != expected_licenses:
            raise RuntimeError("The CTranslate2 wheel does not contain the expected set of license notices.")
        for name, original in licenses.items():
            if archive.read(str(license_root / name)) != original:
                raise RuntimeError(f"The CTranslate2 wheel license does not match its source: {name}.")
        record = str(METADATA / "RECORD")
        rows = list(csv.reader(io.StringIO(archive.read(record).decode("utf-8"))))
        if any(len(row) != 3 for row in rows) or sorted(row[0] for row in rows) != sorted(names):
            raise RuntimeError("The CTranslate2 wheel RECORD does not match its files.")
        for name, checksum, length in rows:
            if name == record and not checksum and not length:
                continue
            content = archive.read(name)
            digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode("ascii").rstrip("=")
            if checksum != f"sha256={digest}" or length != str(len(content)):
                raise RuntimeError(f"The CTranslate2 wheel RECORD has an invalid hash or size for {name}.")
        for name in NATIVE_FILES:
            path = workspace / PurePosixPath(name).name
            with path.open("xb") as output:
                output.write(archive.read(name))
            _verify_binary(path, dumpbin, env)


def build(workspace: Path, cmake: Path) -> Path:
    require_build_python()
    workspace = workspace.resolve() / "ct2"
    workspace.mkdir()
    env, dumpbin = _msvc_environment(workspace)
    print(f"Building CTranslate2 {VERSION} for CPU int8 with oneDNN {ONEDNN_VERSION}.", flush=True)
    _prepare_sources(workspace)
    _build_cmake(workspace, cmake, "onednn", ONEDNN_FLAGS, env)
    onednn = workspace / "onednn-stage"
    _build_cmake(workspace, cmake, "ctranslate2", (
        *CTRANSLATE2_FLAGS,
        f"-DDNNL_INCLUDE_DIR={onednn / 'include'}",
        f"-DDNNL_LIBRARY={onednn / 'lib/dnnl.lib'}",
    ), env)
    stage = workspace / "ctranslate2-stage"
    source = workspace / "ctranslate2"
    python_source = source / "python"
    licenses = _stage_licenses(workspace, python_source)
    shutil.copyfile(source / "README.md", python_source / "README.md")
    shutil.copyfile(stage / "bin/ctranslate2.dll", python_source / NATIVE_FILES[0])
    wheel_folder = workspace / "wheel"
    _run(
        [sys.executable, "-B", "-S", "setup.py", "bdist_wheel", "--build-number", "1cpu",
         "--dist-dir", str(wheel_folder)], python_source, {
            **env, "PYTHONPATH": str(workspace / "build-tools"), "CTRANSLATE2_ROOT": str(stage),
            "CMAKE_BUILD_PARALLEL_LEVEL": "5",
            "_CL_": f'/experimental:deterministic /pathmap:"{workspace}"={MAPPED_PATH}',
            "_LINK_": "/Brepro",
        }, "build the CTranslate2 wheel",
    )
    wheel = wheel_folder / WHEEL
    _verify_wheel(wheel, workspace, licenses, dumpbin, env)
    return wheel
