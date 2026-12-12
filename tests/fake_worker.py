"""A stand-in for somnium-worker that speaks protocol 1, for testing the coordinator's failure handling.

    python fake_worker.py <behaviour> [log file]

Behaviours: ``normal`` (probe + frames succeed), ``crash`` (exits mid-frames, every time), ``crash_once``
(exits mid-frames the first time it is started with a given log file, then behaves), ``hang`` (stops
answering mid-frames), ``fail`` (frames fails with a non-retryable error). Every received message is
appended to the log file, so tests can see what was asked (e.g. the resume cursor).
"""

import json
import os
import sys
import time

behaviour = sys.argv[1] if len(sys.argv) > 1 else "normal"
log_path = sys.argv[2] if len(sys.argv) > 2 else None


def send(message):
    message["v"] = 1
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def log(message):
    if log_path:
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(message) + "\n")


def crashed_before():
    marker = (log_path or "fake") + ".crashed"
    if os.path.exists(marker):
        return True
    open(marker, "w").close()
    return False


send({"type": "ready", "worker": "fake", "version": "0.0-test", "protocol": 1, "stages": ["probe", "frames", "shots"],
      "ffmpeg": "/bin/true", "ffprobe": "/bin/true", "tonemap": False, "pid": os.getpid(),
      "versions": {"probe": 1, "frames": 1, "shots": 1}})
paused = False
for line in sys.stdin:
    message = json.loads(line)
    log(message)
    kind = message.get("type")
    if kind == "shutdown":
        break
    if kind == "pause":
        paused = True
        send({"type": "paused"})
        continue
    if kind == "resume":
        paused = False
        send({"type": "resumed"})
        continue
    if kind != "job":
        continue
    job_id, path = message["id"], message["path"]
    for stage in message["stages"]:
        send({"type": "stage_started", "id": job_id, "stage": stage})
        if stage == "probe":
            size = os.path.getsize(path)
            with open(path, "rb") as handle:
                head = handle.read(64)
            fingerprint = "s1-" + (head.hex() + "0" * 32)[:32]
            send({"type": "stage_done", "id": job_id, "stage": "probe", "result": {
                "fingerprint": fingerprint, "size": size, "duration": 600.0, "width": 1920, "height": 800,
                "display_aspect": 2.4, "fps": 24.0, "video_codec": "h264", "hdr": False, "transfer": "",
                "audio": [], "subtitles": [], "chapters": []}})
            continue
        if stage == "shots":
            sig = "80" * 64
            send({"type": "stage_done", "id": job_id, "stage": "shots", "result": {"fps": 6.0, "samples": 3600, "version": 1,
                  "shots": [{"s": 0.0, "e": 100.0, "k": "start", "g": sig}, {"s": 100.0, "e": 250.0, "k": "cut", "g": sig},
                            {"s": 250.0, "e": 600.0, "k": "dissolve", "g": "40" * 64}]}})
            continue
        resume = (message.get("resume") or {}).get("frames") or {}
        start = int(resume.get("next", 0))
        for i in range(start, 6):
            send({"type": "progress", "id": job_id, "stage": "frames", "done": i + 1, "total": 9})
            send({"type": "checkpoint", "id": job_id, "stage": "frames",
                  "cursor": {"version": 1, "total": 6, "next": i + 1, "candidates": []}})
            if behaviour == "crash":  # whatever the checkpoint says, this file always brings it down
                os._exit(3)
            if i == 2:
                if behaviour == "crash_once" and not crashed_before():
                    os._exit(3)
                if behaviour == "hang":
                    time.sleep(3600)
                if behaviour == "fail":
                    send({"type": "job_failed", "id": job_id, "stage": "frames", "code": "decode_failed",
                          "message": "no picture decoded", "retryable": False})
                    break
        else:
            out = message["output_dir"]
            os.makedirs(out, exist_ok=True)
            frames = []
            for t in (100.0, 250.0, 400.0):
                frame = os.path.join(out, f"f{int(t * 1000):09d}.jpg")
                with open(frame, "wb") as handle:
                    handle.write(b"\xff\xd8\xff\xd9")
                frames.append({"time": t, "path": frame, "width": 960, "height": 400, "luma": 0.3, "contrast": 0.2,
                               "sharpness": 300.0, "colourfulness": 0.1, "warmth": 0.0, "appeal": t / 1000,
                               "palette": [{"rgb": "#203040", "share": 1.0}]})
            send({"type": "stage_done", "id": job_id, "stage": "frames",
                  "result": {"frames": frames, "candidates": 6, "usable": 3, "rejected": {}, "hero": None}})
            continue
        break
    else:
        send({"type": "job_done", "id": job_id})
send({"type": "bye"})
