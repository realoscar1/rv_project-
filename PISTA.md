# Ensaio MobiLink com duas paragens

[Ensaio com o novo painel de Oeiras a 3×](PAINEL_3X.md) — usar o comando de arranque deste guia para o modo acelerado.

## Primeiro ensaio no PC, sem motores

Usa Python 3.10 ou superior, fecha outras instâncias do MobiLink e abre o PowerShell na raiz do projeto.

```powershell
py -3 check_dr_lab.py
```

O teste usa duas OBUs, três RSUs locais, uma leitura de painel sintética e uma velocidade simulada de 1 m/s. Em cerca de 35 segundos deve aparecer **Shared departures, two stops, RSU handover and link loss PASS**. O intervalo de 3 segundos é exclusivo deste teste. Para exercitar o OCR com imagens geradas, instala os requisitos de câmara, Tesseract e uma fonte compatível e corre também `py -3 check_live_lab.py`.

## Geometria e horários

Os dois carros seguem a mesma reta de 5,40 m, um de cada vez no ensaio físico. Assumimos que a frente do carro parte da P4 em 0 m. O HOLD ferroviário atua na P4. A P5 é a segunda paragem, com tempo de permanência local configurável. Mede a P5 a partir da P4 e substitui 2.70 nos exemplos. Não há coordenada física confirmada para a P5.

A OBU 1 inicia a comunicação na RSU 1 e a OBU 2 na RSU 2. Depois da partida, a RSU 2 serve a P5. A mudança para a RSU 3 ocorre aos 4,20 m estimados, ponto médio entre 3,30 e 5,10 m. São associações TCP lógicas, sem medição de cobertura por rádio. O dashboard mostra os horários iniciais e, na coluna DR, a distância estimada, velocidade comandada, fase e previsão até ao corte da tração na P5.

## Rede distribuída e horários comuns

Segue [GUIA_REDE.md](GUIA_REDE.md) para copiar os módulos, estabelecer os túneis e arrancar RSUs e câmara. Usa o comando seguinte em vez do arranque da secção 2. O relógio do PC define as duas partidas. Prepara as janelas antes de iniciar a contagem.

```powershell
py -3 web_dashboard.py --port 8080 --external-obus --remote-rsus --live --first-departure-in 180 --interval 300
```

Abre [o dashboard](http://127.0.0.1:8080/lab/). A primeira partida está prevista para 180 s após o arranque e a segunda para mais 300 s depois. Cada processo executa uma só viagem. O intervalo de partida é planeado e pode mudar por efeito de um HOLD.

Substitui apenas os comandos de arranque das OBUs da secção 5 pelos seguintes, um em cada Pi Zero. Mantém as sessões SSH e confirma os IPs.

**OBU 1**

```bash
cd ~/mobilink-live
python3 physical_obu.py --live --obu OBU_1 --bind 10.1.22.3 --peer-host 10.1.22.4 --arrival-min 0 --shared-schedule --motor dry-run --route --p5-m 2.70 --p5-dwell 5 --dr-speed 0.30
```

**OBU 2**

```bash
cd ~/mobilink-live
python3 physical_obu.py --live --obu OBU_2 --bind 10.1.22.4 --peer-host 10.1.22.3 --arrival-min 0 --shared-schedule --motor dry-run --route --p5-m 2.70 --p5-dwell 5 --dr-speed 0.40
```

As velocidades são exemplos. Para testar uma partida pontual, mantém no painel uma única chegada com hora de há quatro minutos e atraso zero. Atualiza o painel entre viagens. A partida exige leitura confirmada nos últimos 45 s, ETA já atingida, recibo da RSU, evento recebido localmente e autorização compatível com o controlador. Sem HOLD associado, qualquer chegada válida pode satisfazer esta condição. Para testar atraso e cancelamento segue a secção 7 do guia de rede ajustando os horários. Se o sistema bloquear a partida, corrige a causa e inicia nova viagem. Não existe retoma automática após falha.

## Calibração local por Dead Reckoning

Só a câmara do painel é utilizada. Cada Pi Zero estima a posição a partir do tempo de tração medido por um relógio monotónico e da velocidade calibrada do seu carro. A posição inicial é zero. Coloca a frente na marca P4 antes de cada execução. A posição apresentada em `/lab/` é uma estimativa.

1. Mede três percursos no piso de ensaio, com bateria semelhante e o mesmo PWM. Usa a fita métrica e um cronómetro. Regista a distância percorrida desde o arranque até ao corte da tração em metros, a duração até ao corte em segundos e o avanço após o corte em metros. Usa distâncias semelhantes às dos troços reais. Repete a calibração se mudares o PWM ou o piso.
2. Em cada Pi Zero, na pasta `~/mobilink-live`, copia o [modelo](dr_profile.example.json) com `cp -n dr_profile.example.json dr_profile.json`. Edita o ficheiro com `nano dr_profile.json`. Define `obu` como `OBU_1` ou `OBU_2`, `duty` como o PWM inteiro de 1 a 30 e preenche as três linhas. Usa números com ponto decimal. Os campos `distance`, `seconds` e `coast` correspondem às três medições. Os valores nulos impedem o arranque.
3. No comando da OBU selecionada, substitui `--dr-speed 0.30` ou `--dr-speed 0.40` por `--dr-profile dr_profile.json --duty PWM_MEDIDO`, com o valor medido. Mantém `--motor dry-run` para verificar a estimativa e a pausa na P5 antes de ativar GPIO. Os valores de exemplo de velocidade só são aceites em simulação.
4. Deixa a outra OBU ligada e fora da trajetória. Usa `--motor off` nessa OBU e retira `--route`, `--p5-m`, `--p5-dwell` e `--dr-speed` ou `--dr-profile` com os respetivos valores. O percurso físico exige que a outra OBU comunique motor desligado.
5. Verifica cablagem, polaridade, direção e corte de alimentação independente. Faz o primeiro ensaio com rodas suspensas e supervisão. Apenas na OBU selecionada, muda `--motor dry-run` para `--motor hardware` e confirma localmente. Mantém a pista livre e reserva espaço depois do fim. Compara os pontos de paragem com a fita métrica.

## Como interpretar a posição

A OBU usa a mediana das três velocidades. Soma o maior avanço medido uma vez por corte e mantém a estimativa fixa durante a espera. Para antecipar o corte usa também uma segunda estimativa com a maior velocidade medida, mais uma margem de 8 cm e 0,30 s a essa velocidade. Por isso, o carro pode parar antes da marca. A referência não volta a zero na P5.

O sistema não deteta patinagem, bloqueios mecânicos, desvios laterais ou alterações da velocidade real. O erro pode acumular-se até ao fim. A mudança de RSU é lógica e não corrige a posição. Se faltar comunicação, a OBU interrompe o percurso e não retoma automaticamente. Um bloqueio total do Pi pode impedir o corte por software.
