# Guia de Instalação Online — datalake-doomsday

> **Do zero ao lake rodando, em uma máquina com internet.**
> Este guia é o caminho **online** (`install.sh --fonte online`) do manual de
> instalação ([`docs/instalacao.md`](instalacao.md)): mesmo `verify.sh` de 12
> verificações, sem bundle, usando o snap store + GHCR + registries públicos.
>
> **Público:** quem vai montar o nó do lake — ex.: o notebook HP que recebe os
> discos `doomsday-0/1/2` + `drop` (ver `inventario-discos.md` no repo de
> conceito).

---

## 1. O que este lake precisa rodar (inventário de terceiros)

Antes de instalar, é importante saber **quais aplicações de terceiros sobem junto**.
Tudo abaixo é instalado/baixado automaticamente pelo `install.sh` — este
inventário é para você saber o que está rodando na sua máquina.

### 1.1 Orquestração (via snap)

| Aplicativo | Papel | Fonte (online) |
|---|---|---|
| **microk8s** (v1.31.x) | orquestrador Kubernetes single-node (ADR-001) | snap store (`snap install microk8s --classic`) |
| **snapd** + bases `core20`/`core24` | runtime do snap | snap store |

### 1.2 Componentes do cluster (imagens de contêiner públicas)

| Imagem | Versão | Papel |
|---|---|---|
| `dxflrs/garage` | v1.1.0 | **object store S3** (ADR-003) — armazena `raw/`, `derived/`, `backup/` |
| `postgres` | 16 | catálogo (PostgreSQL) |
| `calico/cni`, `calico/node`, `calico/kube-controllers` | v3.25.1 | rede do cluster (CNI) |
| `coredns/coredns` | 1.10.1 | DNS interno |
| `rancher/local-path-provisioner` | v0.0.37 | storage local (hostPath) |
| `cdkbot/hostpath-provisioner` | 1.5.0 | storage local |
| `nginxinc/nginx-unprivileged` | 1.29-alpine | ingress/serviço web |
| `busybox` | 1.28.4 / 1.38.0 / latest | utilitário de jobs |
| `registry.k8s.io/pause` | 3.7 | infra de pod |
| `kiwigrid/k8s-sidecar` | 2.0.3 | sidecar de configuração |

### 1.3 Observabilidade (módulo opcional `--with-observability`)

| Imagem | Versão |
|---|---|
| `grafana/grafana` | 13.3.1-distroless |
| `grafana/loki` | 3.6.11 |
| `grafana/loki-canary` | 3.6.18 |
| `grafana/alloy` | v1.22.0 |
| `prometheus/prometheus` | v3.16.0-distroless |
| `prometheus-operator` | v0.95.2 |
| `prometheus-config-reloader` | v0.94.2 / v0.95.2 |
| `node-exporter` | v1.12.1-distroless |
| `kube-state-metrics` | v2.20.0 |

### 1.4 Imagens próprias do projeto (GHCR)

| Imagem | Papel | Fonte |
|---|---|---|
| `ghcr.io/theseeds/lakecore-ingest` | ingestão (API + CLI) | GHCR (imagem própria) |
| `ghcr.io/theseeds/lakecore-backup` | backup do catálogo | GHCR (imagem própria) |

> As imagens próprias são publicadas automaticamente via CI a cada tag `v*`
> (`.github/workflows/publish-images.yml`). Se o passo 6 falhar com
> `ErrImagePull`/`ImagePullBackOff`, veja §7 (Solução de problemas).

### 1.5 Dependências Python (dentro das imagens)

Pinadas em [`requirements.txt`](../requirements.txt): `SQLAlchemy`, `alembic`,
`psycopg`, `fastapi`, `starlette`, `uvicorn`, `sse-starlette`,
`python-multipart`, `boto3`, `mcp`, `duckdb`. **Não instale nada disso no host** —
elas vivem dentro da imagem `lakecore-*`.

