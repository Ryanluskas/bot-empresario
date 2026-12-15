"""
RPA - Parceiro Santander | Simulação de Crédito Consignado
"""

import os
import re
import time
import random
import logging
import threading
import queue as _queue_mod
from urllib.parse import urlsplit

import pandas as pd
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

try:
    from playwright_stealth import stealth_sync
    _STEALTH_LIB = True
except ImportError:
    _STEALTH_LIB = False

# ---------------------------------------------------------------------------
# CONFIG
# ---------------------------------------------------------------------------
ARQUIVO_ENTRADA = "clientes.csv"
ARQUIVO_SAIDA   = "resultado_filtrado.xlsx"
PENDENCIA_TELEFONE = "Pendência de telefone"
STATUS_ERRO = ("Erro", "CPF Inválido", "Telefone Inválido")
STATUS_REPROCESSAVEIS = ("Erro", "Telefone Inválido", PENDENCIA_TELEFONE)
URL_FORMULARIO  = "https://www.parceirosantander.com.br/spa-base/logged-area/recommendation/"
URL_LANDING     = "https://www.parceirosantander.com.br/spa-base/landing-page"
_PORTAL = urlsplit(URL_FORMULARIO)
_HOSTS_SANTANDER = {_PORTAL.hostname, "login.santander.com.br"}
_ORIENTACAO_LOGIN = (
    "No Brave, clique em Acessar o Portal e conclua o login, inclusive o código de verificação se solicitado. "
    "Depois, abra a área de recomendação se ela não aparecer automaticamente."
)
PERFIL_DIR      = os.path.join(
    os.environ.get("LOCALAPPDATA", os.path.expanduser(r"~\AppData\Local")),
    r"BraveSoftware\Brave-Browser\User Data",
)


def _achar_brave() -> str:
    """Brave muda de lugar conforme a instalação (máquina/usuário)."""
    candidatos = [
        os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"),
                     r"BraveSoftware\Brave-Browser\Application\brave.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
                     r"BraveSoftware\Brave-Browser\Application\brave.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""),
                     r"BraveSoftware\Brave-Browser\Application\brave.exe"),
    ]
    for c in candidatos:
        if os.path.exists(c):
            return c
    return candidatos[0]


BRAVE_EXE       = _achar_brave()
TIMEOUT         = 25_000
CPF_ACESSO      = "70958933146"
SENHA_ACESSO    = "Capi095@"

# Pausa rápida a cada N clientes (simula humano virando a página, não dorme)
BURST_MIN    = 8
BURST_MAX    = 12
DESCANSO_MIN = 45    # segundos
DESCANSO_MAX = 70    # segundos

# JS de stealth injetado em cada nova página — esconde todos os sinais de automação
STEALTH_JS = """
// Webdriver flag
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});

// Chrome APIs completas (Brave expõe window.chrome mas pode estar incompleto via CDP)
if (!window.chrome) window.chrome = {};
if (!window.chrome.runtime) window.chrome.runtime = {};
const _rt = window.chrome.runtime;
if (!_rt.connect)       _rt.connect       = function(){return {onDisconnect:{addListener:function(){}},postMessage:function(){}}};
if (!_rt.sendMessage)   _rt.sendMessage   = function(){};
if (!_rt.getManifest)   _rt.getManifest   = function(){return {}};
if (!_rt.onConnect)     _rt.onConnect     = {addListener:function(){}};
if (!_rt.onMessage)     _rt.onMessage     = {addListener:function(){}};
if (!window.chrome.loadTimes) window.chrome.loadTimes = function(){return null};
if (!window.chrome.csi) window.chrome.csi = function(){return {startE:Date.now(),onloadT:Date.now(),pageT:1,tran:15}};
if (!window.chrome.app) window.chrome.app = {isInstalled:false,getDetails:function(){return null},getIsInstalled:function(){return false}};

// Remove rastros do CDP (Chromium DevTools Protocol)
try { ['cdc_adoQpoasnfa76pfcZLmcfl_Array','cdc_adoQpoasnfa76pfcZLmcfl_Promise',
       'cdc_adoQpoasnfa76pfcZLmcfl_Symbol','__playwright','__pw_manual','__webdriver_script_fn',
       'domAutomation','domAutomationController','_phantom','callPhantom',
       '_selenium','__driver_evaluate','__webdriver_evaluate','__selenium_evaluate',
       '__fxdriver_evaluate','__driver_unwrapped','__webdriver_unwrapped',
       '__selenium_unwrapped','__fxdriver_unwrapped'].forEach(k=>{try{delete window[k]}catch(e){}});
} catch(e) {}

// Permissions API (Brave normalmente ok, mas cobre o caso de CDP resetar)
try {
    const _origPQ = navigator.permissions.query.bind(navigator.permissions);
    navigator.permissions.__proto__.query = (p) =>
        p.name === 'notifications'
            ? Promise.resolve({state: Notification.permission, onchange: null})
            : _origPQ(p);
} catch(e) {}

// Navigator properties realistas
const _def = (obj, prop, val) => {
    try { Object.defineProperty(obj, prop, {get: ()=>val, configurable:true}); } catch(e) {}
};
_def(navigator, 'languages',         ['pt-BR','pt','en-US','en']);
_def(navigator, 'hardwareConcurrency', 8);
_def(navigator, 'platform',           'Win32');
_def(navigator, 'deviceMemory',       8);
_def(navigator, 'maxTouchPoints',     0);
_def(navigator, 'vendor',            'Google Inc.');
_def(navigator, 'appVersion',        '5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36 Brave/136');

// Plugins não-vazios (browser real tem plugins)
try {
    const pdf = {type:'application/pdf',description:'Portable Document Format',suffixes:'pdf'};
    const plug = {name:'Chrome PDF Plugin',description:'Portable Document Format',filename:'internal-pdf-viewer',length:1,0:pdf,item:i=>plug[i],namedItem:()=>null};
    pdf.enabledPlugin = plug;
    Object.defineProperty(navigator, 'plugins', {get:()=>{
        const a = [plug]; a.item=i=>a[i]; a.namedItem=n=>a.find(p=>p.name===n)||null; a.refresh=()=>{};
        return a;
    }, configurable:true});
} catch(e) {}
"""

# ---------------------------------------------------------------------------
# CANAIS GUI (usados pela interface gráfica; no modo terminal ficam ociosos)
# ---------------------------------------------------------------------------
_stop_event   = threading.Event()   # GUI seta para parar o bot
_otp_queue    = _queue_mod.Queue()  # Fila do fluxo de login legado
_status_queue = _queue_mod.Queue()  # Bot envia progresso/status para a GUI

