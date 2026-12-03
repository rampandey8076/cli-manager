<p align="center">
  <img src="assets/icons/logo.svg" alt="TermChat Logo" width="80" height="80" />
</p>

<h1 align="center">TermChat (<code>cli-manager</code>)</h1>

<p align="center">
  <strong>End-to-End Encrypted Developer &amp; Student Workspace — Chat, Voice Notes, Code, Diffs &amp; File Sharing Right Inside Your Terminal.</strong>
</p>

<p align="center">
  <code>ChaCha20-Poly1305</code> · <code>X25519</code> · <code>SQLite History &amp; Search</code> · <code>Voice Messages</code> · <code>Zero Accounts</code>
</p>

---

## ✨ Why TermChat?

Developers and students live inside the terminal—yet end up switching to heavy browser or desktop apps just to share a traceback, paste code, send a voice note, or discuss a project.

**TermChat (Team RAEV)** turns your terminal into a fast, Slack/Linear-inspired encrypted workspace that runs on **Linux, macOS, and Windows**:

- **100% End-to-End Encrypted**: Group messages use Scrypt + ChaCha20-Poly1305 with a per-server salt; private `@user` DMs use X25519 key exchange + ChaCha20-Poly1305; transport uses CA-verified `wss://` (with `certifi`) or TOFU-pinned LAN TLS.
- **Blind Relay + SQLite Persistence**: The server (`termchat_data.db`) only ever sees ciphertext—never keys or plaintext—and delivers missed group messages, voice notes, and offline DMs when teammates reconnect.
- **Voice Messages with Live Waveform & Scrubbing**: Record encrypted voice notes (`Ctrl+R` / `Mic`) with a live animated waveform, pause/resume from where you left off, `-10s` / `+10s` skip, rewind (`↺`), and a draggable seek bar.
- **Built for Developers & Students**: Inline Code Mode (`</>`), syntax-highlighted `diff` viewer, 1-click code copy (`📋`), `/git`, `/run`, `/watch`, `/clip`, `/export`, `/ai`, clickable `file:line` traceback previews, and auto-deleting `/secret` messages.
- **Anti-Impersonation & Host Controls**: 1-device-key-per-username lock (`1 pub = 1 name`), X25519 DH challenge handshake, 3-attempt password gate on join, and host `/lock-room`, `/approve`, `/kick`, `/ban`.
- **Desktop Notifications + Background Mode**: Native OS notifications (`notify-send`, macOS `osascript`, Windows Balloon/Toast) when you're in another window, plus `python termchat.py --notify` to stay alerted even after quitting the chat UI.

---

## 📁 Project Structure

| File / Folder | Purpose |
| :--- | :--- |
| **`termchat.py`** | Main launcher (`JoinApp` TUI, 3-attempt password verification, `--notify` background mode, and `server` / `public` host modes). |
| **`ui_client.py`** | Textual TUI workspace (channels, DMs, voice waveform player, Code Mode, WhatsApp-style emoji/reaction pickers, modals, and slash commands). |
| **`server.py`** | Blind WebSocket relay server with DH challenge auth, `pw_tag` check, anti-name-hopping lock, host moderation, and debounced SQLite writes. |
| **`crypto.py`** | Cryptographic primitives (`Scrypt`, `X25519`, `HKDF`, `ChaCha20-Poly1305`), `certifi` CA TLS context, and TOFU server fingerprint pinning. |
| **`db.py`** | Zero-dependency SQLite WAL storage for both server (`ServerDB`) and client (`ClientDB` with indexed full-text search). |
| **`voice.py`** | Cross-platform zero-pip-dependency audio recording & seekable playback (`pw-record`/`parecord`/`ffmpeg` on Linux, `sox`/`ffmpeg` on macOS, built-in `winmm.dll` & `winsound` on Windows). |
| **`notify.py`** | Cross-platform OS desktop notifications (Linux, macOS, Windows). |
| **`invite.py` & `tunnel.py`** | Short Base32 LAN invite codes and zero-config internet tunneling (`cloudflared` / `ssh`). |
| **`assets/icons/`** | Custom SVG icon pack and glyph manifest (`icons.json`). |
| **`Dockerfile` & `render.yaml`** | Container & Render deployment config for 24/7 cloud hosting. |

