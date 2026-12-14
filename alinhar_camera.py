"""Modo de alinhamento da câmara (Raspberry Pi).

Mostra a câmara em direto no browser com guias por cima e diz o que ajustar:
  * deteta sozinho o ecrã do painel (fundo azul-escuro + barras azuis)
  * enquadramento: centrado? tamanho? rodado? câmara de lado / de cima?
  * foco (nitidez) e exposição (texto "estourado", reflexos, imagem escura)
  * controlos em direto: exposição (EV) e foco manual / autofoco (Camera Module 3)
  * "Guardar cantos" grava o cantos.json que o painel_cam.py usa
  * "Testar OCR" lê o painel com o recorte atual (se o tesseract estiver instalado)

Usa só o que vem no Raspberry Pi OS: picamera2, Pillow e numpy.
A câmara só pode estar aberta num programa: pára o painel_cam.py antes de correr isto.

    python3 alinhar_camera.py          →  abre http://<IP-do-pi>:8000
"""
import argparse
import io
import json
import math
import shutil
import socketserver
import threading
import time
from collections import deque
from http import server
from pathlib import Path
from threading import Condition

import numpy as np
from PIL import Image

BASE = Path(__file__).resolve().parent
W, H = 1920, 1080          # mesma resolução do painel_cam.py (os cantos ficam compatíveis)
SW, SH = 320, 180          # resolução usada para detetar o painel


# =====================================================================
#  Análise da imagem (funções puras, sem câmara)
# =====================================================================

def _erode(m):
    out = m.copy()
    out[1:, :] &= m[:-1, :]; out[:-1, :] &= m[1:, :]
    out[:, 1:] &= m[:, :-1]; out[:, :-1] &= m[:, 1:]
    return out


def _dilate(m):
    out = m.copy()
    out[1:, :] |= m[:-1, :]; out[:-1, :] |= m[1:, :]
    out[:, 1:] |= m[:, :-1]; out[:, :-1] |= m[:, 1:]
    return out


def _largest_component(mask):
    """Maior zona ligada (pesquisa em largura numa imagem pequena)."""
    h, w = mask.shape
    flat = mask.ravel()
    seen = np.zeros(flat.shape, bool)
    best = []
    for start in np.flatnonzero(flat):
        if seen[start]:
            continue
        seen[start] = True
        queue, comp = deque([start]), []
        while queue:
            p = queue.popleft()
            comp.append(p)
            y, x = divmod(p, w)
            for q, ok in ((p - w, y > 0), (p + w, y < h - 1), (p - 1, x > 0), (p + 1, x < w - 1)):
                if ok and flat[q] and not seen[q]:
                    seen[q] = True
                    queue.append(q)
        if len(comp) > len(best):
            best = comp
    out = np.zeros(flat.shape, bool)
    out[best] = True
    return out.reshape(h, w)


def _extend_top(gray, tl, tr, bl, br):
    """O painel tem uma barra de título branca por cima da zona azul: inclui-a."""
    ux, uy = (tl[0] - bl[0], tl[1] - bl[1])           # direção "para cima" do painel
    n = math.hypot(ux, uy) or 1
    ux, uy = ux / n, uy / n
    height = n
    found, last = False, 0
    for d in range(1, int(height * 0.3)):
        pts = [(tl[0] + (tr[0] - tl[0]) * t + ux * d, tl[1] + (tr[1] - tl[1]) * t + uy * d)
               for t in np.linspace(0.05, 0.95, 24)]
        vals = [gray[int(round(y)), int(round(x))] for x, y in pts
                if 0 <= int(round(x)) < gray.shape[1] and 0 <= int(round(y)) < gray.shape[0]]
        bright = len(vals) > 12 and np.mean(vals) > 130
        if bright:
            found, last = True, d
        elif found or d > 3:
            break
    if not found:
        return tl, tr, False
    return ((tl[0] + ux * last, tl[1] + uy * last), (tr[0] + ux * last, tr[1] + uy * last), True)


