"""Exportações Word (.docx) da Gestão."""
from __future__ import annotations

import io
import re
from typing import Iterable

from docx import Document
from docx.enum.text import WD_LINE_SPACING
from docx.shared import Pt
from django.utils import timezone

from tickets.models import Parceiro

from .relatorios import montar_mascara_pdv, resumo_geral


_BOLD_RE = re.compile(r"\*([^*]+)\*")


def _add_runs_com_negrito(paragraph, texto: str) -> None:
    """Converte *trecho* do WhatsApp em negrito no Word."""
    pos = 0
    for m in _BOLD_RE.finditer(texto or ""):
        if m.start() > pos:
            paragraph.add_run(texto[pos : m.start()])
        run = paragraph.add_run(m.group(1))
        run.bold = True
        pos = m.end()
    if pos < len(texto or ""):
        paragraph.add_run(texto[pos:])


def documento_capilaridade_word(
    parceiros: Iterable[Parceiro],
    ano: int,
    mes: int,
    filtros: dict | None = None,
) -> tuple[bytes, str]:
    """Gera .docx com resumo geral + máscara de cada PDV cadastrado/visível."""
    lista = list(parceiros)
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)

    titulo = doc.add_heading(
        f"Capilaridade · {mes:02d}/{ano}",
        level=0,
    )
    titulo.runs[0].bold = True
    meta = doc.add_paragraph()
    meta.add_run(
        f"Gerado em {timezone.localtime().strftime('%d/%m/%Y %H:%M')} · "
        f"{len(lista)} PDV(s)"
    ).italic = True

    doc.add_heading("Resumo geral", level=1)
    resumo = resumo_geral(lista, ano, mes, filtros)
    for bloco in (resumo or "").split("\n"):
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(2)
        p.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
        _add_runs_com_negrito(p, bloco)

    for parceiro in lista:
        doc.add_page_break()
        doc.add_heading(f"{parceiro.nome} ({parceiro.codigo_pdv})", level=1)
        mascara = montar_mascara_pdv(parceiro, ano, mes, filtros)
        for bloco in (mascara or "").split("\n"):
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(2)
            p.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
            if bloco.strip():
                _add_runs_com_negrito(p, bloco)
            else:
                p.add_run("")

    buf = io.BytesIO()
    doc.save(buf)
    nome = f"capilaridade_{ano}{mes:02d}_{timezone.localtime().strftime('%Y%m%d_%H%M')}.docx"
    return buf.getvalue(), nome
