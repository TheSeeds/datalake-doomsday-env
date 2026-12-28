"""Onda 5.5 — e2e do fluxo de conversa: pergunta → resposta → SQL visível.

Guardrail de Playwright: o que a 5.1 (executor) e a 5.4 (tela) fazem separado
precisa funcionar junto, no navegador. O critério de pronto da onda é este
arquivo vermelho se o chat quebrar — não um print manual.

Roda com `make e2e` (e é incluído no `make test` — sempre verde ou nada).
"""

from __future__ import annotations

import pytest

pytest.importorskip("playwright.sync_api", reason="playwright não instalado")
from playwright.sync_api import Page, expect  # noqa: E402


@pytest.mark.e2e
def test_pergunta_vira_resposta_com_sql_visivel(
    page: Page, api_url: str
) -> None:
    """O caminho feliz: pergunta em português → resposta + o SQL executado."""
    page.goto(api_url)

    # Os cards do painel carregam do /stats (banco semeado com 3 objetos).
    expect(page.locator("#c-total")).to_have_text("3")

    page.fill("#chat-txt", "quantos objetos eu tenho por origem?")
    page.click("#chat-env")

    # A resposta aparece: o modelo redigiu com o resultado do banco.
    resposta = page.locator("#chat-hist .msg.bot").last
    expect(resposta).to_contain_text("inbox", timeout=15_000)

    # O SQL executado fica visível ao lado da resposta — a transparência que
    # separa "conversar com os dados" de "confiar no chatbot".
    expect(resposta.locator("code.sql")).to_be_visible()
    expect(resposta.locator("code.sql")).to_contain_text(
        "SELECT origem, count(*)"
    )


@pytest.mark.e2e
def test_erro_do_chat_e_mostrado_sem_crashar_a_tela(
    page: Page, api_url: str, llm_fake: dict[str, object]
) -> None:
    """Falha de chat vira erro legível na tela, não página em branco.

    SQL inválido → tentativa de correção → duas falhas → o /chat devolve o
    erro cru. A tela precisa mostrar o ✗ e continuar utilizável.
    """
    llm_fake["respostas"] = [
        "```sql\nSELECT nao_existe_coluna FROM objects;\n```"
    ]

    page.goto(api_url)
    page.fill("#chat-txt", "pergunta que vai dar erro")
    page.click("#chat-env")

    erro = page.locator("#chat-hist .msg.bot").last
    expect(erro).to_contain_text("✗", timeout=15_000)

    # A tela segue viva: o campo de pergunta aceita novo texto.
    page.fill("#chat-txt", "ainda funciona?")
    expect(page.locator("#chat-txt")).to_have_value("ainda funciona?")