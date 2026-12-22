#!/usr/bin/env python3
"""Restore drill: prova que um dump do Garage volta a ser um catálogo.

POR QUE ELE EXISTE, E POR QUE NÃO É `pg_restore` E PRONTO:

um `pg_restore` que termina com exit 0 não prova nada. Ele pode ter restaurado
metade das tabelas, ou restaurar um dump de 0 bytes, ou restaurar no banco
errado. O que prova é **comparar** o banco restaurado com o original e falhar se
divergir — e é por isso que este script faz a comparação como parte do critério
de sucesso, não como um passo que alguém roda depois se lembrar.

O QUE ELE NUNCA FAZ:

- não toca no banco original. Restaura num banco **novo** e descartável;
- não apaga backup nenhum;
- não roda sem `--apply` na orquestração (`scripts/restore-drill.sh`).

COMO COMPARA:

assinatura por tabela = (número de linhas, md5 da lista de chaves ordenada).
Contagem sozinha não distingue "restaurou tudo" de "restaurou o mesmo número de
linhas erradas". O md5 das chaves ordenadas distingue.

`sha256` identifica o objeto em `objects`; em `uploads` não há chave natural, e
a assinatura usa os campos que descrevem o lote.
"""

from __future__ import annotations

import gzip
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Sequence

import boto3
from botocore.exceptions import BotoCoreError, ClientError

log = logging.getLogger("restore_drill")

#: Prefixo dentro do bucket de backup onde o CronJob grava.
PREFIXO_PADRAO = "postgres/"

#: Nome do banco de rascunho. Fixo de propósito: um banco esquecido de uma
#: execução anterior é recriado, em vez de acumular `restore_drill_*` no cluster.
BANCO_DRILL = "restore_drill"

#: Assinatura por tabela. `order by` dentro do `string_agg` é o que torna a
#: assinatura independente da ordem física das linhas — sem ele, dois bancos
#: idênticos podem dar md5 diferente.
ASSINATURA_SQL = """
select 'objects',
       count(*)::text,
       coalesce(md5(string_agg(sha256, ',' order by sha256)), '(vazio)')
from objects
union all
select 'uploads',
       count(*)::text,
       coalesce(md5(string_agg(
           origem || '|' || total::text || '|' || aceitos::text || '|' ||
           duplicados::text || '|' || falhas::text,
           ',' order by origem || '|' || total::text || '|' || aceitos::text || '|' ||
                        duplicados::text || '|' || falhas::text)), '(vazio)')
from uploads
"""


class DrillFalhou(RuntimeError):
    """O drill não cumpriu o critério. Levantar aqui é o produto, não o erro."""


def _exigir(*nomes: str) -> str:
    """Primeira variável de ambiente definida, entre os nomes aceitos."""
    for nome in nomes:
        valor = os.environ.get(nome)
        if valor:
            return valor
    raise DrillFalhou(
        f"nenhuma destas variáveis está definida: {', '.join(nomes)}"
    )


def escolher_ultimo_backup(chaves: Sequence[str]) -> str:
    """O dump mais recente pela ordem dos nomes.

    O CronJob nomeia com timestamp UTC (`lakecore-AAAAMMDDTHHMMSSZ.sql.gz`), que
    ordena lexicograficamente igual a cronologicamente. Ordenar por
    `LastModified` exigiria paginar a listagem e confiar no relógio do Garage;
    o nome já carrega a ordem.
    """
    dumps = [c for c in chaves if c.endswith(".sql.gz")]
    if not dumps:
        raise DrillFalhou(
            "não há nenhum `.sql.gz` em backup/: o drill não tem o que restaurar. "
            "Isso já é o resultado — um backup que não existe não protege nada."
        )
    return sorted(dumps)[-1]


