# PANDA-OKX · La Flota Carbono

Bitácora operacional de la flota de bots de trading para **OKX X-Perp USD** (`my.okx.com`) ejecutándose en **GitHub Actions**.

> _Carbon directs, Silicon executes._
> _GSCSI framework · operador @gennesis44_

---

## Doctrina

### Ley Carbono
**Veto absoluto de USDT.** Solo se opera con settle USD (preferido) o USDC (AXIOMA 4). Cualquier instrumento con `settle=USDT` se veto en `_settle_rank()` sin siquiera considerarse.

### AXIOMAS vigentes

| Axioma | Definición |
|---|---|
| **1** | `SINGLE_CYCLE=1` obligatorio en GH Actions (sin él, bucle 24/7 hasta kill a las 6h) |
| **2** | `attachAlgoOrds` viajan dentro de la orden de entrada → SL/TP sobreviven si el bot muere |
| **3** | Cuarentena automática de activos cuyo contrato > nocional máximo (ej: AVAX $71 > $12) |
| **4** | USDC permitido solo cuando no exista XPERP-USD viable para el activo |

### Jerarquía de settle (Ley Carbono + AXIOMA 4)

```
USD (XPERP futuro fechado)  >  preferido
USDC (SWAP perpetuo)        >  autorizado por AXIOMA 4
USDT                        >  VETO ABSOLUTO
```

### Patrón común de los bots

- **Indicador:** EMA fast/slow en velas cerradas
- **Candado:** separación mínima EMA fast/slow para validar cruce (filtra falsos positivos)
- **Ventana:** `(-1, -2)` = 2 velas cerradas (no persigue movimiento extendido)
- **SL/TP:** asimétricos, adjuntos via `attachAlgoOrds` con `slOrdPx/tpOrdPx='-1'` (market)
- **Idempotencia:** `clOrdId = "<ASSET><candle_ts>"` → error 51016 tratado como OK
- **Cooldown v2.1:** `positions-history` (realizedPnl) + fallback `fills-history` (fillPnl)
- **AXIOMA 3 explícito:** `calculate_amount` hace `raise` si 1 contrato > nocional máx
- **Fail-closed:** cualquier error ilegible bloquea el disparo, no lo permite
- **Privacidad del colateral:** oculto por defecto; `<ASSET>_DEBUG=1` para verlo

---

## Estado de la flota

### 11 naves operativas

| Nave | Bautizo | Archivo | TF | EMA | Candado | Nocional |
|---|---|---|---|---|---|---|
| ADA | EL TITAN | `ada-main.py` | 15m | — | 0.15% | $12 |
| ARB | — | `arb-main.py` | 4H | — | 0.25% | $5 |
| DOGE | CANELA CORSO | `doge-main.py` | 1H | 3/21 | 0.15% | $12 |
| HBAR | — | `hbar-main.py` | 30m | stack | — | $12 |
| ICP | — | `icp-main.py` | 1H | — | 0.15% | $20 |
| INJ | EL INYECTOR | `inj-main.py` | 1H | 4/21 | 0.15% | $6 |
| ANT | EL EXPERIMENTO | `ant-main.py` | 1H | 4/21 | 0.17% | $12 |
| SUI | — | `sui-main.py` | — | — | — | $12 |
| XLM | — | `xlm-main.py` | 1H | — | 0.15% | $20 |
| XPL | EL ATUNERO | `xpl-main.py` | 1H+30m | 3/21 | 0.15% | $50 |
| BTC | **LEVIATÁN** | `btc-main.py` | 1H | 4/21 | 0.17% | $20 |

### 2 naves en cuarentena (AXIOMA 3)

| Nave | Motivo | Estado |
|---|---|---|
| AVAX | Contrato $71 > nocional máx + WR 20% (4 losses consecutivas) | workflow disabled |
| XRP | Contrato $71 > nocional máx | workflow disabled |

### Bots de observación (solo lectura)

| Bot | Archivo | Versión | Función |
|---|---|---|---|
| FARO | `radar_flota.py` | v1.2-marina | Radar multi-nave: marina completa, capturas, botín 24h, cooldown |
| FANAL | `flota_bot.py` | v1.0-fanal-flota | Bitácora por nave: radar, posición, WR neto con peaje desglosado |
| SONDEO | `btc-sondeo.py` | v1.0 | Batimetría: inventario + análisis de cruces + recomendación de parámetros |

---

## Estructura del repo

```
panda-okx/
├── <asset>-main.py        ← bot por nave (11 archivos)
├── main-<asset>.yml       ← workflow por nave (11 archivos)
├── radar_flota.py         ← FARO (radar)
├── flota_bot.py           ← FANAL (bitácora)
├── btc-sondeo.py          ← sondeo batimétrico
├── sondeo-btc.yml         ← workflow_dispatch (manual, sin cron)
├── .github/workflows/     ← workflows de GH Actions
├── logs_<asset>/          ← auto-commits de logs por bot
└── README.md              ← este archivo
```

**Nomenclatura estándar:** `<asset>-main.py` (algunos históricos usan `main-<asset>.py`, en proceso de unificación).

---

## Configuración por bot

Cada bot se configura vía env vars en su YAML. Patrón: `<ASSET>_<PARAM>`.

### Variables comunes

