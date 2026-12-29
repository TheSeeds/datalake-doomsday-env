#!/usr/bin/env bash
# Scrub de integridade (Onda 8, item 2) — detector de bit rot.
#
# O QUE FAZ: cria/atualiza o CronJob `scrub` — diário às 05:47, relê ~5% do
# acervo (amostra determinística, ciclo completo em 20 dias), recalcula o
# sha256 e compara com a chave. Divergência = SUSPEITO, reportado no log e
# em /srv/lake/scrub/scrub-<data>.json. **NUNCA apaga nem "repara"** —
# correção é decisão humana (apagar a cópia corrupta antes de entender
# destruiria a única evidência).
#
# CREDENCIAL: lakecore-s3-verify (leitura) — quem verifica não escreve.
#
# LIÇÃO DE SHELL (3x nesta sessão): heredoc sem aspas expande $(VAR) no
# shell; heredoc COM aspas impede o $(bloco_pod) de expandir. Aqui os YAMLs
# saem de funções via pipe — nenhum heredoc no caminho.
#
# Uso: ./scripts/scrub.sh           # cria/atualiza o CronJob (diário 05:47)
#      ./scripts/scrub.sh --agora   # 1 execução manual (Job)
set -euo pipefail

KUBECTL="${KUBECTL:-microk8s kubectl}"
NS="lake-data"
IMAGEM="localhost:32000/lakecore-ingest:1.1.4"

cd "$(dirname "$0")/.."

# Env comum ao Job e ao CronJob (credencial de LEITURA; Postgres não é usado
# pelo scrub — ele compara contra a CHAVE, não contra o catálogo).
env_pod() {
  cat <<'PODEOF'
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
            - name: SCRUB_DIR
              value: "/scrub"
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
PODEOF
}

specs_pod() {
  cat <<PODEOF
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
            - name: scrub
              mountPath: /scrub
      volumes:
        - name: script
          configMap:
            name: scrub-script
        - name: tmp
          emptyDir:
            sizeLimit: 64Mi
        - name: scrub
          hostPath:
            path: /srv/lake/scrub
            type: DirectoryOrCreate
PODEOF
}

gerar_job() {
  cat <<JOBEOF
apiVersion: batch/v1
kind: Job
metadata:
  name: scrub-manual
  namespace: ${NS}
spec:
  backoffLimit: 0
  activeDeadlineSeconds: 1800
  template:
    metadata:
      labels:
        app.kubernetes.io/name: scrub
    spec:
      restartPolicy: Never
      containers:
        - name: scrub
          image: ${IMAGEM}
          imagePullPolicy: IfNotPresent
          command: ["python", "/scripts/scrub.py"]
$(env_pod)
$(specs_pod)
JOBEOF
}

gerar_cronjob() {
  cat <<CRONEOF
apiVersion: batch/v1
kind: CronJob
metadata:
  name: scrub
  namespace: ${NS}
spec:
  schedule: "47 5 * * *"
  concurrencyPolicy: Forbid
  successfulJobsHistoryLimit: 3
  failedJobsHistoryLimit: 3
  jobTemplate:
    spec:
      template:
        metadata:
          labels:
            app.kubernetes.io/name: scrub
        spec:
          restartPolicy: Never
          containers:
            - name: scrub
              image: ${IMAGEM}
              imagePullPolicy: IfNotPresent
              command: ["python", "/scripts/scrub.py"]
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
                - name: SCRUB_DIR
                  value: "/scrub"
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
                - name: scrub
                  mountPath: /scrub
          volumes:
            - name: script
              configMap:
                name: scrub-script
            - name: tmp
              emptyDir:
                sizeLimit: 64Mi
            - name: scrub
              hostPath:
                path: /srv/lake/scrub
                type: DirectoryOrCreate
CRONEOF
}

esperar_job() {
  local job="$1" pod
  for _ in $(seq 1 120); do
    fase="$(${KUBECTL} -n "${NS}" get job "${job}" -o jsonpath='{.status.conditions[?(@.type=="Complete")].status}' 2>/dev/null || true)"
    [ "${fase}" = "True" ] && break
    sleep 5
  done
  pod="$(${KUBECTL} -n "${NS}" get pods -l job-name="${job}" -o jsonpath='{.items[0].metadata.name}')"
  ${KUBECTL} -n "${NS}" logs "${pod}" | tail -6
}

${KUBECTL} -n "${NS}" create configmap scrub-script \
  --from-file=scrub.py=scripts/scrub.py \
  --dry-run=client -o yaml | ${KUBECTL} apply -f -

if [[ "${1:-}" == "--agora" ]]; then
  ${KUBECTL} -n "${NS}" delete job scrub-manual --ignore-not-found
  gerar_job | ${KUBECTL} apply -n "${NS}" -f -
  echo "Job scrub-manual lançado…"
  esperar_job scrub-manual
  exit 0
fi

gerar_cronjob | ${KUBECTL} apply -n "${NS}" -f -
echo "CronJob scrub criado (diário 05:47). Histórico: /srv/lake/scrub/scrub-<data>.json"