# Keepalive de sessão
_ultimo_keepalive = 0.0

logging.basicConfig(
    filename="bot_log.txt",
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    encoding="utf-8",
)
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# STEALTH
# ---------------------------------------------------------------------------
def _aplicar_stealth(page):
    """Aplica playwright-stealth + JS extra em uma página."""
    try:
        if _STEALTH_LIB:
            stealth_sync(page)
    except Exception:
        pass
    try:
        page.add_init_script(STEALTH_JS)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# HELPERS
# ---------------------------------------------------------------------------
def _pausa(a=0.4, b=0.9):
    time.sleep(random.uniform(a, b))


def _mover_mouse(page):
    """Move o mouse para posição aleatória — gera dados de movimento para o Akamai."""
    try:
        page.mouse.move(
            random.randint(180, 1050),
            random.randint(120, 660),
        )
    except Exception:
        pass


def _keepalive(page):
    """Faz uma requisição silenciosa para manter a sessão viva (a cada 4 min)."""
    global _ultimo_keepalive
    agora = time.time()
    if agora - _ultimo_keepalive > 90:
        try:
            page.evaluate("fetch(window.location.href, {method:'HEAD'}).catch(()=>{})")
        except Exception:
            pass
        _ultimo_keepalive = agora


# ---------------------------------------------------------------------------
# VALIDAÇÃO E NORMALIZAÇÃO DE DADOS (TELEFONE / NOME)
# ---------------------------------------------------------------------------
VALID_DDDS = {
    "11", "12", "13", "14", "15", "16", "17", "18", "19",
    "21", "22", "24", "27", "28",
    "31", "32", "33", "34", "35", "37", "38",
    "41", "42", "43", "44", "45", "46", "47", "48", "49",
    "51", "53", "54", "55",
    "61", "62", "63", "64", "65", "66", "67", "68", "69",
    "71", "73", "74", "75", "77", "79",
    "81", "82", "83", "84", "85", "86", "87", "88", "89",
    "91", "92", "93", "94", "95", "96", "97", "98", "99",
}


def normalizar_telefone(valor, ddd_fallback: str = "") -> str:
    """
    Normaliza e valida número de telefone brasileiro para preenchimento.

    Regras de conformidade:
    - Preserva os dígitos originais.
    - Remove formatações existentes (espaços, traços, parênteses).
    - Identifica e remove DDI 55 (ex: 5562999999999 -> 62999999999).
    - Remove zeros de operadora/tronco à esquerda (ex: 062999999999 -> 62999999999).
    - Valida o DDD contra a tabela oficial da Anatel (nunca aceita '00').
    - Distingue e preserva telefones de 10 dígitos (fixo/móvel antigo) e 11 dígitos (celular).
    - Se o número tiver 8 ou 9 dígitos e houver ddd_fallback válido, junta ambos.
    - NUNCA gera zeros indevidos ("00") e nunca completa artificialmente.
    - Retorna apenas a string de dígitos (10 ou 11) ou None se inválido.
    """
    if valor is None:
        return None

    s = str(valor).strip()
    if not s or s.lower() in ("nan", "none", "null", "undefined"):
        return None

    if s.endswith(".0"):
        s = s[:-2]

    digits = re.sub(r"\D", "", s)
    if not digits:
        return None

    # Se começa com 00 (ex: 0055...), remove prefixo internacional
    if digits.startswith("00") and len(digits) > 12:
        digits = digits[2:]

    # Remove zeros de tronco à esquerda se houver DDD válido em seguida
    while digits.startswith("0") and len(digits) > 11:
        digits = digits[1:]

    # Trata DDI 55
    if digits.startswith("55") and len(digits) in (12, 13):
        pos_ddi = digits[2:]
        ddd_candidato = pos_ddi[:2]
        if ddd_candidato in VALID_DDDS:
            digits = pos_ddi

    if len(digits) == 12 and digits.startswith("0"):
        digits = digits[1:]

    # Se tem 8 ou 9 dígitos (sem DDD), tenta ddd_fallback se fornecido e válido
    if len(digits) in (8, 9) and ddd_fallback:
        ddd_clean = re.sub(r"\D", "", str(ddd_fallback).strip())[:2]
        if ddd_clean in VALID_DDDS:
            digits = ddd_clean + digits

    # Validação de tamanho (10 dígitos para fixo / 11 dígitos para celular)
    if len(digits) not in (10, 11):
        return None

    # Validação de DDD (rejeita 00 e qualquer DDD inexistente no Brasil)
    ddd = digits[:2]
    if ddd not in VALID_DDDS:
        return None

    return digits


def formatar_telefone_visual(digits: str) -> str:
    """Retorna o telefone formatado visualmente para exibição/logs."""
    if not digits:
        return ""
    if len(digits) == 11:
        return f"({digits[:2]}) {digits[2:7]}-{digits[7:]}"
    elif len(digits) == 10:
        return f"({digits[:2]}) {digits[2:6]}-{digits[6:]}"
    return digits


def extrair_nome_linha(linha) -> str:
    """Extrai o nome do cliente verificando variações comuns de colunas."""
    for col in ["NOME", "NOME DO SERVIDOR", "NOME CLIENTE", "NOME_CLIENTE", "CLIENTE", "RAZAO SOCIAL", "RAZAO_SOCIAL"]:
        if col in linha.index:
            v = linha.get(col)
            if v is not None and not pd.isna(v):
                s = str(v).strip()
                if s and s.lower() != "nan":
                    return s
    for col in linha.index:
        if "NOME" in str(col).upper():
            v = linha.get(col)
            if v is not None and not pd.isna(v):
                s = str(v).strip()
                if s and s.lower() != "nan":
                    return s
    return "Lead"


_COLUNAS_TELEFONE = (
    "CELULAR", "TELEFONE", "CONTATO", "WHATSAPP", "TEL", "FONE",
    "NUMERO", "DDD + CELULAR", "TELEFONE CELULAR", "CEL",
)
_PADRAO_COLUNA_TELEFONE = re.compile(
    r"^(?:(?:DDD_\+_)?(?:CELULAR|TELEFONE|FONE|CONTATO|WHATSAPP|TEL|CEL)(?:\d+$|_|$)|NUMERO(?:_?\d+)?$)"
)


