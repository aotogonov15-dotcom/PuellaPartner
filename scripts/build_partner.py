"""Build a fresh, allowlisted Windows x64 application with a private Python runtime."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile

from scripts.windows_icon import windows_icon
from scripts.partner_notices import qt_notices


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs/partner-dist"
CACHE = OUT / "cache"
VERSION = "0.1.0"
NAME = f"PuellaPartner-v{VERSION}"
PYTHON = "https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip"
PY_SHA = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
QT = "6.11.1"
SOURCE_HASHES = {
    "qtbase": "d9594a31228aa23ad6b531719a29b45f0f3989fe6c136d45767ea179f233c1ac",
    "qtsvg": "7f3cf02f4824bf03c2c5859ea6db173bf1482a1daf24e6cdf7bc78cfa26a8a94",
    "qtspeech": "c035c318012025875a653245701a23d3807e8e46b8bf7987877842219c273f14",
    "qtmultimedia": "390f8e52ddee3aca5c4de7eead900c84c4fa61ff6d1f0ebea9c7543365c09b0a",
    "pyside-setup": "6ffd9835bb0dd2c56f061d62f1616bb1707cfc0202b80e3165d6be087f3965e2",
}
PACKAGES = {"pyside6-essentials", "pyside6-addons", "shiboken6", "regex", "httpx", "httpcore",
            "h11", "anyio", "idna", "certifi", "typing-extensions"}
QT_COMPONENTS = ("Core", "Gui", "Widgets", "Svg", "Network", "Multimedia", "TextToSpeech")
QT_FILES = {
    "shiboken6/__init__.py", "shiboken6/Shiboken.pyd", "shiboken6/shiboken6.abi3.dll",
    "PySide6/__init__.py", "PySide6/pyside6.abi3.dll", "PySide6/plugins/imageformats/qsvg.dll",
    "PySide6/plugins/platforms/qwindows.dll", "PySide6/plugins/styles/qmodernwindowsstyle.dll",
    "PySide6/plugins/texttospeech/qtexttospeech_sapi.dll",
    *(f"PySide6/Qt6{module}.dll" for module in QT_COMPONENTS),
    *(f"PySide6/Qt{module}.pyd" for module in QT_COMPONENTS),
}
MODULES = {
    "llm": "bounded_stream control credentials generation http_client http_offline http_transport "
           "lab_local_chat log_privacy offline responses sse structured_reply",
    "models": "character_activation character_profile character_session llm_settings recovery voice_profile",
    "s1": "controller fake model storage window",
    "s5": "credentials network",
    "services": "character_profile_loader conversation_schema conversation_schema_v2 irodori_worker_settings "
                "store_exclusive streaming_text_chunker trial_wav",
    "normal": "audio backup catalog character_chat_view fixed_store controller conversation_controller "
              "conversation_dialog conversation_window conversations data_dialog data_protection irodori_launch "
              "lab_desktop lab_input memory memory_context memory_controller memory_dialog metering navigation "
              "partner partner_reader reference_audio runtime session_runtime settings startup startup_settings "
              "storage tts_worker window",
}


def fetch(url, expected):
    path = CACHE / url.rsplit("/", 1)[1]
    if not path.exists():
        with urlopen(url, timeout=180) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(path.name)
        path.write_bytes(data)
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError(f"Cache digest mismatch: {path.name}")
    return path


def qt_sources():
    sources = {}
    for module, digest in SOURCE_HASHES.items():
        prefix = (f"official_releases/QtForPython/pyside6/PySide6-{QT}-src" if module == "pyside-setup"
                  else f"archive/qt/6.11/{QT}/submodules")
        url = f"https://download.qt.io/{prefix}/{module}-everywhere-src-{QT}.tar.xz"
        sources[module] = fetch(url, digest)
    return sources


def install_runtime(runtime, notices):
    with ZipFile(fetch(PYTHON, PY_SHA)) as archive:
        for filename in archive.namelist():
            if filename.endswith((".dll", ".pyd")) or filename in ("python314.zip", "pythonw.exe", "LICENSE.txt"):
                archive.extract(filename, runtime)
    (runtime / "python314._pth").write_text("python314.zip\n.\n", encoding="ascii")
    shutil.copyfile(runtime / "LICENSE.txt", notices / "Python.txt")
    packages = {p["name"]: p for p in tomllib.loads((ROOT / "uv.lock").read_text("utf8"))["package"]}
    files = set()
    versions = []
    for name in sorted(PACKAGES):
        package = packages[name]
        versions.append(name + " " + package["version"])
        wheel, = [w for w in package["wheels"] if w["url"].endswith(
            ("abi3-win_amd64.whl", "cp314-cp314-win_amd64.whl", "none-any.whl"))]
        with ZipFile(fetch(wheel["url"], wheel["hash"].removeprefix("sha256:"))) as archive:
            qt = name.startswith(("pyside6-", "shiboken"))
            if qt and package["version"] != QT:
                raise ValueError("Match Qt sources and third-party notices to the wheel version")
            for filename in archive.namelist():
                if filename in QT_FILES:
                    files.add(filename)
                    archive.extract(filename, runtime)
                elif not qt and ".dist-info/licenses/" in filename:
                    archive.extract(filename, notices)
                elif not qt and (filename.endswith((".py", ".pyd")) or filename == "certifi/cacert.pem"):
                    if "tests" not in Path(filename).parts:
                        archive.extract(filename, runtime)
    if files != QT_FILES:
        raise ValueError(QT_FILES - files)
    (notices / "versions.txt").write_text("Python 3.14.11\n" + "\n".join(versions) + "\n", encoding="utf8")


def application_files():
    yield Path("app/__init__.py")
    for package, names in MODULES.items():
        for name in ["__init__", *names.split()]:
            yield Path("app") / package / (name + ".py")
    for name in ("icon", "starlight"):
        yield Path(f"app/normal/lab_art/{name}.svg")


def copy_application(dest):
    for filename in application_files():
        data = (ROOT / filename).read_bytes()
        if filename.as_posix() == "app/services/character_profile_loader.py":
            # Legacy JSON is not shipped. Keep the loader's unused default neutral.
            data, count = re.subn(rb'(?m)^(DEFAULT_CHARACTER_PROFILE_PATH = .+ / )"[^"]+\.json"',
                                  rb'\1"character.json"', data)
            if count != 1:
                raise ValueError("Review the legacy profile default")
        for signature in ("C:\\Users\\", "C:/Users/", "assets/private/", "live2dcubismcore.min.js"):
            if signature.lower().encode() in data.lower():
                raise ValueError(f"Review non-public reference in {filename}")
        path = dest / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def make_launcher(stage):
    icon = stage.parent / "partner.ico"
    icon.write_bytes(windows_icon(ROOT / "app/normal/lab_art/icon.svg"))
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                    "/codepage:65001", "/reference:System.Windows.Forms.dll", f"/win32icon:{icon}",
                    f"/out:{stage / 'PuellaPartner.exe'}", str(ROOT / "scripts/PuellaPartner.cs")], check=True)


def build():
    CACHE.mkdir(parents=True, exist_ok=True)
    sources = qt_sources()
    with tempfile.TemporaryDirectory(dir=OUT) as tmp:
        stage = Path(tmp) / "PuellaPartner"
        notices = stage / "licenses"
        notices.mkdir(parents=True)
        install_runtime(stage / "runtime", notices)
        copy_application(stage / "runtime")
        make_launcher(stage)
        for name in ("README", "THIRD_PARTY"):
            shutil.copyfile(ROOT / f"docs/partner/{name}.txt", stage / f"{name}.txt")
        qt_notices(sources, notices)
        binary = Path(tmp) / f"{NAME}-windows-x64.zip"
        with ZipFile(binary, "w", ZIP_DEFLATED, compresslevel=7) as archive:
            for path in sorted(stage.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(stage.parent))
        source = Path(tmp) / f"{NAME}-qt-sources.zip"
        with ZipFile(source, "w") as archive:
            for path in sources.values():
                archive.write(path, path.name)
        checksums = []
        for path in (binary, source):
            checksums.append(hashlib.sha256(path.read_bytes()).hexdigest() + "  " + path.name)
            path.replace(OUT / path.name)
        (OUT / "SHA256SUMS.txt").write_text("\n".join(checksums) + "\n", encoding="ascii")
        print("\n".join(checksums))


if __name__ == "__main__":
    build()
