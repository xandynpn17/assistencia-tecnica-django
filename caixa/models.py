from calendar import monthrange
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.core.exceptions import ValidationError
from django.utils import timezone

from .services.pagamentos import gerar_numero_talao_pagamento


class Caixa(models.Model):
    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="caixas",
    )
    data = models.DateField(auto_now_add=True)
    aberto = models.BooleanField(default=True)
    saldo_inicial = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    saldo_final = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    valor_contado_fisico = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    diferenca_fechamento = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    justificativa_diferenca = models.TextField(blank=True)
    conferencia_formas_pagamento = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["-data", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["empresa", "data"],
                condition=Q(empresa__isnull=False),
                name="caixa_empresa_unico_por_data",
            ),
            models.UniqueConstraint(
                fields=["data"],
                condition=Q(empresa__isnull=True),
                name="caixa_legado_unico_por_data",
            ),
            models.UniqueConstraint(
                fields=["empresa"],
                condition=Q(aberto=True, empresa__isnull=False),
                name="caixa_empresa_apenas_um_aberto",
            ),
            models.UniqueConstraint(
                fields=["aberto"],
                condition=Q(aberto=True, empresa__isnull=True),
                name="caixa_legado_apenas_um_aberto",
            ),
        ]

    def clean(self):
        super().clean()
        escopo = Caixa.objects.exclude(pk=self.pk)
        escopo = escopo.filter(empresa_id=self.empresa_id) if self.empresa_id else escopo.filter(empresa__isnull=True)
        if self.data and escopo.filter(data=self.data).exists():
            raise ValidationError({"data": "Ja existe um caixa registrado para esta data."})
        if self.aberto and escopo.filter(aberto=True).exists():
            raise ValidationError("Ja existe um caixa aberto.")

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"Caixa {self.data} - {'Aberto' if self.aberto else 'Fechado'}"


class FechamentoCaixa(models.Model):
    """Snapshot imutavel de cada fechamento ou novo fechamento da sessao."""

    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="fechamentos_caixa_versionados",
    )
    caixa = models.ForeignKey(Caixa, on_delete=models.PROTECT, related_name="fechamentos_versionados")
    versao = models.PositiveIntegerField()
    saldo_contabil = models.DecimalField(max_digits=14, decimal_places=2)
    dinheiro_esperado = models.DecimalField(max_digits=14, decimal_places=2)
    dinheiro_contado = models.DecimalField(max_digits=14, decimal_places=2)
    diferenca = models.DecimalField(max_digits=14, decimal_places=2)
    justificativa = models.TextField(blank=True)
    conferencia_formas_pagamento = models.JSONField(default=list, blank=True)
    fechado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="fechamentos_caixa_realizados",
    )
    fechado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-fechado_em", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["caixa", "versao"], name="fechamento_caixa_versao_unica"),
        ]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Fechamentos versionados sao imutaveis; reabra e gere uma nova versao.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Fechamentos versionados nao podem ser excluidos.")


class EventoSessaoCaixa(models.Model):
    TIPOS = [
        ("abertura", "Abertura"),
        ("fechamento", "Fechamento"),
        ("reabertura", "Reabertura"),
    ]

    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="eventos_sessao_caixa",
    )
    caixa = models.ForeignKey(Caixa, on_delete=models.PROTECT, related_name="eventos_sessao")
    tipo = models.CharField(max_length=12, choices=TIPOS, db_index=True)
    fechamento = models.ForeignKey(
        FechamentoCaixa,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="eventos_sessao",
    )
    motivo = models.TextField(blank=True)
    saldo_informado = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    registrado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-registrado_em", "-id"]
        indexes = [models.Index(fields=["empresa", "caixa", "tipo"], name="cx_evento_sessao_idx")]


class DivergenciaCaixa(models.Model):
    STATUS = [
        ("pendente", "Pendente de aprovacao"),
        ("aprovada", "Aprovada para investigacao"),
        ("identificada", "Origem identificada"),
        ("resolvida", "Resolvida"),
        ("estornada", "Estornada"),
    ]

    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="divergencias_caixa",
    )
    caixa = models.ForeignKey(Caixa, on_delete=models.PROTECT, related_name="divergencias_auditadas")
    fechamento = models.OneToOneField(
        FechamentoCaixa,
        on_delete=models.PROTECT,
        related_name="divergencia",
    )
    esperado = models.DecimalField(max_digits=14, decimal_places=2)
    contado = models.DecimalField(max_digits=14, decimal_places=2)
    diferenca_bruta = models.DecimalField(max_digits=14, decimal_places=2)
    valor_explicado = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    status = models.CharField(max_length=14, choices=STATUS, default="pendente", db_index=True)
    justificativa_contagem = models.TextField()
    origem_identificada = models.CharField(max_length=255, blank=True)
    observacao_analise = models.TextField(blank=True)
    criada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="divergencias_caixa_criadas",
    )
    criada_em = models.DateTimeField(auto_now_add=True)
    aprovada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="divergencias_caixa_aprovadas",
    )
    aprovada_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-caixa__data", "-id"]

    @property
    def valor_pendente(self):
        return max(Decimal("0.00"), abs(Decimal(self.diferenca_bruta)) - Decimal(self.valor_explicado or 0))


class CorrecaoRetroativaCaixa(models.Model):
    STATUS = [
        ("documentada", "Movimento existente documentado"),
        ("parcial", "Parcialmente absorvida"),
        ("absorvida", "Absorvida"),
        ("cancelada", "Cancelada"),
    ]

    empresa = models.ForeignKey(
        "configuracoes.Empresa", on_delete=models.PROTECT, related_name="correcoes_retroativas_caixa"
    )
    lancamento = models.OneToOneField(
        "LancamentoCaixa", on_delete=models.PROTECT, related_name="correcao_retroativa"
    )
    caixa_origem = models.ForeignKey(Caixa, on_delete=models.PROTECT, related_name="correcoes_retroativas")
    data_efetiva = models.DateField(db_index=True)
    valor = models.DecimalField(max_digits=14, decimal_places=2)
    tipo = models.CharField(max_length=8, choices=[("entrada", "Entrada"), ("saida", "Saida")])
    justificativa = models.TextField()
    previa_efeitos = models.JSONField(default=dict)
    status = models.CharField(max_length=12, choices=STATUS, default="documentada", db_index=True)
    chave_idempotencia = models.CharField(max_length=180, unique=True)
    criada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="correcoes_retroativas_criadas"
    )
    criada_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-data_efetiva", "-id"]


class AbsorcaoCorrecaoCaixa(models.Model):
    correcao = models.ForeignKey(
        CorrecaoRetroativaCaixa, on_delete=models.PROTECT, related_name="absorcoes"
    )
    divergencia = models.ForeignKey(
        DivergenciaCaixa, on_delete=models.PROTECT, related_name="absorcoes_correcao"
    )
    valor = models.DecimalField(max_digits=14, decimal_places=2)
    justificativa = models.TextField()
    aprovada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="absorcoes_correcao_aprovadas"
    )
    aprovada_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-aprovada_em", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["correcao", "divergencia"], name="absorcao_correcao_divergencia_unica"),
            models.CheckConstraint(condition=Q(valor__gt=0), name="absorcao_correcao_valor_positivo"),
        ]


class EfeitoCorrecaoCaixa(models.Model):
    """Impacto auditado de uma correcao sobre os campos legados de caixa fechado."""

    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="efeitos_correcao_caixa",
    )
    correcao = models.ForeignKey(
        "CorrecaoLancamentoCaixa",
        on_delete=models.PROTECT,
        related_name="efeitos_caixa",
    )
    caixa = models.ForeignKey(Caixa, on_delete=models.PROTECT, related_name="efeitos_correcao")
    fechamento_referencia = models.ForeignKey(
        FechamentoCaixa,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="efeitos_correcao",
    )
    delta = models.DecimalField(max_digits=14, decimal_places=2)
    saldo_final_anterior = models.DecimalField(max_digits=14, decimal_places=2)
    saldo_final_resultante = models.DecimalField(max_digits=14, decimal_places=2)
    diferenca_anterior = models.DecimalField(max_digits=14, decimal_places=2)
    diferenca_resultante = models.DecimalField(max_digits=14, decimal_places=2)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-criado_em", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["correcao", "caixa"], name="efeito_correcao_caixa_unico"),
        ]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Efeitos de correcao sao imutaveis.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Efeitos de correcao nao podem ser excluidos.")


class LocalDinheiroFisico(models.Model):
    TIPOS = [("gaveta", "Gaveta"), ("cofre", "Cofre"), ("outro", "Outro local")]

    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        related_name="locais_dinheiro_fisico",
    )
    nome = models.CharField(max_length=100)
    codigo = models.SlugField(max_length=60)
    tipo = models.CharField(max_length=12, choices=TIPOS)
    ativo = models.BooleanField(default=True, db_index=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tipo", "nome", "id"]
        constraints = [
            models.UniqueConstraint(fields=["empresa", "codigo"], name="local_dinheiro_empresa_codigo_unico"),
        ]

    def __str__(self):
        return self.nome


class OperacaoDinheiroFisico(models.Model):
    TIPOS = [
        ("saldo_corte", "Saldo inicial de corte"),
        ("sangria", "Sangria para cofre"),
        ("reforco", "Reforco de troco"),
        ("transferencia", "Transferencia entre locais"),
        ("ajuste", "Ajuste aprovado"),
    ]
    STATUS = [("confirmada", "Confirmada"), ("estornada", "Estornada")]

    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        related_name="operacoes_dinheiro_fisico",
    )
    caixa = models.ForeignKey(
        "Caixa",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="operacoes_dinheiro_fisico",
    )
    lancamento_caixa = models.OneToOneField(
        "LancamentoCaixa",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="operacao_dinheiro_fisico",
    )
    tipo = models.CharField(max_length=16, choices=TIPOS, db_index=True)
    data_movimento = models.DateField(db_index=True)
    descricao = models.CharField(max_length=255)
    justificativa = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=STATUS, default="confirmada", db_index=True)
    chave_idempotencia = models.CharField(max_length=180, unique=True)
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="operacoes_dinheiro_fisico_registradas",
    )
    registrado_em = models.DateTimeField(auto_now_add=True)
    estornada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="operacoes_dinheiro_fisico_estornadas",
    )
    estornada_em = models.DateTimeField(null=True, blank=True)
    motivo_estorno = models.TextField(blank=True)

    class Meta:
        ordering = ["-data_movimento", "-id"]

    def save(self, *args, **kwargs):
        if self.pk:
            campos_estorno = {"status", "estornada_por", "estornada_em", "motivo_estorno"}
            update_fields = set(kwargs.get("update_fields") or [])
            if not update_fields or not update_fields.issubset(campos_estorno):
                raise ValidationError("Operacoes fisicas confirmadas sao imutaveis; use estorno.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Operacoes fisicas nao podem ser excluidas.")


class PartidaDinheiroFisico(models.Model):
    TIPOS = [("entrada", "Entrada"), ("saida", "Saida")]

    operacao = models.ForeignKey(
        OperacaoDinheiroFisico,
        on_delete=models.PROTECT,
        related_name="partidas",
    )
    local = models.ForeignKey(
        LocalDinheiroFisico,
        on_delete=models.PROTECT,
        related_name="partidas",
    )
    tipo = models.CharField(max_length=8, choices=TIPOS)
    valor = models.DecimalField(max_digits=14, decimal_places=2)

    class Meta:
        ordering = ["operacao_id", "id"]
        constraints = [
            models.CheckConstraint(condition=Q(valor__gt=0), name="partida_dinheiro_valor_positivo"),
            models.UniqueConstraint(fields=["operacao", "local"], name="partida_dinheiro_operacao_local_unica"),
        ]

    def clean(self):
        super().clean()
        if self.operacao_id and self.local_id and self.operacao.empresa_id != self.local.empresa_id:
            raise ValidationError("A operacao e o local fisico pertencem a empresas diferentes.")

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Partidas fisicas sao imutaveis.")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Partidas fisicas nao podem ser excluidas.")


class ConfiguracaoFundoTroco(models.Model):
    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        related_name="configuracoes_fundo_troco",
    )
    local = models.OneToOneField(
        LocalDinheiroFisico,
        on_delete=models.PROTECT,
        related_name="configuracao_fundo_troco",
    )
    valor_alvo = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    atualizado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    atualizado_em = models.DateTimeField(auto_now=True)

    def clean(self):
        super().clean()
        if self.local_id and self.empresa_id != self.local.empresa_id:
            raise ValidationError("O fundo de troco e o local pertencem a empresas diferentes.")
        if Decimal(self.valor_alvo or 0) < Decimal("0.00"):
            raise ValidationError("O fundo de troco nao pode ser negativo.")


