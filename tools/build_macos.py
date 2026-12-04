"""Build and verify a self-contained macOS package on a native Mac."""

import argparse
import hashlib
import json
import os
import platform
import plistlib
import shutil
import stat
import subprocess
import sys
from importlib.metadata import distribution
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "Auto Content"
BUNDLE_ID = "com.goudaworld.autocontent"
PROJECT_TYPE = BUNDLE_ID + ".project"


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def stage_lyric_engine(work):
    """The app supplies decoded samples, so the package can omit PyAV."""
    package = distribution("faster-whisper")
    if package.version != "1.2.1":
        raise ValueError("Use the locked faster-whisper version to build the macOS app.")
    vendor = work / "vendor"
    staged = vendor / "faster_whisper"
    shutil.copytree(package.locate_file("faster_whisper"), staged, ignore=shutil.ignore_patterns("__pycache__"))
    audio = staged / "audio.py"
    source = audio.read_text(encoding="utf-8")
    import_av = "\nimport av\n"
    resampler = "    resampler = av.audio.resampler.AudioResampler("
    if source.count(import_av) != 1 or source.count(resampler) != 1:
        raise ValueError("The locked lyric engine's decoder layout changed.")
    source = source.replace(import_av, "\ntry:\n    import av\nexcept ImportError:\n    av = None\n")
    source = source.replace(resampler, "    if av is None:\n"
                            "        raise RuntimeError('Supply decoded audio samples to the lyric engine.')\n"
                            + resampler)
    audio.write_text(source, encoding="utf-8")
    return vendor


def normalize_bundle_permissions(app):
    # The installer owns these files as root. Other users need to read and traverse the app.
    for folder, _, names in os.walk(app):
        directory = Path(folder)
        directory.chmod(0o755)
        for name in names:
            entry = directory / name
            mode = entry.lstat().st_mode
            if stat.S_ISREG(mode):
                entry.chmod(0o755 if mode & 0o111 else 0o644)


def configure_bundle_info(fields, version):
    fields.update(
        CFBundleShortVersionString=version, CFBundleVersion=version, LSMinimumSystemVersion="14.0",
        CFBundleDocumentTypes=[{
            "CFBundleTypeName": "Auto Content Project", "CFBundleTypeRole": "Editor",
            "LSHandlerRank": "Owner", "LSItemContentTypes": [PROJECT_TYPE],
        }],
        UTExportedTypeDeclarations=[{
            "UTTypeIdentifier": PROJECT_TYPE, "UTTypeDescription": "Auto Content Project",
            "UTTypeConformsTo": ["public.data", "public.content"],
            "UTTypeTagSpecification": {"public.filename-extension": ["acproject"]},
        }],
    )


def bundle(work, media, app_identity, version, runtime_materials=None):
    vendor = stage_lyric_engine(work)
    command = [
        sys.executable, "-B", "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--windowed",
        "--name", APP_NAME, "--osx-bundle-identifier", BUNDLE_ID,
        "--icon", str(ROOT / "tools" / "macos-icon.icns"),
        "--specpath", str(work), "--workpath", str(work / "work"), "--distpath", str(work / "dist"),
        "--paths", str(vendor), "--paths", str(ROOT),
        "--add-data", str(ROOT / "auto_content" / "web") + ":auto_content/web",
        "--add-data", str(ROOT / "LICENSE") + ":.",
        "--hidden-import", "webview.platforms.cocoa",
        "--exclude-module", "av",
        "--collect-data", "webview", "--collect-data", "faster_whisper",
        "--collect-data", "librosa", "--collect-submodules", "librosa",
        "--copy-metadata", "librosa",
    ]
    for name in ("ffmpeg", "ffprobe"):
        executable = media / "bin" / name
        run(str(executable), "-version", stdout=subprocess.DEVNULL)
        command.extend(("--add-binary", str(executable) + ":media-bin"))
    inputs = [(media, "Media")]
    if runtime_materials is not None:
        inputs.append((runtime_materials, "Python Runtime"))
    for kit, label in inputs:
        for name in ("Third Party Licenses", "Third Party Sources"):
            folder = kit / name
            if not folder.is_dir() or not any(folder.iterdir()):
                raise ValueError(f"Prepare the {label} kit with {name}.")
            command.extend(("--add-data", str(folder) + ":" + name + "/" + label))
    if app_identity != "-":
        command.extend(("--codesign-identity", app_identity))
    run(*command, str(ROOT / "tools" / "macos_entry.py"), cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(vendor)})
    app = work / "dist" / (APP_NAME + ".app")
    plist = app / "Contents" / "Info.plist"
    fields = plistlib.loads(plist.read_bytes())
    configure_bundle_info(fields, version)
    plist.write_bytes(plistlib.dumps(fields))
    signing_options = ()
    if app_identity != "-":
        entitlements = work / "entitlements.plist"
        # The app runs libffi callbacks and LLVM-generated beat analysis code without MAP_JIT.
        entitlements.write_bytes(plistlib.dumps({"com.apple.security.cs.allow-unsigned-executable-memory": True}))
        signing_options = ("--options", "runtime", "--timestamp", "--entitlements", str(entitlements))
    run("codesign", "--force", *signing_options, "--sign", app_identity, str(app))
    normalize_bundle_permissions(app)
    # productbuild uses the generated dist directory as the archive root.
    app.parent.chmod(0o755)
    run("codesign", "--verify", "--deep", "--strict", str(app))
    return app


