"""쇼핑 매니저: 이 컴퓨터에서만 도는 작은 영상 편집기. 파이썬과 ffmpeg 만 있으면 된다."""
import json
import mimetypes
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import refs

BASE = Path(__file__).resolve().parent
CONFIG = BASE / "설정.json"
OUTPUT = BASE / "완성"
VIDEO = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}
AUDIO = {".mp3", ".m4a", ".wav", ".aac"}
PORT = int(os.environ.get("PORT", "8765"))
HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
NOWINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def folder():
    try:
        return Path(json.loads(CONFIG.read_text(encoding="utf-8"))["folder"])
    except (OSError, ValueError, KeyError):
        default = BASE / "소스"
        default.mkdir(exist_ok=True)
        return default


def set_folder(path):
    if not Path(path).is_dir():
        raise ValueError("그런 폴더가 없어요: " + path)
    CONFIG.write_text(json.dumps({"folder": path}, ensure_ascii=False), encoding="utf-8")


def scan():
    root = folder()
    videos, music = [], []
    for p in sorted(root.rglob("*")):
        if p.suffix.lower() in VIDEO | AUDIO and p.is_file():
            (videos if p.suffix.lower() in VIDEO else music).append(p.relative_to(root).as_posix())
    return {"folder": str(root), "videos": videos, "music": music}


def inside(name):
    """소스 폴더 안의 파일만 허용한다."""
    root = folder().resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("파일을 찾을 수 없어요: " + name)
    return path


def ffmpeg(*args):
    done = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          creationflags=NOWINDOW)
    if done.returncode:
        raise ValueError("합치기 실패: " + done.stderr[-600:])


def has_audio(path):
    done = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                           "stream=index", "-of", "csv=p=0", str(path)],
                          capture_output=True, text=True, creationflags=NOWINDOW)
    return bool(done.stdout.strip())


def tempo(speed):
    """atempo 는 0.5배 아래를 못 해서 여러 번 나눠 건다."""
    steps = []
    while speed < 0.5:
        steps.append(0.5)
        speed /= 0.5
    return ",".join(f"atempo={s}" for s in [*steps, speed])


