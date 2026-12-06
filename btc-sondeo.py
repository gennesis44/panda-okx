#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# =====================================================================
# btc-sondeo.py — SONDEO BATIMÉTRICO · LEVIATÁN · LA FLOTA CARBONO
# 100% AUTONOMO: solo stdlib + ccxt. Sin credenciales (mercado público).
# 100% SOLO LECTURA: jamás escribe en OKX. Solo alumbra el campo.
#
# OBJETIVO: responder 4 preguntas antes de armar LEVIATÁN:
#   1. ¿Qué instrumento BTC existe en my.okx.com que cumpla Ley Carbono?
#      (USD preferido > USDC AXIOMA 4 > [USDT VETO])
#   2. ¿Cabe 1 contrato en $60 USDC? (AXIOMA 3)
#   3. ¿Qué TF/EMA/candado da mejor expectancia histórica?
#   4. ¿Cuál es el bautizo y los parámetros recomendados?
#
# SIMULACIÓN: para cada combinación TF×EMA×LOCK, cuenta cruces legales
# (sep >= lock), simula trades con SL/TP porcentuales, calcula WR y
# expectancia. No double-counting: si un trade está abierto, los cruces
# siguientes se ignoran hasta que SL o TP cierran.
#
# VARIABLES DE ENTORNO (todas opcionales):
#   SONDEO_MAX_NOTIONAL=60     presupuesto AXIOMA 3
#   SONDEO_TFS=1h,4h,1d        marcos temporales a sondear
#   SONDEO_N_CANDLES=500       velas a descargar por TF
#   SONDEO_SL_LONG=0.02        SL LONG para simulación (2%)
#   SONDEO_TP_LONG=0.04        TP LONG (4%)
#   SONDEO_SL_SHORT=0.03       SL SHORT (3%)
#   SONDEO_TP_SHORT=0.04       TP SHORT (4%)
# =====================================================================

import os
import sys
import logging
from datetime import datetime, timezone

try:
    import ccxt
except ImportError:
    ccxt = None

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s - %(levelname)s - %(message)s")
log = logging.getLogger("sondeo")

HOST = 'https://my.okx.com'

MAX_NOTIONAL = float(os.getenv('SONDEO_MAX_NOTIONAL', '60'))
TFS = [t.strip() for t in os.getenv('SONDEO_TFS', '1h,4h,1d').split(',') if t.strip()]
N_CANDLES = int(os.getenv('SONDEO_N_CANDLES', '500'))
SL_LONG   = float(os.getenv('SONDEO_SL_LONG',   '0.02'))
TP_LONG   = float(os.getenv('SONDEO_TP_LONG',   '0.04'))
SL_SHORT  = float(os.getenv('SONDEO_SL_SHORT',  '0.03'))
TP_SHORT  = float(os.getenv('SONDEO_TP_SHORT',  '0.04'))

TF_MS = {'5m': 300000, '15m': 900000, '30m': 1800000,
         '1h': 3600000, '2h': 7200000, '4h': 14400000,
         '6h': 21600000, '1d': 86400000}

# Combinaciones a probar (las 4 que discutimos)
EMA_COMBOS = [(3, 21), (4, 21), (3, 14), (14, 21)]
LOCKS = [0.0010, 0.0015, 0.0017, 0.0020]   # 0.10%, 0.15%, 0.17%, 0.20%


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def ema_calc(vals, span):
    k = 2.0 / (span + 1)
    out, e = [], None
    for v in vals:
        e = v if e is None else v * k + e * (1.0 - k)
        out.append(e)
    return out


def settle_rank(m):
    """Jerarquia: 0=USD (preferido), 1=USDC (AXIOMA 4), 99=vetado."""
    settle = str(m.get('settle') or '').upper()
    info = m.get('info') or {}
    inst_id = str(info.get('instId') or m.get('id') or '').upper()
    if 'USDT' in inst_id or settle == 'USDT':
        return 99
    if settle == 'USD':
        return 0
    if settle == 'USDC':
        return 1
    return 99


