# Calibração — MobiLink

1. Confirma a estrada de 5,40 m e as marcas no centro dos blocos 3, 6 e 9.
2. Abre medir_velocidade.html no navegador ou /calibration/ no dashboard.
3. Seleciona BUS_01, regista START, RSU1, RSU2, RSU3 e END, sempre usando a frente do carro.
4. Repete pelo menos três vezes por carro. Usa vídeo ou um segundo observador, especialmente nos 30 cm finais.
5. Exporta o CSV e coloca-o em data/lab_measurements.csv. Abre /tracking/ para obter a posição e os ETA por segmentos.
6. Alternativamente, executa python calibration/calcular_eta.py --csv data/lab_measurements.csv --car BUS_01 --position 0 a partir da raiz.

Sem CSV, a localização usa velocidades de exemplo. As coordenadas não são GPS e não inferem cobertura rádio. A localização do ponto de paragem e a ligação ao controlo físico do carro permanecem por confirmar.
