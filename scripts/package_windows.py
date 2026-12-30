"""Build a portable x64 Windows copy from the local Python installation."""
from pathlib import Path
import sys
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
BASE = Path(sys.base_prefix)
SITE = Path(sys.prefix) / "Lib" / "site-packages"
PACKAGES = """blinker bottle cffi click clr clr_loader flask itsdangerous jinja2
markupsafe proxy_tools pycparser pythonnet pywebview typing_extensions webview werkzeug""".split()
OUT = ROOT / "Lords-of-War-Windows-x64.zip"

def add(archive, file, name):
    if file.is_file() and not file.is_symlink() and file.suffix.lower() not in (".pyc",".pdb",".env",".low",".sqlite3"):
        archive.write(file, "Lords of War/" + name.as_posix())

def build():
    if sys.platform != "win32" or sys.version_info[:2] != (3,11) or sys.maxsize < 2**32 or not (SITE/"webview").exists():
        raise SystemExit("Run with the project's Windows x64 Python 3.11 virtual environment.")
    with ZipFile(OUT,"w",ZIP_DEFLATED,compresslevel=5) as archive:
        for name in ("desktop.py","app.py","app_core.py"):
            add(archive,ROOT/name,Path(name))
        for folder,pattern in (("game","*.py"),("routes","*.py"),("helpers","*.py"),
                               ("json-data","*.json"),("static","*"),("templates","*.html")):
            for file in (ROOT/folder).rglob(pattern):
                add(archive,file,file.relative_to(ROOT))
        for file in BASE.iterdir():
            if file.name in ("python.exe","pythonw.exe","LICENSE.txt") or file.suffix==".dll":
                add(archive,file,Path("runtime")/file.name)
        for folder in ("Lib","DLLs"):
            for file in (BASE/folder).rglob("*"):
                if not set(file.relative_to(BASE).parts) & {"site-packages","__pycache__","test","tests","idlelib","ensurepip","turtledemo"}:
                    add(archive,file,Path("runtime")/file.relative_to(BASE))
        for entry in SITE.iterdir():
            key = entry.name.split("-")[0] if entry.name.endswith(".dist-info") else entry.stem
            if key.lower() not in PACKAGES and not entry.name.startswith("_cffi_backend."):
                continue
            for file in entry.rglob("*") if entry.is_dir() else [entry]:
                if "__pycache__" not in file.parts:
                    add(archive,file,Path("runtime/Lib/site-packages")/file.relative_to(SITE))
        archive.writestr("Lords of War/Play Lords of War.cmd",
            '@echo off\r\npushd "%~dp0"\r\nstart "" "runtime\\pythonw.exe" -E -s -B desktop.py\r\npopd\r\n')
        archive.writestr("Lords of War/Play in compatibility mode.cmd",
            '@echo off\r\npushd "%~dp0"\r\nstart "" "runtime\\pythonw.exe" -E -s -B desktop.py --compatibility\r\npopd\r\n')
        archive.writestr("Lords of War/Read me.txt",
            "Lords of War for Windows x64\r\n\r\nExtract the entire ZIP to a folder you can write to.\r\n"
            "Double-click Play Lords of War.cmd. Keep the files together.\r\n"
            "Python is bundled. The standard window uses Microsoft Edge WebView2 Runtime.\r\n"
            "If the window fails to open, try Play in compatibility mode.cmd. This uses Microsoft Edge\r\n"
            "in a dedicated app window with the same local campaigns.\r\n"
            "Campaigns and logs are stored in %LOCALAPPDATA%\\LoW.\r\n")
    print(OUT, OUT.stat().st_size)

if __name__=="__main__":
    build()
