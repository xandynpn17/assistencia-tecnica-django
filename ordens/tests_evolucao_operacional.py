from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from caixa.models import AuditoriaGarantia, CategoriaFinanceira, Comissao, ContaBancaria, ContaReceber, LancamentoCaixa, LinhaExtratoBancario, MovimentoBancario, Pagamento
from clientes.models import Cliente
from configuracoes.models import ConfiguracaoSistema, Empresa, FornecedorGarantia, MarcaGarantia, RegraGarantiaMarca
from estoque.models import PontoOperacional, Produto, UbicacaoEstoque
from orcamentos.models import ItemOrcamento, Orcamento
from ordens.models import CustoOrdemServico, LinhaTrabalho, OrdemServico, PedidoCompra, ServicoPeca
from ordens.services.compras_os import receber_pedido_os
from ordens.services.fechamento_os import FechamentoOSService


class EvolucaoOperacionalOSTests(TestCase):
    def setUp(self):
        self.empresa = Empresa.objects.create(
            nome="Empresa Evolução OS",
            cnpj="45.723.174/0001-10",
        )
        self.usuario = get_user_model().objects.create_user(
            username="gestor_evolucao_os",
            password="senha-forte-123",
            tipo_usuario="gerente",
            empresa=self.empresa,
        )
        self.cliente = Cliente.objects.create(
            empresa=self.empresa,
            nome="Cliente Evolução",
            documento="52998224725",
            telefone="11999990000",
            estado="SP",
        )
        self.ordem = OrdemServico.objects.create(
            empresa=self.empresa,
            cliente=self.cliente,
            tipo_equipamento="aspirador",
            marca_equipamento="Marca Evolução",
            modelo_equipamento="EV-1",
            defeito="Não liga",
            tipo_reparo="Fora de Garantia",
            referencia_parceiro="RP-GAR-7788",
            local_armazenamento="Prateleira A",
        )
        self.client.force_login(self.usuario)

    def test_linha_de_trabalho_preserva_local_em_branco_e_permite_alterar(self):
        url = reverse("ordens:adicionar_linha", args=[self.ordem.id])
        response = self.client.post(
            url,
            {"status": "diagnosticar", "descricao": "Análise inicial", "local_armazenamento": ""},
        )
        self.assertEqual(response.status_code, 200)
        self.ordem.refresh_from_db()
        self.assertEqual(self.ordem.local_armazenamento, "Prateleira A")

        response = self.client.post(
            url,
            {"status": "em_andamento", "descricao": "Movido para bancada", "local_armazenamento": "Bancada 3"},
        )
        self.assertEqual(response.status_code, 200)
        self.ordem.refresh_from_db()
        self.assertEqual(self.ordem.local_armazenamento, "Bancada 3")

    def test_busca_por_referencia_parceiro_com_prefixo_rp(self):
        response = self.client.get(reverse("ordens:buscar_ordens"), {"q": "rp:GAR-7788"})
        self.assertEqual(response.status_code, 200)
        resultados = response.json()["resultados"]
        self.assertEqual(len(resultados), 1)
        self.assertEqual(resultados[0]["id"], self.ordem.id)
        self.assertEqual(resultados[0]["referencia_parceiro"], "RP-GAR-7788")

    def test_orcamento_exibe_total_aprovado_e_total_selecionado(self):
        orcamento = Orcamento.objects.create(
            empresa=self.empresa,
            cliente=self.cliente,
            ordem_servico=self.ordem,
        )
        ItemOrcamento.objects.create(
            orcamento=orcamento,
            nome="Serviço aprovado",
            tipo_item="servico",
            quantidade=1,
            valor_unitario=Decimal("100.00"),
            status="aprovado",
        )
        ItemOrcamento.objects.create(
            orcamento=orcamento,
            nome="Peça pendente",
            tipo_item="peca",
            quantidade=1,
            valor_unitario=Decimal("40.00"),
            status="pendente",
        )
        response = self.client.get(
            reverse("ordens:detalhes_ordem", args=[self.ordem.id]),
            {"tab": "orcamentos"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["orcamento_stats"]["total_aprovado"], Decimal("100.00"))
        self.assertContains(response, "Total selecionado")

    def test_dashboard_mostra_pedido_de_compra_pendente(self):
        PedidoCompra.objects.create(
            empresa=self.empresa,
            ordem=self.ordem,
            titulo="Comprar motor",
            status="pendente_marca",
        )
        response = self.client.get(reverse("core:dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["pedidos_compra_pendentes_total"], 1)
        self.assertContains(response, "Pedidos de compra pendentes")

    def test_reposicao_de_estoque_nao_pode_ser_recebida_como_custo_direto(self):
        ponto = PontoOperacional.objects.create(
            empresa=self.empresa,
            codigo="LOJA",
            nome="Loja",
        )
        local = UbicacaoEstoque.objects.create(ponto_operacional=ponto, codigo="A-01")
        produto = Produto.objects.create(
            empresa=self.empresa,
            nome="Motor",
            tipo_item="peca",
            quantidade=0,
            custo_unitario=Decimal("0.00"),
            custo_medio=Decimal("0.00"),
            preco=Decimal("90.00"),
            preco_final=Decimal("90.00"),
            ponto_operacional=ponto,
            ubicacao_padrao=local,
        )
        pedido = PedidoCompra.objects.create(
            empresa=self.empresa,
            ordem=self.ordem,
            produto_estoque=produto,
            titulo="Repor motor usado na garantia",
            finalidade="reposicao_estoque_os",
            quantidade_solicitada=1,
        )
        with self.assertRaisesMessage(ValidationError, "devem ser recebidos como entrada no estoque"):
            receber_pedido_os(
                pedido=pedido,
                quantidade=1,
                custo_unitario="35.00",
                destino="uso_os",
                usuario=self.usuario,
                chave_idempotencia="reposicao-uso-direto-invalido",
            )

        recebimento = receber_pedido_os(
            pedido=pedido,
            quantidade=1,
            custo_unitario="35.00",
            destino="estoque",
            usuario=self.usuario,
            chave_idempotencia="reposicao-estoque-valido",
            produto_estoque=produto,
            ponto_operacional=ponto,
            ubicacao=local,
        )
        produto.refresh_from_db()
        self.assertEqual(produto.quantidade, 1)
        self.assertIsNotNone(recebimento.movimentacao_estoque_id)
        self.assertIsNone(recebimento.custo_os_id)

    def test_garantia_mista_separa_saldo_cliente_e_regra_por_modelo(self):
        marca = MarcaGarantia.objects.create(
            empresa=self.empresa, nome="Marca Evolução", parceira_garantia=True,
            valor_mao_obra_garantia=Decimal("60.00"),
        )
        RegraGarantiaMarca.objects.create(
            marca=marca, tipo_produto="aspirador", modelo_referencia="EV-1",
            valor_mao_obra=Decimal("18.00"), inicio_vigencia=timezone.localdate(),
        )
        self.ordem.tipo_reparo = "Garantia"
        self.ordem.marca_garantia = marca
        self.ordem.relatorio_tecnico = "Equipamento testado"
        self.ordem.tipo_reparacao = "reparacao_sem_pecas"
        self.ordem.save()
        ServicoPeca.objects.create(ordem=self.ordem, tipo="servico", nome="Adicional do cliente",
                                   valor_unitario=Decimal("100.00"), responsavel_cobranca="cliente")
        resposta = self.client.post(
            self.ordem.get_absolute_url(), {"form_type": "finalizar_caixa", "ir_caixa": "1"},
        )
        self.assertIn("valor=100.00", resposta.url)
        cobrancas = dict(ContaReceber.objects.filter(ordem_servico=self.ordem).values_list("tipo_origem", "valor_aberto"))
        self.assertEqual(cobrancas, {"cliente_os": Decimal("100.00"), "garantia_fabricante": Decimal("18.00")})

    def test_relatorio_tecnico_exclui_valor_comercial_da_fabricante(self):
        from ordens.view_modules.relatorio_financeiro import montar_resumo_financeiro_relatorio

        for nome, valor, pagador in [
            ("Serviço adicional", "100.00", "cliente"),
            ("Mão de obra de garantia", "18.00", "fabricante"),
        ]:
            ServicoPeca.objects.create(
                ordem=self.ordem, tipo="servico", nome=nome,
                valor_unitario=Decimal(valor), responsavel_cobranca=pagador,
            )
        resumo = montar_resumo_financeiro_relatorio(self.ordem)
        self.assertEqual(resumo.valor_com_desconto, Decimal("100.00"))
        self.assertEqual([linha.item.nome for linha in resumo.itens], ["Serviço adicional"])

    def test_alterar_tipo_e_salvar_valor_manual_de_garantia(self):
        url = self.ordem.get_absolute_url()
        self.client.post(url, {
            "form_type": "alterar_tipo_os", "tipo_reparo": "Garantia",
            "data_compra": timezone.localdate().isoformat(), "numero_nota_fiscal": "123",
        })
        self.ordem.refresh_from_db()
        self.assertEqual(self.ordem.tipo_reparo, "Garantia")
        self.assertEqual(self.ordem.numero_nota_fiscal, "123")
        self.assertTrue(self.ordem.linhas_trabalho.filter(usuario=self.usuario, descricao__contains="Tipo da OS").exists())
        self.client.post(url, {"form_type": "valor_manual_garantia", "valor_fabricante": "18,00"})
        self.assertFalse(ContaReceber.objects.filter(ordem_servico=self.ordem).exists())
        self.ordem.relatorio_tecnico = "Equipamento testado"
        self.ordem.tipo_reparacao = "reparacao_sem_pecas"
        self.ordem.save()
        FechamentoOSService.finalizar_para_caixa(self.ordem, usuario=self.usuario)
        self.assertEqual(ContaReceber.objects.get(ordem_servico=self.ordem).valor_aberto, Decimal("18.00"))

    def test_segunda_proposta_nao_aprova_com_outra_ja_migrada(self):
        from orcamentos.services import FluxoOrcamentoService

        for numero in (1, 2):
            proposta = Orcamento.objects.create(empresa=self.empresa, cliente=self.cliente, ordem_servico=self.ordem, numero=numero)
            item = ItemOrcamento.objects.create(orcamento=proposta, nome=f"Serviço {numero}", tipo_item="servico",
                                               quantidade=1, valor_unitario=Decimal("25"))
            if numero == 1:
                FluxoOrcamentoService.aceitar_itens(proposta, [item.pk], usuario=self.usuario)
                FluxoOrcamentoService.migrar_itens_selecionados(proposta, [item.pk], usuario=self.usuario)
            else:
                with self.assertRaisesMessage(ValueError, "outra proposta"):
                    FluxoOrcamentoService.aceitar_itens(proposta, [item.pk], usuario=self.usuario)
                item.refresh_from_db()
                self.assertEqual(item.status, "pendente")
        self.assertEqual(self.ordem.servicos_pecas.count(), 1)
        self.assertEqual(self.client.get(f"{self.ordem.get_absolute_url()}?tab=orcamentos&orcamento={proposta.pk}").status_code, 200)

    def test_rateio_insumos_inclui_diagnostico_e_desconta_custo_direto(self):
        hoje = timezone.localdate()
        categoria = CategoriaFinanceira.objects.create(
            empresa=self.empresa, nome="Insumos", tipo="saida", tratamento_rateio="insumos_oficina",
        )
        saida = LancamentoCaixa.objects.create(
            empresa=self.empresa, descricao="Estanho e capacitores", categoria=categoria,
            valor=Decimal("50.00"), tipo="saida", data_competencia=hoje,
        )
        LinhaTrabalho.objects.create(ordem=self.ordem, status="em_andamento", descricao="Diagnóstico em bancada")
        CustoOrdemServico.objects.create(
            empresa=self.empresa, ordem=self.ordem, lancamento_caixa=saida,
            origem="despesa_paga", descricao="Capacitores", quantidade=1,
            custo_unitario=Decimal("10.00"), data_competencia=hoje,
        )
        resposta = self.client.get(reverse("caixa:dre"), {"data_inicio": hoje, "data_fim": hoje})
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.context["base_bancada"], 1)
        self.assertEqual(resposta.context["insumos_por_atendimento"], Decimal("40.00"))
        self.assertEqual(resposta.context["despesas_operacionais"] + resposta.context["cmv"], Decimal("50.00"))

    def test_importacao_tabela_garantia_revisa_antes_de_gravar(self):
        marca = MarcaGarantia.objects.create(empresa=self.empresa, nome="Marca CSV", parceira_garantia=True)
        texto = "tipo_produto;linha_variante;valor_mao_obra;inicio_vigencia\naspirador;Barril;20,00;2026-01-01"
        url = reverse("configuracoes:marcas_fornecedores")
        dados = {"marca_id": marca.pk, "tabela_mao_obra": texto}

        resposta = self.client.post(url, {**dados, "form_type": "regra_prever_csv"})
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(len(resposta.context["importacao_regras"]), 1)
        self.assertFalse(marca.regras_garantia.exists())
        resposta = self.client.post(url, {**dados, "form_type": "regra_importar_csv"})
        self.assertEqual(resposta.status_code, 302)
        self.assertEqual(marca.regras_garantia.get().valor_mao_obra, Decimal("20.00"))

    def test_agrupar_encomendas_preserva_os_e_quantidades(self):
        pedidos = [
            PedidoCompra.objects.create(
                ordem=self.ordem, titulo=titulo, fornecedor_nome="Fornecedor A",
                status="aguardando_agrupar", quantidade_solicitada=quantidade,
            )
            for titulo, quantidade in (("Motor", 2), ("Placa", 1))
        ]
        url = reverse("ordens:dashboard_pedidos")
        dados = {"acao": "agrupar_encomendas", "pedidos": [pedido.pk for pedido in pedidos]}
        self.assertEqual(self.client.post(url, dados).status_code, 302)
        for pedido in pedidos:
            pedido.refresh_from_db()
        self.assertTrue(pedidos[0].lote_compra)
        self.assertEqual(pedidos[0].lote_compra, pedidos[1].lote_compra)
        self.assertEqual(pedidos[0].quantidade_pendente, Decimal("2"))
        self.assertEqual(pedidos[1].ordem, self.ordem)
        self.client.post(url, dados)
        self.assertEqual(self.ordem.linhas_trabalho.filter(descricao__contains=pedidos[0].lote_compra).count(), 2)

    def test_repasse_extrato_distribui_duas_os_com_um_movimento_e_e_repetivel_com_seguranca(self):
        from caixa.services.garantias import conciliar_repasse_fabricante

        OrdemServico.objects.filter(pk=self.ordem.pk).update(tipo_reparo="Garantia", fechada=True)
        segunda = OrdemServico.objects.create(
            empresa=self.empresa, cliente=self.cliente, tipo_reparo="Garantia",
            tipo_equipamento="aspirador", marca_equipamento="Marca Evolução", modelo_equipamento="EV-2",
            defeito="Não liga",
        )
        OrdemServico.objects.filter(pk=segunda.pk).update(fechada=True)
        banco = ContaBancaria.objects.create(empresa=self.empresa, nome="Banco do teste", banco_nome="Banco")
        linha = LinhaExtratoBancario.objects.create(
            empresa=self.empresa, conta=banco, identificador_externo="repasse-teste",
            descricao="Repasse fabricante", data_movimento=timezone.localdate(), valor=Decimal("50.00"),
        )
        alocacoes = f"{self.ordem.numero_os};18,00\n{segunda.numero_os};32,00"
        conciliar_repasse_fabricante(linha=linha, alocacoes=alocacoes, usuario=self.usuario)
        linha.refresh_from_db()
        self.assertEqual(linha.status, "conciliado")
        self.assertEqual(ContaReceber.objects.filter(tipo_origem="garantia_fabricante", status="paga").count(), 2)
        self.assertEqual(Pagamento.objects.filter(metodo="garantia_fabricante").count(), 1)
        self.assertEqual(MovimentoBancario.objects.filter(conta=banco).count(), 1)
        with self.assertRaises(ValidationError):
            conciliar_repasse_fabricante(linha=linha, alocacoes=alocacoes, usuario=self.usuario)

    def test_comissao_por_entrega_usa_data_registrada_e_nao_duplica(self):
        from caixa.services.comissoes import processar_evento_servico_finalizado
        from configuracoes.services.tenant_runtime import definir_empresa_runtime, restaurar_empresa_runtime

        config = ConfiguracaoSistema.get_configuracao(empresa=self.empresa)
        config.comissao_criterio_os = "entrega_confirmada"
        config.save(update_fields=["comissao_criterio_os"])
        tecnico = get_user_model().objects.create_user(
            username="tecnico_entrega_teste", tipo_usuario="tecnico", empresa=self.empresa,
            percentual_comissao_servico=Decimal("10.00"),
        )
        ServicoPeca.objects.create(ordem=self.ordem, tipo="servico", nome="Reparo", valor_unitario=100,
                                   tecnico_responsavel=tecnico, responsavel_cobranca="cliente")
        OrdemServico.objects.filter(pk=self.ordem.pk).update(
            status="concluida", fechada=True, relatorio_tecnico="Teste final",
            tipo_reparacao="reparacao_sem_pecas",
        )
        self.ordem.refresh_from_db()
        token = definir_empresa_runtime(self.empresa)
        try:
            self.assertEqual(processar_evento_servico_finalizado(self.ordem), 0)
            self.ordem.data_assinatura_saida = timezone.now() - timedelta(days=35)
            self.assertEqual(processar_evento_servico_finalizado(self.ordem), 1)
            self.assertEqual(processar_evento_servico_finalizado(self.ordem), 0)
            comissao = Comissao.objects.get(ordem_servico=self.ordem)
            self.assertEqual(comissao.competencia, timezone.localdate(self.ordem.data_assinatura_saida).replace(day=1))
            self.assertEqual(comissao.valor_comissao, Decimal("10.00"))
        finally:
            restaurar_empresa_runtime(token)

    def test_finalizacao_garantia_cria_conta_fabricante_sem_cobrar_cliente(self):
        fornecedor = FornecedorGarantia.objects.create(
            empresa=self.empresa,
            nome="Fabricante Evolução",
        )
        marca = MarcaGarantia.objects.create(
            empresa=self.empresa,
            nome="Marca Evolução",
            fornecedor=fornecedor,
            parceira_garantia=True,
            valor_mao_obra_garantia=Decimal("0.00"),
        )
        self.ordem.tipo_reparo = "Garantia"
        self.ordem.marca_garantia = marca
        self.ordem.relatorio_tecnico = "Equipamento reparado e testado."
        self.ordem.tipo_reparacao = "reparacao_sem_pecas"
        self.ordem.save(
            update_fields=["tipo_reparo", "marca_garantia", "relatorio_tecnico", "tipo_reparacao"]
        )
        orcamento = Orcamento.objects.create(
            empresa=self.empresa,
            cliente=self.cliente,
            ordem_servico=self.ordem,
        )
        ItemOrcamento.objects.create(
            orcamento=orcamento,
            nome="Mão de obra em garantia",
            tipo_item="servico",
            quantidade=1,
            valor_unitario=Decimal("100.00"),
            status="aprovado",
            responsavel_cobranca="fabricante",
        )

        resultado = FechamentoOSService.finalizar_para_caixa(self.ordem, usuario=self.usuario)

        self.assertTrue(resultado.atualizou_auditoria_garantia)
        auditoria = AuditoriaGarantia.objects.get(ordem_servico=self.ordem)
        self.assertEqual(auditoria.valor_previsto_fabricante, Decimal("100.00"))
        conta = ContaReceber.objects.get(
            ordem_servico=self.ordem,
            tipo_origem="garantia_fabricante",
        )
        self.assertEqual(conta.valor_original, Decimal("100.00"))
        self.assertFalse(
            ContaReceber.objects.filter(
                ordem_servico=self.ordem,
                tipo_origem="cliente_os",
                status__in=["aberta", "parcial", "vencida"],
            ).exists()
        )

        FechamentoOSService.alternar_fechamento(self.ordem, usuario=self.usuario)
        conta.refresh_from_db()
        self.assertEqual(conta.status, "cancelada")
        self.assertEqual(conta.valor_aberto, Decimal("0.00"))

        FechamentoOSService.alternar_fechamento(self.ordem, usuario=self.usuario)
        conta.refresh_from_db()
        self.assertEqual(conta.status, "aberta")
        self.assertEqual(conta.valor_original, Decimal("100.00"))
        self.assertEqual(conta.valor_aberto, Decimal("100.00"))
