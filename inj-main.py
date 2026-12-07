#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ant-main.py — Ax-ANT · EL EXPERIMENTO · ley v3.5-ax4 (decreto Capitán)
#   - Instrumento: ANT (Aragon) — preferencia XPERP-USD; si no existe,
#     SWAP-USDC autorizado por AXIOMA 4. USDT VETADO ABSOLUTO.
#   - AXIOMA 4 (nuevo, decretado por el Capitán):
#       "USDC permitido para perpetuos cuando no exista XPERP-USD del activo.
#        Jerarquia de settle: USD (XPERP) > USDC (SWAP) > [USDT VETO]."
#   - Estrategia: EMA 4 / EMA 21 en velas 1H CERRADAS (patron INJ)
#   - Nocional estricto: ≤ 12 USD por orden (default flota; ajustable via env)
#   - SL/TP asimetricos (LONG 2/4, SHORT 3/4) con attachAlgoOrds adjuntos.
#   - SIGNAL_WINDOW (-1,-2) = 2 velas cerradas + privacidad colateral.
#   - FIX v3.5: cooldown v2.1 (bug del return False prematuro corregido,
#     doble fuente positions-history + fills-history, fail-closed).
#   - CANDADO v2 parametrizado via ANT_SEP_LOCK (default 0.17% alineado FARO).
#
#   PLANTILLA: clon de inj-main.py v3.4 con:
#     · _is_forbidden ampliado (USD + USDC permitidos, USDT veto)
#     · resolve_symbol con jerarquia explicita (XPERP-USD > SWAP-USDC)
#     · cooldown v2.1 (fix bug return prematuro)
#     · candado parametrico via env
#     · bautizo "EL EXPERIMENTO"
#
#   MEJORAS v3.6-anchor (alineación con LEVIATÁN v3.7 e INJ v3.8):
#     · FIX ANCHOR: resolve_symbol() ordena XPERP por expiry descendente +
#       aviso si expira en < 6 meses (patrón heredado del FANAL)
#     · FIX COSMÉTICO: format string en evaluate_signal clarificado
#
#   NOTA TECNICA: "2 velas + forming" no aplica (SL porcentual, no estructural).
#
#   CAMBIOS v3.6.1-insttype (la ESTRATEGIA no cambia):
#     1. instType TOMADO DEL MERCADO (XPERP = FUTURES, SWAP = SWAP) en
#        positions-history y fills-history. Antes iba fijo 'SWAP': con un
#        XPERP la consulta podia devolver lista vacia SIN error y el cooldown
#        nunca se activaba tras una perdida. (Verificado en INJ: con
#        instType=FUTURES fills-history devolvio los fills reales.)
#     2. LOGS DE DIAGNOSTICO: 'registros/fills leidos=N (instType=...)' en
#        ambas fuentes del cooldown.
#     3. fills-history limitado a FILLS_LOOKBACK_DAYS=60 (2 meses) via 'begin'.
#     NO CAMBIADO a proposito: BASE_ASSET por defecto, fail-open del cooldown
#     cuando ambas fuentes fallan, candle_already_traded, ventana, SL/TP,
#     EMAs, candado, jerarquia de settle (USD > USDC > USDT veto).

import os
import time
import logging
from datetime import datetime, timezone

import ccxt
import pandas as pd

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
log = logging.getLogger(__name__)

def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0