---

## 🚀 Quick Setup & Run

### Prerequisites
- **Python 3.10+** and **Git**

### 1. Clone & Install
```bash
git clone https://github.com/rampandey8076/cli-manager.git
cd cli-manager

python -m venv venv
# Linux / macOS:
source venv/bin/activate
# Windows (PowerShell):
# .\venv\Scripts\activate

pip install -r requirements.txt
```

### 2. Join Your Team Chat
```bash
python termchat.py
```
On the **Join Workspace** screen:
1. Enter your server address (`wss://...`, invite code, or `localhost`), your username, and the shared team password.
2. You have **up to 3 password attempts** before entering the chat.
3. Optional background desktop notifications after quitting chat:
   ```bash
   python termchat.py --notify
   ```

### 3. Host Your Own Relay Server (Optional)
```bash
# Host over LAN + free public internet tunnel:
python termchat.py server

# Host LAN-only:
python termchat.py server --lan
```

---

## ⌨️ Shortcuts & Slash Commands

### Keyboard Shortcuts
| Key | Action |
| :--- | :--- |
| **`Ctrl+K`** | Search all saved team & DM history (`SQLite` indexed) |
| **`Ctrl+R`** | Start / stop & send voice message |
| **`Ctrl+F`** | Open File & Folder Manager (`.zip` folders up to 2 MB) |
| **`Ctrl+T`** | Open Theme Picker (`vscode`, `github`, `midnight`, `dracula`, `nord`, `matrix`, `light`) |
| **`Ctrl+B`** | Toggle sidebar |
| **`Ctrl+L`** | Clear local chat view |
| **`F1` / `F2`** | About & Shortcuts / Verify X25519 Key Fingerprints |
| **`Tab`** | Autocomplete `@name`, `/command`, themes, and reactions |

### Developer & Student Commands
| Command | What It Does |
| :--- | :--- |
| **`@name message`** | Send an end-to-end encrypted private DM (queued offline if away) |
| **`/room <name>`** | Switch or create a channel (`#general`, `#bugs`, `#deploy`, `#random`) |
| **`/pin`** | Pin/unpin the latest message to the top `#pin-bar` |
| **`/git [diff\|log]`** | Share live `git status`, `git diff --stat`, or recent commits |
| **`/run <cmd>`** | Run a shell command and post its output as a code block |
| **`/watch <cmd>`** | Run tests/builds in the background and post `✔ PASSED` / `✖ FAILED` |
| **`/ai <question>`** | Ask AI about the latest code/error (`GEMINI_API_KEY`, `OPENAI_API_KEY`, or local Ollama) |
| **`/secret [sec] <text>`** | Send a masked `🔒 SECRET` that auto-deletes for everyone after `sec` seconds (default `60s`) |
| **`/clip [lang]`** | Paste code directly from your OS clipboard |
| **`/export`** | Export current channel history to Markdown (`.md`) in `~/TermChat_received` |
| **`/bug`, `/pr`, `/standup`, `/note`** | Structured templates for bug reports (auto-includes OS/Python/git branch), PRs, standups, and study notes |

---

## 🛡️ Security & Host Moderation

- **No Name-Hopping**: Each device key (`~/.termchat/identity_<name>.key`) is locked to one username (`1 pub = 1 name`), and every login proves possession of the private key via an X25519 Diffie-Hellman challenge.
- **Host Controls** (set `TERMCHAT_ADMIN_KEY=<secret>` on the server, then run `/admin <secret>` in chat):
  - `/lock-room` / `/unlock-room` — Stop new registrations once your team has joined
  - `/approve @name` — Allow a new teammate into a locked room
  - `/kick @name` / `/ban @name` — Immediately disconnect or ban an abusive user
- **Optional Server Env Vars**: `TERMCHAT_ACCESS_TOKEN`, `TERMCHAT_INVITE_ONLY=1`, `TERMCHAT_ALLOWED_USERS=ram,ekta,shadow,vedika`, `TERMCHAT_DATA=/var/data/termchat_data.json`.

---

## 👥 Built By
**Team RAEV** — Ram · Aradhya · Ekta · Vedika