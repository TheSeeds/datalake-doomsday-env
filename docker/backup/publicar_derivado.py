#!/usr/bin/env python3
"""Publica os Parquets do catálogo em `backup/derived/` no Garage.

POR QUE EM `backup/derived/` E NÃO EM `derived/`:

o layout do lake reserva `raw/` para o insubstituível e `derived/` para o que se
reconstrói (ADR-005). Mas a chave de escrita do papel `verify` só alcança o
bucket `backup/` — e é de propósito: quem publica derivado não deve poder
escrever ao lado do dado bruto.

Enquanto o derivado morar em `backup/derived/`, a regra "um papel, um prefixo"
continua valendo. Quando houver uma chave própria para `derived/`, este script
muda o prefixo — e o teste `test_publicar_usa_prefixo_declarado` avisa se alguém
mudar o bucket em vez do prefixo.

O derivado **não é backup**: se ele desaparecer, roda de novo a partir do
catálogo. Por isso não há retenção nem versionamento aqui.

FALHA ALTO: se o upload não completar, o exit é != 0. Um derivado que existe só
em `/tmp` não serve a ninguém.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import boto3
from botocore.exceptions import BotoCoreError, ClientError

log = logging.getLogger("publicar_derivado")

#: Prefixo declarado uma vez. Ver o comentário do módulo.
PREFIXO_DERIVADO = "derived"

#: O bucket continua sendo `backup` porque é o único com escrita para esta chave.
BUCKET = "backup"


def _exigir(*nomes: str) -> str:
    for nome in nomes:
        valor = os.environ.get(nome)
        if valor:
            return valor
    raise RuntimeError(
        f"nenhuma destas variáveis de ambiente está definida: {', '.join(nomes)}"
    )


def chave_destino(nome_arquivo: str, prefixo: str = PREFIXO_DERIVADO) -> str:
    """Caminho no bucket para um arquivo local.

    Separado de `main` para que o teste confira o contrato de prefixo sem rede.
    """
    return f"{prefixo.strip('/')}/{Path(nome_arquivo).name}"


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if len(argv) < 2:
        log.error("uso: publicar_derivado.py <arquivo.parquet> [arquivo2.parquet ...]")
        return 64

    arquivos = [Path(a) for a in argv[1:]]
    for arquivo in arquivos:
        if not arquivo.is_file():
            log.error("arquivo não existe: %s", arquivo)
            return 66
        if arquivo.stat().st_size == 0:
            # Parquet de 0 bytes não é derivado: é falha de escrita que passou.
            log.error("arquivo vazio, recusando publicar: %s", arquivo)
            return 65

    s3 = boto3.client(
        "s3",
        endpoint_url=_exigir("GARAGE_S3_ENDPOINT", "S3_ENDPOINT"),
        aws_access_key_id=_exigir("S3_ACCESS_KEY"),
        aws_secret_access_key=_exigir("S3_SECRET_KEY"),
        region_name=os.environ.get("S3_REGION") or "garage",
    )

    for arquivo in arquivos:
        destino = chave_destino(arquivo.name)
        try:
            s3.upload_file(str(arquivo), BUCKET, destino)
        except (ClientError, BotoCoreError) as exc:
            log.error("falha ao publicar %s em %s/%s: %s", arquivo, BUCKET, destino, exc)
            return 1
        log.info("publicado: %s/%s (%d bytes)", BUCKET, destino, arquivo.stat().st_size)

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