# ==================== CONFIGURACIÓN ====================
BASE_ASSET = os.getenv('ANT_BASE_ASSET', 'ANTHROPIC')   # base en OKX (no abreviar)
SL_LONG    = _f(os.getenv('ANT_SL_LONG',  '0.020'))   # 2.0%
TP_LONG    = _f(os.getenv('ANT_TP_LONG',  '0.040'))   # 4.0%
SL_SHORT   = _f(os.getenv('ANT_SL_SHORT', '0.030'))   # 3.0%
TP_SHORT   = _f(os.getenv('ANT_TP_SHORT', '0.040'))   # 4.0%
TIMEFRAME  = os.getenv('ANT_TF', '1h')
EMA_FAST   = int(os.getenv('ANT_EMA_FAST', '4'))
EMA_SLOW   = int(os.getenv('ANT_EMA_SLOW', '21'))
TD_MODE    = 'cross'
LEVERAGE   = int(os.getenv('ANT_LEVERAGE', '1'))
COOLDOWN_MIN = int(os.getenv('ANT_COOLDOWN_MIN', '60'))
TEST_MODE    = os.getenv('TEST_MODE') == '1'
SINGLE_CYCLE = os.getenv('SINGLE_CYCLE') == '1'
MAX_NOTIONAL_USD = _f(os.getenv('OKX_ANT_MAX_NOTIONAL', '12.00')) or 12.00  # default flota
ANT_DEBUG    = os.getenv('ANT_DEBUG', '0') == '1'   # 1 = muestra colateral
SEP_LOCK     = _f(os.getenv('ANT_SEP_LOCK', '0.0017'))   # candado v2 (0.17% alineado FARO)
SIGNAL_WINDOW = (-1, -2)   # 2 velas cerradas
FILLS_LOOKBACK_DAYS = 60   # rango de consulta de fills-history (2 meses; OKX permite max 3)
WARMUP = 40
TF_MS = {'5m': 300000, '15m': 900000, '30m': 1800000,
         '1h': 3600000, '2h': 7200000, '4h': 14400000, '6h': 21600000}

HOST = 'https://my.okx.com'

exchange = ccxt.okx({
    'apiKey':    os.getenv('OKX_API_KEY', ''),
    'secret':    os.getenv('OKX_SECRET_KEY', '') or os.getenv('OKX_API_SECRET', ''),
    'password':  os.getenv('OKX_PASSWORD', '') or os.getenv('OKX_API_PASSPHRASE', ''),
    'enableRateLimit': True,
    'options':   {'defaultType': 'swap'},
    'urls':      {'api': {'rest': HOST}},
})

# ==================== INSTRUMENTO (USD > USDC > [USDT VETO]) ====================
# AXIOMA 4: jerarquia de settle.
#   1. USD (XPERP futuro fechado) — preferido
#   2. USDC (SWAP perpetuo)      — autorizado si no hay USD
#   3. USDT                      — VETO ABSOLUTO (Ley Carbono + MiCA)
def _settle_rank(symbol):
    """Devuelve: 0=USD (preferido), 1=USDC (autorizado), 99=vetado."""
    settle = str(exchange.market(symbol).get('settle') or '').upper()
    info = exchange.market(symbol).get('info') or {}
    inst_id = str(info.get('instId') or symbol).upper()
    if 'USDT' in inst_id or settle == 'USDT':
        return 99
    if settle == 'USD':
        return 0
    if settle == 'USDC':
        return 1
    return 99   # cualquier otro settle: vetado por defecto

def _is_forbidden(symbol):
    return _settle_rank(symbol) == 99

