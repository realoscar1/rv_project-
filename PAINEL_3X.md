# Oeiras — ensaio com painel a 3×

O PC serve o painel da pasta `painel/` e dá a hora às OBUs e ao ecrã. Os dados dos comboios continuam a chegar **apenas pela câmara e pelo OCR**. Não é preciso criar um horário de comboios nem alterar a calibração dos carros.

## Atualizar

Para uma instalação de raiz segue a [distribuição e os túneis](GUIA_REDE.md). Se já tens a versão anterior com dead reckoning, para os processos, mantém a tração desligada e atualiza o PC na raiz do repositório:

```powershell
git switch feature/physical-integration
git pull --ff-only
```

Copia apenas os três módulos atualizados para os Pi Zero através do Pi das RSUs. Exemplo para o Pi 4 em 192.168.0.1 e pasta MobiLink; ajusta os caminhos à pasta **onde corres** o programa em cada Pi.

```powershell
scp physical_obu.py obu_app.py departure_motor.py pi@192.168.0.1:~/MobiLink/
ssh pi@192.168.0.1
```

No Pi 4:

```bash
cd ~/MobiLink
scp physical_obu.py obu_app.py departure_motor.py pi@10.1.22.3:~/mobilink-live/
scp physical_obu.py obu_app.py departure_motor.py pi@10.1.22.4:~/mobilink-live/
```

Preserva o dr_profile.json de cada carro. Não há ficheiros novos a copiar para a câmara. Sincroniza a hora real do PC e do Pi da câmara e usa o mesmo fuso no ecrã (Europe/Lisbon).

## Arrancar

Prepara os terminais e túneis antes de iniciar o Controller. No PC, em vez dos comandos de arranque do dashboard dos outros guias, corre **uma só instância**:

```powershell
py -3 web_dashboard.py --port 8080 --external-obus --remote-rsus --live --panel-speed 3 --first-departure-in 300 --interval 300
```

1. Abre [o painel](http://127.0.0.1:8080/painel/) no PC. Confirma **MOBILINK ×3**, Oeiras e Chegadas. Usa um único separador para o ecrã filmado: recarregar conserva os comboios nessa sessão, mas outro separador pode gerar uma lista diferente. Não uses server.py nem abras o HTML localmente.
2. Inicia as três RSUs, as duas [OBUs com horário comum](PISTA.md) em `--motor dry-run --shared-schedule` e a [câmara em modo live](GUIA_REDE.md). Mantém a potência calibrada de 30% nos perfis usados na pista. Confirma no [dashboard](http://127.0.0.1:8080/lab/) os dois registos, V2V, as horas lidas e as confirmações das RSUs.
3. Um minuto do painel demora 20 segundos reais. A primeira partida está prevista 100 segundos após o arranque do Controller, não após abrir a página. A segunda está prevista aos 200 segundos. Um HOLD pode adiar a partida. Para teres 3 minutos reais de preparação, usa `--first-departure-in 540`. Se reiniciares o Controller, reinicia também as OBUs e a leitura OCR.
4. As chegadas não suprimidas ficam visíveis mais quatro minutos do painel (80 segundos reais) para permitir novas leituras durante a transferência. A lista é aleatória: não há garantia de uma chegada válida em cada partida. Se aparecer BLOCKED_OCR, verifica a leitura, a hora de chegada e as confirmações. Não ignores o bloqueio.

Sem `--panel-speed 3`, o modo live continua a 1×. A pausa na P5, a estimativa de distância, os tempos de comunicação e a idade das imagens mantêm segundos reais. Testa sem tração antes de seguir as precauções da [pista](PISTA.md), com apenas um carro físico de cada vez.

## Verificação local sem equipamento

Com os serviços anteriores parados, corre os testes um de cada vez. O segundo requer Tesseract, uma fonte compatível e as dependências da câmara.

```powershell
py -3 check_dr_lab.py --panel-speed 3
py -3 check_live_lab.py --panel-speed 3
```
