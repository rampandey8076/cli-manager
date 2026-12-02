"""Cross-platform voice recording and playback helpers for TermChat (no extra pip deps)."""
import ctypes
import platform
import shutil
import signal
import subprocess
import sys
import tempfile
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
        # Built-in Windows winmm.dll MCI fallback (works with zero external installs)
        return [sys.executable, str(Path(__file__).resolve()), "--win-rec", str(out_path)]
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
            sys.executable,
            "-c",
            "import sys, winsound; winsound.PlaySound(sys.argv[1], winsound.SND_FILENAME)",
            str(audio_path),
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
    use_pipe = "--win-rec" in cmd
    return subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if use_pipe else subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def stop_recording(proc: subprocess.Popen | None):
    if proc is None or proc.poll() is not None:
        return
    try:
        if proc.stdin is not None:
            try:
                proc.stdin.write(b"stop\n")
                proc.stdin.flush()
                proc.stdin.close()
            except Exception:
                pass
        elif platform.system() != "Windows":
            proc.send_signal(signal.SIGINT)
        else:
            proc.terminate()
        proc.wait(timeout=3.0)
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


def slice_wav(src: Path, dst: Path, offset_sec: float) -> bool:
    """Write a copy of WAV `src` starting at `offset_sec` into `dst`."""
    try:
        with wave.open(str(src), "rb") as rf:
            rate = rf.getframerate()
            total = rf.getnframes()
            start_frame = max(0, min(total, int(offset_sec * rate)))
            if start_frame >= total:
                return False
            rf.setpos(start_frame)
            frames = rf.readframes(total - start_frame)
            with wave.open(str(dst), "wb") as wf:
                wf.setnchannels(rf.getnchannels())
                wf.setsampwidth(rf.getsampwidth())
                wf.setframerate(rate)
                wf.writeframes(frames)
        return True
    except Exception:
        return False


def start_playback(path: Path, offset_sec: float = 0.0) -> tuple[subprocess.Popen, Path | None]:
    """Start non-blocking audio playback from `offset_sec`. Returns (proc, temp_slice_path)."""
    play_path = path
    tmp_path = None
    if offset_sec > 0.05:
        fd, raw = tempfile.mkstemp(prefix="termchat_play_", suffix=".wav")
        try:
            import os
            os.close(fd)
        except OSError:
            pass
        tmp = Path(raw)
        if slice_wav(path, tmp, offset_sec):
            play_path = tmp
            tmp_path = tmp
        else:
            tmp.unlink(missing_ok=True)
    cmd = _pick_player(play_path)
    if not cmd:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise RuntimeError("No audio player found (install pw-play, paplay, or ffplay).")
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return proc, tmp_path


def stop_playback(proc: subprocess.Popen | None, tmp_path: Path | None = None):
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except Exception:
                pass
    if tmp_path is not None:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def play_audio_blocking(path: Path):
    cmd = _pick_player(path)
    if not cmd:
        raise RuntimeError("No audio player found (install pw-play, paplay, or ffplay).")
    subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def _win_mci_record(out_path: Path):
    winmm = ctypes.windll.winmm

    def mci(cmd: str) -> int:
        return int(winmm.mciSendStringW(cmd, None, 0, None))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    if mci("open new Type waveaudio Alias termchat_rec") != 0:
        return
    mci("set termchat_rec time format ms")
    mci("set termchat_rec bitspersample 16")
    mci("set termchat_rec channels 1")
    mci("set termchat_rec samplespersec 16000")
    mci("set termchat_rec alignment 2")
    mci("set termchat_rec bytespersec 32000")
    if mci("record termchat_rec") != 0:
        # Some Windows audio drivers reject custom waveformat parameters; fall back to default format
        mci("close termchat_rec")
        if mci("open new Type waveaudio Alias termchat_rec") != 0:
            return
        if mci("record termchat_rec") != 0:
            mci("close termchat_rec")
            return
    try:
        sys.stdin.readline()
    except Exception:
        pass
    mci("stop termchat_rec")
    mci(f'save termchat_rec "{str(out_path)}"')
    mci("close termchat_rec")


if __name__ == "__main__" and len(sys.argv) >= 3 and sys.argv[1] == "--win-rec":
    _win_mci_record(Path(sys.argv[2]))
