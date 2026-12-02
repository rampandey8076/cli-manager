<p align="center">
  <img src="assets/icons/logo.svg" alt="TermChat Logo" width="80" height="80" />
</p>

<h1 align="center">TermChat (<code>cli-manager</code>)</h1>

<p align="center">
  <strong>Private, End-to-End Encrypted Team Chat, Code Sharing &amp; File Transfer — Right Inside Your Terminal.</strong>
</p>

---

## <img src="assets/icons/logo.svg" width="20" height="20" alt="About" /> What is TermChat?

**TermChat** is a lightweight, terminal-native team messaging application built in Python. It enables developers to chat in real time, send private end-to-end encrypted direct messages (`@user`), share syntax-highlighted code snippets, and transfer files or entire folders—all without leaving the terminal, creating accounts, or trusting a cloud server with plaintext data.

---

## <img src="assets/icons/folder.svg" width="20" height="20" alt="Project Structure" /> What Is Inside This Project?

Here is a complete overview of every file in the repository so you know exactly how the product is structured:

| File / Folder | What It Does |
| :--- | :--- |
| **`termchat.py`** | **Main Launcher** — Auto-detects your virtual environment and launches either the client or the server (with optional public tunneling). |
| **`ui_client.py`** | **TUI Client & Cryptography** — The Textual terminal interface, themes, file/folder picker, code paste modal, and all E2EE logic (Scrypt, X25519, ChaCha20-Poly1305). |
| **`server.py`** | **Blind Relay Server** — WebSocket server with auto-generated TLS certificates. It only relays and stores encrypted ciphertext (`termchat_data.json`), never plaintext. |
| **`tunnel.py`** | **Zero-Config Tunneling** — Automatically exposes your local server to the internet (`wss://`) using `cloudflared` or built-in `ssh` (`localhost.run`) with no port forwarding. |
| **`invite.py`** | **Invite Code Engine** — Encodes local IP + port into short, checksummed Base32 invite codes (e.g., `7K2M-9QXA-4VB`) so teammates can join without typing IPs. |
| **`client.py`** | **Minimal CLI Client** — Lightweight baseline command-line client. |
| **`assets/icons/`** | **Custom SVG Icon Pack** — Vector icons used across the project (`logo.svg`, `lock.svg`, `globe.svg`, `code.svg`, `folder.svg`, `react.svg`, `send.svg`, etc.). |
| **`requirements.txt`** | **Full Dependencies** — Python packages needed to run both the TUI client and the server. |
| **`requirements-server.txt`** | **Server-Only Dependencies** — Lightweight dependency list for headless cloud deployments. |
| **`Dockerfile` & `render.yaml`** | **Cloud Deployment** — Ready-to-use Docker container config and 1-click Render Blueprint for 24/7 hosting. |
| **`SETUP.txt`** | **Setup Reference** — Additional setup notes and environment details. |

---

## <img src="assets/icons/send.svg" width="20" height="20" alt="Quick Start" /> Installation &amp; Quick Start (By Operating System)

Choose your operating system below to clone, install, and run TermChat in under a minute.

### Windows (PowerShell / Command Prompt)

