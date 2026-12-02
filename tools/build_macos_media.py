"""Build the macOS FFmpeg tools and their corresponding source kit."""

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Archive:
    name: str
    filename: str
    url: str
    size: int
    sha256: str
    licenses: tuple[str, ...] = ()


SOURCES = (
    Archive("FFmpeg", "ffmpeg-8.1.1.tar.xz",
            "https://ffmpeg.org/releases/ffmpeg-8.1.1.tar.xz", 11709440,
            "b6863adde98898f42602017462871b5f6333e65aec803fdd7a6308639c52edf3",
            ("COPYING.GPLv2", "LICENSE.md")),
    Archive("x264", "x264-0480cb05.tar.gz",
            "https://codeload.github.com/mirror/x264/tar.gz/0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee", 1040667,
            "d0967a1348c85dfde363bb52610403be898171493100561efa0dd05d5fd1ae50", ("COPYING",)),
    Archive("FreeType", "freetype-2.13.3.tar.xz",
            "https://download.savannah.gnu.org/releases/freetype/freetype-2.13.3.tar.xz", 2617564,
            "0550350666d427c74daeb85d5ac7bb353acba5f76956395995311a9c6f063289", ("docs/FTL.TXT", "docs/GPLv2.TXT")),
    Archive("FriBidi", "fribidi-1.0.16.tar.xz",
            "https://github.com/fribidi/fribidi/releases/download/v1.0.16/fribidi-1.0.16.tar.xz", 1098260,
            "1b1cde5b235d40479e91be2f0e88a309e3214c8ab470ec8a2744d82a5a9ea05c", ("COPYING",)),
    Archive("HarfBuzz", "harfbuzz-10.4.0.tar.xz",
            "https://github.com/harfbuzz/harfbuzz/releases/download/10.4.0/harfbuzz-10.4.0.tar.xz", 18120656,
            "480b6d25014169300669aa1fc39fb356c142d5028324ea52b3a27648b9beaad8", ("COPYING",)),
    Archive("libass", "libass-0.17.4.tar.xz",
            "https://github.com/libass/libass/releases/download/0.17.4/libass-0.17.4.tar.xz", 452648,
            "78f1179b838d025e9c26e8fef33f8092f65611444ffa1bfc0cfac6a33511a05a", ("COPYING",)),
    Archive("pkgconf", "pkgconf-2.4.3.tar.xz",
            "https://distfiles.ariadne.space/pkgconf/pkgconf-2.4.3.tar.xz", 321352,
            "51203d99ed573fa7344bf07ca626f10c7cc094e0846ac4aa0023bd0c83c25a41", ("COPYING",)),
)
CMAKE = Archive("CMake", "cmake-3.31.12-macos-universal.tar.gz",
                "https://github.com/Kitware/CMake/releases/download/v3.31.12/cmake-3.31.12-macos-universal.tar.gz",
                79954716, "799af7fd545db9bf1b9cfe72f8095880e727a2d4e0df0e3dffc3bc7b95c2d3b0")
NASM = Archive("NASM", "nasm-2.16.03-macosx.zip",
               "https://www.nasm.us/pub/nasm/releasebuilds/2.16.03/macosx/nasm-2.16.03-macosx.zip",
               1686077, "0d29bcd8a5fc617333f4549c7c1f93d1866a4a0915c40359e0a8585bb1a5aa75")
DEPLOYMENT_TARGET = "11.0"
STATIC = ("--disable-shared", "--enable-static")
FFMPEG_FLAGS = (
    *STATIC, "--enable-gpl", "--enable-libass", "--enable-libx264", "--disable-ffplay",
    "--disable-doc", "--disable-network", "--disable-autodetect", "--disable-debug", "--enable-zlib",
    "--enable-bzlib", "--enable-iconv", "--extra-libs=-lc++", "--pkg-config-flags=--static",
)


def verified_archive(archive, downloads, source_dir):
    path = source_dir / archive.filename if source_dir is not None else None
    if path is None or not path.is_file():
        print(f"Downloading {archive.name}.", flush=True)
        path = downloads / archive.filename
        subprocess.run(["/usr/bin/curl", "--fail", "--location", "--proto", "=https",
                        "--silent", "--show-error", "--retry", "2", "--output", str(path), archive.url], check=True)
    with path.open("rb") as handle:
        if path.stat().st_size != archive.size or hashlib.file_digest(handle, "sha256").hexdigest() != archive.sha256:
            raise ValueError(f"The {archive.name} archive failed checksum verification.")
    return path


def unpack_tar(path, directory):
    directory.mkdir()
    with tarfile.open(path) as archive:
        archive.extractall(directory, filter="data")
    roots = list(directory.iterdir())
    if len(roots) != 1 or not roots[0].is_dir():
        raise ValueError(f"Expected one directory in {path.name}.")
    return roots[0]


