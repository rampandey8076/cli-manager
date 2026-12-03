&#x20;\<p align="center">
&#x20; \<img src="assets/icons/logo.svg" alt="TermChat Logo" width="90" height="90" />
\</p>

\<h1 align="center">TermChat\</h1>

\<p align="center">
&#x20; \<strong>An End-to-End Encrypted Collaboration Workspace Built Inside Your Terminal.\</strong>
\</p>

\<p align="center">
&#x20; Chat · Voice Messages · Code Sharing · File Transfer · Developer Tools
\</p>

\<p align="center">   \<a href="[https://cli-showcase.netlify.app/](https://cli-showcase.netlify.app/)">     \<strong>🌐 Explore Live Showcase\</strong>   \</a>   \&nbsp; · \&nbsp;   \<a href="[https://github.com/rampandey8076/cli-manager](https://github.com/rampandey8076/cli-manager)">     GitHub Repository   \</a> \</p>

\<p align="center">   \<img src="[https://img.shields.io/badge/Python-3.10+-blue?logo=python](https://img.shields.io/badge/Python-3.10+-blue?logo=python)" />   \<img src="[https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey)" />   \<img src="[https://img.shields.io/badge/Security-End--to--End%20Encryption-success](https://img.shields.io/badge/Security-End--to--End%20Encryption-success)" />   \<img src="[https://img.shields.io/badge/Storage-SQLite-blue](https://img.shields.io/badge/Storage-SQLite-blue)" /> \</p>

---

## 🚀 Explore TermChat

**Want to see TermChat in action before installing it?**

Visit our interactive project showcase to explore its features, interface, and capabilities.

\<p align="center">
&#x20; \<a href="[https://cli-showcase.netlify.app/](https://cli-showcase.netlify.app/)">
&#x20;   \<img src="[https://img.shields.io/badge/OPEN%20LIVE%20SHOWCASE-Visit%20TermChat-2ea44f?style=for-the-badge&logo=netlify](https://img.shields.io/badge/OPEN%20LIVE%20SHOWCASE-Visit%20TermChat-2ea44f?style=for-the-badge\&logo=netlify)" />
&#x20; \</a>
\</p>