### 1.6 Ferramentas de linha de comando usadas pelos scripts

`snap`, `microk8s` (embute `kubectl` e `helm3`), `docker` (opcional, p/ login no
GHCR), `tar`, `systemctl`, `openssl`, `python3`, `wget`/`curl`, `unzip`, `psql`
(para inspecionar o catálogo). O `install.sh` cuida do que for necessário.

---

## 2. Pré-requisitos da máquina (notebook HP / nó do lake)

| Requisito | Valor mínimo | Valor recomendado |
|---|---|---|
| SO | Ubuntu Server 24.04 (x86_64) — Tier 1 (ADR-002) | Ubuntu 24.04 LTS |
| RAM | 8 GB (`--engine micro`) | 16 GB (`--engine standard`) |
| Disco do SO | 30 GB livres | 60 GB+ |
| Discos do lake | `doomsday-0/1/2` + `drop` (ver §3) | mesmo |
| Internet | necessária (caminho online) | banda larga |
| Acesso | root (`sudo`) | — |

> **Engine `micro` vs `standard`:** `micro` reduz `shared_buffers` do PostgreSQL
> para máquinas de 16 GB; `standard` é o padrão (32 GB+). O notebook HP vai bem
> com `--engine micro`.

---

## 3. Preparar os discos do lake (plug-and-play)

Os discos já vêm formatados (ver `inventario-discos.md` no repo de conceito):

| Label | FS | UUID | Montagem |
|---|---|---|---|
| `doomsday-0` | XFS | `c4a5007c-e64b-442d-970d-7204587c4d53` | `/mnt/lake/disc0` |
| `doomsday-1` | XFS | `770647a6-4838-4c1b-bfb6-56245f859352` | `/mnt/lake/disc1` |
| `doomsday-2` | XFS | `4be61d55-acfa-43f4-bbc4-fb22e68ee789` | `/mnt/lake/disc2` |
| `drop` | exFAT | `6BCE-3703` | `/mnt/lake/drop` |

```bash
# 1. plugue os discos (porta USB-A direta — nunca hub MW7211/12M)
# 2. crie os pontos de montagem
sudo mkdir -p /mnt/lake/disc0 /mnt/lake/disc1 /mnt/lake/disc2 /mnt/lake/drop

# 3. adicione ao /etc/fstab (por UUID — NUNCA /dev/sdX)
#    UUID=c4a5007c-e64b-442d-970d-7204587c4d53  /mnt/lake/disc0  xfs   defaults,noatime,nofail 0 2
#    UUID=770647a6-4838-4c1b-bfb6-56245f859352  /mnt/lake/disc1  xfs   defaults,noatime,nofail 0 2
#    UUID=4be61d55-acfa-43f4-bbc4-fb22e68ee789  /mnt/lake/disc2  xfs   defaults,noatime,nofail 0 2
#    UUID=6BCE-3703                             /mnt/lake/drop   exfat defaults,noatime,nofail 0 2

# 4. monte e confirme
sudo mount -a
lsblk -o NAME,SIZE,FSTYPE,LABEL,MOUNTPOINT
#  → sda1 465,8G xfs doomsday-0  /mnt/lake/disc0
#  → sdd1 596,2G xfs doomsday-1  /mnt/lake/disc1
#  → sdc1 298,1G xfs doomsday-2  /mnt/lake/disc2
#  → sde1 232,9G exfat drop      /mnt/lake/drop
```

> `nofail` é obrigatório (ADR-018): o lake sobe mesmo se um disco estiver ausente.

---

## 4. Obter o repositório

```bash
git clone https://github.com/TheSeeds/datalake-doomsday-env
cd datalake-doomsday-env
```

> Alternativa sem git: baixe o tar de um release do GitHub (assets) e descompacte.

---

## 5. Instalar (caminho online)

```bash
sudo bash install.sh --fonte online --engine micro
```

> Em máquina de 16+ GB, troque `--engine micro` por `--engine standard`
> (ou omita — `standard` é o padrão).

