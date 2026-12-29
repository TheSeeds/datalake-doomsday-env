"""Drill de OBJETO — prova que o BLOB é recuperável, não só o catálogo.

O restore-drill compara banco com banco. Este script prova a outra metade
do 3-2-1: o objeto no Garage está íntegro AGORA e a cópia do espelho (disco
externo) tem o MESMO sha256 — ou seja, se o disco principal morrer, o
conteúdo é recuperável com integridade provada.

Escolha da amostra: o objeto MAIS RECENTE até AMOSTRA_MB (pequeno o bastante
pra não baixar o acervo, real o bastante pra não ser objeto de teste). Lê o
blob DOIS vezes — do Garage e do espelho — e recalcula sha256 das duas.

NÃO APAGA NADA. Apagar um objeto real para "provar o restore" põe o acervo
num bug do próprio teste; a prova equivalente é integridade confirmada nos
dois lados (original + espelho).
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
from pathlib import Path

import boto3
from sqlalchemy import create_engine, text

log = logging.getLogger("lakecore.drill-objeto")
_BLOCO = 1 << 20


def _sha_conteudo_alfabeto() -> str:
    return "0123456789abcdef"


def escolher_amostra(engine, bucket: str, limite_mb: int) -> tuple[str, int] | None:
    """Objeto mais recente dentro do limite de tamanho (objeto real, não teste)."""
    limite = limite_mb << 20
    with engine.connect() as conn:
        linha = conn.execute(
            text(
                "select key, size_bytes from objects "
                "where bucket = :b and size_bytes > 0 and size_bytes <= :limite "
                "and origem not like 'teste%' and origem not like 'verific%' "
                "order by criado_em desc limit 1"
            ),
            {"b": bucket, "limite": limite},
        ).first()
    return (linha[0], linha[1]) if linha else None


def _sha_do_get(cliente, bucket: str, chave: str) -> tuple[str, int]:
    resp = cliente.get_object(Bucket=bucket, Key=chave)
    digest = hashlib.sha256()
    total = 0
    try:
        for bloco in resp["Body"].iter_chunks(_BLOCO):
            digest.update(bloco)
            total += len(bloco)
    finally:
        resp["Body"].close()
    return digest.hexdigest(), total


def _sha_do_arquivo(caminho: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with caminho.open("rb") as fh:
        for bloco in iter(lambda: fh.read(_BLOCO), b""):
            digest.update(bloco)
            total += len(bloco)
    return digest.hexdigest(), total


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    faltando = [
        n for n in (
            "S3_ENDPOINT", "S3_ACCESS_KEY", "S3_SECRET_KEY",
            "LAKECORE_DATABASE_URL", "ESPELHO_DIR",
        ) if not os.environ.get(n)
    ]
    if faltando:
        log.error("variáveis ausentes: %s", ", ".join(faltando))
        return 2

    bucket = os.environ.get("S3_BUCKET", "raw")
    espelho = Path(os.environ["ESPELHO_DIR"])
    cliente = boto3.client(
        "s3",
        endpoint_url=os.environ["S3_ENDPOINT"],
        aws_access_key_id=os.environ["S3_ACCESS_KEY"],
        aws_secret_access_key=os.environ["S3_SECRET_KEY"],
        region_name=os.environ.get("S3_REGION", "garage"),
    )
    engine = create_engine(os.environ["LAKECORE_DATABASE_URL"], future=True)

    amostra = escolher_amostra(engine, bucket, int(os.environ.get("AMOSTRA_MB", "50")))
    if not amostra:
        log.error("nenhum objeto elegível (acervo vazio ou todo teste?)")
        return 2
    chave, tamanho = amostra
    sha_chave = chave.rsplit("/", 1)[-1]
    log.info("amostra: %s (%d bytes)", chave, tamanho)

    # 1. íntegro no Garage AGORA?
    sha_garage, n_garage = _sha_do_get(cliente, bucket, chave)
    ok_garage = sha_garage == sha_chave and n_garage == tamanho
    log.info("garage: sha=%s… bytes=%d → %s", sha_garage[:12], n_garage,
             "OK" if ok_garage else "DIVERGE")

    # 2. a cópia do espelho existe e bate?
    caminho_espelho = espelho / chave
    if not caminho_espelho.is_file():
        log.error("espelho não tem a cópia: %s", caminho_espelho)
        return 1
    sha_espelho, n_espelho = _sha_do_arquivo(caminho_espelho)
    ok_espelho = sha_espelho == sha_chave and n_espelho == tamanho
    log.info("espelho: sha=%s… bytes=%d → %s", sha_espelho[:12], n_espelho,
             "OK" if ok_espelho else "DIVERGE")

    engine.dispose()
    if ok_garage and ok_espelho:
        log.info(
            "DRILL DE OBJETO: PASSOU — %s íntegro no Garage e recuperável do "
            "espelho com o mesmo sha256 (%s…)", chave, sha_chave[:12],
        )
        return 0
    log.error("DRILL DE OBJETO: FALHOU — ver logs acima")
    return 1


if __name__ == "__main__":
    sys.exit(main())