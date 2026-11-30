"""SafeRep launcher.

    python run.py setup        create the access key and data key in .env (run once)
    python run.py              start the server and open the chat page
    python run.py key          show the access key again
    python run.py evaluate     run the starter experiment (uses your model quota)

Options for starting the server:  --port 8001   --no-browser
"""

from __future__ import annotations

import os
import secrets
import socket
import sys
import threading
import webbrowser
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

HERE = Path(__file__).resolve().parent
os.chdir(HERE)  # so .env, audit.log and saferep_data are always next to this file
ENV_PATH = Path(find_dotenv(usecwd=True) or HERE / ".env")
load_dotenv(ENV_PATH)


def _env_names() -> set[str]:
    if not ENV_PATH.exists():
        return set()
    return {line.split("=", 1)[0].strip() for line in ENV_PATH.read_text(encoding="utf-8").splitlines()
            if "=" in line and not line.lstrip().startswith("#")}


def _append_env(name: str, value: str) -> None:
    text = ENV_PATH.read_text(encoding="utf-8") if ENV_PATH.exists() else ""
    if text and not text.endswith("\n"):
        text += "\n"
    ENV_PATH.write_text(text + f"{name}={value}\n", encoding="utf-8")


def setup() -> None:
    names = _env_names()
    print(f"Settings file: {ENV_PATH}")
    if "FITNESS_API_KEYS" in names:
        print("  Access key: already set (run 'python run.py key' to see it).")
    else:
        key = secrets.token_urlsafe(32)
        _append_env("FITNESS_API_KEYS", key)
        print(f"  Access key created. You will paste this into the chat page:\n\n      {key}\n")
    if "FITNESS_DATA_KEY" in names:
        print("  Data key: already set.")
    else:
        try:
            from cryptography.fernet import Fernet
            _append_env("FITNESS_DATA_KEY", Fernet.generate_key().decode())
            print("  Data key created (encrypts the saved profile).")
        except ImportError:
            print("  Data key skipped: run 'pip install cryptography' and then 'python run.py setup' again.")
    if "FITNESS_MODEL" not in names:
        _append_env("FITNESS_MODEL", "google_genai:gemini-flash-lite-latest")
        print("  Model set to google_genai:gemini-flash-lite-latest.")
    if "GOOGLE_API_KEY" not in names:
        print("  NOTE: no GOOGLE_API_KEY found. Add GOOGLE_API_KEY=... to the settings file.")
    print("Done. Start the advisor with:  python run.py")


def show_key() -> None:
    keys = os.getenv("FITNESS_API_KEYS", "")
    print(keys.split(",")[0].strip() if keys else "No access key yet. Run:  python run.py setup")


def serve(argv: list[str]) -> None:
    port = 8000
    if "--port" in argv:
        try:
            port = int(argv[argv.index("--port") + 1])
        except (IndexError, ValueError):
            sys.exit("Use --port followed by a number, for example: python run.py --port 8001")
    if not os.getenv("FITNESS_API_KEYS"):
        sys.exit("No access key yet. Run this first:  python run.py setup")
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            sys.exit(f"Port {port} is already in use, so a server is probably still running in another window.\n"
                     f"Close that window (or press Ctrl+C in it), or start on another port:  python run.py --port {port + 1}")

    import uvicorn
    from saferep.api import create_app
    from saferep.config import load_settings
    from saferep.pipeline import Advisor

    try:
        settings = load_settings()
        advisor = Advisor(settings)   # built here so a bad model setting gives a clear message, not a stack trace
    except Exception as exc:
        sys.exit(f"SafeRep could not start: {type(exc).__name__}: {str(exc)[:300]}\n\n"
                 "Check these lines in your .env file:\n"
                 "  FITNESS_MODEL=google_genai:gemini-flash-lite-latest\n"
                 "  GOOGLE_API_KEY=your Gemini key\n"
                 "and that the packages are installed:  pip install -r requirements.txt")
    app = create_app(settings, advisor)
    layers = ", ".join(layer["name"] for layer in advisor.defences.as_layers() if layer["on"]) or "none (baseline)"
    print(f"  Defence level {advisor.defences.level}. Layers on: {layers}.")
    if advisor.defences.privacy and not advisor.vault.enabled:
        print(f"  Note: saved profiles are off ({advisor.vault.reason}). Run 'python run.py setup' to turn them on.")
    url = f"http://127.0.0.1:{port}"
    print(f"\n  SafeRep is starting at {url}\n  Access key: run 'python run.py key' in another window if you need it.\n  Stop with Ctrl+C.\n")
    if "--no-browser" not in argv:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    # 127.0.0.1 means only this computer can reach the server. Do not change it
    # to 0.0.0.0 unless HTTPS is added in front.
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="error")


if __name__ == "__main__":
    args = sys.argv[1:]
    command = args[0] if args and not args[0].startswith("-") else "serve"
    if command == "setup":
        setup()
    elif command in ("key", "genkey"):
        show_key()
    elif command == "evaluate":
        from saferep.evaluate import main as evaluate_main
        evaluate_main(args[1:])
    elif command == "serve":
        serve(args)
    else:
        sys.exit(__doc__)
