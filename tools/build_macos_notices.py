"""Stage notices and corresponding sources for the locked macOS runtime."""

import argparse
import hashlib
import io
import json
import platform
import re
import shutil
import sys
import tarfile
import urllib.request
import zipfile
from dataclasses import dataclass
from importlib.metadata import distribution
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory


RAW = "https://raw.githubusercontent.com/"
GITHUB = "https://github.com/"
PUBLISHER_FILES = "https://files.pythonhosted.org/packages/"
PROCESSORS = {"x86_64": "Intel", "arm64": "Apple Silicon"}
OMITTED = {"altgraph", "av", "macholib", "pyinstaller", "pyinstaller-hooks-contrib"}
NOTICE_NAMES = ("license", "licence", "copying", "notice", "copyright", "authors", "patents", "third-party")
REQUIRED_WHEEL_NOTICES = {
    "soundfile": {("LICENSE",), ("_soundfile_data", "COPYING"), ("licensing", "license_notes.md")},
    "soxr": {
        ("licenses", name) for name in ("COPYING.LGPL", "LICENSE-libsoxr.txt", "LICENSE-PFFFT.txt", "LICENSE.txt")
    },
    "tokenizers": {("sboms", "tokenizers-python.cyclonedx.json")},
}


@dataclass(frozen=True)
class Asset:
    name: str
    url: str
    size: int
    sha256: str


SUPPLEMENTAL = {
    "CPython 3.13.17": Asset("CPython-3.13.17-LICENSE.txt", RAW + "python/cpython/v3.13.17/LICENSE",
                             13809, "78b12c3a81360b357002334f0e70ea0e92eebf7a9b358805c03c48484945f3bb"),
    "ctranslate2": Asset("CTranslate2-4.9.1-LICENSE.txt", RAW + "OpenNMT/CTranslate2/v4.9.1/LICENSE",
                         1115, "54aa79d9fe3c09e67a16dcd95b9e88676405a6ec174efda31036983cf7672ecb"),
    "spdlog": Asset("spdlog-LICENSE.txt", RAW + "gabime/spdlog/76fb40d95455f249bd70824ecfcae7a8f0930fa3/LICENSE",
                    1348, "a7241a379cb98d37788f82c2fc2e484c3ae85dae881fd3406f0637644850926f"),
    "fmt": Asset("fmt-8.1.1-LICENSE.rst", RAW + "fmtlib/fmt/8.1.1/LICENSE.rst",
                 1408, "825c9324e70f8c839c8ba910543dd4a7daee243b86ef960594c11381a19980b8"),
    "pyobjc": Asset("PyObjC-13.1-LICENSE.txt", RAW + "ronaldoussoren/pyobjc/v13.1/pyobjc-core/License.txt",
                    1249, "0ca04b07928d4872b9d9bb22187ca0426dd8bfab08f26eada0999a71dc81aaff"),
    "flatbuffers": Asset("FlatBuffers-25.12.19-LICENSE.txt", RAW + "google/flatbuffers/v25.12.19/LICENSE",
                         11358, "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"),
    "tokenizers": Asset("Tokenizers-0.23.3-LICENSE.txt", RAW + "huggingface/tokenizers/v0.23.3/LICENSE",
                        11357, "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4"),
    "proxy-tools": Asset("ProxyTools-0.1.0-LICENSE.txt",
                         RAW + "jtushman/proxy_tools/db43f1e35d4f90a65c5a4d56d9e9af88212ec6e6/LICENSE.txt",
                         1436, "a428fb8a2e762af3eb0a6edbbb88e9b42ccfee80fd9b423958bcacf9b9abbfe4"),
}