def detect_panel(img):
    """Devolve os 4 cantos [TL, TR, BR, BL] do ecrã em coordenadas 1920x1080, ou None."""
    small = img.convert("RGB").resize((SW, SH), Image.Resampling.BILINEAR)
    a = np.asarray(small).astype(np.int16)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    blue = (b > 35) & (b > r * 1.3 + 10) & (b > g * 1.3 + 10)
    blue = _dilate(_erode(blue))
    if blue.sum() < SW * SH * 0.02:
        return None, False
    comp = _largest_component(blue)
    if comp.sum() < SW * SH * 0.02:
        return None, False
    ys, xs = np.nonzero(comp)
    s, d = xs + ys, xs - ys
    tl = (xs[s.argmin()], ys[s.argmin()])
    br = (xs[s.argmax()], ys[s.argmax()])
    tr = (xs[d.argmax()], ys[d.argmax()])
    bl = (xs[d.argmin()], ys[d.argmin()])
    gray = np.asarray(small.convert("L"))
    tl, tr, title = _extend_top(gray, tl, tr, bl, br)
    kx, ky = img.width / SW, img.height / SH
    corners = [[max(0, min(img.width - 1, int(round(x * kx)))),
                max(0, min(img.height - 1, int(round(y * ky))))]
               for x, y in (tl, tr, br, bl)]
    if len({tuple(c) for c in corners}) != 4:
        return None, False
    return corners, title


def sharpness(img, corners):
    """Nitidez = variância do Laplaciano dentro do painel (maior = mais focado)."""
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    box = (max(0, min(xs)), max(0, min(ys)), min(W, max(xs)), min(H, max(ys)))
    if box[2] - box[0] < 20 or box[3] - box[1] < 20:
        return 0.0
    g = np.asarray(img.crop(box).convert("L").reduce(2), dtype=np.float32)
    lap = 4 * g[1:-1, 1:-1] - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:]
    return float(lap.var())


def exposure(img, corners):
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    box = (max(0, min(xs)), max(0, min(ys)), min(W, max(xs)), min(H, max(ys)))
    g = np.asarray(img.crop(box).convert("L").reduce(2))
    if g.size == 0:
        return {}
    return {
        "background": float(np.median(g)),          # fundo azul-escuro: deve ser escuro
        "highlights": float(np.percentile(g, 99)),  # texto branco: deve ser claro
        "saturated": float((g >= 250).mean()),      # fração "estourada"
    }


def geometry(corners):
    (tlx, tly), (trx, try_), (brx, bry), (blx, bly) = corners
    dist = lambda ax, ay, bx, by: math.hypot(ax - bx, ay - by)
    top, bottom = dist(tlx, tly, trx, try_), dist(blx, bly, brx, bry)
    left, right = dist(tlx, tly, blx, bly), dist(trx, try_, brx, bry)
    area = 0.5 * abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(corners, corners[1:] + corners[:1])))
    cx, cy = sum(c[0] for c in corners) / 4, sum(c[1] for c in corners) / 4
    margin = min(min(x, W - x) / W for x, _ in corners), min(min(y, H - y) / H for _, y in corners)
    return {
        "coverage": area / (W * H),
        "dx": (cx - W / 2) / W, "dy": (cy - H / 2) / H,
        "roll": math.degrees(math.atan2((try_ - tly) + (bry - bly), (trx - tlx) + (brx - blx))),
        "lr": left / right if right else 1,          # >1: lado esquerdo maior (mais perto)
        "tb": top / bottom if bottom else 1,         # >1: topo maior (câmara acima)
        "edge": min(margin),
        "center": [round(cx), round(cy)],
    }


