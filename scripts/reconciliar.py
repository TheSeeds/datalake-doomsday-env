"""Reconciliador: o acervo tem objeto sem linha? Linha sem objeto?

POR QUE EXISTE (Onda 8, item 1 do épico de auditoria): a ingestão é
`write-before-catalog` — objeto entra no Garage **antes** da linha no
Postgres. É a decisão certa (catálogo apontando pra objeto inexistente é
pior), mas o preço é conhecido: se o processo cai entre as duas operações,
fica um **órfão** — blob no `raw/` que o catálogo desconhece. E o inverso
também existe: **fantasma** — linha que aponta pra objeto que não está mais
no storage (apagado, disco perdido, restore parcial).

Em 2026-12-29 a medição real confirmou: **33.025 objetos no bucket vs
33.001 linhas no catálogo — 24 objetos sem dono**. A aposta era que já
tinha órfão; tinha.

O QUE FAZ (e o que NÃO faz):

- lista o bucket `raw/` **só de metadados** (`list_objects_v2` não baixa
  bytes — 33 mil objetos são 33 mil headers, não 12 GB);
- compara com o catálogo pelo **último segmento da chave** (que é o sha256
  do conteúdo, por construção do `layout.raw_key`);
- reporta **os dois sentidos** e devolve:
  - exit 0: espelhos batem
  - exit 3: achou divergência (reporta, **não apaga, não insere** — a decisão
    de adotar órfão ou descartar fantasma é humana; automática seria o
    reconciliador apagando acervo num bug dele próprio);

NÃO recalcula sha256 do conteúdo (isso é o scrub, item 2 — aqui só
existência, barato o suficiente pra rodar a cada hora).

Uso: ver `scripts/reconciliar.sh` (Job com credencial de leitura + Postgres).
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass, field

import boto3
from sqlalchemy import create_engine, text

from lakecore.saude import registrar

log = logging.getLogger("lakecore.reconciliar")

_BLOCO = 1 << 20


@dataclass
class Relatorio:
    """Resultado da varredura nos dois sentidos."""

    bucket: str
    objetos_no_bucket: int
    linhas_no_catalogo: int
    #: objeto no storage sem linha no catálogo
    orfaos: list[str] = field(default_factory=list)
    #: linha no catálogo sem objeto no storage
    fantasmas: list[str] = field(default_factory=list)

    @property
    def consistente(self) -> bool:
        return not self.orfaos and not self.fantasmas

    def resumo(self) -> str:
        linhas = [
            f"bucket={self.bucket} objetos={self.objetos_no_bucket} "
            f"linhas={self.linhas_no_catalogo}"
        ]
        if self.consistente:
            linhas.append("CONSISTENTE: catálogo e storage batem")
        else:
            linhas.append(f"ÓRFÃOS (objeto sem linha): {len(self.orfaos)}")
            linhas.extend(f"  órfão {k}" for k in self.orfaos[:20])
            if len(self.orfaos) > 20:
                linhas.append(f"  … e mais {len(self.orfaos) - 20}")
            linhas.append(f"FANTASMAS (linha sem objeto): {len(self.fantasmas)}")
            linhas.extend(f"  fantasma {k}" for k in self.fantasmas[:20])
            if len(self.fantasmas) > 20:
                linhas.append(f"  … e mais {len(self.fantasmas) - 20}")
        return "\n".join(linhas)


def _sha_da_chave(chave: str) -> str:
    """A chave termina no sha256 do conteúdo (`layout.raw_key`)."""
    return chave.rsplit("/", 1)[-1]


def _listar_bucket(cliente, bucket: str) -> dict[str, int]:
    """{sha256_da_chave: tamanho} de todo o bucket — só metadados."""
    paginador = cliente.get_paginator("list_objects_v2")
    saida: dict[str, int] = {}
    for pagina in paginador.paginate(Bucket=bucket):
        for obj in pagina.get("Contents", []):
            saida[_sha_da_chave(obj["Key"])] = obj["Size"]
    return saida


def _sha_do_catalogo(engine) -> set[str]:
    """sha256 de todas as linhas — 1 coluna, 33 mil linhas é barato."""
    with engine.connect() as conn:
        linhas = conn.execute(text("select sha256 from objects")).fetchall()
    return {linha[0] for linha in linhas}


def reconciliar(cliente, engine, bucket: str = "raw") -> Relatorio:
    """Compara storage × catálogo, nos dois sentidos. Só lê."""
    no_bucket = _listar_bucket(cliente, bucket)
    no_catalogo = _sha_do_catalogo(engine)

    orfaos = sorted(set(no_bucket) - no_catalogo)
    fantasmas = sorted(no_catalogo - set(no_bucket))
    return Relatorio(
        bucket=bucket,
        objetos_no_bucket=len(no_bucket),
        linhas_no_catalogo=len(no_catalogo),
        orfaos=orfaos,
        fantasmas=fantasmas,
    )


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    faltando = [
        nome
        for nome in (
            "S3_ENDPOINT", "S3_ACCESS_KEY", "S3_SECRET_KEY", "LAKECORE_DATABASE_URL",
        )
        if not os.environ.get(nome)
    ]
    if faltando:
        log.error("variáveis ausentes: %s", ", ".join(faltando))
        return 2

    cliente = boto3.client(
        "s3",
        endpoint_url=os.environ["S3_ENDPOINT"],
        aws_access_key_id=os.environ["S3_ACCESS_KEY"],
        aws_secret_access_key=os.environ["S3_SECRET_KEY"],
        region_name=os.environ.get("S3_REGION", "garage"),
    )
    engine = create_engine(os.environ["LAKECORE_DATABASE_URL"], future=True)
    relatorio = reconciliar(cliente, engine, os.environ.get("S3_BUCKET", "raw"))
    engine.dispose()

    saida = relatorio.resumo()
    print(saida)
    log.info("fim da varredura")

    try:
        registrar(
            engine,
            "reconciliador",
            sucesso=relatorio.consistente,
            detalhe=(
                f"{relatorio.objetos_no_bucket} objetos vs {relatorio.linhas_no_catalogo} linhas"
                + (f" · {len(relatorio.orfaos)} órfãos" if relatorio.orfaos else "")
                + (f" · {len(relatorio.fantasmas)} fantasmas" if relatorio.fantasmas else "")
            ),
        )
    except Exception as exc:  # noqa: BLE001 — saúde não derruba a auditoria
        log.warning("não registrei sinal reconciliador: %s", exc)

    if relatorio.consistente:
        return 0
    # 3 = divergência encontrada (2 = erro de configuração, 1 = reservado)
    return 3


if __name__ == "__main__":
    sys.exit(main())