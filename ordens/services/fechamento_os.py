from dataclasses import dataclass
from decimal import Decimal

from django.db import models, transaction
from django.db.models import F, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from caixa.models import CategoriaFinanceira, ContaReceber, Pagamento, RecebimentoConta
from caixa.services.garantias import upsert_auditoria_garantia_ordem
from estoque.services import (
    consumir_itens_estoque_ordem,
    consumir_reservas_ordem,
    devolver_itens_estoque_ordem,
    devolver_reservas_ordem,
)
from orcamentos.services import FluxoOrcamentoService

from ..models import CustoOrdemServico, LinhaTrabalho


VALOR_MONETARIO = models.DecimalField(max_digits=14, decimal_places=2)


def _total_servicos_pecas(ordem):
    return ordem.servicos_pecas.exclude(responsavel_cobranca="sem_cobranca").aggregate(
        total=Coalesce(
            Sum(F("quantidade") * F("valor_unitario"), output_field=VALOR_MONETARIO),
            Decimal("0.00"),
            output_field=VALOR_MONETARIO,
        )
    )["total"]


def _total_pagamentos_liquidados(ordem, ignorar_pagamento_id=None):
    conta = (
        ContaReceber.objects.filter(ordem_servico=ordem, tipo_origem="cliente_os")
        .order_by("-id")
        .first()
    )
    recebimentos = RecebimentoConta.objects.none()
    pagamentos_vinculados_ids = []
    if conta:
        recebimentos = RecebimentoConta.objects.filter(conta=conta)
        if ignorar_pagamento_id:
            recebimentos = recebimentos.exclude(pagamento_id=ignorar_pagamento_id)
        pagamentos_vinculados_ids = list(
            recebimentos.exclude(pagamento_id__isnull=True).values_list("pagamento_id", flat=True)
        )
    pagamentos = Pagamento.objects.filter(ordem_servico=ordem).exclude(
        models.Q(forma_pagamento__codigo="garantia_fabricante") | models.Q(metodo="garantia_fabricante")
    ).exclude(id__in=pagamentos_vinculados_ids).exclude(
        id__in=RecebimentoConta.objects.filter(
            conta__ordem_servico=ordem, conta__tipo_origem="garantia_fabricante",
            pagamento__isnull=False,
        ).values("pagamento_id")
    )
    if ignorar_pagamento_id:
        pagamentos = pagamentos.exclude(id=ignorar_pagamento_id)
    total_direto = pagamentos.aggregate(
        total=Coalesce(
            Sum(F("valor") + F("desconto"), output_field=VALOR_MONETARIO),
            Decimal("0.00"),
            output_field=VALOR_MONETARIO,
        )
    )["total"]
    total_alocado = recebimentos.aggregate(
        total=Coalesce(
            Sum(F("valor") + F("desconto"), output_field=VALOR_MONETARIO),
            Decimal("0.00"),
            output_field=VALOR_MONETARIO,
        )
    )["total"]
    return total_direto + total_alocado