class Pagamento(models.Model):
    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="pagamentos",
    )
    caixa = models.ForeignKey("Caixa", on_delete=models.CASCADE, related_name="pagamentos", null=True, blank=True)
    ordem_servico = models.ForeignKey("ordens.OrdemServico", on_delete=models.SET_NULL, null=True, blank=True)
    stock_item = models.ForeignKey("estoque.Produto", on_delete=models.SET_NULL, null=True, blank=True)
    cliente_nome = models.CharField(max_length=120, blank=True)
    cliente = models.ForeignKey("clientes.Cliente", on_delete=models.SET_NULL, null=True, blank=True, related_name="pagamentos_identificados")
    cliente_documento = models.CharField(max_length=30, blank=True)
    cliente_telefone = models.CharField(max_length=30, blank=True)
    formas_pagamento_compostas = models.JSONField(default=list, blank=True)
    origens_compostas = models.JSONField(
        default=list,
        blank=True,
        help_text="Snapshot das OS, contas e itens de estoque liquidados no mesmo checkout.",
    )
    valor = models.DecimalField(max_digits=10, decimal_places=2)
    valor_recebido_dinheiro = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    troco_entregue = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    desconto = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    desconto_percentual = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    impostos_estimados = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    taxas_recebimento_estimadas = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    aliquota_tributaria_estimada = models.DecimalField(max_digits=7, decimal_places=3, default=0, editable=False)
    encargos_gerenciais_snapshot = models.JSONField(default=dict, blank=True, editable=False)
    forma_pagamento = models.ForeignKey(
        "FormaPagamento",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="pagamentos",
    )
    metodo = models.CharField(max_length=50, blank=True, default="")
    referencia = models.CharField(max_length=50, blank=True, null=True, help_text="Número do talão ou comprovante")
    numero_talao = models.CharField(max_length=32, unique=True, null=True, blank=True, db_index=True)
    chave_idempotencia = models.CharField(max_length=64, unique=True, null=True, blank=True, db_index=True)
    data_emissao_talao = models.DateTimeField(null=True, blank=True)
    data_competencia = models.DateField(default=timezone.localdate, db_index=True)
    data_movimento = models.DateField(default=timezone.localdate, db_index=True)
    data = models.DateTimeField(auto_now_add=True)
    observacao = models.TextField(blank=True, null=True)

    @property
    def metodo_display(self):
        if self.forma_pagamento:
            return self.forma_pagamento.nome
        return self.metodo or "-"

    @property
    def valor_liquidado(self):
        return (self.valor or Decimal("0.00")) + (self.desconto or Decimal("0.00"))

    @property
    def pagamento_misto(self):
        return len(self.formas_pagamento_compostas or []) > 1

    @property
    def composicao_pagamento_legivel(self):
        composicao = self.formas_pagamento_compostas or []
        linhas = []
        for item in composicao:
            nome = (item or {}).get("forma_nome") or "-"
            valor = Decimal(str((item or {}).get("valor") or "0"))
            referencia = (item or {}).get("referencia") or ""
            trecho = f"{nome}: R$ {valor:.2f}"
            parcelas = int((item or {}).get("parcelas") or 1)
            bandeira = (item or {}).get("bandeira") or ""
            if bandeira:
                trecho = f"{trecho} · {bandeira}"
            if parcelas > 1:
                trecho = f"{trecho} · {parcelas}x"
            if referencia:
                trecho = f"{trecho} ({referencia})"
            linhas.append(trecho)
        if linhas:
            return linhas
        if self.forma_pagamento:
            return [f"{self.forma_pagamento.nome}: R$ {Decimal(self.valor or Decimal('0.00')):.2f}"]
        return []

    @property
    def origens_compostas_legiveis(self):
        linhas = []
        for indice, item in enumerate(self.origens_compostas or []):
            tipo = (item or {}).get("tipo") or "avulso"
            descricao = (item or {}).get("descricao") or "Origem nao informada"
            valor = Decimal(str((item or {}).get("valor_bruto") or "0"))
            desconto = Decimal(str((item or {}).get("desconto") or "0"))
            linhas.append(
                {
                    "tipo": tipo,
                    "indice": indice,
                    "descricao": descricao,
                    "valor_bruto": valor,
                    "desconto": desconto,
                    "valor_liquido": max(Decimal("0.00"), valor - desconto),
                    "estornado": bool((item or {}).get("estornado")),
                    "motivo_estorno": (item or {}).get("motivo_estorno") or "",
                }
            )
        return linhas

    def __str__(self):
        origem = (
            f"OS {self.ordem_servico.numero_os}" if self.ordem_servico else
            f"Venda #{self.stock_item.id}" if self.stock_item else
            "Checkout agrupado" if self.origens_compostas else "Avulso"
        )
        return f"{origem} - {self.metodo} - {self.valor}"

    def _gerar_numero_talao(self):
        from configuracoes.models import ConfiguracaoSistema

        return gerar_numero_talao_pagamento(
            pagamento=self,
            configuracao_sistema_model=ConfiguracaoSistema,
        )

    def save(self, *args, **kwargs):
        criando = self.pk is None
        if not self.empresa_id:
            self.empresa_id = (
                getattr(self.stock_item, "empresa_id", None)
                or getattr(self.ordem_servico, "empresa_id", None)
                or getattr(self.caixa, "empresa_id", None)
            )
        if self.ordem_servico_id and not self.cliente_id and self.ordem_servico.cliente.empresa_id == self.empresa_id:
            self.cliente_id = self.ordem_servico.cliente_id
        if self.cliente_id and self.cliente.empresa_id != self.empresa_id:
            raise ValidationError("O cliente do pagamento deve pertencer à mesma empresa.")
        if self.ordem_servico_id and self.cliente_id and self.cliente_id != self.ordem_servico.cliente_id:
            raise ValidationError("O cliente informado não corresponde ao cliente da OS.")
        if self.cliente_id and criando:
            self.cliente_nome = self.cliente_nome or self.cliente.nome
            self.cliente_documento = self.cliente_documento or self.cliente.documento
            self.cliente_telefone = self.cliente_telefone or self.cliente.telefone
        super().save(*args, **kwargs)
        if not self.numero_talao and self.pk:
            self.numero_talao = self._gerar_numero_talao()
            if not self.data_emissao_talao:
                self.data_emissao_talao = self.data or timezone.now()
            super().save(update_fields=["numero_talao", "data_emissao_talao"])
        if criando and not self.encargos_gerenciais_snapshot:
            from .services.pagamentos import registrar_snapshot_encargos_pagamento

            registrar_snapshot_encargos_pagamento(self)


class CheckoutRascunho(models.Model):
    STATUS = [
        ("ativo", "Ativo"),
        ("concluido", "Concluído"),
        ("cancelado", "Cancelado"),
    ]
    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.CASCADE,
        related_name="checkouts_rascunho",
    )
    criado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="checkouts_rascunho",
    )
    nome = models.CharField(max_length=120, blank=True)
    contas_ids = models.JSONField(default=list, blank=True)
    valores_contas = models.JSONField(default=dict, blank=True)
    guia_codigo = models.CharField(max_length=32, blank=True)
    dados_pagamento = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=12, choices=STATUS, default="ativo", db_index=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-atualizado_em", "-id"]

    def __str__(self):
        return self.nome or f"Checkout em rascunho #{self.pk}"


class EstornoOrigemCheckout(models.Model):
    TIPO_ORIGEM = [("os", "Ordem de serviço"), ("produto", "Produto")]
    pagamento = models.ForeignKey(Pagamento, on_delete=models.PROTECT, related_name="estornos_origens")
    indice_origem = models.PositiveSmallIntegerField()
    tipo_origem = models.CharField(max_length=12, choices=TIPO_ORIGEM)
    descricao = models.CharField(max_length=180)
    valor_bruto = models.DecimalField(max_digits=12, decimal_places=2)
    desconto = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    valor_estornado = models.DecimalField(max_digits=12, decimal_places=2)
    reabrir_cobranca = models.BooleanField(default=True)
    motivo = models.TextField()
    estornado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="estornos_origens_checkout",
    )
    estornado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-estornado_em", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["pagamento", "indice_origem"],
                name="cx_estorno_checkout_origem_unica",
            )
        ]

    def __str__(self):
        return f"Estorno {self.pagamento_id}/{self.indice_origem} · {self.descricao}"


class FormaPagamento(models.Model):
    TIPO_CHOICES = [
        ("avista", "à vista"),
        ("aprazo", "A prazo"),
    ]
    MODALIDADE_CHOICES = [
        ("", "Não se aplica"),
        ("dinheiro", "Dinheiro"),
        ("pix", "PIX"),
        ("debito", "Cartão de débito"),
        ("credito", "Cartão de crédito"),
        ("transferencia", "Transferência"),
        ("outro", "Outro"),
    ]

    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="formas_pagamento",
    )
    conta_bancaria_liquidacao = models.ForeignKey(
        "ContaBancaria",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="formas_pagamento",
    )
    maquininha = models.ForeignKey(
        "MaquininhaPagamento",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="formas_pagamento",
    )
    nome = models.CharField(max_length=60)
    codigo = models.SlugField(max_length=40)
    tipo = models.CharField(max_length=10, choices=TIPO_CHOICES, default="avista")
    modalidade = models.CharField(max_length=20, choices=MODALIDADE_CHOICES, blank=True, default="")
    parcelas_padrao = models.PositiveSmallIntegerField(default=1)
    taxa_percentual = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    dias_recebimento = models.PositiveIntegerField(default=0)
    ativa = models.BooleanField(default=True)

    class Meta:
        ordering = ["nome"]
        constraints = [
            models.UniqueConstraint(
                fields=["empresa", "nome"],
                condition=models.Q(empresa__isnull=False),
                name="caixa_forma_empresa_nome_unico",
            ),
            models.UniqueConstraint(
                fields=["empresa", "codigo"],
                condition=models.Q(empresa__isnull=False),
                name="caixa_forma_empresa_codigo_unico",
            ),
            models.UniqueConstraint(
                fields=["nome"],
                condition=models.Q(empresa__isnull=True),
                name="caixa_forma_legado_nome_unico",
            ),
            models.UniqueConstraint(
                fields=["codigo"],
                condition=models.Q(empresa__isnull=True),
                name="caixa_forma_legado_codigo_unico",
            ),
        ]

    def __str__(self):
        return self.nome

    def clean(self):
        super().clean()
        if self.maquininha_id and self.empresa_id not in {None, self.maquininha.empresa_id}:
            raise ValidationError({"maquininha": "A maquininha pertence a outra empresa."})
        if self.conta_bancaria_liquidacao_id and self.empresa_id not in {
            None,
            self.conta_bancaria_liquidacao.empresa_id,
        }:
            raise ValidationError({"conta_bancaria_liquidacao": "A conta de liquidação pertence a outra empresa."})

    def obter_condicao_vigente(self, *, data_referencia=None, parcelas=None, bandeira=""):
        """Retorna a condição versionada da maquininha ou a taxa legada da forma."""
        data_referencia = data_referencia or timezone.localdate()
        parcelas = max(1, int(parcelas or self.parcelas_padrao or 1))
        bandeira = " ".join(str(bandeira or "").strip().split())
        if self.maquininha_id and self.modalidade:
            condicoes = self.maquininha.taxas.filter(
                modalidade=self.modalidade,
                ativo=True,
                parcelas_de__lte=parcelas,
                parcelas_ate__gte=parcelas,
                vigencia_inicio__lte=data_referencia,
            ).filter(Q(vigencia_fim__isnull=True) | Q(vigencia_fim__gte=data_referencia)).order_by(
                "-vigencia_inicio", "-id"
            )
            condicao = condicoes.filter(bandeira__iexact=bandeira).first() if bandeira else None
            # Uma condição sem bandeira funciona como fallback para todas as bandeiras.
            condicao = condicao or condicoes.filter(bandeira="").first()
            if condicao:
                return {
                    "taxa_percentual": Decimal(condicao.taxa_percentual or 0),
                    "taxa_fixa": Decimal(condicao.taxa_fixa or 0),
                    "dias_recebimento": int(condicao.dias_recebimento or 0),
                    "fonte": "maquininha",
                    "condicao_id": condicao.pk,
                    "bandeira": condicao.bandeira,
                }
        return {
            "taxa_percentual": Decimal(self.taxa_percentual or 0),
            "taxa_fixa": Decimal("0.00"),
            "dias_recebimento": int(self.dias_recebimento or 0),
            "fonte": "forma_pagamento",
            "condicao_id": None,
            "bandeira": bandeira,
        }


class AdquirentePagamento(models.Model):
    empresa = models.ForeignKey(
        "configuracoes.Empresa", on_delete=models.PROTECT, related_name="adquirentes_pagamento"
    )
    nome = models.CharField(max_length=100)
    ativo = models.BooleanField(default=True)

    class Meta:
        ordering = ["nome"]
        constraints = [
            models.UniqueConstraint(fields=["empresa", "nome"], name="cx_adquirente_empresa_nome_unico")
        ]

    def __str__(self):
        return self.nome


class MaquininhaPagamento(models.Model):
    empresa = models.ForeignKey(
        "configuracoes.Empresa", on_delete=models.PROTECT, related_name="maquininhas_pagamento"
    )
    adquirente = models.ForeignKey(AdquirentePagamento, on_delete=models.PROTECT, related_name="maquininhas")
    nome = models.CharField(max_length=100)
    conta_bancaria_liquidacao = models.ForeignKey(
        "ContaBancaria", on_delete=models.SET_NULL, null=True, blank=True, related_name="maquininhas_pagamento"
    )
    ativo = models.BooleanField(default=True)

    class Meta:
        ordering = ["adquirente__nome", "nome"]
        constraints = [
            models.UniqueConstraint(fields=["empresa", "nome"], name="cx_maquininha_empresa_nome_unico")
        ]

    def clean(self):
        super().clean()
        if self.adquirente_id and self.adquirente.empresa_id != self.empresa_id:
            raise ValidationError("A adquirente e a maquininha pertencem a empresas diferentes.")
        if self.conta_bancaria_liquidacao_id and self.conta_bancaria_liquidacao.empresa_id != self.empresa_id:
            raise ValidationError("A conta de liquidação pertence a outra empresa.")

    def __str__(self):
        return f"{self.nome} · {self.adquirente.nome}"


class TaxaMaquininha(models.Model):
    MODALIDADE_CHOICES = [("pix", "PIX"), ("debito", "Débito"), ("credito", "Crédito")]
    empresa = models.ForeignKey(
        "configuracoes.Empresa", on_delete=models.PROTECT, related_name="taxas_maquininhas"
    )
    maquininha = models.ForeignKey(MaquininhaPagamento, on_delete=models.CASCADE, related_name="taxas")
    modalidade = models.CharField(max_length=12, choices=MODALIDADE_CHOICES)
    bandeira = models.CharField(
        max_length=40,
        blank=True,
        default="",
        help_text="Opcional. Deixe vazio para uma taxa geral da modalidade.",
    )
    parcelas_de = models.PositiveSmallIntegerField(default=1)
    parcelas_ate = models.PositiveSmallIntegerField(default=1)
    taxa_percentual = models.DecimalField(max_digits=7, decimal_places=3, default=0)
    taxa_fixa = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    dias_recebimento = models.PositiveSmallIntegerField(default=0)
    vigencia_inicio = models.DateField(default=timezone.localdate, db_index=True)
    vigencia_fim = models.DateField(null=True, blank=True, db_index=True)
    ativo = models.BooleanField(default=True)

    class Meta:
        ordering = ["maquininha__nome", "modalidade", "parcelas_de", "-vigencia_inicio"]
        constraints = [
            models.UniqueConstraint(
                fields=["maquininha", "modalidade", "bandeira", "parcelas_de", "parcelas_ate", "vigencia_inicio"],
                name="cx_taxa_maq_faixa_vigencia_unica",
            ),
            models.CheckConstraint(condition=Q(parcelas_de__gte=1), name="cx_taxa_maq_parc_de_gte1"),
            models.CheckConstraint(condition=Q(parcelas_ate__gte=1), name="cx_taxa_maq_parc_ate_gte1"),
            models.CheckConstraint(condition=Q(taxa_percentual__gte=0), name="cx_taxa_maq_pct_gte0"),
            models.CheckConstraint(condition=Q(taxa_fixa__gte=0), name="cx_taxa_maq_fixa_gte0"),
        ]

    def clean(self):
        super().clean()
        self.bandeira = " ".join((self.bandeira or "").strip().split()).title()
        if self.maquininha_id and self.maquininha.empresa_id != self.empresa_id:
            raise ValidationError("A taxa e a maquininha pertencem a empresas diferentes.")
        if self.parcelas_de > self.parcelas_ate:
            raise ValidationError({"parcelas_ate": "A parcela final deve ser maior ou igual à inicial."})
        if self.modalidade in {"pix", "debito"} and (self.parcelas_de != 1 or self.parcelas_ate != 1):
            raise ValidationError("PIX e débito devem utilizar uma parcela.")
        if self.vigencia_fim and self.vigencia_fim < self.vigencia_inicio:
            raise ValidationError({"vigencia_fim": "O fim da vigência não pode ser anterior ao início."})
        if self.maquininha_id and self.modalidade and self.vigencia_inicio:
            sobrepostas = TaxaMaquininha.objects.filter(
                maquininha_id=self.maquininha_id,
                modalidade=self.modalidade,
                bandeira__iexact=self.bandeira,
                ativo=True,
                parcelas_de__lte=self.parcelas_ate,
                parcelas_ate__gte=self.parcelas_de,
            ).exclude(pk=self.pk).filter(
                Q(vigencia_fim__isnull=True) | Q(vigencia_fim__gte=self.vigencia_inicio)
            )
            if self.vigencia_fim:
                sobrepostas = sobrepostas.filter(vigencia_inicio__lte=self.vigencia_fim)
            if self.ativo and sobrepostas.exists():
                raise ValidationError(
                    "Já existe uma taxa ativa com parcelas e vigência sobrepostas para esta maquininha. "
                    "Encerre a condição anterior antes de cadastrar a nova."
                )

    def __str__(self):
        faixa = str(self.parcelas_de) if self.parcelas_de == self.parcelas_ate else f"{self.parcelas_de}-{self.parcelas_ate}"
        bandeira = f" · {self.bandeira}" if self.bandeira else ""
        return f"{self.maquininha.nome} · {self.get_modalidade_display()}{bandeira} {faixa}x · {self.taxa_percentual}%"