def resolve_symbol():
    exchange.load_markets()
    # 1) Si ya hay posicion abierta en ANT, usar esa (no abandonar naves en agua)
    try:
        for p in exchange.fetch_positions():
            if abs(float(p.get('contracts') or 0)) > 0 and (p.get('symbol') or '').startswith(BASE_ASSET + '/'):
                if _is_forbidden(p['symbol']):
                    log.error("VETO: posicion abierta en instrumento vetado — prohibido.")
                    raise RuntimeError("Posicion abierta en instrumento vetado (USDT u otro).")
                rank = _settle_rank(p['symbol'])
                settle_tag = "USD (XPERP)" if rank == 0 else "USDC (AXIOMA 4)"
                log.info("Instrumento (posicion abierta, settle %s): %s" % (settle_tag, p['symbol']))
                return p['symbol']
    except RuntimeError:
        raise
    except Exception as e:
        log.warning("Posiciones no leidas al resolver simbolo: " + str(e))

    # 2) Busqueda: filtrar activos, vetar USDT, ordenar por jerarquia + expiry
    # Patrón anchor heredado del FANAL + LEVIATÁN v3.7: dentro de cada rank,
    # preferir el instrumento con expiry MAS LEJANO (XPERP longevo).
    candidatos = []
    for m in exchange.markets.values():
        if m.get('base') != BASE_ASSET:
            continue
        if not m.get('active'):
            continue
        rank = _settle_rank(m['symbol'])
        if rank == 99:
            continue
        # Dentro del mismo rank, preferir perp (swap) sobre futuro fechado
        # (mas liquidez, sin vencimiento). Para futuros, expiry mas lejano.
        is_swap = 0 if m.get('swap') else 1
        expiry = int(m.get('expiry') or 0)
        candidatos.append((rank, is_swap, -expiry, m['symbol'], m))

    if not candidatos:
        raise RuntimeError("No hay %s/USD ni %s/USDC activo. USDT vetado por Ley Carbono." %
                           (BASE_ASSET, BASE_ASSET))

    # Ordenar: rank 0 (USD) primero, luego 1 (USDC);
    # dentro: swap antes que future; dentro de futures: expiry mas lejano primero
    candidatos.sort(key=lambda x: (x[0], x[1], x[2]))
    chosen = candidatos[0]
    sym = chosen[3]
    rank = chosen[0]
    chosen_m = chosen[4]
    settle_tag = "USD (XPERP preferido)" if rank == 0 else "USDC (AXIOMA 4 — sin XPERP disponible)"
    log.info("Instrumento resuelto [%s]: %s" % (settle_tag, sym))

    # AVISO de expiracion cercana (herencia FANAL/LEVIATÁN): si el XPERP expira
    # en menos de 6 meses, avisar al Capitan para migrar a un XPERP mas longevo.
    expiry_ts = int(chosen_m.get('expiry') or 0)
    if expiry_ts > 0:
        try:
            exp_date = datetime.fromtimestamp(expiry_ts / 1000, tz=timezone.utc)
            days_left = (exp_date - datetime.now(tz=timezone.utc)).days
            log.info("  Expira: %s (%d dias restantes)" %
                     (exp_date.strftime('%Y-%m-%d'), days_left))
            if days_left < 180:
                log.warning("  ATENCION: XPERP expira en %d dias (< 6 meses) — "
                            "planear migracion a XPERP mas longevo.", days_left)
        except Exception:
            pass

    if rank == 1:
        log.warning("ATENCION: operando en USDC (AXIOMA 4). No existe XPERP-USD viable para %s.", BASE_ASSET)
    return sym

def _contract_meta(symbol, price=None):
    market = exchange.market(symbol)
    info = market.get('info') or {}
    ctval = float(market.get('contractSize') or info.get('ctVal') or 1)
    ccy = str(info.get('ctValCcy') or BASE_ASSET).upper()
    settle = str(info.get('settleCcy') or market.get('settle') or '?').upper()
    if price is None:
        price = exchange.fetch_ticker(symbol).get('last') or 0
    price = _f(price)
    # valor por contrato en moneda de cotizacion (USD o USDC)
    usd = ctval if ccy in ('USD', 'USDT', 'USDC') else ctval * price
    return ctval, ccy, settle, price, usd

def _inst_type(symbol):
    """instType del mercado (XPERP = FUTURES, perpetuo = SWAP). Fallback SWAP."""
    info = exchange.market(symbol).get('info') or {}
    return str(info.get('instType') or 'SWAP').upper()

# ==================== INDICADORES ====================
def ema(s, length):
    return s.ewm(span=length, adjust=False).mean()

def fetch_data(symbol, timeframe, limit=100):
    ohlcv = exchange.fetch_ohlcv(symbol, timeframe, limit=limit)
    return pd.DataFrame(ohlcv, columns=['timestamp', 'open', 'high', 'low', 'close', 'volume'])

# ==================== POSICIÓN ====================
def get_open_position(symbol):
    try:
        for pos in exchange.fetch_positions([symbol]):
            if pos.get('symbol') == symbol and abs(float(pos.get('contracts') or 0)) > 0:
                return pos
        inst = exchange.market(symbol)['id']
        for ord_type in ('oco', 'conditional'):
            resp = exchange.private_get_trade_orders_algo_pending(
                {'instId': inst, 'ordType': ord_type})
            if (resp or {}).get('data'):
                log.info("Sin posicion visible pero hay SL/TP vivos: asumo posicion.")
                return {'symbol': symbol, 'contracts': 1, 'side': 'desconocido'}
        return None
    except Exception as e:
        log.error("Posiciones ilegibles (" + str(e) + ") — BLOQUEO fail-closed.")
        return {'symbol': symbol, 'contracts': 1, 'side': 'ilegible'}

