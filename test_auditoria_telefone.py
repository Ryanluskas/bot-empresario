"""
Suíte de Testes Obrigatórios - Auditoria e Correção de Telefones
Bot Empresário (Santander)
"""

import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pandas as pd
from playwright.sync_api import sync_playwright

import bot_santander as bot
from bot_santander import (
    normalizar_telefone,
    formatar_telefone_visual,
    extrair_nome_linha,
    extrair_telefone_linha,
    _digitar,
    VALID_DDDS,
)


class TestTelefoneSimulacao(unittest.TestCase):
    def test_alternativas_e_padrao_autorizado(self):
        df = pd.DataFrame([{
            "DDD": "18", "FONE": "3316-0928",
            "DDD.1": "21", "FONE.1": "98765-4321",
            "CELULAR_ALTERNATIVO": "+55 (11) 97654-3210",
            "TELEFONE_SIMULACAO": "11981234567",
            "NUMERO_DOCUMENTO": "11987654321",
        }])
        bot.preparar_telefones_resultado(df)
        self.assertEqual(df.loc[0, "telefone_original"], "3316-0928")
        self.assertNotIn("TELEFONE_SIMULACAO", df.columns)

        with patch.dict(os.environ, {"SANTANDER_TELEFONE_AUTORIZADO": "99999999999"}):
            self.assertIsNone(bot.telefone_autorizado_santander())
        with patch.dict(os.environ, {"SANTANDER_TELEFONE_AUTORIZADO": "(31) 98765-4321"}):
            autorizado = bot.telefone_autorizado_santander()
        self.assertEqual(
            bot.telefones_para_simulacao(df.loc[0], autorizado),
            ("21987654321", "11976543210", "31987654321"),
        )
        df.loc[0, "telefone_original"] = "99999999999"
        self.assertEqual(bot.telefones_para_simulacao(df.loc[0], None), ("21987654321", "11976543210"))

    def test_reprocessamento_com_formulario_local_e_exportacao(self):
        df = pd.DataFrame([
            {"NOME": "Concluído", "FONE": "98765-4321", "Tem_Emprestimo": "Não"},
            {"NOME": "Alternativo", "FONE": "91111-2222", "DDD.1": "21", "FONE.1": "98765-4321", "Tem_Emprestimo": "Erro"},
            {"NOME": "Fixo", "FONE": " 3316-0928 ", "Tem_Emprestimo": "Erro"},
            {"NOME": "Recusado", "FONE": "91234-5678", "Tem_Emprestimo": "Erro"},
            {"NOME": "Novo", "FONE": "3316-0928", "CELULAR_ALTERNATIVO": "21987654321", "Tem_Emprestimo": ""},
        ]).assign(DDD="11", **{"CPF/CNPJ": "00000000001"})
        dados_originais = df.drop(columns="Tem_Emprestimo").copy()
        salvar = bot.salvar_excel
        with TemporaryDirectory() as tmp, sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page()
            page.set_content("""
                <label>Nome PF ou Sócio <input id="nome"></label>
                <label>CPF ou CNPJ <input id="cpf"></label>
                <label>DDD + Celular <input id="fone" value="99999999999"></label>
                <button disabled>Ver produtos</button>
                <script>
                    const campo = document.querySelector('#fone');
                    const botao = document.querySelector('button');
                    window.tentados = [];
                    window.enviados = [];
                    campo.addEventListener('blur', () => {
                        if (campo.value) window.tentados.push(campo.value);
                        botao.disabled = campo.value !== '21987654321';
                    });
                    botao.addEventListener('click', () => window.enviados.push(campo.value));
                </script>
            """)
            with (
                patch.object(bot, "telefone_autorizado_santander", return_value=None),
                patch.object(bot, "_keepalive"),
                patch.object(bot, "_pausa"),
                patch.object(bot.time, "sleep"),
                patch.object(bot, "_mover_mouse"),
                patch.object(bot, "clicar_simular_consignado"),
                patch.object(bot, "fechar_modais"),
                patch.object(bot, "verificar_refinanciamento", return_value="Sim"),
                patch.object(bot, "aguardar_relogin") as relogin,
                patch.object(bot, "salvar_excel", side_effect=lambda resultado, nome: salvar(resultado, str(Path(tmp) / nome))),
            ):
                bot.processar_clientes(page, df, reprocessar_erros=True)
                self.assertEqual(
                    df["Tem_Emprestimo"].tolist(),
                    ["Não", "Sim", bot.PENDENCIA_TELEFONE, bot.PENDENCIA_TELEFONE, ""],
                )
                bot.processar_clientes(page, df)

            relogin.assert_not_called()
            self.assertFalse(page.is_closed())
            self.assertEqual(page.locator("#fone").input_value(), "")
            self.assertEqual(
                page.evaluate("window.tentados"),
                ["11911112222", "21987654321", "11912345678", "21987654321"],
            )
            self.assertEqual(page.evaluate("window.enviados"), ["21987654321", "21987654321"])
            self.assertEqual(
                df["Tem_Emprestimo"].tolist(),
                ["Não", "Sim", bot.PENDENCIA_TELEFONE, bot.PENDENCIA_TELEFONE, "Sim"],
            )
            pd.testing.assert_frame_equal(df[dados_originais.columns], dados_originais)
            for nome in (bot.ARQUIVO_SAIDA, "com_refinanciamento.xlsx"):
                resultado = pd.read_excel(Path(tmp) / nome, dtype=str, keep_default_na=False)
                self.assertEqual(resultado.loc[resultado["NOME"] == "Alternativo", "telefone_original"].item(), "91111-2222")
                self.assertNotIn("telefone_simulacao", resultado.columns)
            browser.close()