class CategoriaFinanceira(models.Model):
    TIPOS = [
        ("entrada", "Entrada"),
        ("saida", "Saída"),
        ("receber", "Contas a Receber"),
    ]
    CLASSIFICACAO_DESPESA_CHOICES = [
        ("nao_aplicavel", "Não se aplica"),
        ("fixa", "Fixa"),
        ("variavel", "Variável"),
        ("semivariavel", "Semivariável"),
    ]
    TRATAMENTO_RATEIO_CHOICES = [
        ("nao_ratear", "Não incluir no rateio"),
        ("estrutura_geral", "Estrutura geral da empresa"),
        ("somente_produtos", "Somente produtos"),
        ("somente_servicos", "Somente serviços"),
        ("insumos_oficina", "Insumos compartilhados da oficina"),
        ("canal_venda", "Taxa de canal/maquininha"),
        ("estoque_cmv", "Compra de estoque/CMV"),
        ("tributo", "Tributo sobre vendas"),
        ("investimento", "Investimento/imobilizado"),
    ]
    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="categorias_financeiras",
    )
    nome = models.CharField(max_length=80)
    tipo = models.CharField(max_length=10, choices=TIPOS, default="receber")
    classificacao_despesa = models.CharField(
        max_length=20,
        choices=CLASSIFICACAO_DESPESA_CHOICES,
        default="nao_aplicavel",
    )
    tratamento_rateio = models.CharField(
        max_length=24,
        choices=TRATAMENTO_RATEIO_CHOICES,
        default="nao_ratear",
        db_index=True,
    )
    ativa = models.BooleanField(default=True)

    class Meta:
        ordering = ["nome"]
        constraints = [
            models.UniqueConstraint(
                fields=["empresa", "nome", "tipo"],
                condition=models.Q(empresa__isnull=False),
                name="caixa_categoria_empresa_nome_tipo_unico",
            ),
            models.UniqueConstraint(
                fields=["nome", "tipo"],
                condition=models.Q(empresa__isnull=True),
                name="caixa_categoria_legado_nome_tipo_unico",
            ),
        ]

    def __str__(self):
        return f"{self.nome} ({self.get_tipo_display()})"


class ContaReceber(models.Model):
    TIPO_ORIGEM = [
        ("cliente_os", "Cliente OS"),
        ("garantia_fabricante", "Garantia Fabricante"),
        ("avulso", "Avulso"),
    ]
    STATUS = [
        ("aberta", "Aberta"),
        ("parcial", "Parcial"),
        ("paga", "Paga"),
        ("vencida", "Vencida"),
        ("cancelada", "Cancelada"),
    ]
    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="contas_receber",
    )
    ordem_servico = models.ForeignKey("ordens.OrdemServico", on_delete=models.SET_NULL, null=True, blank=True)
    ponto_operacional = models.ForeignKey("estoque.PontoOperacional", on_delete=models.SET_NULL, null=True, blank=True)
    categoria = models.ForeignKey(CategoriaFinanceira, on_delete=models.SET_NULL, null=True, blank=True)
    fornecedor_garantia = models.ForeignKey(
        "configuracoes.FornecedorGarantia",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="contas_receber_garantia",
    )
    marca_garantia = models.ForeignKey(
        "configuracoes.MarcaGarantia",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="contas_receber_garantia",
    )
    regra_garantia = models.ForeignKey(
        "configuracoes.RegraGarantiaMarca",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="contas_receber_garantia",
    )
    descricao = models.CharField(max_length=200)
    tipo_origem = models.CharField(max_length=24, choices=TIPO_ORIGEM, default="avulso", db_index=True)
    cliente_nome = models.CharField(max_length=120, blank=True)
    valor_original = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    valor_aberto = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    valor_aprovado_garantia = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    data_base_cobranca = models.DateField(null=True, blank=True)
    prazo_pagamento_dias = models.PositiveIntegerField(default=0)
    referencia_cobranca = models.CharField(max_length=80, blank=True)
    vencimento = models.DateField()
    status = models.CharField(max_length=12, choices=STATUS, default="aberta")
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-vencimento", "-id"]

    def __str__(self):
        return f"{self.descricao} - {self.get_status_display()} - {self.valor_aberto}"

    @property
    def eh_garantia_fabricante(self):
        return self.tipo_origem == "garantia_fabricante"

    @property
    def dias_para_vencimento(self):
        if not self.vencimento:
            return None
        return (self.vencimento - timezone.localdate()).days

    @property
    def valor_recebido_total(self):
        return max(Decimal("0.00"), (self.valor_original or Decimal("0.00")) - (self.valor_aberto or Decimal("0.00")))

    @property
    def possui_divergencia_garantia(self):
        if not self.eh_garantia_fabricante:
            return False
        valor_aprovado = Decimal(self.valor_aprovado_garantia or Decimal("0.00"))
        valor_original = Decimal(self.valor_original or Decimal("0.00"))
        return valor_aprovado > Decimal("0.00") and valor_aprovado != valor_original

    def atualizar_status_automatico(self):
        if self.status == "cancelada":
            return
        if self.valor_aberto <= Decimal("0.00"):
            self.valor_aberto = Decimal("0.00")
            self.status = "paga"
        elif self.valor_aberto < self.valor_original:
            self.status = "parcial"
        elif self.vencimento < timezone.localdate():
            self.status = "vencida"
        else:
            self.status = "aberta"


class RecebimentoConta(models.Model):
    conta = models.ForeignKey(ContaReceber, on_delete=models.CASCADE, related_name="recebimentos")
    pagamento = models.ForeignKey(Pagamento, on_delete=models.SET_NULL, null=True, blank=True)
    valor = models.DecimalField(max_digits=12, decimal_places=2)
    desconto = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    juros = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    referencia = models.CharField(max_length=60, blank=True)
    observacao = models.TextField(blank=True)
    data = models.DateTimeField(auto_now_add=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        ordering = ["-data", "-id"]

    def __str__(self):
        return f"Recebimento {self.valor} - Conta #{self.conta_id}"


class LancamentoCaixaAtivoManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(status="ativo")


class LancamentoCaixa(models.Model):
    STATUS = [("ativo", "Ativo"), ("cancelado", "Cancelado")]
    NATUREZAS = [
        ("operacional", "Operacional"),
        ("transferencia", "Transferência de tesouraria"),
        ("capital", "Capital e aportes"),
        ("devolucao_fornecedor", "Devolução de fornecedor"),
    ]
    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="lancamentos_caixa",
    )
    TIPOS = [
        ("entrada", "Entrada"),
        ("saida", "Saída"),
    ]

    caixa = models.ForeignKey(
        Caixa,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lancamentos",
    )
    conta_bancaria = models.ForeignKey(
        "ContaBancaria",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="lancamentos_financeiros",
    )
    forma_pagamento = models.ForeignKey(
        "FormaPagamento",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="lancamentos_saida",
    )
    pagamento = models.OneToOneField(
        "Pagamento",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lancamento_caixa",
    )
    pagamento_conta_pagar = models.OneToOneField(
        "PagamentoContaPagar",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lancamento_caixa",
    )
    descricao = models.CharField(max_length=200)
    categoria = models.ForeignKey(
        "CategoriaFinanceira",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lancamentos",
    )
    centro_custo = models.ForeignKey(
        "CentroCusto",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lancamentos",
    )
    valor = models.DecimalField(max_digits=10, decimal_places=2)
    tipo = models.CharField(max_length=10, choices=TIPOS)
    natureza = models.CharField(max_length=20, choices=NATUREZAS, default="operacional", db_index=True)
    data_competencia = models.DateField(default=timezone.localdate, db_index=True)
    data_movimento = models.DateField(default=timezone.localdate, db_index=True)
    data = models.DateTimeField(auto_now_add=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    status = models.CharField(max_length=12, choices=STATUS, default="ativo", db_index=True)
    cancelado_em = models.DateTimeField(null=True, blank=True)
    cancelado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lancamentos_caixa_cancelados",
    )
    motivo_cancelamento = models.TextField(blank=True)

    objects = LancamentoCaixaAtivoManager()
    todos = models.Manager()

    def __str__(self):
        return f"{self.tipo} - R${self.valor}"

    def save(self, *args, **kwargs):
        if not self.empresa_id:
            self.empresa_id = (
                getattr(self.usuario, "empresa_id", None)
                or getattr(self.caixa, "empresa_id", None)
                or getattr(self.conta_bancaria, "empresa_id", None)
            )
        return super().save(*args, **kwargs)

    @property
    def categoria_display(self):
        return getattr(self.categoria, "nome", "") or "Sem categoria"


class MovimentoFinanceiro(models.Model):
    TIPOS = [
        ("entrada", "Entrada"),
        ("saida", "Saída"),
    ]
    NATUREZAS = [
        ("operacional", "Operacional"),
        ("transferencia", "Transferência de tesouraria"),
        ("capital", "Capital e aportes"),
        ("financeiro", "Resultado financeiro"),
    ]
    STATUS = [
        ("confirmado", "Confirmado"),
        ("estornado", "Estornado"),
    ]
    ORIGENS = [
        ("pagamento", "Pagamento"),
        ("conta_pagar", "Pagamento de conta a pagar"),
        ("conciliacao_diferenca", "Diferença de conciliação"),
        ("aporte_capital", "Capital ou aporte"),
        ("lancamento_caixa", "Lançamento de caixa"),
        ("estorno", "Estorno"),
        ("ajuste", "Ajuste controlado"),
    ]
    CAMPOS_IMUTAVEIS = (
        "empresa_id",
        "caixa_id",
        "origem_tipo",
        "origem_id",
        "origem_referencia",
        "tipo",
        "natureza",
        "valor",
        "descricao",
        "data_competencia",
        "data_movimento",
        "registrado_por_id",
        "estorno_de_id",
        "chave_idempotencia",
        "metadados",
    )

    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="movimentos_financeiros",
    )
    caixa = models.ForeignKey(
        Caixa,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="movimentos_financeiros",
    )
    origem_tipo = models.CharField(max_length=30, choices=ORIGENS)
    origem_id = models.PositiveBigIntegerField(null=True, blank=True)
    origem_referencia = models.CharField(max_length=120, blank=True)
    tipo = models.CharField(max_length=10, choices=TIPOS)
    natureza = models.CharField(max_length=20, choices=NATUREZAS, default="operacional", db_index=True)
    valor = models.DecimalField(max_digits=14, decimal_places=2)
    descricao = models.CharField(max_length=255)
    data_competencia = models.DateField(db_index=True)
    data_movimento = models.DateField(db_index=True)
    registrado_em = models.DateTimeField(auto_now_add=True, db_index=True)
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="movimentos_financeiros_registrados",
    )
    status = models.CharField(max_length=12, choices=STATUS, default="confirmado", db_index=True)
    estornado_em = models.DateTimeField(null=True, blank=True)
    estornado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="movimentos_financeiros_estornados",
    )
    motivo_estorno = models.TextField(blank=True)
    estorno_de = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="movimento_estorno",
    )
    chave_idempotencia = models.CharField(max_length=160, unique=True, db_index=True)
    metadados = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-data_movimento", "-registrado_em", "-id"]
        indexes = [
            models.Index(fields=["empresa", "data_movimento"], name="cx_mov_emp_mov_idx"),
            models.Index(fields=["empresa", "data_competencia"], name="cx_mov_emp_comp_idx"),
            models.Index(fields=["origem_tipo", "origem_id"], name="cx_mov_origem_idx"),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(valor__gt=0), name="movimento_financeiro_valor_positivo"),
        ]

    def __str__(self):
        return f"{self.get_tipo_display()} R$ {self.valor} - {self.descricao}"

    def save(self, *args, **kwargs):
        if self.pk:
            anterior = type(self).objects.filter(pk=self.pk).values(*self.CAMPOS_IMUTAVEIS).first()
            if anterior and any(anterior[campo] != getattr(self, campo) for campo in self.CAMPOS_IMUTAVEIS):
                raise ValidationError("Movimentos financeiros são imutáveis; registre um estorno.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Movimentos financeiros não podem ser excluídos; registre um estorno.")


class ContaBancaria(models.Model):
    TIPOS = [("corrente", "Conta corrente"), ("poupanca", "Poupança"), ("pagamento", "Conta de pagamento")]
    empresa = models.ForeignKey("configuracoes.Empresa", on_delete=models.PROTECT, related_name="contas_bancarias")
    nome = models.CharField(max_length=100)
    banco_codigo = models.CharField(max_length=10, blank=True)
    banco_nome = models.CharField(max_length=100)
    agencia = models.CharField(max_length=30, blank=True)
    numero = models.CharField(max_length=40)
    tipo = models.CharField(max_length=15, choices=TIPOS, default="corrente")
    saldo_inicial = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    data_saldo_inicial = models.DateField(default=timezone.localdate)
    ativa = models.BooleanField(default=True)
    criada_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["nome", "id"]
        constraints = [models.UniqueConstraint(fields=["empresa", "nome"], name="conta_bancaria_empresa_nome_unico")]

    def __str__(self):
        return f"{self.nome} - {self.banco_nome}"

    @property
    def saldo_atual(self):
        realizados = self.movimentos.filter(
            data_movimento__gte=self.data_saldo_inicial,
            data_movimento__lte=timezone.localdate(),
        )
        entradas = realizados.filter(tipo="entrada").aggregate(total=models.Sum("valor"))["total"] or Decimal("0.00")
        saidas = realizados.filter(tipo="saida").aggregate(total=models.Sum("valor"))["total"] or Decimal("0.00")
        return Decimal(self.saldo_inicial or 0) + entradas - saidas

    @property
    def saldo_projetado(self):
        movimentos = self.movimentos.filter(data_movimento__gte=self.data_saldo_inicial)
        entradas = movimentos.filter(tipo="entrada").aggregate(total=models.Sum("valor"))["total"] or Decimal("0.00")
        saidas = movimentos.filter(tipo="saida").aggregate(total=models.Sum("valor"))["total"] or Decimal("0.00")
        return Decimal(self.saldo_inicial or 0) + entradas - saidas


