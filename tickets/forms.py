from __future__ import annotations

from decimal import Decimal

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm
from django.utils import timezone

from gestao.models import Destinatario
from .demanda_campos import LABELS_SIMPLES, LABELS_POR_TIPO, campos_resposta, montar_texto_retorno, schema_tipo
from .models import (
    Anexo,
    CoberturaParceiro,
    ContatoParceiro,
    Mascara,
    Mensagem,
    Parceiro,
    PerfilStaff,
    ProblemaChamadoTI,
    ProblemaMobilidade,
    Recorrencia,
    StatusTicket,
    Ticket,
    TipoDemanda,
    tipos_demanda_ordenados,
)


MOTIVO_REPARO_CHOICES = [
    ("", "Selecione"),
    ("Internet não funciona (total)", "Internet não funciona (total)"),
    ("Internet com lentidão", "Internet com lentidão"),
    ("outro", "Outra (descreva abaixo)"),
]


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    """Aceita um ou vários arquivos (FileField padrão quebra com getlist)."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput())
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single_file_clean = super().clean
        if isinstance(data, (list, tuple)):
            result = [single_file_clean(d, initial) for d in data]
            # Sem arquivos e campo opcional: lista vazia (não None).
            if not result and not self.required:
                return []
            return result
        return [single_file_clean(data, initial)]


class LoginForm(AuthenticationForm):
    username = forms.CharField(
        label="Código PDV ou usuário",
        widget=forms.TextInput(attrs={"autofocus": True, "autocomplete": "username"}),
    )
    password = forms.CharField(
        label="Senha",
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )
    error_messages = {
        "invalid_login": "Usuário ou senha inválidos.",
        "inactive": "Usuário ou senha inválidos.",
    }

    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        from .acesso import parceiro_de, tem_acesso_interno

        if tem_acesso_interno(user):
            return
        pdv = parceiro_de(user)
        if pdv and pdv.ativo:
            return
        raise forms.ValidationError(
            self.error_messages["invalid_login"],
            code="sem_acesso",
        )


class ParceiroForm(forms.ModelForm):
    class Meta:
        model = Parceiro
        fields = [
            "codigo_pdv",
            "nome",
            "razao_social",
            "data_credenciamento",
            "endereco",
            "emails_empresario",
            "ativo",
            "bko_ativo",
            "especialista",
        ]
        help_texts = {
            "razao_social": (
                "Igual à coluna Razão Social do Sysmap/Supply e do comissionamento. "
                "Usada para vincular terceiros e filtrar o ciclo de comissões."
            ),
            "especialista": "Quem trata as demandas deste PDV.",
            "data_credenciamento": (
                "Define Regular (>6 meses) ou Iniciante (≤6 meses) no ranking de VB."
            ),
            "emails_empresario": "Separe vários e-mails com vírgula ou uma linha por endereço.",
            "bko_ativo": (
                "Lista oficial de participantes do Projeto BKO. "
                "Qualificação para entrar/sair é derivada da faixa da competência."
            ),
        }
        widgets = {
            "endereco": forms.Textarea(attrs={"rows": 3}),
            "emails_empresario": forms.Textarea(attrs={"rows": 2, "placeholder": "a@loja.com, b@loja.com"}),
            "data_credenciamento": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from .acesso import qs_equipe

        campo = self.fields["especialista"]
        campo.queryset = qs_equipe()
        campo.required = False
        campo.empty_label = "Sem especialista"
        campo.label_from_instance = lambda u: (
            f"{(u.get_full_name() or u.username).strip()} · {u.perfil_staff.get_papel_display()}"
            if getattr(u, "perfil_staff", None)
            else (u.get_full_name() or u.username)
        )


class EspecialistaForm(forms.Form):
    first_name = forms.CharField(label="Nome", max_length=150)
    username = forms.CharField(label="Usuário (login)", max_length=150)
    email = forms.EmailField(label="E-mail", required=False)
    password = forms.CharField(
        label="Senha",
        widget=forms.PasswordInput,
        required=False,
        help_text="Deixe em branco para manter a senha atual.",
    )
    fte = forms.DecimalField(
        label="FTE",
        max_digits=3,
        decimal_places=2,
        required=False,
        initial=Decimal("1.00"),
        min_value=Decimal("0.01"),
        max_value=Decimal("9.99"),
        help_text="1.00 representa tempo integral e 0.5 representa meio período.",
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0.01", "max": "9.99"}),
    )
    is_active = forms.BooleanField(label="Ativo", required=False, initial=True)
    papel = forms.ChoiceField(
        label="Papel",
        choices=PerfilStaff.Papel.choices,
        initial=PerfilStaff.Papel.ESPECIALISTA,
        required=False,
        help_text=(
            "Admin vê tudo. Gerência vê a própria gerência e reseta senhas dela. "
            "Especialista vê só os PDVs em que é o responsável."
        ),
    )
    eh_admin = forms.BooleanField(
        label="Admin — vê todos os tickets",
        required=False,
        help_text="Legado do formulário; o campo Papel prevalece.",
    )
    whatsapp = forms.CharField(
        label="WhatsApp do especialista",
        max_length=40,
        required=False,
        help_text=(
            "Celular com DDI, só números. Ex.: 5531999999999. "
            "Quem não é admin recebe as máscaras de Gestão neste número, não nos grupos dos PDVs."
        ),
        widget=forms.TextInput(attrs={"placeholder": "5531999999999"}),
    )
    gerencia = forms.CharField(
        label="Gerência (OSAB)",
        max_length=120,
        required=False,
        help_text=(
            "Mesmo valor da coluna GERENCIA da OSAB. Em Gestão, Meus parceiros e "
            "Outros especialistas só mostram PDVs desta gerência."
        ),
        widget=forms.TextInput(attrs={"placeholder": "Ex.: MG INTERIOR"}),
    )
    ausente = forms.BooleanField(
        label="Ausente (férias, day off…)",
        required=False,
        help_text=(
            "Continua sendo o especialista dos PDVs, mas os tickets também passam a cair "
            "na fila de quem for escolhido para cobrir."
        ),
        widget=forms.CheckboxInput(attrs={"id": "id_ausente"}),
    )
    ausencia_motivo = forms.ChoiceField(
        label="Motivo",
        choices=[("", "Selecione…"), *PerfilStaff.MotivoAusencia.choices],
        required=False,
        widget=forms.Select(attrs={"class": "fila-pick", "id": "id_ausencia_motivo"}),
    )
    ausente_ate = forms.DateField(
        label="Ausente até (opcional)",
        required=False,
        help_text="Último dia da ausência. Depois dessa data a cobertura encerra sozinha.",
        widget=forms.DateInput(attrs={"type": "date", "id": "id_ausente_ate"}, format="%Y-%m-%d"),
    )
    cobertura = forms.ModelChoiceField(
        label="Quem vai cobrir (padrão)",
        queryset=get_user_model().objects.none(),
        required=False,
        empty_label="Selecione quem vai cobrir…",
        help_text="Vale para os PDVs que ficarem sem um especialista próprio na lista abaixo.",
        widget=forms.Select(attrs={"class": "fila-pick", "id": "id_cobertura"}),
    )
    tipo_destino_mascara = forms.ChoiceField(
        label="Para onde vai a máscara",
        choices=PerfilStaff.TipoDestinoMascara.choices,
        initial=PerfilStaff.TipoDestinoMascara.PROPRIO,
        required=False,
        widget=forms.Select(attrs={"class": "fila-pick", "id": "id_tipo_destino_mascara"}),
    )
    mascara_grupo = forms.ModelChoiceField(
        label="Grupo de WhatsApp",
        queryset=Destinatario.objects.none(),
        required=False,
        empty_label="Selecione um grupo de WhatsApp...",
        widget=forms.Select(attrs={"class": "fila-pick", "id": "id_mascara_grupo"}),
    )
    mascara_grupo_custom = forms.CharField(
        label="Ou digite o JID do grupo",
        max_length=120,
        required=False,
        help_text="Ex.: 1203630283749281@g.us",
        widget=forms.TextInput(attrs={"placeholder": "Ex.: 1203630283749281@g.us", "id": "id_mascara_grupo_custom"}),
    )
    mascara_numero = forms.CharField(
        label="Número individual (WhatsApp)",
        max_length=40,
        required=False,
        help_text="Número com DDI, só dígitos. Ex.: 5531999999999",
        widget=forms.TextInput(attrs={"placeholder": "5531999999999", "id": "id_mascara_numero"}),
    )
    mascara_numero_nome = forms.CharField(
        label="Nome do contato individual",
        max_length=120,
        required=False,
        help_text="Nome ou descrição do contato (opcional).",
        widget=forms.TextInput(attrs={"placeholder": "Ex.: Backoffice Central", "id": "id_mascara_numero_nome"}),
    )

    def __init__(self, *args, instance=None, **kwargs):
        self.instance = instance
        if instance and "initial" not in kwargs:
            perfil = getattr(instance, "perfil_staff", None)
            kwargs["initial"] = {
                "first_name": instance.first_name,
                "username": instance.username,
                "email": instance.email,
                "is_active": instance.is_active,
                "papel": getattr(perfil, "papel", None) or PerfilStaff.Papel.ESPECIALISTA,
                "eh_admin": bool(
                    perfil and perfil.papel == PerfilStaff.Papel.GESTOR
                ),
                "fte": getattr(perfil, "fte", Decimal("1.00")),
                "whatsapp": getattr(perfil, "whatsapp", "") or "",
                "gerencia": getattr(perfil, "gerencia", "") or "",
                "tipo_destino_mascara": getattr(perfil, "tipo_destino_mascara", PerfilStaff.TipoDestinoMascara.PROPRIO) or PerfilStaff.TipoDestinoMascara.PROPRIO,
                "mascara_grupo": getattr(perfil, "mascara_grupo_id", None),
                "mascara_grupo_custom": getattr(perfil, "mascara_grupo_custom", "") or "",
                "mascara_numero": getattr(perfil, "mascara_numero", "") or "",
                "mascara_numero_nome": getattr(perfil, "mascara_numero_nome", "") or "",
                "ausente": bool(getattr(perfil, "ausente", False)),
                "ausencia_motivo": getattr(perfil, "ausencia_motivo", "") or "",
                "ausente_ate": getattr(perfil, "ausente_ate", None),
                "cobertura": getattr(perfil, "cobertura_id", None),
            }
        super().__init__(*args, **kwargs)
        User = get_user_model()
        candidatos = User.objects.filter(is_active=True, perfil_staff__isnull=False).select_related(
            "perfil_staff"
        )
        if instance is not None:
            candidatos = candidatos.exclude(pk=instance.pk)
        self.fields["cobertura"].queryset = candidatos.order_by("first_name", "username")
        self.fields["cobertura"].label_from_instance = lambda u: (
            f"{(u.get_full_name() or u.username).strip()} · {u.perfil_staff.get_papel_display()}"
        )
        self.fields["mascara_grupo"].queryset = Destinatario.objects.filter(
            tipo=Destinatario.TipoDestino.GRUPO, ativo=True, owner__isnull=True
        ).select_related("parceiro").order_by("nome")
        self.fields["mascara_grupo"].label_from_instance = lambda obj: (
            f"{obj.nome} ({obj.parceiro.nome})" if getattr(obj, "parceiro_id", None) and obj.parceiro else obj.nome
        )
        if instance is None:
            self.fields["password"].required = True
            self.fields["password"].help_text = "Senha inicial do especialista."
            self.fields["password"].widget = forms.PasswordInput()

    def clean_username(self):
        User = get_user_model()
        username = (self.cleaned_data.get("username") or "").strip()
        qs = User.objects.filter(username__iexact=username)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        outro = qs.first()
        if outro:
            raise forms.ValidationError(
                f"Já existe um usuário com o login “{outro.username}”. "
                "Esse é outro acesso (não este especialista). "
                "Se for o seu usuário de admin, altere em Meu perfil."
            )
        return username

    def clean(self):
        cleaned = super().clean()
        papel = cleaned.get("papel") or (
            PerfilStaff.Papel.GESTOR if cleaned.get("eh_admin") else PerfilStaff.Papel.ESPECIALISTA
        )
        cleaned["papel"] = papel
        if papel == PerfilStaff.Papel.GERENCIA and not (cleaned.get("gerencia") or "").strip():
            self.add_error("gerencia", "Informe a gerência deste perfil.")
        if cleaned.get("ausente"):
            mapa, erros = self._coberturas_por_parceiro(cleaned.get("cobertura"))
            cleaned["coberturas_parceiros"] = mapa
            for erro in erros:
                self.add_error(None, erro)
            if not cleaned.get("cobertura") and not mapa:
                self.add_error(
                    "cobertura",
                    "Escolha quem vai cobrir, no padrão ou em cada parceiro.",
                )
            ate = cleaned.get("ausente_ate")
            if ate and ate < timezone.localdate():
                self.add_error("ausente_ate", "A data final da ausência já passou.")
        if not self.instance:
            return cleaned

        perfil = getattr(self.instance, "perfil_staff", None)
        if not perfil or perfil.papel != PerfilStaff.Papel.GESTOR:
            return cleaned
        outros_admins = PerfilStaff.objects.filter(
            papel=PerfilStaff.Papel.GESTOR
        ).exclude(user_id=self.instance.pk)
        if outros_admins.exists():
            return cleaned
        if papel != PerfilStaff.Papel.GESTOR:
            self.add_error(
                "papel",
                "Não é possível remover o último admin. Marque outra pessoa como admin antes.",
            )
            self.add_error(
                "eh_admin",
                "Não é possível remover o último admin. Marque outra pessoa como admin antes.",
            )
        if not cleaned.get("is_active"):
            self.add_error(
                "is_active",
                "Não é possível inativar o último admin.",
            )
        return cleaned

    def save(self):
        User = get_user_model()

        dados = self.cleaned_data
        papel = dados.get("papel") or (
            PerfilStaff.Papel.GESTOR if dados.get("eh_admin") else PerfilStaff.Papel.ESPECIALISTA
        )
        if self.instance:
            user = self.instance
            user.first_name = dados["first_name"]
            user.username = dados["username"]
            user.email = dados.get("email") or ""
            user.is_active = dados.get("is_active", True)
            if dados.get("password"):
                user.set_password(dados["password"])
            user.is_staff = True
            user.save()
        else:
            user = User.objects.create_user(
                username=dados["username"],
                password=dados["password"],
                first_name=dados["first_name"],
                email=dados.get("email") or "",
                is_staff=True,
                is_active=True,
            )
        ausente = bool(dados.get("ausente")) and papel == PerfilStaff.Papel.ESPECIALISTA
        perfil, _ = PerfilStaff.objects.update_or_create(
            user=user,
            defaults={
                "ausente": ausente,
                "ausencia_motivo": (dados.get("ausencia_motivo") or "") if ausente else "",
                "ausente_ate": dados.get("ausente_ate") if ausente else None,
                "cobertura": dados.get("cobertura") if ausente else None,
                "papel": papel,
                "fte": dados.get("fte") or Decimal("1.00"),
                "whatsapp": (dados.get("whatsapp") or "").strip(),
                "gerencia": (dados.get("gerencia") or "").strip()[:120],
                "tipo_destino_mascara": dados.get("tipo_destino_mascara") or PerfilStaff.TipoDestinoMascara.PROPRIO,
                "mascara_grupo": dados.get("mascara_grupo"),
                "mascara_grupo_custom": (dados.get("mascara_grupo_custom") or "").strip(),
                "mascara_numero": (dados.get("mascara_numero") or "").strip(),
                "mascara_numero_nome": (dados.get("mascara_numero_nome") or "").strip()[:120],
            },
        )
        user.perfil_staff = perfil
        self._salvar_coberturas_parceiros(perfil, ausente, dados)
        if papel == PerfilStaff.Papel.ESPECIALISTA:
            from gestao.destinatarios_especialista import sincronizar_destinatarios_especialistas

            sincronizar_destinatarios_especialistas(
                Parceiro.objects.filter(especialista=user)
            )
        return user

    def _parceiros_da_cobertura(self):
        if not self.instance:
            return Parceiro.objects.none()
        return Parceiro.objects.filter(especialista=self.instance).order_by("nome")

    def _candidatos_cobertura(self):
        User = get_user_model()
        qs = User.objects.filter(is_active=True, perfil_staff__isnull=False)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        return qs

    def _coberturas_por_parceiro(self, padrao):
        """Lê o especialista de cada PDV. Sem escolha no PDV, usa o padrão."""
        mapa = {}
        erros = []
        candidatos = {u.pk: u for u in self._candidatos_cobertura()}
        for parceiro in self._parceiros_da_cobertura():
            bruto = (self.data.get(f"cobertura_parceiro_{parceiro.pk}") or "").strip()
            escolhido = None
            if bruto:
                try:
                    escolhido = candidatos.get(int(bruto))
                except (TypeError, ValueError):
                    escolhido = None
                if escolhido is None:
                    erros.append(
                        f"Escolha um especialista válido para cobrir {parceiro.nome}."
                    )
                    continue
            elif padrao is not None:
                escolhido = padrao
            if escolhido is None:
                erros.append(f"Escolha quem vai cobrir {parceiro.nome}.")
                continue
            mapa[parceiro.pk] = escolhido
        return mapa, erros

    def _salvar_coberturas_parceiros(self, perfil, ausente, dados):
        if not ausente:
            CoberturaParceiro.objects.filter(perfil=perfil).delete()
            return
        mapa = dados.get("coberturas_parceiros") or {}
        if not mapa and dados.get("cobertura"):
            mapa = {
                parceiro.pk: dados["cobertura"]
                for parceiro in self._parceiros_da_cobertura()
            }
        vistos = []
        for parceiro_id, cobertura in mapa.items():
            CoberturaParceiro.objects.update_or_create(
                perfil=perfil,
                parceiro_id=parceiro_id,
                defaults={"cobertura": cobertura},
            )
            vistos.append(parceiro_id)
        CoberturaParceiro.objects.filter(perfil=perfil).exclude(parceiro_id__in=vistos).delete()
        if not perfil.cobertura_id and mapa:
            perfil.cobertura = next(iter(mapa.values()))
            perfil.save(update_fields=["cobertura"])


class StaffPerfilForm(forms.Form):
    first_name = forms.CharField(label="Nome", max_length=150)
    username = forms.CharField(
        label="Usuário (login)",
        max_length=150,
        help_text="Este login precisa ser exclusivo neste banco. Não use o de outra conta.",
    )
    email = forms.EmailField(label="E-mail", required=False)
    password = forms.CharField(
        label="Senha",
        widget=forms.PasswordInput,
        required=False,
        help_text="Deixe em branco para manter a senha atual.",
    )
    whatsapp = forms.CharField(
        label="WhatsApp",
        max_length=40,
        required=False,
        help_text="Se você não for admin, as máscaras de Gestão chegam neste número (DDI, só dígitos). Ex.: 5531999999999.",
        widget=forms.TextInput(attrs={"placeholder": "5531999999999"}),
    )
    tipo_destino_mascara = forms.ChoiceField(
        label="Para onde vai a máscara",
        choices=PerfilStaff.TipoDestinoMascara.choices,
        initial=PerfilStaff.TipoDestinoMascara.PROPRIO,
        required=False,
        widget=forms.Select(attrs={"class": "fila-pick", "id": "id_perfil_tipo_destino_mascara"}),
    )
    mascara_grupo = forms.ModelChoiceField(
        label="Grupo de WhatsApp",
        queryset=Destinatario.objects.none(),
        required=False,
        empty_label="Selecione um grupo de WhatsApp...",
        widget=forms.Select(attrs={"class": "fila-pick", "id": "id_perfil_mascara_grupo"}),
    )
    mascara_grupo_custom = forms.CharField(
        label="Ou digite o JID do grupo",
        max_length=120,
        required=False,
        help_text="Ex.: 1203630283749281@g.us",
        widget=forms.TextInput(attrs={"placeholder": "Ex.: 1203630283749281@g.us", "id": "id_perfil_mascara_grupo_custom"}),
    )
    mascara_numero = forms.CharField(
        label="Número individual (WhatsApp)",
        max_length=40,
        required=False,
        help_text="Número com DDI, só dígitos. Ex.: 5531999999999",
        widget=forms.TextInput(attrs={"placeholder": "5531999999999", "id": "id_perfil_mascara_numero"}),
    )
    mascara_numero_nome = forms.CharField(
        label="Nome do contato individual",
        max_length=120,
        required=False,
        help_text="Nome ou descrição do contato (opcional).",
        widget=forms.TextInput(attrs={"placeholder": "Ex.: Backoffice Central", "id": "id_perfil_mascara_numero_nome"}),
    )

    def __init__(self, *args, instance=None, **kwargs):
        self.instance = instance
        if instance and "initial" not in kwargs:
            perfil = getattr(instance, "perfil_staff", None)
            kwargs["initial"] = {
                "first_name": instance.first_name,
                "username": instance.username,
                "email": instance.email,
                "whatsapp": getattr(perfil, "whatsapp", "") or "",
                "tipo_destino_mascara": getattr(perfil, "tipo_destino_mascara", PerfilStaff.TipoDestinoMascara.PROPRIO) or PerfilStaff.TipoDestinoMascara.PROPRIO,
                "mascara_grupo": getattr(perfil, "mascara_grupo_id", None),
                "mascara_grupo_custom": getattr(perfil, "mascara_grupo_custom", "") or "",
                "mascara_numero": getattr(perfil, "mascara_numero", "") or "",
                "mascara_numero_nome": getattr(perfil, "mascara_numero_nome", "") or "",
            }
        super().__init__(*args, **kwargs)
        self.fields["mascara_grupo"].queryset = Destinatario.objects.filter(
            tipo=Destinatario.TipoDestino.GRUPO, ativo=True, owner__isnull=True
        ).select_related("parceiro").order_by("nome")
        self.fields["mascara_grupo"].label_from_instance = lambda obj: (
            f"{obj.nome} ({obj.parceiro.nome})" if getattr(obj, "parceiro_id", None) and obj.parceiro else obj.nome
        )

    def clean_username(self):
        User = get_user_model()
        username = (self.cleaned_data.get("username") or "").strip()
        qs = User.objects.filter(username__iexact=username)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError(
                f"O login “{username}” já pertence a outra conta. "
                "Se for a sua, saia e entre com esse usuário. "
                "Não copie o login de outra pessoa nesta tela."
            )
        return username

    def save(self):
        user = self.instance
        dados = self.cleaned_data
        user.first_name = dados["first_name"]
        user.username = dados["username"]
        user.email = dados.get("email") or ""
        if dados.get("password"):
            user.set_password(dados["password"])
        user.save()
        perfil = getattr(user, "perfil_staff", None)
        if perfil is not None:
            perfil.whatsapp = (dados.get("whatsapp") or "").strip()
            perfil.tipo_destino_mascara = dados.get("tipo_destino_mascara") or PerfilStaff.TipoDestinoMascara.PROPRIO
            perfil.mascara_grupo = dados.get("mascara_grupo")
            perfil.mascara_grupo_custom = (dados.get("mascara_grupo_custom") or "").strip()
            perfil.mascara_numero = (dados.get("mascara_numero") or "").strip()
            perfil.mascara_numero_nome = (dados.get("mascara_numero_nome") or "").strip()[:120]
            perfil.save(update_fields=[
                "whatsapp",
                "tipo_destino_mascara",
                "mascara_grupo",
                "mascara_grupo_custom",
                "mascara_numero",
                "mascara_numero_nome",
            ])
            if perfil.papel == PerfilStaff.Papel.ESPECIALISTA:
                from gestao.destinatarios_especialista import sincronizar_destinatarios_especialistas

                sincronizar_destinatarios_especialistas(
                    Parceiro.objects.filter(especialista=user)
                )
        return user


class ContatoParceiroForm(forms.ModelForm):
    class Meta:
        model = ContatoParceiro
        fields = ["nome", "email", "telefone", "cargo", "ativo"]
        labels = {
            "telefone": "WhatsApp / telefone",
            "cargo": "Cargo",
        }
        help_texts = {
            "cargo": "OSAB vai para o Empresário (e para o especialista do PDV). Backoffice não recebe.",
        }
        widgets = {
            "cargo": forms.Select(attrs={"class": "fila-pick"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["cargo"].choices = [("", "Selecione")] + list(
            ContatoParceiro.Cargo.choices
        )
        self.fields["cargo"].required = False

    def clean_ativo(self):
        # checkbox: se ausente no POST, fica False
        return self.data.get("ativo") in {"on", "true", "1", True, "True"}


class TicketCreateForm(forms.ModelForm):
    evidencias = MultipleFileField(
        required=False,
        label="Evidências (anexo)",
    )
    motivo_reparo = forms.ChoiceField(
        required=False,
        choices=MOTIVO_REPARO_CHOICES,
        label="Solicitação",
    )
    problema_ti = forms.ModelChoiceField(
        required=False,
        queryset=ProblemaChamadoTI.objects.none(),
        label="Tipo de problema",
        empty_label="Selecione o tipo de problema",
    )
    problema_mobilidade = forms.ModelChoiceField(
        required=False,
        queryset=ProblemaMobilidade.objects.none(),
        label="Problema de mobilidade",
        empty_label="Selecione o problema",
    )

    class Meta:
        model = Ticket
        fields = [
            "parceiro",
            "tipo",
            "solicitante_nome",
            "solicitante_contato",
            "pedido",
            "documento_cliente",
            "tt",
            "tt_vendedor",
            "tt_backoffice",
            "cep",
            "logradouro",
            "numero_fachada",
            "complemento",
            "bairro",
            "cidade",
            "uf",
            "endereco_completo",
            "nome_cliente",
            "data_instalacao",
            "data_desejada",
            "turno",
            "data_alternativa",
            "turno_alternativo",
            "descricao",
            "observacoes",
            "problema_ti",
            "problema_mobilidade",
            "protocolo_atendimento",
            "orientado_config_rede",
            "orientado_config_apn",
            "sa",
            "tipo_pendencia",
            "recorrencia",
            "variacao_sem_slot",
            "cargo_acesso",
            "rg",
            "email_solicitante",
        ]
        widgets = {
            "tipo": forms.Select(attrs={"id": "id_tipo", "class": "tipo-demanda"}),
            "data_desejada": forms.DateInput(attrs={"type": "date"}),
            "data_instalacao": forms.DateInput(attrs={"type": "date"}),
            "data_alternativa": forms.DateInput(attrs={"type": "date"}),
            "descricao": forms.Textarea(attrs={"rows": 2, "placeholder": "Descreva em poucas linhas"}),
            "observacoes": forms.Textarea(
                attrs={"rows": 2, "placeholder": "Complemente se precisar"}
            ),
            "uf": forms.TextInput(attrs={"maxlength": "2", "placeholder": "UF"}),
            "endereco_completo": forms.TextInput(
                attrs={"readonly": True, "placeholder": "Preenchido pelo CEP"}
            ),
            "solicitante_nome": forms.TextInput(
                attrs={"placeholder": "Quem recebe o técnico na instalação"}
            ),
            "solicitante_contato": forms.TextInput(
                attrs={
                    "type": "tel",
                    "inputmode": "tel",
                    "autocomplete": "tel",
                    "placeholder": "DDD + número do cliente",
                }
            ),
            "tipo_pendencia": forms.TextInput(
                attrs={"placeholder": "Ex.: documentação, endereço, crédito"}
            ),
            "cargo_acesso": forms.TextInput(attrs={"placeholder": "Cargo solicitado"}),
            "rg": forms.TextInput(attrs={"placeholder": "RG"}),
            "email_solicitante": forms.EmailInput(attrs={"placeholder": "email@empresa.com"}),
        }

    def __init__(self, *args, parceiro_osab=None, **kwargs):
        self.parceiro_osab = parceiro_osab
        super().__init__(*args, **kwargs)
        if "parceiro" in self.fields:
            self.fields["parceiro"].queryset = Parceiro.objects.filter(ativo=True)
            self.fields["parceiro"].empty_label = "Selecione o PDV"
        for name, label in LABELS_SIMPLES.items():
            if name in self.fields:
                self.fields[name].label = label
                self.fields[name].required = False
        self.fields["tipo"].required = True
        self.fields["tipo"].choices = [("", "Selecione o tipo...")] + tipos_demanda_ordenados()
        if "parceiro" in self.fields:
            self.fields["parceiro"].required = True
        # Placeholder amigável por campo
        if "pedido" in self.fields:
            self.fields["pedido"].widget.attrs.setdefault("placeholder", "Nº do pedido/OS")
        if "documento_cliente" in self.fields:
            self.fields["documento_cliente"].widget.attrs.setdefault("placeholder", "Somente números")
        if "tt" in self.fields:
            self.fields["tt"].widget.attrs.setdefault("placeholder", "Número da TT")
        if "tt_vendedor" in self.fields:
            self.fields["tt_vendedor"].widget.attrs.setdefault(
                "placeholder", "TT do vendedor"
            )
        if "tt_backoffice" in self.fields:
            self.fields["tt_backoffice"].widget.attrs.setdefault(
                "placeholder", "TT do backoffice de cadastro"
            )
        if "solicitante_contato" in self.fields:
            self.fields["solicitante_contato"].widget.attrs.setdefault(
                "placeholder", "DDD + número do cliente"
            )
        if "nome_cliente" in self.fields:
            self.fields["nome_cliente"].widget.attrs.setdefault(
                "placeholder", "Nome completo do cliente"
            )
        if "sa" in self.fields:
            self.fields["sa"].widget.attrs.setdefault("placeholder", "Número da SA")
        # Label padrão de documento: obrigatório só quando o schema exige
        if "documento_cliente" in self.fields:
            self.fields["documento_cliente"].label = "CPF / CNPJ"
        if "problema_ti" in self.fields:
            self.fields["problema_ti"].queryset = ProblemaChamadoTI.objects.filter(
                ativo=True
            ).order_by("ordem", "nome")
            self.fields["problema_ti"].required = False
            self.fields["problema_ti"].label = LABELS_SIMPLES.get(
                "problema_ti", "Tipo de problema"
            )
        if "problema_mobilidade" in self.fields:
            self.fields["problema_mobilidade"].queryset = ProblemaMobilidade.objects.filter(
                ativo=True
            ).order_by("ordem", "nome")
            self.fields["problema_mobilidade"].required = False
            self.fields["problema_mobilidade"].label = LABELS_SIMPLES.get(
                "problema_mobilidade", "Problema de mobilidade"
            )
        for nome_orientacao in ("orientado_config_rede", "orientado_config_apn"):
            if nome_orientacao in self.fields:
                self.fields[nome_orientacao].required = False
                self.fields[nome_orientacao].choices = [
                    ("", "Selecione"),
                    (Recorrencia.SIM, "Sim"),
                    (Recorrencia.NAO, "Não"),
                ]
        if "protocolo_atendimento" in self.fields:
            self.fields["protocolo_atendimento"].required = False
            self.fields["protocolo_atendimento"].widget.attrs.setdefault(
                "placeholder", "Número do protocolo do atendimento"
            )
        self.order_fields(
            [
                "parceiro",
                "tipo",
                "variacao_sem_slot",
                "pedido",
                "sa",
                "documento_cliente",
                "nome_cliente",
                "tt",
                "tt_vendedor",
                "tt_backoffice",
                "cargo_acesso",
                "rg",
                "email_solicitante",
                "cep",
                "logradouro",
                "numero_fachada",
                "complemento",
                "bairro",
                "cidade",
                "uf",
                "endereco_completo",
                "data_instalacao",
                "data_desejada",
                "turno",
                "solicitante_nome",
                "solicitante_contato",
                "data_alternativa",
                "turno_alternativo",
                "tipo_pendencia",
                "recorrencia",
                "motivo_reparo",
                "problema_ti",
                "problema_mobilidade",
                "protocolo_atendimento",
                "orientado_config_rede",
                "orientado_config_apn",
                "descricao",
                "observacoes",
                "evidencias",
            ]
        )

    def clean(self):
        cleaned = super().clean()
        tipo = cleaned.get("tipo")
        if not tipo:
            return cleaned
        cfg = schema_tipo(tipo)
        labels = {**LABELS_SIMPLES, **LABELS_POR_TIPO.get(tipo, {})}
        for trigger, by_val in (cfg.get("labels_se") or {}).items():
            labels.update((by_val or {}).get(cleaned.get(trigger) or "", {}) or {})
        visivel_se = cfg.get("visivel_se") or {}
        ocultos = set()
        for campo, regra in visivel_se.items():
            if cleaned.get(regra.get("campo")) != regra.get("valor"):
                ocultos.add(campo)
                if campo in cleaned:
                    cleaned[campo] = None
        for campo in cfg["obrigatorios"]:
            if campo in ocultos:
                continue
            if campo == "evidencias":
                files = cleaned.get("evidencias") or []
                if not files and self.files:
                    files = self.files.getlist("evidencias")
                if not files:
                    self.add_error("evidencias", "Anexe ao menos uma evidência.")
                continue
            valor = cleaned.get(campo)
            if valor in (None, ""):
                label = labels.get(campo, campo)
                self.add_error(campo, f"{label} é obrigatório para este tipo.")
        for campo, regra in visivel_se.items():
            if campo in ocultos:
                continue
            if cleaned.get(campo) in (None, ""):
                label = labels.get(campo, campo)
                self.add_error(campo, f"{label} é obrigatório para este tipo.")
        if tipo == TipoDemanda.REPARO:
            motivo = (cleaned.get("motivo_reparo") or "").strip()
            texto = (cleaned.get("descricao") or "").strip()
            if motivo == "outro":
                if not texto:
                    self.add_error("descricao", "Descreva a solicitação.")
            elif motivo:
                cleaned["descricao"] = motivo
            if not (cleaned.get("sa") or "").strip():
                from .services import buscar_sa_osab

                parceiro = cleaned.get("parceiro") or self.parceiro_osab
                sa = buscar_sa_osab(cleaned.get("pedido"), parceiro=parceiro)
                if sa:
                    cleaned["sa"] = sa
                    self.errors.pop("sa", None)
                else:
                    self.errors.pop("sa", None)
                    self.add_error(
                        "sa",
                        "Informe o SA. Consulte a consulta O.S. para ver o número do SA que gerou a instalação.",
                    )
            else:
                from .services import normalizar_sa

                cleaned["sa"] = normalizar_sa(cleaned.get("sa"))
        return cleaned


class TicketPublicCreateForm(TicketCreateForm):
    class Meta(TicketCreateForm.Meta):
        fields = [f for f in TicketCreateForm.Meta.fields if f != "parceiro"]


class TicketTreatForm(forms.ModelForm):
    use_required_attribute = False
    complemento_retorno = forms.CharField(
        required=False,
        label="Complemento do retorno",
        widget=forms.Textarea(
            attrs={
                "rows": 2,
                "placeholder": "Texto extra opcional para o parceiro",
            }
        ),
        help_text="Soma-se aos campos específicos acima no RETORNO.",
    )

    class Meta:
        model = Ticket
        fields = [
            "tipo",
            "status",
            "prioridade",
            "atendente",
            "solicitante_contato",
            "solicitante_nome",
            "resultado_status",
            "nota_interna",
            "destino_encaminhamento",
        ]
        widgets = {
            "tipo": forms.Select(
                attrs={"id": "id_tipo_tratamento", "data-tipo-demanda": "1"}
            ),
            "resultado_status": forms.TextInput(
                attrs={
                    "placeholder": "Ex.: SENHA RESETADA / ENDEREÇO LOCALIZADO..."
                }
            ),
            "solicitante_contato": forms.TextInput(
                attrs={"placeholder": "WhatsApp / telefone para retorno"}
            ),
            "nota_interna": forms.Textarea(attrs={"rows": 3}),
        }
        labels = {
            "tipo": "Tipo da demanda",
            "status": "Situação na fila",
            "solicitante_contato": "WhatsApp / telefone",
            "solicitante_nome": "Contato / solicitante",
            "resultado_status": "STATUS",
            "nota_interna": "DETALHES (interno)",
        }
        help_texts = {
            "tipo": "Altere se a demanda foi aberta no tipo errado. Ao salvar, campos e máscaras se atualizam.",
            "status": "Obrigatório ao salvar. Abrir o modal não muda a fila.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["tipo"].choices = tipos_demanda_ordenados()
        situacoes = [
            (valor, rotulo)
            for valor, rotulo in StatusTicket.choices
            if valor not in {StatusTicket.NOVO, StatusTicket.RETORNO_PARCEIRO}
        ]
        campo_status = self.fields["status"]
        campo_status.required = True
        campo_status.error_messages["required"] = (
            "Escolha a situação na fila. Depois de salvar, o ticket não pode permanecer como Novo."
        )
        campo_status.error_messages["invalid_choice"] = (
            "Escolha a situação na fila. Depois de salvar, o ticket não pode permanecer como Novo."
        )
        if getattr(self.instance, "status", None) in {
            StatusTicket.NOVO,
            StatusTicket.RETORNO_PARCEIRO,
        }:
            campo_status.choices = [("", "Selecione a situação")] + situacoes
            if not self.is_bound:
                campo_status.initial = ""
        else:
            campo_status.choices = situacoes
        # Em POST, usa o tipo enviado para montar os campos de resposta
        tipo = self.instance.tipo
        if self.is_bound:
            tipo = self.data.get("tipo") or tipo
        self.campos_resposta_defs = campos_resposta(tipo)
        dados = self.instance.retorno_dados or {}
        for campo in self.campos_resposta_defs:
            name = campo["name"]
            if campo.get("widget") == "textarea":
                widget = forms.Textarea(
                    attrs={
                        "rows": 3,
                        "placeholder": campo.get("placeholder", ""),
                    }
                )
            else:
                widget = forms.TextInput(
                    attrs={"placeholder": campo.get("placeholder", "")}
                )
            self.fields[name] = forms.CharField(
                required=campo.get("required", False),
                label=campo["label"],
                help_text=campo.get("help", ""),
                widget=widget,
                initial=dados.get(name, ""),
            )
        # Se já havia RETORNO livre além dos campos, mostra no complemento
        montado = montar_texto_retorno(tipo, dados)
        atual = (self.instance.resposta_publica or "").strip()
        if atual and atual != montado and not self.is_bound:
            if montado and atual.startswith(montado):
                self.fields["complemento_retorno"].initial = atual[len(montado) :].strip()
            elif not dados:
                self.fields["complemento_retorno"].initial = atual

    def clean_status(self):
        status = self.cleaned_data.get("status")
        if not status or status in {StatusTicket.NOVO, StatusTicket.RETORNO_PARCEIRO}:
            raise forms.ValidationError(
                "Escolha a situação na fila. Depois de salvar, o ticket não pode permanecer como Novo."
            )
        return status

    def retorno_dados_limpos(self) -> dict:
        dados = {}
        for campo in self.campos_resposta_defs:
            name = campo["name"]
            valor = (self.cleaned_data.get(name) or "").strip()
            if valor:
                dados[name] = valor
        return dados

    def save(self, commit=True):
        instance = super().save(commit=False)
        dados = self.retorno_dados_limpos()
        instance.retorno_dados = dados
        instance.resposta_publica = montar_texto_retorno(
            instance.tipo,
            dados,
            self.cleaned_data.get("complemento_retorno") or "",
        )
        if commit:
            instance.save()
            self.save_m2m()
        return instance


class MensagemForm(forms.ModelForm):
    class Meta:
        model = Mensagem
        fields = ["corpo", "interno"]
        widgets = {"corpo": forms.Textarea(attrs={"rows": 3, "placeholder": "Escreva a mensagem..."})}
        labels = {"interno": "Nota interna (não visível ao parceiro)"}


class AnexoForm(forms.ModelForm):
    class Meta:
        model = Anexo
        fields = ["arquivo"]


class MascaraForm(forms.ModelForm):
    class Meta:
        model = Mascara
        fields = [
            "nome",
            "destino",
            "tipos",
            "template",
            "enviar_email",
            "enviar_whatsapp",
            "ativo",
        ]
        widgets = {
            "template": forms.Textarea(attrs={"rows": 10, "class": "mono"}),
            "tipos": forms.TextInput(
                attrs={
                    "placeholder": "Ex.: prioridade_elite,agendar_reagendar (vazio = todos)"
                }
            ),
        }


class ProblemaMobilidadeForm(forms.ModelForm):
    class Meta:
        model = ProblemaMobilidade
        fields = ["nome", "ordem", "ativo"]
        widgets = {
            "nome": forms.TextInput(
                attrs={
                    "placeholder": "Ex.: Solicitação de recebimento do Chip",
                    "maxlength": "180",
                }
            ),
            "ordem": forms.NumberInput(attrs={"min": "0", "step": "1"}),
        }
        labels = {
            "nome": "Problema de mobilidade",
            "ordem": "Ordem na lista",
            "ativo": "Ativo (aparece no formulário)",
        }


class ProblemaChamadoTIForm(forms.ModelForm):
    class Meta:
        model = ProblemaChamadoTI
        fields = ["nome", "ordem", "ativo"]
        widgets = {
            "nome": forms.TextInput(
                attrs={"placeholder": "Ex.: Pedido com BA OCO", "maxlength": "180"}
            ),
            "ordem": forms.NumberInput(attrs={"min": "0", "step": "1"}),
        }
        labels = {
            "nome": "Tipo de problema",
            "ordem": "Ordem na lista",
            "ativo": "Ativo (aparece no formulário)",
        }


class FilaFiltroForm(forms.Form):
    q = forms.CharField(
        required=False,
        label="Busca",
        widget=forms.TextInput(
            attrs={
                "id": "id_q",
                "placeholder": "Protocolo, pedido, PDV…",
                "autocomplete": "off",
                "class": "fila-search",
                "aria-label": "Buscar protocolo, pedido ou PDV",
            }
        ),
    )
    status = forms.ChoiceField(
        required=False,
        choices=[("", "Todos status"), ("todos", "Todos")] + list(StatusTicket.choices),
        widget=forms.Select(attrs={"id": "id_status", "class": "fila-pick", "aria-label": "Status"}),
    )
    tipo = forms.ChoiceField(
        required=False,
        choices=[("", "Todos tipos")] + tipos_demanda_ordenados(),
        widget=forms.Select(attrs={"id": "id_tipo", "class": "fila-pick", "aria-label": "Tipo"}),
    )
    parceiro = forms.ModelChoiceField(
        required=False,
        queryset=Parceiro.objects.filter(ativo=True),
        empty_label="Todos parceiros",
        widget=forms.Select(attrs={"id": "id_parceiro", "class": "fila-pick", "aria-label": "Parceiro"}),
    )
    gerencia = forms.ChoiceField(
        required=False,
        choices=[("", "Minha gerência")],
        widget=forms.Select(attrs={"id": "id_gerencia", "class": "fila-pick", "aria-label": "Gerência"}),
    )
    especialista = forms.ChoiceField(
        required=False,
        choices=[("", "Meus parceiros")],
        label="Especialista",
        widget=forms.Select(
            attrs={"id": "id_especialista", "class": "fila-pick", "aria-label": "Especialista"}
        ),
    )
    situacao_osab = forms.ChoiceField(
        required=False,
        choices=[("", "Todas situações OSAB")],
        widget=forms.Select(
            attrs={"id": "id_situacao_osab", "class": "fila-pick", "aria-label": "Situação OSAB"}
        ),
    )

    def __init__(
        self,
        *args,
        parceiros_qs=None,
        especialistas_qs=None,
        situacoes_osab=None,
        gerencias=None,
        rotulo_minha_gerencia="Minha gerência",
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        if parceiros_qs is not None:
            self.fields["parceiro"].queryset = parceiros_qs
        from .acesso import FILA_TODOS_PARCEIROS, GERENCIA_TODAS, qs_equipe

        escolhas_ger = [("", rotulo_minha_gerencia), (GERENCIA_TODAS, "Todas as gerências")]
        for nome in gerencias or []:
            escolhas_ger.append((nome, nome))
        self.fields["gerencia"].choices = escolhas_ger

        equipe = especialistas_qs if especialistas_qs is not None else qs_equipe()
        escolhas_esp = [
            ("", "Meus parceiros"),
            (FILA_TODOS_PARCEIROS, "Todos os parceiros"),
        ]
        for usuario in equipe:
            nome = (usuario.get_full_name() or usuario.first_name or usuario.username).strip()
            escolhas_esp.append((str(usuario.pk), nome))
        self.fields["especialista"].choices = escolhas_esp
        if situacoes_osab is None:
            from gestao.models import VendaOSAB

            situacoes_osab = (
                VendaOSAB.objects.exclude(situacao="")
                .values_list("situacao", flat=True)
                .distinct()
                .order_by("situacao")
            )
        self.fields["situacao_osab"].choices = [
            ("", "Todas situações OSAB"),
            ("__sem__", "Sem OSAB"),
            *[(s, s) for s in situacoes_osab],
        ]


class DashboardFiltroForm(forms.Form):
    de = forms.DateField(
        required=False,
        label="De",
        input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(
            format="%Y-%m-%d",
            attrs={"type": "date", "class": "fila-pick"},
        ),
    )
    ate = forms.DateField(
        required=False,
        label="Até",
        input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(
            format="%Y-%m-%d",
            attrs={"type": "date", "class": "fila-pick"},
        ),
    )
    parceiro = forms.ModelChoiceField(
        required=False,
        queryset=Parceiro.objects.filter(ativo=True),
        empty_label="Todos parceiros",
        widget=forms.Select(attrs={"class": "fila-pick", "aria-label": "Parceiro"}),
    )
    especialista = forms.ModelChoiceField(
        required=False,
        queryset=get_user_model().objects.none(),
        empty_label="Todos especialistas",
        widget=forms.Select(attrs={"class": "fila-pick", "aria-label": "Especialista"}),
    )

    def __init__(self, *args, parceiros_qs=None, especialistas_qs=None, **kwargs):
        super().__init__(*args, **kwargs)
        if parceiros_qs is not None:
            self.fields["parceiro"].queryset = parceiros_qs
        if especialistas_qs is not None:
            self.fields["especialista"].queryset = especialistas_qs
        else:
            from .acesso import qs_equipe

            self.fields["especialista"].queryset = qs_equipe()
        campo = self.fields["especialista"]
        campo.label_from_instance = lambda u: (
            (u.first_name or u.get_full_name() or u.username).split()[0]
        )


class TrocaSenhaForm(forms.Form):
    senha_atual = forms.CharField(
        label="Senha atual",
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
        required=False,
    )
    senha_nova = forms.CharField(
        label="Nova senha",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        min_length=10,
        help_text="Mínimo de 10 caracteres. Não use o código do PDV nem a senha antiga.",
    )
    senha_nova2 = forms.CharField(
        label="Confirmar nova senha",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    def __init__(self, *args, user=None, exigir_atual=True, **kwargs):
        self.user = user
        self.exigir_atual = exigir_atual
        super().__init__(*args, **kwargs)
        if exigir_atual:
            self.fields["senha_atual"].required = True
        else:
            self.fields.pop("senha_atual", None)

    def clean_senha_atual(self):
        atual = self.cleaned_data.get("senha_atual") or ""
        if self.exigir_atual and self.user and not self.user.check_password(atual):
            raise forms.ValidationError("Senha atual incorreta.")
        return atual

    def clean_senha_nova(self):
        senha = self.cleaned_data.get("senha_nova") or ""
        if self.user:
            from django.contrib.auth.password_validation import validate_password

            validate_password(senha, self.user)
            if senha and senha.casefold() == (self.user.username or "").casefold():
                raise forms.ValidationError("A senha não pode ser igual ao login.")
            pdv = getattr(self.user, "parceiro_conta", None)
            try:
                token = (pdv.token_acesso or "") if pdv else ""
            except Exception:
                token = ""
            if token and senha == token:
                raise forms.ValidationError("Escolha uma senha diferente do token antigo.")
        return senha

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("senha_nova") and cleaned.get("senha_nova") != cleaned.get("senha_nova2"):
            self.add_error("senha_nova2", "As senhas não coincidem.")
        atual = cleaned.get("senha_atual")
        if atual and cleaned.get("senha_nova") == atual:
            self.add_error("senha_nova", "A nova senha precisa ser diferente da atual.")
        return cleaned

