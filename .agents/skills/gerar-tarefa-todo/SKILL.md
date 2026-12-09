---
name: gerar-tarefa-todo
description: >-
  Gera um título de tarefa e exatamente três passos fictícios em português para
  testar a API todo. Use quando o usuário pedir uma tarefa de exemplo com passos
  ou dados para cadastrar manualmente no todo list.
---

# Gerar tarefa de teste

Na raiz do projeto, execute `scripts/gerar_tarefa.py` com `uv`:

```bash
uv run --locked python .agents/skills/gerar-tarefa-todo/scripts/gerar_tarefa.py
```

O script imprime um único JSON pronto para o corpo de `POST /tasks`. Retorne apenas o JSON de stdout, sem reescrever ou completar os títulos. Não chame a API nem altere o banco.

Se o comando falhar, informe o erro. Não invente títulos nem passos como alternativa.
