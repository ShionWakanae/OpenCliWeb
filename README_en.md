<div align="center">
  <img src="res/logo.png" alt="OpenCliWeb" width="120" />
  <h1>OpenCliWeb · My Little Assistant</h1>
  <p><strong>Query any website with one natural-language question — an OpenCLI-powered personal assistant</strong></p>
  <p>
    <a href="README.md">简体中文</a> ·
    <a href="README_en.md"><strong>English</strong></a>
  </p>
  <p>
    <a href="https://img.shields.io/github/license/ShionWakanae/OpenCliWeb" target="_blank"><img src="https://img.shields.io/github/license/ShionWakanae/OpenCliWeb.svg" alt="MIT License" /></a>
    <a href="https://img.shields.io/github/stars/ShionWakanae/OpenCliWeb?style=social" target="_blank"><img src="https://img.shields.io/github/stars/ShionWakanae/OpenCliWeb?style=social" alt="Stars" /></a>
    <img src="https://img.shields.io/badge/Python-3.10-blue?logo=Python" alt="Python 3.10" />
    <img src="https://img.shields.io/badge/Node.js-21%2B-green?logo=Node.js" alt="Node.js 21+" />
    <img src="https://img.shields.io/badge/WebUI-NiceGUI-64b5cf" alt="NiceGUI" />
    <img src="https://img.shields.io/badge/LLM-OpenAI%20compatible-412991" alt="OpenAI compatible" />
    <img src="https://img.shields.io/badge/license-MIT-green" alt="MIT" />
  </p>
</div>

---