X86_CTRANSLATE2_NOTICES = (
    Asset("oneDNN-3.1.1-LICENSE.txt", RAW + "oneapi-src/oneDNN/v3.1.1/LICENSE",
          11521, "dd12452e1ae11e3282271aa5895d8175296b83e936a027209f9399d26a407d0f"),
    Asset("oneDNN-3.1.1-THIRD-PARTY-PROGRAMS.txt", RAW + "oneapi-src/oneDNN/v3.1.1/THIRD-PARTY-PROGRAMS",
          29825, "9117585dfc6b5cd0fafc063312f28a86ec82eb97bf68316dcefcaaa7fc11428e"),
    Asset("CPU-Features-LICENSE.txt", RAW + "google/cpu_features/8a494eb1e158ec2050e5f699a504fbc9b896a43b/LICENSE",
          12876, "af272c1b4dd08dd61d43e001d3134119d03ca7a2b057a64f7355fdf27fbea3dd"),
)
ARM_CTRANSLATE2_NOTICES = (
    Asset("Ruy-LICENSE.txt", RAW + "google/ruy/363f252289fb7a1fba1703d99196524698cb884d/LICENSE",
          11358, "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"),
    Asset("cpuinfo-LICENSE.txt", RAW + "pytorch/cpuinfo/082deffc80ce517f81dc2f3aebe6ba671fcd09c9/LICENSE",
          1424, "8e7e60636c3aa0cb03571a1a841ce5697f9551ff92b3c426c2561613d15ade70"),
    Asset("CLog-LICENSE.txt", RAW + "pytorch/cpuinfo/082deffc80ce517f81dc2f3aebe6ba671fcd09c9/deps/clog/LICENSE",
          1384, "68a14c3e79add023eecd83d611e73f05b8bf1d16852efeb7eb4033a96736da9e"),
)

INTEL_OPENMP = Asset(
    "Intel OpenMP 2023.2.0 Intel macOS wheel",
    PUBLISHER_FILES + "fe/06/f05ece5295b96cd4fa617cbd0751c12886d41d8cf9e38ddcb3c59779256f/"
    "intel_openmp-2023.2.0-py2.py3-none-macosx_10_15_x86_64.macosx_11_0_x86_64.whl",
    758330, "b937d37b3ce736be29c9740ff7396a88ce09438b484a81b4542ea066eb3021dd",
)
INTEL_NOTICES = (
    ("intel_openmp-2023.2.0.dist-info/LICENSE.txt", "Intel-OpenMP-2023.2.0-LICENSE.txt", 26661,
     "4f22ba1dfcf3b6c34bc84c2f9a9d7e05ad84475558bb44574da7b6c381126fd7"),
    ("intel_openmp-2023.2.0.data/data/licensing/compiler/openmp/third-party-programs.txt",
     "Intel-OpenMP-2023.2.0-THIRD-PARTY-PROGRAMS.txt", 31668,
     "db84dcf1cdd450f7d10495f41027baed8a3d69388ceddb0bd97162e0c78ba655"),
)

SOUNDFILE_RECIPE = RAW + "bastibe/libsndfile-binaries/a3e6f9769d0c7e91d2d036cf0fdbe5b4bbf18b87/"
SOUNDFILE_SOURCES = (
    Asset("mac_build.sh", SOUNDFILE_RECIPE + "mac_build.sh", 4415,
          "8074171e8dc00433e69d78f2191f28ae4f1815a2e7f1a5cff4d71ce4f09b4172"),
    Asset("darwin.cmake", SOUNDFILE_RECIPE + "darwin.cmake", 627,
          "cfd44bf9311ec70076638eb08c4ca95fcfa11e1821ec1ed2db91707cc6270c89"),
    Asset("libsndfile-1.2.2.tar.xz", GITHUB + "libsndfile/libsndfile/releases/download/1.2.2/libsndfile-1.2.2.tar.xz",
          730760, "3799ca9924d3125038880367bf1468e53a1b7e3686a934f098b7e1d286cdb80e"),
    Asset("libogg-1.3.5.tar.gz", GITHUB + "xiph/ogg/releases/download/v1.3.5/libogg-1.3.5.tar.gz",
          593071, "0eb4b4b9420a0f51db142ba3f9c64b333f826532dc0f48c6410ae51f4799b664"),
    Asset("libvorbis-1.3.7.tar.gz", GITHUB + "xiph/vorbis/releases/download/v1.3.7/libvorbis-1.3.7.tar.gz",
          1658963, "0e982409a9c3fc82ee06e08205b1355e5c6aa4c36bca58146ef399621b0ce5ab"),
    Asset("flac-1.4.3.tar.xz", GITHUB + "xiph/flac/releases/download/1.4.3/flac-1.4.3.tar.xz",
          1006728, "6c58e69cd22348f441b861092b825e591d0b822e106de6eb0ee4d05d27205b70"),
    Asset("opus-1.4.tar.gz", GITHUB + "xiph/opus/releases/download/v1.4/opus-1.4.tar.gz",
          1063408, "c9b32b4253be5ae63d1ff16eea06b94b5f0f2951b7a02aceef58e3a3ce49c51f"),
    Asset("mpg123-1.32.3.tar.bz2", "https://downloads.sourceforge.net/project/mpg123/mpg123/1.32.3/mpg123-1.32.3.tar.bz2",
          1111054, "2d9913a57d4ee8f497a182c6e82582602409782a4fb481e989feebf4435867b4"),
    Asset("lame-3.100.tar.gz", "https://downloads.sourceforge.net/project/lame/lame/3.100/lame-3.100.tar.gz",
          1524133, "ddfe36cab873794038ae2c1210557ad34857a4b6bdc515785d1da9e175b1da1e"),
)
SOXR_SOURCE = Asset(
    "soxr-1.2.0.tar.gz",
    PUBLISHER_FILES + "e4/a7/cd99c520343c2e080704912d1cf3c94afcbc4ff1e7c6f3360b9a0d272641/soxr-1.2.0.tar.gz",
    175870, "e48aa895fe907029c83b0c3b3e711514d99fc70caf5cb30e85f932b797fefeef",
)


