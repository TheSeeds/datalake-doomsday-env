#!/usr/bin/env bash
# ============================================================================
# ingest-internet.sh — pipeline do bucket "internet/" (ADR-019, emenda 29/12)
#
# ARQUITETURA (emenda do ADR-019): o `raw/` guarda o ORIGINAL (HTML cru da
# resposta, sem interpretar) — é o que é insubstituível. O Markdown é
# DERIVADO (regenerável do HTML a qualquer momento) e vai junto como
# `.derived.md`, apontando pro sha256 do original.
#
# Fluxo: baixa API → salva .html (entra no raw/) → gera .derived.md do HTML
# → ambos no drop → CronJob cataloga os dois, idempotente por sha256.
#
# Uso: DROP_DIR=/srv/lake/drop ./ingest-internet.sh <Artigo> [tipo]
# Schema: <DROP_DIR>/internet/<fonte>/<tipo>/<YYYY>/<MM>/<DD>/{*.html,*.derived.md}
# ============================================================================
set -euo pipefail

FONTE="${1:?uso: ingest-internet.sh <artigo_wiki> [tipo]}"
TIPO="${2:-wikipédia}"
DROP_DIR="${DROP_DIR:-/srv/lake/drop}"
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
# O drop_scan roda como uid 10001: pastas 755 do host impedem `_arquivado/`.
chmod 777 "$DEST" "$DROP_DIR/$ORIGEM" "$DROP_DIR/$ORIGEM/$FONTE" 2>/dev/null || true

# --- 1. Baixa o HTML cru da pt.wikipedia (o que entra no raw/) ---
echo "=== [1/4] Fonte: pt.wikipedia.org/wiki/$FONTE → $DEST ==="
JSON="$DEST/.fonte.json"
# `--data-urlencode` na query: título com acento sem encode derruba a API (400).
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

# --- 2. HTML no raw/ + Markdown como derivado ---
echo "=== [2/4] HTML original (raw/) + Markdown derivado ==="
"$PY" - "$JSON" "$DEST" "$FONTE" <<'PYEOF'
import json, re, sys, pathlib
from markdownify import markdownify as md

arquivo, dest, fonte = sys.argv[1], pathlib.Path(sys.argv[2]), sys.argv[3]
dados = json.load(open(arquivo, encoding="utf-8"))
html = dados["parse"]["text"]
titulo = re.sub(r"<[^>]+>", "", dados["parse"].get("displaytitle", "")) or "sem-titulo"
sufixo_titulo = re.sub(r"[^A-Za-z0-9_-]+", "_", titulo).strip("_") or "pagina"

# ORIGINAL: o HTML cru da resposta vai pro raw/ (ADR-019 emenda 29/12).
# `renderpreview` pega o corpo já renderizado da API; o que o servidor
# devolveu é o que é insubstituível. Metadados de captura vão no próprio
# nome + num .meta.json ao lado (proveniência da fonte de internet).
html_completo = (
    f"<!-- capturado: {dados['parse'].get('timestamp', 's/timestamp')} "
    f"fonte: pt.wikipedia.org/wiki/{fonte} title: {titulo} -->\n"
    + html
)
p_html = dest / f"{sufixo_titulo}.html"
p_html.write_text(html_completo, encoding="utf-8")

# DERIVADO: Markdown regenerável do HTML acima. Não é o dado: é a leitura.
corpo = md(html, heading_style="ATX", strip=["script", "style"])
corpo = re.sub(r"\n{3,}", "\n\n", corpo).strip()
p_md = dest / f"{sufixo_titulo}.derived.md"
p_md.write_text(
    f"<!-- derivado de: {p_html.name} (sha256 do original no catálogo) -->\n"
    f"# {titulo}\n\n{corpo}\n",
    encoding="utf-8",
)
pathlib.Path(arquivo).unlink()  # JSON bruto era só transporte, não acervo
print(f"  original: {p_html.name} ({len(html_completo)} bytes)")
print(f"  derivado: {p_md.name} ({len(corpo)} chars)")
PYEOF

# --- 3. Compressão de imagens (derivado; se houver e cwebp existir) ---
echo "=== [3/4] Compressão de imagens ==="
if command -v cwebp >/dev/null 2>&1 && find "$DEST" -type f \( -name '*.jpg' -o -name '*.png' \) | grep -q .; then
  find "$DEST" -type f \( -name '*.jpg' -o -name '*.png' \) -exec sh -c \
    'cwebp -q 70 "$1" -o "${1%.*}.webp" >/dev/null 2>&1 && rm -f "$1"' _ {} \;
  echo "  imagens convertidas para WebP"
else
  echo "  (cwebp ausente ou sem imagens — pulando)"
fi

# --- 4. Resumo — o CronJob ingest-drop cataloga os DOIS arquivos ---
echo "=== [4/4] Concluído ==="
N=$(find "$DEST" -type f | wc -l)
echo "  arquivos em $DEST: $N (original .html + derivado .derived.md)"
echo "  O CronJob ingest-drop (*/5) cataloga ambos: HTML e Markdown."
echo "  (Emenda ADR-019: o original é o HTML; o MD é derivado regenerável.)"