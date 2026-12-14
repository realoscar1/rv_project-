"""Raspberry Pi: câmara a ler o painel de horários.

Um só processo (a câmara só pode ser aberta por um processo de cada vez):
  * stream ao vivo em http://<pi>:8000 (com a última leitura e o acerto do OCR)
  * foto a cada 5 s, guardada em RAM (/dev/shm) num buffer circular de 5 fotos
  * recorte + endireitamento do ecrã pelos 4 cantos (definidos clicando no stream)
  * autofoco contínuo rápido (quando suportado), sem bloquear cada captura
  * OCR com photo_to_mobilink.read_board
  * votação: um comboio só é aceite quando 2 das 3 últimas fotos concordam
  * eventos (supressões, novas horas) só quando algo muda → eventos.jsonl
  * opcional: comparação com os dados verdadeiros do painel (/api/current) → acerto.csv
  * opcional: publicação de chegada validada no dashboard, que gera DENM em TCP

Exemplos:
  python3 painel_cam.py
  python3 painel_cam.py --truth http://192.168.1.50:8000/api/current
  python3 painel_cam.py --help  # envio requer mapeamento explícito e URL do dashboard
"""
import argparse
import csv
import io
import json
import logging
import math
import os
import re
import socketserver
import threading
import time
import unicodedata
import urllib.request
from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta
from http import server
from pathlib import Path
from threading import Condition

from PIL import Image
from camera_focus import configure_focus, capture_focused

FIELDS = ("scheduled", "destination", "platform", "train", "status", "revised")
COMPARE = ("scheduled", "destination", "platform", "train", "status")
ALERT_STATUSES = {"cancelled", "revised_time"}
TRAIN = r"[A-Z]{2,4} \d{3,5}"
BASE = Path(__file__).resolve().parent

try:
    from alinhar_camera import detect_panel     # deteção automática do ecrã (mesma do alinhamento)
except ImportError:
    detect_panel = None


# =====================================================================
#  Processamento (funções puras: podem ser testadas sem câmara)
# =====================================================================

def validate_corners(corners, width=1920, height=1080):
    """Reject invalid or self-intersecting polygons before changing the crop."""
    if not isinstance(corners, list) or len(corners) != 4:
        raise ValueError("Expected four corners (TL, TR, BR, BL)")
    points = []
    for pt in corners:
        if not isinstance(pt, (tuple, list)) or len(pt) != 2 or any(
                type(x) not in (int, float) or not math.isfinite(x) for x in pt):
            raise ValueError("Invalid corner")
        x, y = pt
        if not 0 <= x < width or not 0 <= y < height:
            raise ValueError("Corner outside image")
        points.append([x, y])
    edges = [((points[(i+1)%4][0]-points[i][0]), (points[(i+1)%4][1]-points[i][1])) for i in range(4)]
    crosses = [edges[i][0]*edges[(i+1)%4][1]-edges[i][1]*edges[(i+1)%4][0] for i in range(4)]
    if min(crosses) <= 0:
        raise ValueError("Corners must form a clockwise convex polygon")
    return points


def straighten(image, corners, width=1920):
    """Recorta o ecrã e corrige a perspetiva. corners = [TL, TR, BR, BL] em píxeis da foto."""
    if not corners:
        return image
    (tlx, tly), (trx, try_), (brx, bry), (blx, bly) = validate_corners(corners, image.width, image.height)
    dist = lambda ax, ay, bx, by: ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5
    w = (dist(tlx, tly, trx, try_) + dist(blx, bly, brx, bry)) / 2
    h = (dist(tlx, tly, blx, bly) + dist(trx, try_, brx, bry)) / 2
    if not math.isfinite(w) or not math.isfinite(h) or w < 1 or h < 1:
        raise ValueError("Invalid panel corners")
    size = (width, max(1, round(width * h / w)))
    # QUAD: canto superior esquerdo, inferior esquerdo, inferior direito, superior direito
    return image.transform(size, Image.Transform.QUAD,
                           (tlx, tly, blx, bly, brx, bry, trx, try_),
                           Image.Resampling.BICUBIC)