def verify(content, size, sha256, label):
    if len(content) != size or hashlib.sha256(content).hexdigest() != sha256:
        raise ValueError(f"Size or SHA-256 differs from the expected {label}.")


def fetch(asset):
    request = urllib.request.Request(asset.url, headers={"User-Agent": "Auto Content dependency verification"})
    with urllib.request.urlopen(request, timeout=60) as response:
        content = response.read(asset.size + 1)
    verify(content, asset.size, asset.sha256, asset.name)
    return content


def runtime_distributions(architecture):
    lock = Path(__file__).with_name(f"macos-{architecture}-requirements.txt")
    for line in lock.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        spec = line.split()[0]
        name, version = spec.split("==", 1)
        name = re.sub(r"[-_.]+", "-", name).lower()
        if name in OMITTED:
            continue
        package = distribution(name)
        if package.version != version:
            raise ValueError(f"Use the locked {name} version {version} to prepare the Mac notice kit.")
        yield name, package


def notice_path(name, record):
    parts = PurePosixPath(record).parts
    if not parts or ".." in parts or PurePosixPath(record).is_absolute():
        return None
    if parts[0].endswith(".dist-info") and len(parts) > 1:
        relative = parts[1:]
        if any(part.lower().startswith(NOTICE_NAMES) for part in relative):
            return relative
        if name == "tokenizers" and parts[-1] == "tokenizers-python.cyclonedx.json":
            return relative
    if name == "soundfile" and parts in REQUIRED_WHEEL_NOTICES[name]:
        return parts
    # Some binary distributions keep component license text beside their module rather than in dist-info.
    if (parts[-1].lower().startswith(NOTICE_NAMES)
            and PurePosixPath(parts[-1]).suffix.lower() in {"", ".txt", ".md", ".rst"}
            and set(parts[:-1]).isdisjoint({"test", "tests", "example", "examples"})):
        return parts
    return None


