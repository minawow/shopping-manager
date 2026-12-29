"""레퍼런스 영상 목록: 넣어 둔 유튜브 채널의 쇼츠에서 잘 된 것만 모은다."""
import json
import os
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median
from urllib.parse import quote, urlparse

BASE = Path(__file__).resolve().parent
CHANNELS = BASE / "채널목록.txt"
DATA = BASE / "레퍼런스.json"
MIN_VIEWS = 100_000
DAYS = 153          # 최근 5개월
PER_CHANNEL = 40    # 채널마다 최신 쇼츠 몇 개까지 볼지
STATE = {"running": False, "message": "", "errors": []}
LOCK = threading.Lock()


def read():
    try:
        data = json.loads(DATA.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {"videos": {}, "fetched": ""}
    channels = CHANNELS.read_text(encoding="utf-8") if CHANNELS.exists() else ""
    return {**data, "channels": channels, **STATE}


def shorts_url(line):
    """'@이름' 이나 유튜브 채널 주소를 그 채널의 쇼츠 목록 주소로 바꾼다."""
    if line.startswith("@"):
        return f"https://www.youtube.com/{quote(line)}/shorts"
    url = urlparse(line if "://" in line else "https://" + line)
    found = re.match(r"/(@[^/]+|(?:channel|c|user)/[^/]+)", url.path)
    if url.hostname not in ("youtube.com", "www.youtube.com", "m.youtube.com") or not found:
        raise ValueError("유튜브 채널 주소가 아니에요: " + line)
    return f"https://www.youtube.com/{found[1]}/shorts"


def parse(text):
    """'# 분류이름' 줄 아래의 채널들은 그 분류로 묶는다."""
    group, out = "쇼핑쇼츠", []
    for line in map(str.strip, text.splitlines()):
        if line.startswith("#"):
            group = line.lstrip("# ") or group
        elif line:
            out.append((group, line))
    return out


def ytdlp(*args):
    done = subprocess.run(
        ["yt-dlp", "--no-update", "--encoding", "utf-8", "--extractor-args", "youtube:lang=ko", *args], capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=300, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if not done.stdout.strip():
        raise ValueError(done.stderr.strip()[-200:] or "결과가 없어요.")
    return json.loads(done.stdout)


def detail(video_id):
    """채널 목록에는 조회수와 올린 날짜가 없을 때가 있어 영상마다 한 번씩 물어본다."""
    info = ytdlp("-J", "--no-playlist", "--", "https://www.youtube.com/watch?v=" + video_id)
    day = info.get("upload_date") or ""
    return {"date": f"{day[:4]}-{day[4:6]}-{day[6:]}" if day else "", "views": info.get("view_count") or 0,
            "title": info.get("title") or "", "channel": info.get("channel") or ""}


def collect(entries):
    saved = read()
    old, past = saved["videos"], set(saved.get("past", []))  # past: 5개월이 지나 다시 안 볼 영상
    videos, errors = {}, STATE["errors"]
    cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - DAYS * 86400))
    for n, (group, line) in enumerate(entries, 1):
        STATE["message"] = f"채널 {n}/{len(entries)} 확인 중… ({line})"
        try:
            listing = ytdlp("-J", "--flat-playlist", "--playlist-end", str(PER_CHANNEL), "--", shorts_url(line))
        except (ValueError, subprocess.TimeoutExpired) as e:
            errors.append(f"{line}: {e}")
            videos.update({k: v for k, v in old.items() if v["source"] == line})  # 실패하면 지난 결과를 둔다
            continue
        ids = [e["id"] for e in listing.get("entries") or [] if e.get("id") and e["id"] not in past]
        STATE["message"] = f"채널 {n}/{len(entries)}: {listing.get('channel') or line} 쇼츠 {len(ids)}개 살펴보는 중…"

        def one(video_id):
            try:
                return video_id, detail(video_id)
            except (ValueError, subprocess.TimeoutExpired):
                return video_id, None

        with ThreadPoolExecutor(4) as pool:
            found = list(pool.map(one, ids))
        recent = []
        for video_id, info in found:
            if info is None:
                if video_id in old:
                    videos[video_id] = old[video_id]
            elif info["date"] and info["date"] < cutoff:
                past.add(video_id)
            else:
                recent.append((video_id, info))
        if ids and all(info is None for _, info in found):
            errors.append(f"{line}: 영상 정보를 읽지 못했어요.")
        usual = median([info["views"] for _, info in recent] or [0]) or 1
        for video_id, info in recent:
            if info["views"] >= MIN_VIEWS:
                before = old.get(video_id)
                videos[video_id] = {
                    **info, "id": video_id, "source": line, "group": group, "times": round(info["views"] / usual, 1),
                    "gain": info["views"] - before["views"] if before else None, "new": not before,
                }
    DATA.write_text(json.dumps({"videos": videos, "past": sorted(past), "fetched": time.strftime("%Y-%m-%d %H:%M")},
                               ensure_ascii=False), encoding="utf-8")


def run(entries):
    try:
        collect(entries)
    except Exception as e:  # 뒤에서 도는 작업이라 화면에 알려야 한다
        STATE["errors"].append(str(e))
    finally:
        STATE.update(running=False, message="")


def start(text):
    entries = parse(text)
    for _, line in entries:
        shorts_url(line)
    if not entries:
        raise ValueError("채널 주소를 한 줄에 하나씩 넣어 주세요.")
    with LOCK:
        if STATE["running"]:
            raise ValueError("이미 가져오는 중이에요.")
        CHANNELS.write_text(text, encoding="utf-8")
        STATE.update(running=True, message="시작하는 중…", errors=[])
    threading.Thread(target=run, args=(entries,), daemon=True).start()
    return read()
