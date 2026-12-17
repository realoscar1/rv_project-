// =====================================================
//  Painel de estação ferroviária (simulação)
// =====================================================

const ROWS = 8;                 // linhas visíveis no painel

// ---------------- Tempo simulado ----------------
// SPEED = quantos minutos do sistema passam por cada minuto real.
// 3 → 1 minuto do painel = 20 s reais; 2 → 1 minuto = 30 s. Pode vir no endereço: /?speed=2
const linked = document.body.dataset.controller === "live";
let SPEED = Number(new URLSearchParams(location.search).get("speed")) || 3;
let realStart = performance.now(), simStart = Date.now(), session = null;
const simNow = () => simStart + (performance.now() - realStart) * SPEED;
// T is derived locally from the first scheduled bus, never its HOLD.
const minute = 60000;
let reference = Math.floor(simStart / minute) * minute + 6 * minute;
const scenario = document.getElementById("delay");
// URL fragments survive refresh but are never sent in HTTP requests.
scenario.value = ["#4", "#7"].includes(location.hash) ? location.hash.slice(1) : "0";
scenario.addEventListener("change", () => {
    history.replaceState(null, "", "#" + scenario.value);
    render();
});
let currentView = "departures";

// Tipos de comboio: numeração fixa para cada serviço
const TRAIN_TYPES = {
    "Alfa Pendular":   { code: "AP",   min: 120 },
    "Intercidades":    { code: "IC",   min: 500 },
    "Inter-Regional":  { code: "IR",   min: 800 },
    "Regional":        { code: "REGI", min: 4000 },
    "Urbano":          { code: "SUBU", min: 16000 },
    "Urbano Cascais":  { code: "SUBU", min: 19000 }
};


// Nomes abreviados, como aparecem nos ecrãs
const SHORT_NAMES = {
    "Lisboa-Santa Apolónia": "LISBOA-APOLÓNIA",
    "Lisboa-Oriente": "LISBOA-ORIENTE",
    "Porto-Campanhã": "PORTO-CAMPANHÃ",
    "Castanheira do Ribatejo": "CASTANH.RIBATEJO",
    "Vila Real de Santo António": "V.R.STO.ANTÓNIO",
    "Albufeira-Ferreiras": "ALBUFEIRA",
    "Viana do Castelo": "VIANA CASTELO",
    "São Pedro do Estoril": "S.PEDRO ESTORIL"
};


// Linha de Cascais (concelho de Oeiras): serviços para Cais do Sodré, Oeiras,
// São Pedro do Estoril e Cascais. Linhas 1 e 2 (a estação de Oeiras tem 3).
const cascais = (platforms) => [
    ["Cais do Sodré", "Urbano Cascais", platforms[0]],
    ["Cais do Sodré", "Urbano Cascais", platforms[0]],
    ["Cascais", "Urbano Cascais", platforms[1]],
    ["Cascais", "Urbano Cascais", platforms[1]],
    ["Oeiras", "Urbano Cascais", platforms[1]],
    ["São Pedro do Estoril", "Urbano Cascais", platforms[1]]
];


// Destinos / origens possíveis por estação: [nome, tipo, linha]
const stations = {
    "Lisboa-Oriente": [
        ["Porto-Campanhã", "Alfa Pendular", "5"],
        ["Faro", "Intercidades", "3"],
        ["Coimbra-B", "Intercidades", "5"],
        ["Sintra", "Urbano", "3"],
        ["Sintra", "Urbano", "4"],
        ["Alverca", "Urbano", "1"],
        ["Azambuja", "Urbano", "4"],
        ["Castanheira do Ribatejo", "Urbano", "1"],
        ["Alcântara-Terra", "Urbano", "4"],
        ["Lisboa-Santa Apolónia", "Urbano", "2"],
        ["Tomar", "Regional", "5"],
        ["Guarda", "Intercidades", "6"],
        ["Évora", "Intercidades", "7"]
    ],
    "Lisboa-Santa Apolónia": [
        ["Porto-Campanhã", "Alfa Pendular", "1"],
        ["Coimbra-B", "Intercidades", "2"],
        ["Azambuja", "Urbano", "4"],
        ["Castanheira do Ribatejo", "Urbano", "5"],
        ["Tomar", "Regional", "3"],
        ["Guarda", "Intercidades", "2"],
        ["Covilhã", "Intercidades", "1"],
        ["Entroncamento", "Inter-Regional", "6"]
    ],
    "Porto-Campanhã": [
        ["Lisboa-Santa Apolónia", "Alfa Pendular", "1"],
        ["Faro", "Alfa Pendular", "1"],
        ["Braga", "Urbano", "2"],
        ["Guimarães", "Urbano", "5"],
        ["Aveiro", "Urbano", "6"],
        ["Porto-São Bento", "Urbano", "4"],
        ["Coimbra-B", "Intercidades", "3"],
        ["Viana do Castelo", "Regional", "8"],
        ["Régua", "Inter-Regional", "7"]
    ],
    "Coimbra-B": [
        ["Lisboa-Santa Apolónia", "Alfa Pendular", "2"],
        ["Porto-Campanhã", "Alfa Pendular", "1"],
        ["Aveiro", "Regional", "3"],
        ["Figueira da Foz", "Urbano", "4"],
        ["Coimbra", "Urbano", "5"],
        ["Guarda", "Intercidades", "2"],
        ["Entroncamento", "Regional", "3"]
    ],
    "Faro": [
        ["Lisboa-Oriente", "Intercidades", "1"],
        ["Porto-Campanhã", "Alfa Pendular", "1"],
        ["Lagos", "Regional", "2"],
        ["Tavira", "Regional", "3"],
        ["Vila Real de Santo António", "Regional", "3"],
        ["Portimão", "Regional", "2"],
        ["Albufeira-Ferreiras", "Regional", "1"]
    ],

    // ---- Oeiras (Linha de Cascais) ----
    "Oeiras": [
        ["Cais do Sodré", "Urbano Cascais", "1"],
        ["Cascais", "Urbano Cascais", "2"],
        ["Algés", "Urbano Cascais", "3"],
        ["São Pedro do Estoril", "Urbano Cascais", "2"],
        ["Paço de Arcos", "Urbano Cascais", "1"],
        ["Estoril", "Urbano Cascais", "2"],
        ["Caxias", "Urbano Cascais", "3"],
        ["Carcavelos", "Urbano Cascais", "2"]
    ],
    "Algés": cascais(["1", "2"]),
    "Cruz Quebrada": cascais(["1", "2"]),
    "Caxias": cascais(["1", "2"]),
    "Paço de Arcos": cascais(["1", "2"]),
    "Santo Amaro": cascais(["1", "2"])
};


