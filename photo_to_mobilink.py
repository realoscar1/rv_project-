"""Read one train ETA cell from a photo and publish a MobiLink lab DENM."""
import csv
import difflib
import argparse
import io
import json
import re
import subprocess
import sys
from pathlib import Path

try:
    # MobiLink modules (only needed to build/send DENMs; reading the board works without them).
    from protocol import encode_message
    from train_sim import DEFAULT_SCENARIO, build_denm_events, load_scenario, parse_time, transmit
    MOBILINK = True
except ImportError:
    MOBILINK = False
    DEFAULT_SCENARIO = None


# Add named regular expressions to extract additional details from each row.
EXTRA_FIELDS = {}  # Example: {"boarding": r"(?i)embarque"}
STATUS_RULES = {"Suprimido": "cancelled", "Nova hora": "revised_time",
                "Em embarque": "boarding", "A chegar": "arriving", "Horário CP": "scheduled", "Horario CP": "scheduled"}
# OCR often drops accents: map the unaccented reading back to the name shown on the board.
DESTINATIONS = {"ALCANTARA-TERRA": "ALCÂNTARA-TERRA", "LISBOA-APOLONIA": "LISBOA-APOLÓNIA",
                "PORTO-CAMPANHA": "PORTO-CAMPANHÃ", "EVORA": "ÉVORA", "GUIMARAES": "GUIMARÃES",
                "COVILHA": "COVILHÃ", "REGUA": "RÉGUA", "PORTIMAO": "PORTIMÃO",
                "PORTO-SAO BENTO": "PORTO-SÃO BENTO", "V.R.STO.ANTONIO": "V.R.STO.ANTÓNIO",
                "CAIS DO SODRE": "CAIS DO SODRÉ", "ALGES": "ALGÉS", "PACO DE ARCOS": "PAÇO DE ARCOS"}
HEADINGS = r"(PARTIDAS|CHEGADAS).*?(DEPARTURES|ARRIVALS)"
# Names shown on the simulated board. OCR drops spaces/accents and reads S as $:
# readings are compared without them and replaced by the name as displayed.
KNOWN_DESTINATIONS = [
    "LISBOA-ORIENTE", "LISBOA-APOLÓNIA", "PORTO-CAMPANHÃ", "PORTO-SÃO BENTO", "COIMBRA-B", "COIMBRA",
    "FARO", "BRAGA", "GUIMARÃES", "AVEIRO", "VIANA CASTELO", "RÉGUA", "SINTRA", "ALVERCA", "AZAMBUJA",
    "CASTANH.RIBATEJO", "ALCÂNTARA-TERRA", "TOMAR", "GUARDA", "ÉVORA", "COVILHÃ", "ENTRONCAMENTO",
    "FIGUEIRA DA FOZ", "LAGOS", "TAVIRA", "V.R.STO.ANTÓNIO", "PORTIMÃO", "ALBUFEIRA",
    "CAIS DO SODRÉ", "CASCAIS", "OEIRAS", "S.PEDRO ESTORIL", "ALGÉS", "CRUZ QUEBRADA", "CAXIAS",
    "PAÇO DE ARCOS", "SANTO AMARO",
]


def _key(text):
    import unicodedata
    text = unicodedata.normalize("NFKD", text.upper().replace("$", "S").replace("§", "S"))
    return re.sub(r"[^A-Z0-9]", "", "".join(c for c in text if not unicodedata.combining(c)))


_KNOWN = {_key(name): name for name in KNOWN_DESTINATIONS}


def canonical_destination(text):
    text = DESTINATIONS.get(text.upper(), text)
    key = _key(text)
    if key in _KNOWN:
        return _KNOWN[key]
    close = difflib.get_close_matches(key, _KNOWN, n=1, cutoff=0.85)
    return _KNOWN[close[0]] if close else text
TRAIN = r"[A-Z]{2,4} \d{3,5}"
SERVICES = ("AP", "IC", "IR", "REGI", "SUBU")   # service codes shown in the COMBOIO column
DIGIT_FIXES = str.maketrans("OoSs$lI|BZ", "0055511182")


def clean_train(text):
    """'SUBU16588', 'IC $44', '1C 5O3' -> 'SUBU 16588', 'IC 544', 'IC 503'."""
    text = re.sub(r"^[1I]C(?=\W|\d|$)", "IC", text.strip().upper())
    match = re.match(r"([A-Z]{2,4})\W*([0-9OSLIBZ$|]{3,5})\b", text.replace("$", "S"))
    if not match:
        return text.strip(" |")
    service = match.group(1)
    if service not in SERVICES:
        close = difflib.get_close_matches(service, SERVICES, n=1, cutoff=0.5)
        service = close[0] if close else service
    return f"{service} {match.group(2).translate(DIGIT_FIXES)}"
TIME = r"(?:[01]\d|2[0-3]):[0-5]\d"


