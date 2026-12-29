"""Espelho do bucket `raw/` num disco externo — a cópia do 3-2-1.

POR QUE EXISTE: o restore drill prova o catálogo (Postgres), mas o blob no
Garage não tinha cópia fora do `doomsday-0` — disco que já desmontou sozinho
2x em 14h (USB intermitente). Espelho no disco `drop` (exFAT, 227G livres)
fecha o risco mais grave do nó único: perder o disco do `raw/` seria perder
o acervo inteiro, deixando um catálogo perfeito de objetos que não existem.

INTEGRIDADE DE GRAÇA: as chaves do lake terminam no sha256 do conteúdo
(`raw/{origem}/{tipo}/{data}/{sha256}`). Todo arquivo **recém-copiado** tem o
sha256 recalculado e comparado com o próprio nome da chave — a verificação de
integridade da cópia é livre, não custa uma segunda leitura do catálogo.
Objetos já espelhados com tamanho igual são pulados (idempotente, roda de novo
sem rebaixar 12 GB).

RODA COMO: Job no cluster (imagem `lakecore-ingest`, que já tem boto3), com a
credencial de **leitura** (`lakecore-s3-verify` — quem verifica não escreve) e
o disco `drop` montado via hostPath. Se o disco não estiver plugado, o Job
falha alto — sem falso verde.

Uso: ver `scripts/espelho-raw.sh` (cria o ConfigMap do script e lança o Job).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from pathlib import Path

import boto3
from sqlalchemy import create_engine
from botocore.exceptions import ClientError

log = logging.getLogger("lakecore.espelho")

#: Tamanho do bloco de leitura/cópia (1 MiB, igual ao domínio).
_BLOCO = 1 << 20


def _cliente_s3():
    faltando = [
        nome
        for nome in ("S3_ENDPOINT", "S3_ACCESS_KEY", "S3_SECRET_KEY")
        if not os.environ.get(nome)
    ]
    if faltando:
        raise RuntimeError(f"variáveis ausentes: {', '.join(faltando)}")
    return boto3.client(
        "s3",
        endpoint_url=os.environ["S3_ENDPOINT"],
        aws_access_key_id=os.environ["S3_ACCESS_KEY"],
        aws_secret_access_key=os.environ["S3_SECRET_KEY"],
        region_name=os.environ.get("S3_REGION", "garage"),
    )


def _listar_bucket(cliente, bucket: str) -> list[tuple[str, int]]:
    """Lista (chave, tamanho) de todo o bucket, paginado."""
    paginador = cliente.get_paginator("list_objects_v2")
    saida: list[tuple[str, int]] = []
    for pagina in paginador.paginate(Bucket=bucket):
        for obj in pagina.get("Contents", []):
            saida.append((obj["Key"], obj["Size"]))
    return saida


def _baixar_verificando(cliente, bucket: str, chave: str, tamanho: int, destino: Path) -> str:
    """Baixa o objeto em streaming e confere o sha256 contra a chave.

    A chave termina no sha256 do conteúdo — conferir o arquivo contra o nome
    é o scrub de entrada do espelho, sem custo extra. Devolve "ok" ou o motivo
    da divergência (não levanta: a decisão de reter/corrigir é humana).
    """
    destino.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    total = 0
    resp = cliente.get_object(Bucket=bucket, Key=chave)
    try:
        with destino.open("wb") as fh:
            for bloco in resp["Body"].iter_chunks(_BLOCO):
                fh.write(bloco)
                digest.update(bloco)
                total += len(bloco)
    finally:
        resp["Body"].close()

    sha_local = digest.hexdigest()
    sha_na_chave = chave.rsplit("/", 1)[-1]
    if total != tamanho:
        return f"tamanho divergiu (esperado {tamanho}, gravado {total})"
    if len(sha_na_chave) == 64 and sha_local != sha_na_chave:
        destino.unlink(missing_ok=True)  # não deixa cópia corrupta fingir espelho
        return f"sha256 divergiu ({sha_local[:12]}… != chave {sha_na_chave[:12]}…)"
    return "ok"


def principal() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    cliente = _cliente_s3()
    bucket = os.environ.get("S3_BUCKET", "raw")
    espelho = Path(os.environ.get("ESPELHO_DIR", "/espelho"))
    if not espelho.is_dir():
        log.error("diretório do espelho não existe: %s (disco plugado?)", espelho)
        return 2

    objetos = _listar_bucket(cliente, bucket)
    log.info("bucket %s: %d objeto(s)", bucket, len(objetos))

    copiados = pulados = falhas = 0
    divergencias: list[str] = []
    for chave, tamanho in objetos:
        destino = espelho / chave
        if destino.is_file() and destino.stat().st_size == tamanho:
            pulados += 1
            continue
        try:
            resultado = _baixar_verificando(cliente, bucket, chave, tamanho, destino)
        except (OSError, ClientError) as exc:
            resultado = f"{type(exc).__name__}: {str(exc)[:120]}"
        if resultado == "ok":
            copiados += 1
        else:
            falhas += 1
            divergencias.append(f"{chave}: {resultado}")
            log.warning("FALHA %s", chave)

    manifesto = {
        "bucket": bucket,
        "objetos_no_bucket": len(objetos),
        "copiados_nesta_execucao": copiados,
        "ja_espelhados": pulados,
        "falhas": falhas,
        "divergencias": divergencias[:50],
    }
    (espelho / ".espelho-manifesto.json").write_text(
        json.dumps(manifesto, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    log.info(
        "resumo: bucket=%d copiados=%d pulados=%d falhas=%d",
        len(objetos), copiados, pulados, falhas,
    )
    for d in divergencias[:10]:
        log.warning("divergência: %s", d)

    url = os.environ.get("LAKECORE_DATABASE_URL")
    if url:
        try:
            from lakecore.saude import registrar
            registrar(
                create_engine(url, future=True),
                "espelho",
                sucesso=falhas == 0,
                detalhe=f"{len(objetos)} objetos · {copiados} copiados · {falhas} falhas",
            )
        except Exception as exc:  # noqa: BLE001 — saúde não derruba o espelho
            log.warning("não registrei sinal espelho: %s", exc)

    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(principal())