def assinatura(saida_psql: str) -> dict[str, tuple[str, str]]:
    """Interpreta a saída de `ASSINATURA_SQL` (campos separados por `|`).

    Tabela ausente da saída é tratada como ausente do banco — e não como erro de
    parsing. Um restore que não criou `uploads` precisa aparecer como divergência
    clara, não como exceção ilegível.
    """
    resultado: dict[str, tuple[str, str]] = {}
    for linha in saida_psql.strip().splitlines():
        if not linha.strip():
            continue
        partes = linha.split("|")
        if len(partes) != 3:
            raise DrillFalhou(f"linha de assinatura inesperada: {linha!r}")
        tabela, quantidade, digest = partes
        resultado[tabela.strip()] = (quantidade.strip(), digest.strip())
    return resultado


def comparar(
    original: dict[str, tuple[str, str]], restaurado: dict[str, tuple[str, str]]
) -> list[str]:
    """Devolve a lista de divergências. Lista vazia = restore provado."""
    problemas: list[str] = []
    for tabela in sorted(set(original) | set(restaurado)):
        if tabela not in restaurado:
            problemas.append(f"{tabela}: ausente no banco restaurado")
            continue
        if tabela not in original:
            problemas.append(f"{tabela}: existe só no banco restaurado")
            continue
        qtd_o, digest_o = original[tabela]
        qtd_r, digest_r = restaurado[tabela]
        if qtd_o != qtd_r:
            problemas.append(
                f"{tabela}: contagem diverge (original {qtd_o}, restaurado {qtd_r})"
            )
        elif digest_o != digest_r:
            # Mesma contagem e conteúdo diferente é o caso mais perigoso: parece
            # certo e não é. Só o digest pega.
            problemas.append(
                f"{tabela}: mesma contagem ({qtd_o}) mas conteúdo diverge"
            )
    return problemas