**Prerequisites:** Install [Python 3.9+](https://www.python.org/downloads/) (check **"Add Python to PATH"**) and [Git](https://git-scm.com/downloads).

```powershell
# 1. Clone the repository
git clone https://github.com/rampandey8076/cli-manager.git
cd cli-manager

# 2. Create and activate a virtual environment
python -m venv venv
.\venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Run as a Client (join an existing room)
python termchat.py

# OR Run as a Server (host a room for your team)
python termchat.py server
```

### macOS (Terminal)

**Prerequisites:** Install Python 3 and Git (via Homebrew: `brew install python git`).

```bash
# 1. Clone the repository
git clone https://github.com/rampandey8076/cli-manager.git
cd cli-manager

# 2. Create and activate a virtual environment
python3 -m venv venv
source venv/bin/activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Run as a Client (join an existing room)
python3 termchat.py

# OR Run as a Server (host a room for your team)
python3 termchat.py server
```

### Arch Linux (and Other Linux Distros)

**Prerequisites (Arch Linux):**

```bash
sudo pacman -S python python-pip git
```

*(On Ubuntu/Debian: `sudo apt update && sudo apt install python3 python3-venv python3-pip git`)*

**Clone, Install &amp; Run:**

```bash
# 1. Clone the repository
git clone https://github.com/rampandey8076/cli-manager.git
cd cli-manager

# 2. Create and activate a virtual environment
python -m venv venv
source venv/bin/activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Run as a Client (join an existing room)
python termchat.py

# OR Run as a Server (host a room for your team)
python termchat.py server
```

---

## <img src="assets/icons/code.svg" width="20" height="20" alt="Usage" /> How to Use TermChat

### 1. Hosting a Room (Server Commands)

| Mode | Command | Best For |
| :--- | :--- | :--- |
| **Internet + LAN (Default)** | `python termchat.py server` | Instant public `wss://` tunnel + local invite code. Works across different networks with zero port forwarding. |
| **Offline LAN-Only** | `python termchat.py server --lan` | Hackathons, college labs, or local Wi-Fi without internet access. |

### 2. Joining a Room (Client Steps)

1. Run `python termchat.py` (or `python3 termchat.py` on macOS).
2. Enter the **Server URL** (`wss://...`) or **Invite Code** (e.g., `7K2M-9QXA-4VB`) shared by your host.
3. Enter your **Username** and the **Team Password**.
4. Start chatting.

### 3. In-App Commands &amp; Shortcuts

```text
Hello team!              # Send an encrypted group message
@alex Hey, check this    # Send a private end-to-end encrypted DM
/code app.py             # Share a syntax-highlighted code file
/paste                   # Open multi-line code paste modal (Ctrl+S to send)
/send                    # Open the File & Folder picker (or press Ctrl+F)
/react                   # React to a message with an emoji
/who                     # See who is currently online
/invite                  # Display the room invite code
/fp                      # Verify server TLS & key fingerprints (or press F2)
/theme                   # Switch TUI color themes
/help                    # View all commands & keyboard shortcuts
/quit                    # Disconnect and exit
```

---

## <img src="assets/icons/check.svg" width="20" height="20" alt="Features" /> Key Features

| Icon | Feature | Description |
| :---: | :--- | :--- |
| <img src="assets/icons/lock.svg" width="22" height="22" alt="Encryption" /> | **End-to-End Encryption** | Group chats use **Scrypt + ChaCha20-Poly1305**; private `@dm` chats use **X25519 + HKDF-SHA256**. The server acts as a blind relay and only stores ciphertext. |
| <img src="assets/icons/globe.svg" width="22" height="22" alt="Tunneling" /> | **Zero-Config Tunneling** | Built-in `tunnel.py` exposes your local server over the internet without router port forwarding or third-party accounts. |
| <img src="assets/icons/code.svg" width="22" height="22" alt="Code Sharing" /> | **Code Sharing** | Share syntax-highlighted files (`/code <file>`) or multi-line snippets (`/paste`) directly inside the chat. |
| <img src="assets/icons/folder.svg" width="22" height="22" alt="File Transfer" /> | **File &amp; Folder Transfer** | Press `Ctrl+F` to browse and send encrypted files or zipped folders safely to the group or a specific teammate. |
| <img src="assets/icons/react.svg" width="22" height="22" alt="Reactions" /> | **Reactions &amp; Replies** | React to messages (`/react`) and thread conversations with replies. |
| <img src="assets/icons/send.svg" width="22" height="22" alt="Offline Inbox" /> | **Offline DM Inbox** | Send `@user` messages even when a teammate is offline—they decrypt automatically the moment they reconnect. |

---

## <img src="assets/icons/globe.svg" width="20" height="20" alt="Deployment" /> Cloud &amp; Docker Deployment

### Deploy with Docker

```bash
docker build -t termchat-server .
docker run -p 8765:8765 termchat-server
```

### Deploy on Render (1-Click Blueprint)

1. Fork this repository to your GitHub account.
2. In the [Render Dashboard](https://dashboard.render.com/), click **New → Blueprint**.
3. Select your forked repo and click **Apply**—Render will automatically deploy your 24/7 blind relay using `render.yaml`.

---

## <img src="assets/icons/reply.svg" width="20" height="20" alt="Contributing" /> Contributing

Contributions, issues, and feature requests are welcome.

1. Fork the project.
2. Create your feature branch (`git checkout -b feature/AmazingFeature`).
3. Commit your changes (`git commit -m 'Add AmazingFeature'`).
4. Push to the branch (`git push origin feature/AmazingFeature`).
5. Open a Pull Request.