def advice(geo, sharp, best_sharp, expo, title):
    """Lista de instruções (nível, texto). Nível: ok | warn | bad."""
    tips = []
    add = lambda level, text: tips.append({"level": level, "text": text})

    if geo["edge"] < 0.015:
        add("bad", "O painel está a sair da imagem: afasta a câmara ou centra-a.")
    elif geo["coverage"] < 0.4:
        add("warn", f"O painel ocupa só {geo['coverage']:.0%} da imagem: aproxima a câmara (ideal 50–85%).")
    elif geo["coverage"] > 0.9:
        add("warn", "O painel está demasiado perto: afasta um pouco a câmara.")

    if abs(geo["dx"]) > 0.06:
        side = "direita" if geo["dx"] > 0 else "esquerda"
        add("warn", f"O painel está à {side} do centro: vira a câmara para a {side}.")
    if abs(geo["dy"]) > 0.06:
        side = "baixo" if geo["dy"] > 0 else "cima"
        add("warn", f"O painel está para {side}: inclina a câmara para {side}.")

    if abs(geo["roll"]) > 1.5:
        sense = "no sentido dos ponteiros do relógio" if geo["roll"] > 0 else "no sentido contrário aos ponteiros"
        lower = "direito" if geo["roll"] > 0 else "esquerdo"
        add("warn", f"Imagem torta {abs(geo['roll']):.1f}° (o lado {lower} está mais baixo): roda a câmara {sense}.")

    if abs(geo["lr"] - 1) > 0.035:
        near = "esquerdo" if geo["lr"] > 1 else "direito"
        go = "direita" if geo["lr"] > 1 else "esquerda"
        add("warn", f"A câmara está de lado (mais perto do lado {near} do ecrã): move-a para a {go}, de frente para o centro.")
    if abs(geo["tb"] - 1) > 0.035:
        where = "acima" if geo["tb"] > 1 else "abaixo"
        move = "baixa" if geo["tb"] > 1 else "sobe"
        add("warn", f"A câmara está {where} do centro do ecrã: {move}-a até à altura do centro.")

    if not title:
        add("warn", "Não vejo a barra de título branca (PARTIDAS/CHEGADAS): confirma que entra na imagem.")

    if best_sharp and sharp < best_sharp * 0.6:
        add("bad", "Desfocado: ajusta o foco até a barra de nitidez chegar ao máximo.")

    if expo:
        if expo["background"] > 40:
            add("warn", "Fundo do painel demasiado claro (reflexo ou exposição alta): baixa o EV ou tira luzes de frente do ecrã.")
        if expo["saturated"] > 0.09:
            add("warn", "Texto 'estourado' (demasiado branco): baixa o EV.")
        if expo["highlights"] < 150:
            add("warn", "Imagem escura: sobe o EV ou aumenta o brilho do monitor.")

    if not tips:
        add("ok", "Tudo alinhado! Carrega em «Guardar cantos» e corre o painel_cam.py.")
    return tips


def analyse(img, state):
    corners, title = detect_panel(img)
    if not corners:
        return {"found": False, "tips": [{"level": "bad", "text":
                "Painel não encontrado: aponta a câmara para o ecrã do PC com o painel aberto em /?cam=1 (tecla F para ecrã inteiro)."}]}
    geo = geometry(corners)
    sharp = sharpness(img, corners)
    # O máximo de nitidez é relativo à posição atual: recomeça quando a câmara mexe muito.
    if state.get("last_center") and math.dist(state["last_center"], geo["center"]) > 80:
        state["best_sharp"] = 0
    state["last_center"] = geo["center"]
    state["best_sharp"] = max(state.get("best_sharp", 0), sharp)
    expo = exposure(img, corners)
    tips = advice(geo, sharp, state["best_sharp"], expo, title)
    return {
        "found": True, "corners": corners, "title_bar": title,
        "geometry": {k: (round(v, 3) if isinstance(v, float) else v) for k, v in geo.items()},
        "sharpness": round(sharp, 1), "best_sharpness": round(state["best_sharp"], 1),
        "exposure": {k: round(v, 3) for k, v in expo.items()},
        "tips": tips, "ready": all(t["level"] == "ok" for t in tips),
    }


# =====================================================================
#  Câmara
# =====================================================================

class StreamingOutput(io.BufferedIOBase):
    def __init__(self):
        self.frame = None
        self.condition = Condition()

    def write(self, buf):
        with self.condition:
            self.frame = buf
            self.condition.notify_all()
        return len(buf)


