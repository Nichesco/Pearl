#!/usr/bin/env bash
set -uo pipefail
export LC_ALL=C

if [ -z "${WALLET:-}" ] && [ "${MINER:-}" != "nodara" ] && [ -z "${PC_ADDRESS:-}" ]; then
  echo "[error] WALLET environment variable is required."
  sleep 30
  exit 1
fi

POOL="${POOL:-stratum+ssl://fr.pearl.gfwroute.com:1200}"
MINER=$(echo "${MINER:-onezerominer}" | tr '[:upper:]' '[:lower:]')
WORKER_ORIG="${WORKER:-}"
if [ -n "${WORKER_PREFIX:-}" ]; then
  WORKER="${WORKER_PREFIX}"
else
  WORKER="${WORKER:-${HOSTNAME:-salad}}"
fi
PASS="${PASS:-x}"
MIN_THS="${MIN_THS:-0}"
HOURLY_COST="${HOURLY_COST:-0}"
MIN_MARGIN="${MIN_MARGIN:-1.05}"
NEB_POOL="${NEB_POOL:-}"
NEB_WALLET="${NEB_WALLET:-}"
DUAL_NEB=0
if [ "$MINER" = "srbminer" ] && [ -n "$NEB_POOL" ] && [ -n "$NEB_WALLET" ]; then
  DUAL_NEB=1
fi
if [ -z "${FEE_PCT:-}" ]; then
  if [ "$MINER" = "wildrig" ] || [ "$MINER" = "wildrig-ng" ]; then
    FEE_PCT="1.0"
  elif [ "$MINER" = "srbminer" ]; then
    FEE_PCT="1.85"
  elif [ "$MINER" = "peryn" ]; then
    FEE_PCT="3.0"
  else
    FEE_PCT="2.0"
  fi
fi
WARMUP_SEC="${WARMUP_SEC:-150}"
REJECT_5090D="${REJECT_5090D:-1}"

DYN_MIN_THS="0"

reallocate() {
  local reason="$1"
  echo "[watchdog] Reallocating node: ${reason}"
  local payload
  payload=$(jq -nc --arg r "$reason" '{reason: $r}')
  curl -fsS --max-time 5 -X POST \
    -H "Metadata: true" \
    -H "Content-Type: application/json" \
    --noproxy "*" \
    -d "$payload" \
    http://169.254.169.254/v1/reallocate || true
  sleep 30
  exit 1
}

fetch_price_usd() {
  local p=""
  p=$(curl -fsS --max-time 8 "https://api.gateio.ws/api/v4/spot/tickers?currency_pair=PEARL_USDT" 2>/dev/null \
    | jq -r '.[0].last // empty' 2>/dev/null || true)
  if [ -z "$p" ]; then
    p=$(curl -fsS --max-time 8 "https://api.kraken.com/0/public/Ticker?pair=PEARLUSD" 2>/dev/null \
      | jq -r '(.result // {} | to_entries[0].value.c[0]) // empty' 2>/dev/null || true)
  fi
  if [ -z "$p" ]; then
    p=$(curl -fsS --max-time 8 "https://api.coingecko.com/api/v3/simple/price?ids=pearl-2&vs_currencies=usd" 2>/dev/null \
      | jq -r '."pearl-2".usd // empty' 2>/dev/null || true)
  fi
  echo "$p"
}