class MovimentoBancario(models.Model):
    TIPOS = [("entrada", "Entrada"), ("saida", "Saída")]
    STATUS = [("ativo", "Ativo"), ("neutralizado", "Neutralizado por contrapartida")]
    ORIGENS = [("pagamento", "Pagamento"), ("conta_pagar", "Pagamento de conta a pagar"), ("conciliacao_diferenca", "Diferença de conciliação"), ("aporte_capital", "Aporte de capital"), ("transferencia", "Transferência"), ("lancamento_caixa", "Lançamento financeiro"), ("manual", "Manual")]
    empresa = models.ForeignKey("configuracoes.Empresa", on_delete=models.PROTECT, related_name="movimentos_bancarios")
    conta = models.ForeignKey(ContaBancaria, on_delete=models.PROTECT, related_name="movimentos")
    tipo = models.CharField(max_length=10, choices=TIPOS)
    origem_tipo = models.CharField(max_length=30, choices=ORIGENS)
    origem_id = models.PositiveBigIntegerField(null=True, blank=True)
    descricao = models.CharField(max_length=255)
    valor = models.DecimalField(max_digits=14, decimal_places=2)
    data_movimento = models.DateField(db_index=True)
    registrado_em = models.DateTimeField(auto_now_add=True)
    registrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    chave_idempotencia = models.CharField(max_length=180, unique=True)
    metadados = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=14, choices=STATUS, default="ativo", db_index=True)
    neutralizado_em = models.DateTimeField(null=True, blank=True)
    neutralizado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="movimentos_bancarios_neutralizados",
    )
    motivo_neutralizacao = models.TextField(blank=True)
    neutralizacao_de = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="movimento_neutralizador",
    )

    class Meta:
        ordering = ["-data_movimento", "-id"]
        constraints = [models.CheckConstraint(condition=Q(valor__gt=0), name="movimento_bancario_valor_positivo")]
        indexes = [models.Index(fields=["empresa", "conta", "data_movimento"], name="cx_mov_banco_data_idx")]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Movimentos bancários são imutáveis; registre o movimento inverso.")
        if self.conta_id and self.empresa_id != self.conta.empresa_id:
            raise ValidationError("A conta bancária não pertence à empresa do movimento.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Movimentos bancários não podem ser excluídos.")

    def __str__(self):
        sinal = "+" if self.tipo == "entrada" else "-"
        return f"{self.data_movimento:%d/%m/%Y} · {self.descricao} · {sinal} R$ {self.valor:.2f}"


class TransferenciaTesouraria(models.Model):
    empresa = models.ForeignKey("configuracoes.Empresa", on_delete=models.PROTECT, related_name="transferencias_tesouraria")
    conta_origem = models.ForeignKey(ContaBancaria, on_delete=models.PROTECT, null=True, blank=True, related_name="transferencias_saida")
    caixa_origem = models.ForeignKey(Caixa, on_delete=models.PROTECT, null=True, blank=True, related_name="transferencias_saida")
    conta_destino = models.ForeignKey(ContaBancaria, on_delete=models.PROTECT, null=True, blank=True, related_name="transferencias_entrada")
    caixa_destino = models.ForeignKey(Caixa, on_delete=models.PROTECT, null=True, blank=True, related_name="transferencias_entrada")
    valor = models.DecimalField(max_digits=14, decimal_places=2)
    data_movimento = models.DateField(default=timezone.localdate)
    descricao = models.CharField(max_length=255, blank=True)
    chave_idempotencia = models.CharField(max_length=160, unique=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    registrada_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-data_movimento", "-id"]
        constraints = [models.CheckConstraint(condition=Q(valor__gt=0), name="transferencia_tesouraria_valor_positivo")]

    def clean(self):
        super().clean()
        if bool(self.conta_origem_id) == bool(self.caixa_origem_id):
            raise ValidationError("Informe exatamente uma origem: conta bancária ou caixa.")
        if bool(self.conta_destino_id) == bool(self.caixa_destino_id):
            raise ValidationError("Informe exatamente um destino: conta bancária ou caixa.")
        if self.conta_origem_id and self.conta_origem_id == self.conta_destino_id:
            raise ValidationError("Origem e destino não podem ser a mesma conta.")
        if self.caixa_origem_id and self.caixa_origem_id == self.caixa_destino_id:
            raise ValidationError("Origem e destino não podem ser o mesmo caixa.")
        for endpoint in (self.conta_origem, self.conta_destino, self.caixa_origem, self.caixa_destino):
            if endpoint and endpoint.empresa_id != self.empresa_id:
                raise ValidationError("Todos os pontos da transferência devem pertencer à mesma empresa.")


class AporteCapital(models.Model):
    TIPOS = [
        ("capital_social", "Capital social inicial/aumento de capital"),
        ("adiantamento_socio", "Adiantamento para futuro aumento de capital"),
        ("emprestimo_socio", "Empréstimo de sócio"),
        ("outro", "Outra injeção de recursos"),
    ]
    empresa = models.ForeignKey("configuracoes.Empresa", on_delete=models.PROTECT, related_name="aportes_capital")
    tipo = models.CharField(max_length=24, choices=TIPOS)
    descricao = models.CharField(max_length=255)
    aportante = models.CharField(max_length=160, blank=True)
    documento_referencia = models.CharField(max_length=100, blank=True)
    valor = models.DecimalField(max_digits=14, decimal_places=2)
    data_competencia = models.DateField(db_index=True)
    data_movimento = models.DateField(db_index=True)
    conta_bancaria = models.ForeignKey(ContaBancaria, on_delete=models.PROTECT, null=True, blank=True, related_name="aportes_capital")
    caixa = models.ForeignKey(Caixa, on_delete=models.PROTECT, null=True, blank=True, related_name="aportes_capital")
    movimento_bancario = models.OneToOneField(MovimentoBancario, on_delete=models.PROTECT, null=True, blank=True, related_name="aporte_capital")
    lancamento_caixa = models.OneToOneField(LancamentoCaixa, on_delete=models.PROTECT, null=True, blank=True, related_name="aporte_capital")
    registrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    registrado_em = models.DateTimeField(auto_now_add=True)
    chave_idempotencia = models.CharField(max_length=160, unique=True)

    class Meta:
        ordering = ["-data_movimento", "-id"]
        constraints = [models.CheckConstraint(condition=Q(valor__gt=0), name="aporte_capital_valor_positivo")]

    def clean(self):
        super().clean()
        if bool(self.conta_bancaria_id) == bool(self.caixa_id):
            raise ValidationError("Informe exatamente um destino: conta bancária ou caixa.")
        destino = self.conta_bancaria or self.caixa
        if destino and destino.empresa_id != self.empresa_id:
            raise ValidationError("O destino do aporte não pertence à empresa.")
        if self.caixa_id and self.data_movimento and self.caixa.data != self.data_movimento:
            raise ValidationError(
                "Aporte em dinheiro deve usar o caixa da mesma data do movimento. "
                "Para aporte retroativo, prefira a conta bancária correspondente."
            )
        if self.caixa_id and not self.caixa.aberto:
            raise ValidationError("Não é permitido alterar um caixa físico já fechado.")

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Aportes confirmados são imutáveis; corrija mediante lançamento inverso documentado.")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Aportes confirmados não podem ser excluídos.")

    def __str__(self):
        return f"{self.get_tipo_display()} - R$ {self.valor:.2f}"


class CartaoCorporativo(models.Model):
    empresa = models.ForeignKey("configuracoes.Empresa", on_delete=models.PROTECT, related_name="cartoes_corporativos")
    nome = models.CharField(max_length=100)
    emissor = models.CharField(max_length=100)
    final = models.CharField(max_length=4)
    responsavel = models.CharField(max_length=160, blank=True)
    limite = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    dia_fechamento = models.PositiveSmallIntegerField(default=20)
    dia_vencimento = models.PositiveSmallIntegerField(default=28)
    conta_pagamento_padrao = models.ForeignKey(
        ContaBancaria, on_delete=models.PROTECT, null=True, blank=True, related_name="cartoes_corporativos"
    )
    ativo = models.BooleanField(default=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["nome", "id"]
        constraints = [models.UniqueConstraint(fields=["empresa", "nome", "final"], name="cartao_corp_empresa_nome_final_unico")]

    def clean(self):
        super().clean()
        if not 1 <= int(self.dia_fechamento or 0) <= 31 or not 1 <= int(self.dia_vencimento or 0) <= 31:
            raise ValidationError("Os dias de fechamento e vencimento devem estar entre 1 e 31.")
        if self.conta_pagamento_padrao_id and self.conta_pagamento_padrao.empresa_id != self.empresa_id:
            raise ValidationError("A conta de pagamento pertence a outra empresa.")

    def __str__(self):
        return f"{self.nome} •••• {self.final}"


class FaturaCartaoCorporativo(models.Model):
    STATUS = [("aberta", "Aberta"), ("fechada", "Fechada"), ("parcial", "Paga parcialmente"), ("paga", "Paga"), ("cancelada", "Cancelada")]
    empresa = models.ForeignKey("configuracoes.Empresa", on_delete=models.PROTECT, related_name="faturas_cartoes")
    cartao = models.ForeignKey(CartaoCorporativo, on_delete=models.PROTECT, related_name="faturas")
    competencia = models.DateField(db_index=True, help_text="Use o primeiro dia do mês da fatura.")
    data_fechamento = models.DateField()
    vencimento = models.DateField(db_index=True)
    total_informado = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    status = models.CharField(max_length=12, choices=STATUS, default="aberta", db_index=True)
    observacao = models.TextField(blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-competencia", "cartao__nome"]
        constraints = [models.UniqueConstraint(fields=["cartao", "competencia"], name="fatura_cartao_competencia_unica")]

    @property
    def total_calculado(self):
        return self.parcelas.filter(estornada_em__isnull=True).aggregate(total=models.Sum("valor"))["total"] or Decimal("0.00")

    @property
    def total_pago(self):
        return self.pagamentos.filter(estornado_em__isnull=True).aggregate(total=models.Sum("valor"))["total"] or Decimal("0.00")

    @property
    def saldo_aberto(self):
        return max(Decimal("0.00"), self.total_calculado - self.total_pago)

    @property
    def diferenca(self):
        if self.total_informado is None:
            return Decimal("0.00")
        return Decimal(self.total_informado) - self.total_calculado

    def __str__(self):
        return f"{self.cartao} — {self.competencia:%m/%Y}"


class CompraCartaoCorporativo(models.Model):
    empresa = models.ForeignKey("configuracoes.Empresa", on_delete=models.PROTECT, related_name="compras_cartao_corporativo")
    cartao = models.ForeignKey(CartaoCorporativo, on_delete=models.PROTECT, related_name="compras")
    data_compra = models.DateField(db_index=True)
    data_competencia = models.DateField(db_index=True)
    fornecedor = models.CharField(max_length=160)
    descricao = models.CharField(max_length=255)
    valor_total = models.DecimalField(max_digits=14, decimal_places=2)
    quantidade_parcelas = models.PositiveSmallIntegerField(default=1)
    categoria = models.ForeignKey("caixa.CategoriaFinanceira", on_delete=models.PROTECT, related_name="compras_cartao")
    centro_custo = models.ForeignKey("caixa.CentroCusto", on_delete=models.PROTECT, null=True, blank=True, related_name="compras_cartao")
    ordem_servico = models.ForeignKey("ordens.OrdemServico", on_delete=models.PROTECT, null=True, blank=True, related_name="compras_cartao")
    custo_os = models.OneToOneField("ordens.CustoOrdemServico", on_delete=models.PROTECT, null=True, blank=True, related_name="compra_cartao")
    documento_referencia = models.CharField(max_length=100, blank=True)
    comprovante = models.FileField(upload_to="caixa/cartoes/compras/%Y/%m/", null=True, blank=True)
    chave_idempotencia = models.CharField(max_length=160, unique=True)
    registrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    registrado_em = models.DateTimeField(auto_now_add=True)
    estornada_em = models.DateTimeField(null=True, blank=True)
    estornada_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="compras_cartao_estornadas")
    motivo_estorno = models.TextField(blank=True)

    class Meta:
        ordering = ["-data_compra", "-id"]
        constraints = [
            models.CheckConstraint(condition=Q(valor_total__gt=0), name="compra_cartao_valor_positivo"),
            models.CheckConstraint(condition=Q(quantidade_parcelas__gt=0), name="compra_cartao_parcelas_positivas"),
        ]

    def clean(self):
        super().clean()
        relacionados = (self.cartao, self.categoria, self.centro_custo, self.ordem_servico)
        if any(obj and obj.empresa_id not in {None, self.empresa_id} for obj in relacionados):
            raise ValidationError("Cartão, categoria, centro e OS devem pertencer à mesma empresa.")


class ParcelaCartaoCorporativo(models.Model):
    compra = models.ForeignKey(CompraCartaoCorporativo, on_delete=models.PROTECT, related_name="parcelas")
    fatura = models.ForeignKey(FaturaCartaoCorporativo, on_delete=models.PROTECT, related_name="parcelas")
    numero = models.PositiveSmallIntegerField()
    vencimento = models.DateField(db_index=True)
    valor = models.DecimalField(max_digits=14, decimal_places=2)
    estornada_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["vencimento", "numero"]
        constraints = [models.UniqueConstraint(fields=["compra", "numero"], name="parcela_cartao_numero_unico")]


class PagamentoFaturaCartao(models.Model):
    empresa = models.ForeignKey("configuracoes.Empresa", on_delete=models.PROTECT, related_name="pagamentos_faturas_cartao")
    fatura = models.ForeignKey(FaturaCartaoCorporativo, on_delete=models.PROTECT, related_name="pagamentos")
    conta_bancaria = models.ForeignKey(ContaBancaria, on_delete=models.PROTECT, related_name="pagamentos_faturas_cartao")
    movimento_bancario = models.OneToOneField(MovimentoBancario, on_delete=models.PROTECT, related_name="pagamento_fatura_cartao")
    data_movimento = models.DateField(db_index=True)
    valor = models.DecimalField(max_digits=14, decimal_places=2)
    referencia = models.CharField(max_length=100, blank=True)
    comprovante = models.FileField(upload_to="caixa/cartoes/pagamentos/%Y/%m/", null=True, blank=True)
    chave_idempotencia = models.CharField(max_length=160, unique=True)
    registrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    registrado_em = models.DateTimeField(auto_now_add=True)
    estornado_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-data_movimento", "-id"]
        constraints = [models.CheckConstraint(condition=Q(valor__gt=0), name="pagamento_fatura_valor_positivo")]


class MovimentoSocio(models.Model):
    TIPOS = [
        ("devolucao_afac", "Devolução de AFAC"),
        ("amortizacao_emprestimo", "Amortização de empréstimo de sócio"),
        ("retirada_capital", "Retirada / redução de capital"),
        ("juros_emprestimo", "Juros de empréstimo de sócio"),
        ("distribuicao_lucros", "Distribuicao de lucros (validacao contabil)"),
        ("adiantamento_socio", "Adiantamento ao socio"),
        ("retirada_classificar", "Retirada aguardando classificacao contabil"),
    ]
    empresa = models.ForeignKey("configuracoes.Empresa", on_delete=models.PROTECT, related_name="movimentos_socios")
    aporte_origem = models.ForeignKey(AporteCapital, on_delete=models.PROTECT, null=True, blank=True, related_name="movimentos_saida")
    tipo = models.CharField(max_length=28, choices=TIPOS)
    descricao = models.CharField(max_length=255)
    valor = models.DecimalField(max_digits=14, decimal_places=2)
    data_competencia = models.DateField(db_index=True)
    data_movimento = models.DateField(db_index=True)
    conta_bancaria = models.ForeignKey(ContaBancaria, on_delete=models.PROTECT, null=True, blank=True, related_name="movimentos_socios")
    caixa = models.ForeignKey(Caixa, on_delete=models.PROTECT, null=True, blank=True, related_name="movimentos_socios")
    movimento_bancario = models.OneToOneField(MovimentoBancario, on_delete=models.PROTECT, null=True, blank=True, related_name="movimento_socio")
    lancamento_caixa = models.OneToOneField(LancamentoCaixa, on_delete=models.PROTECT, null=True, blank=True, related_name="movimento_socio")
    documento_referencia = models.CharField(max_length=100, blank=True)
    comprovante = models.FileField(upload_to="caixa/socios/%Y/%m/", null=True, blank=True)
    chave_idempotencia = models.CharField(max_length=160, unique=True)
    registrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="movimentos_socios_registrados")
    aprovado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="movimentos_socios_aprovados")
    registrado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-data_movimento", "-id"]
        constraints = [models.CheckConstraint(condition=Q(valor__gt=0), name="movimento_socio_valor_positivo")]

    @property
    def natureza_resultado(self):
        return "operacional" if self.tipo == "juros_emprestimo" else "capital"

    def clean(self):
        super().clean()
        tipos_com_aporte = {"devolucao_afac", "amortizacao_emprestimo", "retirada_capital", "juros_emprestimo"}
        if self.tipo in tipos_com_aporte and not self.aporte_origem_id:
            raise ValidationError("Este tipo exige o aporte ou emprestimo de origem.")
        if self.aporte_origem_id and self.aporte_origem.empresa_id != self.empresa_id:
            raise ValidationError("O aporte de origem pertence a outra empresa.")
        if bool(self.conta_bancaria_id) == bool(self.caixa_id):
            raise ValidationError("Informe exatamente uma origem financeira.")


