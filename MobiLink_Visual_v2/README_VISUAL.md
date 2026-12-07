**Visual V2:** Esta versão abre numa porta livre escolhida automaticamente, para não mostrar por engano o dashboard anterior. Utiliza a pasta nova `MobiLink_Visual_v2`; não lances o BAT do ZIP antigo.

# MobiLink — Simulador visual interativo

Esta versão mantém os módulos Python da Fase 9 e substitui o dashboard técnico por uma demonstração com comboio, estudantes, autocarros e RSUs animados. Os textos são em português de Portugal.

## Começar mais facilmente (Windows)

**Com Python (simulação ligada ao projeto):**

1. Extrair o ficheiro ZIP.
2. Fazer duplo clique em `INICIAR_SIMULADOR.bat` ou, na pasta do projeto, executar `py -3 web_dashboard.py --port 0 --open-browser`.
3. O navegador abre automaticamente o endereço com uma porta livre (evita abrir o servidor antigo na porta 8000).
4. Escolher `Espera aprovada` e carregar em **Reproduzir simulação**.
5. Experimentar `Pedido recusado`, `Sem resposta`, `Falha de comunicação` e `Atraso aumenta`.

**Sem Python (pré-visualização didática):** abrir diretamente `index.html` no navegador. Nesta modalidade, a aplicação executa uma animação JavaScript **independente** do motor Python; não é uma validação do protocolo ou dos processos TCP.

## Interface

- Cinco cenários predefinidos;
- `Reproduzir simulação`, `Próximo passo` e `Recomeçar`;
- Clique no comboio, controlador, RSUs e autocarros para saber o que fazem;
- Estudantes ilustrados a efetuar a transferência no fim da espera autorizada;
- Comparação dos horários hipotéticos com e sem MobiLink;
- Eventos técnicos em painel recolhível.

## O que está ligado ao código Python

O servidor `web_dashboard.py` utiliza o `ControllerRouter`, três `RSUNode` e três `OBUNode` da Fase 9 por sockets TCP locais. A interface chama os endpoints `/api/action` e `/api/reset` para avançar os mesmos passos. Para manter a cronologia do cenário, a demonstração principal deixa o HOLD aprovado expirar às **08:17**, em vez de enviar um RELEASE às 08:16 (a hora de chegada dos passageiros à paragem é 08:17). O teste técnico de RELEASE antecipado continua disponível no backend e nos testes de fases anteriores.

## Validação

```powershell
py -3 verify_dashboard.py
py -3 -m unittest discover -s tests -v
```

## Limitações

- Os horários CP/Carris, o número de passageiros, os tempos de transferência e o estado operacional são **simulados**.
- As mensagens `DENM` e `CAM` são **JSON didático**, não pacotes ETSI/ITS-G5 reais.
- A animação dos passageiros representa a transferência prevista; não existe contagem real nem reconhecimento de pessoas.
- O servidor está restrito a `127.0.0.1` e não deve ser exposto à Internet.
- Para sessões muito longas com muitos reinícios, reiniciar o processo Python: cada reset cria uma nova sessão com servidores TCP locais de demonstração.
