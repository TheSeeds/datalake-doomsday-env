"""Endpoints do painel: estatísticas, listagem e chat.

Três coisas que a API não tinha e a tela precisa:

- `/stats` — agregados para os painéis (contagens, bytes, top por origem/tipo,
  últimos lotes). Tudo vindo do catálogo, nada de métrica guardada em outro
  lugar: o painel é uma janela no banco, não uma fonte paralela.
- `/objects` — listagem paginada com filtro, para a tabela do acervo.
- `/chat` — conversa em linguagem natural via OpenRouter. O modelo NÃO executa
  SQL: ele propõe, o executor read-only (4 defesas da Onda 5) roda, e o SQL
  executado é devolvido junto — a pessoa vê a consulta e pode contestá-la.

A chave do OpenRouter vem do ambiente (`OPENROUTER_API_KEY`, Secret do cluster),
nunca de valor default embutido. Sem chave, `/chat` responde 503 com causa clara
— mesmo comportamento do resto do lake: falhar alto, não fingir.
"""

from __future__ import annotations

import json
import logging
import os
import re
import urllib.request
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import text

from lakecore.chat.executor import executar

log = logging.getLogger(__name__)

router = APIRouter()

#: Endpooint do OpenRouter (compatível com a API da OpenAI).
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

#: Modelo padrão gratuito. `:free` no OpenRouter = tier grátis (rate limit maior).
#: Sobrescrevível por OPENROUTER_MODEL.
MODELO_PADRAO = "meta-llama/llama-3.3-70b-instruct:free"

#: Limite de linhas devolvidas ao modelo/ao painel por consulta.
LIMITE_LISTAGEM = 50


def _engine_do(request: Request):
    """Engine do catálogo, exposto pelo startup do `main`.

    O `main` guarda em `_state` (dict local) para os testes; aqui lemos do
    `app.state` que o startup também popula. Falhar alto se ausente — um
    endpoint sem banco responderia vazio e pareceria "lake vazio".
    """
    eng = getattr(request.app.state, "engine", None)
    if eng is None:
        raise HTTPException(status_code=503, detail="engine do catálogo indisponível")
    return eng


# ------------------------------------------------------------------ /stats
@router.get("/stats")
def stats(request: Request) -> dict[str, Any]:
    """Agregados do catálogo para os painéis.

    Uma chamada com tudo que a tela precisa desenhar — menos roundtrips que
    cinco endpoints, e o painel inteiro fica consistente (os números saem do
    mesmo snapshot de queries).
    """
    engine = _engine_do(request)
    consultas: dict[str, str] = {
        "total": "select count(*) from objects",
        "bytes": "select coalesce(sum(size_bytes), 0) from objects",
        "por_status": (
            "select status, count(*) from objects group by status order by 2 desc"
        ),
        "por_origem": (
            "select origem, count(*), coalesce(sum(size_bytes), 0) from objects "
            "group by origem order by 2 desc limit 15"
        ),
        "por_tipo": (
            "select tipo, count(*) from objects group by tipo order by 2 desc limit 15"
        ),
        "por_dia": (
            # Sem `to_char`: é PostgreSQL-only e o e2e roda em SQLite. Agrupa
            # no banco e formata em Python — mesma forma de saída, dois dialetos.
            "select coletado_em, count(*) from objects group by 1 "
            "order by 1 desc limit 14"
        ),
        "lotes": (
            "select origem, total, aceitos, duplicados, falhas, iniciado_em "
            "from uploads order by iniciado_em desc limit 8"
        ),
        # Auditoria de integridade (Onda 8): os 3 sinais moram na tabela
        # `saude` — a MESMA fonte do /frescor. Sem tabela de painel paralela.
        "saude": (
            "select sinal, ultimo_sucesso, ultima_falha, total_ok, total_falha, detalhe "
            "from saude where sinal in ('backup','ingestao','reconciliador','scrub','espelho') "
            "order by sinal"
        ),
    }

    saida: dict[str, Any] = {}
    with engine.connect() as conn:
        for nome, sql in consultas.items():
            linhas = conn.execute(text(sql)).fetchall()
            saida[nome] = [list(_limpar(v) for v in linha) for linha in linhas]

    # planos para os cards
    saida["total"] = saida["total"][0][0] if saida["total"] else 0
    saida["bytes"] = saida["bytes"][0][0] if saida["bytes"] else 0
    # `por_dia` vem com o datetime cru (portável); a tela quer 'YYYY-MM-DD'.
    saida["por_dia"] = [
        [_dia_bruta(linha[0]), linha[1]] for linha in saida["por_dia"]
    ]
    return saida


def _dia_bruta(valor: Any) -> str:
    """Data agrupada → 'YYYY-MM-DD', aceitando datetime e o texto do SQLite."""
    if valor is None:
        return "sem data"
    if hasattr(valor, "strftime"):
        return valor.strftime("%Y-%m-%d")
    return str(valor)[:10]