def notarized_package(app, candidate, installer_identity, profile, keychain):
    run("productbuild", "--sign", installer_identity, "--component", str(app), "/Applications", str(candidate),
        umask=0o022)
    run("pkgutil", "--check-signature", str(candidate))
    notary = ["xcrun", "notarytool", "submit", str(candidate), "--keychain-profile", profile, "--wait",
              "--output-format", "json"]
    if keychain:
        notary.extend(("--keychain", str(keychain)))
    result = json.loads(run(*notary, capture_output=True, text=True).stdout)
    if result.get("status") != "Accepted":
        raise RuntimeError(f"Apple notarization did not accept this installer. Submission ID: {result.get('id')}")
    run("xcrun", "stapler", "staple", str(candidate))
    run("xcrun", "stapler", "validate", str(candidate))
    run("spctl", "--assess", "--type", "install", str(candidate))
    with candidate.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    candidate.with_suffix(".pkg.sha256").write_text(f"{digest}  {candidate.name}\n", encoding="ascii")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--media-kit", type=Path, required=True, help="FFmpeg executables and corresponding license/source files")
    parser.add_argument("--runtime-kit", type=Path, required=True, help="Python runtime license/source files")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--version", required=True, help="Numeric macOS bundle version, such as 0.1.0")
    parser.add_argument("--keychain", type=Path, help="Path to the keychain containing the notarization profile")
    parser.add_argument("--app-only", action="store_true", help="Build an ad hoc signed app for local use")
    args = parser.parse_args()
    if sys.platform != "darwin" or platform.machine() not in {"arm64", "x86_64"}:
        parser.error("Run this build with native Python on a Mac.")
    if len(args.version.split(".")) != 3 or not all(item.isascii() and item.isdecimal() for item in args.version.split(".")):
        parser.error("Supply a numeric major.minor.patch bundle version.")
    app_identity = os.environ.get("AUTO_CONTENT_MAC_APPLICATION_IDENTITY", "")
    installer_identity = os.environ.get("AUTO_CONTENT_MAC_INSTALLER_IDENTITY", "")
    profile = os.environ.get("AUTO_CONTENT_MAC_NOTARY_PROFILE", "")
    if not args.app_only and (not app_identity.startswith("Developer ID Application:")
                              or not installer_identity.startswith("Developer ID Installer:") or not profile):
        parser.error("Set the two Developer ID identities and the Keychain notarization profile in the build environment.")

    output = args.output_dir.resolve()
    output.mkdir(exist_ok=True, parents=True)
    release = f"Auto-Content-{args.version}-macOS-{platform.machine()}"
    name = release + ".pkg"
    destination = output / release
    if destination.exists():
        parser.error("Choose a fresh output directory for this installer.")
    with TemporaryDirectory(prefix=".auto-content-macos-", dir=output) as temporary:
        work = Path(temporary)
        app = bundle(work, args.media_kit.resolve(), "-" if args.app_only else app_identity, args.version,
                     args.runtime_kit.resolve())
        staged_release = work / release
        staged_release.mkdir()
        if args.app_only:
            app.rename(staged_release / app.name)
            staged_release.rename(destination)
            print(destination / app.name)
            return
        notarized_package(app, staged_release / name, installer_identity, profile, args.keychain)
        staged_release.rename(destination)
    print(destination / name)


if __name__ == "__main__":
    main()
