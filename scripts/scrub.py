"""Scrub de integridade — o detector de bit rot (Onda 8, item 2).

POR QUE EXISTE: o sha256 é conferido na ENTRADA (`ingestion.py`) e nunca
mais. Um bit virado por firmware, cabo ou cosmica raio em 2028 passa
silencioso — e num projeto chamado doomsday, apodrecimento silencioso é o
inimigo número um. O espelho verifica na cópia; o scrub verifica o ACERVO
no Garage, periodicamente.

DESIGN (decisão do maintainer): amostrado — 5% do acervo por execução
diária, ciclo completo em ~20 dias. Amostra DETERMINÍSTICA por dia (hash
do sha256 % 20 == dia do ciclo): sem estado entre execuções, e cada objeto
é visitado 1x por ciclo sem depender de "última verificação" no banco.

O QUE FAZ:
- pega a amostra do dia direto da listagem do bucket (só metadados);
- lê o CONTEÚDO de cada objeto amostrado e recalcula o sha256;
- compara com a chave (que É o hash por construção);
- reporta divergência como **SUSPEITO** — **não apaga, não reingere, não
  "repara"**: num lake de preservação, apagar a cópia "corrupta" antes de
  entender a divergência destruiria a única evidência. Quem decide é humano.

O QUE NÃO FAZ: não escreve no catálogo (o status de suspeito fica no log e
no relatório em disco); tocar o catálogo de acervo é decisão separada.

Uso: scripts/scrub.sh [--apply]  (Job diário às 05:47)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import boto3
from sqlalchemy import create_engine

log = logging.getLogger("lakecore.scrub")

_BLOCO = 1 << 20
#: 20 dias de ciclo (5% por dia ≈ 1/20).
CICLO_DIAS = 20


def _cliente_s3():
    faltando = [
        n for n in ("S3_ENDPOINT", "S3_ACCESS_KEY", "S3_SECRET_KEY")
        if not os.environ.get(n)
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


def _listar(cliente, bucket: str) -> list[tuple[str, int]]:
    paginador = cliente.get_paginator("list_objects_v2")
    saida: list[tuple[str, int]] = []
    for pagina in paginador.paginate(Bucket=bucket):
        for obj in pagina.get("Contents", []):
            saida.append((obj["Key"], obj["Size"]))
    return saida


def _amostra_do_dia(objetos: list[tuple[str, int]], hoje_utc: datetime) -> list[str]:
    """Objetos do dia do ciclo — determinístico: sha % 20 == dia_mod_ciclo."""
    alvo = (hoje_utc.toordinal()) % CICLO_DIAS
    return [
        chave
        for chave, _ in objetos
        if int(chave.rsplit("/", 1)[-1][:16], 16) % CICLO_DIAS == alvo
    ]


def _sha_get(cliente, bucket: str, chave: str) -> tuple[str, int]:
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


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cliente = _cliente_s3()
    bucket = os.environ.get("S3_BUCKET", "raw")
    relatorio_dir = Path(os.environ.get("SCRUB_DIR", "/scrub"))

    objetos = _listar(cliente, bucket)
    amostra = _amostra_do_dia(objetos, datetime.now(tz=UTC))
    log.info("acervo=%d · amostra de hoje=%d (ciclo %d dias)", len(objetos), len(amostra), CICLO_DIAS)

    verificados = suspeitos = 0
    achados: list[dict[str, str]] = []
    for chave in amostra:
        sha_esperado = chave.rsplit("/", 1)[-1]
        try:
            sha_lido, total = _sha_get(cliente, bucket, chave)
        except Exception as exc:  # noqa: BLE001 — erro de leitura é suspeita também
            suspeitos += 1
            achados.append({"key": chave, "susppeito": f"leitura: {type(exc).__name__}: {exc}"[:150]})
            continue
        verificados += 1
        if sha_lido != sha_esperado:
            suspeitos += 1
            achados.append({
                "key": chave,
                "sha_esperado": sha_esperado,
                "sha_lido": sha_lido,
                "bytes": total,
            })
            log.warning("SUSPEITO %s (lido %s… ≠ chave %s…)", chave, sha_lido[:12], sha_esperado[:12])

    relatorio = {
        "quando": datetime.now(tz=UTC).isoformat(),
        "acervo": len(objetos),
        "amostra_do_dia": len(amostra),
        "verificados_ok": verificados,
        "suspeitos": suspeitos,
        "achados": achados,
        "acao": "NENHUMA (scrub só reporta; correção é decisão humana)",
    }
    destino = relatorio_dir / f"scrub-{datetime.now(tz=UTC):%Y-%m-%d}.json"
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(relatorio, indent=2, ensure_ascii=False), encoding="utf-8")
    log.info("resumo: verificados=%d suspeitos=%d → %s", verificados, suspeitos, destino)

    # Sinal no catálogo (mesma fonte do /frescor e do painel): o painel mostra
    # o estado da auditoria sem ler kubectl. Silencioso se o Postgres falhar —
    # o relatório em disco já é a fonte primária.
    url = os.environ.get("LAKECORE_DATABASE_URL")
    if url:
        try:
            from lakecore.saude import registrar
            registrar(
                create_engine(url, future=True),
                "scrub",
                sucesso=suspeitos == 0,
                detalhe=f"{verificados}/{len(amostra)} verificados, {suspeitos} suspeitos",
            )
        except Exception as exc:  # noqa: BLE001 — saúde não derruba o scrub
            log.warning("não registrei sinal scrub: %s", exc)

    return 1 if suspeitos else 0


if __name__ == "__main__":
    sys.exit(main())