def _limpar(v: Any) -> Any:
    """Converte tipos não-JSON (datetime, Decimal) para serializáveis."""
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    return str(v)


# ------------------------------------------------------------------ /objects
class ListagemParams(BaseModel):
    origem: str | None = None
    tipo: str | None = None
    busca: str | None = None  # casa em origem/tipo/content_type
    offset: int = 0
    limite: int = LIMITE_LISTAGEM


@router.get("/objects")
def listar_objects(
    request: Request,
    origem: str | None = None,
    tipo: str | None = None,
    busca: str | None = None,
    offset: int = 0,
    limite: int = LIMITE_LISTAGEM,
) -> dict[str, Any]:
    """Listagem paginada do acervo para a tabela do painel."""
    engine = _engine_do(request)
    condicoes: list[str] = []
    params: dict[str, Any] = {}

    if origem:
        condicoes.append("origem = :origem")
        params["origem"] = origem
    if tipo:
        condicoes.append("tipo = :tipo")
        params["tipo"] = tipo
    if busca:
        # busca simples em texto: casamos contra origem/tipo/content_type. Sem
        # ILIKE em sha256 — hex não é o que a pessoa quer procurar na tela.
        condicoes.append(
            "(origem ilike :b or tipo ilike :b or content_type ilike :b)"
        )
        params["b"] = f"%{busca}%"

    onde = f"where {' and '.join(condicoes)}" if condicoes else ""
    limite_efetivo = max(1, min(int(limite), LIMITE_LISTAGEM))
    offset_efetivo = max(0, int(offset))

    sql_total = f"select count(*) from objects {onde}"
    sql_linhas = (
        "select sha256, origem, tipo, size_bytes, content_type, status, "
        f"coletado_em, key from objects {onde} "
        "order by coletado_em desc limit :limite offset :offset"
    )
    params_linhas = {**params, "limite": limite_efetivo, "offset": offset_efetivo}

    with engine.connect() as conn:
        total = conn.execute(text(sql_total), params).scalar() or 0
        linhas = conn.execute(text(sql_linhas), params_linhas).fetchall()

    return {
        "total": total,
        "offset": offset_efetivo,
        "limite": limite_efetivo,
        "objetos": [
            {
                "sha256": r[0],
                "origem": r[1],
                "tipo": r[2],
                "size": r[3],
                "content_type": r[4],
                "status": r[5],
                "coletado_em": _limpar(r[6]),
                "key": r[7],
            }
            for r in linhas
        ],
    }


# ------------------------------------------------------------------ /chat
class ChatMensagem(BaseModel):
    mensagem: str
    historico: list[dict[str, str]] = []  # [{role, content}]


@router.post("/chat")
def chat(req: ChatMensagem, request: Request) -> dict[str, Any]:
    """Conversa com os dados: modelo propõe SQL, executor read-only roda.

    Fluxo (idêntico ao do MCP da Onda 5.3, com o OpenRouter no lugar do Hermes):
      1. modelo gera `SELECT` (vê o schema real — `lake_esquema`, porque modelo
         barato inventa nome de coluna)
      2. executor valida (allowlist + statement único + LIMIT + timeout) e roda
         com credencial read-only
      3. modelo redige a resposta com o resultado; o SQL executado volta junto

    Se o SQL falhar, há 1 tentativa de correção com o erro do banco. Duas
    falhas seguidas devolvem o erro cru — a tela mostra o SQL e o motivo.
    """
    chave = os.environ.get("OPENROUTER_API_KEY", "")
    if not chave:
        raise HTTPException(
            status_code=503,
            detail=(
                "OPENROUTER_API_KEY não definida — o chat precisa de uma chave do "
                "OpenRouter (Secret do cluster). Sem chave, use /stats e /objects."
            ),
        )

    engine = _engine_do(request)
    schema = _esquema(engine)
    # Defesa 4: o SQL do chat roda na engine read-only (role lakecore_chat)
    # quando LAKECORE_CHAT_DATABASE_URL está configurada. As defesas 1-3 do
    # executor valem em qualquer uma das duas.
    engine_chat = getattr(request.app.state, "engine_chat", engine)
    historico = [
        {"role": m.get("role", "user"), "content": m.get("content", "")}
        for m in req.historico[-6:]  # últimas 6 mensagens: contexto suficiente
    ]

    # ---- passo 1: o modelo propõe o SQL
    sistema = (
        "Você responde perguntas sobre um data lake pessoal. Use SEMPRE a ferramenta "
        "de SQL: gere APENAS um SELECT (nada de escrita) sobre as tabelas abaixo, "
        "sem comentários, num bloco ```sql. Depois de ver o resultado, responda em "
        "português, curto e direto, citando os números.\n\n" + schema
    )
    mensagens = [{"role": "system", "content": sistema}] + historico + [
        {"role": "user", "content": req.mensagem}
    ]
    primeiro = _openrouter(chave, mensagens)

    sql = _extrair_sql(primeiro)
    if not sql:
        # sem SQL = o modelo respondeu sem consultar; devolve a resposta como está
        return {"resposta": primeiro, "sql": None, "resultado": None}

    # ---- passo 2: executor read-only (as 4 defesas valem aqui)
    resultado, erro = _rodar_sql(engine_chat, sql)
    if erro:
        # 1 tentativa de correção com o erro real do banco na mão
        correcao = [
            {"role": "system", "content": sistema},
            {"role": "user", "content": req.mensagem},
            {"role": "assistant", "content": f"```sql\n{sql}\n```"},
            {
                "role": "user",
                "content": f"Esse SQL falhou: {erro}. Gere um SQL corrigido.",
            },
        ]
        segundo = _openrouter(chave, correcao)
        sql2 = _extrair_sql(segundo)
        if sql2:
            resultado, erro = _rodar_sql(engine_chat, sql2)
            if resultado is not None:
                sql = sql2
        if erro:
            return {"resposta": None, "sql": sql, "resultado": None, "erro": erro}

    # ---- passo 3: modelo redige a resposta com o resultado
    final = _openrouter(
        chave,
        mensagens
        + [
            {"role": "assistant", "content": f"```sql\n{sql}\n```"},
            {
                "role": "user",
                "content": f"Resultado do banco (JSON):\n{resultado}\n\n"
                "Responda à pergunta original com base nestes dados.",
            },
        ],
    )
    return {"resposta": final, "sql": sql, "resultado": resultado}


