# Oeiras — versão final para calibração

Se já tens a versão 3× anterior, atualiza **só o PC**. Não substituas os perfis de calibração. Para uma instalação inicial usa [GUIA_REDE.md](GUIA_REDE.md) para a distribuição e os túneis e [PISTA.md](PISTA.md) para a pista.

## Arranque de uma experiência

1. Para a execução anterior (OBUs, OCR e Controller), sem tração. Mantém os túneis e as três RSUs em funcionamento. Confirma que PC e Pi da câmara têm a hora real acertada e o mesmo fuso horário. No PowerShell na raiz do projeto:

```powershell
git switch feature/physical-integration
git pull --ff-only
py -3 web_dashboard.py --port 8080 --external-obus --remote-rsus --live --panel-speed 3
```

2. No PC abre [o painel](http://127.0.0.1:8080/painel/), Oeiras → Chegadas. Escolhe **Cenário** antes de iniciar a câmara. Podes abrir diretamente [sem atraso](http://127.0.0.1:8080/painel/#0), [4 minutos](http://127.0.0.1:8080/painel/#4) ou [7 minutos](http://127.0.0.1:8080/painel/#7) num novo separador. Mantém o mesmo cenário até ao fim. Não uses server.py. O fragmento do endereço não é enviado ao servidor.
3. No [dashboard](http://127.0.0.1:8080/lab/) confirma que inicialmente não há comboios. Inicia as OBUs com os comandos abaixo, confirma V2V e só então inicia o OCR. Em cada Pi usa a pasta da versão atual. Exemplos de ensaio sem tração, assumindo perfis a 30% e P5 a 2,70 m (substitui pela distância medida).

**Pi Zero 1**
```bash
python3 physical_obu.py --live --obu OBU_1 --bind 10.1.22.3 --peer-host 10.1.22.4 --arrival-min 0 --shared-schedule --motor dry-run --route --p5-m 2.70 --p5-dwell 5 --dr-profile dr_profile.json --duty 30
```

**Pi Zero 2**
```bash
python3 physical_obu.py --live --obu OBU_2 --bind 10.1.22.4 --peer-host 10.1.22.3 --arrival-min 0 --shared-schedule --motor dry-run --route --p5-m 2.70 --p5-dwell 5 --dr-profile dr_profile.json --duty 30
```

**Pi 4 da câmara** — uma só instância, com o painel visível:
```bash
python3 painel_cam.py --live --send --interval 5 --station-id OEIRAS --dashboard-url http://127.0.0.1:8080
```

## Verificação

T é o início do minuto seguinte ao arranque do Controller mais 5 minutos simulados. A 3×, T ocorre após 100–120 s reais. A partida programada da OBU 1 é T+5 e a da OBU 2 é T+10, independentemente do cenário. Não uses os antigos parâmetros de partida ou intervalo. O painel deduz T da primeira partida programada, não da autorizada. Em Oeiras, identifica o **SUBU 19000, Cais do Sodré** pelo número, não pela posição. Só este comboio recebe o atraso do cenário. Na versão atual do painel, a linha desaparece à hora prevista de chegada (tal como as outras linhas). Os outros serviços incluem alterações de hora e supressões automáticas, mesmo em «Sem atraso». Dois serviços iniciais saem antes de T; os seguintes estão programados a partir de T+15, de três em três minutos. A lista renova-se sem sorteios. Só a câmara transmite o serviço e a previsão ao Controller.

| Cenário | ETA | Passageiros prontos | Decisão esperada com os valores de laboratório |
|---|---|---|---|
| Sem atraso | T | T+3 | Sem HOLD; OBU 1 às T+5 |
| +4 min | T+4 | T+7 | HOLD de 120 s para a OBU 1, se aprovado; autorização T+7 |
| +7 min | T+7 | T+10 | Espera de 5 min excede o máximo de 3; ligação pela OBU 2 às T+10 |

Confirma no dashboard a hora lida, os três recibos, o V2V e a partida autorizada. A decisão é do Controller e depende dos estados recebidos. Um HOLD de 2 min dura 40 s reais a 3×. O movimento e a pausa na P5 continuam em tempo real.

**Faixa única (modo por defeito):** conserva-se a antiga proteção por OCR e apenas um carro físico de cada vez. No cenário +7, para testar a ligação deixa a OBU 1 com motor desligado. Para os dois carros físicos nos três cenários, usa o modo de duas faixas descrito abaixo. Para uma nova experiência reinicia Controller, OBUs e OCR, reposiciona os carros e volta a escolher o cenário antes da captura.

## Dois autocarros regulares em faixas independentes

Segue [PISTA.md](PISTA.md). As duas faixas têm de estar fisicamente separadas de P4 até ao fim, incluindo a zona de paragem e a margem de travagem. A configuração não é um sensor de obstáculos.

Com os túneis e RSUs já ativos, começa por testar sem GPIO nos dois Pi Zero:

```powershell
py -3 web_dashboard.py --port 8080 --external-obus --remote-rsus --live --panel-speed 3 --dual-track
```

**OBU 1** (perfil próprio):

```bash
python3 physical_obu.py --live --obu OBU_1 --bind 10.1.22.3 --peer-host 10.1.22.4 --arrival-min 0 --shared-schedule --lane 1 --motor dry-run --route --p5-m 2.70 --p5-dwell 5 --dr-profile dr_profile.json --duty 30
```

**OBU 2** (perfil próprio):

```bash
python3 physical_obu.py --live --obu OBU_2 --bind 10.1.22.4 --peer-host 10.1.22.3 --arrival-min 0 --shared-schedule --lane 2 --motor dry-run --route --p5-m 2.70 --p5-dwell 5 --dr-profile dr_profile.json --duty 30
```

Escolhe #0, #4 ou #7 no painel e inicia a câmara como acima. Confirma ambas as faixas e V2V no dashboard. As partidas regulares e o fim de um HOLD confirmado dependem do horário autorizado, não da frescura do OCR. No fim do HOLD, a OBU valida o mesmo pedido e evento ferroviário aprovados localmente e pelo Controller, o limite máximo de espera, a viagem, o relógio, a sessão, a comunicação V2V, as faixas e a inexistência de controlos pendentes. Se o comboio tiver desaparecido do painel ou a leitura estiver antiga, o autocarro retoma o serviço na hora autorizada; isso não comprova a chegada do comboio nem o embarque. A decisão de criar, atualizar ou cancelar o HOLD continua a pertencer ao Controller. Sem autorização consistente a partida fica bloqueada.

| Cenário | OBU 1 | OBU 2 |
|---|---|---|
| 0 min | T+5 | T+10 |
| 4 min | T+7, HOLD aprovado | T+10 |
| 7 min | T+5, antes do comboio | T+10 |

Após validação de cada percurso com as rodas suspensas, calibração por veículo, supervisão e corte independente, reinicia toda a experiência e seleciona `--motor hardware` em ambos os comandos apenas se as faixas estiverem fisicamente isoladas. Não reutilizes a mesma pista para os dois carros armados. A faixa declarada pelo OBU deve corresponder ao Controller e ao V2V recebido. Configuração incompatível ou perda de comunicação impede a partida ou interrompe o percurso, sem retoma automática.

Com 5 min de intervalo a 3×, os percursos físicos podem não coincidir no tempo; ambos continuam a circular na mesma experiência. Para demonstrar sobreposição temporal **separadamente**, no cenário #0 acrescenta `--interval 30` ao Controller (10 s reais entre partidas); ajusta o intervalo às durações realmente medidas. Os horários e resultados da tabela acima aplicam-se apenas ao intervalo normal de 300 s. O painel ferroviário mantém a referência T derivada da primeira partida.

Testes sem GPIO: `python check_dr_lab.py --dual-track --panel-speed 3` demonstra sobreposição com velocidades simuladas; `python check_live_lab.py --dual-track --panel-speed 3 --delay 0` (também 4 e 7) valida a decisão e horário com OCR de imagem gerada, não o movimento físico. Para verificar os dois percursos completos no caso +4 com uma única leitura OCR que fica antiga antes da ETA, usa `python check_live_lab.py --dual-track --panel-speed 3 --delay 4 --run-routes` (cerca de quatro minutos, sem GPIO).

## Testes locais sem GPIO

Com os serviços parados, executa em PowerShell (requisitos OCR existentes):
```powershell
foreach ($speed in 1,3) {
    py -3 check_dr_lab.py --panel-speed $speed
    py -3 check_live_lab.py --panel-speed $speed
    foreach ($delay in 0,4,7) {
        py -3 check_live_lab.py --panel-speed $speed --delay $delay
    }
}
```
