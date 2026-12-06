from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.forms import DecimalField

from caixa.view_modules.helpers import _upsert_auditoria_garantia_ordem


def upsert_auditoria_garantia_ordem(ordem, *, valor_manual=None):
    return _upsert_auditoria_garantia_ordem(ordem, valor_manual=valor_manual)


@transaction.atomic
def conciliar_repasse_fabricante(*, linha, alocacoes, usuario):
    from caixa.models import ContaReceber, LinhaExtratoBancario, Pagamento, RecebimentoConta
    from caixa.services.tesouraria import conciliar_linha, registrar_movimento_bancario
    from ordens.models import OrdemServico

    linha = LinhaExtratoBancario.objects.select_for_update().get(pk=linha.pk)
    if linha.status != "pendente" or linha.valor <= 0:
        raise ValidationError("Selecione um crédito bancário pendente.")
    if len(alocacoes) > 8000:
        raise ValidationError("A lista de alocações excede o tamanho permitido.")
    campo_valor = DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0.01"))
    valores = {}
    for entrada in alocacoes.splitlines():
        if not entrada.strip():
            continue
        numero, separador, valor = entrada.partition(";")
        numero = numero.strip()
        if not separador or not numero or numero in valores or len(valores) >= 100:
            raise ValidationError("Informe uma OS e um valor por linha, sem repetir a OS.")
        valores[numero] = campo_valor.clean(valor.strip().replace(",", "."))
    if not valores or sum(valores.values(), Decimal("0.00")) != linha.valor:
        raise ValidationError("A soma dos valores deve coincidir com o crédito do extrato.")
    ordens = list(OrdemServico.objects.select_for_update().filter(
        empresa=linha.empresa, tipo_reparo="Garantia", fechada=True, numero_os__in=valores,
    ).order_by("pk"))
    if len(ordens) != len(valores):
        raise ValidationError("Confira os números das OS de garantia fechadas desta empresa.")
    contas = []
    for ordem in ordens:
        valor = valores[ordem.numero_os]
        conta = ContaReceber.objects.select_for_update().filter(
            empresa=linha.empresa, ordem_servico=ordem, tipo_origem="garantia_fabricante",
        ).order_by("-pk").first()
        if conta is None:
            auditoria = upsert_auditoria_garantia_ordem(ordem)
            if auditoria is None:
                auditoria = upsert_auditoria_garantia_ordem(ordem, valor_manual=valor)
            conta = auditoria.conta_receber
        if conta is None or conta.status not in {"aberta", "vencida", "parcial"} or valor > conta.valor_aberto:
            raise ValidationError(f"A alocação da OS {ordem.numero_os} supera o saldo disponível ou a cobrança está encerrada.")
        contas.append((conta, valor))
    campo_valor.clean(linha.valor)
    pagamento = Pagamento.objects.create(
        empresa=linha.empresa, valor=linha.valor, metodo="garantia_fabricante",
        data_movimento=linha.data_movimento, data_competencia=linha.data_movimento,
        referencia=f"Extrato #{linha.pk}", observacao="Repasse de fabricante conciliado",
        chave_idempotencia=f"garantia-extrato:{linha.pk}",
    )
    movimento = registrar_movimento_bancario(
        conta=linha.conta, tipo="entrada", origem_tipo="pagamento", origem_id=pagamento.pk,
        descricao=f"Repasse de fabricante · extrato #{linha.pk}", valor=linha.valor,
        data_movimento=linha.data_movimento, chave=f"garantia-extrato:{linha.pk}", usuario=usuario,
    )
    for conta, valor in contas:
        RecebimentoConta.objects.create(
            conta=conta, pagamento=pagamento, valor=valor, usuario=usuario,
            referencia=pagamento.referencia,
        )
        conta.valor_aberto -= valor
        conta.atualizar_status_automatico()
        conta.save(update_fields=["valor_aberto", "status", "atualizado_em"])
        if conta.status == "paga":
            from caixa.models import AuditoriaGarantia

            AuditoriaGarantia.objects.filter(conta_receber=conta).update(status_faturamento="pago")
    return conciliar_linha(linha=linha, movimento=movimento, usuario=usuario)


__all__ = ["upsert_auditoria_garantia_ordem"]