// Mensagens da faixa inferior (rodam a cada 8 s)
const MESSAGES = [
    "Contribua para uma estação mais limpa!<br>Não deite lixo para a via.",
    "Por motivos de segurança, não ultrapasse a linha amarela<br>junto à plataforma.",
    "Distribua-se ao longo da plataforma.<br>Há carruagens com mais lugares disponíveis.",
    "Valide o seu título de transporte<br>antes de embarcar.",
    "Atenção: circulação condicionada por perturbações na rede.<br>Consulte as observações."
];


// ---------------- Utilitários ----------------

const pad = n => String(n).padStart(2, "0");

const fmt = ms => {
    const d = new Date(ms);
    return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
};

const shortName = name => SHORT_NAMES[name] || name.toUpperCase();


// Recálculo a partir de T: atualizar o browser não sorteia novos serviços.
// As chegadas secundárias ficam antes de T ou depois das duas partidas.
function timetable(now) {
    const elapsed = (now - reference) / minute;
    const rows = [];
    function add(id, offset, delay = 0, cancelled = false) {
        const scheduled = reference + offset * minute;
        const expected = scheduled + delay * minute;
        // Painel normal: cada comboio sai à sua hora (suprimidos à hora programada,
        // atrasados à nova hora). Sem exceções para o comboio da experiência.
        const until = cancelled ? scheduled : expected;
        if (now >= until) return;
        let text = "", cls = "";                 // sem novidade: observação vazia, como nos painéis reais
        if (cancelled) {
            text = "Suprimido";
            cls = "cancelled";
        } else if (delay) {
            text = "NOVA HORA: " + fmt(expected);
            cls = "delayed";
        } else if (expected > now && expected - now <= 2 * minute) {
            text = currentView === "arrivals" ? "A chegar" : "Em embarque";
            cls = "boarding";
        }
        // Último minuto antes da hora efetiva: hora e destino piscam (todos os comboios).
        const blink = !cancelled && expected > now && expected - now <= minute;
        rows.push({id, scheduled, text, cls, blink});
    }

    add(-2, -4);
    add(-1, -2, 0, true);
    add(0, 0, Number(scenario.value));
    // Um serviço a cada 3 min. A previsão é revista antes da chegada;
    // os suprimidos saem à hora programada, os atrasados à nova hora.
    const start = Math.max(0, Math.floor((elapsed - 15 - 6) / 3));
    for (let n = start; rows.length < ROWS; n++) {
        const offset = 15 + 3 * n;
        const left = offset - elapsed;
        const pattern = n % 6;
        let delay = 0;
        if (pattern === 0) delay = left > 14 ? 3 : left > 8 ? 5 : 6;
        if (pattern === 2 && left <= 24) delay = left > 17 ? 2 : 4;
        if (pattern === 4 && left <= 20) delay = left > 15 ? 3 : 5;
        add(n + 1, offset, delay, pattern === 1 || (pattern === 5 && left <= 21));
    }
    return rows;
}

let previousIds = [], previousKey = "";

// ---------------- Renderização ----------------

function updateClock() {
    const now = new Date(simNow());     // relógio do painel = tempo simulado
    document.getElementById("clock").textContent =
        `${pad(now.getHours())}:${pad(now.getMinutes())}`;
    document.getElementById("update-time").textContent =
        `${now.toLocaleTimeString("pt-PT")} (hora simulada)`;
}