class Camera:
    def __init__(self, output):
        from picamera2 import Picamera2
        from picamera2.encoders import MJPEGEncoder
        from picamera2.outputs import FileOutput

        if not Picamera2.global_camera_info():
            raise SystemExit(
                "Nenhuma câmara detetada.\n"
                "  1. Confirma com: rpicam-hello --list-cameras\n"
                "  2. Desliga o Pi (sudo poweroff), tira a alimentação e volta a encaixar a fita\n"
                "     no conector CAMERA (contactos virados para as HDMI).\n"
                "  3. Em /boot/firmware/config.txt deve estar camera_auto_detect=1")
        try:
            self.cam = Picamera2()
        except RuntimeError as exc:
            raise SystemExit(f"Não consegui abrir a câmara ({exc}). Pára o painel_cam.py / live_cam.py.")
        self.cam.configure(self.cam.create_video_configuration(
            main={"size": (W, H)}, controls={"FrameRate": 15}))
        self.cam.start_recording(MJPEGEncoder(), FileOutput(output))
        self.has_af = "LensPosition" in self.cam.camera_controls
        self.model = self.cam.camera_properties.get("Model", "?")

    def capture(self):
        request = self.cam.capture_request()
        try:
            return request.make_image("main").convert("RGB"), request.get_metadata()
        finally:
            request.release()

    def set_ev(self, ev):
        self.cam.set_controls({"ExposureValue": float(ev)})

    def set_lens(self, lens):
        from libcamera import controls
        self.cam.set_controls({"AfMode": controls.AfModeEnum.Manual, "LensPosition": float(lens)})

    def autofocus(self):
        from libcamera import controls
        from camera_focus import configure_focus
        configure_focus(self.cam, mode="each", speed="fast", controls=controls)
        if not self.cam.autofocus_cycle():
            raise RuntimeError("Autofoco não fixou; tenta novamente ou ajusta a lente manualmente.")
        lens = self.cam.capture_metadata().get("LensPosition")
        if lens is not None:
            self.set_lens(lens)        # fixa o foco encontrado (não volta a procurar)
        return lens

    def stop(self):
        self.cam.stop_recording()


# =====================================================================
#  Página web
# =====================================================================

