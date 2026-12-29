"""Descarte dos órfãos de teste — remove do Garage os blobs sem linha no catálogo.

POR QUE EXISTE: o reconciliador (scripts/reconciliar.py) achou 24 órfãos —
todos payloads de teste/homologação ("nota de voz transcrita", "prova de
write-only", blobs aleatórios de 2 MB), confirmados por leitura do conteúdo
via espelho. O conteúdo foi ARQUIVADO em disco externo
(`/srv/lake/raw/auditoria/orfaos-2026-12-29/`) antes deste script existir.

DELIBERADAMENTE NÃO É AUTOMÁTICO: roda só com `--confirmado` e pede a lista
de chaves no stdin (que vem do relatório do reconciliador). O auditor que
apaga sozinho é o auditor que apaga acervo num bug dele próprio.

CREDENCIAL: a de ingest (write-only), via `kubectl exec` no pod — o job
roda com a credencial de leitura, que não pode apagar (e é isso que a torna
segura pra rodar de hora em hora).
"""

from __future__ import annotations

import sys

import boto3


def main() -> int:
    if "--confirmado" not in sys.argv:
        print("uso: descartar_orfaos.py --confirmado < lista_de_chaves.txt")
        print("     (sem --confirmado não faz nada — apagar é decisão humana)")
        return 2

    faltando = [
        n for n in ("S3_ENDPOINT", "S3_ACCESS_KEY", "S3_SECRET_KEY")
        if not __import__("os").environ.get(n)
    ]
    if faltando:
        print(f"variáveis ausentes: {', '.join(faltando)}", file=sys.stderr)
        return 2

    chaves = [linha.strip() for linha in sys.stdin if linha.strip()]
    if not chaves:
        print("nenhuma chave recebida no stdin — nada a fazer")
        return 0

    cliente = boto3.client(
        "s3",
        endpoint_url=__import__("os").environ["S3_ENDPOINT"],
        aws_access_key_id=__import__("os").environ["S3_ACCESS_KEY"],
        aws_secret_access_key=__import__("os").environ["S3_SECRET_KEY"],
        region_name=__import__("os").environ.get("S3_REGION", "garage"),
    )
    bucket = __import__("os").environ.get("S3_BUCKET", "raw")

    apagados = falhas = 0
    for chave in chaves:
        try:
            cliente.delete_object(Bucket=bucket, Key=chave)
            apagados += 1
            print(f"apagado: {chave}")
        except Exception as exc:  # noqa: BLE001 — reporta e segue
            falhas += 1
            print(f"FALHA {chave}: {type(exc).__name__}: {exc}", file=sys.stderr)

    print(f"resumo: apagados={apagados} falhas={falhas}")
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())