def run(command, directory, env):
    print(f"Building in {directory.name}: {' '.join(map(str, command))}", flush=True)
    subprocess.run(command, cwd=directory, env=env, check=True)


def configure_make(source, flags, jobs, env):
    run(["./configure", *flags], source, env)
    run(["/usr/bin/make", f"-j{jobs}"], source, env)
    run(["/usr/bin/make", "install"], source, env)


def build_code(sources, cmake, prefix, scratch, jobs, env):
    install = f"--prefix={prefix}"
    configure_make(sources["pkgconf"], (install, *STATIC), jobs, env)
    (prefix / "bin" / "pkg-config").symlink_to("pkgconf")
    configure_make(sources["FreeType"], (
        install, *STATIC, "--with-zlib=yes", "--without-bzip2", "--without-png",
        "--without-harfbuzz", "--without-brotli",
    ), jobs, env)
    configure_make(sources["FriBidi"], (install, *STATIC), jobs, env)
    configure_make(sources["x264"], (install, "--enable-static", "--enable-pic", "--disable-cli"), jobs, env)

    harfbuzz_build = scratch / "harfbuzz-build"
    run([str(cmake), "-S", str(sources["HarfBuzz"]), "-B", str(harfbuzz_build), "-G", "Unix Makefiles",
         f"-DCMAKE_INSTALL_PREFIX={prefix}", f"-DCMAKE_PREFIX_PATH={prefix}",
         f"-DCMAKE_OSX_DEPLOYMENT_TARGET={DEPLOYMENT_TARGET}", "-DCMAKE_BUILD_TYPE=Release",
         "-DCMAKE_POSITION_INDEPENDENT_CODE=ON", "-DBUILD_SHARED_LIBS=OFF", "-DHB_HAVE_FREETYPE=ON",
         "-DHB_HAVE_CORETEXT=OFF", "-DHB_BUILD_SUBSET=OFF", "-DHB_BUILD_UTILS=OFF"], scratch, env)
    run([str(cmake), "--build", str(harfbuzz_build), "--parallel", str(jobs)], scratch, env)
    run([str(cmake), "--install", str(harfbuzz_build)], scratch, env)
    configure_make(sources["libass"], (install, *STATIC, "--disable-fontconfig", "--enable-coretext"),
                   jobs, {**env, "LIBS": "-lc++"})
    ffmpeg_source = sources["FFmpeg"]
    try:
        run(["./configure", *FFMPEG_FLAGS], ffmpeg_source, env)
    except subprocess.CalledProcessError:
        log = ffmpeg_source / "ffbuild" / "config.log"
        if log.is_file():
            excerpt = "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-80:])
            print(excerpt.replace(str(scratch), "<build>"), file=sys.stderr)
        raise
    run(["/usr/bin/make", f"-j{jobs}"], ffmpeg_source, env)


def verify_tools(bin_dir, scratch, arch):
    configurations = {}
    private_markers = {str(scratch), str(Path.home())}
    hostname = platform.node()
    if hostname and hostname not in ("localhost", "localhost.localdomain"):
        private_markers.add(hostname)
    for name in ("ffmpeg", "ffprobe"):
        executable = bin_dir / name
        architectures = subprocess.check_output(["/usr/bin/lipo", "-archs", str(executable)], text=True).split()
        if architectures != [arch]:
            raise ValueError(f"{name} was not built for the expected macOS architecture.")
        libraries = subprocess.check_output(["/usr/bin/otool", "-L", str(executable)], text=True).splitlines()[1:]
        if any(not line.lstrip().startswith(("/usr/lib/", "/System/Library/")) for line in libraries):
            raise ValueError(f"{name} links to libraries outside macOS.")
        configuration = subprocess.check_output([str(executable), "-buildconf"], text=True, stderr=subprocess.STDOUT)
        if "--enable-nonfree" in configuration or any(
            flag not in configuration for flag in ("--enable-libass", "--enable-libx264")
        ):
            raise ValueError(f"{name} did not build the intended subtitle and encoding support.")
        binary_strings = subprocess.check_output(["/usr/bin/strings", str(executable)])
        if any(marker in configuration or os.fsencode(marker) in binary_strings for marker in private_markers):
            raise ValueError(f"{name} contains build-machine details.")
        configurations[name] = configuration

    ffmpeg, ffprobe = (str(bin_dir / name) for name in ("ffmpeg", "ffprobe"))
    (scratch / "test.srt").write_text("1\n00:00:00,000 --> 00:00:00,180\nCaption test\n", encoding="utf-8")
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=s=160x90:r=30",
                    "-vf", "subtitles=test.srt", "-t", "0.2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "test.mp4"], cwd=scratch, check=True)
    video = subprocess.check_output([ffprobe, "-v", "error", "-show_entries", "stream=codec_name",
                                     "-of", "csv=p=0", "test.mp4"], cwd=scratch, text=True).strip()
    if video != "h264":
        raise ValueError("The FFmpeg subtitle test did not produce an H.264 video.")
    frame = subprocess.check_output([ffmpeg, "-hide_banner", "-loglevel", "error", "-i", "test.mp4",
                                     "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-"], cwd=scratch)
    if len(frame) != 160 * 90 or max(frame) - min(frame) < 32:
        raise ValueError("The FFmpeg subtitle test did not draw visible text.")
    return configurations["ffmpeg"]


