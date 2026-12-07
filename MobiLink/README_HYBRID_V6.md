# MobiLink — integração híbrida com painel ferroviário V6

**Versão de integração:** 30 novembro 2026  
**Origem:** `painel_v6.zip` fornecido pela equipa. A versão original é preservada em `painel_v6_original/`.

## O que está realmente implementado

1. `painel_v6_original/`: cópia integral dos quatro ficheiros recebidos (`app.js`, `index.html`, `server.py`, `style.css`). Não há alterações no trabalho original da equipa.
2. `painel_v6_integrado/`: cópia opcional, com uma ligação JSON ao backend MobiLink. **Não contém captura de câmara, OCR ou processamento de imagem.**
3. `data/shared_oeiras.json`: 20 passagens em Oeiras, extraídas das linhas de dias úteis da tabela oficial CP em vigor desde **8/11/2026**. Data de referência de demonstração: **2/12/2026**, uma quarta-feira. Os horários são um *snapshot* de horário programado, não o estado real da circulação.
4. `hybrid_data.py`: importa trajetos e horários de autocarros **diretamente de um ZIP GTFS oficial da Carris Metropolitana**. Verifica paragens, direção e ordem de visita, calendário de serviços e exceções. Não aceita dados fictícios como GTFS oficial.
5. `rail_bridge.py`: permite simular atrasos de 0 a 30 minutos sobre a base CP, gerar a ETA revista e construir mensagens `DENM` de aplicação, compatíveis com `protocol.py`.
6. `web_dashboard.py`: disponibiliza o painel V6 no mesmo servidor e endpoints JSON para partilhar o estado ferroviário. Continua a suportar a demo TCP fictícia e a avaliação Fase 11.
7. `evaluation.py`: passa a aceitar `--scenario official` **somente** após importar pelo menos dois percursos GTFS válidos. As simulações de atraso, procura e HOLD continuam sintéticas.

## Começar — Windows

1. Descompactar o ZIP num diretório novo.
2. Abrir `MobiLink/INICIAR_SIMULADOR.bat` (usa uma porta local livre).
3. No dashboard, escolher **Abrir painel V6 integrado**, ou abrir `http://127.0.0.1:PORTA/painel-v6/?mobilink=1`.
4. Selecionar um comboio CP (por exemplo o das **08:45**) e aplicar `+5 min`.
5. O painel passa a mostrar `NOVA HORA: 08:50`. A API `/api/shared-schedule` reflete essa mesma alteração; `/api/rail/event?train_id=...` devolve a mensagem de evento (apenas se tiver atraso).

**Atenção:** quando a V6 integrada é aberta com `?mobilink=1`, a vista "Oeiras / Chegadas" mostra o *snapshot* CP e a hora simulada de referência. As outras estações e o modo V6 original continuam a gerar dados fictícios, exatamente como antes. Sem `?mobilink=1` o painel mantém a lógica original.

## Horários oficiais dos autocarros

A ferramenta oficial da Carris Metropolitana distribui o feed estático GTFS em `https://api.carrismetropolitana.pt/gtfs`.

No computador com internet, dentro de `MobiLink/`, executar:

```powershell
py -3 hybrid_data.py --date 2026-12-02 --download
```

Ou, se o ficheiro `CM_GTFS.zip` já foi descarregado:

```powershell
py -3 hybrid_data.py --date 2026-12-02 --gtfs "C:\caminho\CM_GTFS.zip"
```

O comando imprime a contagem de viagens válidas e, quando encontra **pelo menos duas partidas** Oeiras estação → Taguspark/IST, cria automaticamente:

- `data/shared_oeiras.json` — comboios CP e autocarros Carris com os respetivos IDs de serviço/paragem, horários reais planeados e SHA-256 do ZIP GTFS;
- `config/scenario_oeiras_gtfs.json` — configuração da avaliação com **horários planeados** e **ocupação, atrasos e autorizações ainda simulados**.

Reiniciar `INICIAR_SIMULADOR.bat` para o dashboard reconhecer o novo perfil `official`.

```powershell
py -3 evaluation.py --scenario official --runs 500 --seed 42
```