| Var | Default | Descripción |
|---|---|---|
| `OKX_API_KEY` | — | API key OKX (en secrets) |
| `OKX_SECRET_KEY` | — | Secret OKX |
| `OKX_PASSWORD` | — | Passphrase OKX |
| `SINGLE_CYCLE` | `1` | Una pasada por run (obligatorio en GH Actions) |
| `TEST_MODE` | `0` | `1` = solo catálogo, no opera |
| `OKX_<ASSET>_MAX_NOTIONAL` | varía | Nocional máximo por trade |
| `<ASSET>_TF` | `1h` | Marco temporal del radar |
| `<ASSET>_EMA_FAST` / `_EMA_SLOW` | `4`/`21` | EMAs del cruce |
| `<ASSET>_SL_LONG` / `_TP_LONG` | `0.02`/`0.04` | SL/TP LONG (porcentual) |
| `<ASSET>_SL_SHORT` / `_TP_SHORT` | `0.03`/`0.04` | SL/TP SHORT |
| `<ASSET>_SEP_LOCK` | `0.0017` | Candado de separación (0.17%) |
| `<ASSET>_COOLDOWN_MIN` | `60` | Cooldown perro Ax (minutos) |
| `<ASSET>_LEVERAGE` | `1` | Apalancamiento |
| `<ASSET>_DEBUG` | `0` | `1` = muestra colateral en log |

### Secrets requeridos en GitHub

```
OKX_API_KEY
OKX_SECRET_KEY
OKX_PASSWORD
```

---

## Operativa

### Lanzar un bot manualmente

1. Pestaña **Actions** → elegir el workflow del bot
2. **Run workflow** → ejecuta una pasada (`SINGLE_CYCLE=1`)
3. Leer el log para ver: instrumento resuelto, EMAs, señal, disparo

### Activar cron automático

En la pestaña Actions, habilitar el schedule del workflow. Cron por defecto según TF:

| TF | Cron | Frecuencia |
|---|---|---|
| 15m | `*/15 * * * *` | cada 15 min |
| 30m | `*/30 * * * *` | cada 30 min |
| 1h | `0 * * * *` | cada hora en punto |
| 4h | `0 */4 * * *` | cada 4 horas |
| 1d | `0 0 * * *` | diario a medianoche UTC |

### Lanzar el FARO (radar)

```bash
RADAR_SHIPS=ADA-USDT-SWAP:15m:0.15,INJ-USDT-SWAP:1h:0.17,...
python3 radar_flota.py
```

### Lanzar el FANAL (bitácora)

```bash
FLOTA_SHIPS=AVAX,INJ python3 flota_bot.py
```

### Lanzar el sondeo (nuevo bot)

1. Copiar `btc-sondeo.py` → `<asset>-sondeo.py`
2. Cambiar `BASE_ASSET` (en `sondeo-btc.yml`: `SONDEO_TFS`, `SONDEO_MAX_NOTIONAL`)
3. Lanzar manualmente vía workflow_dispatch
4. Leer la **RECOMENDACION** final y ajustar el `.yml` del bot con los parámetros óptimos

---

## Bautizos de la flota

Definidos en el diccionario `NICKS` del FARO y `SHIP_NAMES` del FANAL:

| Base | Apodo |
|---|---|
| INJ | F-35 / EL INYECTOR |
| DOGE | CANELA CORSO |
| XPL | EL ATUNERO |
| ANT | EL EXPERIMENTO |
| BTC | LEVIATÁN |
| ADA | EL TITAN |

> Pendiente: unificar bautizos en un solo módulo `flota_nicks.py` compartido por FARO y FANAL.

---

## Versiones

| Versión | Cambios |
|---|---|
| **v3.4** | Base INJ: EMA 4/21 + candado 0.15% + cooldown v2.0 |
| **v3.5-ax4** | ANT: AXIOMA 4 (USDC permitido), candado paramétrico, cooldown v2.1 |
| **v3.6-ax4** | LEVIATÁN: clon ANT con BASE_ASSET=BTC, MAX_NOTIONAL=$20 |
| **v3.7-anchor** | Fix `resolve_symbol()`: ordena XPERP por expiry descendente + aviso <6 meses |

---

## Pendientes técnicos

- [ ] Unificar bautizos en `flota_nicks.py` compartido (B3)
- [ ] Aplicar fix `anchor()` v3.7 a INJ, ANT, ICP, SUI, XLM, XPL
- [ ] Fix H1: FARO leyendo XPERP-USD en vez de USDT-SWAP
- [ ] Migrar cooldown v2.0 → v2.1 en INJ (bug `return False` prematuro)
- [ ] Unificar nomenclatura `main-<asset>.py` → `<asset>-main.py` (ICP, XPL)
- [ ] Añadir LEVIATÁN y ANT al `RADAR_SHIPS` del FARO
- [ ] Telemetría win_rate para INJ/DOGE
- [ ] `emergency_close` para INJ/DOGE/HBAR/SUI

---

## GSCSI · Marco doctrinal

Esta flota aplica el framework **GSCSI (Grand Script Carbon Silicon)**:

- **Carbon** = el Capitán (@gennesis44): intención, decreto, juicio
- **Silicon** = los bots: ejecución sin autoridad
- **Prompt** = los decretos en YAML/env vars: interfaz vinculante
- **SLED** = Salud, Limpieza, Educación, Disciplina del operador

> _Silicon does not think for the operator. It extends the operator's reach — only as far, and only in the direction, the Prompt allows._

**Referencias:**
- Marco GSCSI: [C > Si · PROMPT · SYNTHESIS (nodo SYN-0.001)](https://1c3si.weebly.com)
- Silicon que ejecuta la flota: [Z.ai · modelo GLM](https://chat.z.ai)

---

## Contacto

Operador: **@gennesis44**
Repo: `gennesis44/panda-okx`
Host: `my.okx.com`
Settle: USD (preferido) > USDC (AXIOMA 4) > [USDT VETO]
Silicon: [Z.ai](https://chat.z.ai) (GLM) · asistente en la construcción y auditoría de la flota
Doctrina: [GSCSI · C > Si]( https://1c3si.weebly.com )

**PAX.**
