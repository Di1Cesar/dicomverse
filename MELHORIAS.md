# Melhorias propostas

Levantamento do que dá para evoluir no projeto, organizado por prioridade. Cada
item tem o problema, o porquê importa e uma sugestão de solução.

## 1. Segurança e privacidade (prioridade alta)

Dados DICOM são dados de paciente. Isso muda o que é aceitável deixar em aberto.

**Resolvido:** autenticação por clínica (sessão assinada + login obrigatório
em toda rota), isolamento de dado entre clínicas (upload namespaced por
`clinic_id` no filesystem, `get_series` nunca devolve série de outra
clínica), expiração automática de upload (`UPLOAD_RETENTION_DAYS`),
anonimização opcional no upload, CSRF (`Flask-WTF`) em todos os formulários.

O que ainda falta, na mesma linha:

- **Sem painel admin de clínicas/usuários.** Só um comando de CLI
  (`flask create-clinic`) — funciona, mas qualquer operação (resetar senha,
  desativar clínica) exige mexer direto no `clinics.db`. Vale um painel
  simples quando o número de clínicas crescer o suficiente pra doer.
- **Sem "esqueci minha senha".** Reset de senha hoje só via acesso direto ao
  banco.
- **Sem revogação de sessão.** A sessão é um cookie assinado sem estado no
  servidor — trocar a senha de um usuário não invalida sessões já abertas
  em outros dispositivos.
- **Sem cota de armazenamento por clínica.** `MAX_CONTENT_LENGTH` limita só
  uma requisição, não o total acumulado — uma clínica pode, em tese, encher
  o disco de todas as outras.
- **Sem papéis dentro de uma mesma clínica.** Todo usuário de uma clínica
  tem acesso igual (sem "admin" vs. "só visualização").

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

## 6. Suporte a .mha (MetaImage)

Cada `.mha` enviado é convertido pra uma série DICOM sintética no upload
(ver [app/mha_utils.py](app/mha_utils.py)) — por isso reaproveita a galeria,
PDF, pilha de cortes e reconstrução 3D sem nenhuma mudança nesses módulos.
Ficou de fora de propósito nesta primeira versão:

- **Par `.mhd` + `.raw`/`.zraw`** (cabeçalho e dado binário em arquivos
  separados). Upload de arquivos soltos hoje prefixa cada arquivo com um
  UUID antes de gravar em staging ([app/upload_utils.py](app/upload_utils.py)),
  o que quebraria a referência de nome que o `.mhd` usa pra achar seu `.raw`
  companheiro — precisaria de tratamento especial na etapa de staging.
- **Volumes com orientação rotacionada** (`TransformMatrix` ≠ identidade) —
  hoje rejeitados com erro claro em vez de tratados (errado) como axiais.
- **Ingestão continua síncrona**, com um teto de fatias (`MAX_MHA_SLICES`)
  como salvaguarda. Diferente de PDF/malha (que já usam `app/jobs.py`), aqui
  a série ainda não existe até terminar de converter — mover pra fila
  exigiria uma tela de "processando..." nova, não só reusar o polling que já
  existe pra artefato de série já existente.

## 7. Detecção de fratura via IA (Roboflow)

Botão "Detectar fratura (IA)" no visualizador ([app/fracture_detection.py](app/fracture_detection.py))
manda o corte atual (PNG já renderizado) pra um workflow externo do
Roboflow e mostra o resultado. Desativado por padrão — precisa de
`ROBOFLOW_API_KEY`/`ROBOFLOW_WORKSPACE`/`ROBOFLOW_WORKFLOW_ID` (ver README).
Fica de fora de propósito nesta primeira versão:

- **Sem overlay das caixas delimitadoras sobre a imagem.** O resultado é
  mostrado como lista de classe+confiança (best-effort, parseado do JSON
  cru) e o JSON bruto, não desenhado sobre o Cornerstone — não valida
  ainda o schema exato de saída do workflow configurado na conta.
- **Sem cache.** Cada clique é uma chamada nova à API do Roboflow (custo/
  latência), diferente do PDF/malha que ficam em `cache/`.
- **Sem indicação visual de "só funciona com credencial configurada"** na
  UI antes do clique — o usuário só descobre que está desativado ao tentar.

---

**Sugestão de ordem de ataque:** (1) `git init` + primeiro commit — é grátis
e destrava tudo o mais; (2) autenticação básica antes de deixar o ngrok
ligado de novo; (3) fila/progresso para PDF e malha 3D, que é o próximo
gargalo perceptível de performance; o resto pode esperar a necessidade
aparecer.