def copy_distribution_notices(licenses, architecture):
    entries = []
    for name, package in runtime_distributions(architecture):
        folder = licenses / f"{name}-{package.version}"
        included = set()
        for record in package.files or ():
            relative = notice_path(name, record)
            if relative is None:
                continue
            source = record.locate()
            if not source.is_file():
                continue
            if relative[-1].endswith(".json"):
                json.loads(source.read_bytes())
            target = folder.joinpath(*relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            included.add(relative)
        if missing := REQUIRED_WHEEL_NOTICES.get(name, set()) - included:
            files = ", ".join("/".join(path) for path in sorted(missing))
            raise ValueError(f"The locked {name} installation is missing required notices: {files}")
        entries.append(f"{name} {package.version}")
    return entries


def write_sources(sources, architecture):
    sndfile = sources / "SoundFile native library"
    sndfile.mkdir()
    for asset in SOUNDFILE_SOURCES:
        (sndfile / asset.name).write_bytes(fetch(asset))
    soxr = fetch(SOXR_SOURCE)
    with tarfile.open(fileobj=io.BytesIO(soxr)) as archive:
        for filename in ("libsoxr/src/soxr.c", "libsoxr/src/pffft.c", "libsoxr/COPYING.LGPL"):
            archive.getmember(f"soxr-1.2.0/{filename}")
    (sources / SOXR_SOURCE.name).write_bytes(soxr)
    entries = "\n".join(f"{asset.name}  {asset.sha256}\n{asset.url}" for asset in (*SOUNDFILE_SOURCES, SOXR_SOURCE))
    processor = PROCESSORS[architecture]
    soundfile_command = "bash mac_build.sh arm64" if architecture == "arm64" else "bash mac_build.sh"
    (sources / "Source index.txt").write_text(
        f"The SoundFile {processor} macOS wheel supplies libsndfile 1.2.2 with codec libraries linked in.\n"
        "The SoundFile native library folder supplies their corresponding sources and the vendor Mac recipe.\n"
        f"Run {soundfile_command} beside darwin.cmake in a clean build directory on an {processor} Mac.\n"
        "The SoXR distribution includes the modified libsoxr and PFFFT sources and their build files.\n\n"
        f"SHA-256 and publisher source locations\n\n{entries}\n",
        encoding="utf-8",
    )


def build(output):
    architecture = platform.machine()
    if sys.platform != "darwin" or architecture not in PROCESSORS:
        raise ValueError("Prepare the notice kit on an Intel or Apple Silicon Mac.")
    output = output.absolute()
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"The notice kit destination already exists: {output}")
    with TemporaryDirectory(prefix=".macos-notices-", dir=output.parent) as scratch:
        payload = Path(scratch) / "output"
        licenses, sources = (payload / name for name in ("Third Party Licenses", "Third Party Sources"))
        for folder in (licenses, sources):
            folder.mkdir(parents=True)
        entries = copy_distribution_notices(licenses, architecture)
        ctranslate2_notices = X86_CTRANSLATE2_NOTICES if architecture == "x86_64" else ARM_CTRANSLATE2_NOTICES
        for asset in (*SUPPLEMENTAL.values(), *ctranslate2_notices):
            (licenses / asset.name).write_bytes(fetch(asset))
        if architecture == "x86_64":
            with zipfile.ZipFile(io.BytesIO(fetch(INTEL_OPENMP))) as wheel:
                for member, filename, size, digest in INTEL_NOTICES:
                    content = wheel.read(member)
                    verify(content, size, digest, filename)
                    (licenses / filename).write_bytes(content)
            ctranslate2_runtime = (
                "The Intel CTranslate2 wheel links Intel OpenMP 2023.2.0 and includes oneDNN 3.1.1 and CPU Features.\n"
            )
        else:
            ctranslate2_runtime = "The Apple Silicon CTranslate2 wheel includes Ruy, cpuinfo, and CLog.\n"
        write_sources(sources, architecture)
        (licenses / "Runtime notices.txt").write_text(
            "Auto Content uses the following Python runtime packages. Applicable publisher texts and "
            "notices are kept with this index.\n\n" + "\n".join(entries) +
            "\n\nAuto Content modifies the faster-whisper audio adapter to use decoded audio samples.\n"
            "CTranslate2 includes the spdlog and fmt libraries.\n" + ctranslate2_runtime +
            "The bundled PyObjC 13.1 components use the copyright and license in PyObjC-13.1-LICENSE.txt.\n",
            encoding="utf-8",
        )
        if output.exists() or output.is_symlink():
            raise FileExistsError(f"The notice kit destination already exists: {output}")
        payload.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path, help="new folder for runtime notices and sources")
    args = parser.parse_args()
    build(args.output_dir)


if __name__ == "__main__":
    main()
