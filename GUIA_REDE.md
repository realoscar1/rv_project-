# MobiLink — ensaio em rede real, horários dinâmicos

[Ensaio com o novo painel de Oeiras a 3×](PAINEL_3X.md) — usar o comando de arranque deste guia para o modo acelerado.

Para o percurso com duas paragens, consulta também [PISTA.md](PISTA.md).
Neste modo, o painel é a única fonte dos horários dos comboios. Não há
comboios ou datas pré-carregadas no Controller. O ficheiro
config/infrastructure_oeiras.json descreve apenas os nós, portas, paragens,
rotas, identidade/atributos de laboratório das OBUs e política de transferência.

## 0. Topologia e preparação

- PC Windows: Controller + dashboard HTTP na porta 8080.
- Pi 4 das RSUs: três RSUs Python (8771, 8772, 8773), ligada ao PC por Ethernet.
- Pi 4 da câmara: leitura OCR, ligado ao PC por Wi-Fi.
- Pi Zero 1: 10.1.22.3 (OBU_1, 8781). Pi Zero 2: 10.1.22.4 (OBU_2, 8782).
- Os carros comunicam diretamente entre si por Wi-Fi. O tráfego V2I usa os
  túneis SSH entre o Pi das RSUs e cada carro. Não precisa de Internet.
- Confirma que o PC alcança os Pi 4, que o Pi 4 das RSUs alcança ambos os carros
  e que ambos os carros se alcançam por IP. Confirma hora e fuso horário do PC,
  do ecrã e da câmara (Europe/Lisbon). O PC fornece a hora às OBUs.
- Antes de começar, termina com Ctrl+C os processos anteriores do MobiLink
  (dashboard, RSUs, OBUs e câmara) e fecha os antigos túneis. Mantém a tração
  desligada durante o ensaio de rede. Preserva os logs antigos.

## 1. Distribuir o código novo

Substitui HOST_RSU e HOST_CAM pelos IPs de gestão dos dois Pi 4.
Abre o PowerShell na pasta onde está web_dashboard.py.
Usa Python 3.10+.

No PC, copia os módulos de rede para o Pi 4 das RSUs:

```powershell
ssh pi@HOST_RSU "mkdir -p ~/mobilink-live/config"
scp rsu_app.py controller.py protocol.py state_store.py sim_clock.py mobilink.py physical_obu.py obu_app.py pi@HOST_RSU:~/mobilink-live/
scp -r hardware dr_profile.example.json dr_route.py departure_motor.py track_config.py pi@HOST_RSU:~/mobilink-live/
scp config/infrastructure_oeiras.json pi@HOST_RSU:~/mobilink-live/config/
```

Entra NO Pi 4 das RSUs com `ssh pi@HOST_RSU` e copia para os carros:

```bash
cd ~/mobilink-live
ssh pi@10.1.22.3 'mkdir -p ~/mobilink-live/config'
scp physical_obu.py obu_app.py controller.py protocol.py state_store.py sim_clock.py mobilink.py pi@10.1.22.3:~/mobilink-live/
scp -r hardware dr_profile.example.json dr_route.py departure_motor.py track_config.py pi@10.1.22.3:~/mobilink-live/
scp config/infrastructure_oeiras.json pi@10.1.22.3:~/mobilink-live/config/
ssh pi@10.1.22.4 'mkdir -p ~/mobilink-live/config'
scp physical_obu.py obu_app.py controller.py protocol.py state_store.py sim_clock.py mobilink.py pi@10.1.22.4:~/mobilink-live/
scp -r hardware dr_profile.example.json dr_route.py departure_motor.py track_config.py pi@10.1.22.4:~/mobilink-live/
scp config/infrastructure_oeiras.json pi@10.1.22.4:~/mobilink-live/config/
```

No PC, numa janela PowerShell, copia o código da câmara:

```powershell
ssh pi@HOST_CAM "mkdir -p ~/mobilink-camera-live"
scp camera_focus.py painel_cam.py alinhar_camera.py photo_to_mobilink.py camera_bridge.py pi@HOST_CAM:~/mobilink-camera-live/
```

Se já tens cantos.json calibrado no Pi da câmara, copia-o da pasta antiga
para a nova no próprio Pi. Não precisas reinstalar as dependências existentes.
Caso faltem (Raspberry Pi OS):

```bash
sudo apt install python3-picamera2 python3-pil python3-numpy tesseract-ocr tesseract-ocr-por
```

## 2. PC — Controller e dashboard (deixa ativo)

```powershell
py -3 web_dashboard.py --port 8080 --external-obus --remote-rsus --live --panel-speed 3
```

Abre http://127.0.0.1:8080/lab/ no PC. O dashboard começa vazio, nenhum
comboio é inventado pelo software. A porta TCP do Controller é 8765.

## 3. PC — túnel para o Pi 4 das RSUs (deixa ativo)

Noutra janela PowerShell:

```powershell
ssh -N -o ExitOnForwardFailure=yes -L 8771:127.0.0.1:8771 -L 8772:127.0.0.1:8772 -L 8773:127.0.0.1:8773 -R 8765:127.0.0.1:8765 -R 8080:127.0.0.1:8080 pi@HOST_RSU
```

Sem saída depois da autenticação é normal. Os -L transportam os eventos do
Controller para as RSUs; -R 8765 transporta os estados e as respostas ao PC;
-R 8080 transporta as consultas de hora.

## 4. Pi 4 das RSUs — arrancar as três aplicações

Abre três janelas SSH no PC com `ssh pi@HOST_RSU`.
Dentro de cada uma, `cd ~/mobilink-live`, e arranca uma RSU:

```bash
python3 rsu_app.py --scenario config/infrastructure_oeiras.json --rsu RSU_1 --confirm-transfers
```
```bash
python3 rsu_app.py --scenario config/infrastructure_oeiras.json --rsu RSU_2 --confirm-transfers
```
```bash
python3 rsu_app.py --scenario config/infrastructure_oeiras.json --rsu RSU_3 --confirm-transfers
```

Em modo live, a RSU 1 cobre P4, a RSU 2 cobre P4 e P5 e a RSU 3 também cobre P5.

## 5. Pi 4 das RSUs → Pi Zero (dois carros)

Abre mais duas janelas com `ssh pi@HOST_RSU`. Corre o primeiro comando
em cada janela **dentro do Pi 4 das RSUs**. Os comandos depois de autenticar
correm dentro dos Pi Zero. Arranca os carros aproximadamente ao mesmo tempo.

Carro 1:

```bash
ssh -o ExitOnForwardFailure=yes -L 8781:10.1.22.3:8781 -R 8771:127.0.0.1:8771 -R 8772:127.0.0.1:8772 -R 8773:127.0.0.1:8773 -R 8080:127.0.0.1:8080 pi@10.1.22.3
cd ~/mobilink-live
curl -fsS http://127.0.0.1:8080/api/obu/clock
python3 physical_obu.py --live --obu OBU_1 --bind 10.1.22.3 --peer-host 10.1.22.4 --arrival-min 0 --shared-schedule --motor off --occupancy 10
```

Carro 2:

```bash
ssh -o ExitOnForwardFailure=yes -L 8782:10.1.22.4:8782 -R 8771:127.0.0.1:8771 -R 8772:127.0.0.1:8772 -R 8773:127.0.0.1:8773 -R 8080:127.0.0.1:8080 pi@10.1.22.4
cd ~/mobilink-live
curl -fsS http://127.0.0.1:8080/api/obu/clock
python3 physical_obu.py --live --obu OBU_2 --bind 10.1.22.4 --peer-host 10.1.22.3 --arrival-min 0 --shared-schedule --motor off --occupancy 12
```

