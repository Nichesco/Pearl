#!/usr/bin/env python3
"""Vast.ai Pearl (PRL) auto-bidder, on-demand sniper, and kill-switch. Pure stdlib."""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from switcher import fetch_pearl_network, fetch_pearl_price_usd, http_json, match_gpu_ths, pearlhash_mined_prl

VAST_API = "https://console.vast.ai"

# Minimum acceptable gpu_max_power (W) to reject power-capped cards before renting.
MIN_GPU_POWER_W = {
    "RTX 5090": 480,
    "RTX 4090": 380,
    "RTX 5080": 300,
    "RTX 4080S": 270,
    "RTX 4080": 270,
    "RTX 5070 Ti": 250,
    "RTX 4070 Ti Super": 240,
    "RTX 4070 Ti": 240,
    "RTX 3090": 280,
    "RTX 3080 Ti": 290,
    "RTX 3080": 260,
    "RTX 5070": 200,
    "RTX 4070S": 180,
    "RTX 4070": 170,
    "RTX 3070": 180,
    "RTX 3060 Ti": 160,
    "RTX 5060 Ti": 140,
    "RTX 2080 Ti": 210,
}

# Minimum acceptable per-GPU dlperf (~55% of verified medians) to catch severely throttled/broken cards.
MIN_GPU_DLPERF = {
    "RTX 5090": 100.0,
    "RTX 4090": 55.0,
    "RTX 5070 Ti": 45.0,
    "RTX 5080": 40.0,
    "RTX 4080S": 30.0,
    "RTX 4080": 35.0,
    "RTX 5070": 30.0,
    "RTX 3090": 25.0,
    "RTX 4070 Ti": 22.0,
    "RTX 3080 Ti": 18.0,
    "RTX 4070": 18.0,
    "RTX 5060 Ti": 16.0,
    "RTX 3080": 15.0,
    "RTX 3070": 10.0,
    "RTX 3060 Ti": 10.0,
    "RTX 2080 Ti": 6.0,
}

# All 27 benchmarked desktop RTX models scanned in 2 queries (<=21 rows/run) to stay within Vast's 20k/day row quota.
ALL_TARGET_GPUS = [
    "RTX 5090", "RTX 4090",
    "RTX 5080", "RTX 4080", "RTX 4080S", "RTX 5070 Ti", "RTX 4070 Ti SUPER", "RTX 4070 Ti S", "RTX 4070 Ti", "RTX 3090 Ti", "RTX 3090",
    "RTX 4070S", "RTX 4070", "RTX 5070", "RTX 3080 Ti", "RTX 3080", "RTX 2080 Ti",
    "RTX 3070 Ti", "RTX 3070", "RTX 4060 Ti", "RTX 5060 Ti", "RTX 5060", "RTX 4060", "RTX 3060 Ti", "RTX 3060", "RTX 2080", "RTX 2070", "RTX 2060",
]


def env_bool(name, default):
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


def load_config():
    return {
        "api_key": os.environ.get("VAST_API_KEY", "").strip(),
        "dry_run": env_bool("DRY_RUN", "true"),
        "max_daily_usd": float(os.environ.get("VAST_MAX_DAILY_USD", "200.0")),
        "max_instances": int(os.environ.get("VAST_MAX_INSTANCES", "50")),
        "start_roi_pct": float(os.environ.get("VAST_START_ROI_PCT", "15.0")),
        "stop_roi_pct": float(os.environ.get("VAST_STOP_ROI_PCT", "8.0")),
        "allow_bid": env_bool("VAST_ALLOW_BID", "true"),
        "allow_on_demand": env_bool("VAST_ALLOW_ON_DEMAND", "true"),
        "bid_limit": int(os.environ.get("VAST_BID_LIMIT", "18")),
        "od_limit": int(os.environ.get("VAST_OD_LIMIT", "3")),
        "bid_buffer_usd": float(os.environ.get("VAST_BID_BUFFER_USD", "0.005")),
        "outbid_bid_buffer_usd": float(os.environ.get("VAST_OUTBID_BID_BUFFER_USD", "0.01")),
        "verified_only": env_bool("VAST_VERIFIED_ONLY", "false"),
        "min_reliability": float(os.environ.get("VAST_MIN_RELIABILITY", "0.0")),
        "min_cuda": float(os.environ.get("VAST_MIN_CUDA", "12.8")),
        "min_duration_sec": float(os.environ.get("VAST_MIN_DURATION_SEC", "3600")),
        "disk_gb": float(os.environ.get("VAST_DISK_GB", "20.0")),
        "est_image_gb": float(os.environ.get("VAST_EST_IMAGE_GB", "1.2")),
        "amortize_hrs": float(os.environ.get("VAST_AMORTIZE_HRS", "6.0")),
        "image": os.environ.get("VAST_IMAGE", "ghcr.io/nichesco/pearl:latest").strip(),
        "miner": os.environ.get("VAST_MINER", "wildrig-ng").strip().lower(),
        "pool": os.environ.get("VAST_POOL", "stratum+tcp://pearl-eu-1.pearlhash.io:9000").strip(),
        "wallet": os.environ.get("VAST_WALLET", "prl1pmgajpa6rm6xc0zks4pa47upquqdeyemvux8r5z9z852c828pz7zqver0q7").strip(),
        "fee_pct": float(os.environ.get("VAST_FEE_PCT", "1.0")),
        "pc_pool_usdt": os.environ.get("VAST_PC_POOL_USDT", "0xd26917B05bc4c1eF781dF136ad4B1E6483e90706").strip(),
        "auto_peryn_at_prl": float(os.environ.get("VAST_AUTO_PERYN_AT_PRL", "0")),
        "peryn_address": os.environ.get("VAST_PERYN_ADDRESS", "prl1pmgajpa6rm6xc0zks4pa47upquqdeyemvux8r5z9z852c828pz7zqver0q7").strip(),
        "peryn_usdt": os.environ.get("VAST_PERYN_USDT", "0xd26917B05bc4c1eF781dF136ad4B1E6483e90706").strip(),
        "peryn_fee_pct": float(os.environ.get("VAST_PERYN_FEE_PCT", "3.0")),
        "label_prefix": os.environ.get("VAST_LABEL_PREFIX", "pearl-bot").strip(),
        "blacklist_file": os.environ.get("VAST_BLACKLIST_FILE", "vast_blacklist.json").strip(),
        "blacklist_ttl_hrs": float(os.environ.get("VAST_BLACKLIST_TTL_HRS", "24.0")),
        "outbid_cooldown_hrs": float(os.environ.get("VAST_OUTBID_COOLDOWN_HRS", "1.0")),
    }