PAGE = """<!DOCTYPE html>
<html lang="pt"><head><meta charset="utf-8"><title>Alinhar câmara</title>
<style>
 *{box-sizing:border-box}
 body{background:#111;color:#eee;font-family:system-ui,sans-serif;margin:16px}
 h2{margin:0 0 12px;font-size:20px}
 .wrap{display:flex;gap:18px;flex-wrap:wrap;align-items:flex-start}
 .cam{position:relative;flex:1 1 700px;min-width:320px}
 .cam img{width:100%;display:block;border-radius:8px;background:#000;aspect-ratio:16/9}
 .cam svg{position:absolute;inset:0;width:100%;height:100%}
 .side{flex:0 1 400px;min-width:300px;display:flex;flex-direction:column;gap:12px}
 .card{background:#1c1d21;border:1px solid #2c2e34;border-radius:8px;padding:12px}
 .badge{font-size:18px;font-weight:bold;padding:10px 12px;border-radius:6px;text-align:center}
 .b-ok{background:#16492e;color:#7ff0b1}.b-warn{background:#4d3a10;color:#ffd36b}.b-bad{background:#511c1c;color:#ff9a9a}
 ul{margin:0;padding-left:18px}li{margin:5px 0;line-height:1.35}
 li.ok{color:#7ff0b1}li.warn{color:#ffd36b}li.bad{color:#ff9a9a}
 .meter{margin:8px 0}.meter span{display:flex;justify-content:space-between;font-size:13px;color:#aab}
 .bar{height:9px;background:#2a2c31;border-radius:5px;overflow:hidden;margin-top:3px}
 .bar i{display:block;height:100%;background:#4c8dff;transition:width .3s}
 label{font-size:13px;color:#aab;display:block;margin-top:8px}
 input[type=range]{width:100%}
 button{padding:8px 12px;border-radius:5px;border:1px solid #444;background:#2a2c31;color:#eee;cursor:pointer;margin:4px 4px 0 0}
 button.primary{background:#2f5fd0;border-color:#2f5fd0}
 code,pre{background:#0b0b0d;padding:8px;border-radius:5px;display:block;white-space:pre-wrap;font-size:12px}
 table{border-collapse:collapse;width:100%;font-size:12px}td{padding:3px 4px;border-bottom:1px solid #333}
 .small{font-size:12px;color:#99a}
 .legend{font-size:12px;color:#99a;margin-top:6px}
 .legend b{display:inline-block;width:10px;height:10px;border-radius:2px;margin:0 4px 0 10px;vertical-align:middle}
</style></head><body>
<h2>📷 Alinhar câmara com o painel</h2>
<div class="wrap">
 <div class="cam">
  <img src="stream.mjpg">
  <svg viewBox="0 0 1920 1080" preserveAspectRatio="none">
   <!-- zona alvo: o painel deve ficar dentro do retângulo tracejado -->
   <rect x="154" y="86" width="1612" height="908" fill="none" stroke="#ffffff55" stroke-width="3" stroke-dasharray="18 12"/>
   <line x1="640" y1="0" x2="640" y2="1080" stroke="#ffffff1f" stroke-width="2"/>
   <line x1="1280" y1="0" x2="1280" y2="1080" stroke="#ffffff1f" stroke-width="2"/>
   <line x1="0" y1="360" x2="1920" y2="360" stroke="#ffffff1f" stroke-width="2"/>
   <line x1="0" y1="720" x2="1920" y2="720" stroke="#ffffff1f" stroke-width="2"/>
   <line x1="920" y1="540" x2="1000" y2="540" stroke="#fff" stroke-width="3"/>
   <line x1="960" y1="500" x2="960" y2="580" stroke="#fff" stroke-width="3"/>
   <g id="det"></g>
  </svg>
  <div class="legend">
   <b style="background:#ffffff88"></b>zona alvo
   <b style="background:#2ee07f"></b>painel detetado (alinhado)
   <b style="background:#ffc83d"></b>painel detetado (a ajustar)
   <b style="background:#ff5c5c"></b>centro do painel → centro da imagem
  </div>
 </div>
 <div class="side">
  <div id="badge" class="badge b-bad">A iniciar…</div>
  <div class="card"><b>O que fazer</b><ul id="tips"></ul></div>
  <div class="card">
   <div class="meter"><span>Enquadramento <em id="m-geo">—</em></span><div class="bar"><i id="b-geo" style="width:0"></i></div></div>
   <div class="meter"><span>Foco (nitidez) <em id="m-sharp">—</em></span><div class="bar"><i id="b-sharp" style="width:0"></i></div></div>
   <div class="meter"><span>Exposição <em id="m-expo">—</em></span><div class="bar"><i id="b-expo" style="width:0"></i></div></div>
   <div class="small" id="details"></div>
  </div>
  <div class="card">
   <b>Câmara</b> <span class="small" id="model"></span>
   <label>Exposição (EV): <b id="ev-v">-1.0</b></label>
   <input type="range" id="ev" min="-3" max="2" step="0.25" value="-1">
   <div id="af" style="display:none">
    <label>Foco manual (LensPosition): <b id="lens-v">—</b> <span class="small">(≈ 1 / distância em metros)</span></label>
    <input type="range" id="lens" min="0" max="10" step="0.1" value="2">
    <button id="autofocus">Autofoco uma vez</button>
   </div>
   <div class="small" id="camstat"></div>
  </div>
  <div class="card">
   <button class="primary" id="save">Guardar cantos</button>
   <button id="crop">Ver recorte</button>
   <button id="ocr">Testar OCR</button>
   <div class="small" id="saved"></div>
   <label>Depois de alinhar, corre:</label>
   <code id="cmd">python3 painel_cam.py</code>
   <div id="ocr-out"></div>
  </div>
  <div class="card small">
   <b>Montagem ideal</b>
   <ul>
    <li>Câmara de frente para o <b>centro</b> do ecrã, à mesma altura.</li>
    <li>Painel aberto em <b>/?cam=1</b> e em ecrã inteiro (tecla <b>F</b>).</li>
    <li>Painel a ocupar 50–85% da imagem, sem cortar nenhum canto.</li>
    <li>Sem lâmpadas/janelas refletidas no ecrã; brilho do monitor médio.</li>
    <li>Câmara bem presa: depois de guardar os cantos não pode mexer.</li>
   </ul>
  </div>
 </div>
</div>
<script>
const $=id=>document.getElementById(id);
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const COLORS={ok:'#2ee07f',warn:'#ffc83d',bad:'#ff5c5c'};
let st={};
function post(url,data){return fetch(url,{method:'POST',body:JSON.stringify(data||{})}).then(r=>r.json());}
function bar(id,v,txt){$('b-'+id).style.width=Math.max(0,Math.min(100,v))+'%';$('m-'+id).textContent=txt;}
async function poll(){
 try{st=await (await fetch('analysis.json')).json();}catch(e){return;}
 const a=st.analysis||{};
 const level=a.ready?'ok':(a.tips||[]).some(t=>t.level==='bad')?'bad':'warn';
 $('badge').className='badge b-'+level;
 $('badge').textContent=a.ready?'✔ Pronto':(a.found?'A ajustar…':'Painel não encontrado');
 $('tips').innerHTML=(a.tips||[]).map(t=>`<li class="${t.level}">${esc(t.text)}</li>`).join('');
 let g='';
 if(a.found){
  const c=a.corners,col=a.ready?COLORS.ok:COLORS.warn,ge=a.geometry;
  g+=`<polygon points="${c.map(p=>p.join(',')).join(' ')}" fill="${col}18" stroke="${col}" stroke-width="5"/>`;
  ['TL','TR','BR','BL'].forEach((n,i)=>g+=`<circle cx="${c[i][0]}" cy="${c[i][1]}" r="12" fill="${col}"/><text x="${c[i][0]+16}" y="${c[i][1]-12}" fill="${col}" font-size="34" font-weight="bold">${n}</text>`);
  g+=`<line x1="${ge.center[0]}" y1="${ge.center[1]}" x2="960" y2="540" stroke="#ff5c5c" stroke-width="4"/><circle cx="${ge.center[0]}" cy="${ge.center[1]}" r="10" fill="#ff5c5c"/>`;
  const geoScore=100-Math.min(100,Math.abs(ge.dx)*400+Math.abs(ge.dy)*400+Math.abs(ge.roll)*10+Math.abs(ge.lr-1)*300+Math.abs(ge.tb-1)*300);
  bar('geo',geoScore,`${(ge.coverage*100).toFixed(0)}% da imagem · ${ge.roll.toFixed(1)}°`);
  const sp=a.best_sharpness?100*a.sharpness/a.best_sharpness:0;
  bar('sharp',sp,`${a.sharpness.toFixed(0)} (máx. ${a.best_sharpness.toFixed(0)})`);
  const e=a.exposure;
  const ex=100-Math.min(100,Math.max(0,e.background-40)*1.5+Math.max(0,e.saturated-0.08)*300+Math.max(0,160-e.highlights));
  bar('expo',ex,`fundo ${e.background.toFixed(0)} · texto ${e.highlights.toFixed(0)} · estourado ${(e.saturated*100).toFixed(0)}%`);
  $('details').textContent=`desvio x ${(ge.dx*100).toFixed(1)}% · y ${(ge.dy*100).toFixed(1)}% · esq/dir ${ge.lr.toFixed(2)} · topo/base ${ge.tb.toFixed(2)}`;
 }else{bar('geo',0,'—');bar('sharp',0,'—');bar('expo',0,'—');$('details').textContent='';}
 $('det').innerHTML=g;
 $('model').textContent=st.model||'';
 $('af').style.display=st.has_af?'block':'none';
 if(st.lens!=null)$('lens-v').textContent=st.lens.toFixed(2);
 $('camstat').textContent=st.exposure_us?`tempo de exposição ${(st.exposure_us/1000).toFixed(1)} ms · ganho ${st.gain.toFixed(2)}`:'';
 $('cmd').textContent=st.command||'python3 painel_cam.py';
 $('saved').textContent=st.saved_corners?'Cantos guardados em '+st.corners_file:'';
}
$('ev').oninput=e=>{$('ev-v').textContent=(+e.target.value).toFixed(2);};
$('ev').onchange=e=>post('controls',{ev:+e.target.value});
$('lens').oninput=e=>{$('lens-v').textContent=(+e.target.value).toFixed(2);};
$('lens').onchange=e=>post('controls',{lens:+e.target.value});
$('autofocus').onclick=async()=>{$('autofocus').textContent='A focar…';const r=await post('controls',{autofocus:true});$('autofocus').textContent='Autofoco uma vez';if(r.lens!=null)$('lens').value=r.lens;};
$('save').onclick=async()=>{const r=await post('save');$('saved').textContent=r.error||('Cantos guardados em '+r.file);};
$('crop').onclick=()=>window.open('recorte.jpg?'+Date.now(),'_blank');
$('ocr').onclick=async()=>{
 $('ocr-out').innerHTML='<p class="small">A ler o painel…</p>';
 const r=await post('ocr');
 if(r.error){$('ocr-out').innerHTML=`<p class="small" style="color:#ff9a9a">${esc(r.error)}</p>`;return;}
 $('ocr-out').innerHTML=`<p class="small">Lido em ${r.seconds}s · ${r.rows.length} linhas</p><table>`+
  r.rows.map(x=>`<tr><td>${esc(x.scheduled)}</td><td>${esc(x.destination)}</td><td>${esc(x.platform)}</td><td>${esc(x.train)}</td><td>${esc(x.observations)}</td></tr>`).join('')+'</table>';
};
setInterval(poll,500);poll();
</script></body></html>"""