O curl devolve o relógio do Controller a 3×. As duas partidas programadas estão separadas por 5 minutos simulados. O modo off testa a rede sem tração.
O primeiro carro pode indicar Connection refused até arrancar o segundo.
O dashboard deve mostrar "OBUs ligadas · V2V confirmado".
Cada execução representa uma viagem. Para uma nova viagem real, reinicia
a OBU quando o carro estiver reposicionado; não há retorno físico automático.

## 6. Pi 4 da câmara — OCR sem mapeamento de comboios

No PC, abre outra janela:

```powershell
ssh -o ExitOnForwardFailure=yes -L 8001:127.0.0.1:8000 -R 8080:127.0.0.1:8080 pi@HOST_CAM
```

Já no Pi da câmara:

```bash
cd ~/mobilink-camera-live
curl -fsS http://127.0.0.1:8080/api/obu/clock
python3 painel_cam.py --live --send --interval 5 --station-id OEIRAS --dashboard-url http://127.0.0.1:8080
```

Não precisas de --train-id, --trip-train nem --replay-observed-at.
Abre http://127.0.0.1:8001 no PC para ver a imagem, linhas e votos.
Se necessário, ajusta os quatro cantos. Se já tens cantos.json guardado,
podes acrescentar --manual-corners. Só pode haver um processo a usar a câmara.
Não uses --truth durante a demonstração: a informação deve vir do OCR.

## 7. Testar do princípio ao fim com a câmara

Escolhe um dos [três cenários](PAINEL_3X.md) em http://127.0.0.1:8080/painel/ antes de iniciar o OCR. Não alteres as horas. Para cada experiência reinicia o Controller, as duas OBUs e o OCR.

## 8. Integração e limites

A câmara publica observações confirmadas (2 de 3 fotos); o Controller valida
o horário e cria a identidade a partir de estação, dia, origem, serviço e hora
original. Repetições com o mesmo estado renovam o timestamp a cada ~20 s.
A idade das fotografias é medida em tempo real e dados antigos deixam de ser utilizados para novas decisões.
Cada RSU guarda o evento e encaminha a previsão para as OBUs registadas
na respetiva cobertura; cada OBU verifica localmente a viabilidade.
O Controller coordena a seleção e só considera o HOLD autorizado após resposta.
A aprovação é, por defeito, automática para o laboratório; --decision reject
ou --decision silent permitem testar recusas/perdas. Nenhuma aprovação representa
autorização real de um operador ferroviário.

Não uses --status-file com --shared-schedule. As coordenadas CAM são ilustrativas. Os comandos deste guia deixam os motores desligados. Para o percurso usa [PISTA.md](PISTA.md).
O sistema usa TCP/JSON numa rede privada com SSH, não ETSI ITS-G5/ASN.1.

Para diagnosticar: /api/rail/network mostra os recibos RSUs e respostas HOLD.
A confirmação TRANSFER_STORED prova a chegada à RSU, não à OBU; verifica
TRANSFER_EVENT nos terminais dos carros. Se algum túnel perder ligação, mantém os motores
desligados e repõe o túnel; confirma /api/obu/clock e os relatórios das OBUs.
As observações com estado desconhecido são ignoradas; desaparecimento do
painel não significa supressão. Uma supressão explicitamente reconhecida
é transmitida como cancelamento, não como ETA utilizável.

## 9. Verificação local (opcional; não correr em paralelo com o ensaio)

```bash
python -m unittest discover -s tests -q
python check_live_lab.py
```

O segundo teste precisa de Tesseract, Pillow e fonte DejaVu Sans/Arial Bold.
Gera imagens com horários atuais, executa OCR e cria seis processos TCP em
loopback (dashboard/Controller, 3 RSUs, 2 OBUs). Testa dois serviços diferentes,
um atraso, HOLD e cancelamento. Não substitui o ensaio de câmara, Wi-Fi ou
motores no laboratório.