def fetch_conservative_pearl_network():
    net_h, rw, bt, src = fetch_pearl_network()
    try:
        info = http_json("https://pearlhash.xyz/api/chain-info", timeout=6)
        chain_h = float((info or {}).get("networkhashps") or 0)
        if chain_h >= 1e17 and chain_h > net_h:
            return chain_h, rw, bt, f"{src}+chain"
    except Exception:
        pass
    return net_h, rw, bt, src


def vast_request(method, subpath, api_key=None, query_args=None, payload=None, timeout=20, retries=3):
    if not re.match(r"^/api/v\d+/", subpath):
        subpath = "/api/v0" + subpath
    url = VAST_API + subpath
    if query_args:
        qs = "&".join(
            f"{k}={urllib.parse.quote_plus(v if isinstance(v, str) else json.dumps(v))}"
            for k, v in query_args.items()
        )
        url = f"{url}?{qs}"
    headers = {"Accept": "application/json", "User-Agent": "pearl-vast-switcher/1.0"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif method.upper() == "DELETE":
        data = b"{}"
        headers["Content-Type"] = "application/json"

    for attempt in range(retries):
        req = urllib.request.Request(url, data=data, method=method.upper(), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace").strip()
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as e:
            if e.code == 429:
                err_body = e.read().decode("utf-8", errors="replace")
                if "search_quota_exceeded" in err_body:
                    raise RuntimeError("search_quota_exceeded: Vast daily search row quota exhausted") from e
            if e.code not in (429, 500, 502, 503, 504) or attempt == retries - 1:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == retries - 1:
                raise
        time.sleep(2 * (attempt + 1))


def list_instances(api_key):
    rows = []
    params = {"select_filters": {}, "order_by": [{"col": "id", "dir": "asc"}], "limit": 25}
    while True:
        data = vast_request("GET", "/api/v1/instances/", api_key=api_key, query_args=params)
        rows.extend((data or {}).get("instances") or [])
        token = (data or {}).get("next_token")
        if not token:
            break
        params["after_token"] = token
    return rows


def search_offers(
    allow_bid,
    allow_on_demand,
    verified_only,
    min_reliability,
    min_cuda,
    min_duration_sec,
    disk_gb=10.0,
    max_hr=None,
    bid_limit=18,
    od_limit=3,
    api_key=None,
    exclude_machines=None,
):
    base = {
        "external": {"eq": False},
        "rentable": {"eq": True},
        "rented": {"eq": False},
        "reliability2": {"gte": min_reliability},
        "cuda_max_good": {"gte": min_cuda},
        "duration": {"gte": min_duration_sec},
        "allocated_storage": disk_gb,
        "gpu_name": {"in": ALL_TARGET_GPUS},
        "order": [["dlperf_per_dphtotal", "desc"]],
    }
    excl = sorted({int(m) for m in (exclude_machines or ()) if str(m).isdigit()})[:100]
    if excl:
        base["machine_id"] = {"notin": excl}
    if verified_only:
        base["verified"] = {"eq": True}

    queries = []
    if allow_bid and bid_limit > 0:
        q_bid = {**base, "type": "bid", "limit": bid_limit}
        if max_hr is not None and max_hr > 0:
            q_bid["min_bid"] = {"lte": round(max_hr, 4)}
        queries.append(("bid", q_bid))
    if allow_on_demand and od_limit > 0:
        q_od = {**base, "type": "on-demand", "limit": od_limit}
        if max_hr is not None and max_hr > 0:
            q_od["dph_total"] = {"lte": round(max_hr, 4)}
        queries.append(("on-demand", q_od))

    seen = set()
    out = []
    for mode, body in queries:
        try:
            resp = vast_request("POST", "/bundles/", api_key=api_key, payload=body)
        except RuntimeError as e:
            if "search_quota_exceeded" in str(e):
                raise
            print(f"[warn] Vast search ({mode}) failed: {e}", file=sys.stderr)
            continue
        except Exception as e:
            print(f"[warn] Vast search ({mode}) failed: {e}", file=sys.stderr)
            continue
        for o in (resp or {}).get("offers") or []:
            if o.get("rented") is True:
                continue
            key = (o.get("id"), mode)
            if key in seen:
                continue
            seen.add(key)
            out.append((o, mode))
    return out


def load_blacklist(path, now):
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return {}
        return {str(k): float(v) for k, v in raw.items() if float(v) > now}
    except Exception:
        return {}


def save_blacklist(path, bl, now):
    clean = {str(k): float(v) for k, v in bl.items() if float(v) > now}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(clean, f, indent=2, sort_keys=True)


def is_power_capped(gpu_name, gpu_max_power, verified=True):
    try:
        pwr = float(gpu_max_power or 0)
    except (TypeError, ValueError):
        pwr = 0.0
    if pwr <= 0:
        return not verified
    low = (gpu_name or "").lower()
    for pat in sorted(MIN_GPU_POWER_W, key=len, reverse=True):
        if pat.lower() in low:
            return pwr < MIN_GPU_POWER_W[pat]
    return False


def is_low_dlperf(gpu_name, dlperf, num_gpus=1):
    try:
        dl = float(dlperf or 0)
    except (TypeError, ValueError):
        return False
    if dl <= 0 or num_gpus < 1:
        return False
    per_gpu = dl / num_gpus
    low = (gpu_name or "").lower()
    for pat in sorted(MIN_GPU_DLPERF, key=len, reverse=True):
        if pat.lower() in low:
            return per_gpu < MIN_GPU_DLPERF[pat]
    return False


def extract_watchdog_alert(log_text):
    marker = "[watchdog] Reallocating node:"
    for line in reversed((log_text or "").splitlines()):
        if marker in line:
            reason = line.split(marker, 1)[1].strip()
            return (reason or "triggered")[:120]
    return None


def fetch_instance_logs(instance_id, api_key, tail=200):
    try:
        resp = vast_request(
            "PUT",
            f"/instances/request_logs/{instance_id}/",
            api_key=api_key,
            payload={"tail": str(tail), "filter": ""},
            timeout=10,
            retries=1,
        )
        url = (resp or {}).get("result_url") or ""
        if not url:
            return ""
        for delay in (1.5, 1.5):
            time.sleep(delay)
            req = urllib.request.Request(url, headers={"User-Agent": "pearl-vast-switcher/1.0"})
            try:
                with urllib.request.urlopen(req, timeout=6) as r:
                    return r.read().decode("utf-8", errors="replace")
            except urllib.error.HTTPError as e:
                if e.code in (403, 404):
                    continue
                return ""
    except Exception:
        return ""
    return ""


def apply_peryn_cutoff(cfg, total_mined_prl):
    if (
        cfg["miner"] != "peryn"
        and "pearlhash.xyz" in cfg["pool"]
        and cfg["auto_peryn_at_prl"] > 0
        and total_mined_prl is not None
        and total_mined_prl >= cfg["auto_peryn_at_prl"]
    ):
        return {
            **cfg,
            "miner": "peryn",
            "pool": "peryn.ai",
            "wallet": cfg["peryn_address"],
            "pc_pool_usdt": cfg["peryn_usdt"],
            "fee_pct": cfg["peryn_fee_pct"],
            "disk_gb": max(cfg["disk_gb"], 20.0),
        }
    return cfg


def _driver_incompatible_for_miner(gpu_name, driver_version, miner):
    is_blackwell = any(t in (gpu_name or "").upper() for t in ("5090", "5080", "5070", "5060", "B200"))
    drv = str(driver_version or "").strip()
    try:
        major = int(drv.split(".")[0])
    except ValueError:
        return False
    if miner == "onezerominer":
        return is_blackwell and major < 580
    if miner == "peryn":
        if is_blackwell:
            return drv == "580.126.09" or major < 580
        return major < 550
    return False


def _bid_buffer_for(machine_id, bl, cfg):
    if machine_id and f"bid_bump:{machine_id}" in (bl or {}):
        return max(cfg["bid_buffer_usd"], cfg.get("outbid_bid_buffer_usd", cfg["bid_buffer_usd"]))
    return cfg["bid_buffer_usd"]


def score_offer(offer, mode, usd_per_100th_hr_gross, cfg, bid_buffer_usd=None):
    gpu_name = offer.get("gpu_name") or ""
    num_gpus = int(offer.get("num_gpus") or 1)
    ths_per_gpu = match_gpu_ths(gpu_name)
    if not ths_per_gpu or num_gpus < 1:
        return None
    is_verified = (offer.get("verification") or "verified").lower() == "verified"
    if is_power_capped(gpu_name, offer.get("gpu_max_power"), verified=is_verified):
        return None
    if is_low_dlperf(gpu_name, offer.get("dlperf"), num_gpus):
        return None
    if _driver_incompatible_for_miner(gpu_name, offer.get("driver_version"), cfg["miner"]):
        return None

    if mode == "bid":
        base = float(offer.get("min_bid") or 0)
        if base <= 0:
            return None
        gpu_hr = round(base + (cfg["bid_buffer_usd"] if bid_buffer_usd is None else bid_buffer_usd), 4)
    else:
        gpu_hr = float(offer.get("dph_base") or offer.get("dph_total") or 0)
        if gpu_hr <= 0:
            return None

    storage_cost = float(offer.get("storage_cost") or 0.20)
    disk_hr = storage_cost * cfg["disk_gb"] / 720.0
    inet_down = float(offer.get("inet_down_cost") or 0.005)
    bw_hr = (inet_down * cfg["est_image_gb"]) / max(cfg["amortize_hrs"], 0.5)
    true_hr = gpu_hr + disk_hr + bw_hr

    total_ths = ths_per_gpu * num_gpus
    rev_hr = (total_ths / 100.0) * usd_per_100th_hr_gross * (1.0 - cfg["fee_pct"] / 100.0)
    roi_pct = (rev_hr / true_hr - 1.0) * 100.0
    return {
        "offer_id": offer.get("id"),
        "machine_id": str(offer.get("machine_id") or ""),
        "mode": mode,
        "gpu_name": gpu_name,
        "num_gpus": num_gpus,
        "ths_per_gpu": ths_per_gpu,
        "total_ths": total_ths,
        "gpu_hr": gpu_hr,
        "disk_hr": disk_hr,
        "bw_hr": bw_hr,
        "true_hr": true_hr,
        "rev_hr": rev_hr,
        "roi_pct": roi_pct,
        "reliability2": float(offer.get("reliability2") or 0),
        "geo": offer.get("geolocation") or "?",
    }


def qualifying_offers(offers_with_mode, usd_per_100th_hr_gross, bl, active_machines, cfg):
    scored = []
    for offer, mode in offers_with_mode:
        mid = str(offer.get("machine_id") or "")
        c = score_offer(offer, mode, usd_per_100th_hr_gross, cfg, bid_buffer_usd=_bid_buffer_for(mid, bl, cfg))
        if not c or c["roi_pct"] < cfg["start_roi_pct"]:
            continue
        if c["machine_id"] in bl or c["machine_id"] in active_machines:
            continue
        scored.append(c)
    max_roi_by_mid = {}
    for c in scored:
        mid = c["machine_id"]
        max_roi_by_mid[mid] = max(max_roi_by_mid.get(mid, c["roi_pct"]), c["roi_pct"])
    # Rank machines by best ROI; within one machine prefer largest total profit/hr (e.g. 8x over 4x).
    scored.sort(key=lambda c: (max_roi_by_mid[c["machine_id"]], c["rev_hr"] - c["true_hr"], c["roi_pct"], c["reliability2"]), reverse=True)
    return scored


def plan_vast_actions(instances, offers_with_mode, usd_per_100th_hr_gross, blacklist, now, cfg, watchdog_alerts=None):
    bl = {str(k): float(v) for k, v in (blacklist or {}).items() if float(v) > now}
    destroys = []
    keeps = []
    healthy_running = []
    active_machines = set()
    active_count = 0
    planned_daily_usd = 0.0
    destroyed_machines = set()

    for inst in instances:
        label = inst.get("label") or ""
        if not label.startswith(cfg["label_prefix"]):
            continue
        iid = inst.get("id")
        mid = str(inst.get("machine_id") or "")
        actual = (inst.get("actual_status") or "").lower()
        cur_state = (inst.get("cur_state") or "").lower()
        start_ts = float(inst.get("start_date") or now)
        age_sec = max(0.0, now - start_ts)

        is_dead = actual in ("exited", "stopped", "offline", "error") or cur_state in ("stopped", "exited")
        is_stuck = actual not in ("running",) and age_sec > 600
        if is_dead or is_stuck:
            is_crash = actual in ("exited", "error") or is_stuck
            ttl_hrs = cfg["blacklist_ttl_hrs"] if is_crash else cfg["outbid_cooldown_hrs"]
            if mid:
                destroyed_machines.add(mid)
                bump_key = f"bid_bump:{mid}"
                if not is_crash and bump_key not in bl:
                    # First outbid: bump buffer (0.005 -> 0.01) for next run instead of cooling down.
                    bl[bump_key] = now + cfg["blacklist_ttl_hrs"] * 3600.0
                    reason = f"status={actual or cur_state} age={int(age_sec)}s (retry bumped bid)"
                else:
                    bl[mid] = max(bl.get(mid, 0.0), now + ttl_hrs * 3600.0)
                    reason = f"status={actual or cur_state} age={int(age_sec)}s (cooldown {ttl_hrs:.0f}h)"
            else:
                reason = f"status={actual or cur_state} age={int(age_sec)}s (cooldown {ttl_hrs:.0f}h)"
            destroys.append({"id": iid, "label": label, "machine_id": mid, "reason": reason})
            continue

        alert = (watchdog_alerts or {}).get(iid)
        if alert:
            if mid:
                bl[mid] = max(bl.get(mid, 0.0), now + cfg["blacklist_ttl_hrs"] * 3600.0)
            destroys.append({"id": iid, "label": label, "machine_id": mid, "reason": f"watchdog: {alert} (cooldown {cfg['blacklist_ttl_hrs']:.0f}h)"})
            continue

        if cfg["miner"] == "peryn" and "-peryn-" not in label:
            destroys.append({"id": iid, "label": label, "machine_id": mid, "reason": "migrating to Peryn USDT (>=5 PRL reached)"})
            continue

        inst_hr = float(inst.get("dph_total") or 0)
        if actual != "running":
            keeps.append({"id": iid, "label": label, "machine_id": mid, "status": actual or "starting", "roi_pct": None, "daily_usd": inst_hr * 24.0})
            planned_daily_usd += inst_hr * 24.0
            active_count += 1
            if mid:
                active_machines.add(mid)
            continue

        gpu_name = inst.get("gpu_name") or ""
        num_gpus = int(inst.get("num_gpus") or 1)
        ths = match_gpu_ths(gpu_name)
        if not ths or inst_hr <= 0:
            destroys.append({"id": iid, "label": label, "machine_id": mid, "reason": "unknown GPU/cost"})
            continue

        rev_hr = (ths * num_gpus / 100.0) * usd_per_100th_hr_gross * (1.0 - cfg["fee_pct"] / 100.0)
        roi_pct = (rev_hr / inst_hr - 1.0) * 100.0
        if roi_pct < cfg["stop_roi_pct"]:
            destroys.append({"id": iid, "label": label, "machine_id": mid, "reason": f"ROI {roi_pct:+.1f}% < stop {cfg['stop_roi_pct']:.1f}%"})
            continue

        healthy_running.append({"id": iid, "label": label, "machine_id": mid, "status": "running", "roi_pct": roi_pct, "daily_usd": inst_hr * 24.0})

    # Phase 2: enforce daily spend cap, keeping highest-ROI instances first
    healthy_running.sort(key=lambda r: r["roi_pct"], reverse=True)
    for r in healthy_running:
        if planned_daily_usd + r["daily_usd"] <= cfg["max_daily_usd"]:
            planned_daily_usd += r["daily_usd"]
            active_count += 1
            if r["machine_id"]:
                active_machines.add(r["machine_id"])
            keeps.append(r)
        else:
            destroys.append({"id": r["id"], "label": r["label"], "machine_id": r["machine_id"], "reason": "over daily budget"})

    # Phase 3: score and select new offers
    scored = qualifying_offers(offers_with_mode, usd_per_100th_hr_gross, bl, active_machines | destroyed_machines, cfg)
    rents = []
    rented_machines = set(active_machines)
    for c in scored:
        if active_count >= cfg["max_instances"]:
            break
        if c["machine_id"] in rented_machines:
            continue
        daily = (c["gpu_hr"] + c["disk_hr"]) * 24.0
        if planned_daily_usd + daily > cfg["max_daily_usd"]:
            continue
        rents.append(c)
        rented_machines.add(c["machine_id"])
        planned_daily_usd += daily
        active_count += 1

    return destroys, keeps, rents, bl, planned_daily_usd


def build_create_payload(cand, cfg):
    gpu_slug = re.sub(r"[^A-Za-z0-9]+", "", cand["gpu_name"]).upper()
    worker = f"VAST-{cand['num_gpus']}X{gpu_slug}"[:32]
    hourly_cost = round(cand["gpu_hr"] + cand["disk_hr"], 4)
    min_ths = round(0.80 * cand["total_ths"], 1)
    min_margin = max(0.95, round(1.0 + cfg["stop_roi_pct"] / 100.0, 2))

    if cfg["miner"] == "peryn":
        label = f"{cfg['label_prefix']}-peryn-{cand['mode']}-{gpu_slug.lower()}"
        env = {
            "MINER": "peryn",
            "POOL": "peryn.ai",
            "WALLET": cfg["wallet"],
            "PC_ADDRESS": cfg["wallet"],
            "PC_POOL_USDT": cfg.get("pc_pool_usdt", ""),
            "PC_RUNTIME": "process",
            "NVIDIA_DRIVER_CAPABILITIES": "compute,utility",
            "WORKER_PREFIX": worker,
            "MIN_THS": f"{min_ths}",
            "HOURLY_COST": f"{hourly_cost:.4f}",
            "MIN_MARGIN": f"{min_margin:.2f}",
            "FEE_PCT": f"{cfg['fee_pct']:.2f}",
            "WARMUP_SEC": "180",
            "REJECT_5090D": "1",
        }
    else:
        label = f"{cfg['label_prefix']}-{cand['mode']}-{gpu_slug.lower()}"
        env = {
            "MINER": cfg["miner"],
            "POOL": cfg["pool"],
            "WALLET": cfg["wallet"],
            "WORKER_PREFIX": worker,
            "MIN_THS": f"{min_ths}",
            "HOURLY_COST": f"{hourly_cost:.4f}",
            "MIN_MARGIN": f"{min_margin:.2f}",
            "FEE_PCT": f"{cfg['fee_pct']:.2f}",
            "WARMUP_SEC": "180",
            "REJECT_5090D": "1",
        }

    body = {
        "client_id": "me",
        "image": cfg["image"],
        "disk": cfg["disk_gb"],
        "runtype": "args",
        "cancel_unavail": True,
        "label": label,
        "env": env,
    }
    if cand["mode"] == "bid":
        body["price"] = cand["gpu_hr"]
    return body


def run_self_test():
    now = 1_800_000_000.0
    cfg = {
        "label_prefix": "pearl-bot",
        "max_daily_usd": 20.0,
        "max_instances": 3,
        "start_roi_pct": 15.0,
        "stop_roi_pct": 8.0,
        "bid_buffer_usd": 0.002,
        "disk_gb": 10.0,
        "est_image_gb": 1.2,
        "amortize_hrs": 6.0,
        "miner": "wildrig",
        "pool": "pool.pearlhash.xyz:9000",
        "wallet": "AE-0xTEST",
        "fee_pct": 0.0,
        "image": "ghcr.io/nichesco/pearl:latest",
        "blacklist_ttl_hrs": 24.0,
        "outbid_cooldown_hrs": 1.0,
    }
    gross = 0.065  # $0.065/hr per 100 TH/s -> RTX 5090 (435 TH/s) = $0.28275/hr

    # 1. Cost math: disk_hr = 0.20*10/720, bw_hr = 0.004*1.2/6, bid adds buffer
    offer_bid = {
        "id": 101, "machine_id": "m1", "gpu_name": "RTX 5090", "num_gpus": 1,
        "min_bid": 0.180, "dph_base": 0.250, "storage_cost": 0.20,
        "inet_down_cost": 0.004, "gpu_max_power": 575.0, "reliability2": 0.99,
    }
    sb = score_offer(offer_bid, "bid", gross, cfg)
    assert sb and abs(sb["gpu_hr"] - 0.182) < 1e-6
    assert abs(sb["disk_hr"] - (2.0 / 720.0)) < 1e-6
    assert abs(sb["bw_hr"] - (0.004 * 1.2 / 6.0)) < 1e-6
    so = score_offer(offer_bid, "on-demand", gross, cfg)
    assert so and abs(so["gpu_hr"] - 0.250) < 1e-6

    # 2. Power-cap & dlperf rejection
    capped = {**offer_bid, "id": 102, "machine_id": "m_cap", "gpu_max_power": 350.0}
    assert score_offer(capped, "bid", gross, cfg) is None
    assert not is_power_capped("RTX 5090", 575.0)
    assert is_power_capped("RTX 3080 Ti", 160.0)
    assert is_power_capped("RTX 3080 Ti", None, verified=False)
    assert not is_power_capped("RTX 3080 Ti", None, verified=True)
    assert is_low_dlperf("RTX 5090", 51.6, 1)
    assert not is_low_dlperf("RTX 5090", 324.0, 2)
    assert is_low_dlperf("RTX 4090", 26.0, 1)
    assert not is_low_dlperf("RTX 3080 Ti", 33.0, 1)
    assert extract_watchdog_alert("[boot] ok\n[watchdog] Reallocating node: Sustained low hashrate: 54.30 TH/s < 102.50 TH/s\n") == "Sustained low hashrate: 54.30 TH/s < 102.50 TH/s"
    assert extract_watchdog_alert("[boot] ok\n[watchdog] miner=peryn raw_hr=435e12\n") is None

    # 3-5. Instance audit: non-managed untouched, exited blacklisted 24h, stopped cooled 1h, low-ROI & over-budget destroyed
    instances = [
        {"id": 1, "label": "my-personal-box", "actual_status": "exited", "machine_id": "m_personal", "dph_total": 0.5},
        {"id": 2, "label": "pearl-bot-bid-rtx5090", "actual_status": "exited", "machine_id": "m_crash", "start_date": now - 100, "dph_total": 0.19},
        {"id": 3, "label": "pearl-bot-bid-rtx5090", "actual_status": "stopped", "machine_id": "m_outbid", "start_date": now - 100, "dph_total": 0.19},
        {"id": 4, "label": "pearl-bot-bid-rtx5090", "actual_status": "running", "gpu_name": "RTX 5090", "num_gpus": 1, "machine_id": "m_low", "dph_total": 0.275},
        {"id": 5, "label": "pearl-bot-bid-rtx5090", "actual_status": "running", "gpu_name": "RTX 5090", "num_gpus": 1, "machine_id": "m_good1", "dph_total": 0.185},
        {"id": 6, "label": "pearl-bot-bid-rtx4090", "actual_status": "running", "gpu_name": "RTX 4090", "num_gpus": 1, "machine_id": "m_good2", "dph_total": 0.185},
        {"id": 7, "label": "pearl-bot-on-demand-rtx5090", "actual_status": "running", "gpu_name": "RTX 5090", "num_gpus": 2, "machine_id": "m_good3", "dph_total": 0.450},
    ]
    offers = [
        ({**offer_bid, "id": 201, "machine_id": "m_crash"}, "bid"),
        ({**offer_bid, "id": 202, "machine_id": "m_outbid"}, "bid"),
        ({**offer_bid, "id": 203, "machine_id": "m_good1"}, "bid"),
        ({**offer_bid, "id": 204, "machine_id": "m_new", "min_bid": 0.190}, "bid"),
        ({**offer_bid, "id": 205, "machine_id": "m_new", "min_bid": 0.195}, "bid"),
    ]
    cfg_cap = {**cfg, "max_daily_usd": 17.0, "max_instances": 4}
    destroys, keeps, rents, bl, spend = plan_vast_actions(instances, offers, gross, {}, now, cfg_cap)
    d_ids = {d["id"] for d in destroys}
    assert 1 not in d_ids, "non-managed instance must never be touched"
    assert {2, 3, 4, 6}.issubset(d_ids), f"expected crashed/outbid/low/over-budget destroyed, got {d_ids}"
    assert bl.get("m_crash", 0) >= now + 23 * 3600
    assert f"bid_bump:m_outbid" in bl and "m_outbid" not in bl, "first outbid must arm bid_bump without 1h cooldown"
    assert spend <= 17.0 + 1e-6

    # 5b. Outbid escalation: next run retries m_outbid at outbid_bid_buffer_usd (0.01), second outbid cools down 1h
    cfg_bump = {**cfg, "bid_buffer_usd": 0.005, "outbid_bid_buffer_usd": 0.01, "max_daily_usd": 20.0, "max_instances": 4}
    _, _, rents_bump, _, _ = plan_vast_actions([], [({**offer_bid, "id": 202, "machine_id": "m_outbid"}, "bid")], gross, bl, now, cfg_bump)
    assert len(rents_bump) == 1 and abs(rents_bump[0]["gpu_hr"] - 0.190) < 1e-6, f"expected bumped bid $0.190, got {rents_bump}"
    _, _, _, bl_out2, _ = plan_vast_actions([instances[2]], [], gross, bl, now, cfg_bump)
    assert now + 3500 <= bl_out2.get("m_outbid", 0) <= now + 3700 and "bid_bump:m_outbid" in bl_out2

    # 6. Renting picks m_new at most once and formats bid vs on-demand payloads cleanly
    cfg_rent = {**cfg, "max_daily_usd": 20.0, "max_instances": 4}
    _, _, rents2, _, _ = plan_vast_actions([], offers, gross, bl_out2, now, cfg_rent)
    assert [r["offer_id"] for r in rents2] == [203, 204], f"expected best offers on m_good1 and m_new, got {rents2}"
    p_bid = build_create_payload(rents2[0], cfg)
    assert p_bid["runtype"] == "args" and "price" in p_bid and p_bid["env"]["MIN_THS"] == "348.0"
    p_od = build_create_payload({**rents2[0], "mode": "on-demand", "num_gpus": 2, "total_ths": 870.0}, cfg)
    assert "price" not in p_od and p_od["env"]["MIN_THS"] == "696.0"

    # 7. Peryn cutoff, driver rules, migration destroy without blacklisting, and payload env
    cfg_peryn_base = {
        **cfg,
        "pc_pool_usdt": "",
        "auto_peryn_at_prl": 5.05,
        "peryn_address": "prl1peryn",
        "peryn_usdt": "0xUSDT",
        "peryn_fee_pct": 3.0,
    }
    assert apply_peryn_cutoff(cfg_peryn_base, 4.99)["miner"] == "wildrig"
    cfg_p = apply_peryn_cutoff(cfg_peryn_base, 5.05)
    assert cfg_p["miner"] == "peryn" and cfg_p["fee_pct"] == 3.0 and cfg_p["disk_gb"] == 20.0
    assert score_offer({**offer_bid, "driver_version": "580.126.09"}, "bid", gross, cfg_p) is None
    assert score_offer({**offer_bid, "gpu_name": "RTX 4090", "driver_version": "545.23"}, "bid", gross, cfg_p) is None
    assert score_offer({**offer_bid, "gpu_name": "RTX 4090", "driver_version": "550.90", "gpu_max_power": 450.0}, "bid", gross, cfg_p) is not None
    old_inst = [{"id": 9, "label": "pearl-bot-bid-rtx5090", "actual_status": "running", "gpu_name": "RTX 5090", "num_gpus": 1, "machine_id": "m_keep", "dph_total": 0.185}]
    dp, _, rp, bl_p, _ = plan_vast_actions(old_inst, [({**offer_bid, "id": 301, "machine_id": "m_keep", "driver_version": "580.178.04"}, "bid")], gross, {}, now, cfg_p)
    assert [d["id"] for d in dp] == [9] and "m_keep" not in bl_p and [r["offer_id"] for r in rp] == [301]
    pp = build_create_payload(rp[0], cfg_p)
    assert "-peryn-" in pp["label"] and pp["env"]["MINER"] == "peryn" and pp["env"]["PC_ADDRESS"] == "prl1peryn" and pp["env"]["PC_POOL_USDT"] == "0xUSDT" and pp["env"]["PC_RUNTIME"] == "process"
    assert pp["env"]["MIN_THS"] == "348.0" and pp["env"]["MIN_MARGIN"] == "1.08" and pp["env"]["WARMUP_SEC"] == "180" and float(pp["env"]["HOURLY_COST"]) > 0

    # 8b. Same machine with multiple profitable slices prefers largest total profit/hr (e.g. 8x over 4x)
    q_slices = qualifying_offers([
        ({**offer_bid, "id": 401, "machine_id": "m_rig", "num_gpus": 4, "min_bid": 0.72}, "bid"),
        ({**offer_bid, "id": 402, "machine_id": "m_rig", "num_gpus": 8, "min_bid": 1.48}, "bid"),
    ], gross, {}, set(), cfg)
    assert [q["offer_id"] for q in q_slices] == [402, 401], f"expected 8x before 4x on same host, got {q_slices}"
    q_all = qualifying_offers(offers, gross, bl_out2, set(), cfg)
    assert [q["offer_id"] for q in q_all] == [203, 204, 205]
    for model in ("RTX 5090", "RTX 4090", "RTX 3080 Ti", "RTX 3060 Ti"):
        assert model in ALL_TARGET_GPUS

    # 9. Watchdog log alert destroys running instance & blacklists machine for 24h
    wd_destroys, _, _, wd_bl, _ = plan_vast_actions(
        [instances[4]], [], gross, {}, now, cfg, watchdog_alerts={5: "Sustained low hashrate"}
    )
    assert [d["id"] for d in wd_destroys] == [5] and wd_bl.get("m_good1", 0) >= now + 23 * 3600

    # Verify defaults (verified_only=False, <=21 rows/run, wildrig-ng) and benchmark lookup sanity
    if "VAST_VERIFIED_ONLY" not in os.environ:
        assert load_config()["verified_only"] is False
    if not any(k in os.environ for k in ("VAST_BID_LIMIT", "VAST_OD_LIMIT", "VAST_MINER", "VAST_DISK_GB")):
        d_cfg = load_config()
        assert d_cfg["bid_limit"] + d_cfg["od_limit"] <= 21
        assert d_cfg["miner"] == "wildrig-ng" and d_cfg["disk_gb"] == 20.0
    assert match_gpu_ths("RTX 5090") == 435.0
    print(f"SELF-TEST PASSED | Live check: 5090 offer ROI={sb['roi_pct']:+.1f}% (bid=${sb['gpu_hr']:.3f}/hr)")


def main():
    if "--self-test" in sys.argv:
        run_self_test()
        return

    cfg = load_config()
    if "--dry-run" in sys.argv:
        cfg["dry_run"] = True

    if not cfg["dry_run"] and not cfg["api_key"]:
        raise RuntimeError("VAST_API_KEY is required when DRY_RUN=false")

    peryn_watch_line = None
    if cfg["miner"] != "peryn" and "pearlhash.xyz" in cfg["pool"] and cfg["auto_peryn_at_prl"] > 0:
        tot_prl, conf_prl, pend_prl = pearlhash_mined_prl(cfg["wallet"])
        if tot_prl is not None:
            peryn_watch_line = f"[peryn-watch] pearlhash.xyz mined={tot_prl:.4f} / {cfg['auto_peryn_at_prl']:.2f} PRL (conf={conf_prl:.4f} pend={pend_prl:.4f})"
            cfg = apply_peryn_cutoff(cfg, tot_prl)
            if cfg["miner"] == "peryn":
                peryn_watch_line += f" -> SWITCHING TO PERYN USDT ({cfg['pc_pool_usdt']})"

    price_usd, price_src = fetch_pearl_price_usd()
    net_h, rw, bt, net_src = fetch_conservative_pearl_network()
    usd_per_100th_hr = ((3600.0 / bt) * rw) / (net_h / 1e14) * price_usd

    now = time.time()
    bl = load_blacklist(cfg["blacklist_file"], now)
    instances = list_instances(cfg["api_key"]) if cfg["api_key"] else []
    watchdog_alerts = {}
    if cfg["api_key"]:
        checked = 0
        for inst in instances:
            if checked >= 8:
                break
            label = inst.get("label") or ""
            if not label.startswith(cfg["label_prefix"]):
                continue
            if (inst.get("actual_status") or "").lower() != "running":
                continue
            if now - float(inst.get("start_date") or now) < 240:
                continue
            iid = inst.get("id")
            if iid is None:
                continue
            checked += 1
            alert = extract_watchdog_alert(fetch_instance_logs(iid, cfg["api_key"]))
            if alert:
                watchdog_alerts[iid] = alert

    destroys, keeps, rents, new_bl, planned_daily = plan_vast_actions(
        instances, [], usd_per_100th_hr, bl, now, cfg, watchdog_alerts=watchdog_alerts
    )

    offers = []
    rem_daily = cfg["max_daily_usd"] - planned_daily
    if len(keeps) < cfg["max_instances"] and rem_daily >= 0.50:
        try:
            offers = search_offers(
                cfg["allow_bid"],
                cfg["allow_on_demand"],
                cfg["verified_only"],
                cfg["min_reliability"],
                cfg["min_cuda"],
                cfg["min_duration_sec"],
                disk_gb=cfg["disk_gb"],
                max_hr=rem_daily / 24.0,
                bid_limit=cfg["bid_limit"],
                od_limit=cfg["od_limit"],
                api_key=cfg["api_key"] or None,
                exclude_machines={k for k in new_bl if k.isdigit()} | {r["machine_id"] for r in keeps + destroys if r.get("machine_id")},
            )
        except RuntimeError as e:
            if "search_quota_exceeded" in str(e):
                print("[warn] Vast daily search quota exhausted — existing instances still audited, skipping new rents until reset.")
            else:
                raise
    if offers:
        destroys, keeps, rents, new_bl, planned_daily = plan_vast_actions(
            instances, offers, usd_per_100th_hr, bl, now, cfg, watchdog_alerts=watchdog_alerts
        )

    mode_tag = "DRY-RUN" if cfg["dry_run"] else "LIVE"
    print(f"=== Pearl Vast.ai Switcher ({mode_tag}) ===")
    print(f"Market : PEARL=${price_usd:.4f} ({price_src}) | Net={net_h/1e18:.2f} EH/s ({net_src}) | Gross=${usd_per_100th_hr:.4f}/hr per 100 TH/s")
    print(f"Rules  : MAX_DAILY=${cfg['max_daily_usd']:.2f} MAX_INST={cfg['max_instances']} | START>={cfg['start_roi_pct']:.1f}% STOP<{cfg['stop_roi_pct']:.1f}% | MINER={cfg['miner']} FEE={cfg['fee_pct']:.1f}% VER={'only' if cfg['verified_only'] else 'all'} | BL={sum(1 for k in new_bl if not k.startswith('bid_bump:'))}")
    if peryn_watch_line:
        print(peryn_watch_line)

    if keeps or destroys:
        print("\nManaged Instances:")
        for k in keeps:
            rs = f"{k['roi_pct']:+5.1f}%" if k["roi_pct"] is not None else "  init"
            print(f"  KEEP    id={k['id']} {k['label']:28s} {k['status']:10s} ${k['daily_usd']:5.2f}/d ROI={rs}")
        for d in destroys:
            print(f"  DESTROY id={d['id']} {d['label']:28s} ({d['reason']})")

    # Show top 12 scored offers overall for visibility, plus planned RENT actions
    all_scored = [
        s for o, m in offers
        for s in [score_offer(o, m, usd_per_100th_hr, cfg, bid_buffer_usd=_bid_buffer_for(str(o.get("machine_id") or ""), new_bl, cfg))]
        if s and s["machine_id"] not in new_bl
    ]
    all_scored.sort(key=lambda s: s["roi_pct"], reverse=True)
    print(f"\nTop Marketplace Offers (scanned {len(offers)}):")
    for s in all_scored[:12]:
        mark = "RENT" if any(r["offer_id"] == s["offer_id"] and r["mode"] == s["mode"] for r in rents) else "SKIP"
        print(f"  {mark:4s} [{s['mode']:9s}] {s['num_gpus']}x {s['gpu_name']:14s} true=${s['true_hr']:.3f}/hr ROI={s['roi_pct']:+6.1f}% rel={s['reliability2']*100:4.1f}% id={s['offer_id']} ({s['geo']})")

    print(f"\nPlanned daily spend: ${planned_daily:.2f} / ${cfg['max_daily_usd']:.2f} | Actions: destroy={len(destroys)} rent={len(rents)}")

    if cfg["dry_run"]:
        print("[dry-run] No Vast.ai instances created or destroyed.")
        return

    for d in destroys:
        try:
            vast_request("DELETE", f"/instances/{d['id']}/", api_key=cfg["api_key"])
            print(f"[ok] DESTROY id={d['id']} ({d['reason']})")
        except Exception as e:
            print(f"[err] DESTROY id={d['id']}: {e}", file=sys.stderr)

    active_machines = {k["machine_id"] for k in keeps if k.get("machine_id")}
    active_count = len(keeps)
    live_daily_usd = sum(k["daily_usd"] for k in keeps)
    destroyed_machines = {d["machine_id"] for d in destroys if d.get("machine_id")}
    candidates = qualifying_offers(offers, usd_per_100th_hr, new_bl, active_machines | destroyed_machines, cfg)

    for r in candidates:
        if active_count >= cfg["max_instances"]:
            break
        if r["machine_id"] in active_machines:
            continue
        daily = (r["gpu_hr"] + r["disk_hr"]) * 24.0
        if live_daily_usd + daily > cfg["max_daily_usd"]:
            continue
        payload = build_create_payload(r, cfg)
        try:
            resp = vast_request("PUT", f"/asks/{r['offer_id']}/", api_key=cfg["api_key"], payload=payload)
            if resp and resp.get("success") is False:
                print(f"[err] RENT offer={r['offer_id']} -> {resp}", file=sys.stderr)
                continue
            new_id = (resp or {}).get("new_contract")
            print(f"[ok] RENT offer={r['offer_id']} -> instance={new_id} ({r['mode']} {r['num_gpus']}x {r['gpu_name']} @ ${r['gpu_hr']:.3f}/hr, ROI={r['roi_pct']:+.1f}%)")
            active_machines.add(r["machine_id"])
            active_count += 1
            live_daily_usd += daily
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:200]
            print(f"[err] RENT offer={r['offer_id']} -> HTTP {e.code}: {detail}", file=sys.stderr)
        except Exception as e:
            print(f"[err] RENT offer={r['offer_id']}: {e}", file=sys.stderr)

    save_blacklist(cfg["blacklist_file"], new_bl, now)


if __name__ == "__main__":
    main()