class Runner:
    """Executa comandos externos. Injetável para que o teste não precise de psql."""

    def __init__(self, executar: Callable[..., subprocess.CompletedProcess[str]] | None = None):
        self._executar = executar or subprocess.run

    def __call__(self, comando: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        log.debug("+ %s", " ".join(comando))
        # A senha vai por ambiente (`PGPASSWORD`), nunca em argv: argv é visível
        # em `ps` dentro do pod.
        return self._executar(
            list(comando), capture_output=True, text=True, check=False, **kwargs  # type: ignore[arg-type]
        )


def psql(run: Runner, dsn: list[str], banco: str, sql: str) -> str:
    resultado = run([*dsn, "-d", banco, "-tAc", sql])
    if resultado.returncode != 0:
        raise DrillFalhou(
            f"psql falhou em {banco}: {resultado.stderr.strip().splitlines()[-1:]}"
        )
    return resultado.stdout


def main(argv: list[str], run: Runner | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    run = run or Runner()

    try:
        endpoint = _exigir("GARAGE_S3_ENDPOINT", "S3_ENDPOINT")
        usuario = _exigir("POSTGRES_USER")
        banco_origem = _exigir("POSTGRES_DB")
        # `psql` e `pg_restore` NÃO leem POSTGRES_PASSWORD: usam PGPASSWORD.
        # O Job de backup já pagou este erro ("fe_sendauth: no password
        # supplied"); aqui ele reapareceu porque o ambiente é o mesmo. Exportar
        # em vez de passar na linha de comando mantém a senha fora de `ps`.
        senha = _exigir("POSTGRES_PASSWORD", "PGPASSWORD")
        os.environ["PGPASSWORD"] = senha
        prefixo = os.environ.get("S3_PREFIXO_BACKUP", PREFIXO_PADRAO).strip("/")
        s3 = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=_exigir("S3_ACCESS_KEY"),
            aws_secret_access_key=_exigir("S3_SECRET_KEY"),
            region_name=os.environ.get("S3_REGION") or "garage",
        )

        # 1. Qual dump restaurar.
        listagem = s3.list_objects_v2(Bucket="backup", Prefix=f"{prefixo}/")
        chaves = [o["Key"] for o in listagem.get("Contents", [])]
        chave = escolher_ultimo_backup(chaves)
        tamanho = next(
            o["Size"] for o in listagem.get("Contents", []) if o["Key"] == chave
        )
        print(f"dump escolhido: {chave} ({tamanho} bytes)")

        # 2. Baixar e conferir que é um dump de verdade antes de gastar tempo.
        destino = Path("/tmp") / os.path.basename(chave)
        s3.download_file("backup", chave, str(destino))
        with gzip.open(destino, "rb") as f:
            cabecalho = f.read(5)
        if cabecalho != b"PGDMP":
            raise DrillFalhou(
                f"o arquivo baixado não é um dump custom do pg_dump "
                f"(começa com {cabecalho!r}, esperado b'PGDMP')"
            )
        print(f"cabecalho do dump: {cabecalho.decode()} (formato custom do pg_dump)")

        dsn = ["psql", "--host=postgresql", f"--username={usuario}"]

        # 3. Assinatura do ORIGINAL, antes de mexer em qualquer coisa.
        antes = assinatura(psql(run, dsn, banco_origem, ASSINATURA_SQL))
        print("\nassinatura do banco ORIGINAL:")
        for tabela, (qtd, digest) in sorted(antes.items()):
            print(f"  {tabela}: {qtd} linhas, md5={digest}")

        # 4. Banco novo. O original não é tocado em momento nenhum.
        print(f"\ncriando banco de rascunho '{BANCO_DRILL}' (o original fica intacto)")
        run([*dsn, "-d", "postgres", "-c", f"DROP DATABASE IF EXISTS {BANCO_DRILL}"])
        criacao = run([*dsn, "-d", "postgres", "-c", f"CREATE DATABASE {BANCO_DRILL}"])
        if criacao.returncode != 0:
            raise DrillFalhou(f"não consegui criar o banco: {criacao.stderr.strip()}")

        # 5. Restaurar. O dump está gzipado; `pg_restore` lê o descomprimido.
        descomprimido = destino.with_suffix(".dump")
        with gzip.open(destino, "rb") as entrada, descomprimido.open("wb") as saida:
            shutil.copyfileobj(entrada, saida)

        restauracao = run(
            [
                "pg_restore",
                "--host=postgresql",
                f"--username={usuario}",
                "-d",
                BANCO_DRILL,
                str(descomprimido),
            ]
        )
        if restauracao.returncode != 0:
            # `pg_restore` é verboso e frequentemente retorna != 0 por aviso
            # benigno (ex.: OWNER de um role que não existe no destino). Não
            # decidimos por ele: decidimos pela comparação. O aviso fica no log.
            print(
                f"pg_restore devolveu {restauracao.returncode}; "
                "a decisão é pela comparação de assinaturas",
                file=sys.stderr,
            )
            print(restauracao.stderr.strip()[:800], file=sys.stderr)

        # 6. A comparação é o critério.
        depois = assinatura(psql(run, dsn, BANCO_DRILL, ASSINATURA_SQL))
        print("\nassinatura do banco RESTAURADO:")
        for tabela, (qtd, digest) in sorted(depois.items()):
            print(f"  {tabela}: {qtd} linhas, md5={digest}")

        problemas = comparar(antes, depois)

        if problemas:
            # Banco de rascunho é PRESERVADO em caso de falha: é o material de
            # depuração. Apagá-lo tornaria o incidente irreproduzível.
            print("\nRESULTADO: DRILL FALHOU", file=sys.stderr)
            for problema in problemas:
                print(f"  - {problema}", file=sys.stderr)
            print(
                f"\nO banco '{BANCO_DRILL}' foi mantido para inspeção. "
                f"Descarte com: DROP DATABASE {BANCO_DRILL}",
                file=sys.stderr,
            )
            return 1

        run([*dsn, "-d", "postgres", "-c", f"DROP DATABASE {BANCO_DRILL}"])
        print("\nRESULTADO: RESTORE PROVADO")
        print("  original e restaurado batem em contagem e conteúdo (md5)")
        print(f"  banco de rascunho '{BANCO_DRILL}' descartado; o original não foi tocado")
        return 0

    except DrillFalhou as e:
        print(f"\nRESULTADO: DRILL FALHOU\n  {e}", file=sys.stderr)
        return 1
    except (BotoCoreError, ClientError) as e:
        print(f"\nRESULTADO: DRILL FALHOU (acesso ao backup)\n  {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
