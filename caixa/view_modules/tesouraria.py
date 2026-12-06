import logging
from uuid import uuid4
from urllib.parse import urlsplit
from django.urls import reverse

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from configuracoes.permissions import CAIXA_FINANCIAL_ROLES, has_sensitive_permission, is_management_user, require_sensitive_permission, role_required
from configuracoes.services.tenant_guard import obter_empresa_ativa

from ..forms import AporteCapitalForm, ConciliacaoBancariaGrupoForm, ConciliarExtratoForm, ContaBancariaForm, CriarMovimentoExtratoForm, EditarContaBancariaForm, FechamentoBancarioForm, ImportarExtratoForm, MovimentoSocioForm, TransferenciaTesourariaForm
from ..models import AporteCapital, AuditoriaFinanceira, ConciliacaoBancaria, ContaBancaria, FechamentoBancario, ImportacaoExtratoBancario, LinhaExtratoBancario, MovimentoBancario, MovimentoSocio, TransferenciaTesouraria
from ..services.tesouraria import conciliar_grupo, conciliar_linha, criar_movimento_de_linha_extrato, desfazer_conciliacao, fechar_periodo_bancario, ignorar_linha, importar_extrato_arquivo, movimentos_bancarios_disponiveis, reabrir_periodo_bancario, registrar_aporte_capital, registrar_movimento_socio, registrar_transferencia, sugerir_correspondencias
from .helpers import _garantir_categorias_financeiras_padrao
from ..services.consulta_bancaria import contexto_consulta_bancaria


logger = logging.getLogger(__name__)


def _url_retorno_tesouraria(request):
    destino = reverse('caixa:tesouraria')
    if request.path == destino:
        return request.get_full_path()
    retorno = request.POST.get('next') or request.GET.get('next') or ''
    try:
        partes = urlsplit(retorno[:2000])
    except ValueError:
        return destino
    if not partes.scheme and not partes.netloc and partes.path == destino:
        return retorno[:2000]
    return destino


def _retorno_tesouraria(request):
    return redirect(_url_retorno_tesouraria(request))