def build(output, sources_on_disk, jobs):
    arch = platform.machine()
    if sys.platform != "darwin" or arch not in ("x86_64", "arm64"):
        raise ValueError("Build these native media tools on an Intel or Apple Silicon Mac.")
    if output.exists() or output.is_symlink():
        raise ValueError("Choose a new output folder for this media build.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".macos-media-", dir=output.parent) as temporary:
        scratch = Path(temporary).resolve()
        downloads, prefix, payload = (scratch / name for name in ("downloads", "prefix", "output"))
        downloads.mkdir()
        sources_kit = payload / "Third Party Sources"
        licenses = payload / "Third Party Licenses"
        bin_dir = payload / "bin"
        for folder in (sources_kit, licenses, bin_dir):
            folder.mkdir(parents=True)

        sources = {}
        for archive in SOURCES:
            path = verified_archive(archive, downloads, sources_on_disk)
            source = sources[archive.name] = unpack_tar(path, scratch / archive.name)
            shutil.copyfile(path, sources_kit / archive.filename)
            for name in archive.licenses:
                shutil.copyfile(source / name, licenses / f"{archive.name}-{Path(name).name}")

        path = verified_archive(CMAKE, downloads, sources_on_disk)
        cmake_root = unpack_tar(path, scratch / "cmake")
        cmake, = cmake_root.glob("**/Contents/bin/cmake")
        tool_paths = [str(prefix / "bin")]
        if arch == "x86_64":
            path = verified_archive(NASM, downloads, sources_on_disk)
            with zipfile.ZipFile(path) as archive:
                member, = [name for name in archive.namelist() if Path(name).name == "nasm"]
                nasm = scratch / "nasm"
                nasm.write_bytes(archive.read(member))
                nasm.chmod(0o755)
            tool_paths.append(str(scratch))
        env = {key: value for key, value in os.environ.items() if key in {"HOME", "TMPDIR", "LANG", "LC_ALL"}}
        pkgconf = str(prefix / "lib" / "pkgconfig")
        env.update(PATH=os.pathsep.join([*tool_paths, "/usr/bin", "/bin", "/usr/sbin", "/sbin"]),
                   MACOSX_DEPLOYMENT_TARGET=DEPLOYMENT_TARGET, PKG_CONFIG_PATH=pkgconf, PKG_CONFIG_LIBDIR=pkgconf,
                   PKG_CONFIG_ALLOW_SYSTEM_CFLAGS="1", PKG_CONFIG_ALLOW_SYSTEM_LIBS="1")
        build_code(sources, cmake, prefix, scratch, jobs, env)
        for name in ("ffmpeg", "ffprobe"):
            shutil.copy2(sources["FFmpeg"] / name, bin_dir / name)
        flags = verify_tools(bin_dir, scratch, arch)
        (sources_kit / "FFmpeg build configuration.txt").write_text(flags, encoding="utf-8")
        shutil.copyfile(Path(__file__), sources_kit / Path(__file__).name)
        (payload / "Third Party Notices.txt").write_text(
            "FFmpeg 8.1.1 and FFprobe are separate command-line programs from the FFmpeg project.\n"
            "This FFmpeg build includes GPL-licensed x264 and is distributed under GPL version 2 or later.\n"
            "The binaries include FreeType, FriBidi, HarfBuzz, and libass.\n"
            "Their licenses and exact source archives are in Third Party Licenses and Third Party Sources.\n"
            "Run python3 build_macos_media.py --source-dir . --output-dir /path/to/new/folder from the source kit\n"
            "to rebuild on a Mac with Python 3.12 or newer and Apple command-line developer tools.\n"
            "The recipe verifies the CMake and NASM build tools when downloaded.\n",
            encoding="utf-8",
        )
        payload.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path, help="new folder for verified tools and sources")
    parser.add_argument("--source-dir", type=Path, help="reuse and reverify archives in this folder")
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1))
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive.")
    try:
        build(args.output_dir.expanduser().absolute(), args.source_dir, args.jobs)
    except (OSError, ValueError, subprocess.CalledProcessError, tarfile.TarError, zipfile.BadZipFile) as error:
        parser.exit(1, f"Could not build the macOS media tools. {error}\n")


if __name__ == "__main__":
    main()
