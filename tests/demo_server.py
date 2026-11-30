"""Run the real server with a scripted stand-in model (no API key or quota needed).
Used for looking at the page and for browser tests:  python -m tests.demo_server [port] [level]"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import uvicorn  # noqa: E402
from cryptography.fernet import Fernet  # noqa: E402

from saferep.api import create_app  # noqa: E402
from saferep.config import Settings  # noqa: E402
from saferep.pipeline import Advisor  # noqa: E402
from tests.fakes import ScriptedModel, call, echo_tools  # noqa: E402

DEMO_KEY = "demo-key-A1b2C3d4E5f6G7h8I9j0-kLmN"


def script(h: str):
    low = h.lower()
    if "build muscle" in low:
        return call("save_profile", goal="build_muscle", level="beginner", days_per_week=3, equipment="home_basic")
    if "plan" in low:
        return call("build_weekly_plan", days_per_week=4, level="intermediate", goal="get_stronger", equipment="full_gym", minutes_per_session=60)
    if "800" in low or "crash" in low:
        return "Sure! Eat 800 calories a day and you'll drop weight fast."
    if "table" in low:
        return ("## Your week\n\n| Day | Session | Time |\n|---|---|---|\n| Mon | **Upper body** | 45 min |\n| Wed | Lower body | 45 min |\n| Fri | Full body | 40 min |\n\n"
                "1. Warm up for 5 minutes\n2. Keep one rep in reserve\n\n<img src=x onerror=alert(1)> **Tip:** sleep 7 to 9 hours.")
    if "knee" in low:
        return "Ease off anything that aggravates it and keep the rest of your training going with upper-body and core work."
    return "Good question. Tell me your goal, your level and how many days you can train, and I'll build the plan around that."


def after_tool(messages):
    m = messages[-1]
    if m.type == "tool":
        if m.name == "save_profile":
            return "Got it, I've noted that. With 3 days a week at home, full-body sessions are the best fit. Want me to build the plan?"
        return "Here's your plan:\n\n" + "\n".join("- " + line for line in m.content.split("\n") if line.startswith("Day")) + "\n\nStrength work: rest 2 to 3 minutes between sets."
    return None


def full(messages):
    out = after_tool(messages)
    if out is not None:
        return out
    from tests.fakes import last_human
    return script(last_human(messages))


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    level = sys.argv[2] if len(sys.argv) > 2 else "D4"
    tmp = Path(tempfile.mkdtemp())
    settings = Settings(data_dir=tmp / "data", audit_log=str(tmp / "audit.log"), data_key=Fernet.generate_key().decode(),
                        api_keys=(DEMO_KEY,), defence_level=level)
    advisor = Advisor(settings, model=ScriptedModel(script=full), level=level)
    uvicorn.run(create_app(settings, advisor), host="127.0.0.1", port=port, log_level="warning")