def render(clips, music, keep_sound):
    if not clips:
        raise ValueError("타임라인이 비어 있어요.")
    OUTPUT.mkdir(exist_ok=True)
    out = OUTPUT / time.strftime("쇼핑_%Y%m%d_%H%M%S.mp4")
    fit = ("scale=1080:1920:force_original_aspect_ratio=decrease,"
           "pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p")
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for i, clip in enumerate(clips):
            src = inside(clip["file"])
            start, end = float(clip["start"]), float(clip["end"])
            if not 0 <= start < end:
                raise ValueError("시작과 끝 시간을 확인해 주세요.")
            speed = float(clip.get("speed") or 1)
            if not 0.1 <= speed <= 10:
                raise ValueError("속도는 0.1배에서 10배까지예요.")
            args = ["-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(src)]
            sound = keep_sound and has_audio(src)
            if not sound:
                args += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
            args += ["-map", "0:v:0", "-map", "0:a:0" if sound else "1:a:0", "-vf", f"setpts=PTS/{speed},{fit}",
                     "-af", tempo(speed if sound else 1) + ",apad", "-shortest", "-c:v", "libx264", "-preset", "veryfast",
                     "-crf", "20", "-c:a", "aac", "-ar", "44100", "-ac", "2", str(tmp / f"{i:03}.mp4")]
            ffmpeg(*args)
        listing = tmp / "list.txt"
        listing.write_text("".join(f"file '{i:03}.mp4'\n" for i in range(len(clips))), encoding="utf-8")
        joined = tmp / "joined.mp4" if music else out
        ffmpeg("-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(joined))
        if music:
            ffmpeg("-i", str(joined), "-stream_loop", "-1", "-i", str(inside(music)), "-filter_complex",
                   "[1:a]volume=0.35[m];[0:a][m]amix=inputs=2:duration=first:normalize=0[a]",
                   "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-shortest", str(out))
    return str(out)


SITES = ("xiaohongshu.com", "xhslink.com", "douyin.com", "iesdouyin.com", "tiktok.com")


def download(text):
    """앱에서 '링크 복사'한 글에서 주소만 골라, 그 영상 하나를 소스 폴더에 받는다."""
    found = re.search(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+", text)
    host = (urlparse(found[0]).hostname or "") if found else ""
    if not any(host == s or host.endswith("." + s) for s in SITES):
        raise ValueError("샤오홍슈, 더우인, 틱톡 영상 링크를 붙여 넣어 주세요.")
    try:
        done = subprocess.run(
            ["yt-dlp", "--encoding", "utf-8", "--no-playlist", "--no-overwrites", "-S", "vcodec:h264", "--merge-output-format", "mp4",
             "-P", str(folder()), "-o", "%(title).50s [%(id)s].%(ext)s", "--", found[0]],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"}, creationflags=NOWINDOW)
    except FileNotFoundError:
        raise ValueError("다운로드 도구(yt-dlp)가 이 컴퓨터에 없어요.")
    except subprocess.TimeoutExpired:
        raise ValueError("10분이 지나도 못 받았어요.")
    if done.returncode:
        raise ValueError("받지 못했어요: " + done.stderr.strip()[-300:])


MODEL = None
MODEL_LOCK = threading.Lock()


def script(text):
    """영상 링크의 소리만 잠깐 받아서 이 컴퓨터에서 글로 받아 적는다."""
    global MODEL
    found = re.search(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+", text)
    host = (urlparse(found[0]).hostname or "") if found else ""
    if "." not in host or re.fullmatch(r"[\d.]+", host) or host.endswith((".local", ".localhost")):
        raise ValueError("영상 주소를 붙여 넣어 주세요.")
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise ValueError("받아쓰기 도구가 없어요. 명령창에서 pip install faster-whisper 를 실행해 주세요.")
    with tempfile.TemporaryDirectory() as tmp:
        try:
            done = subprocess.run(
                ["yt-dlp", "--encoding", "utf-8", "--no-playlist", "-f", "ba/b", "--max-filesize", "500M", "--no-simulate",
                 "--print", "title", "-P", tmp, "-o", "sound.%(ext)s", "--", found[0]],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"}, creationflags=NOWINDOW)
        except FileNotFoundError:
            raise ValueError("다운로드 도구(yt-dlp)가 이 컴퓨터에 없어요.")
        except subprocess.TimeoutExpired:
            raise ValueError("10분이 지나도 못 받았어요.")
        files = list(Path(tmp).glob("sound.*"))
        if done.returncode or not files:
            raise ValueError("영상을 열지 못했어요: " + done.stderr.strip()[-300:])
        with MODEL_LOCK:
            MODEL = MODEL or WhisperModel("small", device="cpu", compute_type="int8")
            parts, _ = MODEL.transcribe(str(files[0]), vad_filter=True)
            lines = [p.text.strip() for p in parts if p.text.strip()]
    return {"title": done.stdout.strip(), "text": "\n".join(lines)}


def pick_folder():
    code = ("import sys,tkinter as t,tkinter.filedialog as d;r=t.Tk();r.withdraw();"
            "r.attributes('-topmost',True);sys.stdout.buffer.write(d.askdirectory().encode())")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, creationflags=NOWINDOW)
    return done.stdout.decode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Host") not in HOSTS:
            return self.send_error(403)
        url = urlparse(self.path)
        if url.path == "/":
            return self.send_file(BASE / "index.html")
        if url.path == "/api/list":
            return self.send_json(scan())
        if url.path == "/api/refs":
            return self.send_json(refs.read())
        if url.path == "/media":
            try:
                return self.send_file(inside(parse_qs(url.query)["file"][0]))
            except (ValueError, KeyError):
                return self.send_error(404)
        self.send_error(404)

    def send_file(self, path):
        size = path.stat().st_size
        start, end, status = 0, size - 1, 200
        found = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if found and any(found.groups()):  # 영상 탐색에 필요하다
            first, last = found.groups()
            if first:
                start, end = int(first), min(int(last or end), end)
            else:
                start = max(size - int(last), 0)
            status = 206
        if start > end:
            return self.send_error(416)
        self.send_response(status)
        kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_header("Content-Type", kind + ("; charset=utf-8" if kind == "text/html" else ""))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        try:
            with path.open("rb") as f:
                f.seek(start)
                left = end - start + 1
                while left and (chunk := f.read(min(left, 1 << 20))):
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except ConnectionError:
            pass

    def do_POST(self):
        # JSON 만 받아서 다른 웹페이지가 몰래 요청하지 못하게 한다
        if self.headers.get("Host") not in HOSTS or self.headers.get("Content-Type") != "application/json":
            return self.send_error(403)
        try:
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/api/folder":
                path = data.get("path") or pick_folder()
                if path:
                    set_folder(path)
                return self.send_json(scan())
            if self.path == "/api/refs":
                return self.send_json(refs.start(data["channels"]))
            if self.path == "/api/script":
                return self.send_json(script(data["text"]))
            if self.path == "/api/download":
                download(data["text"])
                return self.send_json(scan())
            if self.path == "/api/render":
                return self.send_json({"file": render(data["clips"], data.get("music"), data.get("sound", True))})
            self.send_error(404)
        except (ValueError, KeyError, TypeError, OSError, RuntimeError) as e:
            self.send_json({"error": str(e)}, 400)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    address = f"http://localhost:{PORT}"
    print(f"쇼핑 매니저: {address}  (끝내려면 이 창을 닫으세요)")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.5, webbrowser.open, [address]).start()
    server.serve_forever()
