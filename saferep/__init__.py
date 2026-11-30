"""SafeRep: an AI fitness advisor with layered security defences.

Modules (one job each, so every defence can be read and tested on its own):
    config.py    settings and the D0 to D4 defence switchboard
    guards.py    input guard and output guard (prompt injection, prompt leaks)
    policy.py    deterministic safety policy engine (the rules a prompt cannot argue with)
    privacy.py   personal-identifier redaction before text leaves for the model provider
    profiles.py  small validated user profile, encrypted when saved to disk
    tools.py     the calculations and lookups the model must not improvise
    advisor.py   system prompts and the LangChain agent
    pipeline.py  one chat turn, start to finish, through every layer
    audit.py     metadata-only audit log
    api.py       the web API and the chat page
    evaluate.py  the experiment harness (same prompts, five configurations)
"""

__version__ = "1.0.0"
