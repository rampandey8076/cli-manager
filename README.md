<!-- ==================== HEADER ==================== -->
<p align="center">
  <img src="assets/icons/logo.svg" alt="TermChat logo" width="96" />
</p>

<h1 align="center">TermChat</h1>

<h3 align="center">Your terminal. Your team. Your workspace.</h3>

<p align="center">
  An end-to-end encrypted collaboration workspace that runs inside your terminal.<br />
  <strong>Chat · Voice · Code · Files · Developer tools</strong>
</p>

<p align="center">
  <a href="https://cli-showcase.netlify.app/"><img src="https://img.shields.io/badge/Explore-Live%20Showcase-6366f1?style=for-the-badge&logo=netlify&logoColor=white" alt="Live Showcase" /></a>
  <a href="https://github.com/rampandey8076/cli-manager"><img src="https://img.shields.io/badge/GitHub-Repository-181717?style=for-the-badge&logo=github" alt="GitHub Repository" /></a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-64748b?style=flat-square" alt="Cross platform" />
  <img src="https://img.shields.io/badge/Database-SQLite-003B57?style=flat-square&logo=sqlite" alt="SQLite" />
  <img src="https://img.shields.io/badge/UI-Textual-18181b?style=flat-square&logo=gnometerminal" alt="Terminal UI" />
  <img src="https://img.shields.io/badge/Security-E2E%20Encrypted-16a34a?style=flat-square&logo=letsencrypt" alt="End-to-end encrypted" />
</p>

<p align="center">
  <a href="#-why-termchat">Why</a> ·
  <a href="#-screenshots">Screenshots</a> ·
  <a href="#-features">Features</a> ·
  <a href="#-quick-start">Quick start</a> ·
  <a href="#-host-your-own-server">Host a server</a> ·
  <a href="#-how-it-works">How it works</a> ·
  <a href="#-security">Security</a> ·
  <a href="#-team-raev">Team</a>
</p>

<p align="center">
  <img src="assets/images/app-welcome.webp" alt="TermChat main screen with channels, teammates and the input bar" width="92%" />
</p>

---

## 💡 Why TermChat

Developers keep jumping between a terminal, a browser, a chat app, an editor and a file manager just to work with a team. TermChat puts the team conversation where the work already happens.

| Today | With TermChat |
|---|---|
| Messages sit on a company's server | Messages are encrypted on your device before they leave it |
| Everyone needs an account to join | Join with an invite code or server address. **Zero accounts** |
| Code, files and chat live in different apps | Chat, code, files, voice and Git in one terminal window |
| Needs internet for everything | Run it on your local network with `--lan` |

Built by **Team RAEV**.

---

## 📸 Screenshots

<table>
  <tr>
    <td width="50%" align="center">
      <img src="assets/images/app-join.webp" alt="Join screen" /><br />
      <sub><b>1. Join a workspace.</b> Invite code or server address, display name and team password. No account needed.</sub>
    </td>
    <td width="50%" align="center">
      <img src="assets/images/app-welcome.webp" alt="Welcome screen" /><br />
      <sub><b>2. Your first screen.</b> Channels, teammates, encryption details and shortcuts at a glance.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="assets/images/app-code.webp" alt="Code snippet in #bugs" /><br />
      <sub><b>3. Share code.</b> Syntax-highlighted snippets with line numbers and a Copy action.</sub>
    </td>
    <td width="50%" align="center">
      <img src="assets/images/app-reply.webp" alt="Reply and private message" /><br />
      <sub><b>4. Reply and private messages.</b> Quoted replies, PRIVATE tags and a NEW marker for unread messages.</sub>
    </td>
  </tr>
</table>

<p align="center">
  <a href="https://cli-showcase.netlify.app/"><strong>▶ Open the interactive showcase</strong></a>
</p>

---

## 🚀 Features

### 🔐 Secure communication

- End-to-end encrypted group and private messaging
- ChaCha20-Poly1305 authenticated encryption
- X25519 key exchange
- Scrypt and HKDF key derivation
- TLS-protected WebSocket (WSS) connections
- TLS fingerprint pinning for LAN connections

### 💬 Real-time messaging

- Group conversations in multiple channels
- Private messages with `@username`
- Offline message queuing and delivery
- Reactions and message pinning
- Local chat history in SQLite, with full-text search

### 🎙️ Voice messages

- Record and send voice notes with an animated waveform
- Pause and resume while recording
- Seekable playback with rewind, fast-forward and a draggable timeline
- Works on Windows, Linux and macOS

### 🧑‍💻 Developer workspace

