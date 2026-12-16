# Build Quality Checks Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Adicionar Ruff e Pyright e repetir as verificações no workflow `build` para pull requests.

**Architecture:** Usar `pyproject.toml` para as configurações do Ruff e Pyright e `uv.lock` para versões reproduzíveis. Criar o workflow somente após o gate local.

**Tech Stack:** Python 3.14, uv, Ruff, Pyright, pytest, Testcontainers e GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-12-15-build-quality-checks-design.md`

## Global Constraints

- Python 3.14, Pyright `standard`, Ruff com 100 colunas e organização de imports.
- Cobrir todo o código Python versionado sem mudar o contrato da API.
- Antes de criar o workflow, lint, formatação, tipagem e suíte completa precisam passar localmente com cobertura de pelo menos 95%.

## Review Focus

- Código Python em pastas ocultas — conferir a descoberta dos analisadores.
- Ambiente limpo — confirmar instalação com o lockfile e apontar o Pyright para o interpretador do uv.
- PR de fork — usar `pull_request` e `contents: read`, sem segredos.
- Banco de testes — deixar Testcontainers gerenciar o PostgreSQL descartável.
- Atualizações de PR — conferir os eventos `opened`, `reopened` e `synchronize`.

### Task 1: Ferramentas e gate local

**Files:** `pyproject.toml`, `uv.lock`, `.gitignore`, `.agents/pyrightconfig.json` e arquivos Python com diagnósticos.

- [x] Confirmar que Ruff e Pyright ainda não estão instalados no grupo dev e rodar a suíte existente como baseline.
- [x] Adicionar as dependências e configurar Ruff e Pyright. Como o Pyright sempre exclui pastas ocultas na descoberta padrão, usar uma configuração em `.agents` que herda a da raiz.
- [x] Rodar as ferramentas antes de aplicar os ajustes apontados. Corrigir os diagnósticos sem alterar o contrato da API.
- [x] Passar `uv sync --locked`, `uv run --locked ruff check .`, `uv run --locked ruff format --check .`, `uv run --locked pyright`, `uv run --locked pyright --project .agents` e `uv run --locked pytest --cov=src --cov-report=term-missing --cov-fail-under=95` (aplicar o override local do Docker se necessário).

### Task 2: Workflow e documentação

**Files:** criar `.github/workflows/build.yml` e atualizar `AGENTS.md`.

- [x] Criar `build` em `ubuntu-latest` para `pull_request` (`opened`, `reopened`, `synchronize`) com `contents: read` e três jobs independentes: `lint`, `type-check`, `tests`.
- [x] Usar `setup-uv` com cache e Python 3.14, rodar `uv sync --locked` e repetir os comandos da Task 1 sem override de Docker. Os testes sobem o próprio PostgreSQL.
- [x] Rodar `actionlint` no workflow, repetir os checks locais e documentar os comandos e a configuração de checks obrigatórios no GitHub.
