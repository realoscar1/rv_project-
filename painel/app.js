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
const keepArrival = () => linked && currentView === "arrivals";
const storageKey = key => "mobilink:" + key;
function restore(key) {
    if (!linked) return null;
    try {
        const saved = JSON.parse(sessionStorage.getItem(storageKey(key)));
        if (saved?.session !== session || !Array.isArray(saved.rows)) return null;
        for (const t of saved.rows) {
            usedNumbers.add(t.number);
            nextId = Math.max(nextId, t.id + 1);
        }
        return saved.rows;
    } catch { return null; }
}

let currentView = "departures";
const boards = {};              // estado de cada painel: "estação-vista" -> lista de comboios
const shownIds = {};            // comboios mostrados no último desenho (para animar a subida)


// Tipos de comboio: prefixo e gama de números (como nos painéis reais)
const TRAIN_TYPES = {
    "Alfa Pendular":   { code: "AP",   min: 120,   max: 139 },
    "Intercidades":    { code: "IC",   min: 500,   max: 599 },
    "Inter-Regional":  { code: "IR",   min: 800,   max: 999 },
    "Regional":        { code: "REGI", min: 4000,  max: 4999 },
    "Urbano":          { code: "SUBU", min: 16000, max: 18999 },
    "Urbano Cascais":  { code: "SUBU", min: 19000, max: 19999 }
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
        ["Cais do Sodré", "Urbano Cascais", "3"],
        ["Cais do Sodré", "Urbano Cascais", "1"],
        ["Cascais", "Urbano Cascais", "2"],
        ["Cascais", "Urbano Cascais", "2"],
        ["São Pedro do Estoril", "Urbano Cascais", "2"]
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

const rand = (min, max) => Math.floor(Math.random() * (max - min + 1)) + min;

const pick = arr => arr[Math.floor(Math.random() * arr.length)];

const shortName = name => SHORT_NAMES[name] || name.toUpperCase();


// ---------------- Geração de comboios ----------------

// Comboios atrasados ("NOVA HORA") saem do painel à nova hora (como na realidade).
// Mete false para saírem à hora programada, como os outros.
const KEEP_DELAYED_UNTIL_NEW_TIME = true;

// Números de comboio já usados nesta sessão: nunca se repetem
const usedNumbers = new Set();
let nextId = 1;

function uniqueNumber(t) {
    for (let i = 0; i < 1000; i++) {
        const number = `${t.code} ${rand(t.min, t.max)}`;
        if (!usedNumbers.has(number)) {
            usedNumbers.add(number);
            return number;
        }
    }
    return `${t.code} ${t.max + usedNumbers.size}`;   // gama esgotada (não deve acontecer)
}

// Escolhe destino/origem evitando repetições:
//  - nunca o mesmo destino que o comboio anterior (nem o de antes, se houver destinos que cheguem)
//  - o mesmo destino não enche o painel (máx. 2 vezes quando há alternativas)
function pickDestination(stationName, board) {
    const all = stations[stationName].filter(([place]) => place !== stationName);
    const places = new Set(all.map(o => o[0])).size;
    // Com 4+ destinos evita os 2 últimos (assim, quando sai um comboio do meio,
    // os vizinhos continuam diferentes); com poucos destinos evita só o último.
    const recent = board.slice(places >= 4 ? -2 : -1).map(t => t.place);
    const previous = board.length ? board[board.length - 1].place : null;
    const maxSame = Math.max(2, Math.ceil(ROWS / places));
    const count = place => board.filter(t => t.place === place).length;

    const filters = [
        o => !recent.includes(o[0]) && count(o[0]) < maxSame,
        o => !recent.includes(o[0]),
        o => o[0] !== previous,
        () => true
    ];
    for (const ok of filters) {
        const options = all.filter(ok);
        if (options.length) return pick(options);
    }
}

// Cria um comboio fictício com hora programada e observação fixa
function makeTrain(stationName, scheduled, board) {
    const [place, type, line] = pickDestination(stationName, board);
    const t = TRAIN_TYPES[type];

    // Estado do comboio (fica fixo para este comboio)
    const r = Math.random();
    let status = "normal";
    let delay = 0;

    if (r < 0.12) {
        status = "cancelled";
    } else if (r < 0.32) {
        status = "delayed";
        delay = rand(3, 15);
    }

    return {
        id: nextId++,
        place,
        line,
        number: uniqueNumber(t),
        scheduled,
        status,
        expected: scheduled + delay * 60000
    };
}

// Hora "redonda" ao minuto
const roundMinute = ms => Math.ceil(ms / 60000) * 60000;

function nextTime(prev) {
    return prev + rand(1, 9) * 60000;
}

// Hora a que o comboio sai do painel
function leavesAt(train) {
    if (train.status === "delayed" && KEEP_DELAYED_UNTIL_NEW_TIME) return train.expected;
    return train.scheduled;
}

function initBoard(stationName) {
    const list = [];
    let t = roundMinute(simNow() + 60000);

    for (let i = 0; i < ROWS; i++) {
        list.push(makeTrain(stationName, t, list));
        t = nextTime(t);
    }
    return list;
}

// Quando o relógio chega à hora de um comboio, ele é apagado,
// os de baixo sobem uma linha e entra um comboio novo no fim.
function refreshBoard(stationName, list) {
    const now = simNow();
    // Keep evidence visible to the OCR throughout the three-minute transfer.
    const remaining = list.filter(train => leavesAt(train) +
        (keepArrival() && train.status !== "cancelled" ? 240000 : 0) > now);

    while (remaining.length < ROWS) {
        const last = remaining.length
            ? Math.max(remaining[remaining.length - 1].scheduled, roundMinute(now))
            : roundMinute(now);
        remaining.push(makeTrain(stationName, nextTime(last), remaining));
    }

    return remaining;
}


// ---------------- Observações ----------------

function getObservation(train) {
    const now = simNow();
    const minsLeft = (train.expected - now) / 60000;

    if (train.status === "cancelled") {
        return { text: "Suprimido", cls: "cancelled", blink: false };
    }

    if (keepArrival() && minsLeft <= 0 && train.status === "normal") {
        return {text: "Horário CP", cls: "", blink: false};
    }
    if (train.status === "delayed") {
        return {
            text: `NOVA HORA: ${fmt(train.expected)}`,
            cls: "delayed",
            blink: !linked && minsLeft <= 1
        };
    }

    if (minsLeft <= 2) {
        return {
            text: currentView === "departures" ? "Em embarque" : "A chegar",
            cls: "boarding",
            blink: !linked && minsLeft <= 1
        };
    }

    return { text: "", cls: "", blink: false };
}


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

    const key = `${stationName}-${currentView}`;
    boards[key] = refreshBoard(stationName, boards[key] || restore(key) || initBoard(stationName));
    if (linked) {
        try { sessionStorage.setItem(storageKey(key), JSON.stringify({session, rows: boards[key]})); }
        catch { /* Storage is optional. */ }
    }

    document.getElementById("station-name").textContent =
        select.options[select.selectedIndex].text;

    document.getElementById("board-title").textContent =
        currentView === "departures" ? "PARTIDAS / DEPARTURES" : "CHEGADAS / ARRIVALS";

    document.getElementById("dest-header").textContent =
        currentView === "departures" ? "DESTINO" : "ORIGEM";

    const before = shownIds[key] || [];
    const removed = before.filter(id => !boards[key].some(t => t.id === id)).length;
    const shift = removed > 0 && before.length > 0;
    shownIds[key] = boards[key].map(t => t.id);

    const escape = value => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;");
    const rows = boards[key].slice(0, ROWS).map(train => {
        const obs = getObservation(train);
        const isNew = shift && !before.includes(train.id);
        const classes = [
            obs.blink ? "blink" : "",
            shift ? (isNew ? "enter" : "shift-up") : ""
        ].join(" ").trim();
        return `
            <tr class="${classes}">
                <td class="time">${fmt(train.scheduled)}</td>
                <td class="dest">${escape(shortName(train.place))}</td>
                <td class="line">${escape(train.line)}</td>
                <td class="train">${escape(train.number)}</td>
                <td class="obs ${obs.cls}">${obs.text}</td>
            </tr>`;
    });

    document.getElementById("train-list").innerHTML = rows.join("");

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
        if (session !== clock.session) {
            for (const key of Object.keys(boards)) delete boards[key];
            session = clock.session;
        }
        SPEED = clock.panel_speed;
        realStart = (start + performance.now()) / 2;
        simStart = Date.parse(clock.now);
        describe();
        render();
    } catch {
        session = null;
        label.textContent = "Sem ligação ao Controller";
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