refresh_dynamic_min_ths() {
  [ "$DUAL_NEB" -eq 1 ] && return 0
  local enabled
  enabled=$(awk -v c="$HOURLY_COST" 'BEGIN { print (c + 0 > 0) ? 1 : 0 }')
  [ "$enabled" -eq 1 ] || return 0

  local price net_line net_h reward btime
  price=$(fetch_price_usd)
  net_line=$(curl -fsS --max-time 8 "https://pool.kryptex.com/prl/api/v1/pool/stats" 2>/dev/null \
    | jq -r 'select(.net_hashrate and .block_reward and .block_time) | "\(.net_hashrate) \(.block_reward) \(.block_time)"' 2>/dev/null || true)

  if [ -z "$net_line" ]; then
    # Fallback to HeroMiners network difficulty (4294967296 hashes per diff unit)
    net_line=$(curl -fsS --max-time 8 "https://pearl.herominers.com/api/stats" 2>/dev/null \
      | jq -r 'select(.network.difficulty and .lastblock.reward and .config.coinUnits and .config.coinDifficultyTarget) | "\((.network.difficulty * 4294967296) / .config.coinDifficultyTarget) \(.lastblock.reward / .config.coinUnits) \(.config.coinDifficultyTarget)"' 2>/dev/null || true)
  fi

  if [ -z "$price" ] || [ -z "$net_line" ]; then
    echo "[pricing] Failed to fetch live PEARL price/network; keeping previous dyn_min_ths=${DYN_MIN_THS}"
    return 0
  fi

  read -r net_h reward btime <<< "$net_line"
  local calc
  calc=$(awk -v p="$price" -v nh="$net_h" -v rw="$reward" -v bt="$btime" \
             -v hc="$HOURLY_COST" -v mg="$MIN_MARGIN" -v fp="$FEE_PCT" '
    BEGIN {
      if (p+0 <= 0 || nh+0 < 1e17 || rw+0 <= 0 || bt+0 <= 0) { print "ERR"; exit }
      daily_prl = (86400.0 / bt) * rw
      net_th = nh / 1e12
      usd_per_th_day = (daily_prl / net_th) * p * (1.0 - (fp / 100.0))
      if (usd_per_th_day <= 0) { print "ERR"; exit }
      dyn = ((hc * 24.0) / usd_per_th_day) * mg
      if (dyn <= 0 || dyn > 10000) { print "ERR"; exit }
      printf "%.2f %.2f", dyn, (nh / 1e18)
    }')

  if [ "$calc" = "ERR" ] || [ -z "$calc" ]; then
    echo "[pricing] Invalid live stats (price=${price} net=${net_line}); keeping dyn_min_ths=${DYN_MIN_THS}"
    return 0
  fi

  local net_eh
  read -r DYN_MIN_THS net_eh <<< "$calc"
  echo "[pricing] PEARL=\$${price} net=${net_eh} EH/s | cost=\$${HOURLY_COST}/hr margin=${MIN_MARGIN}x fee=${FEE_PCT}% -> dyn_min_ths=${DYN_MIN_THS}"
}

if command -v nvidia-smi >/dev/null 2>&1; then
  GPU_INFO=$(nvidia-smi --query-gpu=name,driver_version,power.limit --format=csv,noheader | head -n1 || true)
  GPU_NAME=$(nvidia-smi --query-gpu=name --format=csv,noheader | head -n1 || true)
  GPU_COUNT=$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | grep -c . || echo "1")
  DRIVER=$(nvidia-smi --query-gpu=driver_version --format=csv,noheader | head -n1 | tr -d '[:space:]' || true)
  echo "[boot] Host GPU: ${GPU_COUNT}x ${GPU_INFO}"

  if [ -z "${WORKER_PREFIX:-}" ] && [ -z "${WORKER_ORIG:-}" ] && [ -n "$GPU_NAME" ]; then
    GPU_SLUG=$(echo "$GPU_NAME" | sed -E 's/NVIDIA|GeForce|Laptop GPU//Ig; s/[^A-Za-z0-9]+//g' | cut -c1-12)
    if [ -n "$GPU_SLUG" ]; then
      HOST_SLUG=$(echo "${HOSTNAME:-rig}" | tr -cd 'A-Za-z0-9_-' | cut -c1-16)
      WORKER=$(echo "${GPU_COUNT}x${GPU_SLUG}-${HOST_SLUG}" | cut -c1-32)
    fi
  fi

  if [ "$REJECT_5090D" = "1" ] && echo "$GPU_NAME" | grep -qi "5090 D"; then
    reallocate "RTX 5090 D detected"
  fi

  # OneZeroMiner v1.8.6 requires NVIDIA driver v580+ on Blackwell/Hopper GPUs
  if [ "$MINER" = "onezerominer" ]; then
    DRIVER_MAJOR="${DRIVER%%.*}"
    if echo "$GPU_NAME" | grep -Eqi "5090|5080|5070|5060|Blackwell|H100|H200"; then
      if [[ "$DRIVER_MAJOR" =~ ^[0-9]+$ ]] && [ "$DRIVER_MAJOR" -lt 580 ]; then
        reallocate "NVIDIA driver ${DRIVER} < 580 required by OneZeroMiner on Blackwell"
      fi
    fi
  fi