def simulate(closes, highs, lows, crosses, sl_long, tp_long, sl_short, tp_short):
    """Simula trades para una lista de cruces. Sin double-counting:
    si un trade está abierto, ignora cruces hasta que SL o TP cierra."""
    wins, losses, unresolved = 0, 0, 0
    n = len(closes)
    i = 0
    while i < n:
        # buscar próximo cruce a partir de i
        if not crosses:
            break
        # crosses es lista ordenada por índice
        next_cross = None
        for c in crosses:
            if c['idx'] >= i:
                next_cross = c
                break
        if next_cross is None:
            break

        idx = next_cross['idx']
        side = next_cross['side']
        entry = closes[idx]

        if side == 'LONG':
            sl = entry * (1 - sl_long)
            tp = entry * (1 + tp_long)
        else:
            sl = entry * (1 + sl_short)
            tp = entry * (1 - tp_short)

        resolved = False
        for j in range(idx + 1, min(idx + 100, n)):
            hi = highs[j]
            lo = lows[j]
            if side == 'LONG':
                if lo <= sl:
                    losses += 1; resolved = True; break
                if hi >= tp:
                    wins += 1; resolved = True; break
            else:
                if hi >= sl:
                    losses += 1; resolved = True; break
                if lo <= tp:
                    wins += 1; resolved = True; break

        if not resolved:
            unresolved += 1

        # avanzar al siguiente candle después del trade
        i = idx + 1
    return wins, losses, unresolved


