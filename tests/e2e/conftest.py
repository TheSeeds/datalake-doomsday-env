"""Servidor para o e2e: sobe a API real com SQLite e OpenRouter simulado.

O e2e precisa de um HTTP de verdade (o navegador não enxerga thread de teste),
mas não de rede: o OpenRouter é trocado por respostas fixas. O que o teste prova
é o fluxo PERGUNTA → /chat → executor read-only → SQL na tela — a guarda da 5.5.

O SQLite é suficiente aqui porque o `/chat` roda pelo mesmo executor que em
produção, e a allowlist não depende do dialeto. O PostgreSQL real continua sendo
o alvo do job `postgres` do CI.
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
import uvicorn

# Resposta em 2 passos do `/chat`: o modelo propõe o SQL e depois redige a
# resposta com o resultado. A ordem importa — `_openrouter` é chamado nessa
# sequência pelo endpoint.
_RESPOSTAS_SQL = [
    "```sql\nSELECT origem, count(*) FROM objects GROUP BY origem;\n```",
    "Você tem 3 objetos: 'inbox' com 2 e 'drop' com 1.",
]
# Sobrescrevível pelo teste que quer o modelo "respondendo sem consultar".
_VARIAVEL = {"respostas": _RESPOSTAS_SQL}


class _RespostaFake:
    """Suficiente para `with urlopen(...) as resp:` e `resp.read()`."""

    def __init__(self, texto: str) -> None:
        self._corpo = json.dumps(
            {"choices": [{"message": {"content": texto}}]}
        ).encode()

    def read(self) -> bytes:
        return self._corpo

    def __enter__(self) -> _RespostaFake:
        return self

    def __exit__(self, *_: object) -> None:
        return None


def _urlopen_fake(req: object, timeout: int = 0, **_: object) -> object:
    """Substitui o OpenRouter: devolve as respostas fixas, na ordem.

    O `/health` do próprio harness usa `urlopen` e NÃO é OpenRouter: sem este
    desvio o aguardo de prontidão morreria no fake e o e2e nunca começaria.
    """
    destino = getattr(req, "full_url", str(req))
    if "/health" in destino:
        return _URLOPEN_REAL(req, timeout=timeout)  # type: ignore[no-any-return]

    respostas = _VARIAVEL["respostas"]
    _contador["n"] += 1
    texto = respostas[min(_contador["n"], len(respostas)) - 1]
    return _RespostaFake(texto)


_contador = {"n": 0}


@pytest.fixture()
def llm_fake() -> Iterator[dict[str, object]]:
    """Acesso AO MESMO dicionário que o `_urlopen_fake` lê.

    `from tests.e2e.conftest import ...` criaria um segundo módulo (o pytest
    importa o conftest como `conftest`), e o teste mexeria num dicionário que
    o servidor não vê. Fixture garante identidade de objeto e restaura o
    estado no teardown — sem isso o teste do erro contaminaria o próximo.
    """
    _contador["n"] = 0
    _VARIAVEL["respostas"] = list(_RESPOSTAS_SQL)
    yield _VARIAVEL
    _contador["n"] = 0
    _VARIAVEL["respostas"] = list(_RESPOSTAS_SQL)
#: O `urlopen` de verdade, guardado antes do monkeypatch (o /health precisa dele).
_URLOPEN_REAL = urllib.request.urlopen


def _porta_livre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture()
def api_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """API real em HTTP, com banco SQLite semeado e LLM simulado."""
    # Importa AQUI: o monkeypatch de env precisa valer para o startup.
    monkeypatch.setenv(
        "LAKECORE_DATABASE_URL",
        f"sqlite+pysqlite:///{tmp_path / 'e2e.db'}",
    )
    monkeypatch.setenv("OPENROUTER_API_KEY", "e2e-simulada")
    monkeypatch.setenv("S3_ENDPOINT", "http://e2e.invalid")
    monkeypatch.setenv("S3_ACCESS_KEY", "e2e")
    monkeypatch.setenv("S3_SECRET_KEY", "e2e")

    _contador["n"] = 0
    _VARIAVEL["respostas"] = list(_RESPOSTAS_SQL)
    monkeypatch.setattr(urllib.request, "urlopen", _urlopen_fake)

    from lakecore.api.main import app
    from lakecore.db.models import Base, ObjectRow

    # --- banco semeado (o chat precisa de dado para devolver número --------
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    eng = create_engine(os.environ["LAKECORE_DATABASE_URL"], future=True)
    Base.metadata.create_all(eng)
    agora = datetime.now(tz=UTC)
    s = sessionmaker(bind=eng, expire_on_commit=False)()
    for i, origem in enumerate(["inbox", "inbox", "drop"], start=1):
        s.add(
            ObjectRow(
                sha256=f"{i:064d}",
                bucket="raw",
                key=f"raw/e2e/{i}",
                size_bytes=10 * i,
                content_type="text/plain",
                origem=origem,
                tipo="texto",
                coletado_em=agora,
                criado_em=agora,
                metadados={},
            )
        )
    s.commit()
    s.close()

    # --- servidor -----------------------------------------------------------
    porta = _porta_livre()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=porta,
        log_level="warning",
        access_log=False,
        # O painel é HTTP puro; desliga o protocolo ws para não importar
        # `websockets.legacy` (deprecado, e a suíte trata warning como erro).
        ws="none",
    )
    servidor = uvicorn.Server(config)
    thread = threading.Thread(target=servidor.run, daemon=True)
    thread.start()

    url = f"http://127.0.0.1:{porta}"
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url + "/health", timeout=1) as resp:
                if resp.status == 200:
                    break
        except Exception:  # noqa: BLE011 — sobe devagar ou não sobe: tenta de novo
            time.sleep(0.1)
    else:
        servidor.should_exit = True
        pytest.fail("API não ficou pronta em 15s para o e2e")

    yield url

    servidor.should_exit = True
    thread.join(timeout=10)
    eng.dispose()