O relatório exportado usa a legenda `REAL_PLANNED_TIMETABLES_SIMULATED_DELAYS_AND_VEHICLES`; **não** deve ser interpretado como resultados operacionais reais, dados CP em tempo real ou testes ITS-G5. Se não forem encontradas duas viagens compatíveis no GTFS para a data escolhida, o programa não cria o cenário. Para outros dias/horários é necessário validar os horários CP correspondentes; o CSV embebido só cobre manhãs de dias úteis, desde 8/11/2026, sem feriados.

## Endpoints disponíveis

| HTTP | Recurso | Comportamento |
|---|---|---|
| `GET` | `/painel-v6/?mobilink=1` | Painel V6 com vista CP e atraso controlado |
| `GET` | `/api/shared-schedule` | Base JSON CP + Carris, se importada, com ETA e atraso atual |
| `POST` | `/api/rail/delay` | JSON `{ "train_id": "...", "delay_minutes": 5 }`; alterado só em memória |
| `GET` | `/api/rail/event?train_id=...` | Evento DENM simulado, validado, **não transmitido** |
| `GET` | `/api/scenarios` | Lista dos perfis disponíveis para avaliação |
| `POST` | `/api/evaluate` | Motor de avaliação (demo, pilot, e official após GTFS) |

Quando o servidor reinicia, as perturbações simuladas são repostas a zero. Isso permite repetir experiências com a mesma base sem afetar os horários publicados. O JSON base não é alterado por `/api/rail/delay`.

## Separação dos dados / garantias científicas

- **CP**: horário planeado da Linha de Cascais, consultado em 30/11/2026, vigor desde 8/11/2026, amostra de 20 passagens por Oeiras em manhã de dia útil. A tabela da CP **não fornece os números dos comboios** neste extrato. Os IDs `CP_BOARD_*` identificam linhas no nosso projeto, não números reais da CP.
- **Carris Metropolitana**: apenas poderá ser considerada real uma viagem identificada por `trip_id`, `route_id`, `stop_id`, `stop_sequence`, `departure_time`, `arrival_time` e `service_id` efetivamente obtidos de um GTFS descarregado. Sem GTFS: lista `buses: []`.
- **Atrasos, passageiros, ocupação e HOLD**: continuam simulados e controlados. A câmara e o OCR pertencem a outra equipa e não são alterados aqui.
- **DENM/CAM**: neste código são estruturas JSON de aplicação sobre TCP, não pacotes ASN.1 ETSI / ITS-G5 reais.
- **Dashboard original**: a animação fictícia 1608/1529 da Fase 9 **não** passa magicamente a usar os dados CP oficiais. É uma demonstração de rede preservada para regressões.
- **GTFS pode mudar**: atualizar o ficheiro e validar o calendário para a data da experiência; não assumir que um ZIP de dezembro descreve automaticamente todas as datas futuras.

## Testes

```powershell
py -3 -m unittest discover -s tests -q
py -3 check_hybrid_web.py
py -3 check_phase11_web.py
```

O `tests/test_hybrid_oeiras.py` usa um pequeno GTFS **fictício de testes**, criado apenas em memória, para verificar identificação de paragens, sentido, calendário, exceções e coerência das mensagens. Esse GTFS de testes não é exportado nem apresentado como horário real.

## Fontes oficiais

- CP, **Horário Linha de Cascais, em vigor desde 8 novembro 2026**: <https://cp.pt/info/documents/20117/595713/comboios-urbanos-lisboa-cascais.pdf/8190d7e2-0dc8-f0d4-adba-3f792632c113?download=true&t=1795086149982&version=5.0>
- Aviso IP sobre modernização e alteração de horários: <https://servicos.infraestruturasdeportugal.pt/pt-pt/alertas/ferrovia/linha-de-cascais-com-alteracoes-circulacao-ferroviaria-partir-de-8-de-novembro>
- Carris Metropolitana GTFS oficial: <https://api.carrismetropolitana.pt/gtfs>
- Documentação de dados abertos: <https://backoffice.carrismetropolitana.pt/opendata/>

## Limitação do ambiente utilizado nesta atualização

A versão atual foi criada sem conseguir obter o binário GTFS da Carris no ambiente de execução. Isto é uma **limitação de acesso ao download**, não uma confirmação de ausência do serviço oficial. Por esse motivo o ZIP entregue contém o importador e a base CP, mas **não contém nenhum horário de autocarro artificialmente etiquetado como oficial**. Executar o importador no computador com internet fecha esta parte.
