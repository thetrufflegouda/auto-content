"""Compile and verify the Windows portable entry point."""

import re
import shutil
import subprocess
from pathlib import Path

from auto_content.portable import SYSTEM_VC_RUNTIME
from tools.build_ctranslate2 import _msvc_environment


def build(workspace: Path, executable: Path, icon: Path) -> None:
    staging = workspace / "portable-launcher-build"
    staging.mkdir()
    env, dumpbin = _msvc_environment(staging)
    resource_compiler = shutil.which("rc.exe", path=env["PATH"])
    if resource_compiler is None:
        raise RuntimeError("The pinned Windows SDK must provide rc.exe to embed the app icon.")
    shutil.copyfile(icon, staging / "app.ico")
    resource_script = staging / "app.rc"
    resource_script.write_text('1 ICON "app.ico"\n', encoding="ascii")
    resources = staging / "app.res"
    subprocess.run([
        resource_compiler, "/nologo", "/fo", resources.name, resource_script.name,
    ], cwd=staging, env=env, check=True, timeout=15)
    source = Path(__file__).with_name("portable-launcher.cpp").resolve()
    major, minor, build_number, revision = map(int, SYSTEM_VC_RUNTIME.split("."))
    subprocess.run([
        str(dumpbin.with_name("cl.exe")), "/nologo", "/std:c++20", "/EHsc", "/O2", "/MT", "/W4", "/WX",
        f"/DAUTO_CONTENT_CRT_VERSION_HIGH={(major << 16) | minor}",
        f"/DAUTO_CONTENT_CRT_VERSION_LOW={(build_number << 16) | revision}",
        str(source), str(resources), f"/Fe:{executable.resolve()}",
        "/link", "/SUBSYSTEM:WINDOWS", "/MACHINE:X64", "/Brepro",
        "User32.lib", "Shell32.lib", "Version.lib",
    ], cwd=staging, env=env, check=True, timeout=90)
    dependencies = subprocess.check_output(
        [str(dumpbin), "/nologo", "/dependents", str(executable.resolve())], cwd=staging, env=env, text=True,
        timeout=15,
    )
    libraries = {name.lower() for name in re.findall(r"^\s+(\S+\.dll)\s*$", dependencies, re.IGNORECASE | re.MULTILINE)}
    if not libraries or libraries - {"kernel32.dll", "user32.dll", "shell32.dll", "version.dll"}:
        raise RuntimeError("The portable launcher must import only Windows system libraries.")