@role_required(CAIXA_FINANCIAL_ROLES)
def tesouraria(request):
    empresa = obter_empresa_ativa(request, strict=False)
    acao = request.POST.get("acao") if request.method == "POST" else ""
    conta_form = ContaBancariaForm(request.POST if acao == "conta" else None)
    transferencia_form = TransferenciaTesourariaForm(request.POST if acao == "transferencia" else None, empresa=empresa)
    aporte_form = AporteCapitalForm(request.POST if acao == "aporte" else None, empresa=empresa)
    movimento_socio_form = MovimentoSocioForm(
        request.POST if acao == "movimento_socio" else None,
        request.FILES if acao == "movimento_socio" else None,
        empresa=empresa,
    )
    extrato_form = ImportarExtratoForm(request.POST if acao == "extrato" else None, request.FILES if acao == "extrato" else None, empresa=empresa)
    fechamento_form = FechamentoBancarioForm(request.POST if acao == "fechar_periodo" else None, empresa=empresa)

    if acao == "conta" and conta_form.is_valid():
        conta = conta_form.save(commit=False)
        conta.empresa = empresa
        conta.save()
        messages.success(request, "Conta bancária cadastrada.")
        return _retorno_tesouraria(request)
    if acao == "transferencia" and transferencia_form.is_valid():
        dados = transferencia_form.cleaned_data
        try:
            registrar_transferencia(
                empresa=empresa,
                valor=dados["valor"],
                data_movimento=dados["data_movimento"],
                chave=uuid4().hex,
                usuario=request.user,
                conta_origem=dados.get("conta_origem"),
                caixa_origem=dados.get("caixa_origem"),
                conta_destino=dados.get("conta_destino"),
                caixa_destino=dados.get("caixa_destino"),
                descricao=dados.get("descricao") or "",
            )
            messages.success(request, "Transferência registrada sem afetar receita ou despesa.")
            return _retorno_tesouraria(request)
        except ValidationError as exc:
            transferencia_form.add_error(None, exc)
    if acao == "aporte" and aporte_form.is_valid():
        require_sensitive_permission(request.user, "perm_caixa_gerir_capital")
        dados = aporte_form.cleaned_data
        hoje = timezone.localdate()
        retroativo = dados["data_competencia"] != hoje or dados["data_movimento"] != hoje
        if retroativo and not has_sensitive_permission(request.user, "perm_caixa_lancamento_retroativo"):
            aporte_form.add_error(None, "Você não tem permissão para registrar aportes em data retroativa.")
        else:
            try:
                registrar_aporte_capital(
                    empresa=empresa, tipo=dados["tipo"], descricao=dados["descricao"], aportante=dados["aportante"],
                    documento_referencia=dados["documento_referencia"], valor=dados["valor"],
                    data_competencia=dados["data_competencia"], data_movimento=dados["data_movimento"],
                    conta_bancaria=dados.get("conta_bancaria"), caixa=dados.get("caixa"),
                    chave=uuid4().hex, usuario=request.user,
                )
                messages.success(request, "Capital/aporte registrado sem compor receita operacional.")
                return _retorno_tesouraria(request)
            except ValidationError as exc:
                aporte_form.add_error(None, exc)
    if acao == "movimento_socio" and movimento_socio_form.is_valid():
        require_sensitive_permission(request.user, "perm_caixa_gerir_capital")
        dados = movimento_socio_form.cleaned_data
        retroativo = dados["data_competencia"] != timezone.localdate() or dados["data_movimento"] != timezone.localdate()
        if retroativo and not has_sensitive_permission(request.user, "perm_caixa_lancamento_retroativo"):
            movimento_socio_form.add_error(None, "Você não pode registrar este movimento retroativamente.")
        else:
            try:
                registrar_movimento_socio(
                    aporte=dados["aporte_origem"], tipo=dados["tipo"], descricao=dados["descricao"],
                    valor=dados["valor"], data_competencia=dados["data_competencia"],
                    data_movimento=dados["data_movimento"], conta_bancaria=dados.get("conta_bancaria"),
                    caixa=dados.get("caixa"), documento_referencia=dados.get("documento_referencia") or "",
                    comprovante=dados.get("comprovante"), chave=uuid4().hex, usuario=request.user,
                    empresa=empresa,
                )
                messages.success(request, "Movimento de sócio registrado fora da receita operacional.")
                return _retorno_tesouraria(request)
            except ValidationError as exc:
                movimento_socio_form.add_error(None, exc)
    if acao == "extrato" and extrato_form.is_valid():
        require_sensitive_permission(request.user, "perm_caixa_importar_extrato")
        try:
            arquivo = extrato_form.cleaned_data["arquivo"]
            criadas = importar_extrato_arquivo(
                conta=extrato_form.cleaned_data["conta"],
                conteudo=arquivo.read(),
                nome_arquivo=arquivo.name,
                usuario=request.user,
            )
            messages.success(request, f"Extrato importado: {len(criadas)} linha(s) nova(s).")
            return _retorno_tesouraria(request)
        except ValidationError as exc:
            extrato_form.add_error("arquivo", exc)
    if acao == "fechar_periodo" and fechamento_form.is_valid():
        require_sensitive_permission(request.user, "perm_caixa_fechar_banco")
        try:
            fechar_periodo_bancario(usuario=request.user, **fechamento_form.cleaned_data)
            messages.success(request, "Período bancário fechado com saldo conciliado.")
            return _retorno_tesouraria(request)
        except ValidationError as exc:
            fechamento_form.add_error(None, exc)
    if acao == "reabrir_periodo":
        require_sensitive_permission(request.user, "perm_caixa_fechar_banco")
        fechamento = get_object_or_404(FechamentoBancario, pk=request.POST.get("fechamento_id"), empresa=empresa)
        try:
            reabrir_periodo_bancario(
                fechamento=fechamento, usuario=request.user, motivo=request.POST.get("motivo_reabertura")
            )
            messages.success(request, "Período bancário reaberto com auditoria preservada.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return _retorno_tesouraria(request)

    possivel_duplicidade = LinhaExtratoBancario.objects.filter(
        conta=OuterRef("pk"),
        data_movimento=OuterRef("data_saldo_inicial"),
        valor=OuterRef("saldo_inicial"),
    )
    contas = ContaBancaria.objects.filter(empresa=empresa).annotate(
        possivel_saldo_inicial_duplicado=Exists(possivel_duplicidade)
    ).prefetch_related("movimentos")
    return render(request, "caixa/tesouraria.html", {
        **contexto_consulta_bancaria(request, empresa),
        "contas": contas,
        "conta_form": conta_form,
        "transferencia_form": transferencia_form,
        "aporte_form": aporte_form,
        "movimento_socio_form": movimento_socio_form,
        "extrato_form": extrato_form,
        "fechamento_form": fechamento_form,
        "transferencias": TransferenciaTesouraria.objects.filter(empresa=empresa).select_related("conta_origem", "conta_destino", "caixa_origem", "caixa_destino")[:50],
        "aportes": AporteCapital.objects.filter(empresa=empresa).select_related("conta_bancaria", "caixa", "registrado_por")[:50],
        "movimentos_socios": MovimentoSocio.objects.filter(empresa=empresa).select_related("aporte_origem", "conta_bancaria", "caixa")[:50],
        "importacoes_extrato": ImportacaoExtratoBancario.objects.filter(empresa=empresa).select_related("conta", "importado_por")[:30],
        "fechamentos_bancarios": FechamentoBancario.objects.filter(empresa=empresa).select_related("conta", "fechado_por", "reaberto_por")[:30],
        "pode_editar_conta_bancaria": has_sensitive_permission(
            request.user, "perm_caixa_corrigir_lancamentos"
        ),
        "menu_app": "caixa",
        "menu_sub": "tesouraria",
    })


@role_required(CAIXA_FINANCIAL_ROLES)
def editar_conta_bancaria(request, conta_id):
    require_sensitive_permission(request.user, "perm_caixa_corrigir_lancamentos")
    empresa = obter_empresa_ativa(request, strict=False)
    conta = get_object_or_404(ContaBancaria, pk=conta_id, empresa=empresa)
    saldo_inicial_antes = conta.saldo_inicial
    data_saldo_inicial_antes = conta.data_saldo_inicial
    saldo_atual_antes = conta.saldo_atual
    linha_duplicada = LinhaExtratoBancario.objects.filter(
        conta=conta,
        data_movimento=conta.data_saldo_inicial,
        valor=conta.saldo_inicial,
    ).order_by("id").first()
    form = EditarContaBancariaForm(request.POST or None, instance=conta)

    if request.method == "POST" and form.is_valid():
        alterou_base_saldo = bool(
            {"saldo_inicial", "data_saldo_inicial"}.intersection(form.changed_data)
        )
        if alterou_base_saldo and FechamentoBancario.objects.filter(
            conta=conta, status="fechado"
        ).exists():
            form.add_error(
                None,
                "Reabra os períodos bancários fechados antes de alterar a base do saldo.",
            )
        else:
            with transaction.atomic():
                conta_bloqueada = ContaBancaria.objects.select_for_update().get(
                    pk=conta.pk, empresa=empresa
                )
                saldo_anterior = conta_bloqueada.saldo_inicial
                data_anterior = conta_bloqueada.data_saldo_inicial
                for campo in EditarContaBancariaForm.Meta.fields:
                    setattr(conta_bloqueada, campo, form.cleaned_data[campo])
                conta_bloqueada.full_clean()
                conta_bloqueada.save()
                conta_atualizada = conta_bloqueada
                motivo = form.cleaned_data["justificativa"].strip()
                AuditoriaFinanceira.objects.create(
                    evento="conta_bancaria_editada",
                    descricao=(
                        f"Conta bancária #{conta_atualizada.pk} ({conta_atualizada.nome}) editada. "
                        f"Saldo inicial: {saldo_anterior:.2f} -> {conta_atualizada.saldo_inicial:.2f}; "
                        f"data-base: {data_anterior:%d/%m/%Y} -> "
                        f"{conta_atualizada.data_saldo_inicial:%d/%m/%Y}. Motivo: {motivo}"
                    )[:255],
                    valor=conta_atualizada.saldo_inicial,
                    usuario=request.user,
                )
            messages.success(
                request,
                "Conta bancária atualizada com justificativa registrada na auditoria.",
            )
            return _retorno_tesouraria(request)

    return render(request, "caixa/editar_conta_bancaria.html", {
        "conta": conta,
        "form": form,
        "retorno_tesouraria": _url_retorno_tesouraria(request),
        "saldo_inicial_antes": saldo_inicial_antes,
        "data_saldo_inicial_antes": data_saldo_inicial_antes,
        "saldo_atual_antes": saldo_atual_antes,
        "linha_duplicada": linha_duplicada,
        "menu_app": "caixa",
        "menu_sub": "tesouraria",
    })


@role_required(CAIXA_FINANCIAL_ROLES)
def tratar_linha_extrato(request, linha_id):
    require_sensitive_permission(request.user, "perm_caixa_conciliar_banco")
    empresa = obter_empresa_ativa(request, strict=False)
    _garantir_categorias_financeiras_padrao(empresa)
    linha = get_object_or_404(LinhaExtratoBancario, pk=linha_id, empresa=empresa)
    pode_alocar_garantia = is_management_user(request.user) and linha.status == "pendente" and linha.valor > 0
    valor_esperado = abs(linha.valor)
    tipo_esperado = "entrada" if linha.valor > 0 else "saida"
    correspondencias_exatas = movimentos_bancarios_disponiveis(
        MovimentoBancario.objects.filter(
            empresa=empresa, conta=linha.conta, tipo=tipo_esperado,
            valor=valor_esperado, data_movimento=linha.data_movimento,
        )
    )
    possui_correspondencia_exata = correspondencias_exatas.exists()
    if request.method == "POST" and request.POST.get("alocar_garantia") == "1":
        from caixa.services.garantias import conciliar_repasse_fabricante

        if not pode_alocar_garantia or possui_correspondencia_exata:
            messages.error(request, "Este crédito não pode gerar um novo repasse. Confira se já existe um movimento para vincular.")
        else:
            try:
                conciliar_repasse_fabricante(linha=linha, alocacoes=request.POST.get("alocacoes", ""), usuario=request.user)
            except ValidationError as exc:
                for mensagem in exc.messages:
                    messages.error(request, mensagem)
            except IntegrityError:
                messages.error(request, "O repasse foi alterado por outra operação. Atualize a página.")
            else:
                messages.success(request, "Repasse conciliado e distribuído pelas OS.")
                return _retorno_tesouraria(request)
        return redirect(request.get_full_path())
    acao_criar = request.method == "POST" and request.POST.get("criar_movimento") == "1"
    acao_ignorar = request.method == "POST" and request.POST.get("ignorar") == "1"
    acao_conciliar = request.method == "POST" and not acao_criar and not acao_ignorar

    form_criar = CriarMovimentoExtratoForm(
        request.POST if acao_criar else None,
        linha=linha,
        empresa=empresa,
        possui_correspondencia_exata=possui_correspondencia_exata,
    )
    if acao_criar and form_criar.is_valid():
        try:
            dados = form_criar.cleaned_data
            with transaction.atomic():
                movimento = criar_movimento_de_linha_extrato(
                    linha=linha,
                    classificacao=dados["classificacao"],
                    descricao=dados["descricao_movimento"],
                    categoria=dados.get("categoria"),
                    centro_custo=dados.get("centro_custo"),
                    conta_relacionada=dados.get("conta_relacionada"),
                    conta_pagar=dados.get("conta_pagar"),
                    forma_pagamento=dados.get("forma_pagamento"),
                    pagamento=dados.get("pagamento"),
                    aportante=dados.get("aportante") or "",
                    tipo_aporte_socio=dados.get("tipo_aporte_socio") or "adiantamento_socio",
                    aporte_origem=dados.get("aporte_origem"),
                    usuario=request.user,
                )
                conciliar_linha(linha=linha, movimento=movimento, usuario=request.user)
            messages.success(request, "Movimento criado com confirmação humana e linha conciliada.")
            return _retorno_tesouraria(request)
        except (ValidationError, IntegrityError) as exc:
            form_criar.add_error(None, exc if isinstance(exc, ValidationError) else (
                "A conciliação foi alterada por outra operação. Atualize a tela e tente novamente."
            ))
        except Exception:
            logger.exception("Falha inesperada ao criar movimento a partir da linha de extrato %s", linha.pk)
            form_criar.add_error(
                None,
                "Não foi possível criar o movimento. Nenhum dado foi gravado; revise os campos e tente novamente.",
            )
    if acao_ignorar:
        try:
            ignorar_linha(linha=linha, usuario=request.user, justificativa=request.POST.get("justificativa"))
            messages.success(request, "Linha ignorada com justificativa.")
            return _retorno_tesouraria(request)
        except ValidationError as exc:
            messages.error(request, str(exc))
    form = ConciliarExtratoForm(request.POST if acao_conciliar else None, linha=linha, empresa=empresa)
    if acao_conciliar and form.is_valid():
        try:
            conciliacao = conciliar_grupo(
                linhas=[linha],
                movimentos=form.cleaned_data["movimento"],
                usuario=request.user,
                justificativa=form.cleaned_data["justificativa"],
            )
            messages.success(
                request,
                f"Linha tratada como {conciliacao.get_status_display().lower()} com "
                f"{conciliacao.itens_movimento.count()} movimento(s).",
            )
            return _retorno_tesouraria(request)
        except (ValidationError, IntegrityError) as exc:
            form.add_error(None, exc if isinstance(exc, ValidationError) else (
                "A conciliação foi alterada por outra operação. Atualize a tela e tente novamente."
            ))
    return render(request, "caixa/conciliar_extrato.html", {
        "retorno_tesouraria": _url_retorno_tesouraria(request),
        "linha": linha, "valor_esperado": valor_esperado, "form": form, "form_criar": form_criar,
        "sugestoes": sugerir_correspondencias(linha=linha, limite=5),
        "possui_correspondencia_exata": possui_correspondencia_exata,
        "pode_alocar_garantia": pode_alocar_garantia,
        "painel_inicial": "novo" if form_criar.is_bound else ("ignorar" if acao_ignorar else "existente"),
        "menu_app": "caixa", "menu_sub": "tesouraria",
    })


@role_required(CAIXA_FINANCIAL_ROLES)
def conciliar_extrato_grupo(request):
    require_sensitive_permission(request.user, "perm_caixa_conciliar_banco")
    empresa = obter_empresa_ativa(request, strict=False)
    initial = {"conta": request.GET.get("conta")} if request.method == "GET" and request.GET.get("conta") else None
    form = ConciliacaoBancariaGrupoForm(request.POST or None, empresa=empresa, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            conciliacao = conciliar_grupo(
                linhas=form.cleaned_data["linhas"],
                movimentos=form.cleaned_data["movimentos"],
                usuario=request.user,
                justificativa=form.cleaned_data["justificativa"],
                registrar_diferenca=form.cleaned_data["registrar_diferenca"],
                tipo_diferenca=form.cleaned_data["tipo_diferenca"],
                descricao_diferenca=form.cleaned_data["descricao_diferenca"],
            )
            messages.success(request, f"Conciliação #{conciliacao.pk} registrada como {conciliacao.get_status_display().lower()}.")
            return _retorno_tesouraria(request)
        except (ValidationError, IntegrityError) as exc:
            form.add_error(None, exc if isinstance(exc, ValidationError) else (
                "A conciliação foi alterada por outra operação. Atualize a tela e tente novamente."
            ))
    return render(request, "caixa/conciliar_extrato_grupo.html", {"form": form, "menu_app": "caixa", "menu_sub": "tesouraria", "retorno_tesouraria": _url_retorno_tesouraria(request)})


@role_required(CAIXA_FINANCIAL_ROLES)
def desfazer_conciliacao_bancaria(request, conciliacao_id):
    require_sensitive_permission(request.user, "perm_caixa_conciliar_banco")
    empresa = obter_empresa_ativa(request, strict=False)
    conciliacao = get_object_or_404(ConciliacaoBancaria, pk=conciliacao_id, empresa=empresa)
    if request.method != "POST":
        return _retorno_tesouraria(request)
    try:
        desfazer_conciliacao(
            conciliacao=conciliacao,
            usuario=request.user,
            motivo=request.POST.get("motivo_desfazimento"),
        )
        messages.success(request, f"Conciliação #{conciliacao.pk} desfeita; as linhas voltaram a ficar pendentes.")
    except ValidationError as exc:
        messages.error(request, str(exc))
    return _retorno_tesouraria(request)
