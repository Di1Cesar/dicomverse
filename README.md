# DICOM Viewer

Aplicação web em Python/Flask para enviar, visualizar e exportar séries DICOM:
galeria com visualizador estilo PACS (janelamento, medições calibradas, ROI com
estatística em HU), pilha de cortes e reconstrução 3D por isosuperfície
(Marching Cubes), e exportação em PDF — tudo sem depender de servidor DICOM
(PACS/DICOMweb) nenhum, só os arquivos `.dcm`.

Multi-clínica com login: cada clínica só vê os próprios envios (mais um
estudo de exemplo global, visível a todas). Dado de máquina real via rede
DICOM (C-STORE) ainda não existe — ver `MELHORIAS.md`.

## Funcionalidades

- **Login por clínica**: tudo fica atrás de autenticação (sessão assinada do
  Flask). Sem autocadastro — clínicas são provisionadas por linha de comando
  (ver "Criar uma clínica" abaixo). Cada clínica só enxerga os próprios
  envios; o estudo de exemplo (`assets/pacients`) é visível a todas.
- **Upload** (`/upload`): arraste `.dcm` soltos, um volume `.mha`
  (MetaImage — convertido para série DICOM sintética na hora, ver
  [app/mha_utils.py](app/mha_utils.py); só arquivo único por enquanto, sem
  par `.mhd`+`.raw`) ou um `.zip` com qualquer mistura dos dois. Série DICOM
  é detectada pelo `SeriesInstanceUID` do próprio arquivo. Opção de
  anonimizar (`PatientName`/`PatientID`/`PatientBirthDate`) antes de gravar.
  Uploads expiram automaticamente após `UPLOAD_RETENTION_DAYS` dias (padrão
  30) e podem ser excluídos manualmente a qualquer momento.
- **Galeria da série** (`/series/<id>`): grade de miniaturas virtualizada
  (série de milhares de cortes não pesa o DOM) e visualizador em tela cheia
  via Cornerstone3D:
  - Janela/Nível por arraste, mais presets de um clique (Pulmão/Osso/
    Mediastino/Cérebro);
  - roda do mouse navega os cortes; botão direito faz zoom, botão do meio faz pan;
  - ferramentas de medição calibradas pelo `PixelSpacing` real do exame:
    régua, ângulo de Cobb, ROI elíptica/livre (com área, HU médio e desvio
    padrão calculados automaticamente) e sonda de HU pontual;
  - fallback para um visualizador estático (PNG) se o WebGL não estiver disponível.
- **Pilha de cortes em 3D** (`/series/<id>/3d`): visualização volumétrica via
  Three.js a partir de um atlas de miniaturas.
- **Reconstrução 3D** (`/series/<id>/reconstruction`): isosuperfície por
  Marching Cubes em resolução nativa (sem subamostragem do volume nem passo
  maior no algoritmo — ver [app/mesh_utils.py](app/mesh_utils.py)), presets
  de osso/tecido mole ou limiar HU customizado, com volume estimado em cm³
  quando a malha resultante é fechada (watertight). Geração roda em
  background com polling, igual ao PDF — séries grandes podem levar até
  cerca de um minuto na primeira vez (fica em cache depois).
- **PDF**: por série ou do estudo de exemplo completo; geração roda em
  background (não trava a requisição) com progresso mostrado no botão.

## Estrutura

```
app/
  web.py            # rotas Flask
  dicom_utils.py    # leitura dos .dcm, descoberta de série, conversão p/ imagem (LUT/janelamento)
  upload_utils.py   # ingestão de upload, anonimização, expiração/exclusão
  pdf_utils.py       # geração de PDF (série/estudo), cache em disco, build em background
  mesh_utils.py      # cache da malha 3D (.glb) + estatísticas (volume), build em background
  volume_utils.py    # atlas de miniaturas p/ a pilha de cortes 3D
  jobs.py             # fila simples em memória p/ builds pesados (PDF, malha)
pipeline/
  dicom_to_mesh.py   # série DICOM -> volume HU -> Marching Cubes -> malha .glb (também usável via CLI)
templates/           # páginas Jinja (upload, estudo -> série -> galeria/3D/reconstrução)
static/
  style.css
  vendor/            # Cornerstone3D e Three.js empacotados localmente (sem CDN em runtime)
assets/pacients/     # dados de exemplo (series-XXXXX/image-YYYYY.dcm), visíveis a todas as clínicas
uploads/<clinic_id>/ # séries enviadas, isoladas por clínica (gitignorado)
cache/               # renders/pdfs/meshes/volumes gerados, todos gitignorados
clinics.db           # sqlite: clínicas + usuários (login) — gitignorado
tests/               # pytest (unitários) + tests/e2e (Playwright)
```