def board_view(text):
    """Recognize only explicit, unambiguous arrivals/departures headings."""
    words = set(re.findall(r"[A-Z]+", text.upper()))
    arrivals = bool(words & {"CHEGADAS", "ARRIVALS"})
    departures = bool(words & {"PARTIDAS", "DEPARTURES"})
    return "arrivals" if arrivals and not departures else "departures" if departures and not arrivals else None


def clean_platform(text):
    text = text.strip().upper()
    return "LC" if text == "LC" else re.sub(r"\D", "", text)


def read_column(image, boxes, read_box, *, fast=True, whitelist=None):
    """Batch OCR with spatial row matching; fall back if any cell is ambiguous."""
    if not boxes:
        return []
    if not fast:
        return [read_box(*box) for box in boxes]
    from PIL import Image, ImageOps
    crops = [ImageOps.expand(ImageOps.autocontrast(image.crop(box)), border=15, fill=255)
             for box in boxes]
    gap = 30
    sheet = Image.new("L", (max(c.width for c in crops),
                            sum(c.height + gap for c in crops)), 255)
    bounds = []
    top = 0
    for crop in crops:
        sheet.paste(crop, (0, top))
        bounds.append((top, top + crop.height))
        top += crop.height + gap
    data = io.BytesIO()
    sheet.save(data, format="PNG")
    config = ["-c", f"tessedit_char_whitelist={whitelist}"] if whitelist else []
    try:
        result = subprocess.run(["tesseract", "stdin", "stdout", "--psm", "6", *config, "tsv"],
                                input=data.getvalue(), capture_output=True, timeout=60)
        if result.returncode:
            raise ValueError("Batch OCR failed")
        groups = [[] for _ in boxes]
        for word in csv.DictReader(result.stdout.decode().splitlines(), delimiter="\t", quoting=csv.QUOTE_NONE):
            if word["level"] != "5" or not word["text"].strip():
                continue
            y0, height = int(word["top"]), int(word["height"])
            center = y0 + height / 2
            matches = [i for i, (lo, hi) in enumerate(bounds) if lo <= center < hi]
            if len(matches) != 1:
                raise ValueError("Word outside expected cell")
            groups[matches[0]].append((int(word["left"]), word["text"].strip()))
        if any(not group for group in groups):
            raise ValueError("Missing cell in batch OCR")
        return [" ".join(word for _, word in sorted(group)) for group in groups]
    except (ValueError, KeyError, TypeError, OSError, subprocess.TimeoutExpired):
        return [read_box(*box) for box in boxes]


