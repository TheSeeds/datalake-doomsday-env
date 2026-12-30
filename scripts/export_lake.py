"""Export-lake — a porta de saída do acervo (Onda 8, item 5).

Produz, num diretório de disco externo, o acervo inteiro em formatos que
qualquer pessoa lê sem Garage, sem Kubernetes, sem este projeto:

  catalogo/
    objects.parquet   catálogo completo (DuckDB/pandas leem)
    objects.sqlite    cópia em SQLite (qualquer cliente SQL abre)
    objects.csv       CSV de última instância (abre até num editor)
    MANIFESTO.json    o que é isto, contagens, como achar um arquivo
  objetos/
    raw/{origem}/{tipo}/{data}/{sha256}   os blobs, bytes exatos
  LEIA-ME.txt          20 linhas: como achar um arquivo pelo sha256

O catálogo em 3 formatos é deliberado: Parquet para análise, SQLite para
consulta comum, CSV para o dia em que nem isso existir. O custo é pequeno
(33 mil linhas ≈ poucos MB) e a independência é o objetivo.

Idempotente: objetos já exportados (mesmo tamanho) são pulados; catálogo é
reescrito de cada vez (é pequeno e é a fonte da verdade).
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import os
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

import boto3
from sqlalchemy import create_engine, text

log = logging.getLogger("lakecore.export-lake")

_BLOCO = 1 << 20

#: Colunas do catálogo que viajam no export (ordem fixa = diffs estáveis).
COLUNAS = [
    "sha256", "bucket", "key", "size_bytes", "content_type",
    "origem", "tipo", "coletado_em", "criado_em", "status", "metadados",
]


def _linhas(engine) -> list[dict]:
    with engine.connect() as conn:
        resultado = conn.execute(
            text(f"select {', '.join(COLUNAS)} from objects order by criado_em")
        )
        colunas = list(resultado.keys())
        return [dict(zip(colunas, linha)) for linha in resultado.fetchall()]


def _exportar_parquet(engine, catalogo: Path) -> str | None:
    """Parquet via o módulo da 5.2 (se o duckdb estiver disponível)."""
    try:
        from lakecore.export import exportar
        resultado = exportar(engine, catalogo)
        return f"parquet: {resultado.bytes_totais} bytes em {len(resultado.caminhos)} arquivo(s)"
    except Exception as exc:  # noqa: BLE001
        log.warning("Parquet não exportado (%s) — CSV e SQLite cobrem", type(exc).__name__)
        return None


def _exportar_objetos(cliente, bucket: str, objetos: Path, linhas: list[dict]) -> tuple[int, int]:
    """Baixa cada objeto para objetos/<key> (o nome da folha é o sha256).

    Já exportado (mesmo tamanho) = pulado. O sha256 da cópia é conferido
    contra a chave — a cópia da porta de saída sai verificada.
    """
    feitos = pulados = 0
    for linha in linhas:
        chave = linha["key"]
        destino = objetos / chave
        esperado = linha["sha256"]
        tamanho = linha["size_bytes"]
        if destino.is_file() and destino.stat().st_size == tamanho:
            pulados += 1
            continue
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
        if total != tamanho or (len(esperado) == 64 and digest.hexdigest() != esperado):
            destino.unlink(missing_ok=True)  # cópia corrupta não finge export
            raise RuntimeError(f"integridade falhou em {chave}")
        feitos += 1
    return feitos, pulados


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    destino = Path(os.environ.get("EXPORT_DIR", "/saida"))
    if not destino.is_dir():
        log.error("diretório de saída não existe: %s", destino)
        return 2

    engine = create_engine(os.environ["LAKECORE_DATABASE_URL"], future=True)
    cliente = boto3.client(
        "s3",
        endpoint_url=os.environ["S3_ENDPOINT"],
        aws_access_key_id=os.environ["S3_ACCESS_KEY"],
        aws_secret_access_key=os.environ["S3_SECRET_KEY"],
        region_name=os.environ.get("S3_REGION", "garage"),
    )
    bucket = os.environ.get("S3_BUCKET", "raw")

    linhas = _linhas(engine)
    log.info("catálogo: %d linhas", len(linhas))

    catalogo = destino / "catalogo"
    objetos = destino / "objetos"
    # CSV + SQLite primeiro (rápidos, sem dependência): a porta de saída não
    # pode ficar refém do Parquet. O Parquet é bônus no fim — se ele falhar
    # ou demorar, o export já cumpriu o contrato.
    _escrever_catalogo_sqlite_csv(linhas, catalogo)
    log.info("catálogo: CSV + SQLite escritos")

    feitos, pulados = _exportar_objetos(cliente, bucket, objetos, linhas)
    log.info("objetos: %d exportados, %d já estavam", feitos, pulados)

    nota_parquet = _exportar_parquet(engine, catalogo)

    manifesto = {
        "o_que_e": "Export completo do datalake-doomsday: catálogo + objetos",
        "quando": datetime.now(tz=UTC).isoformat(),
        "objetos": len(linhas),
        "bytes": sum(linha["size_bytes"] for linha in linhas),
        "como_achar_arquivo": (
            "O nome do arquivo dentro de objetos/ É o sha256 do conteúdo. "
            "Procure no catalogo/objects.csv (coluna sha256) a linha desejada; "
            "o caminho na coluna key indica a pasta dentro de objetos/."
        ),
        "formatos_do_catalogo": ["csv", "sqlite"] + (["parquet"] if nota_parquet else []),
        "parquet": nota_parquet,
        "origens": sorted({linha["origem"] for linha in linhas}),
    }
    (destino / "catalogo" / "MANIFESTO.json").write_text(
        json.dumps(manifesto, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (destino / "LEIA-ME.txt").write_text(
        LEIA_ME.format(data=manifesto["quando"][:10], objetos=manifesto["objetos"]),
        encoding="utf-8",
    )
    log.info("export completo: %s", destino)
    engine.dispose()
    return 0


def _escrever_catalogo_sqlite_csv(linhas: list[dict], catalogo: Path) -> None:
    """CSV + SQLite (o Parquet é opcional e vem à parte)."""
    catalogo.mkdir(parents=True, exist_ok=True)
    with (catalogo / "objects.csv").open("w", newline="", encoding="utf-8") as fh:
        escritor = csv.DictWriter(fh, fieldnames=COLUNAS)
        escritor.writeheader()
        for linha in linhas:
            saida = dict(linha)
            saida["metadados"] = json.dumps(linha["metadados"], ensure_ascii=False)
            escritor.writerow(saida)

    db = sqlite3.connect(catalogo / "objects.sqlite")
    db.execute(
        "create table if not exists objects ("
        "sha256 text primary key, bucket text, key text, size_bytes integer, "
        "content_type text, origem text, tipo text, coletado_em text, "
        "criado_em text, status text, metadados text)"
    )
    db.executemany(
        f"insert or replace into objects ({', '.join(COLUNAS)}) "
        f"values ({', '.join('?' * len(COLUNAS))})",
        [
            (
                linha["sha256"], linha["bucket"], linha["key"], linha["size_bytes"],
                linha["content_type"], linha["origem"], linha["tipo"],
                str(linha["coletado_em"]), str(linha["criado_em"]), linha["status"],
                json.dumps(linha["metadados"], ensure_ascii=False),
            )
            for linha in linhas
        ],
    )
    db.commit()
    db.close()


LEIA_ME = """Lake datalake-doomsday — export completo ({data})

Este diretório É o acervo, legível sem o projeto original:
  catalogo/objects.csv      o catálogo inteiro, abre em qualquer editor
  catalogo/objects.sqlite   o catálogo em SQLite (qualquer cliente SQL)
  catalogo/MANIFESTO.json   contagens e instruções
  objetos/                  os arquivos de verdade, nos caminhos originais

COMO ACHAR UM ARQUIVO:
  1. abra catalogo/objects.csv (ou o .sqlite);
  2. ache a linha pelo conteúdo que procura (colunas origem/tipo/coletado_em);
  3. o nome do arquivo em objetos/ É o sha256 da coluna — o caminho da coluna
     'key' indica a pasta.

INTEGRIDADE: o nome de cada arquivo é o sha256 do conteúdo dele. Conferir
o arquivo é rodar `sha256sum <arquivo>` e comparar com o nome.

{objetos} objetos exportados. Este pacote não precisa do datalake-doomsday
para ser lido — essa é a intenção.
"""


if __name__ == "__main__":
    sys.exit(main())