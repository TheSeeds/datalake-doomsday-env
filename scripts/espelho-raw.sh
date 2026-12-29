#!/usr/bin/env bash
# Espelho do bucket raw/ no disco externo `drop` (a cópia do 3-2-1).
#
# O QUE FAZ:
#   1. atualiza o ConfigMap `espelho-raw-script` com scripts/espelho_raw.py
#   2. lança o Job `espelho-raw` (imagem lakecore-ingest, credencial de
#      LEITURA lakecore-s3-verify, disco drop montado via hostPath)
#   3. espera e mostra o resumo
#
# PRÉ-REQUISITO: o disco Drop montado em /run/media/cflb/drop com o diretório
# lake-espelho-raw criado. Disco fora = Job falha alto (sem falso verde).
#
# Uso: ./scripts/espelho-raw.sh [--apagar-job]
set -euo pipefail

KUBECTL="${KUBECTL:-microk8s kubectl}"
NS="lake-data"
JOB="espelho-raw"
IMAGEM="${IMAGEM:-localhost:32000/lakecore-ingest:1.1.4}"

cd "$(dirname "$0")/.."

if [[ "${1:-}" == "--apagar-job" ]]; then
  ${KUBECTL} -n "${NS}" delete job "${JOB}" --ignore-not-found
  exit 0
fi

if ! findmnt "/run/media/cflb/drop" >/dev/null 2>&1; then
  echo "ERRO: disco Drop não está montado em /run/media/cflb/drop" >&2
  exit 2
fi

# ConfigMap com o script (arquivo do repo, sem segredo nenhum).
${KUBECTL} -n "${NS}" create configmap espelho-raw-script \
  --from-file=espelho_raw.py=scripts/espelho_raw.py \
  --dry-run=client -o yaml | ${KUBECTL} apply -f -

${KUBECTL} -n "${NS}" delete job "${JOB}" --ignore-not-found

# O disco é exFAT montado pelo udisks (owner uid 1000): o Job roda como 1000,
# não como o 10001 do ingest — exFAT não distingue usuário, o dono do mount é
# quem escreve.
${KUBECTL} apply -n "${NS}" -f - <<'JOBEOF'
apiVersion: batch/v1
kind: Job
metadata:
  name: espelho-raw
  namespace: lake-data
  labels:
    app.kubernetes.io/name: espelho-raw
spec:
  backoffLimit: 0
  activeDeadlineSeconds: 3600
  template:
    metadata:
      labels:
        app.kubernetes.io/name: espelho-raw
    spec:
      restartPolicy: Never
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        runAsGroup: 1000
        fsGroup: 1000
      containers:
        - name: espelho
          image: localhost:32000/lakecore-ingest:1.1.4
          imagePullPolicy: IfNotPresent
          command: ["python", "/scripts/espelho_raw.py"]
          env:
            - name: S3_ENDPOINT
              value: "http://garage:3900"
            - name: S3_REGION
              value: "garage"
            - name: S3_BUCKET
              value: "raw"
            - name: ESPELHO_DIR
              value: "/espelho"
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
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          volumeMounts:
            - name: script
              mountPath: /scripts
              readOnly: true
            - name: tmp
              mountPath: /tmp
            - name: espelho
              mountPath: /espelho
      volumes:
        - name: script
          configMap:
            name: espelho-raw-script
        - name: tmp
          emptyDir:
            sizeLimit: 64Mi
        - name: espelho
          hostPath:
            path: /run/media/cflb/drop/lake-espelho-raw
            type: Directory
JOBEOF

echo "Job ${JOB} lançado. Acompanhando…"
# Polling (kubectl wait falha silenciosa no microk8s 1.31 — medido 29/12).
for _ in $(seq 1 360); do
  fase="$(${KUBECTL} -n "${NS}" get job "${JOB}" -o jsonpath='{.status.conditions[?(@.type=="Complete")].status}' 2>/dev/null || true)"
  [ "${fase}" = "True" ] && break
  sleep 5
done
POD="$(${KUBECTL} -n "${NS}" get pods -l job-name="${JOB}" -o jsonpath='{.items[0].metadata.name}')"
${KUBECTL} -n "${NS}" logs "${POD}" | tail -8