# Homologação — OS, garantias e comissões

Use uma cópia de teste da base para conferir os fluxos abaixo. Não recalcule em massa comissões antigas para testar a política atual.

Na conferência de comissões, **Gerada** é a comissão calculada ainda não liberada; **Liberada** é a comissão aprovada para pagamento; **Paga** registra a quitação. **Pendente** reúne geradas e liberadas. O seletor mostra colaboradores ativos elegíveis da empresa, mesmo quando ainda não existe comissão no período.

1. **Comissões.** Cadastre um colaborador ativo, vincule um técnico ao serviço da OS e confira o percentual aplicável. Configure a empresa para apurar por OS pronta ou por entrega registrada. No segundo caso, fechar a OS sem registrar a entrega não deve liberar a produção por entrega. Confira a lista com o período de produção, a situação e o profissional; depois confira a liberação e o pagamento. Para vendas, cadastre o número do vendedor, confirme o responsável na venda e valide um produto com bônus e outro sem bônus.
2. **Garantia.** Cadastre na marca uma regra de mão de obra por equipamento, linha, variante ou modelo; use cadastro manual ou revisão de CSV. Crie uma OS com R$ 100 a cargo do cliente e R$ 18 a cargo da fabricante. Confira a separação no fechamento, na cobrança e no relatório administrativo. Entre com perfil técnico e confira que o valor da fabricante não aparece junto à comissão. Repita sem regra da fabricante: a OS deve seguir o fluxo e aparecer para conferência, sem gerar um crédito inventado.
3. **Recebimento da fabricante.** Em extrato de teste, vincule um recebimento a mais de uma OS da mesma marca informando a divisão dos valores. Confira um único movimento no banco e o abatimento em cada título. Repita a operação para verificar que não duplica. Confira também a fila de garantias sem regra e o lançamento manual por perfil autorizado.
4. **Custos.** Confirme uma peça vinculada ao estoque e uma peça avulsa comprada por R$ 60. Confira o custo interno sem exposição ao cliente. Classifique uma despesa como insumo compartilhado da oficina e confira o custo estimado na DRE. Um custo já lançado diretamente na OS não deve entrar no total estimado uma segunda vez.
5. **Pedidos e orçamentos.** Registre “Pedir peça em garantia” na linha de trabalho e informe a descrição e quantidade. Agrupe dois pedidos pendentes do mesmo fornecedor e confira o código comum e o histórico. Crie duas propostas para a mesma OS, aprove somente uma e confira o que migra para Serviços e Peças. Uma proposta já migrada exige revisão antes de aprovar a alternativa.
6. **Balcão.** No checkout, selecione uma OS e pesquise outra; o item selecionado e o valor informado devem permanecer. Desmarque a OS e repita a busca com um rascunho aberto: a seleção não deve voltar. Consulte artigos com abreviações, por exemplo `cp ip 11`, e confira que o modelo 110 não é confundido com o 11.

## Implantação

- Antes de atualizar a loja, confira o commit a instalar e faça backup do banco e dos anexos. Valide a atualização em uma cópia, incluindo as migrações pendentes de Caixa, Configurações e Ordens.
- O cadastro de regras não importa PDFs escaneados automaticamente; para eles, use o cadastro manual ou um CSV revisado. Regras comerciais e critérios de comissão devem ser confirmados pela administração.
- Em caso de regressão, pare os lançamentos na versão nova e preserve uma cópia do estado atual antes de decidir o retorno. Não restaure um backup antigo sobre novos lançamentos sem reconciliá-los.
