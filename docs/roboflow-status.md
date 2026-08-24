# Status atual — integração Roboflow (dicomverse)

## O projeto

`dicomverse` é uma aplicação web (Flask/Python) para clínicas enviarem,
visualizarem e exportarem exames DICOM: galeria com visualizador estilo
PACS (janelamento, medições calibradas por `PixelSpacing`, ROI com
estatística em HU), pilha de cortes e reconstrução 3D por isosuperfície
(Marching Cubes), exportação em PDF. Multi-clínica com login — cada
clínica só enxerga os próprios envios.

Repositório: https://github.com/Di1Cesar/dicomverse

## O que já está construído para o Roboflow

- **Módulo** `app/fracture_detection.py`: usa o `inference_sdk.InferenceHTTPClient`
  (mesmo pacote/versão do snippet oficial, `run_workflow()`), configurado
  para chamar o workflow de fratura com as classes:
  `Avulsion fracture, Comminuted fracture, Compression-Crush fracture,
  Fracture Dislocation, Greenstick fracture`.
- **Configuração só via variável de ambiente** (`ROBOFLOW_API_KEY`,
  `ROBOFLOW_WORKSPACE`, `ROBOFLOW_WORKFLOW_ID`, mais `ROBOFLOW_API_URL`
  opcional) — nada hardcoded no código. Sem essas variáveis definidas, o
  recurso fica desligado e a rota devolve 503 com mensagem clara, sem
  quebrar o resto do app.
- **Rota** `GET /series/<id>/fracture/<índice>`: pega o corte atual da
  série (PNG já renderizado no servidor — pixel DICOM com LUT de
  modalidade e janelamento aplicados, o mesmo pipeline usado no
  visualizador), envia pro workflow e devolve o resultado.
- **UI**: botão "Detectar fratura (IA)" na barra de ferramentas do
  visualizador (junto com janelamento, régua, ROI etc.). Ao clicar,
  mostra um painel com:
  - lista best-effort de classe + confiança (o parser varre a resposta
    procurando qualquer entrada no formato `class`/`confidence` — ainda
    não testamos contra o schema real de saída do workflow configurado
    na conta, porque não temos credencial de verdade rodando);
  - o JSON bruto da resposta, sempre disponível.

## O que **ainda não** existe

- **Nunca rodou contra a API de verdade.** Sem `ROBOFLOW_API_KEY`/
  `WORKSPACE`/`WORKFLOW_ID` reais, só testamos o caminho "não configurado"
  (503) e a integração ponta-a-ponta do lado do nosso app.
- **Sem overlay de caixa delimitadora sobre a imagem** — só lista de texto
  + JSON. Desenhar as boxes no visualizador (Cornerstone3D) é o próximo
  passo natural depois de validar o schema de resposta real.
- **Sem cache** do resultado de detecção (diferente de PDF/malha 3D, que
  já ficam em `cache/`) — cada clique é uma chamada nova à API.
- **Só imagem 2D (um corte por vez)**, não a série completa nem volume 3D.

## Dados disponíveis para teste

Uma clínica de teste no app já tem um lote de 10 volumes `.mha` de TC
carregados (convertidos automaticamente para série DICOM sintética pelo
pipeline de upload) — nomes de arquivo no padrão `<hash>_CT (MHA)`,
consistente com um dataset público de fratura de costela (formato
parecido com RibFrac). Já anonimizados (`PatientName`/`PatientID`/
`PatientBirthDate` zerados no upload).

## Restrição que o Roboflow apontou

Workspace atual só permite Model público no Roboflow Universe (licença
CC BY 4.0) — nada de exame hospitalar de verdade, DICOM com metadado
identificável, ou dado protegido. Pra continuar aqui, só dado público ou
totalmente anonimizado; dado clínico privado de verdade precisa de
workspace com privacidade adequada + validação LGPD à parte.

## Pergunta em aberto (do lado do Roboflow)

Qual modalidade usar no primeiro piloto — 2D por modalidade, achado/
protocolo bem definido, saída estruturada pra plataforma clínica, depois
evoluindo pra série completa + reconstrução/visualização 3D.

**Nota técnica relevante pra essa decisão:** o que a nossa integração
manda hoje é um corte axial de TC renderizado em PNG (não uma radiografia
projetada) — a maioria dos modelos públicos de "detecção de fratura" no
Roboflow Universe é treinada em raio-X (projeção 2D), não em corte de TC.
Vale confirmar se o workflow já configurado foi treinado em corte de TC
ou em raio-X antes de escolher a modalidade do piloto, porque isso muda
que tipo de imagem devemos estar mandando.