## Ambiente

Python 3.12 em `.venv/`.

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Para desenvolver (inclui `pytest` e `playwright`):

```powershell
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m playwright install chromium
```

## Rodar

```powershell
.venv\Scripts\python.exe run.py
```

Sobe via `waitress` (servidor WSGI de produção) em http://127.0.0.1:5000 por
padrão. Para o servidor de desenvolvimento do Flask (reloader/debugger):

```powershell
.venv\Scripts\python.exe run.py --dev
```

Outras opções: `--host`, `--port`. Variável de ambiente `UPLOAD_RETENTION_DAYS`
controla a expiração automática de uploads (padrão `30`).

Testando login local em HTTP puro (sem HTTPS) com `--dev`: rode também com
`DICOM_VIEWER_HTTP_DEV=1`, senão o navegador recusa o cookie de sessão (que
por padrão só viaja em HTTPS — o app é pensado pra ficar atrás de um túnel
HTTPS, ex. ngrok, em uso normal).

### Criar uma clínica

Sem isso não tem como entrar — não existe autocadastro de propósito (ver
`MELHORIAS.md`). Cria a clínica e o primeiro usuário dela:

```powershell
.venv\Scripts\python.exe -m flask --app run create-clinic <id> "<nome>" <email>
```

Pede a senha interativamente (com confirmação). `<id>` é um slug (ex.:
`clinica-sao-lucas`) — também vira o nome da pasta em `uploads/`.

### Detecção de fratura (opcional)

Botão "Detectar fratura (IA)" na barra de ferramentas do visualizador roda o
corte atual contra um workflow externo do
[Roboflow](https://roboflow.com/) (`inference-sdk`). Serviço de terceiros —
exige conta e credenciais próprias, então fica desativado por padrão (a
rota devolve 503 com uma mensagem explicando o que falta). Para habilitar:

```powershell
$env:ROBOFLOW_API_KEY = "sua-api-key"
$env:ROBOFLOW_WORKSPACE = "seu-workspace"
$env:ROBOFLOW_WORKFLOW_ID = "seu-workflow-id"
.venv\Scripts\python.exe run.py --dev
```

Nunca commitar a API key — só via variável de ambiente. O resultado
exibido é best-effort: o parser (`app.fracture_detection.extract_predictions`)
procura por entradas `class`/`confidence` em qualquer lugar da resposta, já
que a saída de um workflow do Roboflow depende de como ele foi montado na
conta; o JSON bruto sempre fica disponível no painel para os casos em que
esse formato não bate.

## Testes

```powershell
.venv\Scripts\python.exe -m pytest tests/
```

- `tests/test_*.py`: unitários (descoberta de série, conversão de imagem,
  ingestão de upload incluindo zip-slip e anonimização, cálculo de volume da
  malha 3D, conversão `.mha` → DICOM sintético para cada `ElementType`) e o
  isolamento entre clínicas — login exigido, clínica não alcança série de
  outra nem por ID direto, dado de exemplo compartilhado.
- `tests/e2e/`: fluxo real num Chromium headless via Playwright (a app sobe
  numa porta efêmera dentro do próprio teste) — cobre o visualizador
  Cornerstone (navegação por roda do mouse, presets de janelamento).

## Cache

`cache/renders`, `cache/pdfs`, `cache/meshes` e `cache/volumes` são
populados sob demanda e nunca expiram sozinhos — exceto o cache de uploads
enviados, que é limpo junto quando o upload expira ou é excluído. Para
forçar regeneração de algo específico, apague o arquivo correspondente.