class PessoaFinanceira(models.Model):
    TIPOS = [
        ("socio", "Sócio formal"),
        ("ex_socio", "Ex-sócio"),
        ("colaborador", "Colaborador"),
        ("relacionada", "Pessoa relacionada"),
        ("terceiro", "Terceiro"),
    ]

    empresa = models.ForeignKey(
        "configuracoes.Empresa", on_delete=models.PROTECT, related_name="pessoas_financeiras"
    )
    nome = models.CharField(max_length=160)
    documento = models.CharField(max_length=20, blank=True)
    tipo = models.CharField(max_length=16, choices=TIPOS)
    inicio_vinculo = models.DateField(null=True, blank=True)
    fim_vinculo = models.DateField(null=True, blank=True)
    participacao_percentual = models.DecimalField(max_digits=7, decimal_places=4, null=True, blank=True)
    ativa = models.BooleanField(default=True)
    observacoes = models.TextField(blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["nome", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["empresa", "documento"],
                condition=~Q(documento=""),
                name="cx_pessoa_fin_empresa_documento_unico",
            )
        ]

    def clean(self):
        super().clean()
        if self.fim_vinculo and self.inicio_vinculo and self.fim_vinculo < self.inicio_vinculo:
            raise ValidationError("A data final do vínculo não pode ser anterior à data inicial.")
        if self.participacao_percentual is not None and not Decimal("0") <= self.participacao_percentual <= Decimal("100"):
            raise ValidationError("A participação deve ficar entre 0% e 100%.")

    def __str__(self):
        return f"{self.nome} · {self.get_tipo_display()}"

    def socio_formal_na_data(self, data_referencia):
        if self.tipo != "socio" or not data_referencia:
            return False
        if self.inicio_vinculo and data_referencia < self.inicio_vinculo:
            return False
        if self.fim_vinculo and data_referencia > self.fim_vinculo:
            return False
        return True


class MovimentoPessoaFinanceira(models.Model):
    DIRECOES = [
        ("empresa_deve", "Empresa deve à pessoa"),
        ("pessoa_deve", "Pessoa deve à empresa"),
    ]
    NATUREZAS = [
        ("retirada_classificar", "Retirada aguardando classificação"),
        ("pro_labore", "Pró-labore"),
        ("adiantamento_pro_labore", "Adiantamento de pró-labore"),
        ("distribuicao_lucros", "Distribuição de lucros"),
        ("adiantamento_distribuicao", "Adiantamento de distribuição"),
        ("aporte_capital", "Aporte de capital"),
        ("afac", "AFAC"),
        ("emprestimo_socio", "Empréstimo de sócio à empresa"),
        ("amortizacao", "Devolução ou amortização"),
        ("reembolso", "Reembolso de despesa comprovada"),
        ("despesa_pessoal", "Despesa pessoal paga pela empresa"),
        ("remuneracao_pendente", "Remuneração pendente de regularização"),
        ("adiantamento_colaborador", "Adiantamento a colaborador"),
        ("emprestimo_terceiro", "Empréstimo de terceiro"),
        ("devolucao_emprestimo", "Devolução de empréstimo"),
        ("valor_pessoa", "Valor a receber da pessoa"),
        ("compensacao", "Compensação de conta-corrente"),
        ("outro_pendente", "Outra natureza pendente"),
    ]
    STATUS = [
        ("pendente", "Pendente de classificação"),
        ("classificado", "Classificado"),
        ("aprovado", "Aprovado"),
        ("compensado", "Compensado"),
        ("estornado", "Estornado"),
    ]
    EXCLUSIVAS_SOCIO = {
        "retirada_classificar", "pro_labore", "adiantamento_pro_labore", "distribuicao_lucros",
        "adiantamento_distribuicao", "aporte_capital", "afac", "emprestimo_socio",
    }

    empresa = models.ForeignKey(
        "configuracoes.Empresa", on_delete=models.PROTECT, related_name="movimentos_pessoas_financeiras"
    )
    pessoa = models.ForeignKey(PessoaFinanceira, on_delete=models.PROTECT, related_name="movimentos")
    direcao = models.CharField(max_length=14, choices=DIRECOES)
    natureza_provisoria = models.CharField(max_length=32, choices=NATUREZAS)
    valor = models.DecimalField(max_digits=14, decimal_places=2)
    data_competencia = models.DateField(db_index=True)
    data_movimento = models.DateField(db_index=True)
    descricao = models.CharField(max_length=255)
    documento_referencia = models.CharField(max_length=100, blank=True)
    comprovante = models.FileField(upload_to="caixa/pessoas/%Y/%m/", null=True, blank=True)
    movimento_bancario = models.ForeignKey(
        MovimentoBancario, on_delete=models.PROTECT, null=True, blank=True, related_name="movimentos_pessoa"
    )
    lancamento_caixa = models.ForeignKey(
        LancamentoCaixa, on_delete=models.PROTECT, null=True, blank=True, related_name="movimentos_pessoa"
    )
    status = models.CharField(max_length=14, choices=STATUS, default="pendente", db_index=True)
    chave_idempotencia = models.CharField(max_length=180, unique=True)
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="movimentos_pessoas_registrados",
    )
    registrado_em = models.DateTimeField(auto_now_add=True)
    metadados = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-data_movimento", "-id"]
        constraints = [
            models.CheckConstraint(condition=Q(valor__gt=0), name="cx_mov_pessoa_valor_positivo"),
        ]
        indexes = [
            models.Index(fields=["empresa", "pessoa", "data_competencia"], name="cx_mov_pessoa_comp_idx"),
        ]

    def clean(self):
        super().clean()
        if self.pessoa_id and self.pessoa.empresa_id != self.empresa_id:
            raise ValidationError("A pessoa financeira pertence a outra empresa.")
        if (
            self.natureza_provisoria in self.EXCLUSIVAS_SOCIO
            and self.pessoa_id
            and not self.pessoa.socio_formal_na_data(self.data_movimento)
        ):
            raise ValidationError("Esta natureza é exclusiva de sócio formal com vínculo ativo.")
        if self.natureza_provisoria == "aporte_capital" and self.direcao != "empresa_deve":
            raise ValidationError("Aporte representa entrada de recurso na empresa, nunca uma saída.")

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Movimentos da conta-corrente são imutáveis; registre classificação ou compensação.")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Movimentos da conta-corrente não podem ser excluídos.")


class ClassificacaoPessoaFinanceira(models.Model):
    STATUS = [("proposta", "Proposta"), ("aprovada", "Aprovada"), ("cancelada", "Cancelada")]
    movimento = models.ForeignKey(
        MovimentoPessoaFinanceira, on_delete=models.PROTECT, related_name="classificacoes"
    )
    natureza_definitiva = models.CharField(max_length=32, choices=MovimentoPessoaFinanceira.NATUREZAS)
    valor = models.DecimalField(max_digits=14, decimal_places=2)
    competencia = models.DateField(db_index=True)
    justificativa = models.TextField()
    documento = models.FileField(upload_to="caixa/pessoas/classificacoes/%Y/%m/", null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="proposta", db_index=True)
    chave_idempotencia = models.CharField(max_length=180, unique=True)
    proposto_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="classificacoes_pessoas_propostas",
    )
    aprovado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="classificacoes_pessoas_aprovadas",
    )
    criado_em = models.DateTimeField(auto_now_add=True)
    aprovado_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-competencia", "-id"]
        constraints = [
            models.CheckConstraint(condition=Q(valor__gt=0), name="cx_class_pessoa_valor_positivo"),
        ]


class ContaInvestimento(models.Model):
    empresa = models.ForeignKey(
        "configuracoes.Empresa", on_delete=models.PROTECT, related_name="contas_investimento"
    )
    conta_bancaria = models.ForeignKey(
        ContaBancaria, on_delete=models.PROTECT, related_name="investimentos"
    )
    nome = models.CharField(max_length=120)
    instituicao = models.CharField(max_length=120)
    produto = models.CharField(max_length=80, blank=True)
    liquidez = models.CharField(max_length=80, blank=True)
    vencimento = models.DateField(null=True, blank=True)
    ativa = models.BooleanField(default=True)
    criada_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["nome", "id"]
        constraints = [
            models.UniqueConstraint(fields=["empresa", "nome"], name="cx_invest_empresa_nome_unico"),
        ]

    @property
    def saldo_principal(self):
        aplicacoes = self.movimentos.filter(tipo="aplicacao").aggregate(total=models.Sum("valor"))["total"] or Decimal("0")
        resgates = self.movimentos.filter(tipo="resgate_principal").aggregate(total=models.Sum("valor"))["total"] or Decimal("0")
        return aplicacoes - resgates

    @property
    def rendimento_liquido(self):
        ganhos = self.movimentos.filter(tipo="rendimento").aggregate(total=models.Sum("valor"))["total"] or Decimal("0")
        custos = self.movimentos.filter(tipo__in=["ir", "iof", "tarifa"]).aggregate(total=models.Sum("valor"))["total"] or Decimal("0")
        return ganhos - custos

    def clean(self):
        super().clean()
        if self.conta_bancaria_id and self.conta_bancaria.empresa_id != self.empresa_id:
            raise ValidationError("A conta bancária pertence a outra empresa.")

    def __str__(self):
        return f"{self.nome} · {self.instituicao}"


class MovimentoInvestimento(models.Model):
    TIPOS = [
        ("aplicacao", "Aplicação"),
        ("resgate_principal", "Resgate do principal"),
        ("rendimento", "Rendimento"),
        ("ir", "IR"),
        ("iof", "IOF"),
        ("tarifa", "Tarifa"),
    ]
    conta = models.ForeignKey(ContaInvestimento, on_delete=models.PROTECT, related_name="movimentos")
    tipo = models.CharField(max_length=20, choices=TIPOS)
    valor = models.DecimalField(max_digits=14, decimal_places=2)
    data_competencia = models.DateField(db_index=True)
    data_movimento = models.DateField(db_index=True)
    descricao = models.CharField(max_length=255)
    movimento_bancario = models.ForeignKey(
        MovimentoBancario, on_delete=models.PROTECT, null=True, blank=True, related_name="movimentos_investimento"
    )
    movimento_financeiro = models.ForeignKey(
        MovimentoFinanceiro, on_delete=models.PROTECT, null=True, blank=True, related_name="movimentos_investimento"
    )
    chave_idempotencia = models.CharField(max_length=180, unique=True)
    registrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    registrado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-data_movimento", "-id"]
        constraints = [models.CheckConstraint(condition=Q(valor__gt=0), name="cx_mov_invest_valor_positivo")]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Movimentos de investimento são imutáveis.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Movimentos de investimento não podem ser excluídos.")


class EstornoFinanceiroVinculado(models.Model):
    STATUS = [("pendente", "Aguardando identificação"), ("vinculado", "Vinculado"), ("cancelado", "Cancelado")]
    empresa = models.ForeignKey(
        "configuracoes.Empresa", on_delete=models.PROTECT, related_name="estornos_financeiros_vinculados"
    )
    movimento_original = models.ForeignKey(
        MovimentoFinanceiro, on_delete=models.PROTECT, null=True, blank=True, related_name="estornos_parciais"
    )
    movimento_contrapartida = models.OneToOneField(
        MovimentoFinanceiro, on_delete=models.PROTECT, null=True, blank=True,
        related_name="estorno_vinculado_origem",
    )
    valor = models.DecimalField(max_digits=14, decimal_places=2)
    data_movimento = models.DateField(db_index=True)
    motivo = models.TextField()
    referencia_externa = models.CharField(max_length=120, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="pendente", db_index=True)
    chave_idempotencia = models.CharField(max_length=180, unique=True)
    registrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    registrado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-data_movimento", "-id"]
        constraints = [models.CheckConstraint(condition=Q(valor__gt=0), name="cx_estorno_vinc_valor_positivo")]


class TransacaoAdquirente(models.Model):
    STATUS = [("a_receber", "A receber"), ("liquidada", "Liquidada"), ("chargeback", "Chargeback")]
    empresa = models.ForeignKey(
        "configuracoes.Empresa", on_delete=models.PROTECT, related_name="transacoes_adquirentes"
    )
    conta_liquidacao = models.ForeignKey(
        ContaBancaria, on_delete=models.PROTECT, related_name="transacoes_adquirente"
    )
    adquirente = models.CharField(max_length=80, default="SumUp")
    identificador_externo = models.CharField(max_length=180)
    data_venda = models.DateField(db_index=True)
    modalidade = models.CharField(max_length=80, blank=True)
    bandeira = models.CharField(max_length=40, blank=True)
    parcelas = models.PositiveSmallIntegerField(default=1)
    valor_bruto = models.DecimalField(max_digits=14, decimal_places=2)
    taxa = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    deducoes = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    valor_liquido = models.DecimalField(max_digits=14, decimal_places=2)
    status = models.CharField(max_length=12, choices=STATUS, default="a_receber", db_index=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-data_venda", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["conta_liquidacao", "identificador_externo"], name="cx_adquirente_identificador_unico"
            ),
            models.CheckConstraint(condition=Q(valor_bruto__gt=0), name="cx_adquirente_bruto_positivo"),
            models.CheckConstraint(condition=Q(valor_liquido__gte=0), name="cx_adquirente_liquido_nao_negativo"),
        ]


class ImportacaoExtratoBancario(models.Model):
    empresa = models.ForeignKey("configuracoes.Empresa", on_delete=models.PROTECT, related_name="importacoes_extrato")
    conta = models.ForeignKey(ContaBancaria, on_delete=models.PROTECT, related_name="importacoes_extrato")
    nome_arquivo = models.CharField(max_length=255)
    hash_arquivo = models.CharField(max_length=64)
    periodo_inicio = models.DateField(null=True, blank=True)
    periodo_fim = models.DateField(null=True, blank=True)
    saldo_inicial_informado = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    saldo_final_informado = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    quantidade_linhas = models.PositiveIntegerField(default=0)
    importado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    importado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-importado_em", "-id"]
        constraints = [models.UniqueConstraint(fields=["conta", "hash_arquivo"], name="extrato_conta_hash_unico")]


