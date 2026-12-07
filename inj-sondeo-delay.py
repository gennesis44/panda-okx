#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# inj-sondeo-delay.py — SONDEO de retraso de entrada · INJ · v1.0
#
#   PREGUNTA QUE RESPONDE:
#     El bot detecta el cruce EMA en la vela -1 o -2 pero entra al precio de
#     AHORA. ¿Cuanta ventaja se pierde por ese retraso? ¿Y mejora algo usar
#     SL/TP en multiplos de ATR en vez de porcentaje fijo?
#
#   METODO:
#     - Mismas reglas de senal que inj-main.py: EMA fast/slow en velas
#       cerradas + candado de separacion (SEP_LOCK).
#     - Para cada cruce se simula entrar con retraso d = 0, 1, 2 velas
#       (entrada = cierre de la vela cruce + d).
#     - SL/TP simulados vela a vela con high/low. Si SL y TP caen en la misma
#       vela se asume SL primero (conservador).
#     - Costes: comision taker por lado + slippage por lado (configurables).
#     - Una posicion a la vez + cooldown tras perdida (como el bot).
#     - Dos modos: 'pct' (lo que hace el bot hoy) y 'atr' (SL/TP por ATR).
#     - Division IS/OOS: el ultimo OOS_FRAC de la historia se reporta aparte.
#
#   SOLO LECTURA: usa endpoints publicos. No necesita API keys ni opera.
#   LEY CARBONO: por defecto resuelve USD (XPERP) > USDC > [USDT VETO].
#     Si el XPERP tiene poca historia, INJ_DATA_SYMBOL permite fijar otro
#     simbolo SOLO para leer velas (decreto explicito del Capitan).
#
#   LIMITACION HONESTA: un backtest no prueba que haya ventaja. Con pocos
#   trades (<30 por celda) los numeros son ruido; el script lo avisa.

import os
import sys
import json
import math
import time
import logging
from datetime import datetime, timezone

import ccxt
import pandas as pd

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
log = logging.getLogger(__name__)