| Tool | What it does |
|---|---|
| **Inline code mode** | Share code in a dedicated editor with syntax highlighting |
| **Diff viewer** | View syntax-highlighted Git diffs |
| **Git integration** | Share status, changes and commits |
| **Command runner** | Run a command and share its output |
| **Background watcher** | Monitor tests and builds |
| **Clipboard sharing** | Send clipboard content in one command |
| **AI assistant** | Ask about code and errors |
| **Traceback preview** | Jump through clickable `file:line` references |

### 📁 File management

- Integrated file manager and folder manager
- ZIP folder sharing (up to 2 MB)
- Markdown conversation export
- Auto-deleting secret messages

### 🛡️ Workspace administration

- Device-key-based username binding
- X25519 challenge-response authentication
- Password-protected workspace access
- Room locking and unlocking
- User approval, kicking and banning
- Host-controlled permissions

### 🔔 Desktop notifications

- Linux, macOS and Windows notifications
- Optional background notification mode

### 🎨 Interface

- Command palette (`Ctrl+P`) for every action
- 7 developer themes (`Ctrl+T`)
- Keyboard-first design with mouse support

---

## ⚡ Quick start

**You need:** Python 3.10 or newer and Git.

```bash
# 1. Clone
git clone https://github.com/rampandey8076/cli-manager.git
cd cli-manager

# 2. Create a virtual environment
python -m venv venv
```

Activate it:

| macOS / Linux | Windows PowerShell |
|---|---|
| `source venv/bin/activate` | `.\venv\Scripts\Activate.ps1` |

```bash
# 3. Install dependencies
pip install -r requirements.txt

# 4. Launch
python termchat.py
```

**Join a workspace**

1. Enter the server address, invite code or `localhost` address.
2. Choose a display name.
3. Enter the shared team password.
4. Complete authentication and start chatting.

> **Tip:** run `python termchat.py --notify` to get desktop notifications while TermChat is in the background.

---

## 🌍 Host your own server

You can run your own relay server.