def garantir_conta_receber_os(ordem, ignorar_pagamento_id=None):
    total_os = ordem.servicos_pecas.filter(responsavel_cobranca="cliente").aggregate(
        total=Coalesce(
            Sum(F("quantidade") * F("valor_unitario"), output_field=VALOR_MONETARIO),
            Decimal("0.00"),
            output_field=VALOR_MONETARIO,
        )
    )["total"]
    total_pago = _total_pagamentos_liquidados(ordem, ignorar_pagamento_id=ignorar_pagamento_id)
    valor_aberto = max(Decimal("0.00"), total_os - total_pago)
    conta = (
        ContaReceber.objects.filter(ordem_servico=ordem, tipo_origem="cliente_os")
        .order_by("-id")
        .first()
    )

    nao_cobravel = ordem.resultado_financeiro != "cobravel"
    if total_os <= Decimal("0.00") or nao_cobravel:
        if conta:
            conta.empresa = ordem.empresa
            if total_os <= Decimal("0.00"):
                conta.valor_original = Decimal("0.00")
            conta.valor_aberto = Decimal("0.00")
            conta.status = "cancelada"
            conta.save(update_fields=["empresa", "valor_original", "valor_aberto", "status", "atualizado_em"])
        return conta

    categoria, _ = CategoriaFinanceira.objects.get_or_create(
        empresa=ordem.empresa,
        nome="Cliente OS",
        tipo="receber",
        defaults={"ativa": True},
    )
    if categoria.tipo != "receber" or not categoria.ativa:
        categoria.tipo = "receber"
        categoria.ativa = True
        categoria.save(update_fields=["tipo", "ativa"])
    if not conta:
        conta = ContaReceber.objects.create(
            empresa=ordem.empresa,
            ordem_servico=ordem,
            categoria=categoria,
            descricao=f"OS {ordem.numero_os}",
            tipo_origem="cliente_os",
            cliente_nome=getattr(ordem.cliente, "nome", "") or "",
            valor_original=total_os,
            valor_aberto=valor_aberto,
            vencimento=timezone.localdate(),
        )
    else:
        conta.empresa = ordem.empresa
        conta.categoria = categoria
        conta.descricao = f"OS {ordem.numero_os}"
        conta.tipo_origem = "cliente_os"
        conta.cliente_nome = getattr(ordem.cliente, "nome", "") or ""
        conta.valor_original = total_os
        conta.valor_aberto = valor_aberto
    conta.atualizar_status_automatico()
    conta.save()
    return conta


@dataclass
class FechamentoOSResultado:
    ordem: object
    fechando: bool
    acao: str
    itens_migrados: int
    reservas_processadas: int
    itens_estoque_processados: int
    total_os: Decimal
    atualizou_auditoria_garantia: bool = False
    saldo_cliente: Decimal = Decimal("0.00")


