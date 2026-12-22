# Imagem do Job de backup.
#
# Precisa conter, no mesmo filesystem: `pg_dump` (mesmo major do servidor),
# `gzip` e um cliente S3.
#
# Por que não usar `postgres:16` direto: não tem cliente S3.
# Por que não usar a imagem do Garage: é shell-less, não tem `pg_dump` — foi
# exatamente o erro da primeira versão deste Job, que falhou em 100% das
# execuções desde a instalação, sem ninguém ver (logs bloqueados por x509).
#
# Versão do `pg_dump` tem que bater com o major do servidor: `pg_dump` mais novo
# que o servidor é recusado.
ARG PG_VERSION=16

FROM postgres:${PG_VERSION}

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-pip gzip \
 && rm -rf /var/lib/apt/lists/*

# `boto3` em vez de `awscli`: mesma função, versão estável, e é a mesma
# biblioteca que a aplicação usa — uma dependência a menos para auditar.
RUN pip install --no-cache-dir --break-system-packages boto3==1.44.5

COPY upload_s3.py /usr/local/bin/upload_s3.py
RUN chmod +x /usr/local/bin/upload_s3.py

# Script do restore drill. Fica na imagem para que o Pod do drill use a mesma
# imagem do Job de backup: se `pg_dump`/`pg_restore` do par divergirem em major,
# o drill falha por motivo que não é o backup.
COPY restore_drill.py /usr/local/bin/restore_drill.py
RUN chmod +x /usr/local/bin/restore_drill.py

# Registro de saúde do Job. Fica na mesma imagem porque roda no mesmo pod e
# precisa existir no caminho de FALHA também — que é justamente quando a
# instalação de dependências não pode ser o problema.
COPY registrar_saude.py /usr/local/bin/registrar_saude.py
RUN chmod +x /usr/local/bin/registrar_saude.py

# `aws` antigo não é usado; o upload é feito pelo script.
ENTRYPOINT ["/bin/sh", "-c"]
