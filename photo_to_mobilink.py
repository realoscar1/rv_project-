"""Read one train ETA cell from a photo and publish a MobiLink lab DENM."""
import csv
import argparse
import io
import json
import re
import subprocess
import sys
from pathlib import Path

from protocol import encode_message
from train_sim import DEFAULT_SCENARIO, build_denm_events, load_scenario, parse_time, transmit


# Add named regular expressions to extract additional details from each row.
EXTRA_FIELDS = {}  # Example: {"boarding": r"(?i)embarque"}
STATUS_RULES = {"Suprimido": "cancelled", "Nova hora": "revised_time", "Horário CP": "scheduled", "Horario CP": "scheduled"}
DESTINATIONS = {"ALCANTARA-TERRA": "ALCÂNTARA-TERRA", "LISBOA-APOLONIA": "LISBOA-APOLÓNIA"}
TIME = r"(?:[01]\d|2[0-3]):[0-5]\d"


def board_view(text):
    """Recognize only explicit arrival/departure headings, never infer from a row."""
    words = set(re.findall(r"[A-Z]+", text.upper()))
    arrivals = bool(words & {"CHEGADAS", "ARRIVALS"})
    departures = bool(words & {"PARTIDAS", "DEPARTURES"})
    return "arrivals" if arrivals and not departures else "departures" if departures and not arrivals else None


def read_board(photo):
    from PIL import Image, ImageOps

    def recognize(image, mode, output=None):
        data = io.BytesIO()
        image.save(data, format="PNG")
        command = ["tesseract", "stdin", "stdout", "--psm", str(mode)]
        if output:
            command.append(output)
        result = subprocess.run(command, input=data.getvalue(), capture_output=True, timeout=60)
        if result.returncode:
            raise ValueError(result.stderr.decode(errors="replace"))
        return result.stdout.decode().strip()

    with Image.open(photo) as source:
        green = ImageOps.exif_transpose(source).convert("RGB").getchannel("G")
    image = ImageOps.invert(ImageOps.autocontrast(green.resize(
        (2100, round(2100 * green.height / green.width)), Image.Resampling.BICUBIC)))
    lines = {}
    for word in csv.DictReader(recognize(image, 6, "tsv").splitlines(), delimiter="\t", quoting=csv.QUOTE_NONE):
        if word["level"] == "5" and word["text"].strip():
            key = tuple(word[k] for k in ("block_num", "par_num", "line_num"))
            x, y, w, h = (int(word[k]) for k in ("left", "top", "width", "height"))
            lines.setdefault(key, []).append((x, y, x+w, y+h, word["text"].strip()))

    def read_box(left, top, right, bottom, invert=False):
        crop = image.crop((left, top, right, bottom))
        if invert:
            crop = ImageOps.invert(crop)
        return recognize(ImageOps.expand(ImageOps.autocontrast(crop), border=15, fill=255), 7)

    metadata = {}
    rows = []
    platform_center = None
    notices = 0
    for words in lines.values():
        line = " ".join(w[4] for w in words)
        view = board_view(line)
        if view:
            if metadata.get("view") not in (None, view):
                raise ValueError("Mixed arrivals and departures headings")
            metadata["view"] = view
            title = re.search(r"(?:PARTIDAS.*?DEPARTURES|CHEGADAS.*?ARRIVALS)", line, re.I)
            metadata["heading"] = title.group() if title else line
            x,y,r,b,token = words[-1]
            if token.upper() not in ("DEPARTURES", "ARRIVALS", "PARTIDAS", "CHEGADAS"):
                clock = read_box(x-3,y-3,r+3,b+3,True)
                match = re.search(r"([01]\d|2[0-3])\D+([0-5]\d)", clock)
                metadata["clock"] = ":".join(match.groups()) if match else clock
            continue
        if ("DESTINO" in line.upper() or "ORIGEM" in line.upper()) and "COMBOIO" in line.upper():
            ln = next((w for w in words if w[4].upper().strip(".:") in ("LN", "LINHA")), None)
            if ln:
                platform_center = (ln[0]+ln[2])/2
            continue
        if platform_center is None:
            continue
        start = re.match(TIME, line)
        if not start:
            if rows and not re.search(r"\d", line):
                notices += 1
                metadata[f"notice_line_{notices}"] = line.strip(" |")
            continue
        digits = [i for i,w in enumerate(words) if re.fullmatch(r"\W*\d{1,2}[\W_]*|LC", w[4], re.I)]
        if not digits:
            raise ValueError(f"Unable to locate the platform in row: {line}")
        idx = min(digits, key=lambda i: abs((words[i][0]+words[i][2])/2-platform_center))
        x,y,r,b,_ = words[idx]
        # Text under LN is large and yellow. A tight second pass resolves narrow digits.
        platform = read_box(x-5,y-4,r+5,b+4)
        train_words = words[idx+1:]
        if not train_words:
            raise ValueError(f"Missing train details in row: {line}")
        # The service and number can be joined by OCR or detected as two words.
        count = 2 if len(train_words)>1 and re.fullmatch(r"\d{3,6}",train_words[1][4]) else 1
        group = train_words[:count]
        train = read_box(group[0][0]-4,min(w[1] for w in group)-5,
                         group[-1][2]+4,max(w[3] for w in group)+5)
        train = re.sub(r"^[1I]C\s*", "IC ", train, flags=re.I)
        destination = " ".join(w[4] for w in words[:idx])[start.end():]
        destination = re.sub(r"\s+[|0-9]$", "", destination).strip(" |")
        remarks = " ".join(w[4] for w in train_words[count:])
        for phrase in STATUS_RULES:
            pos = remarks.casefold().find(phrase.casefold())
            if pos >= 0:
                remarks = remarks[pos:]
                break
        row = dict(scheduled=start.group(), destination=destination,
                   platform=platform, train=train, observations=remarks)
        for name, pattern in EXTRA_FIELDS.items():
            match = re.search(pattern, line)
            row[name] = match.group() if match else None
        observations = row["observations"]
        row["status"] = next((status for phrase, status in STATUS_RULES.items()
                              if phrase.casefold() in observations.casefold()), "unknown")
        row["revised_time"] = None
        row["revised_departure"] = None
        row["delay_minutes"] = None
        time_pattern = r"(?:[01]\d|2[0-3]):[0-5]\d"
        revised = re.search(time_pattern, observations)
        if row["status"] == "revised_time" and revised and re.fullmatch(time_pattern, row["scheduled"]):
            def minutes(value):
                hours, mins = map(int, value.split(":"))
                return hours * 60 + mins
            row["revised_time"] = revised.group()
            if metadata.get("view") == "arrivals":
                row["revised_arrival"] = revised.group()
            elif metadata.get("view") == "departures":
                row["revised_departure"] = revised.group()
            row["delay_minutes"] = (minutes(revised.group()) - minutes(row["scheduled"])) % 1440
        rows.append(row)
    if not rows or metadata.get("view") not in ("arrivals", "departures"):
        raise ValueError("Could not read an unambiguous arrivals/departures board and its rows.")
    return {**metadata, metadata["view"]: rows}


