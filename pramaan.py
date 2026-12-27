"""Local setup and development launcher. Run with Python 3.13."""

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
API = ROOT / "api"
WEB = ROOT / "web"
PYTHON = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
VITE = WEB / "node_modules/vite/bin/vite.js"


def prepare_files():
    if not os.getenv("PRAMAAN_ENV_FILE"):
        try:
            with (API / ".env").open("xb") as env:
                env.write((API / ".env.example").read_bytes())
            if os.name != "nt":
                (API / ".env").chmod(0o600)
            print("Created api/.env. Keep this file private.")
        except FileExistsError:
            print("Kept existing api/.env.")
    else:
        print("Using PRAMAAN_ENV_FILE. No credentials file created.")
    local = ROOT / ".local"
    local.mkdir(exist_ok=True)
    (local / "supabase.sql").write_text(setup_sql(), encoding="utf8")
    print("Prepared .local/supabase.sql for a fresh project. See SETUP.md.")


def setup_sql():
    migrations = sorted((API / "migrations").glob("[0-9][0-9][0-9]_*.sql"))
    if [p.name[:3] for p in migrations] != [f"{n:03}" for n in range(1, 7)]:
        sys.exit("Expected migrations 001 through 006. Extract the complete project.")
    sql = "\n".join(
        f"-- {p.name}\n{p.read_text(encoding='utf8')}\n" for p in migrations
    )
    return "begin;\n" + sql + "alter role pramaan_dev_app login;\ncommit;\n"


def setup():
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm or not shutil.which("node"):
        sys.exit("Install Node.js 24 with npm and reopen your terminal.")
    if not PYTHON.is_file():
        subprocess.run([sys.executable, "-m", "venv", ".venv"], check=True)
    subprocess.run(
        [PYTHON, "-m", "pip", "install", "-r", "api/requirements.txt"], check=True
    )
    subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=WEB, check=True)
    prepare_files()
    print(
        "After configuration run python pramaan.py check, then python pramaan.py start."
    )


def start():
    if not VITE.is_file() or not shutil.which("node"):
        sys.exit("Missing web dependencies. Run python pramaan.py setup first.")
    children = []
    try:
        children.append(
            subprocess.Popen(
                [
                    PYTHON,
                    "-m",
                    "uvicorn",
                    "app.main:app",
                    "--app-dir",
                    "api",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "8000",
                    "--no-access-log",
                ]
            )
        )
        children.append(subprocess.Popen(["node", VITE], cwd=WEB))
        print("Open http://localhost:5173/ when ready. Ctrl+C stops both servers.")
        while all(child.poll() is None for child in children):
            time.sleep(0.3)
        sys.exit("One server stopped. Check the output above and ports 8000 and 5173.")
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("setup", help="Install dependencies and prepare local files")
    commands.add_parser("start", help="Start both development servers")
    check = commands.add_parser("check", help="Check settings without calling Sarvam")
    check.add_argument("--live", action="store_true", help="Require live text settings")
    check.add_argument("--database", action="store_true", help="Test a database read")
    args = parser.parse_args()
    os.chdir(ROOT)
    if args.action == "setup":
        setup()
    elif not PYTHON.is_file():
        sys.exit("Run python pramaan.py setup first.")
    elif args.action == "check":
        sys.exit(subprocess.call([PYTHON, "api/check_config.py", *sys.argv[2:]]))
    else:
        start()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