def extrair_telefone_linha(linha) -> str:
    """
    Localiza e normaliza o telefone do cliente na linha.
    Suporta:
    1. Coluna única (CELULAR, TELEFONE, CONTATO, WHATSAPP, TEL, FONE, NUMERO, etc.).
    2. Colunas separadas de DDD e FONE (incluindo sufixos DDD.1, FONE.1, etc.).
    3. Qualquer coluna de telefone/celular genérica.
    Retorna apenas a string de 10 ou 11 dígitos normalizada e validada, ou None se inválido.
    """
    ddd_base = str(linha.get("DDD", "")).strip()

    # 1. Procura nas colunas prioritárias de número único
    for col in (*_COLUNAS_TELEFONE, "CELULAR1", "TELEFONE1"):
        if col in linha.index:
            v = linha.get(col)
            norm = normalizar_telefone(v, ddd_fallback=ddd_base)
            if norm:
                return norm

    # 2. Procura em pares DDD + FONE (com prioridade para WhatsApp se houver)
    candidato = None
    for i in range(8):
        sfx = "" if i == 0 else f".{i}"
        d = str(linha.get(f"DDD{sfx}", "")).strip()
        f = str(linha.get(f"FONE{sfx}", "")).strip()
        w = str(linha.get(f"POSSUI-WHATSAPP{sfx}", "0")).strip()
        if d and f and d.lower() != "nan" and f.lower() != "nan":
            comb = normalizar_telefone(f, ddd_fallback=d)
            if comb:
                if w == "1" and len(comb) == 11:
                    return comb
                if candidato is None:
                    candidato = comb

    if candidato:
        return candidato

    # 3. Busca genérica em qualquer coluna cujo cabeçalho lembre telefone/celular
    for col in linha.index:
        c_upper = str(col).upper()
        if any(term in c_upper for term in ["CELULAR", "TELEFONE", "FONE", "CONTATO", "WHATSAPP"]) and "DDD" not in c_upper:
            norm = normalizar_telefone(linha.get(col), ddd_fallback=ddd_base)
            if norm:
                return norm

    return None


def _chave_coluna(coluna) -> str:
    return re.sub(r"[\s_.-]+", "_", str(coluna).strip().upper())


def preparar_telefones_resultado(df: pd.DataFrame):
    """Copia o contato original, com a grafia da fonte, para o relatório."""
    colunas = {_chave_coluna(coluna): coluna for coluna in df.columns}
    if "telefone_original" not in df.columns:
        prioritarias = (
            "TELEFONE_ORIGINAL", "CELULAR_ORIGINAL", "FONE_ORIGINAL",
            "TELEFONE_PRINCIPAL", "CELULAR_PRINCIPAL", "FONE_PRINCIPAL",
            *_COLUNAS_TELEFONE,
        )
        origem = next(
            (colunas[_chave_coluna(coluna)] for coluna in prioritarias
             if _chave_coluna(coluna) in colunas),
            None,
        )
        df["telefone_original"] = df[origem] if origem is not None else ""
    for coluna in list(df.columns):
        if _chave_coluna(coluna) == "TELEFONE_SIMULACAO":
            del df[coluna]


def _celular_para_simulacao(valor, ddd="") -> str | None:
    if not re.fullmatch(r"\+?[\d\s().-]+", str(valor).strip()):
        return None
    celular = normalizar_telefone(valor, ddd_fallback=ddd)
    if celular and len(celular) == 11 and celular[2] == "9" and celular != "99999999999":
        return celular
    return None


def telefone_autorizado_santander() -> str | None:
    """A configuração deve ser preenchida somente com autorização do Santander."""
    return _celular_para_simulacao(os.environ.get("SANTANDER_TELEFONE_AUTORIZADO", ""))


def telefones_para_simulacao(linha, telefone_autorizado: str | None) -> tuple[str, ...]:
    """Devolve os candidatos da própria linha e, por último, o padrão autorizado."""
    valores = {_chave_coluna(coluna): valor for coluna, valor in linha.items()}
    ddd_base = valores.get("DDD", "")
    telefone_original = linha.get("telefone_original", valores.get("TELEFONE_ORIGINAL"))
    candidatos = [_celular_para_simulacao(telefone_original, valores.get("DDD_ORIGINAL", ddd_base))]
    for coluna, valor in valores.items():
        if coluna in ("TELEFONE_ORIGINAL", "TELEFONE_SIMULACAO"):
            continue
        if not _PADRAO_COLUNA_TELEFONE.search(coluna):
            continue
        sufixo = re.search(r"((?:ALTERNATIV[OA]|SECUNDARI[OA]|ALT)(?:_?\d+)?|\d+)$", coluna)
        ddd = ddd_base
        if sufixo:
            chave = sufixo[1]
            ddd = valores.get(f"DDD_{chave}", valores.get(f"DDD{chave}", ddd_base))
        candidatos.append(_celular_para_simulacao(valor, ddd))

    candidatos.append(_celular_para_simulacao(telefone_autorizado))
    return tuple(dict.fromkeys(candidato for candidato in candidatos if candidato))


def _digitar(locator, texto: str):
    """Digita com velocidade de digitador rápido — gera eventos de teclado reais."""
    try:
        locator.click()
        locator.fill("")
        locator.press("Control+a")
        locator.press("Backspace")
        locator.type(texto, delay=random.randint(38, 72))
    except Exception:
        locator.fill(texto)


# ---------------------------------------------------------------------------
# SESSÃO / URL
# ---------------------------------------------------------------------------
class AcessoSantanderNegado(RuntimeError):
    pass


def _verificar_acesso_santander(ctx):
    """Interrompe o fluxo se o Santander exibir uma página de acesso negado."""
    textos_negado = {"access denied", "acesso negado"}
    for aba in ctx.pages:
        if urlsplit(aba.url).hostname not in _HOSTS_SANTANDER:
            continue
        try:
            if aba.title().strip().casefold() not in textos_negado:
                cabecalhos = aba.locator("h1").all_text_contents()
                if not any(t.strip().casefold() in textos_negado for t in cabecalhos):
                    continue
        except PlaywrightError:
            continue  # A aba pode ter sido fechada ou redirecionada.

        mensagem = "O Santander negou o acesso. Se o erro persistir no login manual, contate o suporte do portal."
        try:
            corpo = aba.locator("body").text_content(timeout=1000) or ""
        except PlaywrightError:
            corpo = ""
        referencia = re.search(r"\bReference\s+#([a-z0-9]+(?:\.[a-z0-9]+)+)\b", corpo, re.IGNORECASE)
        if referencia:
            mensagem += f" Referência do Santander #{referencia[1]}."
        raise AcessoSantanderNegado(mensagem)