Espere os **8 passos**:

```text
1/8 Validando a fonte          → online
2/8 Instalando o snap microk8s → do store
3/8 Garantindo cluster Ready   → API responde
4/8 Preparando as imagens       → "serão puxadas dos registries (online)"
5/8 Habilitando addons         → dns, hostpath-storage, helm3
6/8 Instalando o chart         → puxa lakecore do GHCR + infra dos registries
7/8 Aplicando layout do Garage → assign + apply
8/8 Migração do catálogo       → Alembic upgrade head
```

Variantes úteis:

| Comando | Efeito |
|---|---|
| `sudo bash install.sh --dry-run` | mostra os passos sem executar |
| `sudo bash install.sh --fonte online --engine micro --with-observability` | inclui Grafana/Prometheus/Loki/Alloy (custa RAM) |

O install.sh é **idempotente** — rodar de novo não corrompe o instalado.

---

## 6. Verificar

```bash
sudo bash verify.sh            # 12 verificações completas
```

Esperado:

```text
12 verificação(ões) ok, 0 falha(s) → RESULTADO: instalação verificada.
```

> `sudo bash verify.sh --rapido` pula o teste de disco do Garage (útil quando os
> discos do lake ainda não estão plugados).

---

## 7. Acessar o lake

```bash
# port-forward da API de ingestão
kubectl -n lake-data port-forward svc/ingest 8080:8080

# saúde
curl -s localhost:8080/health

# subir um arquivo (origem = quem mandou, tipo = categoria)
curl -s -F "arquivo=@./meu-arquivo.pdf" -F "origem=manual" -F "tipo=texto" \
     localhost:8080/uploads

# catálogo (PostgreSQL)
kubectl -n lake-data exec postgresql-0 -- psql -U lakecore -d lakecore -c \
  "SELECT origem, tipo, sha256, criado_em FROM objects ORDER BY criado_em DESC LIMIT 5;"

# chat via MCP
scripts/conectar-chat.sh
```

---

## 8. Solução de problemas

| Sintoma | Causa provável | Ação |
|---|---|---|
| `ErrImagePull`/`ImagePullBackOff` em `ghcr.io/theseeds/lakecore-*` | imagens próprias não publicadas | verifique `ghcr.io/theseeds/lakecore-{ingest,backup}:1.0.0`; publique via CI (tag `v*`) ou `scripts/build-push-ghcr.sh --push --tag 1.0.0` após `docker login ghcr.io` |
| `snap install microk8s` falha / timeout | snapd tentou atualizar | rode `install.sh` de novo; se persistir, `sudo snap install microk8s --classic` manualmente |
| cluster não fica Ready em 10 min | hook do snap foi ignorado | repetir `install.sh` (passo 3 faz `microk8s start` explícito) |
| pods com `ErrImageNeverPull` | (só ocorre no offline) | não se aplica ao caminho online |
| PVC `Pending` | hostpath-storage sem default storage class | `microk8s enable hostpath-storage` |
| `kubectl exec/logs` → erro de certificado x509 | CA do apiserver antiga | ver `docs/requisitos-sudo.md` (refresh-certs) |

---

## 9. Reverter

```bash
microk8s helm3 uninstall datalake -n lake-data
sudo snap remove microk8s        # apaga TUDO, inclusive /var/lib/garage
```

---

## Referências

- [`docs/instalacao.md`](instalacao.md) — manual completo (offline + online)
- [`docs/operacao.md`](operacao.md) — operação do lake depois de instalado
- [`docs/homologacao/ONLINE.md`](homologacao/ONLINE.md) — roteiro de homologação do caminho online
- [`docs/release.md`](release.md) — processo de release e publicação GHCR
- Inventário dos discos (repo de conceito): `docs/inventario-discos.md`
- Decisões: ADR-001 (microk8s), ADR-002 (Ubuntu 24.04), ADR-003 (Garage), ADR-018 (discos USB)