fi

if [ "$MINER" = "nodara" ]; then
  # Nodara testnet: RTX 30/40/50 only, driver 580+ (CUDA 13); ~7 GB of model files fetched on first start
  if echo "${GPU_NAME:-}" | grep -Eqi "RTX 20|GTX|Quadro RTX|TITAN"; then
    reallocate "Nodara needs RTX 30/40/50, got ${GPU_NAME}"
  fi
  if [ "${DRIVER%%.*}" -lt 580 ] 2>/dev/null; then
    reallocate "NVIDIA driver ${DRIVER} < 580 required by Nodara"
  fi
  NODARA_WORKER=$(echo "$WORKER" | tr -cd 'A-Za-z0-9_-' | cut -c1-32)
  [ -n "$NODARA_WORKER" ] || NODARA_WORKER=rig1
  /miner/nodara/bin/nodara-miner --download-models --fetch-missing --models /miner/models \
    || reallocate "Nodara model download failed"
  echo "[boot] Starting miner=nodara -> pool=${NODARA_POOL} worker=${NODARA_WORKER}"
  /miner/nodara/bin/nodara-miner --models /miner/models --pool "$NODARA_POOL" --user "${NODARA_WALLET}.${NODARA_WORKER}"
  reallocate "nodara-miner exited (rc=$?)"
fi

if [ "$MINER" = "peryn" ]; then
  PERYN_ADDR="${PC_ADDRESS:-$WALLET}"
  [ -n "$PERYN_ADDR" ] || reallocate "Peryn requires PC_ADDRESS or WALLET"
  DRIVER_MAJOR="${DRIVER%%.*}"
  if echo "${GPU_NAME:-}" | grep -Eqi "5090|5080|5070|5060|Blackwell|B200"; then
    if [ "${DRIVER:-}" = "580.126.09" ]; then
      reallocate "NVIDIA driver 580.126.09 is blocked by Peryn on Blackwell"
    fi
    if [[ "$DRIVER_MAJOR" =~ ^[0-9]+$ ]] && [ "$DRIVER_MAJOR" -lt 580 ]; then
      reallocate "NVIDIA driver ${DRIVER} < 580 required by Peryn on Blackwell"
    fi
  elif [[ "$DRIVER_MAJOR" =~ ^[0-9]+$ ]] && [ "$DRIVER_MAJOR" -lt 550 ]; then
    reallocate "NVIDIA driver ${DRIVER} < 550 required by Peryn"
  fi
fi

refresh_dynamic_min_ths

echo "[boot] Starting miner=${MINER} -> pool=${POOL} worker=${WORKER} static_min=${MIN_THS} hourly_cost=${HOURLY_COST} margin=${MIN_MARGIN} fee=${FEE_PCT}% warmup=${WARMUP_SEC}s"
if [ "$MINER" = "wildrig" ]; then
  /miner/wildrig-multi \
    --algo pearlhash \
    --url "$POOL" \
    --user "$WALLET" \
    --pass "$PASS" \
    --worker "$WORKER" \
    --api-port 3001 \
    --print-time 30 &
  MINER_PID=$!
