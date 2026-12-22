#!/usr/bin/env python3
"""Envia um arquivo para o bucket `backup/` no Garage.

Existe porque o container não tem `mc` nem `aws` e instalar um deles custaria mais
que usar a biblioteca que a aplicação já usa.

Falha **alto**: se o upload não completar, o exit é != 0 e o Job falha. Um dump
que só existe em `/tmp` e desaparece no fim do pod não é backup.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import boto3
from botocore.exceptions import BotoCoreError, ClientError

log = logging.getLogger("upload_s3")


def _exigir(*nomes: str) -> str:
    """Lê a primeira variável de ambiente presente, entre nomes aceitos.

    Existe porque o chart injeta `GARAGE_S3_ENDPOINT` e este script lia
    `S3_ENDPOINT`: o Job falhava com `KeyError` em **100% das execuções**, e o
    erro só aparecia no log de um pod que já tinha sido apagado. Aceitar os dois
    nomes é o conserto mínimo; a divergência de nomes entre chart e script não
    pode voltar a ser fatal.
    """
    for nome in nomes:
        valor = os.environ.get(nome)
        if valor:
            return valor
    raise RuntimeError(
        f"nenhuma destas variáveis de ambiente está definida: {', '.join(nomes)}"
    )


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    if len(argv) != 3:
        print(f"uso: {argv[0]} <arquivo> <bucket/prefixo>", file=sys.stderr)
        return 64

    origem = Path(argv[1])
    destino = argv[2].strip("/")

    if not origem.is_file():
        log.error("arquivo não existe: %s", origem)
        return 66

    if origem.stat().st_size == 0:
        # Dump vazio não é backup. Falhar aqui evita a pior forma de falso
        # positivo: um arquivo de 0 bytes reportado como "backup concluído".
        log.error("arquivo vazio, recusando enviar: %s", origem)
        return 65

    bucket, _, prefixo = destino.partition("/")
    chave = f"{prefixo}/{origem.name}".lstrip("/") if prefixo else origem.name

    s3 = boto3.client(
        "s3",
        endpoint_url=_exigir("S3_ENDPOINT", "GARAGE_S3_ENDPOINT"),
        aws_access_key_id=_exigir("S3_ACCESS_KEY"),
        aws_secret_access_key=_exigir("S3_SECRET_KEY"),
        region_name=os.environ.get("S3_REGION") or "garage",
    )

    try:
        s3.upload_file(str(origem), bucket, chave)
    except (ClientError, BotoCoreError) as exc:
        log.error("falha no upload de %s para %s/%s: %s", origem, bucket, chave, exc)
        return 1

    log.info("enviado: %s/%s (%d bytes)", bucket, chave, origem.stat().st_size)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