**Live Demo:** [https://cli-showcase.netlify.app/](https://cli-showcase.netlify.app/)

---

## 💡 What is TermChat?

Developers and students spend a significant amount of time working inside terminals, editors, and development environments. However, collaborating with teammates often means switching between multiple applications just to share code, discuss errors, exchange files, or send voice messages.

**TermChat solves this problem by bringing an entire encrypted collaboration workspace directly into the terminal.**

Built by **Team RAEV**, TermChat is a cross-platform communication and productivity application inspired by modern collaboration platforms such as Slack and Linear.

It transforms the command-line environment into a unified workspace where users can communicate, collaborate, share code, exchange files, and manage development workflows without constantly switching applications.

### Why TermChat?

- **Privacy First:** End-to-end encrypted group communication and private messaging.
- **Developer Focused:** Share code, Git diffs, terminal output, and debugging information.
- **Voice Communication:** Record, send, and play encrypted voice messages.
- **Offline Messaging:** Receive queued messages when teammates reconnect.
- **Cross-Platform:** Works across Windows, Linux, and macOS.
- **No Account Registration:** Join a workspace using a username and shared team password.

---

## ✨ Key Features

### 🔐 1. End-to-End Encryption

Security is at the core of TermChat.

- Group messages use Scrypt-based key derivation and ChaCha20-Poly1305 authenticated encryption.
- Private messages use X25519 key exchange with ChaCha20-Poly1305.
- HKDF-based key derivation.
- CA-verified WebSocket Secure (WSS) connections.
- TOFU-based TLS fingerprint pinning for LAN connections.
- The relay server handles encrypted payloads without requiring access to message plaintext or client encryption keys.

### 💬 2. Real-Time Messaging & Offline Delivery

- Real-time group communication.
- Private messaging using `@username`.
- Offline message queuing and delivery.
- Multiple channels such as `#general`, `#bugs`, `#deploy`, and `#random`.
- Message pinning and reactions.
- Indexed local chat history with SQLite.
- Full-text search across conversations.

### 🎙️ 3. Voice Messages

Communicate beyond text with an integrated voice messaging system.

- Record and send encrypted voice notes.
- Live animated audio waveform.
- Pause and resume recording.
- Seekable audio playback.
- `-10s` and `+10s` playback controls.
- Rewind and draggable playback timeline.
- Cross-platform audio support.

### 👨‍💻 4. Developer Productivity Tools

TermChat is designed specifically for development workflows.

| Feature           | Description                                 |
| ----------------- | ------------------------------------------- |
| Inline Code Mode  | Share code in a dedicated code interface    |
| Diff Viewer       | View syntax-highlighted Git diffs           |
| Code Copy         | Copy shared code instantly                  |
| `/git`            | Share Git status, diffs, and recent commits |
| `/run`            | Execute shell commands and share output     |
| `/watch`          | Run background tests and build processes    |
| `/clip`           | Share code directly from the clipboard      |
| `/ai`             | Ask AI about code and errors                |
| Traceback Preview | Clickable `file:line` error references      |

### 📁 5. File Sharing & Workspace Management

- Integrated file and folder manager.
- ZIP folder sharing (up to 2 MB).
- Export channel conversations to Markdown.
- Local history persistence.
- Auto-deleting secret messages.

### 🛡️ 6. Security & Workspace Administration

- Device-key-based username binding.
- X25519 challenge-response authentication.
- Three-attempt password verification.
- Room locking and unlocking.
- User approval and access management.
- User kicking and banning.
- Host-controlled workspace permissions.

### 🔔 7. Desktop Notifications

Stay updated even when TermChat is not the active window.

- Native Linux desktop notifications.
- macOS notifications using AppleScript.
- Windows notification support.
- Optional background notification mode.

---

## 🧰 Technology Stack

| Category           | Technologies                            |
| ------------------ | --------------------------------------- |
| Language           | Python 3.10+                            |
| Terminal Interface | Textual                                 |
| Communication      | WebSockets                              |
| Encryption         | ChaCha20-Poly1305, X25519, Scrypt, HKDF |
| Database           | SQLite                                  |
| Audio              | Platform-native audio tools             |
| Networking         | TLS, WSS                                |
| Deployment         | Docker, Render                          |
| Internet Tunneling | Cloudflared, SSH                        |
| AI Integration     | OpenAI API, Gemini API, Ollama          |

---

## 📁 Project Structure

```text
cli-manager/
│
├── assets/
│   └── icons/
│       ├── logo.svg
│       └── icons.json
│
├── termchat.py
├── ui_client.py
├── server.py
├── crypto.py
├── db.py
├── voice.py
├── notify.py
├── invite.py
├── tunnel.py
│
├── Dockerfile
├── render.yaml
├── requirements.txt
└── README.md
```

| File           | Responsibility                                     |
| -------------- | -------------------------------------------------- |
| `termchat.py`  | Main launcher, authentication, and host modes      |
| `ui_client.py` | Terminal interface, messaging, voice, and commands |
| `server.py`    | WebSocket relay and server-side authentication     |
| `crypto.py`    | Encryption, key exchange, and TLS configuration    |
| `db.py`        | SQLite persistence and history search              |
| `voice.py`     | Audio recording and playback                       |
| `notify.py`    | Cross-platform desktop notifications               |
| `invite.py`    | LAN invitation code generation                     |
| `tunnel.py`    | Internet tunneling and remote connectivity         |

---

## ⚙️ Installation & Setup

### Prerequisites

- Python 3.10 or later
- Git
- Internet connection for remote workspaces

### 1. Clone the Repository

```bash
git clone https://github.com/rampandey8076/cli-manager.git

cd cli-manager
```

### 2. Create a Virtual Environment

```bash
python -m venv venv
```

Activate it:

**Windows (PowerShell)**

```powershell
.\venv\Scripts\Activate.ps1
```

**Linux / macOS**

```bash
source venv/bin/activate
```

### 3. Install Dependencies

```bash
pip install -r requirements.txt
```

### 4. Launch TermChat

```bash
python termchat.py
```

### 5. Join a Workspace

On the Join Workspace screen:

1. Enter your server address (`wss://...`, invite code, or `localhost`).
2. Choose your username.
3. Enter the shared team password.
4. Complete password verification (up to three attempts).
5. Start collaborating!

### 6. Optional: Background Notifications

```bash
python termchat.py --notify
```

---

## 🌐 Hosting Your Own Server

You can host your own TermChat relay server.

**Public Internet + LAN Hosting**

```bash
python termchat.py server
```

**LAN-Only Hosting**

```bash
python termchat.py server --lan
```

For administrative access, configure the server environment variable:

```bash
TERMCHAT_ADMIN_KEY=your_secret_key
```

Then authenticate inside the workspace:

```text
/admin your_secret_key
```

---

## ⌨️ Keyboard Shortcuts

| Shortcut   | Action                              |
| ---------- | ----------------------------------- |
| `Ctrl + K` | Search saved chat history           |
| `Ctrl + R` | Record and send voice messages      |
| `Ctrl + F` | Open file and folder manager        |
| `Ctrl + T` | Open theme picker                   |
| `Ctrl + B` | Toggle sidebar                      |
| `Ctrl + L` | Clear local chat view               |
| `F1`       | About and keyboard shortcuts        |
| `F2`       | Verify X25519 key fingerprints      |
| `Tab`      | Autocomplete commands and usernames |

## 🖥️ Developer Slash Commands

| Command                | Description                      |
| ---------------------- | -------------------------------- |
| `@username message`    | Send a private encrypted message |
| `/room <name>`         | Switch or create a channel       |
| `/pin`                 | Pin or unpin the latest message  |
| `/git`                 | Share Git information            |
| `/git diff`            | Share Git changes                |
| `/git log`             | Share recent commits             |
| `/run <cmd>`           | Execute and share command output |
| `/watch <cmd>`         | Monitor tests and builds         |
| `/ai <question>`       | Ask AI about code or errors      |
| `/secret <sec> <text>` | Send an auto-deleting secret     |
| `/clip`                | Paste from the system clipboard  |
| `/export`              | Export channel history           |
| `/bug`                 | Generate a bug-report template   |
| `/pr`                  | Generate a pull-request template |
| `/standup`             | Generate a standup template      |
| `/note`                | Generate a study-note template   |

---

## 🔒 Security Architecture

TermChat follows a security-first communication architecture.

```text
        USER A                         USER B
           │                              ▲
           ▼                              │
    ┌──────────────┐              ┌──────────────┐
    │ Encryption   │              │ Decryption   │
    │ Client Side  │              │ Client Side  │
    └──────┬───────┘              └──────▲───────┘
           │                              │
           ▼                              │
    ┌──────────────────────────────────────────┐
    │             RELAY SERVER                 │
    │                                          │
    │       Encrypted Payload Only             │
    │                                          │
    │       SQLite Message Persistence         │
    └──────────────────────────────────────────┘
```

**Core Security Principles**

- Client-side encryption and decryption.
- Authenticated encryption using ChaCha20-Poly1305.
- X25519-based private key exchange.
- Device identity verification.
- Password-protected workspace access.
- TLS-protected network communication.

*Security note: End-to-end encryption protects message contents under the implemented key-management assumptions. It does not automatically guarantee metadata privacy or protection against compromised client devices.*

---

## 👥 Team RAEV

Built with collaboration, creativity, and a passion for solving real-world problems.

| Team Member | Contribution |
| ----------- | ------------ |
| Ram         | Team RAEV    |
| Aradhya     | Team RAEV    |
| Ekta        | Team RAEV    |
| Vedika      | Team RAEV    |

---

## 🌟 Explore & Connect

\<p align="center">   \<strong>One Terminal. One Workspace. Secure Collaboration.\</strong> \</p>

\<p align="center">   \<a href="[https://cli-showcase.netlify.app/](https://cli-showcase.netlify.app/)">🌐 Live Project Showcase\</a>   \&nbsp; · \&nbsp;   \<a href="[https://github.com/rampandey8076/cli-manager](https://github.com/rampandey8076/cli-manager)">💻 GitHub Repository\</a> \</p>

\<p align="center">   Made with ❤️ by \<strong>Team RAEV\</strong> \</p>
