# DICOM Viewer

Aplicação web em Python/Flask para enviar, visualizar e exportar séries DICOM:
galeria com visualizador estilo PACS (janelamento, medições calibradas, ROI com
estatística em HU), pilha de cortes e reconstrução 3D por isosuperfície
(Marching Cubes), e exportação em PDF — tudo sem depender de servidor DICOM
(PACS/DICOMweb) nenhum, só os arquivos `.dcm`.

Sem autenticação por enquanto — não exponha publicamente sem colocar algo na
frente (ver `MELHORIAS.md`).

## Funcionalidades

- **Upload** (`/upload`): arraste `.dcm` soltos ou um `.zip` com uma ou mais
  séries; a série é detectada pelo `SeriesInstanceUID` do próprio arquivo.
  Opção de anonimizar (`PatientName`/`PatientID`/`PatientBirthDate`) antes de
  gravar. Uploads expiram automaticamente após `UPLOAD_RETENTION_DAYS` dias
  (padrão 30) e podem ser excluídos manualmente a qualquer momento.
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
  Marching Cubes (presets de osso/tecido mole ou limiar HU customizado), com
  volume estimado em cm³ quando a malha resultante é fechada (watertight).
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
assets/pacients/     # dados de exemplo (series-XXXXX/image-YYYYY.dcm)
uploads/             # séries enviadas por usuários (gitignorado)
cache/               # renders/pdfs/meshes/volumes gerados, todos gitignorados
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

## Testes

```powershell
.venv\Scripts\python.exe -m pytest tests/
```

- `tests/test_*.py`: unitários (descoberta de série, conversão de imagem,
  ingestão de upload incluindo zip-slip e anonimização, cálculo de volume da
  malha 3D).
- `tests/e2e/`: fluxo real num Chromium headless via Playwright (a app sobe
  numa porta efêmera dentro do próprio teste) — cobre o visualizador
  Cornerstone (navegação por roda do mouse, presets de janelamento).

## Cache

`cache/renders`, `cache/pdfs`, `cache/meshes` e `cache/volumes` são
populados sob demanda e nunca expiram sozinhos — exceto o cache de uploads
enviados, que é limpo junto quando o upload expira ou é excluído. Para
forçar regeneração de algo específico, apague o arquivo correspondente.