class FechamentoBancario(models.Model):
    STATUS = [("fechado", "Fechado"), ("reaberto", "Reaberto")]
    empresa = models.ForeignKey("configuracoes.Empresa", on_delete=models.PROTECT, related_name="fechamentos_bancarios")
    conta = models.ForeignKey(ContaBancaria, on_delete=models.PROTECT, related_name="fechamentos")
    periodo_inicio = models.DateField()
    periodo_fim = models.DateField()
    saldo_sistema = models.DecimalField(max_digits=14, decimal_places=2)
    saldo_extrato = models.DecimalField(max_digits=14, decimal_places=2)
    diferenca = models.DecimalField(max_digits=14, decimal_places=2)
    status = models.CharField(max_length=10, choices=STATUS, default="fechado", db_index=True)
    fechado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="fechamentos_bancarios")
    fechado_em = models.DateTimeField(auto_now_add=True)
    reaberto_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="fechamentos_bancarios_reabertos")
    reaberto_em = models.DateTimeField(null=True, blank=True)
    motivo_reabertura = models.TextField(blank=True)

    class Meta:
        ordering = ["-periodo_fim", "-id"]
        constraints = [models.UniqueConstraint(fields=["conta", "periodo_inicio", "periodo_fim"], name="fechamento_banco_periodo_unico")]


class LinhaExtratoBancario(models.Model):
    STATUS = [("pendente", "Pendente"), ("conciliado", "Conciliado"), ("divergente", "Divergente"), ("ignorado", "Ignorado justificadamente")]
    empresa = models.ForeignKey("configuracoes.Empresa", on_delete=models.PROTECT, related_name="linhas_extrato_bancario")
    conta = models.ForeignKey(ContaBancaria, on_delete=models.PROTECT, related_name="linhas_extrato")
    importacao = models.ForeignKey(ImportacaoExtratoBancario, on_delete=models.PROTECT, null=True, blank=True, related_name="linhas")
    identificador_externo = models.CharField(max_length=180)
    data_movimento = models.DateField(db_index=True)
    descricao = models.CharField(max_length=255)
    valor = models.DecimalField(max_digits=14, decimal_places=2, help_text="Positivo para crédito e negativo para débito.")
    status = models.CharField(max_length=12, choices=STATUS, default="pendente", db_index=True)
    movimento = models.ForeignKey(MovimentoBancario, on_delete=models.PROTECT, null=True, blank=True, related_name="linhas_extrato")
    justificativa = models.TextField(blank=True)
    importado_em = models.DateTimeField(auto_now_add=True)
    conciliado_em = models.DateTimeField(null=True, blank=True)
    conciliado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        ordering = ["-data_movimento", "-id"]
        constraints = [models.UniqueConstraint(fields=["conta", "identificador_externo"], name="extrato_conta_identificador_unico")]

    def __str__(self):
        return f"{self.data_movimento:%d/%m/%Y} · {self.descricao} · R$ {self.valor:.2f}"


class ConciliacaoBancaria(models.Model):
    STATUS = [
        ("conciliado", "Conciliado"),
        ("divergente", "Divergente justificado"),
        ("desfeito", "Desfeito"),
    ]

    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        related_name="conciliacoes_bancarias",
    )
    conta = models.ForeignKey(ContaBancaria, on_delete=models.PROTECT, related_name="conciliacoes")
    status = models.CharField(max_length=12, choices=STATUS, db_index=True)
    total_extrato = models.DecimalField(max_digits=14, decimal_places=2)
    total_movimentos = models.DecimalField(max_digits=14, decimal_places=2)
    diferenca = models.DecimalField(max_digits=14, decimal_places=2)
    justificativa = models.TextField(blank=True)
    conciliado_em = models.DateTimeField(auto_now_add=True)
    conciliado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="conciliacoes_bancarias_realizadas",
    )
    desfeito_em = models.DateTimeField(null=True, blank=True)
    desfeito_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="conciliacoes_bancarias_desfeitas",
    )
    motivo_desfazimento = models.TextField(blank=True)
    tipo_diferenca = models.CharField(
        max_length=20,
        blank=True,
        choices=[("tarifa", "Tarifa bancária"), ("juros", "Juros"), ("rendimento", "Rendimento"), ("ajuste", "Outro ajuste")],
    )
    descricao_diferenca = models.CharField(max_length=255, blank=True)
    movimento_diferenca = models.ForeignKey(
        MovimentoBancario,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="conciliacoes_com_diferenca_lancada",
    )

    class Meta:
        ordering = ["-conciliado_em", "-id"]
        indexes = [models.Index(fields=["empresa", "conta", "status"], name="cx_conc_emp_cta_st_idx")]

    def clean(self):
        super().clean()
        if self.conta_id and self.empresa_id != self.conta.empresa_id:
            raise ValidationError("A conta bancária não pertence à empresa da conciliação.")


class ConciliacaoBancariaLinha(models.Model):
    conciliacao = models.ForeignKey(ConciliacaoBancaria, on_delete=models.PROTECT, related_name="itens_extrato")
    linha = models.ForeignKey(LinhaExtratoBancario, on_delete=models.PROTECT, related_name="historico_conciliacoes")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["conciliacao", "linha"], name="conciliacao_linha_unica")
        ]

    def clean(self):
        super().clean()
        if self.conciliacao_id and self.linha_id and (
            self.conciliacao.empresa_id != self.linha.empresa_id
            or self.conciliacao.conta_id != self.linha.conta_id
        ):
            raise ValidationError("A linha do extrato não pertence à empresa e conta da conciliação.")


class ConciliacaoBancariaMovimento(models.Model):
    conciliacao = models.ForeignKey(ConciliacaoBancaria, on_delete=models.PROTECT, related_name="itens_movimento")
    movimento = models.ForeignKey(MovimentoBancario, on_delete=models.PROTECT, related_name="historico_conciliacoes")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["conciliacao", "movimento"], name="conciliacao_movimento_unico")
        ]

    def clean(self):
        super().clean()
        if self.conciliacao_id and self.movimento_id and (
            self.conciliacao.empresa_id != self.movimento.empresa_id
            or self.conciliacao.conta_id != self.movimento.conta_id
        ):
            raise ValidationError("O movimento não pertence à empresa e conta da conciliação.")


class AuditoriaFinanceira(models.Model):
    evento = models.CharField(max_length=80)
    descricao = models.CharField(max_length=255, blank=True)
    conta = models.ForeignKey(ContaReceber, on_delete=models.SET_NULL, null=True, blank=True)
    pagamento = models.ForeignKey(Pagamento, on_delete=models.SET_NULL, null=True, blank=True)
    valor = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-criado_em", "-id"]


class CentroCusto(models.Model):
    TIPO_CHOICES = [
        ("fixo", "Fixo"),
        ("variavel", "Variável"),
    ]

    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="centros_custo",
    )
    nome = models.CharField(max_length=120)
    tipo = models.CharField(max_length=20, choices=TIPO_CHOICES, default="variavel")
    ativo = models.BooleanField(default=True)

    class Meta:
        ordering = ["nome"]
        constraints = [
            models.UniqueConstraint(
                fields=["empresa", "nome"],
                condition=models.Q(empresa__isnull=False),
                name="caixa_centro_empresa_nome_unico",
            ),
            models.UniqueConstraint(
                fields=["nome"],
                condition=models.Q(empresa__isnull=True),
                name="caixa_centro_legado_nome_unico",
            ),
        ]

    def __str__(self):
        return f"{self.nome} ({self.get_tipo_display()})"


class RegraComissaoTecnico(models.Model):
    MOMENTO_LIBERACAO_CHOICES = [
        ("entregue_pago", "Somente após entrega ao cliente + pagamento"),
        ("pronto_contactado", "A partir de pronto contactado (adiantamento)"),
    ]

    usuario = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="regra_comissao")
    percentual_servico = models.DecimalField(max_digits=5, decimal_places=2, default=10)
    percentual_peca = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    momento_liberacao = models.CharField(max_length=24, choices=MOMENTO_LIBERACAO_CHOICES, default="entregue_pago")
    exigir_pagamento_para_liberar = models.BooleanField(default=True)
    comissionar_garantia = models.BooleanField(default=False)
    ativo = models.BooleanField(default=True)

    class Meta:
        ordering = ["usuario__username"]

    def __str__(self):
        return f"Comissão {self.usuario} ({self.percentual_servico}%/{self.percentual_peca}%)"


class ComissaoTecnico(models.Model):
    STATUS_CHOICES = [
        ("pendente", "Pendente"),
        ("paga", "Paga"),
        ("cancelada", "Cancelada"),
    ]

    ordem_servico = models.ForeignKey("ordens.OrdemServico", on_delete=models.CASCADE, related_name="comissoes")
    tecnico = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="comissoes_tecnico")
    regra = models.ForeignKey(RegraComissaoTecnico, on_delete=models.SET_NULL, null=True, blank=True)
    base_servico = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    base_peca = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    valor_comissao = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    considerar_pecas = models.BooleanField(default=False)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pendente")
    referencia_pagamento = models.CharField(max_length=80, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-criado_em", "-id"]
        unique_together = [("ordem_servico", "tecnico", "considerar_pecas")]

    def __str__(self):
        return f"Comissão {self.tecnico} - OS {self.ordem_servico.numero_os} - {self.valor_comissao}"


class ComissaoItemOrcamento(models.Model):
    STATUS_CHOICES = [
        ("pendente", "Pendente"),
        ("paga", "Paga"),
        ("cancelada", "Cancelada"),
    ]
    MODO_CHOICES = [
        ("antecipado", "Antecipado"),
        ("fechamento", "No fechamento"),
    ]

    item_orcamento = models.ForeignKey("orcamentos.ItemOrcamento", on_delete=models.CASCADE, related_name="comissoes")
    ordem_servico = models.ForeignKey("ordens.OrdemServico", on_delete=models.CASCADE, related_name="comissoes_itens")
    tecnico = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="comissoes_itens_tecnico")
    regra = models.ForeignKey(RegraComissaoTecnico, on_delete=models.SET_NULL, null=True, blank=True)
    modo_pagamento = models.CharField(max_length=20, choices=MODO_CHOICES, default="fechamento")
    base_calculo = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    percentual_aplicado = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    valor_comissao = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pendente")
    referencia_pagamento = models.CharField(max_length=80, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-criado_em", "-id"]
        unique_together = [("item_orcamento", "modo_pagamento")]

    def __str__(self):
        return f"Comissão item #{self.item_orcamento_id} - {self.tecnico} - {self.valor_comissao}"


class ComissaoLotePagamento(models.Model):
    STATUS_CHOICES = [
        ("ABERTO", "Aberto"),
        ("PAGO", "Pago"),
        ("CANCELADO", "Cancelado"),
    ]
    CRITERIO_CHOICES = [
        ("servicos_finalizados", "Serviços finalizados"),
        ("retirado_pago", "Retirado e pago"),
    ]

    codigo = models.CharField(max_length=48, unique=True, db_index=True)
    competencia = models.DateField(db_index=True)
    data_inicio = models.DateField(null=True, blank=True)
    data_fim = models.DateField(null=True, blank=True)
    criterio = models.CharField(max_length=24, choices=CRITERIO_CHOICES, default="servicos_finalizados")
    percentual_servicos = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    percentual_pecas = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    percentual_vendas = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    incluir_servicos = models.BooleanField(default=True)
    incluir_pecas = models.BooleanField(default=True)
    incluir_vendas = models.BooleanField(default=False)
    total_itens = models.PositiveIntegerField(default=0)
    total_valor = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="ABERTO")
    observacao = models.CharField(max_length=180, blank=True)
    criado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lotes_comissao_criados",
    )
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-criado_em", "-id"]
        indexes = [
            models.Index(fields=["competencia", "status"]),
        ]

    def __str__(self):
        return f"{self.codigo} ({self.competencia:%m/%Y})"


class Comissao(models.Model):
    TIPO_CHOICES = [
        ("SERVICO", "Serviço"),
        ("PECA", "Peça"),
        ("COMISSAO_VENDAS", "Comissão sobre vendas"),
        ("BONUS_PRODUTO", "Bônus por produto"),
        ("BONUS_RETIRADA", "Bônus por retirada"),
        ("BONUS_SERVICO", "Bônus de serviço"),
    ]
    STATUS_CHOICES = [
        ("GERADA", "Gerada"),
        ("LIBERADA", "Liberada"),
        ("PAGA", "Paga"),
        ("CANCELADA", "Cancelada"),
    ]

    tecnico = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="comissoes_gerais",
    )
    ordem_servico = models.ForeignKey(
        "ordens.OrdemServico",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="comissoes_gerais",
    )
    item_orcamento = models.ForeignKey(
        "orcamentos.ItemOrcamento",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="comissoes_gerais",
    )
    produto = models.ForeignKey(
        "estoque.Produto",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="comissoes_gerais",
    )
    tipo = models.CharField(max_length=20, choices=TIPO_CHOICES)
    descricao = models.CharField(max_length=180, blank=True)
    valor_base = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    percentual = models.DecimalField(max_digits=7, decimal_places=2, default=0)
    valor_comissao = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    evento_gerador = models.CharField(max_length=40, default="SERVICO_FINALIZADO")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="GERADA")
    chave_unica = models.CharField(max_length=160, unique=True)
    fonte_referencia = models.CharField(max_length=120, blank=True, default="")
    competencia = models.DateField(null=True, blank=True, db_index=True)
    lote_pagamento = models.ForeignKey(
        "ComissaoLotePagamento",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="comissoes",
    )
    referencia_pagamento = models.CharField(max_length=80, blank=True)
    data_liberacao = models.DateTimeField(null=True, blank=True)
    data_pagamento = models.DateTimeField(null=True, blank=True)
    dados_extras = models.JSONField(default=dict, blank=True)
    data_criacao = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-data_criacao", "-id"]
        indexes = [
            models.Index(fields=["tecnico", "status"]),
            models.Index(fields=["ordem_servico", "status"]),
            models.Index(fields=["tipo"]),
            models.Index(fields=["evento_gerador"]),
            models.Index(fields=["fonte_referencia"]),
        ]

    def __str__(self):
        tecnico = getattr(self.tecnico, "username", None) or "SEM_TECNICO"
        numero_os = getattr(self.ordem_servico, "numero_os", None) or "SEM_OS"
        return f"{self.tipo} | {tecnico} | OS {numero_os} | {self.valor_comissao}"