def testar_normalizacao_e_tabela():
    print("=" * 70)
    print("1. TESTES DA TABELA OBRIGATÓRIA E CASOS ESPECIAIS")
    print("=" * 70)

    casos_obrigatorios = [
        {
            "entrada": "62999999999",
            "desc": "11 dígitos sem máscara",
            "esperado_norm": "62999999999",
            "esperado_visual": "(62) 99999-9999",
        },
        {
            "entrada": "6299999999",
            "desc": "10 dígitos sem máscara",
            "esperado_norm": "6299999999",
            "esperado_visual": "(62) 9999-9999",
        },
        {
            "entrada": "(62) 99999-9999",
            "desc": "Telefone com máscara completa",
            "esperado_norm": "62999999999",
            "esperado_visual": "(62) 99999-9999",
        },
        {
            "entrada": "5562999999999",
            "desc": "Telefone com código do país 55 (13 dígitos)",
            "esperado_norm": "62999999999",
            "esperado_visual": "(62) 99999-9999",
        },
        {
            "entrada": "62988887777",
            "desc": "11 dígitos número padrão",
            "esperado_norm": "62988887777",
            "esperado_visual": "(62) 98888-7777",
        },
        # Casos extras críticos:
        {
            "entrada": "+55 (62) 98888-7777",
            "desc": "+55 com máscara",
            "esperado_norm": "62988887777",
            "esperado_visual": "(62) 98888-7777",
        },
        {
            "entrada": "062999999999",
            "desc": "Zero de tronco à esquerda",
            "esperado_norm": "62999999999",
            "esperado_visual": "(62) 99999-9999",
        },
        {
            "entrada": "556232010000",
            "desc": "Fixo 10 dígitos com 55",
            "esperado_norm": "6232010000",
            "esperado_visual": "(62) 3201-0000",
        },
        {
            "entrada": "00999999999",
            "desc": "DDD 00 inválido (deve ser rejeitado, nunca retornar 00)",
            "esperado_norm": None,
            "esperado_visual": "",
        },
    ]

    todos_ok = True
    for c in casos_obrigatorios:
        entrada = c["entrada"]
        norm = normalizar_telefone(entrada)
        visual = formatar_telefone_visual(norm)

        # Regra inviolável: Nenhum resultado pode ter DDD 00 ou começar com (00)
        assert norm != "00999999999", f"ERRO: retornou 00999999999 para entrada {entrada}"
        if norm is not None:
            assert not norm.startswith("00"), f"ERRO: DDD 00 detectado em {norm}"
        if visual:
            assert not visual.startswith("(00)"), f"ERRO: visual iniciou com (00): {visual}"

        passou_norm = (norm == c["esperado_norm"])
        passou_vis = (visual == c["esperado_visual"])
        status = "OK" if (passou_norm and passou_vis) else "FALHOU"

        if status != "OK":
            todos_ok = False

        print(f"[{status}] {c['desc']:<45} | Entrada: {str(entrada):<18} -> Norm: {str(norm):<12} -> Visual: {visual:<18}")

    return todos_ok