def _url_real(page) -> str:
    """URL real via JS — captura pushState do Angular SPA."""
    try:
        return page.evaluate("window.location.href")
    except Exception:
        return page.url


def sessao_expirada(page) -> bool:
    url = _url_real(page).lower()
    return "landing-page" in url or "/login" in url or "logout" in url


def _encontrar_pagina_formulario(ctx):
    """Varre todas as abas e retorna a primeira com o formulário."""
    for p in ctx.pages:
        try:
            url = urlsplit(_url_real(p))
            if (
                (url.scheme, url.netloc) == (_PORTAL.scheme, _PORTAL.netloc)
                and url.path.rstrip("/") == _PORTAL.path.rstrip("/")
            ):
                return p
        except Exception:
            continue
    return None


def _aguardar_formulario_autenticado(ctx, timeout=None):
    prazo = None if timeout is None else time.monotonic() + timeout
    while not _stop_event.is_set() and ctx.pages:
        _verificar_acesso_santander(ctx)
        formulario = _encontrar_pagina_formulario(ctx)
        if formulario is not None:
            return formulario
        if prazo is not None and time.monotonic() >= prazo:
            return None
        _stop_event.wait(1)
    return None


def _achar_pagina_login(ctx):
    """Retorna a aba de login (openid-connect / keycloak / /login)."""
    for p in ctx.pages:
        try:
            url = urlsplit(p.url)
            if url.scheme == "https" and url.hostname in _HOSTS_SANTANDER and any(
                k in url.path.lower() for k in ("openid", "/login", "corp/protocol", "keycloak", "/auth")
            ):
                return p
        except Exception:
            pass
    return None


# ---------------------------------------------------------------------------
# AUTO-LOGIN
# ---------------------------------------------------------------------------
def _preencher_input_angular(page, seletores: list, valor: str) -> bool:
    """Preenche input Angular via fill + disparo de eventos nativos como fallback."""
    for sel in seletores:
        try:
            loc = page.locator(sel).first
            loc.click(force=True, timeout=2000)
            time.sleep(0.2)
            loc.fill(valor, force=True)
            page.evaluate(f"""
                const el = document.querySelector('{sel}');
                if (el) {{
                    const s = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                    s.call(el, {repr(valor)});
                    el.dispatchEvent(new Event('input',  {{bubbles:true}}));
                    el.dispatchEvent(new Event('change', {{bubbles:true}}));
                    el.dispatchEvent(new Event('blur',   {{bubbles:true}}));
                }}
            """)
            return True
        except Exception:
            pass
    return False


def _clicar_acessar_portal(page) -> bool:
    """Clica no botão Acessar o Portal. Retorna True se clicou."""
    for sel in [
        'button:has-text("Acessar o Portal")',
        'a:has-text("Acessar o Portal")',
        ':has-text("Acessar o Portal")',
    ]:
        try:
            loc = page.locator(sel).first
            if loc.is_visible(timeout=3000):
                loc.click()
                return True
        except Exception:
            pass
    return False