> Query websites through natural language, built on top of [OpenCLI](https://github.com/jackwener/opencli).
> Because it runs against **your own logged-in browser session**, it behaves more like a personal assistant than a public crawler.

## Table of Contents

- [What Is This](#what-is-this)
- [Key Features](#key-features)
- [How It Differs from Using OpenCLI Directly](#how-it-differs-from-using-opencli-directly)
- [Screenshots](#screenshots)
- [Requirements](#requirements)
- [Quick Start](#quick-start)
- [Usage](#usage)
- [How It Works](#how-it-works)
- [Configuration](#configuration)
- [Supported Sites](#supported-sites)
- [Project Structure](#project-structure)
- [Troubleshooting](#troubleshooting)
- [Video Demo](#video-demo)
- [Credits](#credits)
- [License](#license)
- [Contributing](#contributing)

## What Is This

OpenCliWeb is a web project that turns [OpenCLI](https://github.com/jackwener/opencli) into a conversational assistant.

OpenCLI itself ships a set of *site adapters* that expose websites such as Bilibili, Zhihu, 12306, arXiv and Ctrip as command-line interfaces. You just state what you want in plain language; this project lets an LLM work out which commands to call, in what order, and how to turn the results into a readable answer.

Two entry points, pick either:

- **CLI** — a single `python src/open_cli.py "your question"`, good for scripting and quick lookups.
- **WebUI** — a NiceGUI chat interface that shows the reasoning and tool-call trace, good for everyday use.

The WebUI interface is inherited from the author's other project, [Llamarkdown](https://github.com/ShionWakanae/Llamarkdown).

## Key Features

1. **The LLM plans the call sequence** — you never have to memorise each site's command syntax; the model looks up the help first, then executes.
2. **The execution trace is fully visible** — every `site_help` / `cmd_exec` call and its return value is expanded in the WebUI's "Execution process" panel.
3. **Zero learning curve** — you only ask a question; the agent handles the rest.
4. **Proactive site hints** — the home page shows every available site in a spiral of stars with its purpose; click one to fill the question box.
5. **Cached site descriptions** — on startup, a one-line purpose description is generated for each site and stored on disk, which measurably improves the model's site-selection accuracy.
6. **Automatic result slimming** — item trimming, noisy-field removal and per-site special cases keep token usage down.
7. **Online or local LLMs** — any OpenAI-compatible endpoint works, including llama.cpp and Ollama.
8. **Guardrails included** — duplicate-command blocking, tool-loop limits and timeouts prevent the model from spinning and burning tokens.

## How It Differs from Using OpenCLI Directly

**Versus typing OpenCLI commands yourself:**

1. The LLM decides which commands to call and in what order.
2. The WebUI shows the full trace of multiple chained commands.
3. You only need to state the question or the goal.
4. All operable sites and usage examples are surfaced proactively.
5. The site list and descriptions are cached, which improves query success rates.

**Versus driving OpenCLI from an agent via skills:**

1. The flow and data structures are simplified — it focuses on one target type: the *site*.
2. An online LLM can save you a lot of tokens.
3. A local LLM is easier to keep "on task" and to complete the job reliably.
4. Roughly the difference between a bicycle and a car: easier downhill, cheaper uphill.

## Screenshots

| Home screen (spiral site browser) | Chat and tool calls |
| --- | --- |
| ![Home screen](res/webui_0.png) | ![Chat interface](res/webui.png) |

![Execution trace and result](res/webui_1.png)

## Requirements

> ⚠️ **Windows only**. Command execution relies on Windows `cmd.exe` and does not work on macOS / Linux.

| Dependency | Requirement | Notes |
| --- | --- | --- |
| Operating system | Windows | Commands are hardcoded as `cmd /c`; other systems are unsupported |
| Node.js | ≥ 21.0.0 (or Bun ≥ 1.0) | Required by OpenCLI; the project only verifies that the `node` command is available |
| Python | 3.10 (the version the author has verified) | 3.11 and above are untested |
| Chrome / Chromium | A recent version | Must be logged into the target sites, with the OpenCLI Browser Bridge extension installed |
| OpenCLI | Latest | `npm install -g @jackwener/opencli` |
| LLM API | Any OpenAI-compatible endpoint | Hosted (OpenAI, etc.) or local (llama.cpp, Ollama, etc.) |

> See the official docs for the complete OpenCLI installation guide: [Installation](https://opencli.info/docs/guide/installation.html) ([中文](https://opencli.info/docs/zh/guide/installation.html)).

## Quick Start

### 1. Install OpenCLI

```powershell
npm install -g @jackwener/opencli
```

See the [OpenCLI installation guide](https://opencli.info/docs/guide/installation.html) for browser extension setup and full details. Then check the installation with:

```powershell
opencli doctor
```

The project also runs a check once at startup.

### 2. Clone the repository and install dependencies

```powershell
git clone https://github.com/ShionWakanae/OpenCliWeb.git
cd OpenCliWeb
python -m venv venv
.\venv\scripts\activate
pip install -r requirements.txt
```

### 3. Configure environment variables

```powershell
copy .env_sample .env      # Windows
```

Edit `.env` and fill in at least `STORAGE_SECRET`, `LLM_API_BASE`, `LLM_API_KEY` and `LLM_MODEL` — startup fails immediately if any of them is missing. `HOST` defaults to `127.0.0.1`, so `WEBUI_USERNAME` / `WEBUI_PASSWORD` may be left empty for local-only access; they are required if you bind to a non-loopback address. See [Configuration](#configuration) for details.

### 4. Run it

> ⚠️ Always run from the **project root**. The code uses relative paths to read `data/` and `src/ui/`, so running from a subdirectory breaks the site cache and static assets.

CLI mode:

```powershell
python .\src\open_cli.py "the 5 hottest videos on Bilibili"
```

WebUI mode:

```powershell
python .\src\open_web.py
```

Then open <http://127.0.0.1:7860/> in your browser and sign in with the username and password from `.env`.

The repository also ships convenience scripts that activate the virtual environment for you:

```powershell
.\run_cli.ps1        # CLI
.\run_webui.ps1      # WebUI
```

## Usage

### CLI mode

```powershell
python .\src\open_cli.py "your question" [--Think] [--Verbose]
```

| Flag | Purpose |
| --- | --- |
| `--Think` | Enable reasoning mode — the model's thinking is streamed separately; when off, the model is asked to disable thinking |
| `--Verbose` | Verbose logs: model name, tool calls, timings, token statistics |

The terminal prints, in order: your question → the tool-call trace → the final answer → timing breakdown (Retrieval / Answers / Total) → token counts and generation speed.

### WebUI mode

| Feature | Notes |
| --- | --- |
| Login page | Uses `WEBUI_USERNAME` / `WEBUI_PASSWORD` from `.env` |
| Spiral home screen | Every star is an available site; hover for its purpose, click to fill the question box |
| Quick questions | A row of example questions across the top, one click to send |
| Reasoning toggle | The "推理" switch in the top-right, equivalent to `--Think` on the CLI |
| Execution trace panel | The "执行过程" expander next to each answer shows live model stages, tool calls and their outputs |
| Answer rendering | Markdown with MathJax formula support |
| Session management | The menu can clear the conversation or log out; chat history is stored per user in NiceGUI storage and survives a refresh |
| Status readout | Each answer footer shows the model name, elapsed time, a speed indicator and a timestamp |

## How It Works

```
User question
   │
   ▼
┌───────────────┐   System prompt carries the site list + tool schemas
│ ① LLM plans  │   site_help / cmd_exec
└───────┬───────┘
        │  Match the intent to the closest site
        ▼
┌───────────────┐   opencli <site> --help
│ site_help(site)│  → every command and parameter of that site
└───────┬───────┘
        │  ② Assemble the full command string
        │     (no opencli / cmd / -f prefix)
        ▼
┌───────────────┐   opencli <site> <cmd> ... -f yaml
│ cmd_exec(cmd)  │  → real data (parsed as JSON / YAML)
└───────┬───────┘
        │  ③ Clean the result: trim items, drop noisy
        │     fields, apply per-site special cases
        ▼
┌───────────────┐   Render a Markdown answer in LANGUAGE
│  Compose answer│
└───────────────┘
```

**The two tools**

- `site_help(site)` — lists every available command and parameter of a single site.
- `cmd_exec(full_cmd, result_trim?)` — executes one complete site command.

**Key design points**

- **Duplicate-command blocking** — re-running an identical command is rejected with a hint, so the model cannot spin on the same call.
- **Loop protection** — more than 5 calls with the same tool and arguments, or more than 99 rounds in total, aborts the run and tells the user.
- **Result trimming** — the command's own `--limit` is preferred; when the command does not support it, `result_trim` truncates the returned items.
- **Field slimming** — fields such as `image_url`, `browser`, `domain` and `access` are stripped automatically to save tokens.
- **Per-site special cases** — toutiao URLs are cleaned of query parameters; the 12306 "seat still available" field is removed so the model cannot misread it.
- **Two tool-call formats** — standard function calling is supported, and so is the XML-style tool call that some models emit directly.
- **Site list cache** — the site list comes from `opencli --help`; at startup a one-line purpose description is generated for each site and cached in `data/sites_metadata.json`, and only changed entries are refreshed afterwards.
- **Failure detection via the JSON envelope** — since opencli 2.x, a failing command returns a JSON error envelope `{"ok":false,"error":{code,message,exitCode,hint}}` regardless of the requested `-f` format, and it is printed on **stdout** while stderr stays empty. The project therefore judges success/failure from the JSON structure first, then converts the failure into human-readable text (`opencli error [code]: message` + `hint: ...`) instead of handing raw JSON to the model. See `src/utils/opencli_envelope.py`.

## Configuration

Configure everything in `.env`; see [`.env_sample`](.env_sample) for a complete template.

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `STORAGE_SECRET` | ✅ | — | NiceGUI session storage secret — any fixed string |
| `LLM_API_BASE` | ✅ | — | OpenAI-compatible API base URL, e.g. `https://api.openai.com/v1` or a local `http://127.0.0.1:8080/v1` |
| `LLM_API_KEY` | ✅ | — | API key |
| `LLM_MODEL` | ✅ | — | Model name, e.g. `gpt-4.1-mini`; must support function calling |
| `WEBUI_USERNAME` | conditional | — | WebUI login username; may be empty for localhost-only binding |
| `WEBUI_PASSWORD` | conditional | — | WebUI login password; same as above |
| `HOST` | | `127.0.0.1` | WebUI bind address; `WEBUI_USERNAME` / `WEBUI_PASSWORD` are required for non-loopback binding |
| `PORT` | | `7860` | WebUI port |
| `LANGUAGE` | | `简体中文` | Language used for answers — set `English` for English output |
| `LLM_CONTEXT_PROBE` | | `auto` | Probe the server context window at startup; `off` skips probing and uses the value below |
| `LLM_CONTEXT_WINDOW` | | `65536` | Context window in tokens; used when probing fails or is disabled |

At startup (both Web and CLI), the app probes the server context window once and caches it. It is logged together with the LLM endpoint on a single line:

```
[Service] LLM: http://127.0.0.1:8080/v1 | ctx 32768 (probed:/props)
[Service] LLM: http://127.0.0.1:8080/v1 | ctx 65536 (fallback)
[Service] LLM: http://127.0.0.1:8080/v1 | ctx 9500 (configured)
```

The tag is `probed:/xxx` with the source endpoint on success, `fallback` when probing fails and the configured value is used, or `configured` when probing is disabled.

Probing covers common llama.cpp, Strata, vLLM and Ollama endpoints; hosted LLMs that expose no such metadata simply fall back without affecting startup.

### Context budget

Only two settings are needed: whether to probe (`LLM_CONTEXT_PROBE`) and the window size (`LLM_CONTEXT_WINDOW`). Every other budget value is derived from the window: output reserve = 1/10 of the window (clamped to 2000–5000 tokens), input budget = window − output reserve − safety margin (1/32 of the window, at least 1024). A server-reported output limit takes precedence when available.

Before a tool result is added to the conversation, its projected size is estimated. Below 95% of the input budget it is included normally — there is no intermediate warning tier. At 95% the result is omitted, and the hint depends on the size of that single result: if it exceeds 2500 characters the model is told to narrow the query or use `--limit` (which genuinely helps here); otherwise it is asked to answer immediately from data already collected (the conversation itself is full, so narrowing one query would not help). Both hints share one counter; after two notices, further tool calls force a final round.

The hint explicitly says the query *did* return data that was omitted for capacity reasons, so the model does not mistake it for an empty result. Repeating the same tool with the same arguments 5 times, or reaching the 99-round cap, also produces a final answer instead of silently stopping.

## Supported Sites

The site list is defined by OpenCLI and changes with upstream releases; it currently holds around 160 sites. Here are common examples grouped by purpose:

| Category | Examples |
| --- | --- |
| Social / Communities | bilibili, weibo, zhihu, xiaohongshu, reddit, v2ex, tieba, hupu, jike, linux-do |
| Video / Audio | youtube, douyin, tiktok, spotify, suno, apple-podcasts, wechat-channels |
| News / Finance | toutiao, 36kr, sinafinance, eastmoney, reuters, bbc, bloomberg, xueqiu |
| Academic / Papers | arxiv, dblp, pubmed, openalex, semanticscholar, cnki, wanfang, paperreview |
| Tech / Development | github, gitee, stackoverflow, npm, pypi, dockerhub, maven, mdn, nvd, endoflife |
| Life / Services | ctrip, 12306, dianping, taobao, jd, 1688, guazi, douban, imdb, dictionary |
| Jobs / Careers | 51job, boss, linkedin, linkedin-learning, upwork |
| Tools / Misc | wikipedia, wikidata, google, duckduckgo, yahoo, producthunt, steam, chess |

To see the full list:

```powershell
opencli list          # every site and command
opencli list -f yaml  # YAML output
```

The cached sites and their descriptions live in `data/sites_metadata.json`.

## Project Structure

Core code lives in `src/`, runtime site metadata is stored in `data/`, and images are in `res/`.

## Troubleshooting

**`node.js check failed` at startup**
Node.js is missing or not on `PATH`. Install Node.js ≥ 21.0.0 and open a new terminal.

**`opencli check failed` at startup**
OpenCLI is not installed. Run `npm install -g @jackwener/opencli` and confirm with `opencli --version`.

**`opencli doctor validation failed` at startup**
Not all three `opencli doctor` checks passed. Work through them one by one:

- `Daemon: running` — the local daemon is down. Any opencli browser command starts it automatically; `opencli daemon status` shows its state.
- `Extension: connected` — the browser extension is not connected. Confirm Chrome is running with the Browser Bridge extension enabled.
- `Connectivity: connected` — the target site is unreachable. Confirm you are logged into that site in Chrome.
- `Browser profile "xxx" is not connected` — the project automatically tries `opencli profile use xxx` and retries; you can also run it manually.

For OpenCLI-specific issues, see the [official troubleshooting guide](https://opencli.info/docs/guide/troubleshooting.html).

**The first query is very slow**
On the first run, a one-line purpose description is generated for every site (the LLM reverse-engineers it from the site's help output) and written to `data/sites_metadata.json`. After that only changed entries are refreshed, so subsequent runs are fast.

**A site description is wrong / I want to rebuild the cache**
Delete `data/sites_metadata.json` and restart — it is rebuilt automatically. You can also edit the `desc` field by hand.

**The WebUI says "wrong username or password"**
If `HOST` is not `127.0.0.1` / `localhost` / `::1`, you must set `WEBUI_USERNAME` and `WEBUI_PASSWORD` in `.env` and enter them at login. For localhost-only binding they can be left empty.

**The port is already in use**
Change `PORT` in `.env`.

**A local model returns a 400 / parameter error**
The project adds llama.cpp-style extension fields (`enable_thinking`, `reasoning_strength`) to the request body. Some OpenAI-compatible endpoints reject them — try removing them from `extra_body` in `src/opencli/IntelligentAgent.py`.

**PowerShell: "cannot load Activate.ps1"**
This is an execution-policy restriction. Run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` and try again.

**Must I run from the project root?**
Yes. The code reads `data/` and `src/ui/` through relative paths, so running from a subdirectory breaks the site cache and static assets.

**How do I get English answers?**
Set `LANGUAGE=English` in `.env`.

## Video Demo

Click to open the video on Bilibili:

[![WebUI](https://i2.hdslb.com/bfs/archive/3b9b9e079c254a26c2759f86028e926d5ea981cf.jpg@308w_174h)](https://www.bilibili.com/video/BV1DNG86eEr3)

## Credits

- [OpenCLI](https://github.com/jackwener/opencli) — provides the underlying site adapters and the browser bridge (Apache-2.0 licensed).
- [Llamarkdown](https://github.com/ShionWakanae/Llamarkdown) — source of the WebUI interface.
- [NiceGUI](https://github.com/zauberzeug/nicegui) — the web framework.

Author:

[![CSDN](https://img.shields.io/badge/若苗瞬-CSDN-blue)](https://blog.csdn.net/ddrfan?type=blog)
[![Bilibili](https://img.shields.io/badge/欢迎-bilibili-red?style=flat&logo=youtube)](https://space.bilibili.com/688222797)

## License

[![license](https://img.shields.io/github/license/ShionWakanae/OpenCliWeb.svg "MIT license")](LICENSE)

This project is open-sourced under the MIT license. You are free to use, modify and distribute the code as long as you comply with the license terms.

## Contributing

Issues and pull requests are welcome.

- Please read the [How It Works](#how-it-works) section first so you know how the current implementation works.
- After your change, make sure both the CLI and the WebUI still run.
- Documentation changes should update `README.md` and `README_en.md` together so both versions stay in sync.