class FechamentoOSService:
    @staticmethod
    def pecas_com_custo_pendente(ordem):
        pendentes = []
        for item in ordem.servicos_pecas.filter(tipo="peca", produto_estoque__isnull=True).select_related("item_orcamento"):
            custos = ordem.custos_internos.filter(
                estornado_em__isnull=True,
                estado="realizado",
            )
            if item.item_orcamento_id:
                confirmado = custos.filter(
                    models.Q(servico_peca=item)
                    | models.Q(item_orcamento_id=item.item_orcamento_id)
                ).exists()
            else:
                confirmado = custos.filter(servico_peca=item).exists()
            if not confirmado:
                pendentes.append(item)
        return pendentes

    @staticmethod
    def _validar_custos_pecas_manuais(ordem):
        pendentes = []
        for item in FechamentoOSService.pecas_com_custo_pendente(ordem):
            if item.situacao_custo in {"fornecido_cliente", "sem_custo"} and ordem.empresa_id:
                CustoOrdemServico.objects.create(
                    empresa=ordem.empresa, ordem=ordem, servico_peca=item,
                    item_orcamento=item.item_orcamento, tipo="peca", origem="manual",
                    descricao=f"{item.get_situacao_custo_display()} · {item.nome}"[:180],
                    quantidade=1, custo_unitario=Decimal("0.00"),
                )
            else:
                pendentes.append(item.nome)
        if pendentes:
            amostra = ", ".join(pendentes[:5])
            raise ValueError(
                f"Confirme o custo real (inclusive R$ 0,00 quando legítimo) das peças manuais antes de fechar: {amostra}."
            )

    @staticmethod
    def alternar_fechamento(ordem, usuario=None):
        estado_original = ordem.fechada
        with transaction.atomic():
            type(ordem).objects.select_for_update().get(pk=ordem.pk)
            ordem.refresh_from_db()
            if ordem.fechada != estado_original:
                raise ValueError("A situação da OS foi alterada em outra operação. Atualize a página.")
            fechando = not ordem.fechada
            itens_migrados = 0
            if fechando:
                resultado_migracao = FluxoOrcamentoService.migrar_itens_aprovados_da_ordem(
                    ordem,
                    usuario=usuario,
                    criar_historico=True,
                    usar_valor_liquido=False,
                    copiar_comissionavel=False,
                )
                itens_migrados = resultado_migracao.total_migrados
                FechamentoOSService._validar_custos_pecas_manuais(ordem)

            ordem.atualizar_status_fechamento(fechar=fechando, usuario=usuario)
            acao = "Ordem fechada" if ordem.fechada else "Ordem reaberta"

            if ordem.fechada:
                reservas_processadas = consumir_reservas_ordem(
                    ordem,
                    usuario=usuario,
                    incluir_auto=False,
                    incluir_manuais=True,
                )
                itens_estoque_processados = consumir_itens_estoque_ordem(ordem, usuario=usuario)
            else:
                itens_estoque_processados = devolver_itens_estoque_ordem(ordem, usuario=usuario)
                reservas_processadas = devolver_reservas_ordem(ordem, usuario=usuario)

            LinhaTrabalho.objects.create(
                ordem=ordem,
                descricao=acao,
                status=ordem.status,
                usuario=usuario,
                tipo_evento="sistema",
            )

            atualizou_auditoria_garantia = False
            if ordem.fechada and ordem.eh_garantia_fabricante:
                atualizou_auditoria_garantia = bool(upsert_auditoria_garantia_ordem(ordem))
            elif not ordem.fechada and ordem.eh_garantia_fabricante:
                contas_garantia = ContaReceber.objects.filter(
                    ordem_servico=ordem,
                    tipo_origem="garantia_fabricante",
                ).exclude(status="paga")
                for conta_garantia in contas_garantia:
                    conta_garantia.valor_aberto = Decimal("0.00")
                    conta_garantia.status = "cancelada"
                    conta_garantia.save(
                        update_fields=["valor_aberto", "status", "atualizado_em"]
                    )

            total_os = _total_servicos_pecas(ordem)
            conta_cliente = garantir_conta_receber_os(ordem)

        return FechamentoOSResultado(
            ordem=ordem,
            fechando=fechando,
            acao=acao,
            itens_migrados=itens_migrados,
            reservas_processadas=reservas_processadas,
            itens_estoque_processados=itens_estoque_processados,
            total_os=total_os,
            atualizou_auditoria_garantia=atualizou_auditoria_garantia,
            saldo_cliente=conta_cliente.valor_aberto if conta_cliente else Decimal("0.00"),
        )

    @staticmethod
    def finalizar_para_caixa(ordem, usuario=None):
        with transaction.atomic():
            type(ordem).objects.select_for_update().get(pk=ordem.pk)
            ordem.refresh_from_db()
            if ordem.fechada:
                raise ValueError("A OS já está concluída. Atualize a página para conferir o saldo.")
            resultado_migracao = FluxoOrcamentoService.migrar_itens_aprovados_da_ordem(
                ordem,
                usuario=usuario,
                criar_historico=True,
                usar_valor_liquido=False,
                copiar_comissionavel=False,
            )
            FechamentoOSService._validar_custos_pecas_manuais(ordem)
            ordem.transicionar_status(
                "concluida",
                usuario=usuario,
                motivo="Finalizacao e lancamento no caixa",
            )
            reservas_processadas = consumir_reservas_ordem(
                ordem,
                usuario=usuario,
                incluir_auto=False,
                incluir_manuais=True,
            )
            itens_estoque_processados = consumir_itens_estoque_ordem(ordem, usuario=usuario)
            total_os = _total_servicos_pecas(ordem)
            conta_cliente = garantir_conta_receber_os(ordem)
            atualizou_auditoria_garantia = False
            if ordem.eh_garantia_fabricante:
                atualizou_auditoria_garantia = bool(upsert_auditoria_garantia_ordem(ordem))

        return FechamentoOSResultado(
            ordem=ordem,
            fechando=True,
            acao="OS finalizada pelo fluxo de caixa",
            itens_migrados=resultado_migracao.total_migrados,
            reservas_processadas=reservas_processadas,
            itens_estoque_processados=itens_estoque_processados,
            total_os=total_os,
            atualizou_auditoria_garantia=atualizou_auditoria_garantia,
            saldo_cliente=conta_cliente.valor_aberto if conta_cliente else Decimal("0.00"),
        )
