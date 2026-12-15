<p align="center">
  <img src="assets/logos/empresario-symbol.svg" alt="Bot Empresário" width="140" />
</p>

# Bot Empresário

Automação (RPA) para **simulação de crédito consignado** no portal do parceiro Santander,
com interface gráfica (customtkinter) para o operador.

Processa uma base de clientes, roda a simulação de cada um e devolve o resultado filtrado.

## Stack
- Python 3
- [Playwright](https://playwright.dev/python/) — automação do navegador
- pandas + openpyxl — planilhas
- customtkinter — interface gráfica

## Instalação
```bash
pip install -r requirements.txt
playwright install
```
Ou use o `Instalar.bat` no Windows.

## Uso
```bash
python gui.py
```
No Windows, use o `Iniciar Bot.vbs` (ou `Iniciar Bot (debug).bat` para ver o log).

## Configuração
Credenciais e bases de clientes (`.csv`/`.xlsx`) **não são versionadas** — ficam protegidas pelo `.gitignore`.

Os arquivos de marca e ícones do **Bot Empresário** ficam em `assets/logos/` (`empresario-symbol.svg`, `empresario-logo-principal.svg`, `empresario-logo-horizontal.svg`, variantes monocromáticas e ícone `.ico`).

Defina a variável de ambiente `SANTANDER_TELEFONE_AUTORIZADO` antes de abrir o bot somente se o Santander autorizar oficialmente um número padrão para consultas sem celular válido. A configuração vem vazia. O bot tenta primeiro o celular original, depois os alternativos da mesma linha e, por último, o padrão autorizado. O valor `99999999999` fica reservado a testes simulados.

O relatório conserva `telefone_original` como veio da lista. Quando a lista tem colunas separadas de `DDD` e `FONE`, o `DDD` permanece na coluna própria. **Reprocessar erros** também tenta novamente pendências de telefone e registros antigos com status **Telefone Inválido**.