function render() {
    if (linked && session === null) return;
    const select = document.getElementById("station");
    const stationName = select.value;

    if (!stations[stationName]) {
        console.error("Estação não encontrada:", stationName);
        return;
    }

    document.getElementById("station-name").textContent =
        select.options[select.selectedIndex].text;

    document.getElementById("board-title").textContent =
        currentView === "departures" ? "PARTIDAS / DEPARTURES" : "CHEGADAS / ARRIVALS";

    document.getElementById("dest-header").textContent =
        currentView === "departures" ? "DESTINO" : "ORIGEM";

    const services = stations[stationName].filter(([place]) => place !== stationName);
    const rows = timetable(simNow());
    const ids = rows.map(row => row.id);
    // Ao trocar de estação ou de vista não há animação de subida.
    const key = stationName + "-" + currentView;
    if (key !== previousKey) previousIds = [];
    previousKey = key;
    document.getElementById("train-list").innerHTML = rows.map(({id, scheduled, text, cls, blink}, i) => {
        const index = (id % services.length + services.length) % services.length;
        const [place, type, line] = services[index];
        const service = TRAIN_TYPES[type];
        const number = service.min + (id % 100 + 100) % 100;
        const old = previousIds.indexOf(id);
        const animation = !previousIds.length ? "" : old < 0 ? "enter" : old > i ? "shift-up" : "";
        return `
            <tr class="${animation}${blink ? " blink" : ""}">
                <td class="time">${fmt(scheduled)}</td>
                <td class="dest">${shortName(place)}</td>
                <td class="line">${line}</td>
                <td class="train">${service.code} ${number}</td>
                <td class="obs ${cls}">${text}</td>
            </tr>`;
    }).join("");
    previousIds = ids;

    updateClock();
}


// ---------------- Faixa de mensagens ----------------

let messageIndex = 0;

function rotateMessage() {
    const el = document.getElementById("message");
    el.classList.add("fade");

    setTimeout(() => {
        el.innerHTML = MESSAGES[messageIndex];
        messageIndex = (messageIndex + 1) % MESSAGES.length;
        el.classList.remove("fade");
    }, 400);
}


// ---------------- Eventos ----------------

function setView(view) {
    currentView = view;
    document.getElementById("departures").classList.toggle("active", view === "departures");
    document.getElementById("arrivals").classList.toggle("active", view === "arrivals");
    render();
}

document.getElementById("departures").addEventListener("click", () => setView("departures"));
document.getElementById("arrivals").addEventListener("click", () => setView("arrivals"));
document.getElementById("station").addEventListener("change", render);

function toggleFullscreen() {
    const screen = document.getElementById("screen");
    if (document.fullscreenElement) {
        document.exitFullscreen();
    } else if (screen.requestFullscreen) {
        screen.requestFullscreen();
    }
}

document.getElementById("fullscreen").addEventListener("click", toggleFullscreen);

// Atalhos: P = partidas, C = chegadas, F = ecrã inteiro
document.addEventListener("keydown", e => {
    if (e.target.tagName === "SELECT") return;
    const k = e.key.toLowerCase();
    if (k === "p") setView("departures");
    if (k === "c") setView("arrivals");
    if (k === "f") toggleFullscreen();
});


// ---------------- Arranque ----------------

const label = document.querySelector(".simulation");
function describe() {
    label.textContent = (linked ? "● MOBILINK" : "● MODO SIMULADO") +
        " ×" + SPEED + " (1 min = " + Math.round(60 / SPEED) + " s)";
}
async function syncClock() {
    const start = performance.now();
    try {
        const response = await fetch("/api/obu/clock", {cache: "no-store", signal: AbortSignal.timeout(2500)});
        const clock = await response.json();
        if (!clock.live || !clock.session || ![1, 3].includes(clock.panel_speed) ||
            !Number.isFinite(Date.parse(clock.now))) throw Error("clock");
        const first = Date.parse(clock.departures?.OBU_1);
        const second = Date.parse(clock.departures?.OBU_2);
        if (!Number.isFinite(first) || !Number.isFinite(second) || first % minute !== 0 ||
            (clock.dual_track ? second <= first : second - first !== 5 * minute))
            throw Error("schedule");
        reference = first - 5 * minute;
        session = clock.session;
        SPEED = clock.panel_speed;
        realStart = (start + performance.now()) / 2;
        simStart = Date.parse(clock.now);
        describe();
        render();
    } catch {
        session = null;
        label.textContent = "Sem relógio ou horário coordenado";
        document.getElementById("train-list").replaceChildren();
        document.getElementById("clock").textContent = "--:--";
    } finally { setTimeout(syncClock, 5000); }
}
if (linked) {
    document.getElementById("station").value = "Oeiras";
    setView("arrivals");
    syncClock();
} else {
    describe();
    render();
}
rotateMessage();
setInterval(render, 1000);
setInterval(rotateMessage, 8000);