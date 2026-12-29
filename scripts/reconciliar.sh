#!/usr/bin/env bash
# Reconciliador órfão/fantasma (Onda 8, item 1 do épico de auditoria).
#
# O QUE FAZ: lança o Job `reconciliar` que compara o bucket raw/ (só
# metadados, sem baixar bytes) com o catálogo, nos dois sentidos, e reporta.
# **NÃO apaga, NÃO insere** — a decisão de adotar órfão ou descartar fantasma
# é humana (automática seria o auditor apagando acervo num bug dele próprio).
#
# CREDENCIAL: lakecore-s3-verify (leitura) + LAKECORE_DATABASE_URL do próprio
# pod do ingest (o Postgres aceita leitura da credencial de ingest — é SELECT).
#
# SAÍDA: exit 0 = consistente · exit 3 = divergência encontrada (o CronJob
# registra; o painel não precisa saber disso — é auditoria operacional).
#
# Uso: ./scripts/reconciliar.sh [--agora | --cron]
set -euo pipefail

KUBECTL="${KUBECTL:-microk8s kubectl}"
NS="lake-data"
JOB="reconciliar"
IMAGEM="localhost:32000/lakecore-ingest:1.1.3"

cd "$(dirname "$0")/.."

if ! ${KUBECTL} -n "${NS}" get secret lakecore-s3-verify >/dev/null 2>&1; then
  echo "ERRO: secret lakecore-s3-verify ausente (bootstrap-s3.sh cria)" >&2
  exit 2
fi

${KUBECTL} -n "${NS}" create configmap reconciliar-script \
  --from-file=reconciliar.py=scripts/reconciliar.py \
  --dry-run=client -o yaml | ${KUBECTL} apply -f -

if [[ "${1:---agora}" == "--cron" ]]; then
  # Agendado: roda de hora em hora, reporta no log do pod.
  ${KUBECTL} -n "${NS}" apply -f - <<CRONEOF
apiVersion: batch/v1
kind: CronJob
metadata:
  name: reconciliar
  namespace: lake-data
spec:
  schedule: "17 * * * *"
  concurrencyPolicy: Forbid
  jobTemplate:
    spec:
      template:
        spec:
          restartPolicy: Never
          containers:
            - name: reconciliar
              image: localhost:32000/lakecore-ingest:1.1.3
              imagePullPolicy: IfNotPresent
              command: ["python", "/scripts/reconciliar.py"]
              env:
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
              resources:
                requests: {cpu: 50m, memory: 256Mi}
                limits: {memory: 512Mi}
          restartPolicy: Never
CRONEOF
  echo "CronJob reconciliar criado (hora em hora, :17)."
  exit 0
fi

${KUBECTL} -n "${NS}" delete job "reconciliar" --ignore-not-found
# Heredoc COM aspas: sem isso o shell expande $(POSTGRES_USER) como comando.
${KUBECTL} apply -n "${NS}" -f - <<"JOBEOF"
apiVersion: batch/v1
kind: Job
metadata:
  name: reconciliar
  namespace: lake-data
  labels:
    app.kubernetes.io/name: reconciliar
spec:
  backoffLimit: 0
  activeDeadlineSeconds: 900
  template:
    metadata:
      labels:
        app.kubernetes.io/name: reconciliar
    spec:
      restartPolicy: Never
      containers:
        - name: reconciliar
          image: localhost:32000/lakecore-ingest:1.1.3
          imagePullPolicy: IfNotPresent
          command: ["python", "/scripts/reconciliar.py"]
          env:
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
          resources:
            requests: {cpu: 50m, memory: 256Mi}
            limits: {memory: 512Mi}
          volumeMounts:
            - name: script
              mountPath: /scripts
              readOnly: true
      volumes:
        - name: script
          configMap:
            name: reconciliar-script
      restartPolicy: Never
JOBEOF

echo "Job reconciliar lançado…"
# Polling (kubectl wait falha silenciosa no microk8s 1.31 — medido 29/12).
for _ in $(seq 1 60); do
  fase="$(${KUBECTL} -n "${NS}" get job "${JOB}" -o jsonpath='{.status.conditions[?(@.type=="Complete")].status}' 2>/dev/null || true)"
  [ "${fase}" = "True" ] && break
  sleep 5
done
POD="$(${KUBECTL} -n "${NS}" get pods -l job-name="reconciliar" -o jsonpath='{.items[0].metadata.name}')"
${KUBECTL} -n "${NS}" logs "${POD}"