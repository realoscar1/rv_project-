"""Read one train ETA cell from a photo, or live from the Raspberry Pi camera, and publish a MobiLink lab DENM.

Modes
  Photo  (as before):  python3 photo_to_mobilink_PP.py cell.jpg --observed-at 2026-11-30T10:30:00+00:00
  Camera (every 10 s): python3 photo_to_mobilink_PP.py --camera --crop 1205,228,1305,262
  Photos from another script: python3 photo_to_mobilink_PP.py --watch /home/pi/Documents/projeto --crop ...
  One photo to find the crop box: python3 photo_to_mobilink_PP.py --snapshot foto.jpg
"""
import argparse
import re
import shutil
import subprocess
import sys
import time
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path

try:
    # MobiLink modules: needed to evaluate the delay and send the DENM.
    from protocol import encode_message
    from train_sim import DEFAULT_SCENARIO, build_denm_events, load_scenario, parse_time, transmit
    MOBILINK = True
except ImportError:
    MOBILINK = False
    DEFAULT_SCENARIO = None

TIME = re.compile(r"([01]?\d|2[0-3])\s*[:.]\s*([0-5]\d)")


# ---------------------------------------------------------------------------
#  OCR
# ---------------------------------------------------------------------------

def read_eta(photo):
    """Photo mode (unchanged): the image must contain only one HH:MM time."""
    result = subprocess.run(
        ["tesseract", str(photo.resolve()), "stdout", "--psm", "7"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    if result.returncode:
        raise ValueError(result.stderr.strip() or "Tesseract could not read the image.")
    text = result.stdout.strip()
    print(f"Photo text: {text!r}", file=sys.stderr)
    match = re.fullmatch(r"([01]?\d|2[0-3])\s*:\s*([0-5]\d)", text)
    if not match:
        raise ValueError("Crop the predicted arrival cell to one HH:MM time and retry.")
    return tuple(map(int, match.groups()))


def prepare_cell(photo, crop, out):
    """Crop the ETA cell and make it OCR friendly: grey, high contrast, dark text on white, larger."""
    from PIL import Image, ImageOps, ImageStat

    with Image.open(photo) as img:
        cell = ImageOps.exif_transpose(img).convert("L")
    if crop:
        left, top, right, bottom = crop
        if right > cell.width or bottom > cell.height:
            raise ValueError(f"--crop {left},{top},{right},{bottom} is outside the photo "
                             f"({cell.width}x{cell.height})")
        cell = cell.crop(crop)
        cell.save(Path(out).with_name("eta_cell_raw.png"))   # what the crop sees, to check it
    cell = ImageOps.autocontrast(cell, cutoff=2)
    if ImageStat.Stat(cell).mean[0] < 128:      # light text on the dark board: invert
        cell = ImageOps.invert(cell)
    scale = max(1, round(120 / max(1, cell.height)))
    cell = cell.resize((cell.width * scale, cell.height * scale), Image.Resampling.LANCZOS)
    cell = ImageOps.expand(cell, border=25, fill=255)
    cell.save(out)


def last_time(text):
    """Rightmost complete HH:MM in the text.

    'NOVA HORA: 10:20' -> 10:20 ; '4:11:04' (end of 'HORA:' read as 4) -> 11:04, not 04:11.
    """
    candidates = []
    for m in re.finditer(r"(?=(([01]?\d|2[0-3])\s*[:.]\s*([0-5]\d)))", text):
        end = m.start() + len(m.group(1))
        if end < len(text) and text[end].isdigit():
            continue                              # '10:201' is not a time
        candidates.append((end, len(m.group(1)), int(m.group(2)), int(m.group(3))))
    if not candidates:
        return None
    end, length, hour, minute = max(candidates)   # rightmost, then longest (11:04 beats 1:04)
    return hour, minute


def read_eta_live(cell):
    """Camera mode: tolerant reading. Accepts '10:20', '10.20' or 'NOVA HORA: 10:20'."""
    attempts = (["-c", "tessedit_char_whitelist=0123456789:"], [])   # digits only first, then free text
    texts = []
    for extra in attempts:
        result = subprocess.run(
            ["tesseract", str(cell), "stdout", "--psm", "7", *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        if result.returncode:
            raise ValueError(result.stderr.strip() or "Tesseract could not read the image.")
        text = result.stdout.strip()
        texts.append(text)
        found = last_time(text)
        if found:
            return found[0], found[1], text
    raise ValueError(f"no HH:MM in {texts!r}")


# ---------------------------------------------------------------------------
#  Evaluation (MobiLink)
# ---------------------------------------------------------------------------

def eta_from(observed, hour, minute):
    eta = observed.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if eta < observed - timedelta(hours=12):    # board shows 00:10 at 23:55 -> next day
        eta += timedelta(days=1)
    return eta


def evaluate(scenario, observed, eta):
    scenario["train"]["updates"] = [{"timestamp": observed.isoformat(), "eta": eta.isoformat()}]
    return build_denm_events(scenario)


def controller(args, scenario):
    config = scenario["controller"]
    host = args.host or config["listen_host"]
    port = config["listen_port"] if args.port is None else args.port
    if not 1 <= port <= 65535:
        raise ValueError("Port must be between 1 and 65535.")
    return host, port


# ---------------------------------------------------------------------------
#  Camera
# ---------------------------------------------------------------------------

def open_camera():
    from picamera2 import Picamera2

    if not Picamera2.global_camera_info():
        raise SystemExit("No camera detected. Check with: rpicam-hello --list-cameras "
                         "(power off, reseat the ribbon cable, camera_auto_detect=1).")
    try:
        picam2 = Picamera2()
    except RuntimeError as exc:
        raise SystemExit(f"Could not open the camera ({exc}). Is another script using it "
                         "(painel_cam.py, alinhar_camera.py, live_cam.py)?")
    picam2.configure(picam2.create_still_configuration(main={"size": (1920, 1080)}))
    picam2.start()
    if "AfMode" in picam2.camera_controls:      # Camera Module 3: keep the board in focus
        from libcamera import controls
        picam2.set_controls({"AfMode": controls.AfModeEnum.Continuous})
        print("Autofocus: continuous")
    time.sleep(3)                                # let exposure and focus settle
    return picam2


class CameraSource:
    """This script owns the camera and takes the photos."""

    def __init__(self, photo_dir, max_photos):
        self.dir, self.max = photo_dir, max_photos
        self.dir.mkdir(parents=True, exist_ok=True)
        self.ring = deque(sorted(self.dir.glob("foto_*.jpg")))
        self.picam2 = open_camera()

    def next(self):
        observed = datetime.now().astimezone()
        path = self.dir / f"foto_{observed:%Y%m%d_%H%M%S}.jpg"
        self.picam2.capture_file(str(path))
        self.ring.append(path)
        while len(self.ring) > self.max:
            self.ring.popleft().unlink(missing_ok=True)
        return path, observed

    def close(self):
        self.picam2.stop()


class WatchSource:
    """Another script (timelapse_teste.py) owns the camera: read the newest photo it saved."""

    def __init__(self, folder):
        if not folder.is_dir():
            raise SystemExit(f"Folder not found: {folder}")
        self.dir, self.last = folder, None

    def next(self):
        now = time.time()
        # newest photo that is at least 1 s old (so it is not still being written)
        photos = [p for p in self.dir.glob("foto_*.jpg") if now - p.stat().st_mtime > 1]
        if not photos:
            print("waiting for photos...", flush=True)
            return None
        newest = max(photos, key=lambda p: p.stat().st_mtime)
        if newest == self.last:
            return None                          # no new photo since last cycle
        self.last = newest
        observed = datetime.fromtimestamp(newest.stat().st_mtime).astimezone()
        return newest, observed

    def close(self):
        pass


def run_snapshot(path):
    picam2 = open_camera()
    try:
        picam2.capture_file(str(path))
    finally:
        picam2.stop()
    print(f"Saved {path} (1920x1080). Open it on the PC (Paint/GIMP show the pixel position) and note "
          "the corners of the ETA cell: --crop left,top,right,bottom")


def run_camera(args):
    if not shutil.which("tesseract"):
        raise SystemExit("tesseract is not installed on this Pi (install the .deb files offline first).")
    if not args.crop:
        print("WARNING: no --crop given, the whole photo will be read. Use --snapshot to find the cell.")
    scenario = load_scenario(args.scenario) if MOBILINK else None
    if scenario is None:
        print("protocol.py / train_sim.py not found: only reading the ETA (no evaluation, nothing sent).")
    elif args.send:
        host, port = controller(args, scenario)
        print(f"Sending enabled to {host}:{port} (trip {scenario['train']['trip_id']}), "
              f"only when a new ETA is read {args.confirm}x in a row.")

    readings = deque(maxlen=args.confirm)      # last ETAs read, to confirm before acting
    last_sent = None
    if args.watch:
        source = WatchSource(Path(args.watch))
        print(f"Reading the newest foto_*.jpg in {args.watch} every {args.interval:g}s "
              "(photos taken by another script, e.g. timelapse_teste.py). Ctrl+C to stop.")
    else:
        source = CameraSource(Path(args.photo_dir), args.max_photos)
        print(f"Photo every {args.interval:g}s into {args.photo_dir} (last {args.max_photos} kept). Ctrl+C to stop.")
    work_dir = Path("/dev/shm") if Path("/dev/shm").is_dir() else Path(".")
    next_shot = time.monotonic()
    try:
        while True:
            wait = next_shot - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            next_shot = max(next_shot + args.interval, time.monotonic())

            shot = source.next()
            if shot is None:
                continue
            path, observed = shot

            stamp = f"[{observed:%H:%M:%S}]"
            cell = work_dir / "eta_cell.png"
            try:
                prepare_cell(path, args.crop, cell)
                hour, minute, text = read_eta_live(cell)
            except ValueError as exc:
                readings.clear()
                print(f"{stamp} no time read ({exc}). Check the crop: {work_dir}/eta_cell_raw.png "
                      f"and the photo {path}", flush=True)
                continue

            eta = eta_from(observed, hour, minute)
            readings.append(eta)
            confirmed = len(readings) == args.confirm and len(set(readings)) == 1
            status = "confirmed" if confirmed else f"waiting {len(readings)}/{args.confirm}"
            print(f"{stamp} ETA read {eta:%H:%M} ({text!r}) {status}", flush=True)

            if not confirmed or scenario is None or eta == last_sent:
                continue
            events = evaluate(scenario, observed, eta)
            if not events:
                print(f"{stamp} no positive delay for the configured trip, nothing to send.", flush=True)
                last_sent = eta
                continue
            print(encode_message(events[0]).decode().rstrip(), flush=True)
            if args.send:
                host, port = controller(args, scenario)
                transmit(events, "tcp", host, port, 0)
                print(f"{stamp} DENM sent to {host}:{port}", flush=True)
            last_sent = eta
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        source.close()


# ---------------------------------------------------------------------------

def parse_crop(value):
    try:
        left, top, right, bottom = (int(v) for v in value.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("use --crop left,top,right,bottom (pixels, e.g. 1205,228,1305,262)")
    if left < 0 or top < 0 or right <= left or bottom <= top:
        raise argparse.ArgumentTypeError("right/bottom must be larger than left/top")
    return left, top, right, bottom


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("photo", type=Path, nargs="?", help="cropped ETA cell (photo mode)")
    parser.add_argument("--observed-at",
                        help="Time of observation in the board's timezone, including UTC offset (photo mode)")
    parser.add_argument("--camera", action="store_true", help="take photos with the Pi camera and evaluate each one")
    parser.add_argument("--watch", metavar="FOLDER",
                        help="like --camera, but read the newest foto_*.jpg saved by another script (e.g. timelapse_teste.py)")
    parser.add_argument("--snapshot", type=Path, help="take one photo, save it and exit (to find --crop)")
    parser.add_argument("--crop", type=parse_crop, help="ETA cell in the camera photo: left,top,right,bottom")
    parser.add_argument("--interval", type=float, default=10, help="seconds between photos (10)")
    parser.add_argument("--photo-dir", default="/dev/shm/fotos", help="where photos are kept (RAM by default)")
    parser.add_argument("--max-photos", type=int, default=5, help="photos kept in the folder (5)")
    parser.add_argument("--confirm", type=int, default=2,
                        help="same ETA must be read in this many photos in a row before acting (2)")
    parser.add_argument("--scenario", type=Path, default=DEFAULT_SCENARIO)
    parser.add_argument("--send", action="store_true",
                        help="photo mode: confirm interactively and send. Camera mode: send automatically on each new ETA")
    parser.add_argument("--host", help="Controller address (default: scenario listen_host)")
    parser.add_argument("--port", type=int, help="Controller port (default: scenario listen_port)")
    args = parser.parse_args()
    if args.send:
        parser.error("Diagnostic only: publish with camera_bridge.py or painel_cam.py.")
    if args.confirm < 2 or args.max_photos < 1 or args.interval <= 0:
        parser.error("Require at least two confirmations, a positive interval and buffer size.")

    try:
        if args.snapshot:
            return run_snapshot(args.snapshot) or 0
        if args.camera or args.watch:
            if args.send and not MOBILINK:
                parser.error("--send needs protocol.py and train_sim.py next to this script")
            return run_camera(args) or 0

        # Photo mode (original behaviour)
        if not args.photo or not args.observed_at:
            parser.error("photo mode needs a photo and --observed-at (or use --camera / --watch / --snapshot)")
        if not MOBILINK:
            parser.error("photo mode needs protocol.py and train_sim.py next to this script")
        scenario = load_scenario(args.scenario)
        observed = parse_time(args.observed_at, "observed-at")
        hour, minute = read_eta(args.photo)
        eta = eta_from(observed, hour, minute)
        events = evaluate(scenario, observed, eta)
        if not events:
            print("No positive delay for the configured trip. No message sent.")
            return 0
        print(encode_message(events[0]).decode().rstrip(), flush=True)
        if args.send:
            host, port = controller(args, scenario)
            trip = scenario["train"]["trip_id"]
            if input(f"Send {trip} ETA {eta:%H:%M} to {host}:{port}? [y/N] ").strip().lower() == "y":
                transmit(events, "tcp", host, port, 0)
            else:
                print("Cancelled.")
        return 0
    except FileNotFoundError as exc:
        parser.exit(1, f"Missing executable or file: {exc}\n")
    except (ValueError, KeyError, OSError, EOFError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"Photo input error: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
