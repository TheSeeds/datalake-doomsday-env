#!/usr/bin/env bash
# ============================================================================
# ingest-internet.sh — pipeline de ingestão do bucket "internet/" (ADR-019)
#
# Baixa uma fonte da Wikipédia (pt), converte para Markdown + imagens
# comprimidas (premissa ADR-019: nunca HTML cru), deposita em DROP_DIR e deixa
# o CronJob do lakecore fazer sha256 + catálogo (idempotente, como todo drop).
#
# Uso:
#   ./ingest-internet.sh <fonte> [tipo]
#   ./ingest-internet.sh Data_Lake          # artigo pt → /drop/internet/Data_Lake/wikipédia/<hoje>/
#   DROP_ORIGEM=internet DROP_DIR=/srv/lake/drop ./ingest-internet.sh Data_Lake
#
# Schema de saída (ADR-004):  <DROP_DIR>/internet/<fonte>/<tipo>/<YYYY>/<MM>/<DD>/*.md
# Formato: Markdown + imagens WebP (quando `cwebp` disponível).
# ============================================================================
set -euo pipefail

# --- Config ---
FONTE="${1:?uso: ingest-internet.sh <artigo_wiki> [tipo]}"
TIPO="${2:-wikipédia}"
DROP_DIR="${DROP_DIR:-/srv/lake/drop}"
# Sem subpasta, o drop_scan cai no ORIGEM_PADRAO ("drop"): a proveniência da web
# ficaria perdida junto com o resto. `internet/` é a origem que o ADR-019 fixa.
ORIGEM="${DROP_ORIGEM:-internet}"
DATA="$(date +%Y/%m/%d)"
DEST="$DROP_DIR/$ORIGEM/$FONTE/$TIPO/$DATA"

FERRAMENTAS=(curl python3)
for t in "${FERRAMENTAS[@]}"; do
  command -v "$t" >/dev/null 2>&1 || { echo "ERRO: falta $t"; exit 1; }
done
PY="${PYTHON:-$(dirname "$0")/../.venv/bin/python}"
command -v "$PY" >/dev/null 2>&1 || PY=python3
"$PY" -c "import markdownify" 2>/dev/null \
  || { echo "ERRO: markdownify ausente (pip install markdownify)"; exit 1; }

mkdir -p "$DEST"
# O drop_scan roda como uid 10001 (runAsNonRoot do chart): pastas 755 do host
# impedem a criação de `_arquivado/` e o lote vira WARNING de reprocessamento.
chmod 777 "$DEST" "$DROP_DIR/$ORIGEM" "$DROP_DIR/$ORIGEM/$FONTE" 2>/dev/null || true

# --- 1. Busca o artigo na pt.wikipedia (API parse, HTML limpo) ---
echo "=== [1/4] Fonte: pt.wikipedia.org/wiki/$FONTE → $DEST ==="
JSON="$DEST/.fonte.json"
# `--data-urlencode` na query string: título com acento/êncara (ex.:
# "Inteligência_empresarial") sem encode derruba a API com 400.
if ! curl -fsSL -m 60 -G \
    "https://pt.wikipedia.org/w/api.php" \
    --data-urlencode "action=parse" \
    --data-urlencode "page=$FONTE" \
    --data-urlencode "prop=text|displaytitle" \
    --data-urlencode "format=json" \
    --data-urlencode "formatversion=2" \
    -o "$JSON"; then
  echo "ERRO: falhou o download de $FONTE (artigo existe? acentos precisam de URL-encode)" >&2
  rmdir -p "$DEST" 2>/dev/null || true
  exit 1
fi

# --- 2. HTML → Markdown (o coração do ADR-019) ---
echo "=== [2/4] HTML → Markdown (markdownify) ==="
"$PY" - "$JSON" "$DEST" <<'PYEOF'
import json, re, sys, pathlib
from markdownify import markdownify as md

arquivo, dest = sys.argv[1], pathlib.Path(sys.argv[2])
dados = json.load(open(arquivo, encoding="utf-8"))
html = dados["parse"]["text"]
titulo = re.sub(r"<[^>]+>", "", dados["parse"].get("displaytitle", "")) or "sem-título"

# Figuras da wiki viram arquivo de imagem ao lado (referência no MD).
# `wiki-falha` deixa links internos relativos quebrados — a premissa é o texto.
corpo = md(html, heading_style="ATX", strip=["script", "style"])
corpo = re.sub(r"\n{3,}", "\n\n", corpo).strip()

(dest / f"{titulo}.md").write_text(
    f"# {titulo}\n\n> fonte: pt.wikipedia.org · capturado: {dados.get('parse', {}).get('timestamp', 's/ timestamp')}\n\n{corpo}\n",
    encoding="utf-8",
)
# Remove o JSON bruto: HTML cru não é preservado (decisão 2 do ADR-019).
pathlib.Path(arquivo).unlink()
print(f"  markdown: {titulo}.md ({len(corpo)} chars)")
PYEOF

# --- 3. Compressão de imagens (se houver e cwebp existir) ---
echo "=== [3/4] Compressão de imagens ==="
if command -v cwebp >/dev/null 2>&1 && find "$DEST" -type f \( -name '*.jpg' -o -name '*.png' \) | grep -q .; then
  find "$DEST" -type f \( -name '*.jpg' -o -name '*.png' \) -exec sh -c \
    'cwebp -q 70 "$1" -o "${1%.*}.webp" >/dev/null 2>&1 && rm -f "$1"' _ {} \;
  echo "  imagens convertidas para WebP"
else
  echo "  (cwebp ausente ou sem imagens — pulando)"
fi

# --- 4. Resumo — o CronJob ingest-drop faz sha256 + catálogo (5 min) ---
echo "=== [4/4] Concluído ==="
N=$(find "$DEST" -type f | wc -l)
BYTES=$(du -sb "$DEST" | cut -f1)
echo "  arquivos: $N · bytes: $BYTES"
echo "  depositado em: $DEST"
echo "  Próximo: o CronJob ingest-drop (*/5) varre $DROP_DIR e cataloga"
echo "            com origem=$ORIGEM tipo=$TIPO. Pausa manual: drop_scan."