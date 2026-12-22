#!/usr/bin/env python3
"""Registra o resultado de uma rotina na tabela `saude`.

USO:
    registrar_saude.py <sinal> ok    [detalhe]
    registrar_saude.py <sinal> falha <mensagem>

POR QUE UM SCRIPT SEPARADO, E NÃO DENTRO DO JOB:

o Job de backup roda no container do `postgres:16`+boto3, que não tem o
`lakecore`. E a falha precisa ser registrada mesmo quando o Job foi abortado por
`set -e` — por isso o Job chama este script no `trap` e no caminho de erro.

POR QUE ELE SEMPRE SAI 0:

registrar saúde é diagnóstico, não a operação. Um backup que funcionou mas cujo
registro falhou **não** deve aparecer como backup falhado — isso trocaria um
diagnóstico ausente por um alarme falso. O erro vai para o stderr, no log do
Job, e o exit continua 0. Quem falha o Job é o backup, não o diário dele.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

log = logging.getLogger("registrar_saude")

#: SQL com os valores já escapados por quem chama (`_SQL_SEGURO`).
#: `psql -c` não aceita parâmetros vinculados, então o escape é feito por
#: `_literal`, que só aceita texto simples e recusa aspas não escapadas.
_SQL = """
insert into saude (sinal, ultimo_sucesso, ultima_falha,
                   total_ok, total_falha, detalhe, atualizado_em)
values ({sinal},
        {sucesso}, {falha},
        {ok}, {nao_ok},
        {detalhe}, now())
on conflict (sinal) do update set
    ultimo_sucesso = case when {eh_ok}
        then excluded.ultimo_sucesso else saude.ultimo_sucesso end,
    ultima_falha = case when {eh_ok}
        then saude.ultima_falha else excluded.ultima_falha end,
    total_ok = saude.total_ok + excluded.total_ok,
    total_falha = saude.total_falha + excluded.total_falha,
    detalhe = excluded.detalhe,
    atualizado_em = excluded.atualizado_em
"""


def _literal(valor: str | None) -> str:
    """Literal SQL seguro para texto.

    Não é parâmetro vinculado porque `psql -c` não os aceita. Dobrar a aspa
    simples é o escape documentado do PostgreSQL, e recusar NUL evita o único
    caractere que ele não representa em literal.
    """
    if valor is None:
        return "null"
    if "\x00" in valor:
        raise ValueError("texto com NUL não é representável em literal SQL")
    return "'" + valor.replace("'", "''") + "'"



def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    if len(argv) < 3:
        print(
            "uso: registrar_saude.py <sinal> <ok|falha> [detalhe]",
            file=sys.stderr,
        )
        return 0

    sinal, resultado = argv[1], argv[2]
    detalhe = " ".join(argv[3:]) or None
    if resultado not in ("ok", "falha"):
        print(f"resultado inválido: {resultado!r} (use ok ou falha)", file=sys.stderr)
        return 0

    usuario = os.environ.get("POSTGRES_USER")
    senha = os.environ.get("POSTGRES_PASSWORD")
    banco = os.environ.get("POSTGRES_DB")
    if not (usuario and senha and banco):
        print(
            "sem POSTGRES_USER/PASSWORD/DB no ambiente: não registrei saúde",
            file=sys.stderr,
        )
        return 0

    # `psql` via subprocess, e NÃO `sqlalchemy`.
    #
    # A imagem do backup é `postgres:16` + `boto3`. Ela tem `psql` (vem do
    # Postgres) mas não tem `sqlalchemy` nem `psycopg`: a primeira versão deste
    # script importava `sqlalchemy` e falhou com "No module named 'sqlalchemy'"
    # — e como o script sai 0 de propósito, a falha só apareceu no log do Job.
    # Usar o que a imagem já tem evita engordar 30 MB de imagem para uma linha.
    comando = [
        "psql",
        "--host=postgresql",
        f"--username={usuario}",
        "-d",
        banco,
        "-v",
        "ON_ERROR_STOP=1",
        "-tAc",
        _SQL.format(
            sinal=_literal(sinal),
            sucesso="now()" if resultado == "ok" else "null",
            falha="null" if resultado == "ok" else "now()",
            ok=1 if resultado == "ok" else 0,
            nao_ok=0 if resultado == "ok" else 1,
            detalhe=_literal(detalhe),
            eh_ok="true" if resultado == "ok" else "false",
        ),
    ]
    ambiente = {**os.environ, "PGPASSWORD": senha}

    try:
        resultado_psql = subprocess.run(
            comando,
            env=ambiente,
            capture_output=True,
            text=True,
            check=False,
            # A senha vai por ambiente, nunca em argv: argv é visível em `ps`.
        )
        if resultado_psql.returncode != 0:
            raise RuntimeError(resultado_psql.stderr.strip().splitlines()[-1:])
        log.info("saúde registrada: %s=%s", sinal, resultado)
    except Exception as e:  # noqa: BLE001
        # Nunca derruba o Job: ver o docstring do módulo.
        print(f"não consegui registrar saúde ({sinal}={resultado}): {e}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