def testar_preenchimento_navegador():
    print("\n" + "=" * 70)
    print("2. TESTE REAL NO NAVEGADOR COM PLAYWRIGHT (MÁSCARA ANGULAR)")
    print("=" * 70)

    html_content = """
    <!DOCTYPE html>
    <html>
    <head><meta charset="utf-8"><title>Portal Parceiro Santander Simulado</title></head>
    <body style="font-family: sans-serif; padding: 20px;">
        <h2>Simulação de Crédito Santander</h2>
        <form id="sim-form">
            <div>
                <label for="nome-socio">Nome PF ou Sócio</label>
                <input id="nome-socio" type="text" />
            </div>
            <div style="margin-top: 10px;">
                <label for="cpf-cnpj">CPF ou CNPJ</label>
                <input id="cpf-cnpj" type="text" />
            </div>
            <div style="margin-top: 10px;">
                <label for="campo-celular">DDD + Celular</label>
                <input id="campo-celular" type="text" autocomplete="off" />
            </div>
            <div style="margin-top: 10px;">
                <button type="button" id="btn-ver-prod">Ver produtos</button>
            </div>
        </form>
        <script>
            // Máscara Angular similar à implementada no portal Santander
            const input = document.getElementById('campo-celular');
            input.addEventListener('input', function(e) {
                let v = e.target.value.replace(/\\D/g, '');
                if (v.length > 11) v = v.slice(0, 11);
                if (v.length > 6) {
                    if (v.length === 11) {
                        e.target.value = '(' + v.slice(0, 2) + ') ' + v.slice(2, 7) + '-' + v.slice(7);
                    } else {
                        e.target.value = '(' + v.slice(0, 2) + ') ' + v.slice(2, 6) + '-' + v.slice(6);
                    }
                } else if (v.length > 2) {
                    e.target.value = '(' + v.slice(0, 2) + ') ' + v.slice(2);
                } else if (v.length > 0) {
                    e.target.value = '(' + v;
                }
            });
        </script>
    </body>
    </html>
    """

    casos_browser = [
        ("62999999999",     "(62) 99999-9999"),
        ("6299999999",      "(62) 9999-9999"),
        ("(62) 99999-9999", "(62) 99999-9999"),
        ("5562999999999",   "(62) 99999-9999"),
        ("62988887777",     "(62) 98888-7777"),
    ]

    todos_ok = True
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html_content)

        for entrada, esperado_no_input in casos_browser:
            norm = normalizar_telefone(entrada)
            loc = page.get_by_label("DDD + Celular")
            _digitar(loc, norm)

            valor_no_campo = loc.input_value()

            # Checagens obrigatórias
            sem_zeros_00 = not valor_no_campo.startswith("(00)") and "00" not in valor_no_campo[:4]
            correto = (valor_no_campo == esperado_no_input)

            if correto and sem_zeros_00:
                print(f"[PASSOU] Entrada: {entrada:<18} -> Digitado: {norm:<12} -> No campo: {valor_no_campo:<18} (Sem (00)? Sim)")
            else:
                print(f"[FALHOU] Entrada: {entrada} -> No campo: {valor_no_campo} | Esperado: {esperado_no_input}")
                todos_ok = False

        browser.close()

    return todos_ok


def testar_amostra_dataset_real():
    print("\n" + "=" * 70)
    print("3. TESTE COM BASE REAL DE CLIENTES (clientes.csv)")
    print("=" * 70)

    try:
        df = pd.read_csv("clientes.csv", sep=None, engine="python", dtype=str)
    except Exception as e:
        print(f"Aviso: clientes.csv não encontrado ({e})")
        return True

    print(f"Total de registros na base: {len(df):,}")

    primeiros_10 = df.head(10)
    sucessos = 0
    zeros_encontrados = 0

    for idx, row in primeiros_10.iterrows():
        nome = extrair_nome_linha(row)
        fone = extrair_telefone_linha(row)
        fone_vis = formatar_telefone_visual(fone)

        if fone and fone.startswith("00"):
            zeros_encontrados += 1

        print(f"  [{idx+1:02d}] {nome[:30]:<30} | Celular Orig: {str(row.get('CELULAR')):<14} | Validado: {str(fone):<12} | {fone_vis}")
        if fone:
            sucessos += 1

    print(f"\nValidados com sucesso: {sucessos}/10")
    print(f"Zeros indevidos (00) detectados: {zeros_encontrados}")
    assert zeros_encontrados == 0, "Zeros indevidos encontrados no dataset real!"
    return zeros_encontrados == 0


if __name__ == "__main__":
    t1 = testar_normalizacao_e_tabela()
    t2 = testar_preenchimento_navegador()
    t3 = testar_amostra_dataset_real()

    print("\n" + "=" * 70)
    if t1 and t2 and t3:
        print("RESULTADO GERAL: TODAS AS VALIDAÇÕES E TESTES PASSARAM COM SUCESSO!")
        print("=" * 70)
        sys.exit(0)
    else:
        print("RESULTADO GERAL: FALHA EM UMA OU MAIS ETAPAS!")
        print("=" * 70)
        sys.exit(1)