def read_eta(photo):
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("photo", type=Path)
    parser.add_argument("--observed-at", 
                        help="Time of observation in the board's timezone, including UTC offset")
    parser.add_argument("--scenario", type=Path, default=DEFAULT_SCENARIO)
    parser.add_argument("--send", action="store_true", help="Confirm interactively and send via TCP")
    parser.add_argument("--host", help="Controller address (default: scenario listen_host)")
    parser.add_argument("--port", type=int, help="Controller port (default: scenario listen_port)")
    parser.add_argument("--board", action="store_true", help="Read the complete arrivals or departures board as JSON")
    args = parser.parse_args()
    try:
        if args.board:
            if args.send:
                parser.error("Board mode is read-only. Use painel_cam.py or camera_bridge.py to submit validated arrivals.")
            print(json.dumps(read_board(args.photo), ensure_ascii=False, indent=2))
            return 0
        if not args.observed_at:
            parser.error("--observed-at is required for a cropped arrival ETA")
        scenario = load_scenario(args.scenario)
        observed = parse_time(args.observed_at, "observed-at")
        hour, minute = read_eta(args.photo)
        eta = observed.replace(hour=hour, minute=minute, second=0, microsecond=0)
        scenario["train"]["updates"] = [{"timestamp": observed.isoformat(), "eta": eta.isoformat()}]
        events = build_denm_events(scenario)
        if not events:
            print("No positive delay for the configured trip. No message sent.")
            return 0
        print(encode_message(events[0]).decode().rstrip(), flush=True)
        if args.send:
            config = scenario["controller"]
            host = args.host or config["listen_host"]
            port = config["listen_port"] if args.port is None else args.port
            if not 1 <= port <= 65535:
                raise ValueError("Port must be between 1 and 65535.")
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