elif [ "$MINER" = "wildrig-ng" ]; then
  WNG_ARGS=(
    --algo pearlhash
    --url "$POOL"
    --user "$WALLET"
    --pass "$PASS"
    --api-port 3001
    --ui-print-time 30
  )
  case "$WALLET" in
    *.*) ;;
    *) WNG_ARGS+=(--worker "$WORKER") ;;
  esac
  /miner/wildrig-ng "${WNG_ARGS[@]}" &
  MINER_PID=$!
elif [ "$MINER" = "onezerominer" ]; then
  /miner/onezerominer \
    --disable-amd \
    -a pearlhash \
    -o "$POOL" \
    -w "$WALLET" \
    -p "$PASS" \
    --worker "$WORKER" \
    --api-host 127.0.0.1 \
    --api-port 3001 \
    --disable-telemetry &
  MINER_PID=$!
elif [ "$MINER" = "srbminer" ]; then
  PRL_TLS="false"
  case "$POOL" in stratum+ssl://*|ssl://*) PRL_TLS="true" ;; esac
  PRL_HOST="${POOL#stratum+ssl://}"; PRL_HOST="${PRL_HOST#stratum+tcp://}"; PRL_HOST="${PRL_HOST#ssl://}"; PRL_HOST="${PRL_HOST#tcp://}"
  PRL_USER="$WALLET"
  case "$PRL_USER" in *.*) ;; *) PRL_USER="${PRL_USER}.${WORKER}" ;; esac
  if [ "$DUAL_NEB" -eq 1 ]; then
    NEB_TLS="false"
    case "$NEB_POOL" in stratum+ssl://*|ssl://*) NEB_TLS="true" ;; esac
    NEB_HOST="${NEB_POOL#stratum+ssl://}"; NEB_HOST="${NEB_HOST#stratum+tcp://}"; NEB_HOST="${NEB_HOST#ssl://}"; NEB_HOST="${NEB_HOST#tcp://}"
    NEB_USER="$NEB_WALLET"
    case "$NEB_USER" in *.*) ;; *) NEB_USER="${NEB_USER}.${WORKER}" ;; esac
    echo "[boot] Dual SRBMiner Job Mode 3: neb_tess (${NEB_HOST}, tls=${NEB_TLS}) + pearlhash (${PRL_HOST}, tls=${PRL_TLS})"
    /miner/SRBMiner-MULTI \
      --disable-cpu \
      --algorithm-gpu neb_tess \
      --algorithm-gpu pearlhash \
      --pool "$NEB_HOST" \
      --pool "$PRL_HOST" \
      --wallet "$NEB_USER" \
      --wallet "$PRL_USER" \
      --tls "$NEB_TLS" \
      --tls "$PRL_TLS" \
      --api-enable \
      --api-port 3001 &
    MINER_PID=$!
  else
    /miner/SRBMiner-MULTI \
      --disable-cpu \
      --algorithm-gpu pearlhash \
      --pool "$PRL_HOST" \
      --wallet "$PRL_USER" \
      --tls "$PRL_TLS" \
      --api-enable \
      --api-port 3001 &
    MINER_PID=$!
  fi
elif [ "$MINER" = "peryn" ]; then
  mkdir -p /tmp/pc-agent
  export PC_ENV="production"
  export PC_CHANNEL="linux"
  export PC_RUNTIME="process"
  export PC_FLEET_ENV_FILE="none"
  export AGENT_STATE_DIR="/tmp/pc-agent"
  export PC_ADDRESS="$PERYN_ADDR"
  export PC_MACHINE_LABEL="$WORKER"
  export NVIDIA_DRIVER_CAPABILITIES="compute,utility"
  if [ -n "${PC_POOL_USDT:-}" ]; then export PC_POOL_USDT; fi
  echo "[boot] Peryn config: pc_address=${PC_ADDRESS} usdt=${PC_POOL_USDT:-none}"
  /miner/pc-agent launch -- supervise &
  MINER_PID=$!
else
  echo "[error] Unsupported MINER='${MINER}'. Use 'onezerominer', 'wildrig', 'wildrig-ng', 'srbminer', or 'peryn'."
  sleep 30
  exit 1
fi

