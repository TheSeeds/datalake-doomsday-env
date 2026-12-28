# Changelog — datalake-doomsday-env

As releases seguem Semantic Versioning (ver [`docs/release.md`](release.md)).
O formato é [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/).

## [1.1.0] — 2026-12-28

Release de fechamento das Ondas 6 e 7 no cluster real (`zoio`), com o raw em
disco externo.

### Adicionado

- **Onda 6 concluída: restore drill provado.** `scripts/restore-drill.sh --apply`
  restaura o dump do catálogo em banco rascunho e compara contagem e md5:
  "RESTORE PROVADO — o dump voltou a ser um catálogo idêntico".
  Imagem `lakecore-backup` buildada com `docker/backup/Dockerfile`.
- **Onda 7 concluída: bundle + verify.** `dist/datalake-bundle-1.0.0`
  (8,5G, snaps + 45 imagens + charts + seed + scripts, 94 checksums);
  `scripts/verify.sh` → 12 verificações OK, 0 falhas.
- **Raw em disco externo (ADR-018/020).** `persistence.data.path` parametrizado
  (`--set garage.persistence.data.path=/srv/lake/garage-data`); inbox de
  ingestão em `/srv/lake/raw` montado via fstab.

### Corrigido

- **hostPath do Garage hardcoded nos verifies.** `cluster-verify.sh` e
  `verify.sh` agora leem o hostPath do DaemonSet vivo (fallback no caminho
  antigo). Antes o check passava por acaso: o diretório antigo ainda existia.
- Migrações Alembic aplicadas na instalação (tabelas `objects`/`saude`
  não existiam após o `make cluster` ter sido interrompido — o ingest
  devolvia 500).

## [1.0.0] — 2026-11-26

Primeira versão estável. **Projeto lançado e público.** Encerra a fase 1 (v0.1-beta) e adota SemVer.

### Adicionado

- **Caminho online de instalação** — `install.sh --fonte online`: o mesmo
  instalador passa a funcionar em máquina com internet (microk8s do store,
  imagens próprias do GHCR `ghcr.io/theseeds/lakecore-*`, registries públicos).
  O offline (bundle) permanece como caminho homologado.
- **`scripts/build-push-ghcr.sh`** — build e publicação das imagens próprias
  (`lakecore-ingest`, `lakecore-backup`) no GHCR, por release.
- **`scripts/migrar-catalogo.sh`** — migração Alembic do catálogo como passo
  próprio do install, resolvendo o P1 da Onda 7 (tabelas não criadas em
  instalação limpa).
- **`docs/release.md` / `docs/CHANGELOG.md`** — processo de versionamento e
  release.

### Corrigido

- Em instalação limpa, as tabelas `objects`/`uploads`/`saude` agora são criadas
  pela migração rodada no install (antes só manualmente no pod).
- `bundle.sh`/`install.sh` passam a gerar e consumir o bundle com versão
  parametrizada (`datalake-bundle-<versão>`).

### Alterado

- Charts (`datalake`, `garage`, `postgresql`, `ingest`), o módulo
  `observability` e as imagens próprias alinhados a `1.0.0`.
- `install.sh` reestruturado nos passos `1..8` (inclui a migração) e com a opção
  `--fonte`.

## Onda 7 — bundle offline homologado (2026-11-25)

Estado em `docs/homologacao/onda7-tentativa4/RELATORIO.md`. `install.sh &&
verify.sh` verdes (12/12) numa VM Ubuntu 24.04 sem rede.