class RegraPremioMeta(models.Model):
    METRICA_CHOICES = [
        ("margem_loja", "Margem da loja"),
        ("faturamento_loja", "Faturamento da loja"),
    ]
    PUBLICO_CHOICES = [
        ("tecnico", "Técnicos"),
        ("atendente", "Atendentes"),
        ("todos_operacionais", "Todos operacionais"),
    ]

    nome = models.CharField(max_length=120)
    metrica = models.CharField(max_length=30, choices=METRICA_CHOICES, default="margem_loja")
    meta_alvo = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    publico = models.CharField(max_length=30, choices=PUBLICO_CHOICES, default="tecnico")
    ativo = models.BooleanField(default=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["nome"]

    def __str__(self):
        return f"{self.nome} ({self.get_metrica_display()})"


class FaixaPremioMeta(models.Model):
    regra = models.ForeignKey(RegraPremioMeta, on_delete=models.CASCADE, related_name="faixas")
    meta_minima = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    meta_maxima = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    premio_valor = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    ordem = models.PositiveSmallIntegerField(default=1)

    class Meta:
        ordering = ["ordem", "meta_minima"]

    def __str__(self):
        teto = self.meta_maxima if self.meta_maxima is not None else "sem teto"
        return f"{self.regra.nome}: {self.meta_minima} ate {teto} => {self.premio_valor}"


class PremioColaboradorCompetencia(models.Model):
    colaborador = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="premios_competencia")
    regra = models.ForeignKey(RegraPremioMeta, on_delete=models.CASCADE, related_name="premios_competencia")
    faixa = models.ForeignKey(FaixaPremioMeta, on_delete=models.SET_NULL, null=True, blank=True, related_name="premios")
    competencia = models.DateField()
    valor_metrica = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    percentual_atingimento = models.DecimalField(max_digits=7, decimal_places=2, default=0)
    premio_valor = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    observacao = models.CharField(max_length=180, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-competencia", "-id"]
        unique_together = [("colaborador", "regra", "competencia")]

    def __str__(self):
        return f"{self.colaborador} - {self.regra.nome} - {self.competencia:%m/%Y}"


class DespesaRecorrente(models.Model):
    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="despesas_recorrentes",
    )
    nome = models.CharField(max_length=120)
    valor_mensal = models.DecimalField(max_digits=12, decimal_places=2)
    dia_vencimento = models.PositiveSmallIntegerField(default=10)
    ativo = models.BooleanField(default=True)
    ponto_operacional = models.ForeignKey("estoque.PontoOperacional", on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        ordering = ["nome"]

    def __str__(self):
        return f"{self.nome} - {self.valor_mensal}"


class CustoFixoMensal(models.Model):
    STATUS_CHOICES = [
        ("pendente", "Pendente"),
        ("parcial", "Parcial"),
        ("pago", "Pago"),
        ("cancelado", "Cancelado"),
    ]

    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="custos_fixos_mensais",
    )

    competencia = models.DateField(help_text="Informe o primeiro dia do mes de referencia.")
    descricao = models.CharField(max_length=140)
    categoria = models.CharField(max_length=80, blank=True)
    categoria_financeira = models.ForeignKey(
        "CategoriaFinanceira",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="custos_fixos_mensais",
    )
    centro_custo = models.ForeignKey(
        "CentroCusto",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="custos_fixos_mensais",
    )
    valor_previsto = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    valor_pago = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    vencimento = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="pendente")
    observacao = models.CharField(max_length=200, blank=True)
    ativo = models.BooleanField(default=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-competencia", "descricao", "-id"]
        indexes = [
            models.Index(fields=["competencia", "status"]),
        ]

    def __str__(self):
        return f"{self.descricao} ({self.competencia:%m/%Y})"

    @property
    def categoria_display(self):
        return getattr(self.categoria_financeira, "nome", "") or self.categoria or "-"

    def atualizar_status_automatico(self):
        if self.status == "cancelado":
            return
        valor_previsto = Decimal(self.valor_previsto or Decimal("0.00"))
        valor_pago = Decimal(self.valor_pago or Decimal("0.00"))
        if valor_pago <= Decimal("0.00"):
            self.status = "pendente"
        elif valor_pago < valor_previsto:
            self.status = "parcial"
        else:
            self.status = "pago"

    def clean(self):
        super().clean()
        if self.competencia:
            self.competencia = self.competencia.replace(day=1)
        if self.categoria_financeira:
            self.categoria = self.categoria_financeira.nome
        if (self.valor_previsto or Decimal("0.00")) < Decimal("0.00"):
            raise ValidationError({"valor_previsto": "Valor previsto nao pode ser negativo."})
        if (self.valor_pago or Decimal("0.00")) < Decimal("0.00"):
            raise ValidationError({"valor_pago": "Valor pago nao pode ser negativo."})
        if (
            self.vencimento
            and self.competencia
            and (
                self.vencimento.year != self.competencia.year
                or self.vencimento.month != self.competencia.month
            )
        ):
            raise ValidationError({"vencimento": "Vencimento deve estar no mesmo mes da competencia."})
        self.atualizar_status_automatico()

    def _recalcular_produtos_rateio(self):
        try:
            from estoque.models import Produto
        except Exception:
            return
        produtos_rateio = Produto.objects.filter(
            ativo=True,
            is_servico=False,
            incluir_rateio_custo_fixo=True,
        )
        if self.empresa_id:
            produtos_rateio = produtos_rateio.filter(empresa_id=self.empresa_id)
        for produto in produtos_rateio.iterator(chunk_size=200):
            produto.save(_skip_rateio_refresh=True)

    def save(self, *args, **kwargs):
        self.full_clean()
        result = super().save(*args, **kwargs)
        self._recalcular_produtos_rateio()
        return result

    def delete(self, *args, **kwargs):
        result = super().delete(*args, **kwargs)
        self._recalcular_produtos_rateio()
        return result


class AuditoriaGarantia(models.Model):
    STATUS_FATURAMENTO = [
        ("pendente", "Pendente"),
        ("enviado", "Enviado"),
        ("pago", "Pago"),
    ]

    ordem_servico = models.OneToOneField("ordens.OrdemServico", on_delete=models.CASCADE, related_name="auditoria_garantia")
    conta_receber = models.OneToOneField(
        "ContaReceber",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="auditoria_garantia_vinculada",
    )
    fornecedor = models.ForeignKey("configuracoes.FornecedorGarantia", on_delete=models.SET_NULL, null=True, blank=True)
    marca = models.ForeignKey("configuracoes.MarcaGarantia", on_delete=models.SET_NULL, null=True, blank=True)
    regra_garantia = models.ForeignKey("configuracoes.RegraGarantiaMarca", on_delete=models.SET_NULL, null=True, blank=True)
    valor_previsto_fabricante = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    valor_aprovado_fabricante = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    valor_recebido_fabricante = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    comissao_prevista_tecnica = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    data_base_cobranca = models.DateField(null=True, blank=True)
    prazo_pagamento_dias = models.PositiveIntegerField(default=0)
    vencimento_previsto = models.DateField(null=True, blank=True)
    status_faturamento = models.CharField(max_length=20, choices=STATUS_FATURAMENTO, default="pendente")
    referencia_faturamento = models.CharField(max_length=80, blank=True)
    observacoes = models.TextField(blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-atualizado_em", "-id"]

    def __str__(self):
        return f"Auditoria garantia {self.ordem_servico.numero_os} - {self.get_status_faturamento_display()}"

    @property
    def valor_em_aberto(self):
        alvo = self.conta_receber
        if alvo:
            return alvo.valor_aberto or Decimal("0.00")
        base = self.valor_aprovado_fabricante or self.valor_previsto_fabricante or Decimal("0.00")
        return max(Decimal("0.00"), Decimal(base) - Decimal(self.valor_recebido_fabricante or Decimal("0.00")))

    @property
    def dias_para_vencimento(self):
        if not self.vencimento_previsto:
            return None
        return (self.vencimento_previsto - timezone.localdate()).days

    @property
    def possui_divergencia(self):
        valor_previsto = Decimal(self.valor_previsto_fabricante or Decimal("0.00"))
        valor_aprovado = Decimal(self.valor_aprovado_fabricante or Decimal("0.00"))
        valor_recebido = Decimal(self.valor_recebido_fabricante or Decimal("0.00"))
        if valor_aprovado > Decimal("0.00") and valor_aprovado != valor_previsto:
            return True
        if valor_recebido > Decimal("0.00") and valor_aprovado > Decimal("0.00") and valor_recebido != valor_aprovado:
            return True
        return False


class ContaPagar(models.Model):
    STATUS = [
        ("aberta", "Aberta"),
        ("parcial", "Parcial"),
        ("paga", "Paga"),
        ("vencida", "Vencida"),
        ("cancelada", "Cancelada"),
    ]
    NATUREZAS_ECONOMICAS = [
        ("despesa_operacional", "Despesa operacional"),
        ("estoque", "Compra para estoque (ativo)"),
        ("imobilizado", "Investimento / imobilizado"),
        ("tributo", "Tributo ou imposto"),
        ("financeira", "Despesa financeira"),
        ("outra_nao_operacional", "Outra natureza não operacional"),
    ]

    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="contas_pagar",
    )
    fornecedor = models.CharField(max_length=150, blank=True)
    fornecedor_cadastro = models.ForeignKey(
        "configuracoes.FornecedorGarantia", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="contas_pagar",
    )
    descricao = models.CharField(max_length=220)
    natureza_economica = models.CharField(
        max_length=24,
        choices=NATUREZAS_ECONOMICAS,
        default="despesa_operacional",
        db_index=True,
    )
    documento_referencia = models.CharField(max_length=100, blank=True)
    data_emissao = models.DateField(default=timezone.localdate, db_index=True)
    data_competencia = models.DateField(default=timezone.localdate, db_index=True)
    valor_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    valor_pago = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    vencimento = models.DateField()
    categoria = models.ForeignKey(
        CategoriaFinanceira,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="contas_pagar",
    )
    centro_custo = models.ForeignKey(CentroCusto, on_delete=models.SET_NULL, null=True, blank=True, related_name="contas_pagar")
    status = models.CharField(max_length=12, choices=STATUS, default="aberta")
    observacao = models.TextField(blank=True)
    comprovante = models.FileField(upload_to="caixa/contas_pagar/%Y/%m/", blank=True, null=True)
    chave_idempotencia = models.CharField(max_length=160, unique=True, null=True, blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-vencimento", "-id"]

    @property
    def valor_aberto(self):
        return max(Decimal("0.00"), (self.valor_total or Decimal("0.00")) - (self.valor_pago or Decimal("0.00")))

    def atualizar_status_automatico(self):
        if self.status == "cancelada":
            return
        if self.valor_aberto <= Decimal("0.00"):
            self.status = "paga"
        elif (self.valor_pago or Decimal("0.00")) > Decimal("0.00"):
            self.status = "parcial"
        elif self.vencimento < timezone.localdate():
            self.status = "vencida"
        else:
            self.status = "aberta"

    def __str__(self):
        return f"{self.descricao} - {self.get_status_display()}"

    def save(self, *args, **kwargs):
        if self.fornecedor_cadastro_id and not (self.fornecedor or "").strip():
            self.fornecedor = self.fornecedor_cadastro.nome
        return super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if Decimal(self.valor_total or 0) <= 0:
            raise ValidationError({"valor_total": "O valor da obrigação deve ser positivo."})
        if self.data_emissao and self.vencimento and self.vencimento < self.data_emissao:
            raise ValidationError({"vencimento": "O vencimento não pode ser anterior à emissão."})
        if self.categoria_id and self.empresa_id and self.categoria.empresa_id not in {None, self.empresa_id}:
            raise ValidationError({"categoria": "A categoria pertence a outra empresa."})
        if self.centro_custo_id and self.empresa_id and self.centro_custo.empresa_id not in {None, self.empresa_id}:
            raise ValidationError({"centro_custo": "O centro de custo pertence a outra empresa."})
        if self.fornecedor_cadastro_id and self.empresa_id and self.fornecedor_cadastro.empresa_id not in {None, self.empresa_id}:
            raise ValidationError({"fornecedor_cadastro": "O fornecedor pertence a outra empresa."})

    def delete(self, *args, **kwargs):
        if self.pagamentos.exists():
            raise ValidationError("Não é permitido excluir conta a pagar com pagamentos vinculados.")
        return super().delete(*args, **kwargs)


class PagamentoContaPagar(models.Model):
    STATUS = [("confirmado", "Confirmado"), ("estornado", "Estornado")]

    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="pagamentos_contas_pagar",
    )
    conta = models.ForeignKey(ContaPagar, on_delete=models.CASCADE, related_name="pagamentos")
    caixa = models.ForeignKey(Caixa, on_delete=models.SET_NULL, null=True, blank=True, related_name="pagamentos_conta_pagar")
    conta_bancaria = models.ForeignKey(
        ContaBancaria,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="pagamentos_conta_pagar",
    )
    forma_pagamento = models.ForeignKey(FormaPagamento, on_delete=models.SET_NULL, null=True, blank=True, related_name="pagamentos_conta_pagar")
    valor = models.DecimalField(max_digits=12, decimal_places=2)
    data_competencia = models.DateField(default=timezone.localdate, db_index=True)
    data_movimento = models.DateField(default=timezone.localdate, db_index=True)
    referencia = models.CharField(max_length=80, blank=True)
    observacao = models.TextField(blank=True)
    comprovante = models.FileField(upload_to="caixa/pagamentos_fornecedores/%Y/%m/", blank=True, null=True)
    status = models.CharField(max_length=12, choices=STATUS, default="confirmado", db_index=True)
    chave_idempotencia = models.CharField(max_length=160, unique=True, null=True, blank=True)
    estornado_em = models.DateTimeField(null=True, blank=True)
    estornado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="pagamentos_contas_pagar_estornados",
    )
    motivo_estorno = models.TextField(blank=True)
    data = models.DateTimeField(auto_now_add=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        ordering = ["-data_movimento", "-data", "-id"]
        constraints = [
            models.CheckConstraint(condition=Q(valor__gt=0), name="pagamento_conta_pagar_valor_positivo"),
        ]

    def clean(self):
        super().clean()
        if self.conta_id and self.empresa_id not in {None, self.conta.empresa_id}:
            raise ValidationError("O pagamento e a obrigação pertencem a empresas diferentes.")
        if bool(self.caixa_id) == bool(self.conta_bancaria_id):
            raise ValidationError("Informe exatamente uma origem: caixa físico ou conta bancária.")
        origem = self.caixa or self.conta_bancaria
        if origem and self.empresa_id and origem.empresa_id != self.empresa_id:
            raise ValidationError("A origem financeira pertence a outra empresa.")
        if self.caixa_id:
            if self.caixa.data != self.data_movimento:
                raise ValidationError("Pagamento em dinheiro deve usar o caixa da mesma data do movimento.")
            if not self.caixa.aberto:
                raise ValidationError("Não é permitido lançar pagamento em caixa físico fechado.")
        if self.data_movimento and self.data_movimento > timezone.localdate():
            raise ValidationError({"data_movimento": "A data do pagamento não pode estar no futuro."})

    def save(self, *args, **kwargs):
        if not self.empresa_id:
            self.empresa_id = getattr(self.conta, "empresa_id", None)
        campos_status = {"status", "estornado_em", "estornado_por", "motivo_estorno"}
        update_fields = set(kwargs.get("update_fields") or [])
        if not self.pk or not update_fields or not update_fields.issubset(campos_status):
            self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"Pgto conta pagar #{self.conta_id} - {self.valor}"


class CreditoFornecedor(models.Model):
    STATUS = [
        ("aberto", "Aguardando recebimento"),
        ("parcial", "Recebido parcialmente"),
        ("recebido", "Recebido"),
        ("cancelado", "Cancelado"),
    ]

    empresa = models.ForeignKey(
        "configuracoes.Empresa", on_delete=models.PROTECT, related_name="creditos_fornecedores"
    )
    conta_pagar = models.ForeignKey(
        ContaPagar, on_delete=models.PROTECT, related_name="creditos_fornecedor"
    )
    descricao = models.CharField(max_length=220)
    documento_referencia = models.CharField(max_length=100, blank=True)
    valor_total = models.DecimalField(max_digits=12, decimal_places=2)
    valor_recebido = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    data_reconhecimento = models.DateField(default=timezone.localdate, db_index=True)
    status = models.CharField(max_length=12, choices=STATUS, default="aberto", db_index=True)
    observacao = models.TextField(blank=True)
    chave_idempotencia = models.CharField(max_length=160, unique=True, null=True, blank=True)
    criado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="creditos_fornecedores_criados",
    )
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-data_reconhecimento", "-id"]
        constraints = [
            models.CheckConstraint(condition=Q(valor_total__gt=0), name="credito_fornecedor_valor_positivo"),
            models.CheckConstraint(condition=Q(valor_recebido__gte=0), name="credito_fornecedor_recebido_nao_negativo"),
        ]

    @property
    def valor_aberto(self):
        return max(Decimal("0.00"), Decimal(self.valor_total or 0) - Decimal(self.valor_recebido or 0))

    def atualizar_status_automatico(self):
        if self.status == "cancelado":
            return
        if self.valor_aberto <= Decimal("0.00"):
            self.status = "recebido"
        elif Decimal(self.valor_recebido or 0) > 0:
            self.status = "parcial"
        else:
            self.status = "aberto"

    def clean(self):
        super().clean()
        if self.conta_pagar_id and self.empresa_id != self.conta_pagar.empresa_id:
            raise ValidationError("O crédito e a conta a pagar pertencem a empresas diferentes.")
        if Decimal(self.valor_total or 0) <= 0:
            raise ValidationError({"valor_total": "O valor do crédito deve ser positivo."})
        if Decimal(self.valor_recebido or 0) > Decimal(self.valor_total or 0):
            raise ValidationError({"valor_recebido": "O valor recebido não pode superar o crédito."})

    def __str__(self):
        return f"Crédito de fornecedor #{self.pk or '-'} - {self.descricao}"


