"""Varredura do `drop/` — o filtro de arquivados e o lote.

A Onda 4 provou o caminho feliz; aqui ficam as duas armadilhas que só aparecem
depois: `_arquivado/` ser reprocessado (re-hashear 5,7 G de vídeo a cada 5 min
para concluir "duplicado") e o diretório ausente derrubar o scan.
"""

from __future__ import annotations

from pathlib import Path

from lakecore.drop_scan import listar_para_processar


def test_arquivados_ficam_de_fora(tmp_path: Path) -> None:
    """`_arquivado/` não é pendência: já passou pelo scan."""
    (tmp_path / "novo.txt").write_text("a")
    arquivados = tmp_path / "_arquivado"
    arquivados.mkdir()
    (arquivados / "velho.txt").write_text("b")

    pendentes = listar_para_processar(tmp_path)

    assert pendentes == [tmp_path / "novo.txt"]


def test_subdiretorio_vira_origem_e_entra_no_lote(tmp_path: Path) -> None:
    """`drop/pendrive/foto.jpg` entra (origem `pendrive`), sem duplicar a raiz."""
    (tmp_path / "raiz.txt").write_text("a")
    pendrive = tmp_path / "pendrive"
    pendrive.mkdir()
    (pendrive / "foto.jpg").write_text("b")

    pendentes = listar_para_processar(tmp_path)

    assert sorted(pendentes) == sorted(
        [tmp_path / "raiz.txt", pendrive / "foto.jpg"]
    )


def test_arquivado_em_subdiretorio_tambem_sai(tmp_path: Path) -> None:
    """O filtro olha QUALQUER parte do caminho relativo, não só a primeira."""
    fundo = tmp_path / "pendrive" / "_arquivado"
    fundo.mkdir(parents=True)
    (fundo / "foto.jpg").write_text("b")
    (tmp_path / "pendrive" / "fica.jpg").write_text("c")

    pendentes = listar_para_processar(tmp_path)

    assert pendentes == [tmp_path / "pendrive" / "fica.jpg"]


def test_diretorio_ausente_devolve_vazio(tmp_path: Path) -> None:
    """Inexistente é configuração, não falha: o `main` cria e segue."""
    assert listar_para_processar(tmp_path / "nao-existe") == []


def test_drop_vazio_devolve_vazio(tmp_path: Path) -> None:
    assert listar_para_processar(tmp_path) == []