def _f(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


# ==================== CONFIGURACION ====================
BASE_ASSET   = os.getenv('INJ_BASE_ASSET', 'INJ')
DATA_SYMBOL  = os.getenv('INJ_DATA_SYMBOL', '').strip()      # override solo lectura
TIMEFRAME    = os.getenv('INJ_TF', '1h')
DAYS         = int(_f(os.getenv('INJ_BT_DAYS', '180'), 180))
EMA_FAST     = int(_f(os.getenv('INJ_EMA_FAST', '4'), 4))
EMA_SLOW     = int(_f(os.getenv('INJ_EMA_SLOW', '21'), 21))
SEP_LOCK     = _f(os.getenv('INJ_SEP_LOCK', '0.0015'), 0.0015)   # 0.15% (tabla README INJ)
SL_LONG      = _f(os.getenv('INJ_SL_LONG', '0.020'), 0.020)
TP_LONG      = _f(os.getenv('INJ_TP_LONG', '0.040'), 0.040)
SL_SHORT     = _f(os.getenv('INJ_SL_SHORT', '0.030'), 0.030)
TP_SHORT     = _f(os.getenv('INJ_TP_SHORT', '0.040'), 0.040)
COOLDOWN_MIN = int(_f(os.getenv('INJ_COOLDOWN_MIN', '60'), 60))
NOTIONAL_USD = _f(os.getenv('OKX_INJ_MAX_NOTIONAL', '6.00'), 6.0)

DELAYS       = [int(x) for x in os.getenv('SONDEO_DELAYS', '0,1,2').split(',') if x.strip() != '']
MAX_HOLD     = int(_f(os.getenv('SONDEO_MAX_HOLD', '48'), 48))        # velas
FEE_SIDE     = _f(os.getenv('SONDEO_FEE_SIDE', '0.0005'), 0.0005)     # taker 0.05% por lado
SLIP_SIDE    = _f(os.getenv('SONDEO_SLIP_SIDE', '0.0002'), 0.0002)    # 0.02% por lado
ATR_N        = int(_f(os.getenv('SONDEO_ATR_N', '14'), 14))
ATR_SL_MULT  = _f(os.getenv('SONDEO_ATR_SL', '1.5'), 1.5)
ATR_TP_MULT  = _f(os.getenv('SONDEO_ATR_TP', '3.0'), 3.0)
OOS_FRAC     = _f(os.getenv('SONDEO_OOS_FRAC', '0.30'), 0.30)
MIN_TRADES   = 30
OUT_DIR      = os.getenv('SONDEO_OUT', 'sondeo_out')
WARMUP       = 40

TF_MS = {'5m': 300000, '15m': 900000, '30m': 1800000,
         '1h': 3600000, '2h': 7200000, '4h': 14400000, '6h': 21600000}

HOST = 'https://my.okx.com'

# Cliente PUBLICO: sin claves.
exchange = ccxt.okx({
    'enableRateLimit': True,
    'options': {'defaultType': 'swap'},
    'urls': {'api': {'rest': HOST}},
})


# ==================== INSTRUMENTO (USD > USDC > [USDT VETO]) ====================
def _settle_rank(m):
    """0=USD (preferido), 1=USDC (autorizado AXIOMA 4), 99=vetado."""
    settle = str(m.get('settle') or '').upper()
    inst_id = str((m.get('info') or {}).get('instId') or m.get('symbol') or '').upper()
    if 'USDT' in inst_id or settle == 'USDT':
        return 99
    if settle == 'USD':
        return 0
    if settle == 'USDC':
        return 1
    return 99


def resolve_data_symbol():
    exchange.load_markets()
    if DATA_SYMBOL:
        if DATA_SYMBOL not in exchange.markets:
            raise RuntimeError("INJ_DATA_SYMBOL '%s' no existe en OKX." % DATA_SYMBOL)
        m = exchange.markets[DATA_SYMBOL]
        if _settle_rank(m) == 99:
            log.warning("DATA_SYMBOL %s es USDT/vetado: se usa SOLO para LEER velas, "
                        "este script no opera.", DATA_SYMBOL)
        log.info("Simbolo de datos (override): %s", DATA_SYMBOL)
        return DATA_SYMBOL

    cands = []
    for m in exchange.markets.values():
        if m.get('base') != BASE_ASSET or not m.get('active'):
            continue
        rank = _settle_rank(m)
        if rank == 99:
            continue
        is_swap = 0 if m.get('swap') else 1
        expiry = int(m.get('expiry') or 0)
        cands.append((rank, is_swap, -expiry, m['symbol']))
    if not cands:
        raise RuntimeError("No hay %s/USD ni %s/USDC activo. USDT vetado. "
                           "Usa INJ_DATA_SYMBOL para fijar un simbolo de lectura." %
                           (BASE_ASSET, BASE_ASSET))
    cands.sort()
    sym = cands[0][3]
    log.info("Simbolo de datos resuelto: %s", sym)
    return sym


# ==================== DATOS ====================
OKX_BAR = {'5m': '5m', '15m': '15m', '30m': '30m', '1h': '1H',
           '2h': '2H', '4h': '4H', '6h': '6H'}


def fetch_history(symbol, timeframe, days):
    """Pagina HACIA ATRAS desde hoy con history-candles (after=ts => mas antiguas).
    Funciona aunque el contrato sea mas nuevo que la ventana pedida."""
    tf_ms = TF_MS[timeframe]
    now_ms = int(time.time() * 1000)
    since = now_ms - days * 86400000
    m = exchange.market(symbol)
    inst = m['id']
    info = m.get('info') or {}
    lt = _f(info.get('listTime'))
    if lt > 0:
        log.info("Contrato %s | listado: %s | expiry: %s", inst,
                 datetime.fromtimestamp(lt / 1000, tz=timezone.utc).strftime('%Y-%m-%d'),
                 info.get('expTime') or 'perpetuo')
    method = (getattr(exchange, 'publicGetMarketHistoryCandles', None)
              or getattr(exchange, 'public_get_market_history_candles'))
    rows = {}
    after = None
    for it in range(600):                      # tope de seguridad
        req = {'instId': inst, 'bar': OKX_BAR[timeframe], 'limit': '100'}
        if after is not None:
            req['after'] = str(after)
        resp = method(req)
        data = (resp or {}).get('data') or []
        if it == 0:
            log.info("Primer lote: %d velas (code=%s)", len(data), (resp or {}).get('code'))
        if not data:
            break
        for r in data:
            if len(r) > 8 and str(r[8]) != '1':    # vela aun en formacion
                continue
            ts = int(r[0])
            rows[ts] = [ts, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])]
        oldest = min(int(r[0]) for r in data)
        if oldest <= since or (after is not None and oldest >= after):
            break
        after = oldest
    df = pd.DataFrame(sorted(rows.values(), key=lambda r: r[0]),
                      columns=['timestamp', 'open', 'high', 'low', 'close', 'volume'])
    if df.empty:
        return df
    df = df[df['timestamp'] >= since]
    return df.reset_index(drop=True)


# ==================== INDICADORES Y SENALES ====================
def ema(s, length):
    return s.ewm(span=length, adjust=False).mean()