def _rodar_sql(engine: Any, sql: str) -> tuple[Any | None, str | None]:
    """Roda SQL no executor read-only (as 4 defesas valem aqui).

    Devolve (resultado, erro). O executor já aplica LIMIT e timeout.
    """
    try:
        resultado = executar(engine, sql)
        return {
            "colunas": list(resultado.colunas),
            "linhas": [[_limpar(v) for v in linha] for linha in resultado.linhas],
            "truncado": resultado.truncado,
        }, None
    except Exception as e:  # noqa: BLE001 — o erro vira insumo do retry, não crash
        log.info("SQL do chat recusado/falhou: %s", e)
        return None, f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else e}"


def _extrair_sql(texto: str) -> str | None:
    """Puxa o primeiro SELECT de bloco ```sql (ou do texto cru)."""
    m = re.search(r"```(?:sql)?\s*(.*?)```", texto, re.DOTALL | re.IGNORECASE)
    canditato = m.group(1) if m else texto
    m2 = re.search(
        r"\b(WITH|SELECT)\b.*?;",
        canditato,
        re.DOTALL | re.IGNORECASE,
    )
    if not m2:
        return None
    sql = m2.group(0).strip()
    return sql if sql.upper().lstrip().startswith(("SELECT", "WITH")) else None


def _openrouter(chave: str, mensagens: list[dict[str, str]]) -> str:
    """Chama o OpenRouter e devolve o texto da primeira escolha."""
    corpo = json.dumps(
        {
            "model": os.environ.get("OPENROUTER_MODEL", MODELO_PADRAO),
            "messages": mensagens,
            "temperature": 0.1,  # SQL pede determinismo, não criatividade
            "max_tokens": 1200,
        }
    ).encode()
    req = urllib.request.Request(
        OPENROUTER_URL,
        data=corpo,
        headers={
            "Authorization": f"Bearer {chave}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://iamcflb.cc",
            "X-Title": "datalake-doomsday painel",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            dados = json.loads(resp.read())
    except Exception as e:  # noqa: BLE001 — rede/API fora é erro legível, não 500
        raise HTTPException(
            status_code=502,
            detail=f"OpenRouter indisponível: {type(e).__name__}: {e}",
        ) from e
    try:
        return dados["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError) as e:
        raise HTTPException(
            status_code=502,
            detail=f"resposta inesperada do OpenRouter: {str(dados)[:200]}",
        ) from e


def _esquema(engine: Any) -> str:
    """Schema real do catálogo, do próprio metadata (mesma fonte do MCP)."""
    from lakecore.db.models import Base

    partes = ["Tabelas (apenas SELECT é permitido):", ""]
    for nome in ("objects", "uploads"):
        tabela = Base.metadata.tables[nome]
        partes.append(f"{nome}:")
        for coluna in tabela.columns:
            tipo = coluna.type.compile(engine.dialect)
            nulo = "" if coluna.nullable else " NOT NULL"
            partes.append(f"  {coluna.name} {tipo}{nulo}")
        partes.append("")
    partes.extend(
        [
            "objects.origem = procedência (de onde veio); objects.tipo = natureza "
            "do arquivo (texto, foto, pdf…). Não confunda.",
            "objects.metadados é JSON (aceita ->, ->>, @>).",
        ]
    )
    return "\n".join(partes)