def main():
    if ccxt is None:
        log.error("[ERROR] Falta ccxt: pip install ccxt")
        return 1

    log.info("=" * 72)
    log.info("SONDEO BATIMÉTRICO · LEVIATÁN · my.okx.com | presupuesto $%.2f", MAX_NOTIONAL)
    log.info("TFs: %s | EMAs: %s | candados: %s", TFS, EMA_COMBOS, [l * 100 for l in LOCKS])
    log.info("Simulacion: SL_LONG=%.1f%% TP_LONG=%.1f%% SL_SHORT=%.1f%% TP_SHORT=%.1f%%",
             SL_LONG * 100, TP_LONG * 100, SL_SHORT * 100, TP_SHORT * 100)
    log.info("=" * 72)

    ex = ccxt.okx({
        'enableRateLimit': True,
        'urls': {'api': {'rest': HOST}},
    })
    ex.load_markets()
    log.info("Mercados cargados: %d", len(ex.markets))

    # ==================== FASE 1 — INVENTARIO BTC ====================
    log.info("")
    log.info("FASE 1 — Inventario BTC (Ley Carbono: USD > USDC > [USDT VETO])")
    log.info("-" * 72)

    cands = []
    for m in ex.markets.values():
        if m.get('base') != 'BTC':
            continue
        if not m.get('active'):
            continue
        rank = settle_rank(m)
        if rank == 99:
            continue
        cands.append((rank, m))

    if not cands:
        log.error("NINGUN instrumento BTC no-USDT en my.okx.com — abortar")
        return 1

    # Ordenar: rank 0 (USD) primero, luego 1 (USDC); dentro de cada rank, perp antes que futuro
    cands.sort(key=lambda x: (x[0], 0 if x[1].get('swap') else 1))

    log.info("Candidatos no-USDT: %d", len(cands))

    viable = []
    for rank, m in cands:
        info = m.get('info') or {}
        ctval = float(m.get('contractSize') or info.get('ctVal') or 1)
        ccy = str(info.get('ctValCcy') or 'BTC').upper()
        settle = str(info.get('settleCcy') or m.get('settle') or '?').upper()
        tipo = 'perp' if m.get('swap') else ('futuro' if m.get('future') else '?')
        expiry = m.get('expiry')
        try:
            ticker = ex.fetch_ticker(m['symbol'])
            price = _f(ticker.get('last'))
        except Exception:
            price = 0
        if ccy in ('USD', 'USDC'):
            cost_per_ct = ctval
        else:
            cost_per_ct = ctval * price
        n_fit = int(MAX_NOTIONAL // cost_per_ct) if cost_per_ct > 0 else 0
        viable_flag = n_fit >= 1
        settle_tag = "USD" if rank == 0 else "USDC (AXIOMA 4)"
        exp_str = ''
        if expiry:
            try:
                exp_str = ' | expira ' + datetime.fromtimestamp(
                    int(expiry) / 1000, tz=timezone.utc).strftime('%Y-%m-%d')
            except Exception:
                exp_str = ''
        log.info("  [%s] %s | tipo=%s | settle=%s | ctVal=%g %s | px=%s | cost/ct=$%.4f | caben=%d %s%s",
                 settle_tag, m['id'], tipo, settle, ctval, ccy,
                 ('%.2f' % price) if price else '?',
                 cost_per_ct, n_fit,
                 'OK' if viable_flag else 'CUARENTENA',
                 exp_str)
        if viable_flag:
            viable.append((rank, m, cost_per_ct, price))

    if not viable:
        log.error("")
        log.error("NINGUN contrato BTC cabe en $%.2f — abortar (AXIOMA 3)", MAX_NOTIONAL)
        log.error("Revisar presupuesto o esperar a que baje el precio de BTC.")
        return 1

    chosen = viable[0]
    chosen_m = chosen[1]
    chosen_cost = chosen[2]
    chosen_price = chosen[3]
    log.info("")
    log.info("INSTRUMENTO ELEGIDO: %s", chosen_m['id'])
    log.info("  cost/contrato: $%.4f  |  caben %d en $%.2f",
             chosen_cost, int(MAX_NOTIONAL // chosen_cost), MAX_NOTIONAL)
    log.info("  clOrdId prefix sugerido: BTC")

    # ==================== FASE 2 — ANÁLISIS DE CRUCES ====================
    log.info("")
    log.info("FASE 2 — Analisis de cruces EMA | %d velas por TF | %d combinaciones",
             N_CANDLES, len(TFS) * len(EMA_COMBOS) * len(LOCKS))
    log.info("-" * 72)

    sym = chosen_m['symbol']
    results = []

    for tf in TFS:
        if tf not in TF_MS:
            log.warning("  TF %s no soportado, saltando", tf)
            continue
        try:
            raw = ex.fetch_ohlcv(sym, tf, limit=N_CANDLES)
        except Exception as e:
            log.warning("  %s: error descargando velas: %s", tf, str(e)[:80])
            continue
        if len(raw) < 50:
            log.warning("  %s: solo %d velas, saltando", tf, len(raw))
            continue

        # Filtrar velas cerradas
        now_ms = ex.milliseconds()
        tf_ms = TF_MS[tf]
        closed = [c for c in raw if c[0] + tf_ms <= now_ms]
        if len(closed) < 50:
            closed = raw  # usar todas si no hay suficientes cerradas

        closes = [float(c[4]) for c in closed]
        highs  = [float(c[2]) for c in closed]
        lows   = [float(c[3]) for c in closed]
        n = len(closes)

        first_ts = datetime.fromtimestamp(closed[0][0] / 1000, tz=timezone.utc).strftime('%Y-%m-%d')
        last_ts  = datetime.fromtimestamp(closed[-1][0] / 1000, tz=timezone.utc).strftime('%Y-%m-%d')
        log.info("  %s | %d velas cerradas | %s -> %s | px actual %.2f",
                 tf, n, first_ts, last_ts, closes[-1])

        for ema_f, ema_s in EMA_COMBOS:
            ef = ema_calc(closes, ema_f)
            es = ema_calc(closes, ema_s)

            # Detectar todos los cruces
            all_crosses = []
            for i in range(1, n):
                prev_diff = ef[i - 1] - es[i - 1]
                curr_diff = ef[i] - es[i]
                if prev_diff <= 0 and curr_diff > 0:
                    sep = abs(curr_diff) / es[i] if es[i] else 0
                    all_crosses.append({'idx': i, 'side': 'LONG', 'sep': sep})
                elif prev_diff >= 0 and curr_diff < 0:
                    sep = abs(curr_diff) / es[i] if es[i] else 0
                    all_crosses.append({'idx': i, 'side': 'SHORT', 'sep': sep})

            for lock in LOCKS:
                legal = [c for c in all_crosses if c['sep'] >= lock]
                wins, losses, unresolved = simulate(
                    closes, highs, lows, legal,
                    SL_LONG, TP_LONG, SL_SHORT, TP_SHORT)
                total = wins + losses
                wr = (100.0 * wins / total) if total > 0 else 0
                # expectancia promedio (asumiendo misma prob en LONG y SHORT)
                # = WR * (avg TP) - (1-WR) * (avg SL) ≈ wr*4 - (1-wr)*2.5
                avg_tp = (TP_LONG + TP_SHORT) / 2.0
                avg_sl = (SL_LONG + SL_SHORT) / 2.0
                exp_pct = (wr / 100.0) * avg_tp - (1 - wr / 100.0) * avg_sl
                results.append({
                    'tf': tf, 'ema_f': ema_f, 'ema_s': ema_s, 'lock': lock,
                    'total_crosses': len(all_crosses),
                    'legal_crosses': len(legal),
                    'wins': wins, 'losses': losses,
                    'unresolved': unresolved,
                    'wr': wr, 'exp_pct': exp_pct,
                })

    # ==================== FASE 3 — REPORTE ====================
    log.info("")
    log.info("FASE 3 — Reporte de combinaciones (ordenado por expectancia)")
    log.info("-" * 72)
    log.info("%-4s | %-6s | %-6s | %-6s | %-5s | %-3s | %-3s | %-5s | %-7s",
             "TF", "EMA", "Lock%", "cruces", "legal", "W", "L", "WR%", "exp%")
    log.info("-" * 72)

    for r in sorted(results, key=lambda x: -x['exp_pct']):
        log.info("%-4s | %d/%-4d | %.2f%%  | %-6d | %-5d | %-3d | %-3d | %-5.1f | %+.3f",
                 r['tf'], r['ema_f'], r['ema_s'], r['lock'] * 100,
                 r['total_crosses'], r['legal_crosses'],
                 r['wins'], r['losses'], r['wr'], r['exp_pct'])

    # ==================== FASE 4 — TOP 3 ====================
    log.info("")
    log.info("FASE 4 — TOP 3 RECOMENDACIONES (por expectancia, n>=5)")
    log.info("-" * 72)
    candidates = [r for r in results if r['legal_crosses'] >= 5]
    if not candidates:
        log.warning("Pocas señales legales (n<5 en todas). Mostrando top 3 absoluto:")
        candidates = results
    top3 = sorted(candidates, key=lambda x: -x['exp_pct'])[:3]
    for i, r in enumerate(top3, 1):
        log.info("  %d. TF=%s EMA=%d/%d candado=%.2f%%  ->  WR=%.1f%% exp=%+.3f%%/trade (n=%d, %dW/%dL)",
                 i, r['tf'], r['ema_f'], r['ema_s'], r['lock'] * 100,
                 r['wr'], r['exp_pct'], r['legal_crosses'], r['wins'], r['losses'])

    # ==================== RECOMENDACIÓN FINAL ====================
    log.info("")
    log.info("=" * 72)
    if top3:
        best = top3[0]
        log.info("RECOMENDACION PARA LEVIATAN (Carbon decide):")
        log.info("  Instrumento:    %s", chosen_m['id'])
        log.info("  BASE_ASSET:     BTC")
        log.info("  TF:             %s", best['tf'])
        log.info("  EMA_FAST:       %d", best['ema_f'])
        log.info("  EMA_SLOW:       %d", best['ema_s'])
        log.info("  SEP_LOCK:       %.4f (%.2f%%)", best['lock'], best['lock'] * 100)
        log.info("  MAX_NOTIONAL:   $%.2f (caben %d contratos)", MAX_NOTIONAL, int(MAX_NOTIONAL // chosen_cost))
        log.info("  SL/TP default:  LONG %.1f/%.1f  SHORT %.1f/%.1f",
                 SL_LONG * 100, TP_LONG * 100, SL_SHORT * 100, TP_SHORT * 100)
        log.info("  Backtest:       %d trades | WR %.1f%% | exp %+.3f%%/trade",
                 best['legal_crosses'], best['wr'], best['exp_pct'])
        log.info("  Bautizo:        LEVIATAN")
        log.info("  clOrdId prefix: BTC")
    else:
        log.warning("SIN DATOS SUFICIENTES para recomendar. Repetir con mas velas o TFs.")
    log.info("=" * 72)
    log.info("Sondeo completo. Carbon juzga — Silicon solo alumbra.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