def atr_series(df, n):
    pc = df['close'].shift(1)
    tr = pd.concat([df['high'] - df['low'],
                    (df['high'] - pc).abs(),
                    (df['low'] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / n, adjust=False).mean()


def compute_signals(df):
    """+1 LONG, -1 SHORT, 0 nada. Misma regla que el bot (cruce + candado)."""
    e_f = ema(df['close'], EMA_FAST)
    e_s = ema(df['close'], EMA_SLOW)
    sep = (e_f - e_s).abs() / e_s
    up = (e_f.shift(1) <= e_s.shift(1)) & (e_f > e_s)
    down = (e_f.shift(1) >= e_s.shift(1)) & (e_f < e_s)
    ok = sep >= SEP_LOCK
    sig = pd.Series(0, index=df.index, dtype=int)
    sig[up & ok] = 1
    sig[down & ok] = -1
    sig.iloc[:WARMUP] = 0
    return sig.values


# ==================== SIMULACION ====================
def simulate(df, sig, atr, delay, mode):
    o = df['open'].values
    h = df['high'].values
    l = df['low'].values
    c = df['close'].values
    ts = df['timestamp'].values
    n = len(df)
    tf_ms = TF_MS[TIMEFRAME]
    cd_bars = int(math.ceil(COOLDOWN_MIN * 60000.0 / tf_ms))
    cost_fee = 2 * FEE_SIDE
    trades = []
    blocked_until = -1

    for i in range(WARMUP, n):
        side = int(sig[i])
        if side == 0 or i <= blocked_until:
            continue
        e = i + delay
        if e + 1 >= n:
            break
        entry = float(c[e])
        if entry <= 0:
            continue
        entry_eff = entry * (1 + SLIP_SIDE * side)

        if mode == 'pct':
            sl_d = SL_LONG if side == 1 else SL_SHORT
            tp_d = TP_LONG if side == 1 else TP_SHORT
        else:
            a = float(atr[e]) / entry
            if not (a > 0):
                continue
            sl_d = ATR_SL_MULT * a
            tp_d = ATR_TP_MULT * a

        if side == 1:
            sl_px, tp_px = entry * (1 - sl_d), entry * (1 + tp_d)
        else:
            sl_px, tp_px = entry * (1 + sl_d), entry * (1 - tp_d)

        exit_px, reason, exit_idx = None, None, None
        last_j = min(n, e + 1 + MAX_HOLD)
        for j in range(e + 1, last_j):
            hit_sl = (l[j] <= sl_px) if side == 1 else (h[j] >= sl_px)
            hit_tp = (h[j] >= tp_px) if side == 1 else (l[j] <= tp_px)
            if hit_sl:                       # conservador: SL gana si ambos
                exit_px, reason, exit_idx = sl_px, 'SL', j
                break
            if hit_tp:
                exit_px, reason, exit_idx = tp_px, 'TP', j
                break
        if exit_px is None:
            if e + 1 + MAX_HOLD > n:         # historia termina antes: sin resolver
                break
            exit_idx = e + MAX_HOLD
            exit_px, reason = float(c[exit_idx]), 'TIME'

        exit_eff = exit_px * (1 - SLIP_SIDE * side)
        gross = side * (exit_eff / entry_eff - 1.0)
        net = gross - cost_fee
        trades.append({
            'signal_idx': i, 'signal_ts': int(ts[i]), 'side': 'LONG' if side == 1 else 'SHORT',
            'delay': delay, 'mode': mode, 'entry': entry, 'exit': exit_px,
            'reason': reason, 'bars_held': exit_idx - e, 'net_pct': net * 100.0,
        })
        blocked_until = exit_idx + (cd_bars if net < 0 else 0)
    return trades


def stats(trades):
    if not trades:
        return {'n': 0}
    pnl = [t['net_pct'] for t in trades]
    wins = [p for p in pnl if p > 0]
    losses = [p for p in pnl if p <= 0]
    gp, gl = sum(wins), -sum(losses)
    cum, peak, mdd = 0.0, 0.0, 0.0
    for p in pnl:
        cum += p
        peak = max(peak, cum)
        mdd = max(mdd, peak - cum)
    return {
        'n': len(pnl),
        'wr': 100.0 * len(wins) / len(pnl),
        'avg': sum(pnl) / len(pnl),
        'total': sum(pnl),
        'pf': (gp / gl) if gl > 0 else float('inf'),
        'mdd': mdd,
        'sl': sum(1 for t in trades if t['reason'] == 'SL'),
        'tp': sum(1 for t in trades if t['reason'] == 'TP'),
        'tm': sum(1 for t in trades if t['reason'] == 'TIME'),
    }


def fmt_row(label, s):
    if s.get('n', 0) == 0:
        return "  %-12s  sin trades" % label
    flag = "  <- muestra<%d, ruido" % MIN_TRADES if s['n'] < MIN_TRADES else ""
    pf = "inf" if s['pf'] == float('inf') else "%.2f" % s['pf']
    return ("  %-12s  n=%-3d WR=%5.1f%%  exp/trade=%+6.3f%%  total=%+7.2f%%  PF=%-5s MDD=%5.2f%%  "
            "SL/TP/T=%d/%d/%d%s" % (label, s['n'], s['wr'], s['avg'], s['total'], pf, s['mdd'],
                                     s['sl'], s['tp'], s['tm'], flag))


def breakeven_wr(sl, tp):
    cost = 2 * FEE_SIDE + 2 * SLIP_SIDE
    return 100.0 * (sl + cost) / (sl + tp)


# ==================== MAIN ====================
def main():
    symbol = resolve_data_symbol()
    df = fetch_history(symbol, TIMEFRAME, DAYS)
    if len(df) < WARMUP + 50:
        log.error("Historia insuficiente (%d velas) para %s. Prueba INJ_DATA_SYMBOL o mas dias.",
                  len(df), symbol)
        return 1
    t0 = datetime.fromtimestamp(df['timestamp'].iloc[0] / 1000, tz=timezone.utc)
    t1 = datetime.fromtimestamp(df['timestamp'].iloc[-1] / 1000, tz=timezone.utc)
    log.info("Datos: %s | %s | %d velas | %s -> %s",
             symbol, TIMEFRAME, len(df), t0.strftime('%Y-%m-%d'), t1.strftime('%Y-%m-%d'))

    sig = compute_signals(df)
    atr = atr_series(df, ATR_N).values
    n_cross = int((sig != 0).sum())
    split_idx = int(len(df) * (1.0 - OOS_FRAC))
    log.info("Cruces validos (EMA %d/%d, candado %.2f%%): %d | split IS/OOS en vela %d",
             EMA_FAST, EMA_SLOW, SEP_LOCK * 100, n_cross, split_idx)
    log.info("Costes: fee %.3f%%/lado + slip %.3f%%/lado | max hold %d velas | nocional $%.2f",
             FEE_SIDE * 100, SLIP_SIDE * 100, MAX_HOLD, NOTIONAL_USD)
    log.info("WR de equilibrio (pct) LONG %.1f%% | SHORT %.1f%%",
             breakeven_wr(SL_LONG, TP_LONG), breakeven_wr(SL_SHORT, TP_SHORT))

    os.makedirs(OUT_DIR, exist_ok=True)
    all_trades, summary = [], {}
    for mode in ('pct', 'atr'):
        print("\n=== MODO %s %s ===" % (mode.upper(),
              "(SL/TP porcentual, como el bot)" if mode == 'pct'
              else "(SL %.1fxATR / TP %.1fxATR)" % (ATR_SL_MULT, ATR_TP_MULT)))
        for seg_name, lo, hi in (('TODO', 0, len(df)), ('IS', 0, split_idx), ('OOS', split_idx, len(df))):
            print(" [%s]" % seg_name)
            for d in DELAYS:
                tr = simulate(df, sig, atr, d, mode)
                seg = [t for t in tr if lo <= t['signal_idx'] < hi]
                s = stats(seg)
                summary["%s|%s|d%d" % (mode, seg_name, d)] = s
                print(fmt_row("retraso %d" % d, s))
                if seg_name == 'TODO':
                    all_trades.extend(tr)

    # Veredicto de degradacion por retraso (modo pct, TODO)
    base = summary.get("pct|TODO|d%d" % DELAYS[0], {})
    print("\n=== LECTURA ===")
    if base.get('n', 0) >= MIN_TRADES:
        for d in DELAYS[1:]:
            s = summary.get("pct|TODO|d%d" % d, {})
            if s.get('n', 0) >= MIN_TRADES:
                print("  Retraso %d vs %d: expectativa %+.3f%% -> %+.3f%% por trade (delta %+.3f%%)" %
                      (d, DELAYS[0], base['avg'], s['avg'], s['avg'] - base['avg']))
        print("  Si la expectativa neta es <= 0 incluso con retraso 0, el problema no es el retraso:")
        print("  es que el cruce EMA no tiene ventaja neta de costes en este periodo.")
    else:
        print("  Muestra insuficiente (<%d trades). No concluyas nada: amplia INJ_BT_DAYS "
              "o usa INJ_DATA_SYMBOL con mas historia." % MIN_TRADES)
    print("  Compara IS vs OOS: si IS es bueno y OOS malo, hay sobreajuste.")
    print("  Esto NO es asesoria financiera ni garantia de resultados futuros.")

    pd.DataFrame(all_trades).to_csv(os.path.join(OUT_DIR, 'inj_delay_trades.csv'), index=False)
    with open(os.path.join(OUT_DIR, 'inj_delay_summary.json'), 'w') as fh:
        json.dump({'symbol': symbol, 'tf': TIMEFRAME, 'candles': len(df),
                   'from': t0.isoformat(), 'to': t1.isoformat(), 'summary': summary},
                  fh, indent=2, default=str)
    log.info("Resultados escritos en %s/", OUT_DIR)
    return 0


if __name__ == "__main__":
    sys.exit(main())