| Mode | Command | Use it when |
|---|---|---|
| Public internet and LAN | `python termchat.py server` | Your team is in different places |
| LAN only | `python termchat.py server --lan` | Everyone is on the same Wi-Fi |
| Cloud | Docker or [Render](https://render.com) (`render.yaml` included) | You want the relay online all the time |

**Admin access**

Set the key on the server:

```bash
export TERMCHAT_ADMIN_KEY=your_secret_key
```

Then authenticate inside the workspace:

```text
/admin your_secret_key
```

> ⚠️ **Never commit** admin keys, passwords, API keys or private key material to Git.

---

## ⌨️ Keyboard shortcuts

| Shortcut | Action |
|---|---|
| <kbd>Ctrl</kbd> + <kbd>P</kbd> | Command palette |
| <kbd>Ctrl</kbd> + <kbd>K</kbd> | Search saved chat history |
| <kbd>Ctrl</kbd> + <kbd>R</kbd> | Record and send a voice message |
| <kbd>Ctrl</kbd> + <kbd>F</kbd> | Open the file manager |
| <kbd>Ctrl</kbd> + <kbd>T</kbd> | Open the theme picker |
| <kbd>Ctrl</kbd> + <kbd>B</kbd> | Toggle the sidebar |
| <kbd>Ctrl</kbd> + <kbd>L</kbd> | Clear the local chat view |
| <kbd>F1</kbd> | About and keyboard shortcuts |
| <kbd>F2</kbd> | Verify X25519 fingerprints |
| <kbd>Tab</kbd> | Autocomplete commands and usernames |

## 💻 Commands

| Command | Description |
|---|---|
| `@username message` | Send a private message |
| `/room <name>` | Switch to or create a channel |
| `/pin` | Pin or unpin the latest message |
| `/git` | Share Git information |
| `/run <cmd>` | Run a command and share the output |
| `/watch <cmd>` | Monitor tests and builds |
| `/ai <question>` | Ask the AI assistant about code or errors |
| `/secret <sec> <text>` | Send an auto-deleting secret |
| `/clip` | Share clipboard content |
| `/export` | Export channel history |

<details>
<summary><b>More commands</b></summary>

| Command | Description |
|---|---|
| `/git diff` | Share Git changes |
| `/git log` | Share recent commits |
| `/bug` | Generate a bug report |
| `/pr` | Generate a pull-request template |
| `/standup` | Generate a standup template |
| `/note` | Generate a study-note template |
| `/admin <key>` | Authenticate as server admin |

</details>

---

## 🏗️ How it works

TermChat uses a client-server design. The relay server routes and stores **encrypted payloads**, and each client encrypts and decrypts locally.

```mermaid
sequenceDiagram
    participant A as Client A
    participant R as Relay server
    participant B as Client B
    A->>A: 1. Write and encrypt the message
    A->>R: 2. Send encrypted payload (WSS / TLS)
    R->>R: 3. Route it and queue it if B is offline
    R->>B: 4. Deliver encrypted payload (WSS / TLS)
    B->>B: 5. Decrypt locally
```

| Part | Responsibility |
|---|---|
| **Client** | Terminal UI, messaging, voice, files, encryption, decryption and local history |
| **Relay server** | WebSocket communication, authentication, message routing, offline queue and SQLite persistence |

> The security guarantees depend on the key management, authentication and message-handling protocols as implemented.

---

## 🧰 Technology stack

| Category | Technology |
|---|---|
| Language | Python 3.10+ |
| Terminal UI | Textual |
| Communication | WebSockets |
| Encryption | ChaCha20-Poly1305 |
| Key exchange | X25519 |
| Key derivation | Scrypt, HKDF |
| Database | SQLite |
| Network security | TLS, WSS |
| Deployment | Docker, Render |
| Tunneling | Cloudflared, SSH |
| AI integration | OpenAI API, Gemini API, Ollama |

---

## 📁 Project structure

<details>
<summary><b>Show the file tree</b></summary>

```text
cli-manager/
├── assets/
│   ├── icons/            # SVG icons and icons.json
│   └── images/           # Screenshots and wallpapers
├── website/              # Showcase website
├── termchat.py           # Launcher, authentication and host modes
├── ui_client.py          # Terminal interface, messaging, voice and commands
├── server.py             # WebSocket relay and server-side authentication
├── crypto.py             # Encryption, key exchange and TLS configuration
├── db.py                 # SQLite persistence and history search
├── voice.py              # Audio recording and playback
├── notify.py             # Desktop notifications
├── invite.py             # LAN invitation generation
├── tunnel.py             # Remote connectivity and tunneling
├── Dockerfile
├── render.yaml
├── requirements.txt
└── README.md
```

</details>

| Module | Responsibility |
|---|---|
| `termchat.py` | Main launcher, authentication and host modes |
| `ui_client.py` | Terminal interface, messaging, voice and commands |
| `server.py` | WebSocket relay and server-side authentication |
| `crypto.py` | Encryption, key exchange and TLS configuration |
| `db.py` | SQLite persistence and history search |
| `voice.py` | Audio recording and playback |
| `notify.py` | Desktop notifications |
| `invite.py` | LAN invitation generation |
| `tunnel.py` | Remote connectivity and tunneling |

---

## 🔐 Security

**Technologies used**

- ChaCha20-Poly1305 authenticated encryption
- X25519 key exchange
- Scrypt password-based key derivation and HKDF
- TLS-protected WebSocket connections
- Device identity verification and TLS fingerprint pinning

**Things any end-to-end system has to get right**

- Secure key generation and storage
- Authentication and authorization
- Protection against replay attacks
- Nonce management
- Key rotation and revocation
- Handling of offline messages
- Metadata exposure
- Compromise of a user's own device

> **Note:** Using strong algorithms does not by itself mean an implementation has been independently audited or is safe from every attack. A security audit and protocol documentation are on the roadmap.

---

## 🗺️ Roadmap

- [ ] More terminal themes and customization
- [ ] Richer code syntax highlighting
- [ ] Better file-sharing experience
- [ ] Improved message search and filtering
- [ ] Expanded AI integrations
- [ ] Better voice communication
- [ ] Automated testing and CI/CD
- [ ] Security audit and protocol documentation
- [ ] More detailed installation guides

---

## 👥 Team RAEV

Built with collaboration, creativity and a passion for solving real-world problems.

| Ram | Aaradhya | Ekta | Vedika |
|:---:|:---:|:---:|:---:|

---

## ❤️ Acknowledgements

Thanks to the open-source community and the developers behind the tools that make terminal workflows so powerful.

---

<p align="center">
  <strong>One terminal. One workspace. Secure collaboration.</strong>
</p>

<p align="center">
  <a href="https://cli-showcase.netlify.app/"><img src="https://img.shields.io/badge/Explore-Live%20Showcase-6366f1?style=for-the-badge&logo=netlify" alt="Live Showcase" /></a>
  <a href="https://github.com/rampandey8076/cli-manager"><img src="https://img.shields.io/badge/Star-GitHub%20Repository-181717?style=for-the-badge&logo=github" alt="Star on GitHub" /></a>
</p>

<p align="center">Made with ❤️ by <strong>Team RAEV</strong></p>
