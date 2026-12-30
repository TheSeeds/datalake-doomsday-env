#!/usr/bin/env bash
# ============================================================================
# export-lake.sh — a PORTA DE SAÍDA do lake (Onda 8, item 5 do épico).
#
# POR QUE EXISTE: projeto de preservação sem porta de saída é armadilha. Se o
# projeto morrer (ou o Garage, ou o MicroK8s, ou eu), o acervo precisa ser
# legível por qualquer pessoa com um computador comum — sem cluster, sem
# Garage, sem mim.
#
# O QUE PRODUZ (num diretório de saída):
#   catalogo/
#     objects.parquet      # catálogo completo (DuckDB/Python/pandas leem)
#     objects.sqlite       # cópia em SQLite (abre com qualquer cliente)
#     objects.csv          # CSV de última instância (abre até num editor)
#     MANIFESTO.json       # como ler tudo isto
#   objetos/               # os blobs em pastas por origem/tipo/data, com o
#                          # NOME do arquivo = sha256 (identidade preservada)
#   LEIA-ME.txt            # 20 linhas: o que é isto e como achar um arquivo
#
# TUDO SEM GARAGE, SEM K8S, SEM MIM: quem recebe o diretório tem catálogo
# (3 formatos) + os arquivos de verdade + instruções.
#
# Uso: ./scripts/export-lake.sh /caminho/do/destino
#      (o destino deve estar num disco externo — NVMe é temporário, regra)
# ============================================================================
set -euo pipefail

KUBECTL="${KUBECTL:-microk8s kubectl}"
NS="lake-data"
JOB="export-lake"
IMAGEM="localhost:32000/lakecore-ingest:1.1.4"

DESTINO="${1:?uso: export-lake.sh <destino-no-disco-externo>}"

case "${DESTINO}" in
  /srv/lake/raw*|/run/media/cflb/drop*) : ;;  # discos externos: ok
  *) echo "ERRO: destino deve estar num disco externo (/srv/lake/raw ou /run/media/cflb/drop)" >&2; exit 2 ;;
esac

if ! findmnt /run/media/cflb/drop >/dev/null 2>&1 && [[ "${DESTINO}" == /run/media/* ]]; then
  echo "ERRO: disco drop não montado" >&2
  exit 2
fi

cd "$(dirname "$0")/.."

${KUBECTL} -n "${NS}" create configmap export-lake-script \
  --from-file=export_lake.py=scripts/export_lake.py \
  --dry-run=client -o yaml | ${KUBECTL} apply -f -

${KUBECTL} -n "${NS}" delete job "${JOB}" --ignore-not-found

# Job com credencial de LEITURA (s3-verify) + Postgres (catálogo), escrevendo
# no disco externo via hostPath. O diretório precisa ser gravável por uid
# 10001 (ajustado no host antes).
${KUBECTL} apply -n "${NS}" -f - <<'JOBEOF'
apiVersion: batch/v1
kind: Job
metadata:
  name: export-lake
  namespace: lake-data
spec:
  backoffLimit: 0
  activeDeadlineSeconds: 7200
  template:
    metadata:
      labels:
        app.kubernetes.io/name: export-lake
    spec:
      restartPolicy: Never
      containers:
        - name: export
          image: localhost:32000/lakecore-ingest:1.1.4
          imagePullPolicy: IfNotPresent
          command: ["python", "/scripts/export_lake.py", "--destino", "/saida"]
          env:
            - name: POSTGRES_USER
              valueFrom:
                secretKeyRef:
                  name: lakecore-db-secret
                  key: POSTGRES_USER
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: lakecore-db-secret
                  key: POSTGRES_PASSWORD
            - name: POSTGRES_DB
              valueFrom:
                secretKeyRef:
                  name: lakecore-db-secret
                  key: POSTGRES_DB
            - name: LAKECORE_DATABASE_URL
              value: "postgresql+psycopg://$(POSTGRES_USER):$(POSTGRES_PASSWORD)@postgresql:5432/$(POSTGRES_DB)"
            - name: S3_ENDPOINT
              value: "http://garage:3900"
            - name: S3_REGION
              value: "garage"
            - name: S3_BUCKET
              value: "raw"
            - name: S3_ACCESS_KEY
              valueFrom:
                secretKeyRef:
                  name: lakecore-s3-verify
                  key: S3_ACCESS_KEY
            - name: S3_SECRET_KEY
              valueFrom:
                secretKeyRef:
                  name: lakecore-s3-verify
                  key: S3_SECRET_KEY
          resources:
            requests: {cpu: 100m, memory: 256Mi}
            limits: {memory: 512Mi}
          volumeMounts:
            - name: script
              mountPath: /scripts
              readOnly: true
            - name: tmp
              mountPath: /tmp
            - name: saida
              mountPath: /saida
      volumes:
        - name: script
          configMap:
            name: export-lake-script
        - name: tmp
          emptyDir:
            sizeLimit: 64Mi
        - name: saida
          hostPath:
            path: /srv/lake/raw/export-lake
            type: Directory
      restartPolicy: Never
JOBEOF

echo "Job export-lake lançado (pode levar — 33k objetos, 12 GB)…"
for _ in $(seq 1 1440); do
  fase="$(${KUBECTL} -n "${NS}" get job "${JOB}" -o jsonpath='{.status.conditions[?(@.type=="Complete")].status}' 2>/dev/null || true)"
  [ "${fase}" = "True" ] && break
  sleep 5
done
POD="$(${KUBECTL} -n "${NS}" get pods -l job-name="${JOB}" -o jsonpath='{.items[0].metadata.name}')"
${KUBECTL} -n "${NS}" logs "${POD}" | tail -15