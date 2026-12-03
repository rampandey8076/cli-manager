"""Cross-platform OS desktop notifications for TermChat (no extra pip deps)."""
import platform
import shutil
import subprocess


def _escape_ps(s: str) -> str:
    return s.replace("'", "''").replace("\n", " ")[:180]


def notify_desktop(title: str, body: str):
    """Fire-and-forget OS desktop notification (Linux notify-send, macOS osascript, Windows Toast/Balloon)."""
    clean_title = " ".join(str(title).split())[:80] or "TermChat"
    clean_body = " ".join(str(body).split())[:180] or "New activity"
    system = platform.system()
    try:
        if system == "Linux":
            bin_path = shutil.which("notify-send")
            if bin_path:
                subprocess.Popen(
                    [bin_path, "-a", "TermChat", clean_title, clean_body],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        elif system == "Darwin":
            t_esc = clean_title.replace('"', '\\"')
            b_esc = clean_body.replace('"', '\\"')
            subprocess.Popen(
                ["osascript", "-e", f'display notification "{b_esc}" with title "{t_esc}"'],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        elif system == "Windows":
            ps = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$n = New-Object System.Windows.Forms.NotifyIcon; "
                "$n.Icon = [System.Drawing.SystemIcons]::Information; "
                "$n.Visible = $true; "
                f"$n.ShowBalloonTip(4000, '{_escape_ps(clean_title)}', '{_escape_ps(clean_body)}', "
                "[System.Windows.Forms.ToolTipIcon]::Info); "
                "Start-Sleep -Milliseconds 300; $n.Dispose()"
            )
            subprocess.Popen(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    except Exception:
        pass