def tentar_login_automatico(page) -> bool:
    """
    Tenta login automático em duas fases:
    1. SSO silencioso — se Keycloak ainda tem sessão válida, reconecta em 2-3s sem preencher nada
    2. Preenchimento CPF+senha — se SSO não funcionar
    """
    ctx = page.context
    _verificar_acesso_santander(ctx)

    # --- Fase 1: SSO silencioso ---
    # Clica "Acessar o Portal" e aguarda 8s para SSO redirecionar automaticamente
    try:
        for t in ["Continuar", "Fechar", "Ok", "Entendi", "Aceitar"]:
            try:
                b = page.locator(f'button:has-text("{t}")')
                if b.count() > 0 and b.first.is_visible(timeout=200):
                    b.first.click()
            except Exception:
                pass

        _clicar_acessar_portal(page)

        for _ in range(16):   # aguarda até 8s por SSO
            time.sleep(0.5)
            _verificar_acesso_santander(ctx)
            if _encontrar_pagina_formulario(ctx) is not None:
                logger.info("Auto-login: SSO silencioso OK")
                print("  Auto-login: SSO OK!\n", flush=True)
                return True

        logger.info("Auto-login: SSO não funcionou, tentando CPF+senha")
    except AcessoSantanderNegado:
        raise
    except Exception as e:
        logger.warning(f"Auto-login fase SSO: {e}")

    # --- Fase 2: preenche CPF + senha na aba de login ---
    try:
        lp = _achar_pagina_login(ctx)
        if lp is None:
            return False

        logger.info("Auto-login: preenchendo formulário de login")
        _aplicar_stealth(lp)

        try:
            lp.wait_for_selector('input', timeout=8000)
        except Exception:
            return False
        time.sleep(0.8)

        try:
            lp.keyboard.press("Escape")
            time.sleep(0.2)
        except Exception:
            pass

        # --- Preenche CPF via Shadow DOM (campo id="inputUser") ---
        cpf_ok = False

        # Tenta direto pelo id (fora do shadow root ou shadow open)
        for sel in ['input#inputUser', 'input[id="inputUser"]', 'input[type="text"]']:
            try:
                loc = lp.locator(sel).first
                if loc.is_visible(timeout=2000):
                    loc.click(force=True)
                    time.sleep(0.15)
                    loc.fill(CPF_ACESSO)
                    cpf_ok = True
                    break
            except Exception:
                pass

        # Fallback: injeta via JS percorrendo todos os shadow roots da página
        if not cpf_ok:
            try:
                result = lp.evaluate(f"""
                    (function() {{
                        function findInShadow(root, id) {{
                            const el = root.querySelector && root.querySelector('#' + id);
                            if (el) return el;
                            const all = root.querySelectorAll && root.querySelectorAll('*');
                            if (!all) return null;
                            for (const node of all) {{
                                if (node.shadowRoot) {{
                                    const found = findInShadow(node.shadowRoot, id);
                                    if (found) return found;
                                }}
                            }}
                            return null;
                        }}
                        const el = findInShadow(document, 'inputUser');
                        if (!el) return false;
                        el.focus();
                        const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                        setter.call(el, {repr(CPF_ACESSO)});
                        el.dispatchEvent(new Event('input',  {{bubbles:true}}));
                        el.dispatchEvent(new Event('change', {{bubbles:true}}));
                        el.dispatchEvent(new Event('blur',   {{bubbles:true}}));
                        return true;
                    }})()
                """)
                cpf_ok = bool(result)
            except Exception:
                pass

        if not cpf_ok:
            logger.warning("Auto-login: campo CPF não encontrado")
            return False

        time.sleep(0.5)

        # --- Preenche Senha ---
        senha_ok = False
        for sel in ['input[type="password"]', 'input[id*="senha"]',
                    'input[name*="senha"]', 'input[formcontrolname*="senha"]',
                    'input[formcontrolname*="password"]']:
            try:
                loc = lp.locator(sel).first
                if loc.is_visible(timeout=2000):
                    loc.click(force=True)
                    time.sleep(0.15)
                    loc.fill(SENHA_ACESSO)
                    senha_ok = True
                    break
            except Exception:
                pass

        if not senha_ok:
            # Fallback shadow DOM para senha
            try:
                result = lp.evaluate(f"""
                    (function() {{
                        function findInShadow(root, type) {{
                            const el = root.querySelector && root.querySelector('input[type="' + type + '"]');
                            if (el) return el;
                            const all = root.querySelectorAll && root.querySelectorAll('*');
                            if (!all) return null;
                            for (const node of all) {{
                                if (node.shadowRoot) {{
                                    const found = findInShadow(node.shadowRoot, type);
                                    if (found) return found;
                                }}
                            }}
                            return null;
                        }}
                        const el = findInShadow(document, 'password');
                        if (!el) return false;
                        el.focus();
                        const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                        setter.call(el, {repr(SENHA_ACESSO)});
                        el.dispatchEvent(new Event('input',  {{bubbles:true}}));
                        el.dispatchEvent(new Event('change', {{bubbles:true}}));
                        el.dispatchEvent(new Event('blur',   {{bubbles:true}}));
                        return true;
                    }})()
                """)
                senha_ok = bool(result)
            except Exception:
                pass

        if not senha_ok:
            logger.warning("Auto-login: campo senha não encontrado")
            return False

        time.sleep(0.5)

        for sel in ['button[type="submit"]', 'button:has-text("Entrar")',
                    'button:has-text("Acessar")', 'button:has-text("Login")',
                    'input[type="submit"]']:
            try:
                b = lp.locator(sel).first
                if b.is_visible(timeout=800):
                    b.click()
                    break
            except Exception:
                pass

        print("  Auto-login: aguardando resposta...", flush=True)
        otp_avisado = False
        for seg in range(90):
            time.sleep(1)
            _verificar_acesso_santander(ctx)
            if _encontrar_pagina_formulario(ctx) is not None:
                logger.info("Auto-login: CPF+senha OK")
                print("  Auto-login: OK!\n", flush=True)
                _status_queue.put({"type": "login_ok"})
                return True

            # Detecta tela de OTP
            if not otp_avisado:
                try:
                    for p2 in ctx.pages:
                        if p2.locator('input[maxlength="1"]').count() >= 4:
                            otp_avisado = True
                            _status_queue.put({"type": "otp_needed"})
                            print("\n  CÓDIGO OTP necessário — digite na interface ou no Brave!\n")
                            try:
                                import winsound
                                for _ in range(3):
                                    winsound.Beep(1000, 400)
                                    time.sleep(0.15)
                            except Exception:
                                pass
                            break
                except Exception:
                    pass

            # Tenta pegar OTP da fila (enviado pela GUI)
            try:
                otp_code = _otp_queue.get_nowait()
                for p2 in ctx.pages:
                    try:
                        inputs1 = p2.locator('input[maxlength="1"]')
                        inputs6 = p2.locator('input[maxlength="6"]')
                        if inputs1.count() >= 4:
                            for i, ch in enumerate(otp_code[:inputs1.count()]):
                                inputs1.nth(i).fill(ch)
                        elif inputs6.count() > 0:
                            inputs6.first.fill(otp_code)
                        # Tenta submeter
                        for sel in ['button[type="submit"]', 'button:has-text("Confirmar")',
                                    'button:has-text("Verificar")', 'button:has-text("Entrar")']:
                            b = p2.locator(sel).first
                            if b.is_visible(timeout=500):
                                b.click()
                                break
                        break
                    except Exception:
                        pass
            except _queue_mod.Empty:
                pass

            if seg % 20 == 19:
                print(f"  Aguardando login... ({90-seg-1}s)", flush=True)

        return False

    except AcessoSantanderNegado:
        raise
    except Exception as e:
        logger.warning(f"Auto-login fase CPF: {e}")
        return False


def _abrir_portal(page):
    try:
        page.goto(URL_LANDING, wait_until="domcontentloaded", timeout=15_000)
    except PlaywrightTimeoutError:
        # A página pode completar o carregamento enquanto o bot aguarda o login.
        pass


def aguardar_relogin(page):
    """Aguarda o operador recuperar a sessão pelo portal."""
    ctx = page.context
    _verificar_acesso_santander(ctx)
    if _stop_event.is_set():
        return None

    encontrada = _encontrar_pagina_formulario(ctx)
    if encontrada is not None:
        return encontrada

    _status_queue.put({"type": "sessao_expirada"})
    print(f"Sessão expirada. {_ORIENTACAO_LOGIN}", flush=True)
    if _achar_pagina_login(ctx) is None and not urlsplit(page.url).path.endswith("/landing-page"):
        _abrir_portal(page)

    encontrada = _aguardar_formulario_autenticado(ctx, timeout=7200)
    if encontrada is not None:
        _status_queue.put({"type": "login_ok"})
    return encontrada


# ---------------------------------------------------------------------------
# DADOS
# ---------------------------------------------------------------------------
def salvar_excel(df: pd.DataFrame, caminho: str, tentativas: int = 5, espera: float = 3.0) -> bool:
    """Salva o DataFrame em xlsx com retries. Não derruba o bot se o arquivo
    estiver aberto no Excel (comum causar OSError/[Errno 22] nesse caso).

    Grava primeiro num arquivo temporário e só troca pelo definitivo com
    os.replace (atômico no Windows) — assim uma queda/crash no meio da
    gravação nunca deixa o xlsx principal corrompido pela metade."""
    _raiz, _ext = os.path.splitext(caminho)
    tmp = f"{_raiz}.tmp{_ext}"
    for tentativa in range(1, tentativas + 1):
        try:
            df.to_excel(tmp, index=False)
            os.replace(tmp, caminho)
            return True
        except (PermissionError, OSError) as e:
            logger.warning(f"Falha ao salvar '{caminho}' (tentativa {tentativa}/{tentativas}): {e}")
            if tentativa < tentativas:
                time.sleep(espera)

    try:
        if os.path.exists(tmp):
            os.remove(tmp)
    except OSError:
        pass

    msg = f"Não consegui salvar '{caminho}' — feche o arquivo se estiver aberto no Excel. Progresso mantido em memória."
    logger.error(msg)
    _status_queue.put({"type": "log", "msg": f"AVISO: {msg}"})
    return False


