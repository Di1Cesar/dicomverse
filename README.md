# DICOM → PDF

Aplicação web em Python/Flask para visualizar séries DICOM e exportá-las em PDF.

## Estrutura

```
app/
  dicom_utils.py   # leitura dos .dcm, ordenação por InstanceNumber, conversão para imagem (LUT/janelamento)
  pdf_utils.py      # geração de PDF por série ou do estudo completo, com cache em disco
  web.py            # rotas Flask
templates/          # páginas (estudo -> séries -> galeria com visualizador)
static/style.css
assets/pacients/    # dados DICOM (series-XXXXX/image-YYYYY.dcm)
cache/pdfs/          # PDFs gerados, cacheados por série (recriar deletando o arquivo)
```

## Ambiente

Python 3.12 em `.venv/` (Python 3.14 também disponível no sistema, mas 3.12 tem melhor
compatibilidade com as libs científicas usadas aqui).

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Rodar

```powershell
.venv\Scripts\python.exe run.py
```

Acesse http://127.0.0.1:5000

- **/** — lista as séries do estudo (paciente, descrição, contagem de imagens) e permite
  baixar o PDF do estudo completo (todas as séries).
- **/series/<id>** — galeria de miniaturas da série; clique numa imagem para abrir o
  visualizador (setas do teclado ou clique navegam entre as imagens). Botão para baixar
  o PDF apenas dessa série.

Cada página do PDF traz a imagem convertida (com LUT de modalidade e janelamento
aplicados a partir dos metadados DICOM) mais um cabeçalho com paciente/série e um
rodapé com a numeração da imagem.
