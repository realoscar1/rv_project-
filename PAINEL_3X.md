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

T é o início do minuto seguinte ao arranque do Controller mais 5 minutos simulados. A 3×, T ocorre após 100–120 s reais. A partida programada da OBU 1 é T+5 e a da OBU 2 é T+10, independentemente do cenário. Não uses os antigos parâmetros de partida ou intervalo. O painel deduz T da primeira partida programada, não da autorizada. Em Oeiras, identifica o **SUBU 19000, Cais do Sodré** pelo número, não pela posição. Só este comboio recebe o atraso do cenário. Mantém-se no painel de chegadas até T+14 para renovar as leituras OCR. Os outros serviços incluem alterações de hora e supressões automáticas, mesmo em «Sem atraso». Dois serviços iniciais saem antes de T; os seguintes estão programados a partir de T+15, de três em três minutos. A lista renova-se sem sorteios. Só a câmara transmite o serviço e a previsão ao Controller.

| Cenário | ETA | Passageiros prontos | Decisão esperada com os valores de laboratório |
|---|---|---|---|
| Sem atraso | T | T+3 | Sem HOLD; OBU 1 às T+5 |
| +4 min | T+4 | T+7 | HOLD de 120 s para a OBU 1, se aprovado; autorização T+7 |
| +7 min | T+7 | T+10 | Espera de 5 min excede o máximo de 3; ligação pela OBU 2 às T+10 |

Confirma no dashboard a hora lida, os três recibos, o V2V e a partida autorizada. A decisão é do Controller e depende dos estados recebidos. Um HOLD de 2 min dura 40 s reais a 3×. O movimento e a pausa na P5 continuam em tempo real.

**Segurança:** no cenário +7, a OBU 1 em modo de movimento fica bloqueada por OCR às T+5 porque o comboio ainda não chegou. Não há retoma automática. Para testar fisicamente a ligação nesse cenário, escolhe a OBU 2 e deixa a OBU 1 em `--motor off` sem argumentos de percurso. Segue [PISTA.md](PISTA.md): apenas um carro físico de cada vez. Para uma nova experiência reinicia Controller, OBUs e OCR, reposiciona os carros e volta a escolher o cenário antes da captura.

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