# ==================== ENTRADA Y CÁLCULO DE CONTRATOS ====================
def _post_trade_order(req):
    method = getattr(exchange, 'privatePostTradeOrder', None) or exchange.private_post_trade_order
    return method(req)

def _cl_order_id(candle_ts):
    return "ANT" + str(int(candle_ts))

def candle_already_traded(symbol, candle_ts):
    cl = _cl_order_id(candle_ts)
    try:
        inst = exchange.market(symbol)['id']
        resp = exchange.private_get_trade_orders({'instId': inst, 'clOrdId': cl})
        data = resp.get('data') or []
        if data and str(data[0].get('sCode', '0')) == '0':
            log.info("Vela ya operada (clOrdId " + cl + "). Duplicado bloqueado.")
            return True
        return False
    except Exception:
        return False

def calculate_amount(symbol, ref_price):
    ctval, ccy, _settle, _p, usd = _contract_meta(symbol, ref_price)
    if usd <= 0:
        return 1
    amount = int(MAX_NOTIONAL_USD // usd)
    if amount < 1:
        raise RuntimeError("AXIOMA 3: 1 contrato cuesta ~$%.2f > nocional max $%.2f — STOP." %
                           (usd, MAX_NOTIONAL_USD))
    return amount

def execute_order(side, symbol, ref_price, candle_ts):
    amount = calculate_amount(symbol, ref_price)
    ctval, ccy, settle, _p, usd = _contract_meta(symbol, ref_price)
    nocional = amount * usd
    log.info("Nocional: %d contrato x %s %s (settle %s) (~$%.2f)" %
             (amount, ctval, ccy, settle, nocional))

    if nocional > MAX_NOTIONAL_USD:
        raise RuntimeError("GUARDIA: nocional $%.2f > maximo $%.2f — STOP." %
                           (nocional, MAX_NOTIONAL_USD))

    if side == 'LONG':
        oside = 'buy'
        sl_raw = ref_price * (1 - SL_LONG)
        tp_raw = ref_price * (1 + TP_LONG)
    else:
        oside = 'sell'
        sl_raw = ref_price * (1 + SL_SHORT)
        tp_raw = ref_price * (1 - TP_SHORT)

    sl = exchange.price_to_precision(symbol, sl_raw)
    tp = exchange.price_to_precision(symbol, tp_raw)
    sz = exchange.amount_to_precision(symbol, amount)

    req = {
        'instId': exchange.market(symbol)['id'],
        'tdMode': TD_MODE,
        'side': oside,
        'ordType': 'optimal_limit_ioc',
        'sz': sz,
        'clOrdId': _cl_order_id(candle_ts),
        'attachAlgoOrds': [{
            'tpTriggerPx': tp, 'tpOrdPx': '-1',
            'slTriggerPx': sl, 'slOrdPx': '-1',
        }],
    }
    try:
        resp = _post_trade_order(req)
    except ccxt.ExchangeError as e:
        if '51016' in str(e):
            log.info("OKX: clOrdId duplicado (51016) — idempotencia OK.")
            return True
        raise

    data = resp.get('data') or []
    d0 = data[0] if isinstance(data, list) and data else {}
    s_code = str(d0.get('sCode', resp.get('code', '1')))
    if s_code == '51016':
        log.info("OKX: clOrdId duplicado (51016) — idempotencia OK.")
        return True
    if s_code != '0':
        raise ccxt.ExchangeError("OKX rechazo la entrada: " + str(d0.get('sMsg') or resp.get('msg')))
    log.info("ANT " + side + " ejecutada con SL/TP adjuntos. ordId: " + str(d0.get('ordId')) +
             " | SL: " + str(sl) + " | TP: " + str(tp))
    return True

# ==================== COOLDOWN v2.1 (FIX BUG return prematuro) ====================
# Doble fuente heredada de DOGE/HBAR v2.1 + fix del bug detectado en INJ:
#   bug INJ: return False dentro del loop al primer fill reduce-only
#            que NO cumple cooldown -> silenciaba losses anteriores.
# fix v2.1: iterar TODOS los fills, devolver True si cualquiera cumple.
# v3.6.1: instType tomado del mercado (XPERP = FUTURES) + logs de diagnostico.
def _cooldown_from_positions_history(symbol):
    """Fuente 1 (preferida): positions-history — realizedPnl < 0 reciente."""
    try:
        inst = exchange.market(symbol)['id']
        inst_type = _inst_type(symbol)
        resp = exchange.privateGetAccountPositionsHistory(
            {'instType': inst_type, 'instId': inst, 'limit': '10'})
        recs = resp.get('data') or []
        log.info("Cooldown[positions-history]: registros leidos=%d (instType=%s)" %
                 (len(recs), inst_type))
        for rec in recs:
            pnl = _f(rec.get('realizedPnl'))
            ts_ms = int(_f(rec.get('uTime')) or _f(rec.get('closedTime')) or _f(rec.get('cTime')))
            if pnl < 0 and ts_ms > 0:
                age_min = (time.time() * 1000 - ts_ms) / 60000.0
                if age_min < COOLDOWN_MIN:
                    return True
        return False
    except Exception as e:
        log.warning("positions-history ilegible para cooldown: %s — fallback fills-history", str(e)[:80])
        return None

def _cooldown_from_fills_history(symbol):
    """Fuente 2 (fallback): fills-history — fillPnl < 0 reciente."""
    try:
        market_id = exchange.market(symbol)['id']
        inst_type = _inst_type(symbol)
        hist = exchange.privateGetTradeFillsHistory({
            'instType': inst_type, 'instId': market_id,
            'begin': str(int(time.time() * 1000) - FILLS_LOOKBACK_DAYS * 86400000),
            'limit': '20',
        })
        fills = hist.get('data') or []
        log.info("Cooldown[fills-history]: fills leidos=%d (instType=%s)" % (len(fills), inst_type))
        for fill in fills:
            if str(fill.get('reduceOnly', '0')) == 'true' or fill.get('subType') in ('3', '4', '5', '6'):
                ts_ms = int(fill.get('ts') or 0)
                pnl = _f(fill.get('fillPnl'))
                if ts_ms > 0 and pnl < 0:
                    age_min = (time.time() * 1000 - ts_ms) / 60000.0
                    if age_min < COOLDOWN_MIN:
                        return True
        return False
    except Exception as e:
        log.warning("fills-history ilegible para cooldown: %s", str(e)[:80])
        return False

def cooldown_active(symbol):
    """Doble fuente fail-closed. Si positions-history falla, prueba fills.
    Si ambas fallan, devuelve False (NO bloquea: la nave puede operar)."""
    r = _cooldown_from_positions_history(symbol)
    if r is not None:
        return r
    return _cooldown_from_fills_history(symbol)

# ==================== SEÑAL: EMA FAST/SLOW + CANDADO ====================
def evaluate_signal(symbol):
    try:
        df = fetch_data(symbol, TIMEFRAME, limit=100)
        if len(df) < WARMUP + 10:
            log.error("%s insuficiente. Sin senal." % TIMEFRAME)
            return None, None, None

        now_ms = int(time.time() * 1000)
        tf_ms = TF_MS[TIMEFRAME]
        if int(df['timestamp'].iloc[-1]) + tf_ms > now_ms:
            df = df.iloc[:-1].reset_index(drop=True)
            if len(df) < WARMUP + 10:
                return None, None, None

        e_fast = ema(df['close'], EMA_FAST)
        e_slow = ema(df['close'], EMA_SLOW)
        price = exchange.fetch_ticker(symbol).get('last') or df['close'].iloc[-1]

        log.info("Precio: " + str(price) + " | %s EMA%d/%d: " % (TIMEFRAME, EMA_FAST, EMA_SLOW) +
                 format(e_fast.iloc[-2], '.5f') + "/" + format(e_slow.iloc[-2], '.5f') +
                 " | EMA%d " % EMA_FAST +
                 (">" if e_fast.iloc[-2] > e_slow.iloc[-2] else "<") +
                 " EMA%d (estado)" % EMA_SLOW)

        for i_curr in SIGNAL_WINDOW:
            i_prev = i_curr - 1
            idx = len(df) + i_curr
            if abs(i_prev) > len(df) - 1 or idx < WARMUP:
                continue
            candle_ts = int(df['timestamp'].iloc[i_curr])

            sep = abs(e_fast.iloc[idx] - e_slow.iloc[idx]) / e_slow.iloc[idx] if e_slow.iloc[idx] else 0.0
            if sep < SEP_LOCK:
                log.info("Candado v2: sep %.4f%% < %.4f%% — cruce ignorado." %
                         (sep * 100, SEP_LOCK * 100))
                continue

            up = (e_fast.iloc[i_prev] <= e_slow.iloc[i_prev] and e_fast.iloc[idx] > e_slow.iloc[idx])
            down = (e_fast.iloc[i_prev] >= e_slow.iloc[i_prev] and e_fast.iloc[idx] < e_slow.iloc[idx])

            if up:
                log.info("Cruce ALCISTA EMA %d/%d detectado (sep %.2f%%). Senal LONG." %
                         (EMA_FAST, EMA_SLOW, sep * 100))
                return 'LONG', price, candle_ts

            if down:
                log.info("Cruce BAJISTA EMA %d/%d detectado (sep %.2f%%). Senal SHORT." %
                         (EMA_FAST, EMA_SLOW, sep * 100))
                return 'SHORT', price, candle_ts

        log.info("Sin cruce EMA %d/%d legal en la ventana. Vigilando." % (EMA_FAST, EMA_SLOW))
    except Exception as e:
        log.error("Error en evaluacion: " + str(e))
    return None, None, None

# ==================== ARRANQUE ====================
def verify_setup():
    raw = exchange.privateGetAccountBalance()
    details = ((raw or {}).get('data') or [{}])[0].get('details') or []
    total = sum(_f(d.get('eqUsd')) for d in details)
    if ANT_DEBUG:
        log.info("Autenticacion OK | host=" + HOST + " | Colateral real (USD): ~" + format(total, '.2f'))
    else:
        log.info("Autenticacion OK | host=" + HOST + " | Colateral: OK (ANT_DEBUG=1 para verlo)")

# ==================== CICLO ====================
def run_cycle():
    symbol = resolve_symbol()
    try:
        exchange.set_position_mode(False, symbol)
    except Exception:
        pass
    try:
        exchange.set_leverage(LEVERAGE, symbol, params={'mgnMode': TD_MODE})
    except Exception as e:
        log.error("No se pudo fijar apalancamiento: " + str(e))
        return

    pos = get_open_position(symbol)
    if pos:
        log.info("Posicion abierta. Esperando SL/TP.")
        return

    if cooldown_active(symbol):
        log.info("Cooldown activo (perro Ax).")
        return

    signal, price, candle_ts = evaluate_signal(symbol)
    if not signal:
        return

    if candle_already_traded(symbol, candle_ts):
        return

    amount = calculate_amount(symbol, price)
    log.info("Ejecutando senal " + signal + " para ANT (" + str(amount) + " ct)...")
    try:
        execute_order(signal, symbol, price, candle_ts)
    except Exception as e:
        log.error("Entrada rechazada: " + str(e))

def run_once():
    log.info("Modo ciclo unico | ANT EL EXPERIMENTO EMA%d/%d %s v3.6.1-insttype | "
             "FAIL-CLOSED (USD>USDC>[USDT VETO]) | AMOUNT dinamico | MAX $%.2f" %
             (EMA_FAST, EMA_SLOW, TIMEFRAME, MAX_NOTIONAL_USD))
    verify_setup()
    if TEST_MODE:
        log.info("TEST_MODE activo — solo catalogo.")
        return
    run_cycle()

def main_loop():
    log.info("Bot ANT EL EXPERIMENTO | %s EMA%d/%d v3.6.1-insttype | LONG SL%.1f/TP%.1f SHORT SL%.1f/TP%.1f | "
             "AMOUNT dinamico | ventana -1/-2 | cooldown %dm | %s" %
             (TIMEFRAME, EMA_FAST, EMA_SLOW,
              SL_LONG * 100, TP_LONG * 100, SL_SHORT * 100, TP_SHORT * 100,
              COOLDOWN_MIN, HOST))
    verify_setup()
    while True:
        try:
            run_cycle()
        except Exception as e:
            log.error("Error en ciclo principal: " + str(e))
            time.sleep(60)
        time.sleep(1200)

if __name__ == "__main__":
    if SINGLE_CYCLE:
        run_once()
    else:
        main_loop()