class State:
    def __init__(self, args, camera):
        self.args, self.camera = args, camera
        self.lock = threading.Lock()
        self.analysis, self.image, self.metadata = {}, None, {}
        self.ev, self.lens = args.ev, None
        self.memory = {}
        self.saved = False

    def command(self):
        cmd = "python3 painel_cam.py"
        if self.ev != -1.0:
            cmd += f" --ev {self.ev:g}"
        if self.lens is not None:
            cmd += f" --lens {self.lens:.2f}"
        return cmd

    def snapshot(self):
        with self.lock:
            md = self.metadata
            return {
                "analysis": self.analysis, "model": self.camera.model, "has_af": self.camera.has_af,
                "lens": md.get("LensPosition"), "exposure_us": md.get("ExposureTime"),
                "gain": md.get("AnalogueGain", 0), "command": self.command(),
                "saved_corners": self.saved, "corners_file": self.args.corners,
            }


def analysis_loop(state, stop):
    while not stop.is_set():
        t0 = time.monotonic()
        try:
            img, md = state.camera.capture()
            result = analyse(img, state.memory)
            with state.lock:
                state.image, state.metadata, state.analysis = img, md, result
        except Exception as exc:
            with state.lock:
                state.analysis = {"found": False, "tips": [{"level": "bad", "text": f"Erro: {exc}"}]}
        stop.wait(max(0.1, 0.5 - (time.monotonic() - t0)))