def carregar_dados() -> pd.DataFrame:
    if os.path.exists(ARQUIVO_SAIDA):
        print(f"Retomando: lendo '{ARQUIVO_SAIDA}' ...")
        df = pd.read_excel(ARQUIVO_SAIDA, dtype=str, keep_default_na=False)
        pendentes = df["Tem_Emprestimo"].str.strip() == ""
        print(f"  {len(df)} registros | {pendentes.sum()} pendentes.\n")
        return df

    print(f"Lendo '{ARQUIVO_ENTRADA}' ...")
    df = pd.read_csv(
        ARQUIVO_ENTRADA, sep=None, engine="python", dtype=str, encoding="utf-8-sig",
        keep_default_na=False,
    )
    df.columns = [c.strip().upper() for c in df.columns]
    coluna_cpf = next((c for c in df.columns if "CPF" in c), None)
    if coluna_cpf is None:
        raise ValueError("Coluna CPF não encontrada: " + str(df.columns.tolist()))
    df.rename(columns={coluna_cpf: "CPF/CNPJ"}, inplace=True)
    df["Tem_Emprestimo"] = ""
    print(f"  {len(df)} registros.\n")
    return df


# ---------------------------------------------------------------------------
# FORMULÁRIO
# ---------------------------------------------------------------------------
def aguardar_formulario(page):
    for tentativa in range(4):
        try:
            # 1. Se já está visível o campo "Nome PF ou Sócio", já estamos no formulário de simulação!
            lbl_nome = page.locator('label').filter(has_text="Nome")
            if lbl_nome.count() > 0 and lbl_nome.first.is_visible():
                return

            # 2. Se estiver na tela inicial do portal com o card "Ver produtos" / "O produto ideal está aqui", clica nele
            card_btn = page.locator(':has-text("Ver produtos")').filter(has_text="Ver produtos").last
            if card_btn.count() > 0 and card_btn.is_visible():
                try:
                    card_btn.click()
                    time.sleep(1.5)
                except Exception:
                    pass
                if page.locator('label').filter(has_text="Nome").count() > 0:
                    return

            page.wait_for_selector('label:has-text("Nome")', timeout=6_000)
            if page.locator('label').filter(has_text="Nome").count() > 0:
                return
        except PlaywrightTimeoutError:
            pass
        except Exception:
            pass
        if tentativa < 3:
            time.sleep(2)
    raise PlaywrightTimeoutError("Formulário não encontrado após tentativas")

class TelefoneNaoAceito(RuntimeError):
    pass


def preencher_formulario(page, nome: str, cpf: str, telefones: tuple[str, ...]):
    aguardar_formulario(page)
    _pausa()
    _mover_mouse(page)
    _digitar(page.get_by_label("Nome PF ou Sócio"), nome)
    _pausa()
    _mover_mouse(page)
    _digitar(page.get_by_label("CPF ou CNPJ"), cpf)
    _pausa()
    _mover_mouse(page)
    campo = page.get_by_label("DDD + Celular")
    botao = page.locator('button:has-text("Ver produtos")')
    for telefone_simulacao in telefones:
        _digitar(campo, telefone_simulacao)
        campo.press("Tab")
        _pausa()
        if botao.is_enabled(timeout=1000):
            valor = campo.input_value(timeout=1000)
            if re.sub(r"\D", "", valor) == telefone_simulacao:
                botao.click()
                return

    campo.fill("")
    raise TelefoneNaoAceito("O formulário não aceitou os celulares disponíveis para a consulta.")


# ---------------------------------------------------------------------------
# AUTOMAÇÃO
# ---------------------------------------------------------------------------
def clicar_simular_consignado(page):
    page.wait_for_selector('text=Vitrine de produtos', timeout=TIMEOUT)
    _mover_mouse(page)
    _pausa()

    if page.locator('text=Produto não disponível').count() > 0:
        for t in ["Cancelar", "Não", "Fechar", "Ok"]:
            try:
                b = page.locator(f'button:has-text("{t}")')
                if b.count() > 0 and b.first.is_visible():
                    b.first.click(timeout=2000)
                    time.sleep(1.0)
                    try:
                        sim = page.locator('button:has-text("Sim")')
                        if sim.count() > 0 and sim.first.is_visible():
                            sim.first.click(timeout=2000)
                            time.sleep(0.5)
                    except Exception:
                        pass
                    break
            except Exception:
                pass
        raise Exception("não disponível")

    clicou = False
    try:
        card = page.locator(':has-text("Consignado")').last
        btn = card.locator('button:has-text("Simular")')
        if btn.count() > 0:
            btn.first.click()
            clicou = True
    except Exception:
        pass

    if not clicou:
        page.locator('button:has-text("Simular")').first.click()

    _pausa()

    time.sleep(1)
    for extra in page.context.pages:
        if extra is not page:
            try:
                extra.close()
            except Exception:
                pass

    if "consorcio" in page.url.lower():
        page.go_back()
        raise Exception("consórcio — pulando")


def fechar_modais(page):
    try:
        if page.locator('text=cancelar sua oferta').count() > 0:
            sim = page.locator('button:has-text("Sim")')
            if sim.count() > 0 and sim.first.is_visible():
                sim.first.click(timeout=2000)
                _pausa(0.4, 0.7)
                return
    except Exception:
        pass
    for texto in ["Continuar sem consultar", "Continuar", "Fechar", "Ok", "OK", "Entendi"]:
        try:
            btn = page.locator(f'button:has-text("{texto}")')
            if btn.count() > 0 and btn.first.is_visible():
                btn.first.click(timeout=2000)
                _pausa(0.4, 0.7)
                return
        except Exception:
            pass


def verificar_refinanciamento(page) -> str:
    page.wait_for_selector('text=Simulação de empréstimo consignado', timeout=TIMEOUT)
    _mover_mouse(page)
    _pausa()
    try:
        page.wait_for_selector('text=Simular Refinanciamento', timeout=2500)
        return "Sim"
    except PlaywrightTimeoutError:
        return "Não"


