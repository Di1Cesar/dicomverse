# Melhorias propostas

Levantamento do que dá para evoluir no projeto, organizado por prioridade. Cada
item tem o problema, o porquê importa e uma sugestão de solução.

## 1. Segurança e privacidade (prioridade alta)

Dados DICOM são dados de paciente. Isso muda o que é aceitável deixar em aberto.

- **Sem autenticação nenhuma.** Qualquer pessoa com o link do ngrok acessa,
  visualiza e faz upload de exames — inclusive gente enviando exames de
  terceiros. Adicionar login básico (usuário/senha via Flask-Login, ou HTTP
  Basic Auth na frente do ngrok) antes de expor publicamente de novo.
- **Uploads nunca expiram.** `uploads/` só cresce; arquivos enviados por
  qualquer visitante ficam no disco indefinidamente. Adicionar expiração
  (ex.: apagar séries com mais de N dias) ou um botão explícito de "excluir
  meu envio".
- **Sem opção de anonimizar.** Nome/ID do paciente do DICOM enviado aparecem
  como estão. Um passo opcional de anonimização (zerar `PatientName`,
  `PatientID`, `PatientBirthDate` etc. via `pydicom`) antes de gravar o
  upload evitaria reter PHI desnecessariamente.
- **Sem CSRF token no formulário de upload** ([templates/upload.html](templates/upload.html)).
  Baixo risco hoje (sem sessão/autenticação), mas vira relevante assim que
  houver login.

## 2. O que corrigir no visualizador Cornerstone

- **A dica de uso mente um pouco.** O texto `roda do mouse = navega cortes`
  em [templates/series.html:42](templates/series.html#L42) promete algo que
  não confirmei funcionar (`StackScrollTool` não mudou de corte em testes
  automatizados — ver conversa anterior). Ou investigar a fundo por que o
  `StackScrollTool` não responde, ou trocar o texto da dica por algo que não
  prometa uma função que pode estar quebrada.
- **Migrar as outras duas visualizações 3D para Cornerstone3D.** Hoje só o
  visualizador de imagem única usa Cornerstone; "Pilha de cortes em 3D"
  ([app/volume_utils.py](app/volume_utils.py), [templates/volume.html](templates/volume.html))
  e "Reconstrução 3D" ([app/mesh_utils.py](app/mesh_utils.py), [templates/mesh.html](templates/mesh.html))
  continuam em Three.js puro. O Cornerstone3D tem `Volume Viewport` e MPR
  nativos que poderiam substituir a pilha de cortes caseira — vale avaliar
  se compensa o retrabalho ou se o Three.js atual já resolve bem.

## 3. Performance e escala (o que ainda não cobrimos)

Já resolvemos o gargalo principal (recaracterização de série a cada
requisição + PNGs recriados do zero). O que falta:

- **Geração de PDF é síncrona e bloqueia a requisição.** Uma série de 267
  imagens gera ~30MB na hora, travando o processo Flask (single-process,
  `threaded=True` ajuda I/O mas não CPU) enquanto isso roda. Mover para uma
  fila em background (RQ, Celery, ou até uma thread com polling simples) e
  mostrar "gerando... isso pode levar alguns segundos" no lugar de deixar o
  navegador esperando a resposta travar.
- **O mesmo vale para a reconstrução 3D (Marching Cubes).** `mesh_utils.py`
  já cacheia em disco, mas a primeira geração de uma malha grande é pesada e
  síncrona — mesma solução de fila/feedback de progresso.
- **Grade de miniaturas sem virtualização.** Depois do lazy-load, uma série
  de 267 imagens ainda cria 267 elementos `<button>` no DOM de uma vez
  ([templates/series.html:24-29](templates/series.html#L24-L29)). Funciona
  bem até aqui, mas para séries de milhares de cortes (ex.: TC de tórax fina)
  valeria uma grade virtualizada (só renderiza os botões visíveis).
- **Servidor de desenvolvimento em produção.** `run.py` usa o servidor
  embutido do Flask, que não é pensado para carga real. Trocar por
  `waitress` (mais simples no Windows) ou `gunicorn`/`gevent` (Linux) antes
  de expor de forma mais permanente que um túnel ngrok.

## 4. Confiabilidade e manutenção

- **Projeto não está sob controle de versão** (`git init` nunca foi rodado).
  Sem isso, qualquer edição futura não tem histórico nem forma fácil de
  reverter um erro. Primeiro passo recomendado antes de qualquer outra
  melhoria.
- **Sem testes automatizados.** Toda a verificação até agora foi manual via
  Playwright em scripts soltos fora do repositório (scratchpad). Valeria
  trazer um punhado para dentro do projeto como testes reais (`pytest` para
  `dicom_utils`/`upload_utils`, um teste Playwright fixo para o fluxo de
  windowing) para pegar regressão automaticamente.
- **README desatualizado.** [README.md](README.md) só descreve a versão
  original (galeria + PDF); não menciona upload, pilha 3D, reconstrução 3D
  nem o visualizador Cornerstone. Vale uma atualização depois que o escopo
  do projeto estabilizar.
- **Cache em disco sem limite de tamanho.** `cache/renders/` e
  `cache/pdfs/` crescem para sempre, sem rotina de limpeza. Para os dados de
  exemplo não é problema (finito), mas cada novo upload gera cache próprio
  que nunca é removido junto com o upload expirado (ver item de privacidade
  acima — a limpeza de upload devia limpar o cache correspondente junto).

## 5. Experiência de uso

- **Sem indicação de progresso em ações longas** (gerar PDF do estudo
  completo, gerar malha 3D pela primeira vez). O usuário só vê o navegador
  "pensando". Um spinner com texto ("gerando PDF, pode levar até 1 minuto
  para séries grandes") já resolveria a maior parte da ansiedade de espera.
- **Responsividade / mobile não testada.** Todo o desenvolvimento e teste
  até agora foi em viewport desktop (1400×900 nos testes Playwright). Vale
  uma passada em tela pequena, principalmente na página de upload e na
  grade de miniaturas.

---

**Sugestão de ordem de ataque:** (1) `git init` + primeiro commit — é grátis
e destrava tudo o mais; (2) autenticação básica antes de deixar o ngrok
ligado de novo; (3) fila/progresso para PDF e malha 3D, que é o próximo
gargalo perceptível de performance; o resto pode esperar a necessidade
aparecer.
