import subprocess
import sys
from pathlib import Path

from src.adapters.http.schemas import TaskCreate


SCRIPT = (
    Path(__file__).resolve().parents[2]
    / ".agents/skills/gerar-tarefa-todo/scripts/gerar_tarefa.py"
)


def test_gerador_imprime_payload_de_tarefa_com_tres_passos():
    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )

    task = TaskCreate.model_validate_json(result.stdout)
    assert len(task.steps) == 3
    assert len({step.title for step in task.steps}) == 3