def _confirmar_cancelamento(page):
    try:
        if page.locator('text=cancelar sua oferta').count() > 0:
            sim = page.locator('button:has-text("Sim")')
            if sim.count() > 0 and sim.first.is_visible():
                sim.first.click(timeout=2000)
                time.sleep(0.5)
    except Exception:
        pass


def _no_formulario(page) -> bool:
    try:
        lbl_nome = page.locator('label').filter(has_text="Nome")
        return lbl_nome.count() > 0 and lbl_nome.first.is_visible()
    except Exception:
        return False


def _limpar_telefone_visivel(page):
    campo = page.get_by_label("DDD + Celular")
    try:
        if campo.is_visible() and campo.input_value(timeout=1000):
            campo.fill("", timeout=1000)
    except PlaywrightError:
        pass


def voltar_ao_formulario(page):
    _verificar_acesso_santander(page.context)
    if sessao_expirada(page):
        return
    _confirmar_cancelamento(page)
    if _no_formulario(page):
        _limpar_telefone_visivel(page)
        return
    for _ in range(4):
        try:
            page.go_back(wait_until="domcontentloaded", timeout=5000)
        except PlaywrightError:
            break
        _verificar_acesso_santander(page.context)
        if sessao_expirada(page):
            return
        time.sleep(0.8)
        _confirmar_cancelamento(page)
        if _no_formulario(page):
            _limpar_telefone_visivel(page)
            return
    _verificar_acesso_santander(page.context)
    if sessao_expirada(page):
        return
    if not _no_formulario(page):
        try:
            page.goto(URL_FORMULARIO, wait_until="domcontentloaded", timeout=15_000)
            time.sleep(1.5)
        except Exception:
            pass
        _verificar_acesso_santander(page.context)
        _limpar_telefone_visivel(page)


def _fechar_abas_extras(ctx, page_principal):
    """Fecha todas as abas que não sejam a página principal nem o login."""
    for p in list(ctx.pages):
        if p is page_principal:
            continue
        try:
            url = p.url.lower()
            # Mantém aba de login aberta (bot precisa dela pra auto-login)
            if any(k in url for k in ["openid", "/login", "corp/protocol", "keycloak", "/auth?"]):
                continue
            p.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# LOOP PRINCIPAL
# ---------------------------------------------------------------------------
def _ordem_clientes(df: pd.DataFrame, reprocessar_erros: bool) -> list:
    status = df["Tem_Emprestimo"].fillna("").str.strip()
    if reprocessar_erros:
        return df.index[status.isin(STATUS_REPROCESSAVEIS)].tolist()

    # Prioriza a leva de clientes nunca tentados antes dos erros anteriores.
    pendente = status.isin(("", "Erro"))
    feitos = df.index[~pendente]
    ultimo_feito = feitos.max() if len(feitos) else -1
    indices = df.index[pendente]
    return indices[indices > ultimo_feito].tolist() + indices[indices <= ultimo_feito].tolist()


def processar_clientes(page, df: pd.DataFrame, reprocessar_erros: bool = False) -> pd.DataFrame:
    preparar_telefones_resultado(df)
    telefone_autorizado = telefone_autorizado_santander()
    total = len(df)
    feitos = int((df["Tem_Emprestimo"].fillna("").str.strip() != "").sum())
    processados_no_burst = 0
    proximo_descanso = random.randint(BURST_MIN, BURST_MAX)

    for idx in _ordem_clientes(df, reprocessar_erros):
        linha = df.loc[idx]
        if _stop_event.is_set():
            logger.info("Bot parado pelo usuário.")
            print("\nBot parado.")
            break

        ja_feito = pd.notna(linha["Tem_Emprestimo"]) and bool(linha["Tem_Emprestimo"].strip())

        nome    = extrair_nome_linha(linha)
        cpf_raw = str(linha.get("CPF/CNPJ", "")).strip()

        # CPF pode ter 14 dígitos nesta planilha (CPF preenchido com zeros à esquerda)
        _cpf_digits = "".join(ch for ch in cpf_raw if ch.isdigit())
        if len(_cpf_digits) > 11:
            _stripped = _cpf_digits.lstrip("0")
            cpf = _stripped.zfill(11) if len(_stripped) <= 11 else _stripped
        else:
            cpf = _cpf_digits.zfill(11)

        if len(cpf) != 11:
            feitos += not ja_feito
            df.at[idx, "Tem_Emprestimo"] = "CPF Inválido"
            salvar_excel(df, ARQUIVO_SAIDA)
            print(f"[{idx+1}/{total}] CPF inválido, pulando.")
            continue

        telefones = telefones_para_simulacao(linha, telefone_autorizado)
        telefone_original = linha["telefone_original"]
        original_normalizado = normalizar_telefone(telefone_original, ddd_fallback=linha.get("DDD", ""))
        fone_fmt = formatar_telefone_visual(original_normalizado)
        if not fone_fmt and pd.notna(telefone_original):
            fone_fmt = str(telefone_original)
        print(f"[{idx+1}/{total}] {nome[:24]:<24} CPF: {cpf} Tel: {fone_fmt} ...", end=" ", flush=True)
        logger.info(f"[{idx+1}/{total}] {nome} CPF: {cpf} Tel: {fone_fmt}")

        if telefones:
            _verificar_acesso_santander(page.context)
            if sessao_expirada(page):
                nova = aguardar_relogin(page)
                if nova is None:
                    break
                page = nova
                processados_no_burst = 0
                proximo_descanso = random.randint(BURST_MIN, BURST_MAX)

            _keepalive(page)
            _fechar_abas_extras(page.context, page)
            time.sleep(random.uniform(4.0, 7.0))
        else:
            _limpar_telefone_visivel(page)
            logger.warning(f"  [{idx+1}] Sem celular válido ou padrão autorizado para a consulta.")

        status = "Erro" if telefones else PENDENCIA_TELEFONE
        for tentativa in range(2 if telefones else 0):
            _verificar_acesso_santander(page.context)
            try:
                preencher_formulario(page, nome, cpf, telefones)
                clicar_simular_consignado(page)
                fechar_modais(page)
                status = verificar_refinanciamento(page)
                _verificar_acesso_santander(page.context)
                print(status)
                logger.info(f"  → {status}")
                break

            except AcessoSantanderNegado:
                raise
            except TelefoneNaoAceito as e:
                logger.warning(f"  [{idx+1}] {e}")
                status = PENDENCIA_TELEFONE
                break
            except PlaywrightTimeoutError as e:
                _verificar_acesso_santander(page.context)
                msg = str(e).splitlines()[0][:60]
                logger.warning(f"  TIMEOUT t{tentativa+1} [{idx+1}]: {msg}")
                if tentativa == 0:
                    print("timeout, retry...", end=" ", flush=True)
                    if sessao_expirada(page):
                        nova = aguardar_relogin(page)
                        if nova is None:
                            return df
                        page = nova
                        processados_no_burst = 0
                    else:
                        time.sleep(2)
                else:
                    print("TIMEOUT")
                    status = "Erro"

            except Exception as e:
                _verificar_acesso_santander(page.context)
                msg = str(e)
                logger.warning(f"  ERRO t{tentativa+1} [{idx+1}]: {msg}")
                if "não disponível" in msg.lower() or "consórcio" in msg.lower():
                    print("Não disponível")
                    status = "Não"
                    break
                if tentativa == 0:
                    print("erro, retry...", end=" ", flush=True)
                    if sessao_expirada(page):
                        nova = aguardar_relogin(page)
                        if nova is None:
                            return df
                        page = nova
                        processados_no_burst = 0
                    else:
                        time.sleep(2)
                else:
                    print("ERRO")
                    status = "Erro"

        if status == PENDENCIA_TELEFONE:
            print(status)
        feitos += not ja_feito
        df.at[idx, "Tem_Emprestimo"] = status
        salvar_excel(df, ARQUIVO_SAIDA)
        if status != PENDENCIA_TELEFONE:
            df_sim = df[df["Tem_Emprestimo"] == "Sim"]
            if not df_sim.empty:
                salvar_excel(df_sim, "com_refinanciamento.xlsx")

        # Envia progresso para a GUI
        _status_queue.put({
            "type":   "progress",
            "idx":    idx + 1,
            "feitos": feitos,
            "total":  total,
            "nome":   nome,
            "cpf":    cpf,
            "fone":   fone_fmt,
            "status": status,
            "sim":    int((df["Tem_Emprestimo"] == "Sim").sum()),
            "nao":    int((df["Tem_Emprestimo"] == "Não").sum()),
            "erros":  int(df["Tem_Emprestimo"].isin(STATUS_ERRO).sum()),
        })

        if status == PENDENCIA_TELEFONE:
            continue
        voltar_ao_formulario(page)
        processados_no_burst += 1

        # Micro-pausa a cada N clientes (break rápido, não prejudica throughput)
        if processados_no_burst >= proximo_descanso:
            duracao = random.uniform(DESCANSO_MIN, DESCANSO_MAX)
            print(f"\n  [micro-pausa {duracao:.0f}s]\n")
            logger.info(f"Micro-pausa {duracao:.0f}s após {processados_no_burst} clientes")
            time.sleep(duracao)
            processados_no_burst = 0
            proximo_descanso = random.randint(BURST_MIN, BURST_MAX)

    return df