class AutoCorners:
    """Deteta o ecrã em cada foto e suaviza (mediana das últimas deteções) para não tremer."""

    def __init__(self, keep=3):
        self.recent = deque(maxlen=keep)

    def update(self, image):
        if detect_panel is None:
            return None
        corners, _title = detect_panel(image)
        if not corners:
            self.recent.clear()
            return None
        if corners:
            try:
                validate_corners(corners, image.width, image.height)
            except ValueError:
                self.recent.clear()
                return None
            # câmara mexeu muito? recomeça a média
            if self.recent and max(abs(a - b) for p, q in zip(corners, self.recent[-1])
                                   for a, b in zip(p, q)) > 60:
                self.recent.clear()
            self.recent.append(corners)
        if not self.recent:
            return None
        return [[int(sorted(c[i][k] for c in self.recent)[len(self.recent) // 2]) for k in (0, 1)]
                for i in range(4)]


def norm(value):
    """Normaliza texto para comparar: maiúsculas, sem acentos, sem espaços/pontuação."""
    if value is None:
        return ""
    text = unicodedata.normalize("NFKD", str(value))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^A-Z0-9]", "", text.upper())


def ocr_rows(board):
    """Converte a saída de read_board numa lista uniforme de comboios."""
    view = board.get("view")
    if view not in ("arrivals", "departures"):
        return []
    rows = board.get(view) or []
    return [{
        "scheduled": r["scheduled"],
        "destination": r["destination"],
        "platform": str(r.get("platform") or "").strip().upper(),
        "train": re.sub(r"\s+", " ", r["train"] or "").strip().upper(),
        "status": r["status"],
        "revised": r.get("revised_time") or r.get("revised_arrival") or r.get("revised_departure"),
    } for r in rows]


def truth_rows(truth):
    return [{
        "scheduled": t["scheduled"], "destination": t["destination"],
        "platform": t["platform"], "train": t["train"],
        "status": t["status"], "revised": t["revised_time"],
    } for t in truth["trains"]]


def compare(read, truth):
    """Acerto por campo. As linhas são emparelhadas pela hora programada."""
    by_time = {r["scheduled"]: r for r in read}
    result = {"rows_truth": len(truth), "rows_read": len(read),
              "rows_matched": 0, **{f: 0 for f in COMPARE}}
    for t in truth:
        r = by_time.get(t["scheduled"])
        if not r:
            continue
        result["rows_matched"] += 1
        for f in COMPARE:
            result[f] += norm(r[f]) == norm(t[f])
    total = len(truth) or 1
    result["accuracy"] = round(sum(result[f] for f in COMPARE) / (total * len(COMPARE)), 3)
    return result


def consensus(history, min_votes=2):
    """Vote by scheduled time AND train identity, at most once per photo.

    The latest photo must agree with the winning status/ETA. A bad photo
    counts as an empty frame, and cannot trigger a new transfer event.
    """
    seen = defaultdict(list)
    latest = {}
    for frame_index, frame in enumerate(history):
        groups = defaultdict(list)
        for row in frame:
            scheduled = row.get("scheduled", "")
            train = norm(row.get("train"))
            if not isinstance(scheduled, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", scheduled) or not train:
                continue
            origin = norm(row.get("destination"))
            if not origin:
                continue
            groups[(scheduled, train, origin)].append(row)
        for key, candidates in groups.items():
            if len(candidates) != 1:
                continue  # ambiguous duplicate rows do not vote
            row = candidates[0]
            seen[key].append(row)
            if frame_index == len(history) - 1:
                latest[key] = row
    accepted = []
    for key, rows in seen.items():
        if len(rows) < min_votes or key not in latest:
            continue
        def state(row):
            return (row.get("status"), row.get("revised") if row.get("status") == "revised_time" else None)
        counts = Counter(state(row) for row in rows)
        (status, revised), votes = counts.most_common(1)[0]
        if votes < min_votes or state(latest[key]) != (status, revised):
            continue
        merged = dict(latest[key], votes=len(rows), state_votes=votes,
                      status=status, revised=revised)
        accepted.append(merged)
    return sorted(accepted, key=lambda row: (row["scheduled"], norm(row["train"])))


def detect_changes(rows, known):
    """Log newly observed revised times or cancellations, without duplicate events."""
    events = []
    for row in rows:
        key = (row["scheduled"], norm(row["train"]), norm(row.get("destination")))
        state = (row["status"], row["revised"])
        if known.get(key) != state:
            if row["status"] in ALERT_STATUSES:
                events.append(row)
            known[key] = state
    return events


# =====================================================================
#  Envio de DENM (usa os módulos do colega: protocol.py e train_sim.py)
# =====================================================================

class LiveDenmSender:
    def __init__(self,args):
        from camera_bridge import get_json
        self.get_json=get_json
        self.url=args.dashboard_url.rstrip('/')
        self.station=args.station_id
        self.min_votes=args.min_votes
        self.sent={}

    def maybe_send(self,row,view,stamp=None):
        if view!='arrivals' or row.get('state_votes',0)<self.min_votes: return None
        status=row.get('status')
        if status=='revised_time': eta=row.get('revised')
        elif status=='cancelled': eta=row.get('scheduled')
        elif status in ('scheduled','on_time','arriving'):
            status='scheduled'; eta=row.get('scheduled')
        else: return None
        if not eta: return None
        key=(row['train'],row['destination'],row['scheduled'])
        state=(status,eta)
        previous=self.sent.get(key)
        if previous and previous[0]==state and time.monotonic()-previous[1]<20: return None
        payload=dict(kind='arrival_board_consensus',confirmed=True,station_id=self.station,
                     view=view,state_votes=row['state_votes'],train_label=row['train'],
                     origin=row['destination'],scheduled_hhmm=row['scheduled'],eta_hhmm=eta,
                     status=status,observed_at=(stamp or datetime.now().astimezone()).astimezone().isoformat())
        delivery=self.get_json(self.url+'/api/rail/live-observation',payload).get('delivery',{})
        if not delivery.get('controller_processed') or not delivery.get('rsu_confirmed'):
            raise RuntimeError('Controller/RSU confirmation missing: '+str(delivery))
        self.sent[key]=(state,time.monotonic())
        return delivery


class DenmSender:
    """Publish a verified laboratory arrival through the shared HTTP API.

    An operator explicitly maps the printed train label to a timetable key.
    No direct TCP bypass, automatic physical motion or live CP claim.
    """
    def __init__(self, args):
        from camera_bridge import get_json, validate_observation
        self.get_json = get_json
        self.validate = validate_observation
        self.url = args.dashboard_url.rstrip("/")
        self.train_id = args.train_id
        self.trip_train = norm(args.trip_train)
        self.min_votes = args.min_votes
        self.replay = args.replay_observed_at
        self.sent = None

    def maybe_send(self, row, view, stamp=None):
        if view != "arrivals" or norm(row.get("train")) != self.trip_train:
            return None
        if row.get("state_votes", 0) < self.min_votes:
            return None
        if row.get("status") == "revised_time" and row.get("revised"):
            eta = row["revised"]
        elif row.get("status") == "scheduled":
            eta = row["scheduled"]
            if self.sent is None:
                return None  # do not clear a manual hold on camera startup
        else:
            return None  # cancellations / unknowns are logged, not converted to ETA
        state = (row["scheduled"], eta, row["status"])
        if self.sent == state:
            return None
        observed = self.replay or (stamp or datetime.now().astimezone()).astimezone().isoformat()
        dataset = self.get_json(self.url + "/api/shared-schedule")
        payload = {"kind": "arrival_board_consensus", "confirmed": True,
                   "station_id": dataset["station_id"], "train_id": self.train_id,
                   "eta_hhmm": eta, "observed_at": observed, "view": view,
                   "scheduled_hhmm": row["scheduled"], "state_votes": row["state_votes"],
                   "train_label": row["train"], "origin": row.get("destination"),
                   "replay": bool(self.replay)}
        self.validate(dataset, payload)
        result = self.get_json(self.url + "/api/rail/observation", payload)
        delivery = result.get("delivery", {})
        cleared = delivery.get("status") == "DELAY_CLEARED" and all(
            item.get("status") == "CANCELLED_CONFIRMED" for item in delivery.get("cancel_requests", []))
        if not (delivery.get("controller_processed") or cleared):
            raise RuntimeError("Controller confirmation missing: " + str(delivery))
        self.sent = state
        return delivery


# =====================================================================
#  Stream ao vivo + página de estado
# =====================================================================

PAGE = """<!DOCTYPE html>
<html lang="pt"><head><meta charset="utf-8"><title>Raspberry Pi – Painel</title>
<style>
 body{background:#111;color:#eee;font-family:sans-serif;margin:20px}
 .wrap{display:flex;gap:20px;flex-wrap:wrap;align-items:flex-start}
 .cam{position:relative;flex:1 1 640px;min-width:0;align-self:flex-start;line-height:0}
 .cam img{width:100%;outline:2px solid #444;border-radius:8px;display:block}
 .small{font-size:13px;color:#bbb}
 .cam svg{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}
 .side{flex:1 1 380px;min-width:0;font-size:14px}
 table{border-collapse:collapse;width:100%}td,th{padding:4px 6px;border-bottom:1px solid #333;text-align:left}
 .cancelled{color:#ff7b7b}.revised_time{color:#ffcf5c}
 button{padding:8px 12px;border-radius:5px;border:1px solid #555;background:#222;color:#eee;cursor:pointer}
 .hint{color:#ffd500}
 pre{background:#1b1b1b;padding:8px;white-space:pre-wrap;max-height:180px;overflow:auto}
</style></head><body>
<h2>Raspberry Pi – leitura do painel</h2>
<div class="wrap">
 <div class="cam">
  <img id="cam" src="stream.mjpg">
  <svg id="ov" viewBox="0 0 1920 1080" preserveAspectRatio="none"></svg>
 </div>
 <div class="side">
  <button id="set">Definir cantos à mão</button> <button id="clear">Voltar ao automático</button>
  <p id="mode" class="small"></p>
  <p id="hint" class="hint"></p>
  <p id="info"></p>
  <table><thead><tr><th>Hora</th><th>Destino/Origem</th><th>LN</th><th>Comboio</th><th>Estado</th><th>Votos</th></tr></thead>
  <tbody id="rows"></tbody></table>
  <h4>Últimos eventos</h4><pre id="events"></pre>
 </div>
</div>
<script>
const img=document.getElementById('cam'),ov=document.getElementById('ov');
let picking=null, corners=[];
const NAMES=['superior esquerdo','superior direito','inferior direito','inferior esquerdo'];
function drawCorners(){ov.innerHTML=corners.length?`<polygon points="${corners.map(p=>p.join(',')).join(' ')}" fill="#ffd50022" stroke="#ffd500" stroke-width="4"/>`+corners.map(p=>`<circle cx="${p[0]}" cy="${p[1]}" r="10" fill="#ffd500"/>`).join(''):'';}
document.getElementById('set').onclick=()=>{picking=[];document.getElementById('hint').textContent='Clica no canto '+NAMES[0]+' do ecrã';};
document.getElementById('clear').onclick=async()=>{picking=null;document.getElementById('hint').textContent='';await fetch('corners',{method:'POST',body:'[]'});};
img.onclick=async e=>{
 if(!picking)return;
 const r=img.getBoundingClientRect();
 picking.push([Math.round((e.clientX-r.left)*1920/r.width),Math.round((e.clientY-r.top)*1080/r.height)]);
 corners=picking;drawCorners();
 if(picking.length<4){document.getElementById('hint').textContent='Clica no canto '+NAMES[picking.length];return;}
 await fetch('corners',{method:'POST',body:JSON.stringify(picking)});
 picking=null;document.getElementById('hint').textContent='Cantos guardados.';
};
const pct=v=>v==null?'—':(100*v).toFixed(0)+'%';
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function poll(){
 try{
  const s=await (await fetch('status.json')).json();
  if(!picking){corners=s.corners||[];drawCorners();}
  const M={auto:'🟢 Cantos: automático (ecrã detetado nesta foto)',manual:'✋ Cantos: manuais',guardados:'🟠 Ecrã não detetado: a usar os cantos guardados',nenhum:'🔴 Ecrã não detetado e sem cantos guardados'};
  document.getElementById('mode').textContent=M[s.corners_mode]||'';
  const a=s.accuracy||{};
  document.getElementById('info').innerHTML=
   `Última foto: <b>${esc(s.captured_at||'—')}</b> · OCR: ${s.ocr_seconds??'—'} s · Quadro: <b>${esc(s.view||'—')}</b><br>`+
   `Foco: ${esc(s.focus_mode||"—")} · Estado AF: ${esc(s.af_state||"—")} · Lente: ${esc(s.lens??"—")}<br>`+
   `Acerto (1 foto): <b>${pct(a.frame)}</b> · Acerto (votação): <b>${pct(a.consensus)}</b> · Média (1 foto): ${pct(a.frame_avg)} · Média (votação): ${pct(a.consensus_avg)}`+
   (s.error?`<br><span class="cancelled">Erro: ${esc(s.error)}</span>`:'');
  document.getElementById('rows').innerHTML=(s.consensus||[]).map(r=>
   `<tr class="${esc(r.status)}"><td>${esc(r.scheduled)}</td><td>${esc(r.destination)}</td><td>${esc(r.platform)}</td><td>${esc(r.train)}</td><td>${esc(r.status)}${r.revised?' '+r.revised:''}</td><td>${esc(r.votes)}</td></tr>`).join('');
  document.getElementById('events').textContent=(s.events||[]).map(e=>JSON.stringify(e)).join('\\n');
 }catch(e){}
}
setInterval(poll,2000);poll();
</script></body></html>"""


class StreamingOutput(io.BufferedIOBase):
    def __init__(self):
        self.frame = None
        self.condition = Condition()

    def write(self, buf):
        with self.condition:
            self.frame = buf
            self.condition.notify_all()
        return len(buf)


class App:
    """Estado partilhado entre o ciclo de captura e o servidor web."""

    def __init__(self, args):
        self.args = args
        self.lock = threading.Lock()
        self.corners_file = Path(args.corners)
        self.saved = self.load_corners()           # cantos manuais (cantos.json)
        self.manual = bool(args.manual_corners and self.saved)
        self.corners = self.saved                  # cantos usados na última foto
        self.auto_ok = False
        self.status = {"events": []}
        self.board_json = None

    def load_corners(self):
        try:
            corners = json.loads(self.corners_file.read_text())
            return validate_corners(corners) if corners else None
        except (OSError, ValueError, TypeError):
            return None

    def set_corners(self, corners):
        """Cantos clicados na página → modo manual. Lista vazia → volta ao automático."""
        valid = validate_corners(corners) if corners != [] else None
        with self.lock:
            self.saved = valid
            self.manual = self.saved is not None
            self.corners = self.saved or self.corners
            self.corners_file.write_text(json.dumps(self.saved or []))

    def snapshot_mode(self):
        """Modo dos cantos (chamar com o lock já adquirido)."""
        return "manual" if self.manual else ("auto" if self.auto_ok else
                                             ("guardados" if self.saved else "nenhum"))

    def snapshot(self):
        with self.lock:
            mode = "manual" if self.manual else ("auto" if self.auto_ok else
                                                 ("guardados" if self.saved else "nenhum"))
            return {**self.status, "corners": self.corners or [], "corners_mode": mode}


def make_handler(app, output):
    class Handler(server.BaseHTTPRequestHandler):
        def send_body(self, body, content_type):
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                self.send_body(PAGE.encode(), "text/html; charset=utf-8")
            elif self.path == "/painel.json":
                with app.lock:
                    data = app.board_json
                if data is None:
                    self.send_response(503)
                    self.send_header("Retry-After", "10")
                    self.end_headers()
                    return
                self.send_body(json.dumps(data, ensure_ascii=False).encode(),
                               "application/json; charset=utf-8")
            elif self.path == "/status.json":
                self.send_body(json.dumps(app.snapshot(), ensure_ascii=False).encode(),
                               "application/json; charset=utf-8")
            elif self.path == "/stream.mjpg":
                self.send_response(200)
                self.send_header("Age", "0")
                self.send_header("Cache-Control", "no-cache, private")
                self.send_header("Pragma", "no-cache")
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=FRAME")
                self.end_headers()
                try:
                    while True:
                        with output.condition:
                            output.condition.wait()
                            frame = output.frame
                        self.wfile.write(b"--FRAME\r\n")
                        self.send_header("Content-Type", "image/jpeg")
                        self.send_header("Content-Length", str(len(frame)))
                        self.end_headers()
                        self.wfile.write(frame)
                        self.wfile.write(b"\r\n")
                except Exception as exc:
                    logging.info("Cliente desligado %s: %s", self.client_address, exc)
            else:
                self.send_error(404)

        def do_POST(self):
            if self.path != "/corners":
                return self.send_error(404)
            try:
                length = int(self.headers.get("Content-Length", 0))
                if not 0 <= length <= 4096:
                    return self.send_error(413)
                corners = json.loads(self.rfile.read(length) or b"[]")
                app.set_corners(corners)
            except (ValueError, TypeError):
                return self.send_error(400)
            self.send_body(b"{}", "application/json")

        def log_message(self, fmt, *args):
            pass

    return Handler


class StreamingServer(socketserver.ThreadingMixIn, server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


# =====================================================================
#  Ciclo principal: captura → OCR → votação → eventos
# =====================================================================

def with_delay(row):
    """Linha do painel para JSON, com o atraso em minutos calculado."""
    out = {k: row.get(k) for k in ("scheduled", "destination", "platform", "train", "status", "revised")}
    out["delay_minutes"] = None
    if row.get("status") == "revised_time" and row.get("revised"):
        h1, m1 = map(int, row["scheduled"].split(":"))
        h2, m2 = map(int, row["revised"].split(":"))
        out["delay_minutes"] = (h2 * 60 + m2 - h1 * 60 - m1) % 1440
    if "votes" in row:
        out["votes"] = row["votes"]
    return out


def board_json(stamp, ocr_seconds, view, board, rows, agreed, events, error, corners_mode, accuracy):
    return {
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "photo_taken_at": stamp.astimezone().isoformat(timespec="seconds"),
        "ocr_seconds": ocr_seconds,
        "view": view,                                   # "departures" | "arrivals"
        "heading": board.get("heading"),
        "board_clock": board.get("clock"),
        "corners_mode": corners_mode,                   # auto | manual | guardados | nenhum
        "error": error,
        "trains": [with_delay(r) for r in agreed],      # confirmados pela votação
        "last_read": [with_delay(r) for r in rows],     # só a última foto (sem votação)
        "new_events": events,                           # novidades desta foto (supressões, novas horas)
        "accuracy": accuracy or None,                   # só com --truth
    }


def write_json(path, data):
    """Escrita atómica: quem lê o ficheiro nunca o apanha a meio."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    os.replace(tmp, path)


def fetch_truth(url):
    try:
        with urllib.request.urlopen(url, timeout=2) as resp:
            return json.load(resp)
    except Exception as exc:
        logging.warning("Sem dados verdadeiros (%s): %s", url, exc)
        return None


def append_csv(path, row):
    new = not path.exists()
    with path.open("a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(row))
        if new:
            writer.writeheader()
        writer.writerow(row)


def capture_loop(app, picam2, stop):
    import photo_to_mobilink as ocr

    args = app.args
    shm = Path(args.buffer_dir)
    shm.mkdir(parents=True, exist_ok=True)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ring = deque(sorted(shm.glob("foto_*.jpg")))
    history = deque(maxlen=args.votes_window)
    known = {}
    last_view = None
    acc_sum = {"frame": 0.0, "consensus": 0.0, "n": 0, "n_cons": 0}
    sender = (LiveDenmSender(args) if args.live else DenmSender(args)) if args.send else None
    auto = AutoCorners()

    next_shot = time.monotonic()
    while not stop.is_set():
        # Intervalo sem deriva; se o OCR demorar mais de 10 s, a próxima foto é logo a seguir.
        wait = next_shot - time.monotonic()
        if wait > 0 and stop.wait(wait):
            break
        next_shot = max(next_shot + args.interval, time.monotonic())

        stamp = datetime.now()
        truth = fetch_truth(args.truth) if args.truth else None   # o mais perto possível da foto
        raw, metadata = capture_focused(picam2, app.focus_mode)
        lens = metadata.get("LensPosition")
        af_state = metadata.get("AfState")
        with app.lock:
            manual = app.manual
        detected = None if manual else auto.update(raw)
        with app.lock:
            if app.manual:
                corners = app.saved
            elif detected:
                corners, app.auto_ok = detected, True
            else:                                   # não detetou: usa os guardados (se houver)
                corners, app.auto_ok = app.saved, False
            app.corners = corners
        board_img = straighten(raw, corners)

        path = shm / f"foto_{stamp:%Y%m%d_%H%M%S}.jpg"
        board_img.save(path, quality=92)
        ring.append(path)
        while len(ring) > args.max_photos:
            ring.popleft().unlink(missing_ok=True)

        t0 = time.monotonic()
        error = None
        try:
            board = ocr.read_board(path, fast=not args.slow_ocr)
            rows = ocr_rows(board)
            view = board.get("view")
        except Exception as exc:          # foto má (desfocada, reflexo, mão à frente…)
            board, rows, view, error = {}, [], last_view, str(exc)
        ocr_seconds = round(time.monotonic() - t0, 1)

        if view != last_view:             # mudou de partidas ↔ chegadas: recomeça a votação
            history.clear()
            known.clear()
            last_view = view
        history.append(rows if not error else [])
        agreed = consensus(history, args.min_votes)
        events = detect_changes(agreed, known)

        accuracy = {}
        if truth and truth.get("view") == view and isinstance(truth.get("trains"), list):
            try:
                real = truth_rows(truth)
            except (KeyError, TypeError):
                logging.warning("Ground-truth response has an incompatible row schema")
                real = []
        else:
            real = []
        if real:
            frame_cmp, cons_cmp = compare(rows, real), compare(agreed, real)
            acc_sum["frame"] += frame_cmp["accuracy"]
            acc_sum["n"] += 1
            # A votação só conta depois de ter a janela cheia (no arranque ainda não há votos)
            if len(history) >= args.votes_window:
                acc_sum["consensus"] += cons_cmp["accuracy"]
                acc_sum["n_cons"] += 1
            accuracy = {
                "frame": frame_cmp["accuracy"], "consensus": cons_cmp["accuracy"],
                "frame_avg": round(acc_sum["frame"] / acc_sum["n"], 3),
                "consensus_avg": (round(acc_sum["consensus"] / acc_sum["n_cons"], 3)
                                  if acc_sum["n_cons"] else None),
            }
            append_csv(out_dir / "acerto.csv", {
                "timestamp": stamp.isoformat(timespec="seconds"),
                "station": truth["station"], "view": truth["view"], "ocr_seconds": ocr_seconds,
                **{f"foto_{k}": v for k, v in frame_cmp.items()},
                **{f"votacao_{k}": v for k, v in cons_cmp.items()},
            })

        logged = []
        # Retry publication after temporary network failure on subsequent
        # confirmed photos, rather than losing a changed ETA permanently.
        if sender and not error:
            for row in agreed:
                try:
                    delivered = sender.maybe_send(row, view, stamp)
                    if delivered is not None:
                        record = {"timestamp": stamp.isoformat(timespec="seconds"),
                                  "view": view, "kind": "delivery", **row,
                                  "delivery": delivered}
                        logged.append(record)
                except Exception as exc:
                    logging.warning("MobiLink delivery not confirmed: %s", exc)
        for ev in events:
            logged.append({"timestamp": stamp.isoformat(timespec="seconds"),
                           "view": view, "kind": "board_change", **ev})
        for record in logged:
            with (out_dir / "eventos.jsonl").open("a") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
            print("EVENTO:", json.dumps(record, ensure_ascii=False), flush=True)

        print(f"[{stamp:%H:%M:%S}] {len(rows)} linhas lidas, {len(agreed)} confirmadas, "
              f"OCR {ocr_seconds}s" + (f", acerto {accuracy['frame']:.0%}" if accuracy else "")
              + (f" — erro: {error}" if error else ""), flush=True)

        with app.lock:
            app.status.update(
                captured_at=stamp.strftime("%H:%M:%S"), ocr_seconds=ocr_seconds, view=view,
                lens=lens, focus_mode=app.focus_mode,
                af_state=getattr(af_state, "name", str(af_state)) if af_state is not None else None,
                error=error, frame=rows, consensus=agreed, accuracy=accuracy,
                events=(logged + app.status["events"])[:10],
            )
            corners_mode = app.snapshot_mode()

        data = board_json(stamp, ocr_seconds, view, board, rows, agreed, logged, error,
                          corners_mode, accuracy)
        with app.lock:
            app.board_json = data                      # servido em /painel.json (rede / Wi-Fi do Pi)
        if args.json:
            write_json(Path(args.json), data)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--interval", type=float, default=5, help="segundos entre fotos (5); OCR mais lento limita a cadência")
    parser.add_argument("--slow-ocr", action="store_true", help="reler células individualmente")
    parser.add_argument("--port", type=int, default=8000, help="porta do stream (8000)")
    parser.add_argument("--bind", default="127.0.0.1", help="endereço do stream; por defeito só local")
    parser.add_argument("--truth", help="URL de /api/current do painel, para medir o acerto")
    parser.add_argument("--buffer-dir", default="/dev/shm/painel", help="fotos temporárias (RAM)")
    parser.add_argument("--max-photos", type=int, default=5)
    parser.add_argument("--out-dir", default=str(BASE / "captures" / "camera"),
                        help="onde guardar eventos.jsonl e acerto.csv")
    parser.add_argument("--corners", default=str(BASE / "cantos.json"),
                        help="cantos manuais (recurso quando a deteção automática falha)")
    parser.add_argument("--manual-corners", action="store_true",
                        help="usar sempre os cantos guardados em vez da deteção automática")
    parser.add_argument("--json", default="/dev/shm/painel.json",
                        help="ficheiro JSON com o estado do painel, reescrito a cada foto "
                             "(/dev/shm/painel.json); --json '' para desligar")
    parser.add_argument("--votes-window", type=int, default=3, help="nº de fotos na votação (3)")
    parser.add_argument("--min-votes", type=int, default=2, help="votos para aceitar (2)")
    parser.add_argument("--ev", type=float, default=-1.0,
                        help="compensação de exposição; negativo evita texto 'estourado' (-1)")
    parser.add_argument("--lens", type=float, help="foco manual (Camera Module 3), em dioptrias, ex.: 2.0")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--station-id", default="OEIRAS")
    parser.add_argument("--af", choices=("continuous", "each"), default="continuous",
                        help="autofoco contínuo (padrão) ou antes de cada foto")
    parser.add_argument("--af-speed", choices=("fast", "normal"), default="fast",
                        help="velocidade do autofoco quando suportada (fast por defeito)")
    parser.add_argument("--send", action="store_true", help="publicar consenso de chegadas no MobiLink")
    parser.add_argument("--trip-train", help='etiqueta visível do comboio, ex.: "SUBU 18413"')
    parser.add_argument("--train-id", help="chave exata do comboio em /api/shared-schedule")
    parser.add_argument("--dashboard-url", help="URL local ou túnel SSH para o dashboard MobiLink")
    parser.add_argument("--replay-observed-at", help="timestamp ISO explícito para replay do cenário histórico")
    args = parser.parse_args()
    if not 2 <= args.min_votes <= args.votes_window <= 10:
        parser.error("Use 2 <= min-votes <= votes-window <= 10")
    if not math.isfinite(args.interval) or args.interval <= 0 or args.max_photos < 1:
        parser.error("Interval and buffer size must be positive")
    if args.lens is not None and (not math.isfinite(args.lens) or args.lens < 0):
        parser.error("--lens must be finite and non-negative")
    if args.live and (not args.send or not args.dashboard_url or args.replay_observed_at or args.train_id or args.trip_train):
        parser.error("--live requires --send and --dashboard-url without replay or fixed trip")
    if args.send and not args.live and not all((args.trip_train, args.train_id, args.dashboard_url)):
        parser.error("--send requires --trip-train, --train-id and --dashboard-url")
    if args.replay_observed_at:
        try:
            if datetime.fromisoformat(args.replay_observed_at).tzinfo is None:
                raise ValueError("timezone missing")
        except ValueError:
            parser.error("--replay-observed-at needs an ISO timestamp with timezone")

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    from picamera2 import Picamera2
    from picamera2.encoders import MJPEGEncoder
    from picamera2.outputs import FileOutput

    app = App(args)
    output = StreamingOutput()

    if not Picamera2.global_camera_info():
        raise SystemExit(
            "Nenhuma câmara detetada.\n"
            "  1. Confirma com: rpicam-hello --list-cameras\n"
            "  2. Desliga o Pi (sudo poweroff), tira a alimentação e volta a encaixar a fita\n"
            "     no conector CAMERA (contactos virados para as HDMI).\n"
            "  3. Em /boot/firmware/config.txt deve estar camera_auto_detect=1")

    if args.truth:
        if fetch_truth(args.truth) is None:
            print(f"AVISO: não consegui ler {args.truth}\n"
                  "  O --truth deve ter o IP do PC onde corre o server.py (não o do Pi).\n"
                  "  Testa com: curl " + args.truth + "\n"
                  "  A continuar sem medir o acerto até o painel responder.")
        else:
            print(f"Dados verdadeiros OK: {args.truth}")

    try:
        picam2 = Picamera2()
    except RuntimeError as exc:
        raise SystemExit(f"Não consegui abrir a câmara ({exc}).\n"
                         "  Está outro programa a usá-la? Pára o live_cam.py / timelapse_teste.py:\n"
                         "  pkill -f live_cam.py; pkill -f timelapse_teste.py")
    picam2.configure(picam2.create_video_configuration(
        main={"size": (1920, 1080)}, controls={"FrameRate": 15}))
    picam2.start_recording(MJPEGEncoder(), FileOutput(output))
    try:
        picam2.set_controls({"ExposureValue": args.ev})
    except Exception as exc:
        logging.warning("Controlo da câmara não suportado: %s", exc)
    try:
        app.focus_mode = configure_focus(picam2, args.af, args.af_speed, args.lens)
    except Exception as exc:
        logging.warning("Configuração de foco indisponível: %s", exc)
        app.focus_mode = "unavailable"
    print(f"Foco: {app.focus_mode} (velocidade pedida: {args.af_speed})", flush=True)
    time.sleep(2)   # deixa a exposição estabilizar

    stop = threading.Event()
    worker = threading.Thread(target=capture_loop, args=(app, picam2, stop), daemon=True)
    worker.start()

    web = StreamingServer((args.bind, args.port), make_handler(app, output))
    print(f"Stream e estado: http://{args.bind}:{args.port}  ·  foto a cada {args.interval:g}s"
          + (f"  ·  verdade: {args.truth}" if args.truth else "")
          + ("\nCantos: automático (deteção do ecrã em cada foto)" if detect_panel and not app.manual
             else "\nCantos: manuais (" + args.corners + ")"))
    try:
        web.serve_forever()
    except KeyboardInterrupt:
        print("\nA terminar...")
    finally:
        stop.set()
        worker.join(timeout=30)
        picam2.stop_recording()


if __name__ == "__main__":
    main()
