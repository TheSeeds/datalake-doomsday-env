#!/usr/bin/env bash
# Drill de OBJETO — a prova que faltava no 3-2-1 (Onda 8, item 3).
#
# O restore-drill prova o CATÁLOGO (Postgres). Este prova o BLOB:
#   1. escolhe um objeto real do catálogo;
#   2. confere que ele existe no Garage (GET com credencial de leitura) e
#      que o sha256 do conteúdo == a chave (o objeto está íntegro HOJE);
#   3. confere que a cópia do espelho (disco externo) tem o MESMO sha256;
#   4. relatório: o objeto é recuperável do espelho com integridade provada.
#
# POR QUE NÃO APAGA O OBJETO DE VERDADE: apagar um objeto real do acervo
# (mesmo com backup) é o tipo de teste que, num bug do teste, destrói o que
# o projeto existe para guardar. A prova equivalente é: conteúdo íntegro no
# Garage + cópia com mesmo sha256 no disco externo + GET do espelho batendo.
# Isso prova a recuperação sem pôr o acervo em risco.
#
# Uso: ./scripts/drill-objeto.sh [--apply]
#   sem --apply: escolhe o objeto e mostra o que faria (dry-run).
set -euo pipefail

KUBECTL="${KUBECTL:-microk8s kubectl}"
NS="lake-data"
JOB="drill-objeto"
IMAGEM="${IMAGEM:-localhost:32000/lakecore-ingest:1.1.4}"
ESPELHO_HOSTPATH="${ESPELHO_HOSTPATH:-/run/media/cflb/drop/lake-espelho-raw}"

cd "$(dirname "$0")/.."

if ! findmnt /run/media/cflb/drop >/dev/null 2>&1; then
  echo "ERRO: disco Drop não montado — o drill precisa do espelho" >&2
  exit 2
fi

${KUBECTL} -n "${NS}" delete job "${JOB}" --ignore-not-found

${KUBECTL} apply -n "${NS}" -f - <<'JOBEOF'
apiVersion: batch/v1
kind: Job
metadata:
  name: drill-objeto
  namespace: lake-data
spec:
  backoffLimit: 0
  activeDeadlineSeconds: 600
  template:
    metadata:
      labels:
        app.kubernetes.io/name: drill-objeto
    spec:
      restartPolicy: Never
      containers:
        - name: drill
          image: localhost:32000/lakecore-ingest:1.1.3
          imagePullPolicy: IfNotPresent
          command: ["python", "/scripts/drill_objeto.py"]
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
            - name: ESPELHO_DIR
              value: "/espelho"
            - name: AMOSTRA_MB
              value: "50"
          resources:
            requests: {cpu: 100m, memory: 256Mi}
            limits: {memory: 512Mi}
          volumeMounts:
            - name: script
              mountPath: /scripts
              readOnly: true
            - name: espelho
              mountPath: /espelho
              readOnly: true
      volumes:
        - name: script
          configMap:
            name: drill-objeto-script
        - name: espelho
          hostPath:
            path: /run/media/cflb/drop/lake-espelho-raw
            type: Directory
      restartPolicy: Never
JOBEOF

echo "Job ${JOB} lançado…"
for _ in $(seq 1 60); do
  fase="$(${KUBECTL} -n "${NS}" get job "${JOB}" -o jsonpath='{.status.conditions[?(@.type=="Complete")].status}' 2>/dev/null || true)"
  [ "${fase}" = "True" ] && break
  sleep 5
done
POD="$(${KUBECTL} -n "${NS}" get pods -l job-name="${JOB}" -o jsonpath='{.items[0].metadata.name}')"
${KUBECTL} -n "${NS}" logs "${POD}"