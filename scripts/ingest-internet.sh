#!/usr/bin/env bash
# ============================================================================
# ingest-internet.sh — pipeline de ingestão do bucket "internet/" (ADR-019)
#
# Baixa uma fonte (ZIM/dump), extrai para Markdown + imagens comprimidas, e
# deposita em DROP_DIR seguindo o schema do lake. A ingestão final (sha256 +
# catálogo) é feita pelo lakecore (ingest()).
#
# Schema de saída:
#   <DROP_DIR>/internet/{fonte}/{tipo}/{YYYY}/{MM}/{DD}/
#
# Formato: texto em Markdown + imagens WebP/AVIF comprimidas (premissa ADR-019).
# ============================================================================
set -euo pipefail

# --- Config (ajuste conforme a fonte) ---
FONTE="${1:?uso: ingest-internet.sh <fonte> [tipo]}"
TIPO="${2:-dump}"
DROP_DIR="${DROP_DIR:-/mnt/lake/disc0/internet}"
DEST_DIR="$DROP_DIR/$FONTE/$TIPO"
DATA="$(date +%Y/%m/%d)"
DEST="$DEST_DIR/$DATA"

# --- Ferramentas requeridas ---
for t in wget unzip tar python3; do
  command -v "$t" >/dev/null 2>&1 || { echo "ERRO: falta $t"; exit 1; }
done

mkdir -p "$DEST"

echo "=== [1/4] Fonte: $FONTE/$TIPO → $DEST ==="

# --- 2. Extração para Markdown + imagens ---
# Este passo depende do formato da fonte:
#   - .zim  → usar zimwriterfs / kiwix-tools (extrai conteúdo) + conversão p/ md
#   - dump XML/wiki → wikitranscript / pandoc (MediaWiki markup → Markdown)
#   - página web → trafilatura/readability (HTML → Markdown)
# O bloco abaixo é um modelo; adaptar por fonte.
echo "=== [2/4] (implementar extração por fonte) ==="
# Exemplo genérico: se vier um zip de markdown, descompacta
if ls "${DROP_DIR}/${FONTE}.md.zip" >/dev/null 2>&1; then
  unzip -o "${DROP_DIR}/${FONTE}.md.zip" -d "$DEST" >/dev/null
  echo "  zips extraídos para $DEST"
fi

# --- 3. Compressão de imagens (se houver) ---
echo "=== [3/4] Compressão de imagens ==="
if command -v cwebp >/dev/null 2>&1 && find "$DEST" -type f \( -name '*.jpg' -o -name '*.png' \) | grep -q .; then
  find "$DEST" -type f \( -name '*.jpg' -o -name '*.png' \) -exec sh -c \
    'cwebp -q 70 "$1" -o "${1%.*}.webp" >/dev/null 2>&1 && rm -f "$1"' _ {} \;
  echo "  imagens convertidas para WebP"
else
  echo "  (cwebp ausente ou sem imagens — pulando)"
fi

# --- 4. Resumo (o ingest() do lakecore fará sha256 + catálogo) ---
echo "=== [4/4] Concluído ==="
N=$(find "$DEST" -type f | wc -l)
echo "  arquivos em $DEST: $N"
echo "  Próximo: rodar a ingestão via lakecore (ingest) destes arquivos para"
echo "  catalogar com sha256 + origem=$FONTE tipo=$TIPO."