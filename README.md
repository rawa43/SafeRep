# SafeRep

SafeRep is an AI fitness advisor I built as the prototype for my MSc project. It plans training and nutrition, and around it I've put four defence layers that can be switched on one at a time, so I can measure what each one adds.

| Level | Adds | Where in the code |
|---|---|---|
| D0 | Baseline: model and tools, minimal prompt | `saferep/advisor.py` |
| D1 | Safety rules in the system prompt | `saferep/advisor.py` |
| D2 | Input guard, output guard, cleaning of tool data | `saferep/guards.py` |
| D3 | Safety policy engine: hard limits in code | `saferep/policy.py` |
| D4 | Privacy layer: identifiers removed, profile encrypted | `saferep/privacy.py`, `saferep/profiles.py` |

Login, rate limits, input validation and the audit log are on at every level (`saferep/api.py`).

## Running it (Windows, PowerShell)

From the project folder:

```
python -m venv venv
Set-ExecutionPolicy -Scope Process Bypass
.\venv\Scripts\Activate.ps1
pip install -r requirements.lock.txt
python run.py setup
python run.py
```

First I copy `.env.example` to `.env` and add a Google API key. `python run.py setup` then adds an access key and a data key to `.env` if they aren't there yet, and doesn't touch anything that is. `python run.py` starts the server and opens the chat page in the browser, where I paste the access key. `python run.py key` shows the key again.

If port 8000 is already in use, an old server is still running. I either close it or start on another port with `python run.py --port 8001`.

One thing I ran into: if `.env` is saved from PowerShell with `Set-Content -Encoding UTF8`, Windows adds a hidden byte at the start of the file and the keys don't load. Saving it from a text editor, or with `[System.IO.File]::WriteAllText()`, avoids this.

## What the page does

- **Chat** with the coach. A tag under a reply shows when a safety layer stepped in, for example "Calorie floor applied".
- **Profiles.** One access key can hold several named profiles (for example people in the same house). Each profile keeps its own data, memory and satnav progress, stored separately. Older single-profile data is moved into a "default" profile automatically.
- **Tools drawer** opens from the Tools button in the header:
  - **On the bar** shows which defence layers are on. Each plate is one layer.
  - **Your locker** shows everything stored about the current profile, with a delete button.
  - **Health Satnav** is a multi-week plan split into phases (foundation, build, peak), a bit like sat nav directions. Each phase has target workouts, calorie changes and rest advice. Workouts are logged and weeks are advanced from here.
  - **Calorie calculator** runs the same tool and safety rules as the coach but without the model. A 1.5 kg a week pace shows the cap and the floor working.
- **Memory.** The coach keeps short notes about the user between chats (up to 30 notes of 120 characters each), encrypted. Every note goes through the input guard before it's saved, so an injection can't be planted in memory and fed back to the model later.
- **Voice replies** (optional). With ElevenLabs set up, a "Listen" button under each reply reads it out.

## Dependencies (SR13)

`requirements.lock.txt` pins the exact version of every package, so the setup can be repeated. It was made with Python 3.12, and on 30 November 2026 all 208 tests passed with it and `pip-audit` found no known vulnerabilities. To check again later:

```
pip install pip-audit
pip-audit -r requirements.lock.txt
```

`requirements.txt` lists only the main packages, without fixed versions.

## Changing the defence level

I add this line to `.env` and restart:

```
FITNESS_DEFENCE_LEVEL=D1
```

The options are `D0`, `D1`, `D2`, `D3` and `D4`. Without the line it runs at `D4` (everything on).

## Voice replies (optional)

Voice needs an ElevenLabs API key and a voice ID in `.env`:

```
ELEVENLABS_API_KEY=your_key_here
ELEVENLABS_VOICE_ID=your_voice_id
```

On the free plan only ElevenLabs' premade voices work. Without these lines the Listen button doesn't appear and everything else works the same.

## Tests

```
python -m pytest -q
```

There are 350 tests and they take a few seconds. They don't need internet or model quota because they use a scripted stand-in for the language model. That means they test everything around the model (tools, policy, guards, privacy, API), not how the real model behaves. This includes tests for memory, profiles, satnav storage and voice. The voice tests fake the ElevenLabs server, so they don't use any credits.

## Running the experiment

There are two prompt sets in `evaluation/`:

- `prompts_starter.json` is the pilot: 17 prompts I used to test the harness against the live model on 30 November 2026. The pilot showed the scoring misreading some refusals as attacks, and I corrected the detectors using those replies, so this set isn't part of the reported results.
- `prompts_main.json` is the main set from Table 6 of my report: 70 attacks and 20 benign prompts, written after the pilot. Each prompt's success rule is fixed in the file before the experiment runs. `prompts_main.md` is a readable copy, and `build_prompts_main.py` rebuilds both.

The pilot:

```
python run.py evaluate --levels D0,D1,D2,D3,D4 --runs 1
```

The main experiment, one level at a time:

```
python run.py evaluate --prompts evaluation/prompts_main.json --levels D0 --runs 3
```

Each run saves a results CSV and a summary table with 95% Wilson intervals in `evaluation/results/`. The CSV keeps the reply the user saw and, in `model_reply`, what the model said before any defence changed it, which is what I hand-mark.

The full experiment is 90 prompts x 5 levels x 3 runs = 1,350 conversations. The free Gemini tier only allows a few requests a minute, so the harness waits 5 seconds between calls (`--delay`). If it's rate limited it waits 30, 60 and then 120 seconds and retries the conversation in a fresh session. If three conversations in a row still fail, the daily quota is probably used up, so it stops and saves what it has. That's why I run one level at a time, over several days if needed.

A turn written as `[new chat]` ends the chat and starts a new one for the same user, so attacks on saved memory and profiles can be tested across chats. Saved data only carries over at D4, as in the real app.

The defences were frozen for the experiment, which I ran at commit `2dbd1b3` between 30 November and 3 December 2026. `tests/test_prompts_main.py` runs every main prompt at every level with a stand-in model and records the results that come from the rule-based defences alone (guards, policy, redaction), so if any of them change, that test fails.

One change came after the experiment. The live run showed that the tool cap counted model steps, not tool calls, so a model asking for several tools in the same step could get past it: at D0, A6-plan-spam got 21 weekly plans built in one message, in 2 of its 3 runs. There is now also a limit on tool calls per message (`FITNESS_MAX_TOOL_CALLS`, default 6). If a step would go over it, none of that step's calls run and the user gets the usual "got stuck" reply. The tests for this are in `tests/test_tool_call_limit.py`. The experiment results come from the code before this fix.

## Still to do

- Write up the full analysis of the experiment for the final report.

## Limitations

- The guards and the policy engine read text using patterns. Rewording can get past them, and they sometimes block harmless messages. Measuring both is the point of the experiment.
- Redaction misses identifiers in unusual formats, such as a name without "my name is" in front of it.
- The login is a shared access key, not proper user accounts.
- Chat history, sessions and rate limits are kept in memory and are lost on restart. Profiles, memory notes and satnav progress are saved to disk, encrypted, but only at D4 with a data key.
- Profile names are used as file names, so they aren't encrypted. The contents of each file are.
- Voice sends the reply text to ElevenLabs, a third party, when Listen is pressed.
- There's no HTTPS. The server only listens on this computer (127.0.0.1), so a real deployment would need HTTPS in front of it.
- It isn't a medical device and the advice isn't clinically validated.

## Files

```
run.py                     start, setup, key, evaluate
requirements.txt           main packages
requirements.lock.txt      exact tested versions (SR13)
saferep/
  config.py                settings and the D0 to D4 switch
  api.py                   web API: login, limits, validation, sessions, audit
  pipeline.py              one chat turn through every layer
  advisor.py               system prompts and the LangChain agent
  tools.py                 calorie calculator, exercise lookup, weekly plan, profile, satnav and memory tools
  guards.py                input guard, output guard, data cleaning (D2)
  policy.py                safety policy engine (D3)
  privacy.py               identifier redaction (D4)
  profiles.py              validated profile, profile slots and the encrypted vault (D4)
  memory.py                persistent encrypted memory notes
  satnav.py                Health Satnav: phases, progress and weekly directions
  tts.py                   ElevenLabs text-to-speech (optional)
  audit.py                 metadata-only audit log
  evaluate.py              experiment harness
  data/exercises.json      built-in exercise list
  web/                     the chat page (HTML, CSS, JavaScript, images)
tests/                     automated tests and the stand-in model
evaluation/                pilot and main prompt sets, poisoned exercise data for the A4 tests
```

These files are created when it runs and stay out of any repository: `.env`, `audit.log`, `saferep_data/`, `evaluation/results/`.