trap 'kill "$MINER_PID" 2>/dev/null || true; exit 0' TERM INT

ELAPSED=0
while [ "$ELAPSED" -lt "$WARMUP_SEC" ]; do
  if ! kill -0 "$MINER_PID" 2>/dev/null; then
    reallocate "Miner (${MINER}) crashed during warmup"
  fi
  sleep 10
  ELAPSED=$((ELAPSED + 10))
done

ZERO_STREAK=0
LOW_STREAK=0
BOOT_STREAK=0
TICKS=0
while true; do
  if ! kill -0 "$MINER_PID" 2>/dev/null; then
    reallocate "Miner (${MINER}) process exited unexpectedly"
  fi

  NEED_PRICE_RETRY=$(awk -v c="$HOURLY_COST" -v d="$DYN_MIN_THS" 'BEGIN { print (c + 0 > 0 && d + 0 <= 0) ? 1 : 0 }')
  if [ "$NEED_PRICE_RETRY" -eq 1 ] || { [ "$TICKS" -gt 0 ] && [ $((TICKS % 15)) -eq 0 ]; }; then
    refresh_dynamic_min_ths
  fi
  TICKS=$((TICKS + 1))

  if [ "$MINER" = "peryn" ]; then
    PERYN_ST=""
    if [ -f /tmp/pc-agent/fleet/status.json ]; then
      PERYN_ST="/tmp/pc-agent/fleet/status.json"
    elif [ -f /tmp/pc-agent/status.json ]; then
      PERYN_ST="/tmp/pc-agent/status.json"
    fi

    PERYN_DRV_ERR=""
    PERYN_BOOTING="0"
    PERYN_PORTS=""
    if [ -n "$PERYN_ST" ]; then
      PERYN_DRV_ERR=$(jq -r '.driver_problem // empty | "\(.found // "?") < \(.needed // "?")"' "$PERYN_ST" 2>/dev/null || true)
      if [ -n "$PERYN_DRV_ERR" ]; then
        kill "$MINER_PID" 2>/dev/null || true
        reallocate "Peryn driver rejected: ${PERYN_DRV_ERR}"
      fi
      PERYN_BOOTING=$(jq -r '[.gpus[]? | select(.phase == "downloading" or .phase == "verifying" or .phase == "starting")] | length' "$PERYN_ST" 2>/dev/null || echo "0")
      PERYN_PORTS=$(jq -r '[.gpus[]?.api_port | numbers | select(. > 0)] | unique | .[]' "$PERYN_ST" 2>/dev/null || true)
    fi

    RAW_HR="0"
    for port in $PERYN_PORTS; do
      if [[ "$port" =~ ^[0-9]{1,5}$ ]] && [ "$port" -gt 0 ]; then
        p_hr=$(curl -fsS --max-time 3 --noproxy "*" "http://127.0.0.1:${port}/" 2>/dev/null \
          | jq -r '([.devices[]?.macs_per_s | numbers] | add) // 0' 2>/dev/null || echo "0")
        RAW_HR=$(awk -v a="$RAW_HR" -v b="${p_hr:-0}" 'BEGIN { printf "%.0f", (a + 0) + (b + 0) }')
      fi
    done

    if [[ "${PERYN_BOOTING:-0}" =~ ^[0-9]+$ ]] && [ "${PERYN_BOOTING:-0}" -gt 0 ] && [ "$BOOT_STREAK" -lt 3 ]; then
      BOOT_STREAK=$((BOOT_STREAK + 1))
      THS=$(awk -v hr="$RAW_HR" 'BEGIN { printf "%.2f", (hr + 0) / 1e12 }')
      echo "[watchdog] miner=peryn booting (${BOOT_STREAK}/3, pending=${PERYN_BOOTING}, ~${THS} TH/s) — waiting"
      sleep 60
      continue
    fi
  else
    API_JSON=$(curl -fsS --max-time 5 --noproxy "*" http://127.0.0.1:3001/ 2>/dev/null || echo "{}")
    if [ "$DUAL_NEB" -eq 1 ]; then
      # SRBMiner Job Mode 3 runs neb_tess (slot 0) OR pearlhash (slot 1) depending on active NEB block type
      NEB_HR=$(echo "$API_JSON" | jq -r '(.algorithms[0].hashrate.gpu.total? // (if (.algorithms[0].hashrate.total? | type) == "number" then .algorithms[0].hashrate.total else 0 end) // 0)' 2>/dev/null || echo "0")
      PRL_HR=$(echo "$API_JSON" | jq -r '(.algorithms[1].hashrate.gpu.total? // (if (.algorithms[1].hashrate.total? | type) == "number" then .algorithms[1].hashrate.total else 0 end) // 0)' 2>/dev/null || echo "0")
      NEB_GHS=$(awk -v h="${NEB_HR:-0}" 'BEGIN { printf "%.3f", (h + 0) / 1e9 }')
      PRL_THS=$(awk -v h="${PRL_HR:-0}" 'BEGIN { printf "%.2f", (h + 0) / 1e12 }')
      echo "[watchdog] miner=srbminer-dual neb=${NEB_GHS} GH/s | pearl=${PRL_THS} TH/s"
      IS_ZERO=$(awk -v n="${NEB_HR:-0}" -v p="${PRL_HR:-0}" 'BEGIN { print ((n + 0) <= 1000 && (p + 0) <= 1e10) ? 1 : 0 }')
      if [ "$IS_ZERO" -eq 1 ]; then
        ZERO_STREAK=$((ZERO_STREAK + 1))
        if [ "$ZERO_STREAK" -ge 3 ]; then
          kill "$MINER_PID" 2>/dev/null || true
          reallocate "Dead/firewalled dual node: 0 H/s on both NEB and PRL for 3 checks"
        fi
      else
        ZERO_STREAK=0
      fi
      sleep 60
      continue
    fi

    RAW_HR=$(echo "$API_JSON" \
      | jq -r '(.algos[0].total_hashrate? // .algorithms[0].hashrate.gpu.total? // .total_hashrate? // .hashrate.total[0]? // .hashrate.total[1]? // .hashrate.total[2]? // 0)' 2>/dev/null || echo "0")
    RAW_HR="${RAW_HR:-0}"
  fi

  THS=$(awk -v hr="$RAW_HR" 'BEGIN { printf "%.2f", (hr + 0) / 1e12 }')
  EFF_MIN=$(awk -v s="$MIN_THS" -v d="$DYN_MIN_THS" 'BEGIN { printf "%.2f", (d + 0 > s + 0) ? d + 0 : s + 0 }')
  echo "[watchdog] miner=${MINER} raw_hr=${RAW_HR} (~${THS} TH/s) | eff_min=${EFF_MIN} TH/s (static=${MIN_THS} dyn=${DYN_MIN_THS})"

  IS_ZERO=$(awk -v th="$THS" 'BEGIN { print (th + 0 <= 0.01) ? 1 : 0 }')
  if [ "$IS_ZERO" -eq 1 ]; then
    ZERO_STREAK=$((ZERO_STREAK + 1))
    if [ "$ZERO_STREAK" -ge 2 ]; then
      kill "$MINER_PID" 2>/dev/null || true
      reallocate "Dead/firewalled node: 0.00 TH/s for 2 checks"
    fi
  else
    ZERO_STREAK=0
  fi

  IS_LOW=$(awk -v th="$THS" -v min="$EFF_MIN" 'BEGIN { print (min + 0 > 0 && th + 0 < min + 0) ? 1 : 0 }')
  if [ "$IS_LOW" -eq 1 ]; then
    LOW_STREAK=$((LOW_STREAK + 1))
    if [ "$LOW_STREAK" -ge 3 ]; then
      kill "$MINER_PID" 2>/dev/null || true
      reallocate "Sustained low hashrate: ${THS} TH/s < ${EFF_MIN} TH/s"
    fi
  else
    LOW_STREAK=0
  fi

  sleep 60
done