def read_board(photo, fast=True):
    """Fast mode batches platform/train cells; fast=False uses individual OCR calls."""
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
    columns = {}          # x-range of the LN and COMBOIO headings
    notices = 0
    for words in lines.values():
        line = " ".join(w[4] for w in words)
        upper = line.upper()
        view = board_view(line)
        if view:
            if metadata.get("view") not in (None, view):
                raise ValueError("Mixed arrivals and departures headings")
            title = re.search(HEADINGS, line, re.I)
            metadata["heading"] = title.group() if title else line
            metadata["view"] = view
            x,y,r,b,token = words[-1]
            if token.upper() not in ("DEPARTURES", "ARRIVALS"):
                clock = read_box(x-3,y-3,r+3,b+3,True)
                match = re.search(r"([01]\d|2[0-3])\D+([0-5]\d)", clock)
                metadata["clock"] = ":".join(match.groups()) if match else clock
            continue
        if ("DESTINO" in upper or "ORIGEM" in upper) and ("MBOI" in upper or "HORA" in upper):
            column_view = "arrivals" if "ORIGEM" in upper else "departures"
            if metadata.get("view") not in (None, column_view):
                raise ValueError("Board heading and column disagree")
            # Column x-ranges as laid out on the simulated board (used when OCR misreads the
            # small headings, e.g. "COMBOIO" -> "OMBOIO", "LN" -> "rT)" on a blurry photo).
            width = image.width
            platform_center = 0.53 * width
            columns = {"ln": (0.515 * width, 0.545 * width), "train": (0.585 * width, 0.705 * width)}
            ln = next((w for w in words if w[4].upper() == "LN"), None)
            if ln:
                platform_center = (ln[0]+ln[2])/2
                columns["ln"] = (ln[0], ln[2])
            train_head = next((w for w in words if "MBOI" in w[4].upper()), None)
            if train_head:
                columns["train"] = (train_head[0], train_head[2])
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
        if not digits and len(columns) == 2:
            # First pass missed the platform/train: read them at the heading columns.
            y0, b0 = words[0][1], words[0][3]           # row height from the time
            y0, b0 = round(y0 - (b0 - y0) * 0.3), round(b0 + (b0 - y0) * 0.3)
            lx0, lx1 = columns["ln"]
            pad = lx1 - lx0
            cx0, cx1 = columns["train"]
            cpad = (cx1 - cx0) * 0.25
            left = [w for w in words if (w[0] + w[2]) / 2 < lx0 - pad]
            right = [w for w in words if w[0] > cx1 + cpad]
            ln_box = (round(lx0 - pad), y0, round(lx1 + pad), b0)
            ln_text = clean_platform(read_box(*ln_box))
            if ln_text:
                words = left + [(*ln_box, ln_text),
                                (round(cx0 - cpad), y0, round(cx1 + cpad), b0, "TRAIN")] + right   # text re-read below
                digits = [len(left)]
        if not digits:
            # One unreadable row should not discard the whole photo in live mode.
            metadata.setdefault("skipped_rows", []).append(line)
            continue
        idx = min(digits, key=lambda i: abs((words[i][0]+words[i][2])/2-platform_center))
        x,y,r,b,_ = words[idx]
        # Text under LN is large and yellow. A tight second pass resolves narrow digits.
        platform_box = (x-5,y-4,r+5,b+4)
        first_platform = clean_platform(words[idx][4])
        platform = None
        train_words = words[idx+1:]
        if not train_words:
            metadata.setdefault("skipped_rows", []).append(line)
            continue
        # Drop specks read between the platform and the train number (e.g. "i").
        while len(train_words) > 1 and len(re.sub(r"\W", "", train_words[0][4])) < 2:
            train_words = train_words[1:]
        # The service and number can be joined by OCR or detected as two words.
        count = 2 if len(train_words)>1 and re.fullmatch(r"\d{3,6}",train_words[1][4]) else 1
        group = train_words[:count]
        train_box = (group[0][0]-4,min(w[1] for w in group)-5,
                     group[-1][2]+4,max(w[3] for w in group)+5)
        first_pass = " ".join(w[4] for w in group)
        train = None
        destination = " ".join(w[4] for w in words[:idx])[start.end():]
        destination = re.sub(r"\s+[|0-9]$", "", destination).strip(" |")
        destination = canonical_destination(destination)
        remarks = " ".join(w[4] for w in train_words[count:])
        status = None
        for phrase, rule_status in STATUS_RULES.items():
            # OCR may drop the space ("NOVAHORA", "Emembarque"): match letters, not spacing.
            found = re.search(r"\s*".join(map(re.escape, phrase.replace(" ", ""))), remarks, re.I)
            if found:
                # Drop the operator icon read before the remark and restore the spacing.
                canonical = phrase.upper() if phrase == "Nova hora" else phrase
                remarks = canonical + remarks[found.end():]
                status = rule_status
                break
        row = dict(scheduled=start.group(), destination=destination,
                   platform=platform, train=train, observations=remarks)
        for name, pattern in EXTRA_FIELDS.items():
            match = re.search(pattern, line)
            row[name] = match.group() if match else None
        if status is None:
            # Blurry "NOVA HORA" reads as "NOMAHORA", "NOWAHORA"...: HORA followed by a time.
            fuzzy = re.search(r"HORA\W*(" + TIME + ")", remarks, re.I)
            if fuzzy:
                remarks, status = f"NOVA HORA: {fuzzy.group(1)}", "revised_time"
                row["observations"] = remarks
        row["status"] = status
        observations = row["observations"]
        if row["status"] is None:
            # Only the green operator icon (read as 1-3 stray characters) means no remark.
            if len(re.sub(r"\W", "", observations)) <= 3:
                row["status"], row["observations"] = "on_time", ""
            else:
                row["status"] = "unknown"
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
        row["_cells"] = (platform_box, first_platform, train_box, first_pass)
        rows.append(row)
    if not rows or metadata.get("view") not in ("arrivals", "departures"):
        raise ValueError("Could not read an unambiguous board heading and rows.")
    platforms = read_column(image, [r["_cells"][0] for r in rows], read_box,
                            fast=fast, whitelist="0123456789LC")
    trains = read_column(image, [r["_cells"][2] for r in rows], read_box, fast=fast)
    for row, platform, train in zip(rows, platforms, trains):
        _, first_platform, _, first_pass = row.pop("_cells")
        row["platform"] = clean_platform(platform) or first_platform
        train = re.sub(r"^[1I]C\\s*", "IC ", train, flags=re.I)
        train = next((t for t in map(clean_train, (train, first_pass)) if re.fullmatch(TRAIN, t)),
                     clean_train(train) or clean_train(first_pass))
        row["train"] = "" if train == "TRAIN" else train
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
    parser.add_argument("--board", action="store_true", help="Read the complete departures board as JSON")
    parser.add_argument("--slow", action="store_true", help="Use individual OCR calls for diagnostic comparison")
    args = parser.parse_args()
    if args.send:
        parser.error("Use camera_bridge.py or painel_cam.py to publish through the shared dashboard.")
    try:
        if args.board:
            if args.send:
                parser.error("The controller needs an arrival ETA. Board mode reports departures.")
            print(json.dumps(read_board(args.photo, fast=not args.slow), ensure_ascii=False, indent=2))
            return 0
        if not MOBILINK:
            parser.error("ETA mode needs protocol.py and train_sim.py next to this script. "
                         "Use --board to only read the board.")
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
