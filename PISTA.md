# Ensaio MobiLink com duas paragens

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

## Calibração e verificação antes do GPIO

1. Desliga a tração e o controlo manual. Em [Pista](http://127.0.0.1:8080/pista/) usa uma segunda webcam fixa sobre toda a reta. Coloca um marcador vermelho na frente do carro 1 e verde na do carro 2. Marca pela ordem 0, 1,50, 3,30, 5,10 e 5,40 m, à altura dos marcadores. Confirma as posições com fita métrica e deslocação manual. Tapa um marcador e verifica que a leitura fica inválida.
2. Mede três vezes por carro a distância percorrida, duração e avanço depois do corte no mesmo piso, bateria e PWM. Guarda o perfil na página da pista. Os perfis locais em `data/track_profiles.json` ficam fora do Git. O corte é antecipado pelo maior avanço medido, mais 0,65 s à velocidade máxima medida e 8 cm. Não garante a posição exata de imobilização.
3. Na outra OBU retira `--route`, `--p5-m`, `--p5-dwell` e `--dr-speed` com os respetivos valores e usa `--motor off`. Mantém essa OBU ligada e fora da pista. Seleciona o carro em teste na página, publica posições e mantém a janela visível. No selecionado substitui `--dr-speed VALOR` por `--duty PWM_MEDIDO`, mantendo `--motor dry-run`. Move o carro à mão à velocidade calibrada e verifica o corte, a espera, a retoma e as falhas.
4. Apenas após verificar cablagem, polaridade, direção, corte físico acessível, espaço de imobilização e supervisão, o modo `--motor hardware` permite armar localmente o carro selecionado. Requer RPi.GPIO, confirmação interativa, PWM de 1 a 30%, perfil correspondente e webcam. Testa primeiro com as rodas suspensas. Nunca armes os dois carros em simultâneo. A direção não é corrigida automaticamente.

A estimativa DR integra a velocidade calibrada durante a tração. Não mede patinagem ou movimento por inércia. A câmara verifica o percurso e corrige a referência na saída da P5. A perda de imagem, de comunicação ou desvios excessivos interrompem o ensaio. Um bloqueio total do Pi pode impedir o corte por software. Mantém sempre um corte físico independente.
