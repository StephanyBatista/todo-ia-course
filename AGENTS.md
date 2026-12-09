# Instruções do projeto Todo List

API REST em Python 3.14 com FastAPI, PostgreSQL, SQLAlchemy 2 e psycopg 3. Use `uv` para instalar dependências e execute os comandos abaixo a partir da raiz do projeto. Ao alterar dependências, atualize `uv.lock` com `uv lock`.

## Desenvolvimento local

Pré-requisitos: `uv` com Python 3.14 disponível, Docker em execução e Docker Compose v2 com suporte a `up --wait`. A porta local 5432 precisa estar livre para o PostgreSQL.

```bash
uv sync --locked
cp .env.example .env                     # ajuste as credenciais locais, se necessário
./scripts/dev.sh
```

O script carrega `.env` explicitamente no Compose e no `uv`, aguarda o PostgreSQL 17 local ficar pronto, aplica as migrations e só então inicia o Uvicorn. A documentação interativa fica em <http://127.0.0.1:8000/docs>. A porta do PostgreSQL só está publicada em `127.0.0.1`. Interrompa o Uvicorn com `Ctrl+C` e use `docker compose --env-file .env stop` para parar o banco sem apagar seu volume.

Mantenha `POSTGRES_USER`, `POSTGRES_PASSWORD` e `POSTGRES_DB` de acordo com `TODO_DATABASE_URL` em `.env`. As variáveis `POSTGRES_*` inicializam o volume vazio; trocar o arquivo não altera as credenciais de um volume já inicializado. Use uma URL `postgresql+psycopg://` com nome do banco e aplique percent-encoding aos caracteres reservados nas credenciais da URL (ex.: `@` → `%40`, `%` → `%25`); a senha `POSTGRES_PASSWORD` continua em texto literal, como no exemplo. Não versione `.env` nem exponha a URL em logs.

## Migrations e deploy/CI

A API exige `TODO_DATABASE_URL` explícita, validada ao iniciar, e não cria tabelas. Antes de iniciar ou atualizar a aplicação em outro ambiente, injete a URL e as credenciais do PostgreSQL de destino pelo ambiente/gerenciador de segredos e execute `uv run alembic upgrade head` em uma única etapa separada do deploy, não em cada réplica. A CLI do Alembic não lê `.env` por conta própria. As revisões ficam em `migrations/versions/` e são a fonte do DDL. Arquivos SQLite antigos não são lidos, importados nem removidos.

A revisão `0002` guarda os títulos de tarefas e passos em `BYTEA` com UTF-8 para preservar `U+0000`. O downgrade para `0001` é reversível para títulos representáveis em `VARCHAR(200)`. Se algum título contiver `U+0000`, o PostgreSQL aborta o downgrade inteiro sem modificar os títulos nem a versão do esquema.

## Comandos de teste

```bash
uv run pytest tests/unit                  # sem Docker nem banco
uv run pytest tests/integration           # requer Docker em execução
uv run pytest                             # suíte completa
uv run pytest --cov=src --cov-report=term-missing --cov-fail-under=95
```

Para rodar integração e cobertura no CI, disponibilize o Docker ao job. O Testcontainers sobe um PostgreSQL 17 descartável, aplica Alembic com a URL do próprio contêiner e limpa os dados entre os testes. Não é necessário executar Compose nem fornecer `.env` ou a URL de um banco de desenvolvimento/produção. A falta de Docker faz a integração falhar, não pular.

Se o Ryuk falhar ao montar o socket no Docker Desktop, aplique o override apenas ao comando de teste, mantendo o Ryuk habilitado:

```bash
TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE=/var/run/docker.sock uv run --locked pytest tests/integration
```

Use o mesmo prefixo ao rodar a suíte completa com cobertura, se necessário. Não exporte a variável globalmente.

## Skills compartilhadas

Mantenha uma única cópia de cada skill em `.agents/skills/`. Pi, Codex e OpenCode descobrem as skills diretamente nessa pasta. Para o Claude Code, mantenha os links simbólicos relativos em `.claude/skills/` apontando para as pastas correspondentes. Ao versionar uma skill, inclua seus arquivos e o link, sem copiar o conteúdo.

Abra a ferramenta na raiz do projeto e peça:

- “Use a skill `validar-fluxo-todo` para validar …” para conferir um comportamento com os testes existentes.
- “Use a skill `gerar-tarefa-todo`” para gerar, com Faker, um JSON com um título e três passos para `POST /tasks`, sem cadastrar nada.

## Revisão das regras de negócio no Pi

Com `pi-subagents` instalado, abra o Pi na raiz e peça: “Execute o agent `reviewer-business` para revisar as regras de negócio.” O agente em `.pi/agents/reviewer-business.md` compara o código com o contrato de referência e reporta divergências, mesmo se os testes passarem. Ele não roda automaticamente nem corrige código. Se o Pi já estava aberto ao adicionar o agente, use `/reload`.

Atualize o contrato no agente apenas depois de aprovar explicitamente uma mudança de regra, junto com os testes correspondentes.

## Arquitetura

- `src/domain/`: entidades e invariantes de negócio. Cada entidade deve ficar em seu próprio arquivo. Não importe FastAPI nem SQLAlchemy aqui.
- `src/services/`: casos de uso e interfaces para persistência. Dependa do domínio, não dos adaptadores.
- `src/adapters/http/`: rotas, esquemas HTTP e composição das dependências da aplicação.
- `src/adapters/persistence/`: mapeamento SQLAlchemy, sessões e implementação do repositório PostgreSQL. Não exponha modelos ORM ao domínio.

## Testes e mudanças

- Ao mudar uma regra ou corrigir um bug, acrescente testes unitários em `tests/unit/`, cobrindo sucesso e falha. Teste os casos de uso com um repositório em memória, sem HTTP nem banco.
- Use `tests/integration/` para validar os contratos HTTP e a persistência com o PostgreSQL descartável do Testcontainers. Nunca execute testes contra o banco de desenvolvimento ou produção.
- Rode a suíte completa antes de concluir. Atualize este arquivo se comandos, arquitetura ou contrato da API mudarem.
