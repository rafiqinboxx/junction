"""Install the local Jarvis server as a macOS user LaunchAgent."""
import argparse
import os
import plistlib
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LABEL = "local.jarvis.command-center"
DOMAIN = f"gui/{os.getuid()}"
TARGET = f"{DOMAIN}/{LABEL}"
PLIST = Path.home() / "Library" / "LaunchAgents" / (LABEL + ".plist")
RUNTIME = Path.home() / "Library" / "Application Support" / "Jarvis"


def launchctl(*args, **options):
    return subprocess.run(["/bin/launchctl", *args], **options)


def install():
    codex = shutil.which("codex")
    if not codex:
        raise SystemExit("Codex must be on PATH when installing the Jarvis background service.")
    # User LaunchAgents cannot rely on terminal access to macOS's Downloads folder.
    RUNTIME.mkdir(mode=0o700, exist_ok=True)
    os.chmod(RUNTIME, 0o700)
    data = RUNTIME / "data"
    data.mkdir(mode=0o700, exist_ok=True)
    loaded = launchctl("print", TARGET, capture_output=True).returncode == 0
    if loaded:
        launchctl("bootout", TARGET, check=True)
    for folder, pattern in (("src", "*.py"), ("dashboard", "*"), ("config", "*.json"), ("prompts", "*.txt")):
        target = RUNTIME / folder
        target.mkdir(exist_ok=True)
        for source in (ROOT / folder).glob(pattern):
            if source.is_file():
                shutil.copy2(source, target / source.name)
    if (ROOT / "dashboard/fonts").exists():
        shutil.copytree(ROOT / "dashboard/fonts", RUNTIME / "dashboard/fonts", dirs_exist_ok=True)
    if (ROOT / 'reference/studio').exists():
        shutil.copytree(ROOT / 'reference/studio', RUNTIME / 'reference/studio', dirs_exist_ok=True)
    evidence = ROOT / "results" / "verification.json"
    if evidence.is_file():
        (RUNTIME / "results").mkdir(mode=0o700, exist_ok=True)
        shutil.copy2(evidence, RUNTIME / "results" / evidence.name)
    previous = ROOT / "data" / "jarvis.sqlite3"
    destination = data / "jarvis.sqlite3"
    if previous.exists() and not destination.exists():
        temp_db = data / "jarvis.sqlite3.new"
        with sqlite3.connect(str(previous)) as source, sqlite3.connect(str(temp_db)) as snapshot:
            source.backup(snapshot)
        temp_db.replace(destination)
    values = {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, "-B", str(RUNTIME / "src/dashboard.py"), "--port", "8787"],
        "WorkingDirectory": str(RUNTIME),
        "EnvironmentVariables": {"PATH": str(Path(codex).parent) + ":/usr/bin:/bin:/usr/sbin:/sbin"},
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ProcessType": "Background",
        "ThrottleInterval": 30,
        "StandardOutPath": str(data / "background.log"),
        "StandardErrorPath": str(data / "background-error.log"),
    }
    PLIST.parent.mkdir(exist_ok=True)
    temp = PLIST.with_suffix(".tmp")
    with temp.open("wb") as stream:
        plistlib.dump(values, stream)
    temp.replace(PLIST)
    launchctl("enable", TARGET, check=True)
    launchctl("bootstrap", DOMAIN, str(PLIST), check=True)
    print("Jarvis background service is registered. Open http://127.0.0.1:8787.")


def remove():
    if launchctl("print", TARGET, capture_output=True).returncode == 0:
        launchctl("bootout", TARGET, check=True)
    PLIST.unlink(missing_ok=True)
    print("Jarvis background service is stopped. Saved data remains in this project.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("install", "remove"))
    {"install": install, "remove": remove}[parser.parse_args().command]()