def make_handler(state, output):
    class Handler(server.BaseHTTPRequestHandler):
        def reply(self, body, ctype="application/json; charset=utf-8", code=200):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def current_crop(self):
            from painel_cam import straighten
            with state.lock:
                img, a = state.image, state.analysis
            if img is None or not a.get("found"):
                return None
            return straighten(img, a["corners"])

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                return self.reply(PAGE.encode(), "text/html; charset=utf-8")
            if path == "/analysis.json":
                return self.reply(state.snapshot())
            if path == "/recorte.jpg":
                crop = self.current_crop()
                if crop is None:
                    return self.send_error(404, "Painel não detetado")
                buf = io.BytesIO()
                crop.save(buf, "JPEG", quality=90)
                return self.reply(buf.getvalue(), "image/jpeg")
            if path == "/stream.mjpg":
                self.send_response(200)
                self.send_header("Cache-Control", "no-cache, private")
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=FRAME")
                self.end_headers()
                try:
                    while True:
                        with output.condition:
                            output.condition.wait()
                            frame = output.frame
                        self.wfile.write(b"--FRAME\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                         + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n")
                except Exception:
                    return
            self.send_error(404)

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length", 0))
                if not 0 <= length <= 4096:
                    return self.send_error(413)
            except ValueError:
                return self.send_error(400)
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self.send_error(400)
            if not isinstance(data, dict):
                return self.send_error(400)
            if self.path == "/controls":
                try:
                    if "ev" in data:
                        state.camera.set_ev(data["ev"])
                        state.ev = float(data["ev"])
                    if "lens" in data and state.camera.has_af:
                        state.camera.set_lens(data["lens"])
                        state.lens = float(data["lens"])
                    if data.get("autofocus") and state.camera.has_af:
                        lens = state.camera.autofocus()
                        state.lens = lens
                        return self.reply({"lens": lens})
                    state.memory["best_sharp"] = 0     # foco/exposição mudou: recomeça o máximo
                    return self.reply({})
                except Exception as exc:
                    return self.reply({"error": str(exc)})
            if self.path == "/save":
                with state.lock:
                    a = state.analysis
                if not a.get("found"):
                    return self.reply({"error": "Painel não detetado: nada para guardar."})
                Path(state.args.corners).write_text(json.dumps(a["corners"]))
                state.saved = True
                return self.reply({"file": state.args.corners})
            if self.path == "/ocr":
                if not shutil.which("tesseract"):
                    return self.reply({"error": "O tesseract não está instalado neste Pi (ver instruções de instalação offline)."})
                crop = self.current_crop()
                if crop is None:
                    return self.reply({"error": "Painel não detetado."})
                try:
                    import photo_to_mobilink as ocr
                    from tempfile import TemporaryDirectory
                    with TemporaryDirectory() as tmp:
                        path = Path(tmp) / "alinhar_teste.jpg"
                        crop.save(path, quality=92)
                        t0 = time.monotonic()
                        board = ocr.read_board(path)
                    rows = board.get("departures") or board.get("arrivals") or []
                    return self.reply({"seconds": round(time.monotonic() - t0, 1), "rows": rows})
                except Exception as exc:
                    return self.reply({"error": f"OCR falhou: {exc}"})
            self.send_error(404)

        def log_message(self, fmt, *args):
            pass

    return Handler


class StreamingServer(socketserver.ThreadingMixIn, server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--bind", default="127.0.0.1", help="local address (use an SSH tunnel)")
    parser.add_argument("--ev", type=float, default=-1.0, help="exposição inicial (-1)")
    parser.add_argument("--corners", default=str(BASE / "cantos.json"),
                        help="onde guardar os cantos (o mesmo que o painel_cam.py lê)")
    args = parser.parse_args()

    output = StreamingOutput()
    camera = Camera(output)
    try:
        camera.set_ev(args.ev)
    except Exception:
        pass
    time.sleep(1.5)

    state = State(args, camera)
    stop = threading.Event()
    threading.Thread(target=analysis_loop, args=(state, stop), daemon=True).start()

    web = StreamingServer((args.bind, args.port), make_handler(state, output))
    print(f"Alinhamento: abre http://{args.bind}:{args.port} no browser do PC  (câmara: {camera.model})")
    print("Ctrl+C para terminar.")
    try:
        web.serve_forever()
    except KeyboardInterrupt:
        print(f"\nA terminar. Comando sugerido:\n  {state.command()}")
    finally:
        stop.set()
        camera.stop()


if __name__ == "__main__":
    main()
