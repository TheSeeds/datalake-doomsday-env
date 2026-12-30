{{- define "ingest.fullname" -}}
{{- printf "%s" .Chart.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "ingest.labels" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: datalake
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{- define "ingest.selectorLabels" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- /* Ambiente comum aos dois gatilhos (API e Job). Uma fonte só: se a API e o
       Job recebessem configuração diferente, "mesma implementação" seria mentira. */ -}}
{{- define "ingest.env" -}}
- name: S3_ENDPOINT
  value: "http://garage:3900"
- name: S3_REGION
  value: "garage"
- name: S3_BUCKET
  value: {{ .Values.s3.bucket | quote }}
- name: LAKECORE_TAMANHO_MAXIMO
  value: {{ .Values.tamanhoMaximoUpload | quote }}
- name: DROP_DIR
  value: {{ .Values.drop.hostPath | quote }}
- name: S3_ACCESS_KEY
  valueFrom:
    secretKeyRef:
      name: {{ .Values.s3.existingSecret }}
      key: S3_ACCESS_KEY
- name: S3_SECRET_KEY
  valueFrom:
    secretKeyRef:
      name: {{ .Values.s3.existingSecret }}
      key: S3_SECRET_KEY
- name: POSTGRES_USER
  valueFrom:
    secretKeyRef:
      name: {{ .Values.db.existingSecret }}
      key: POSTGRES_USER
- name: POSTGRES_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ .Values.db.existingSecret }}
      key: POSTGRES_PASSWORD
- name: POSTGRES_DB
  valueFrom:
    secretKeyRef:
      name: {{ .Values.db.existingSecret }}
      key: POSTGRES_DB
- name: LAKECORE_DATABASE_URL
  value: "postgresql+psycopg://$(POSTGRES_USER):$(POSTGRES_PASSWORD)@postgresql:5432/$(POSTGRES_DB)"
{{- /* Chat do painel (Onda 5). Só entra se o Secret existir: a chave vive fora
       do chart (NUNCA em values/git) e sem ela o /chat responde 503 com a
       causa clara — o resto do lake não depende disso. */ -}}
{{- if .Values.chat.openrouterSecret }}
- name: OPENROUTER_API_KEY
  valueFrom:
    secretKeyRef:
      name: {{ .Values.chat.openrouterSecret }}
      key: {{ .Values.chat.openrouterKey | default "OPENROUTER_API_KEY" }}
- name: OPENROUTER_MODEL
  value: {{ .Values.chat.model | quote }}
{{- end }}
{{- /* URL READ-ONLY do executor de SQL (defesa 4 do chat). A API usa
       LAKECORE_DATABASE_URL com credencial de ESCRITA (precisa gravar em
       objects); o executor do chat usa ESTA com a role lakecore_chat, que só
       tem SELECT — mesmo que allowlist + statement único falhem juntos, o
       PostgreSQL recusa a escrita. Script: criar-role-readonly.sh. */ -}}
{{- if .Values.db.chatSecret }}
- name: LAKECORE_CHAT_DATABASE_URL
  valueFrom:
    secretKeyRef:
      name: {{ .Values.db.chatSecret }}
      key: LAKECORE_DATABASE_URL
{{- end }}
{{- end -}}