class RecebimentoCreditoFornecedor(models.Model):
    STATUS = [("confirmado", "Confirmado"), ("estornado", "Estornado")]

    empresa = models.ForeignKey(
        "configuracoes.Empresa", on_delete=models.PROTECT, related_name="recebimentos_creditos_fornecedores"
    )
    credito = models.ForeignKey(
        CreditoFornecedor, on_delete=models.PROTECT, related_name="recebimentos"
    )
    caixa = models.ForeignKey(
        Caixa, on_delete=models.PROTECT, null=True, blank=True, related_name="recebimentos_creditos_fornecedores"
    )
    conta_bancaria = models.ForeignKey(
        "ContaBancaria", on_delete=models.PROTECT, null=True, blank=True,
        related_name="recebimentos_creditos_fornecedores",
    )
    lancamento_caixa = models.OneToOneField(
        "LancamentoCaixa", on_delete=models.PROTECT, null=True, blank=True,
        related_name="recebimento_credito_fornecedor",
    )
    movimento_bancario = models.OneToOneField(
        "MovimentoBancario", on_delete=models.PROTECT, null=True, blank=True,
        related_name="recebimento_credito_fornecedor",
    )
    valor = models.DecimalField(max_digits=12, decimal_places=2)
    data_movimento = models.DateField(default=timezone.localdate, db_index=True)
    referencia = models.CharField(max_length=100, blank=True)
    observacao = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=STATUS, default="confirmado", db_index=True)
    chave_idempotencia = models.CharField(max_length=160, unique=True)
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="recebimentos_creditos_fornecedores_registrados",
    )
    registrado_em = models.DateTimeField(auto_now_add=True)
    estornado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="recebimentos_creditos_fornecedores_estornados",
    )
    estornado_em = models.DateTimeField(null=True, blank=True)
    motivo_estorno = models.TextField(blank=True)

    class Meta:
        ordering = ["-data_movimento", "-id"]
        constraints = [
            models.CheckConstraint(condition=Q(valor__gt=0), name="receb_credito_fornecedor_valor_positivo"),
            models.CheckConstraint(
                condition=(
                    Q(caixa__isnull=False, conta_bancaria__isnull=True)
                    | Q(caixa__isnull=True, conta_bancaria__isnull=False)
                ),
                name="receb_credito_fornecedor_uma_origem",
            ),
        ]

    def clean(self):
        super().clean()
        if self.credito_id and self.empresa_id != self.credito.empresa_id:
            raise ValidationError("O recebimento e o crédito pertencem a empresas diferentes.")
        if bool(self.caixa_id) == bool(self.conta_bancaria_id):
            raise ValidationError("Informe exatamente um destino: caixa físico ou conta bancária.")
        destino = self.caixa or self.conta_bancaria
        if destino and self.empresa_id != destino.empresa_id:
            raise ValidationError("O destino financeiro pertence a outra empresa.")
        if self.caixa_id and (not self.caixa.aberto or self.caixa.data != self.data_movimento):
            raise ValidationError("O recebimento em dinheiro exige caixa aberto na mesma data.")

    def __str__(self):
        return f"Recebimento de crédito #{self.credito_id} - {self.valor}"


class RateioCompraFornecedor(models.Model):
    STATUS = [("rascunho", "Rascunho"), ("confirmado", "Confirmado"), ("cancelado", "Cancelado")]

    empresa = models.ForeignKey(
        "configuracoes.Empresa", on_delete=models.PROTECT, related_name="rateios_compras_fornecedores"
    )
    conta_pagar = models.OneToOneField(
        ContaPagar, on_delete=models.PROTECT, related_name="rateio_compra"
    )
    status = models.CharField(max_length=12, choices=STATUS, default="rascunho", db_index=True)
    observacao = models.TextField(blank=True)
    criado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="rateios_compras_criados",
    )
    confirmado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="rateios_compras_confirmados",
    )
    criado_em = models.DateTimeField(auto_now_add=True)
    confirmado_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-criado_em", "-id"]

    @property
    def total_rateado(self):
        return self.itens.aggregate(total=models.Sum("valor"))["total"] or Decimal("0.00")

    @property
    def diferenca(self):
        return Decimal(self.conta_pagar.valor_total or 0) - Decimal(self.total_rateado or 0)

    def clean(self):
        super().clean()
        if self.conta_pagar_id and self.empresa_id != self.conta_pagar.empresa_id:
            raise ValidationError("O rateio e a compra pertencem a empresas diferentes.")

    def __str__(self):
        return f"Rateio da conta #{self.conta_pagar_id}"


class ItemRateioCompraFornecedor(models.Model):
    DESTINOS = [("os", "Ordem de serviço"), ("estoque", "Estoque"), ("centro_custo", "Centro de custo")]

    rateio = models.ForeignKey(RateioCompraFornecedor, on_delete=models.CASCADE, related_name="itens")
    destino_tipo = models.CharField(max_length=16, choices=DESTINOS)
    ordem_servico = models.ForeignKey(
        "ordens.OrdemServico", on_delete=models.PROTECT, null=True, blank=True,
        related_name="rateios_compras_fornecedores",
    )
    produto = models.ForeignKey(
        "estoque.Produto", on_delete=models.PROTECT, null=True, blank=True,
        related_name="rateios_compras_fornecedores",
    )
    centro_custo = models.ForeignKey(
        CentroCusto, on_delete=models.PROTECT, null=True, blank=True,
        related_name="rateios_compras_fornecedores",
    )
    descricao = models.CharField(max_length=220, blank=True)
    valor = models.DecimalField(max_digits=12, decimal_places=2)
    criado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="itens_rateios_compras_criados",
    )
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.CheckConstraint(condition=Q(valor__gt=0), name="item_rateio_compra_valor_positivo"),
        ]

    def clean(self):
        super().clean()
        destinos = {
            "os": self.ordem_servico_id,
            "estoque": self.produto_id,
            "centro_custo": self.centro_custo_id,
        }
        if not destinos.get(self.destino_tipo) or sum(bool(valor) for valor in destinos.values()) != 1:
            raise ValidationError("Informe exatamente o destino correspondente ao tipo escolhido.")
        empresa_id = self.rateio.empresa_id if self.rateio_id else None
        alvo = self.ordem_servico or self.produto or self.centro_custo
        if alvo and empresa_id and getattr(alvo, "empresa_id", None) not in {None, empresa_id}:
            raise ValidationError("O destino do rateio pertence a outra empresa.")

    def __str__(self):
        return f"{self.get_destino_tipo_display()} - {self.valor}"


class PlanoContasVersao(models.Model):
    empresa = models.ForeignKey("configuracoes.Empresa", on_delete=models.PROTECT, related_name="planos_contas_versoes")
    codigo = models.CharField(max_length=30)
    descricao = models.CharField(max_length=180)
    ativo = models.BooleanField(default=False, db_index=True)
    validado_contador = models.BooleanField(default=False)
    observacao_validacao = models.TextField(blank=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-criado_em", "-id"]
        constraints = [models.UniqueConstraint(fields=["empresa", "codigo"], name="plano_contas_empresa_codigo_unico")]


class CorrecaoLancamentoCaixa(models.Model):
    TIPOS = [("edicao", "Edição"), ("cancelamento", "Cancelamento")]

    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        related_name="correcoes_lancamentos_caixa",
    )
    lancamento = models.ForeignKey(
        LancamentoCaixa,
        on_delete=models.PROTECT,
        related_name="correcoes_auditadas",
    )
    tipo = models.CharField(max_length=15, choices=TIPOS, default="edicao", db_index=True)
    dados_anteriores = models.JSONField(default=dict)
    dados_corrigidos = models.JSONField(default=dict)
    motivo = models.TextField()
    corrigido_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="correcoes_lancamentos_caixa",
    )
    corrigido_em = models.DateTimeField(auto_now_add=True, db_index=True)
    movimento_financeiro_estorno = models.ForeignKey(
        "MovimentoFinanceiro",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="correcoes_como_estorno",
    )
    movimento_financeiro_corrigido = models.ForeignKey(
        "MovimentoFinanceiro",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="correcoes_como_movimento_novo",
    )
    movimento_bancario_estorno = models.ForeignKey(
        "MovimentoBancario",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="correcoes_como_estorno",
    )
    movimento_bancario_corrigido = models.ForeignKey(
        "MovimentoBancario",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="correcoes_como_movimento_novo",
    )

    class Meta:
        ordering = ["-corrigido_em", "-id"]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("A correção auditada é imutável.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Correções auditadas não podem ser excluídas.")


class ContaContabil(models.Model):
    TIPOS = [("ativo", "Ativo"), ("passivo", "Passivo"), ("patrimonio", "Patrimônio líquido"), ("receita", "Receita"), ("despesa", "Despesa")]
    plano = models.ForeignKey(PlanoContasVersao, on_delete=models.PROTECT, related_name="contas")
    codigo = models.CharField(max_length=30)
    nome = models.CharField(max_length=180)
    tipo = models.CharField(max_length=12, choices=TIPOS)
    aceita_lancamento = models.BooleanField(default=True)
    ativa = models.BooleanField(default=True)

    class Meta:
        ordering = ["codigo"]
        constraints = [models.UniqueConstraint(fields=["plano", "codigo"], name="conta_contabil_plano_codigo_unico")]

    def __str__(self):
        return f"{self.codigo} — {self.nome}"


class MapeamentoEventoContabil(models.Model):
    plano = models.ForeignKey(PlanoContasVersao, on_delete=models.PROTECT, related_name="mapeamentos")
    evento = models.CharField(max_length=50)
    conta_debito = models.ForeignKey(ContaContabil, on_delete=models.PROTECT, related_name="mapeamentos_debito")
    conta_credito = models.ForeignKey(ContaContabil, on_delete=models.PROTECT, related_name="mapeamentos_credito")
    ativo = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["plano", "evento"], name="mapeamento_contabil_evento_unico")]


class LoteContabil(models.Model):
    STATUS = [("rascunho", "Rascunho"), ("contabilizado", "Contabilizado"), ("estornado", "Estornado")]
    empresa = models.ForeignKey("configuracoes.Empresa", on_delete=models.PROTECT, related_name="lotes_contabeis")
    plano = models.ForeignKey(PlanoContasVersao, on_delete=models.PROTECT, related_name="lotes")
    competencia = models.DateField(db_index=True)
    evento = models.CharField(max_length=50)
    origem_tipo = models.CharField(max_length=50)
    origem_id = models.PositiveBigIntegerField(null=True, blank=True)
    documento_referencia = models.CharField(max_length=120, blank=True)
    historico = models.CharField(max_length=255)
    status = models.CharField(max_length=14, choices=STATUS, default="contabilizado", db_index=True)
    chave_idempotencia = models.CharField(max_length=180, unique=True)
    registrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="lotes_contabeis_registrados")
    registrado_em = models.DateTimeField(auto_now_add=True)
    estorno_de = models.OneToOneField("self", on_delete=models.PROTECT, null=True, blank=True, related_name="lote_estorno")

    class Meta:
        ordering = ["-competencia", "-id"]

    @property
    def total_debitos(self):
        return self.partidas.aggregate(total=models.Sum("valor"))["total"] or Decimal("0.00")

    @property
    def total_creditos(self):
        return self.partidas.aggregate(total=models.Sum("valor"))["total"] or Decimal("0.00")

    def delete(self, *args, **kwargs):
        raise ValidationError("Lotes contábeis não podem ser excluídos; registre um estorno.")


class PartidaContabil(models.Model):
    lote = models.ForeignKey(LoteContabil, on_delete=models.PROTECT, related_name="partidas")
    conta_debito = models.ForeignKey(ContaContabil, on_delete=models.PROTECT, related_name="partidas_debito")
    conta_credito = models.ForeignKey(ContaContabil, on_delete=models.PROTECT, related_name="partidas_credito")
    valor = models.DecimalField(max_digits=16, decimal_places=2)
    centro_custo = models.ForeignKey(CentroCusto, on_delete=models.PROTECT, null=True, blank=True, related_name="partidas_contabeis")

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(valor__gt=0), name="partida_contabil_valor_positivo")]

    def clean(self):
        super().clean()
        if self.conta_debito_id == self.conta_credito_id:
            raise ValidationError("Débito e crédito devem usar contas diferentes.")
        if self.conta_debito.plano_id != self.lote.plano_id or self.conta_credito.plano_id != self.lote.plano_id:
            raise ValidationError("As contas devem pertencer ao plano do lote.")

    def delete(self, *args, **kwargs):
        raise ValidationError("Partidas contabilizadas não podem ser excluídas.")


class DREFechamento(models.Model):
    empresa = models.ForeignKey(
        "configuracoes.Empresa",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="fechamentos_dre",
    )
    competencia = models.DateField(help_text="Primeiro dia do mes fechado.")
    periodo_inicio = models.DateField()
    periodo_fim = models.DateField()
    receita_bruta = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    receita_cliente = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    receita_garantia = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    impostos_estimados = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    taxas_recebimento = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    cmv = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    lucro_bruto = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    perdas_estoque = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    despesas_operacionais = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    resultado_operacional = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    margem = models.DecimalField(max_digits=18, decimal_places=4, default=0)
    dados = models.JSONField(default=dict, blank=True)
    fechado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="fechamentos_dre_realizados",
    )
    fechado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-competencia", "-fechado_em"]
        constraints = [
            models.UniqueConstraint(
                fields=["empresa", "competencia"],
                condition=Q(empresa__isnull=False),
                name="dre_fechamento_empresa_competencia_unica",
            ),
            models.UniqueConstraint(
                fields=["competencia"],
                condition=Q(empresa__isnull=True),
                name="dre_fechamento_legado_competencia_unica",
            ),
        ]

    def clean(self):
        super().clean()
        if self.competencia and self.competencia.day != 1:
            raise ValidationError({"competencia": "A competencia deve ser o primeiro dia do mes."})
        if self.competencia and self.periodo_inicio != self.competencia:
            raise ValidationError({"periodo_inicio": "O periodo deve iniciar no primeiro dia da competencia."})
        if self.competencia and self.periodo_fim:
            ultimo_dia = monthrange(self.competencia.year, self.competencia.month)[1]
            if self.periodo_fim.day != ultimo_dia:
                raise ValidationError({"periodo_fim": "O periodo deve terminar no ultimo dia da competencia."})

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Um fechamento de DRE e imutavel e nao pode ser alterado.")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Um fechamento de DRE e imutavel e nao pode ser excluido.")

    def __str__(self):
        return f"DRE {self.competencia:%m/%Y}"
