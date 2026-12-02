"""Cross-platform voice recording and playback helpers for TermChat (no extra pip deps)."""
import platform
import shutil
import signal
import subprocess
import wave
from pathlib import Path


def _pick_recorder(out_path: Path) -> list[str] | None:
    system = platform.system()
    if system == "Linux":
        if shutil.which("pw-record"):
            return ["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", str(out_path)]
        if shutil.which("parecord"):
            return ["parecord", "--rate=16000", "--channels=1", "--format=s16le", "--file-format=wav", str(out_path)]
        if shutil.which("arecord"):
            return ["arecord", "-q", "-f", "S16_LE", "-r", "16000", "-c", "1", str(out_path)]
        if shutil.which("ffmpeg"):
            return ["ffmpeg", "-y", "-loglevel", "quiet", "-f", "pulse", "-i", "default", "-ar", "16000", "-ac", "1", str(out_path)]
    elif system == "Darwin":
        if shutil.which("sox"):
            return ["sox", "-q", "-d", "-r", "16000", "-c", "1", str(out_path)]
        if shutil.which("ffmpeg"):
            return ["ffmpeg", "-y", "-loglevel", "quiet", "-f", "avfoundation", "-i", ":0", "-ar", "16000", "-ac", "1", str(out_path)]
    elif system == "Windows":
        if shutil.which("sox"):
            return ["sox", "-q", "-d", "-r", "16000", "-c", "1", str(out_path)]
        if shutil.which("ffmpeg"):
            return ["ffmpeg", "-y", "-loglevel", "quiet", "-f", "dshow", "-i", "audio=Microphone", "-ar", "16000", "-ac", "1", str(out_path)]
    return None


def _pick_player(audio_path: Path) -> list[str] | None:
    system = platform.system()
    if system == "Linux":
        for tool in ("pw-play", "paplay", "aplay"):
            if shutil.which(tool):
                return [tool, str(audio_path)]
        if shutil.which("ffplay"):
            return ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(audio_path)]
    elif system == "Darwin":
        if shutil.which("afplay"):
            return ["afplay", str(audio_path)]
        if shutil.which("ffplay"):
            return ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(audio_path)]
    elif system == "Windows":
        return [
            "powershell",
            "-NoProfile",
            "-Command",
            f"(New-Object Media.SoundPlayer '{str(audio_path)}').PlaySync()",
        ]
    return None


def can_record() -> bool:
    return _pick_recorder(Path("test.wav")) is not None


def start_recording(out_path: Path) -> subprocess.Popen:
    cmd = _pick_recorder(out_path)
    if not cmd:
        raise RuntimeError(
            "No microphone recorder found. Install 'pipewire' (pw-record), 'pulseaudio-utils' (parecord), or 'ffmpeg'."
        )
    return subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def stop_recording(proc: subprocess.Popen | None):
    if proc is None or proc.poll() is not None:
        return
    try:
        if platform.system() != "Windows":
            proc.send_signal(signal.SIGINT)
        else:
            proc.terminate()
        proc.wait(timeout=2.5)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=1.5)
        except Exception:
            pass


def wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as wf:
            rate = wf.getframerate()
            if rate > 0:
                return wf.getnframes() / float(rate)
    except Exception:
        pass
    return 0.0


def fmt_duration(seconds: float) -> str:
    secs = max(0, int(round(seconds)))
    return f"{secs // 60}:{secs % 60:02d}"


def play_audio_blocking(path: Path):
    cmd = _pick_player(path)
    if not cmd:
        raise RuntimeError("No audio player found (install pw-play, paplay, or ffplay).")
    subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
