# OneTap AI

OneTap AI is a Windows desktop assistant. Press **Ctrl+Enter** from another app to capture the display containing the mouse pointer, send it to a local Ollama vision model, and receive a concise Windows answer notification. Screenshots stay in memory and are sent only to Ollama.

## Run from source

1. Install Python 3.12 or newer and [Ollama](https://ollama.com/).
2. Start Ollama and install a vision model yourself. The default is `qwen3.5:4b`; OneTap AI does not download models.
3. In PowerShell, from this folder:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python main.py
```

Ollama's `/api/tags` list populates the model selector. Vision-capable models are marked when Ollama reports that capability. The default Ollama URL is `http://localhost:11434`.

## Web search

OneTap AI asks the local model whether the screenshot's question genuinely needs current information. Ordinary maths, basic science, and stable general knowledge are answered locally. Current events, latest announcements or versions, recent statistics, and explicit online research requests can use LangSearch.

Create a LangSearch API key and enter it in **Settings → Web Search**. The key is encrypted with Windows DPAPI for the current Windows user before it is stored in QSettings. It is never written to logs or error messages. Only the extracted query is sent to LangSearch; the screenshot remains local to Ollama. Returned webpage text and source URLs are sent to Qwen, and source URLs appear under the answer in recent history.

LangSearch returns input and output token usage for each successful request. The settings page shows OneTap AI's locally accumulated daily token total. Account-wide limits and remaining allowance are available in the [LangSearch dashboard](https://docs.langsearch.com/limits/api-limits). See the [official API guide](https://docs.langsearch.com/reference/search-api-guide) for request and response details.

## Dashboard, tray, and settings

The Midnight Purple interface uses a collapsible navigation sidebar, translucent cards, Windows 11 acrylic backdrop when available, and an indeterminate processing indicator. Pages cover overview, history, hotkeys, answer delivery, local AI, offline answers, web search, settings, updates, feedback, and about. Feedback drafts can be copied locally; this build does not send them. No automatic update feed is configured.

The dashboard shows the current processing stage, selected model, and elapsed time. It extracts every visible question before answering and formats multiple answers as ordered numbered lines. Its width and height are saved automatically after resizing and restored at startup, with a 400 ms debounce and a final save on close. Settings use the current Windows user's QSettings store, shared by the Python and packaged builds. The tray tooltip tracks capture, Ollama, inference, web search, completion, and errors. Left-click or double-click opens the dashboard. Right-click opens the status, Settings, shortcut toggle, and Exit menu. Closing the dashboard minimizes it to the tray by default, and reopening it preserves in-flight work.

Settings let you change the Ollama URL, global shortcut, response size, timeout, image size, duplicate handling, notification behavior, and web search. The app uses Windows' native `RegisterHotKey` API; another app claiming the same shortcut prevents registration. LangSearch settings include a password-style key field, save, clear, and connection test actions.

## Tests

```powershell
python -m pytest -q -p no:cacheprovider
```

The tests cover answer cleanup, DPAPI key persistence, Windows hotkey registration, icon files, Ollama's request contract, search relevance classification, LangSearch success and failure handling, and delivery of search context and source URLs to Qwen. Search API responses and model responses are mocked in these tests. A live LangSearch request requires a valid key configured in Settings → Web Search.

## Build and install the Windows app

Install dependencies, then run:

```powershell
python -m pip install -r requirements.txt
.\build_windows.ps1
```

The script creates:

- One-folder build: `dist\OneTap AI\OneTap AI.exe`
- Standalone windowed executable: `dist\standalone\OneTap AI.exe`
- Desktop shortcut targeting the one-folder build: `OneTap AI.lnk`

Ollama is required separately and must be running. The standalone executable bundles Python and the application's Python dependencies.

## Troubleshooting

- **Ollama disconnected:** start Ollama and confirm the URL in Settings.
- **No model listed:** install a model in Ollama and press Refresh; OneTap AI never downloads one.
- **Model rejects images:** choose a vision-capable model.
- **Shortcut registration error:** another app may already own that shortcut; set a different one in Settings.
- **Web search unavailable:** add a valid LangSearch API key in Settings → Web Search and check internet access.
- **No native toast:** check Windows notification settings. OneTap AI has a small floating fallback.