# ---------------------------------------------------------------------------
# INICIALIZAÇÃO (interface gráfica e terminal)
# ---------------------------------------------------------------------------
def _executar_no_portal(df, reprocessar_erros: bool = False):
    _status_queue.put({"type": "log", "msg": "Abrindo Brave..."})
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=PERFIL_DIR,
            executable_path=BRAVE_EXE,
            headless=False,
            locale="pt-BR",
            no_viewport=True,
        )
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            _abrir_portal(page)
            _status_queue.put({"type": "aguardando_login"})
            print(_ORIENTACAO_LOGIN, flush=True)

            page = _aguardar_formulario_autenticado(ctx)
            if page is None:
                return None

            _status_queue.put({"type": "rodando"})
            return processar_clientes(page, df, reprocessar_erros=reprocessar_erros)
        finally:
            ctx.close()


def main_gui(reprocessar_erros: bool = False):
    """Executa o bot em segundo plano e envia o progresso para a interface."""
    df = carregar_dados()

    # Envia contagens iniciais do arquivo já existente
    sim0   = int((df["Tem_Emprestimo"] == "Sim").sum())
    nao0   = int((df["Tem_Emprestimo"] == "Não").sum())
    erros0 = int(df["Tem_Emprestimo"].isin(STATUS_ERRO).sum())
    feitos0 = int((df["Tem_Emprestimo"].fillna("").str.strip() != "").sum())
    _status_queue.put({
        "type": "init_stats",
        "total":  len(df),
        "feitos": feitos0,
        "sim":    sim0,
        "nao":    nao0,
        "erros":  erros0,
    })

    if reprocessar_erros and not _ordem_clientes(df, reprocessar_erros):
        _status_queue.put({"type": "log", "msg": "Nenhum erro ou pendência de telefone para reprocessar."})
        return

    df = _executar_no_portal(df, reprocessar_erros=reprocessar_erros)
    if df is None:
        return

    salvar_excel(df, ARQUIVO_SAIDA)
    sim   = (df["Tem_Emprestimo"] == "Sim").sum()
    nao   = (df["Tem_Emprestimo"] == "Não").sum()
    erros = df["Tem_Emprestimo"].isin(STATUS_ERRO).sum()
    pendencias = (df["Tem_Emprestimo"] == PENDENCIA_TELEFONE).sum()
    _status_queue.put({"type": "log",
                       "msg": f"Concluído! Sim={sim} | Não={nao} | Erros={erros} | Pendências de telefone={pendencias}"})


# ---------------------------------------------------------------------------
# MAIN (terminal)
# ---------------------------------------------------------------------------
def main():
    df = carregar_dados()
    try:
        df = _executar_no_portal(df)
    except AcessoSantanderNegado as e:
        raise SystemExit(str(e)) from None
    if df is None:
        return

    salvar_excel(df, ARQUIVO_SAIDA)
    print(f"\nConcluído! Salvo em '{ARQUIVO_SAIDA}'.")

    df_sim = df[df["Tem_Emprestimo"] == "Sim"].copy()
    if not df_sim.empty:
        salvar_excel(df_sim, "com_refinanciamento.xlsx")
        print(f"Com refinanciamento: {len(df_sim)} clientes.")

    sim   = (df["Tem_Emprestimo"] == "Sim").sum()
    nao   = (df["Tem_Emprestimo"] == "Não").sum()
    erros = df["Tem_Emprestimo"].isin(STATUS_ERRO).sum()
    pendencias = (df["Tem_Emprestimo"] == PENDENCIA_TELEFONE).sum()
    print(f"\nResumo: Sim={sim} | Não={nao} | Erros={erros} | Pendências de telefone={pendencias}")


if __name__ == "__main__":
    main()
