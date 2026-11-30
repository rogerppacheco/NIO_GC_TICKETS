from __future__ import annotations

from django import forms

from .models import BkoAvaliacaoParceiro, BkoCompetencia


class BkoCompetenciaForm(forms.ModelForm):
    class Meta:
        model = BkoCompetencia
        fields = [
            "canal_spd",
            "canal_fpd",
            "canal_match",
            "canal_aproveitamento",
            "canal_churn",
        ]
        labels = {
            "canal_spd": "Canal Local · SPD (%)",
            "canal_fpd": "Canal Local · FPD (%)",
            "canal_match": "Canal Local · Match Serasa (%)",
            "canal_aproveitamento": "Canal Local · Aproveitamento (%)",
            "canal_churn": "Canal Local · Churn M3 Vol (%)",
        }
        widgets = {
            name: forms.NumberInput(attrs={"step": "0.01", "min": "0", "max": "100"})
            for name in [
                "canal_spd",
                "canal_fpd",
                "canal_match",
                "canal_aproveitamento",
                "canal_churn",
            ]
        }


class BkoAvaliacaoManualForm(forms.ModelForm):
    class Meta:
        model = BkoAvaliacaoParceiro
        fields = [
            "match_pct",
            "churn_m3_vol_pct",
            "spd_pct",
            "fpd_pct",
            "aproveitamento_pct",
            "observacao",
        ]
        labels = {
            "match_pct": "Match Serasa (%)",
            "churn_m3_vol_pct": "Churn M3 Vol (%)",
            "spd_pct": "SPD (%) — override",
            "fpd_pct": "FPD (%) — override",
            "aproveitamento_pct": "Aproveitamento (%) — override",
            "observacao": "Observação",
        }
        widgets = {
            "match_pct": forms.NumberInput(attrs={"step": "0.01", "min": "0", "max": "100"}),
            "churn_m3_vol_pct": forms.NumberInput(
                attrs={"step": "0.01", "min": "0", "max": "100"}
            ),
            "spd_pct": forms.NumberInput(attrs={"step": "0.01", "min": "0", "max": "100"}),
            "fpd_pct": forms.NumberInput(attrs={"step": "0.01", "min": "0", "max": "100"}),
            "aproveitamento_pct": forms.NumberInput(
                attrs={"step": "0.01", "min": "0", "max": "100"}
            ),
            "observacao": forms.Textarea(attrs={"rows": 2}),
        }


class BkoAbrirCompetenciaForm(forms.Form):
    anomes = forms.IntegerField(
        label="Competência (AAAAMM)",
        min_value=202001,
        max_value=209912,
        widget=forms.NumberInput(attrs={"placeholder": "202611"}),
    )


class BkoMatchImportForm(forms.Form):
    arquivo = forms.FileField(
        label="Planilha Match Serasa",
        help_text="CSV ou Excel com colunas: codigo_pdv (ou pdv/nome) e match_pct.",
    )
