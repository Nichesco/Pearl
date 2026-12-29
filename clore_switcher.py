#!/usr/bin/env python3
"""Clore.ai Pearl (PRL) auto-renter (spot + on-demand) and ROI kill-switch. Pure stdlib."""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

from switcher import fetch_pearl_price_usd, match_gpu_ths
from vast_switcher import env_bool, fetch_conservative_pearl_network, is_power_capped, load_blacklist, save_blacklist

CLORE_API = "https://api.clore.ai/v1"
SPOT_FEE_MULT = 1.0125      # 1.25% Clore spot renter fee
ON_DEMAND_FEE_MULT = 1.05   # 5.0% Clore on-demand renter fee
SPOT_CREATION_USD = 0.005
ON_DEMAND_CREATION_USD = 0.10
MIN_BALANCE_USD = 0.30

_last_req_ts = 0.0
_last_create_ts = 0.0


def load_config():
    return {
        "api_key": os.environ.get("CLORE_API_KEY", "").strip(),
        "dry_run": env_bool("DRY_RUN", "true"),
        "max_daily_usd": float(os.environ.get("CLORE_MAX_DAILY_USD", "200.0")),
        "max_orders": int(os.environ.get("CLORE_MAX_ORDERS", "5")),
        "start_roi_pct": float(os.environ.get("CLORE_START_ROI_PCT", "15.0")),
        "stop_roi_pct": float(os.environ.get("CLORE_STOP_ROI_PCT", "8.0")),
        "allow_spot": env_bool("CLORE_ALLOW_SPOT", "true"),
        "allow_on_demand": env_bool("CLORE_ALLOW_ON_DEMAND", "true"),
        "spot_buffer_usd": float(os.environ.get("CLORE_SPOT_BUFFER_USD", "0.05")),
        "min_reliability": float(os.environ.get("CLORE_MIN_RELIABILITY", "0.85")),
        "min_cuda": float(os.environ.get("CLORE_MIN_CUDA", "12.8")),
        "currency": os.environ.get("CLORE_CURRENCY", "USD-Blockchain").strip(),
        "image": os.environ.get("CLORE_IMAGE", "ghcr.io/nichesco/pearl:latest").strip(),
        "miner": os.environ.get("CLORE_MINER", "wildrig-ng").strip().lower(),
        "pool": os.environ.get("CLORE_POOL", "stratum+tcp://pearl-eu-1.pearlhash.io:9000").strip(),
        "wallet": os.environ.get("CLORE_WALLET", "prl1pmgajpa6rm6xc0zks4pa47upquqdeyemvux8r5z9z852c828pz7zqver0q7").strip(),
        "pc_pool_usdt": os.environ.get("CLORE_PC_POOL_USDT", "0xd26917B05bc4c1eF781dF136ad4B1E6483e90706").strip(),
        "fee_pct": float(os.environ.get("CLORE_FEE_PCT", "1.0")),
        "managed_image_prefix": os.environ.get("CLORE_MANAGED_IMAGE_PREFIX", "ghcr.io/nichesco/pearl").strip(),
        "blocked_countries": {c.strip().upper() for c in os.environ.get("CLORE_BLOCKED_COUNTRIES", "CN").split(",") if c.strip()},
        "blocked_servers": {int(s.strip()) for s in os.environ.get("CLORE_BLOCKED_SERVERS", "128298").split(",") if s.strip().isdigit()},
        "zero_share_kill_sec": int(os.environ.get("CLORE_ZERO_SHARE_KILL_SEC", "600")),
        "blacklist_file": os.environ.get("CLORE_BLACKLIST_FILE", "clore_blacklist.json").strip(),
        "blacklist_ttl_hrs": float(os.environ.get("CLORE_BLACKLIST_TTL_HRS", "24.0")),
        "paused_cooldown_hrs": float(os.environ.get("CLORE_PAUSED_COOLDOWN_HRS", "2.0")),
    }


def clore_request(method, path, api_key=None, payload=None, timeout=20, retries=3):
    global _last_req_ts, _last_create_ts
    url = f"{CLORE_API}/{path.lstrip('/')}"
    headers = {"Accept": "application/json", "User-Agent": "pearl-clore-switcher/1.0"}
    if api_key:
        headers["auth"] = api_key
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    is_create = path.strip("/") == "create_order"
    for attempt in range(retries):
        now = time.monotonic()
        wait = max(0.0, 1.6 - (now - _last_req_ts))
        if is_create:
            wait = max(wait, 5.5 - (now - _last_create_ts))
        if wait > 0:
            time.sleep(wait)
        _last_req_ts = time.monotonic()
        if is_create:
            _last_create_ts = _last_req_ts

        req = urllib.request.Request(url, data=data, method=method.upper(), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace").strip()
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == retries - 1:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == retries - 1:
                raise
        time.sleep(2.5 * (attempt + 1))


def parse_cuda_version(raw):
    m = re.search(r"(\d+(?:\.\d+)?)", str(raw or ""))
    return float(m.group(1)) if m else 0.0


def fetch_peryn_accepted_1h(address, timeout=10):
    if not address:
        return None
    url = f"https://app.peryn.ai/api/pool/address/{address}"
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        val = (data.get("shares") or {}).get("acceptedLastHour")
        return int(val) if val is not None else None
    except Exception:
        return None


def fetch_pearlhash_workers(address, timeout=10):
    if not address:
        return None
    url = f"https://pearlhash.io/api/v1/pearl/miner/{address}/workers"
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        workers = data.get("workers")
        return workers if isinstance(workers, list) else []
    except Exception:
        return None


def pearlhash_order_dead_reason(oid, order_ct, workers, now, zero_share_kill_sec):
    """Return a kill reason string if order `oid` has no live shares on pearlhash.io, else None.
    Fails open (returns None) when `workers is None` (API unreachable)."""
    if workers is None or oid is None:
        return None
    age_sec = max(0.0, now - float(order_ct or now))
    if age_sec < zero_share_kill_sec:
        return None
    tag = f"o-{oid}".lower()
    suffix = f"-{tag}"
    matches = [
        w for w in workers
        if isinstance(w, dict) and (
            (w.get("name") or "").strip().lower() == tag
            or (w.get("name") or "").strip().lower().endswith(suffix)
        )
    ]
    if not matches:
        return f"pearlhash.io 0 shares/no worker age={int(age_sec)}s"
    stale_limit = max(zero_share_kill_sec, 900)
    newest_share = 0.0
    for w in matches:
        avg_5m = float((w.get("hashrate") or {}).get("avg_5m") or 0)
        if w.get("online") or avg_5m > 0:
            return None
        ls = float(w.get("last_share_at") or 0)
        if ls > newest_share:
            newest_share = ls
    if newest_share >= float(order_ct or 0) - 60 and (now - newest_share) < stale_limit:
        return None
    if newest_share <= 0:
        return f"pearlhash.io 0 shares age={int(age_sec)}s"
    return f"pearlhash.io offline/stalled {int(now - newest_share)}s"


def server_total_ths(server, require_pl=False):
    gpus = server.get("gpu_array") or []
    if not gpus:
        return None
    pls = (server.get("specs") or {}).get("pl") or []
    total = 0.0
    for idx, g in enumerate(gpus):
        t = match_gpu_ths(g)
        if not t:
            return None
        pl_w = pls[idx] if idx < len(pls) else None
        if require_pl and (not pl_w or float(pl_w) <= 0):
            return None
        if pl_w and is_power_capped(g, pl_w, verified=True):
            return None
        total += t
    return total


def score_server(server, mode, usd_per_100th_hr_gross, cfg, blacklist=None, now=None):
    if server.get("rented"):
        return None
    sid = int(server["id"])
    if sid in cfg.get("blocked_servers", ()):
        return None
    if blacklist:
        check_now = time.time() if now is None else float(now)
        if float(blacklist.get(str(sid), 0)) > check_now:
            return None
    cc = (((server.get("specs") or {}).get("net") or {}).get("cc") or "").upper()
    if cc and cc in cfg.get("blocked_countries", ()):
        return None
    currency = cfg["currency"]
    if currency not in (server.get("allowed_coins") or []):
        return None
    rel = float(server.get("reliability") or 0)
    req_rel = cfg["min_reliability"] if mode == "spot" else max(cfg["min_reliability"], 0.80)
    if rel < req_rel:
        return None
    if parse_cuda_version(server.get("cuda_version")) < cfg["min_cuda"]:
        return None

    total_ths = server_total_ths(server, require_pl=True)
    if not total_ths or total_ths <= 0:
        return None

    price = server.get("price") or {}
    if mode == "spot":
        base_day = float((price.get("spot") or {}).get(currency) or 0)
        if base_day <= 0:
            return None
        bid_day = round(base_day + cfg["spot_buffer_usd"], 2)
        true_day = bid_day * SPOT_FEE_MULT + SPOT_CREATION_USD
    else:
        base_day = float((price.get("on_demand") or {}).get(currency) or 0)
        if base_day <= 0:
            return None
        bid_day = round(base_day, 2)
        true_day = bid_day * ON_DEMAND_FEE_MULT + ON_DEMAND_CREATION_USD

    rev_day = (total_ths / 100.0) * usd_per_100th_hr_gross * (1.0 - cfg["fee_pct"] / 100.0) * 24.0
    roi_pct = (rev_day / true_day - 1.0) * 100.0
    gpus = server.get("gpu_array") or []
    return {
        "server_id": sid,
        "mode": mode,
        "gpu_str": (server.get("specs") or {}).get("gpu") or f"{len(gpus)}x {gpus[0]}",
        "num_gpus": len(gpus),
        "total_ths": total_ths,
        "bid_day": bid_day,
        "true_day": true_day,
        "rev_day": rev_day,
        "roi_pct": roi_pct,
        "reliability": rel,
        "cc": ((server.get("specs") or {}).get("net") or {}).get("cc") or "?",
    }


def plan_clore_actions(
    orders, servers, usd_per_100th_hr_gross, usd_balance, cfg,
    now=None, peryn_accepted_1h=None, pearlhash_workers=None, blacklist=None,
):
    now = time.time() if now is None else float(now)
    server_by_id = {int(s["id"]): s for s in (servers or []) if s.get("id") is not None}
    cancels = []
    keeps = []
    healthy = []
    active_server_ids = set()
    new_bl = {str(k): float(v) for k, v in (blacklist or {}).items() if float(v) > now}
    zero_share_kill_sec = int(cfg.get("zero_share_kill_sec", 600))
    dead_ttl_sec = float(cfg.get("blacklist_ttl_hrs", 24.0)) * 3600.0
    paused_ttl_sec = float(cfg.get("paused_cooldown_hrs", 2.0)) * 3600.0

    def ban_server(sid_val, ttl_sec):
        if sid_val is None:
            return
        sid_int = int(sid_val)
        active_server_ids.add(sid_int)
        key = str(sid_int)
        new_bl[key] = max(new_bl.get(key, 0.0), now + ttl_sec)

    for o in (orders or []):
        img = (o.get("image") or "").strip()
        if not img.startswith(cfg["managed_image_prefix"]):
            continue
        oid = o.get("id")
        sid = o.get("si") or o.get("server_id") or o.get("renting_server")
        is_spot = bool(o["spot"]) if "spot" in o else ((o.get("type") or "spot").lower() == "spot")
        otype = "spot" if is_spot else "on-demand"
        status = (o.get("status") or "").lower()
        price_day = float(o.get("price") or 0)
        order_ct = float(o.get("ct") or now)
        age_sec = max(0.0, now - order_ct)

        if o.get("expired") or status in ("cancelled", "expired", "failed"):
            ban_server(sid, paused_ttl_sec)
            cancels.append({"id": oid, "server_id": sid, "reason": f"status={status or 'expired'}"})
            continue
        if age_sec >= 600 and (o.get("paused") is True or o.get("online") is False or status == "paused"):
            why = "paused/outbid" if (o.get("paused") or status == "paused") else "offline"
            ban_server(sid, paused_ttl_sec)
            cancels.append({"id": oid, "server_id": sid, "reason": f"{why} age={int(age_sec)}s"})
            continue
        if cfg.get("miner") == "peryn" and peryn_accepted_1h == 0 and age_sec >= zero_share_kill_sec and not o.get("paused"):
            ban_server(sid, dead_ttl_sec)
            cancels.append({"id": oid, "server_id": sid, "reason": f"peryn 0 shares/1h age={int(age_sec)}s"})
            continue
        if "pearlhash.io" in (cfg.get("pool") or "").lower() and not o.get("paused"):
            ph_reason = pearlhash_order_dead_reason(oid, order_ct, pearlhash_workers, now, zero_share_kill_sec)
            if ph_reason:
                ban_server(sid, dead_ttl_sec)
                cancels.append({"id": oid, "server_id": sid, "reason": ph_reason})
                continue

        srv = server_by_id.get(int(sid)) if sid is not None else None
        total_ths = server_total_ths(srv) if srv else server_total_ths(o)
        if not total_ths or price_day <= 0:
            cancels.append({"id": oid, "server_id": sid, "reason": "unknown server/price"})
            continue

        fee_mult = SPOT_FEE_MULT if otype == "spot" else ON_DEMAND_FEE_MULT
        true_day = price_day * fee_mult
        rev_day = (total_ths / 100.0) * usd_per_100th_hr_gross * (1.0 - cfg["fee_pct"] / 100.0) * 24.0
        roi_pct = (rev_day / true_day - 1.0) * 100.0
        if roi_pct < cfg["stop_roi_pct"]:
            cancels.append({"id": oid, "server_id": sid, "reason": f"ROI {roi_pct:+.1f}% < stop {cfg['stop_roi_pct']:.1f}%"})
            continue

        healthy.append({
            "id": oid,
            "server_id": int(sid),
            "type": otype,
            "status": "paused-init" if o.get("paused") else (status or "active"),
            "daily_usd": true_day,
            "roi_pct": roi_pct,
        })

    healthy.sort(key=lambda r: r["roi_pct"], reverse=True)
    planned_daily = 0.0
    for r in healthy:
        if planned_daily + r["daily_usd"] <= cfg["max_daily_usd"]:
            planned_daily += r["daily_usd"]
            active_server_ids.add(r["server_id"])
            keeps.append(r)
        else:
            cancels.append({"id": r["id"], "server_id": r["server_id"], "reason": "over daily budget"})

    modes = []
    if cfg["allow_spot"]:
        modes.append("spot")
    if cfg["allow_on_demand"]:
        modes.append("on-demand")

    scored = []
    for s in (servers or []):
        for mode in modes:
            c = score_server(s, mode, usd_per_100th_hr_gross, cfg, blacklist=new_bl, now=now)
            if c and c["roi_pct"] >= cfg["start_roi_pct"] and c["server_id"] not in active_server_ids:
                scored.append(c)
    scored.sort(key=lambda c: (c["roi_pct"], c["reliability"]), reverse=True)

    rents = []
    picked_servers = set(active_server_ids)
    if usd_balance >= MIN_BALANCE_USD:
        for c in scored:
            if len(keeps) + len(rents) >= cfg["max_orders"]:
                break
            if c["server_id"] in picked_servers:
                continue
            if planned_daily + c["true_day"] > cfg["max_daily_usd"]:
                continue
            rents.append(c)
            picked_servers.add(c["server_id"])
            planned_daily += c["true_day"]

    return cancels, keeps, rents, planned_daily, new_bl


def can_retry_min_price(rev_day, min_price, start_roi_pct, max_daily_usd, spent_daily_usd):
    mp = round(float(min_price or 0), 2)
    if mp <= 0:
        return False, 0.0, 0.0, -100.0
    true_day = mp * SPOT_FEE_MULT + SPOT_CREATION_USD
    roi_pct = (rev_day / true_day - 1.0) * 100.0
    ok = roi_pct >= start_roi_pct and (spent_daily_usd + true_day <= max_daily_usd)
    return ok, mp, true_day, roi_pct


def build_order_payload(cand, cfg):
    gpu_slug = re.sub(r"[^A-Za-z0-9]+", "", cand["gpu_str"]).upper()[:20]
    worker = f"CLORE-{cand['server_id']}-{gpu_slug}"[:32]
    hourly_cost = round(cand["true_day"] / 24.0, 4)
    min_ths = round(0.80 * cand["total_ths"], 1)
    min_margin = max(0.95, round(1.0 + cfg["stop_roi_pct"] / 100.0, 2))

    # Keep env compact (<=300 bytes) — Clore returns HTTP 500 code:1 on large env dicts.
    # entrypoint.sh already defaults PC_RUNTIME=process, FEE_PCT=3.0 (peryn), REJECT_5090D=1.
    env = {
        "MINER": cfg["miner"],
        "MIN_THS": f"{min_ths}",
        "HOURLY_COST": f"{hourly_cost:.4f}",
        "MIN_MARGIN": f"{min_margin:.2f}",
        "WARMUP_SEC": "240",
    }
    if cfg["miner"] == "peryn":
        env["PC_ADDRESS"] = cfg["wallet"]
        env["PC_POOL_USDT"] = cfg["pc_pool_usdt"]
    else:
        env["POOL"] = cfg["pool"]
        env["WALLET"] = cfg["wallet"]
        env["FEE_PCT"] = f"{cfg['fee_pct']:.2f}"
    body = {
        "renting_server": cand["server_id"],
        "type": cand["mode"],
        "currency": cfg["currency"],
        "image": cfg["image"],
        "ports": {"22": "tcp"},
        "env": env,
    }
    if cand["mode"] == "spot":
        body["spotprice"] = cand["bid_day"]
    return body


def run_self_test():
    cfg = {
        "max_daily_usd": 20.0,
        "max_orders": 2,
        "start_roi_pct": 15.0,
        "stop_roi_pct": 8.0,
        "allow_spot": True,
        "allow_on_demand": True,
        "spot_buffer_usd": 0.05,
        "min_reliability": 0.95,
        "min_cuda": 12.8,
        "currency": "USD-Blockchain",
        "image": "ghcr.io/nichesco/pearl:latest",
        "miner": "peryn",
        "pool": "peryn.ai",
        "wallet": "prl1test",
        "pc_pool_usdt": "0xUSDT",
        "fee_pct": 3.0,
        "managed_image_prefix": "ghcr.io/nichesco/pearl",
    }
    gross = 0.065  # $0.065/hr per 100 TH/s -> net@3% = $1.5132/day per 100 TH/s

    srv_good = {
        "id": 121925, "rented": False, "reliability": 0.998, "cuda_version": "13.2",
        "allowed_coins": ["USD-Blockchain"],
        "gpu_array": ["NVIDIA GeForce RTX 3060 Ti"] * 11,
        "specs": {"gpu": "11x RTX 3060 Ti", "pl": [165] * 11, "net": {"cc": "RU"}},
        "price": {"spot": {"USD-Blockchain": 7.0}, "on_demand": {"USD-Blockchain": 18.0}},
    }
    srv_capped = {
        **srv_good, "id": 123857,
        "gpu_array": ["NVIDIA GeForce RTX 4080"] * 3,
        "specs": {"gpu": "3x RTX 4080", "pl": [250, 250, 250], "net": {"cc": "HU"}},
        "price": {"spot": {"USD-Blockchain": 6.0}},
    }
    srv_low_rel = {**srv_good, "id": 100724, "reliability": 0.57}

    sc = score_server(srv_good, "spot", gross, cfg)
    assert sc and abs(sc["bid_day"] - 7.05) < 1e-6 and sc["roi_pct"] > 15.0
    assert score_server(srv_good, "on-demand", gross, cfg)["roi_pct"] < 0
    assert score_server(srv_capped, "spot", gross, cfg) is None, "power-capped 4080 must be rejected"
    assert score_server(srv_low_rel, "spot", gross, cfg) is None, "low-reliability server must be rejected when min_reliability=0.95"
    assert score_server(srv_low_rel, "spot", gross, {**cfg, "min_reliability": 0.0}) is not None, "low-reliability spot allowed when min_reliability=0.0"
    assert score_server(srv_low_rel, "on-demand", gross, {**cfg, "min_reliability": 0.0}) is None, "low-reliability on-demand still rejected (<0.80)"
    srv_no_pl = {**srv_good, "id": 125233, "specs": {**srv_good["specs"], "pl": []}}
    assert score_server(srv_no_pl, "spot", gross, cfg) is None, "missing specs.pl must be rejected when scoring new servers"
    assert server_total_ths(srv_no_pl) is not None, "order fallback without specs.pl must still work"
    srv_cn = {**srv_good, "id": 125234, "specs": {**srv_good["specs"], "net": {"cc": "CN"}}}
    assert score_server(srv_cn, "spot", gross, {**cfg, "blocked_countries": {"CN"}}) is None, "blocked country must be rejected"

    now = 1_800_000_000.0
    assert score_server(srv_good, "spot", gross, {**cfg, "blocked_servers": {121925}}) is None, "blocked server must be rejected"
    assert score_server(srv_good, "spot", gross, cfg, blacklist={"121925": now + 3600}, now=now) is None, "blacklisted server must be rejected"
    orders = [
        {"id": 1, "si": 999, "image": "ubuntu:22.04", "spot": True, "price": 50.0, "ct": now - 1000},
        {"id": 2, "si": 121925, "image": "ghcr.io/nichesco/pearl:latest", "spot": True, "price": 9.8, "ct": now - 1000},
        {"id": 3, "si": 127593, "image": "ghcr.io/nichesco/pearl:latest", "spot": True, "price": 1.74, "paused": True, "online": True, "ct": now - 60, "gpu_array": ["RTX 4070"]},
        {"id": 4, "si": 127594, "image": "ghcr.io/nichesco/pearl:latest", "spot": True, "price": 1.74, "paused": True, "online": True, "ct": now - 700, "gpu_array": ["RTX 4070"]},
    ]
    cancels, keeps, rents, _, bl_out = plan_clore_actions(orders, [srv_good, srv_capped, srv_low_rel], gross, 10.0, cfg, now=now)
    assert [c["id"] for c in cancels] == [2, 4], f"expected low-ROI 2 and old-paused 4 cancelled, got {cancels}"
    assert [k["id"] for k in keeps] == [3], f"expected fresh paused-init order 3 kept via gpu_array fallback, got {keeps}"
    assert [r["server_id"] for r in rents] == [121925]
    assert bl_out.get("127594", 0) >= now + 7000, "paused/churning server 127594 must enter cooldown blacklist"

    payload = build_order_payload(rents[0], cfg)
    assert payload["renting_server"] == 121925 and payload["type"] == "spot" and payload["spotprice"] == 7.05
    assert payload["env"]["MINER"] == "peryn" and payload["env"]["MIN_THS"] == "440.0" and payload["env"]["WARMUP_SEC"] == "240"
    assert len(json.dumps(payload["env"])) <= 300, "Clore env must stay compact to avoid HTTP 500 code:1"

    # Low balance blocks new rents
    _, _, rents_empty, _, _ = plan_clore_actions([], [srv_good], gross, 0.10, cfg)
    assert rents_empty == []

    # Zero-share Peryn kill-switch: cancels aged active order on 0 shares (fail-open on None), blacklists 24h & blocks re-rent
    dead_ord = [{"id": 5, "si": 121925, "image": "ghcr.io/nichesco/pearl:latest", "spot": True, "price": 7.0, "online": True, "ct": now - 1500, "gpu_array": ["RTX 3060 Ti"] * 11}]
    c_zero, k_zero, r_zero, _, bl_zero = plan_clore_actions(dead_ord, [srv_good], gross, 10.0, cfg, now=now, peryn_accepted_1h=0)
    assert [c["id"] for c in c_zero] == [5] and k_zero == [] and r_zero == [] and bl_zero.get("121925", 0) >= now + 23 * 3600
    c_ok, k_ok, _, _, _ = plan_clore_actions(dead_ord, [srv_good], gross, 10.0, cfg, now=now, peryn_accepted_1h=5)
    assert c_ok == [] and [k["id"] for k in k_ok] == [5]
    c_none, k_none, _, _, _ = plan_clore_actions(dead_ord, [srv_good], gross, 10.0, cfg, now=now, peryn_accepted_1h=None)
    assert c_none == [] and [k["id"] for k in k_none] == [5]
    young_ord = [{**dead_ord[0], "ct": now - 300}]
    c_yng, k_yng, _, _, _ = plan_clore_actions(young_ord, [srv_good], gross, 10.0, cfg, now=now, peryn_accepted_1h=0)
    assert c_yng == [] and [k["id"] for k in k_yng] == [5]

    # Zero-share pearlhash.io kill-switch: per-order worker match, 24h blacklist, fail-open on None
    ph_cfg = {**cfg, "miner": "wildrig-ng", "pool": "stratum+tcp://pearl-eu-1.pearlhash.io:9000", "fee_pct": 1.0, "zero_share_kill_sec": 600}
    ph_ord = [{"id": 2675189, "si": 121925, "image": "ghcr.io/nichesco/pearl:latest", "spot": True, "price": 7.0, "online": True, "ct": now - 700, "gpu_array": ["RTX 3060 Ti"] * 11}]
    c_ph0, k_ph0, r_ph0, _, bl_ph0 = plan_clore_actions(ph_ord, [srv_good], gross, 10.0, ph_cfg, now=now, pearlhash_workers=[])
    assert [c["id"] for c in c_ph0] == [2675189] and k_ph0 == [] and r_ph0 == [] and bl_ph0.get("121925", 0) >= now + 23 * 3600
    # Next run with carried blacklist must NOT re-rent srv 121925
    _, _, r_next, _, _ = plan_clore_actions([], [srv_good], gross, 10.0, ph_cfg, now=now + 120, blacklist=bl_ph0)
    assert r_next == [], "blacklisted dead server must not be re-rented"
    # Live matching worker keeps order running
    live_wk = [{"name": "11xRTX3060Ti-O-2675189", "online": True, "last_share_at": now - 30, "hashrate": {"avg_5m": 5e14}}]
    c_ph_ok, k_ph_ok, _, _, _ = plan_clore_actions(ph_ord, [srv_good], gross, 10.0, ph_cfg, now=now, pearlhash_workers=live_wk)
    assert c_ph_ok == [] and [k["id"] for k in k_ph_ok] == [2675189]
    # Unrelated worker does NOT save dead order
    other_wk = [{"name": "VAST-1XRTX4090", "online": True, "last_share_at": now - 10, "hashrate": {"avg_5m": 3e14}}]
    c_ph_oth, _, _, _, _ = plan_clore_actions(ph_ord, [srv_good], gross, 10.0, ph_cfg, now=now, pearlhash_workers=other_wk)
    assert [c["id"] for c in c_ph_oth] == [2675189]
    # Fail-open when pearlhash API is unreachable (None)
    c_ph_err, k_ph_err, _, _, _ = plan_clore_actions(ph_ord, [srv_good], gross, 10.0, ph_cfg, now=now, pearlhash_workers=None)
    assert c_ph_err == [] and [k["id"] for k in k_ph_err] == [2675189]
    # Young order (<600s) is not killed yet
    ph_yng = [{**ph_ord[0], "ct": now - 300}]
    c_ph_y, k_ph_y, _, _, _ = plan_clore_actions(ph_yng, [srv_good], gross, 10.0, ph_cfg, now=now, pearlhash_workers=[])
    assert c_ph_y == [] and [k["id"] for k in k_ph_y] == [2675189]

    # Verify hardened defaults
    if not any(k in os.environ for k in ("CLORE_MIN_RELIABILITY", "CLORE_BLOCKED_SERVERS", "CLORE_ZERO_SHARE_KILL_SEC")):
        d_cfg = load_config()
        assert d_cfg["min_reliability"] >= 0.85 and 128298 in d_cfg["blocked_servers"] and d_cfg["zero_share_kill_sec"] <= 600

    # min_price auto-retry: accepts profitable raise, rejects unprofitable or over-budget
    ok1, mp1, _, roi1 = can_retry_min_price(9.97, 7.58, 15.0, 20.0, 0.0)
    assert ok1 and mp1 == 7.58 and roi1 > 25.0
    ok2, _, _, _ = can_retry_min_price(9.97, 10.53, 15.0, 20.0, 0.0)
    assert not ok2
    ok3, _, _, _ = can_retry_min_price(9.97, 7.58, 15.0, 5.0, 0.0)
    assert not ok3
    print(f"SELF-TEST PASSED | Sample 11x 3060 Ti spot ROI={sc['roi_pct']:+.1f}% (bid=${sc['bid_day']:.2f}/d)")


def main():
    if "--self-test" in sys.argv:
        run_self_test()
        return

    cfg = load_config()
    if "--dry-run" in sys.argv:
        cfg["dry_run"] = True

    if not cfg["dry_run"] and not cfg["api_key"]:
        raise RuntimeError("CLORE_API_KEY is required when DRY_RUN=false")

    now = time.time()
    bl = load_blacklist(cfg["blacklist_file"], now)

    price_usd, price_src = fetch_pearl_price_usd()
    net_h, rw, bt, net_src = fetch_conservative_pearl_network()
    usd_per_100th_hr = ((3600.0 / bt) * rw) / (net_h / 1e14) * price_usd

    usd_balance = 0.0
    orders = []
    if cfg["api_key"]:
        w_resp = clore_request("GET", "wallets", api_key=cfg["api_key"])
        for w in (w_resp or {}).get("wallets") or []:
            if w.get("name") == cfg["currency"]:
                usd_balance = float(w.get("balance") or 0)
        o_resp = clore_request("GET", "my_orders", api_key=cfg["api_key"])
        orders = (o_resp or {}).get("orders") or []

    mp = clore_request("GET", "marketplace", api_key=cfg["api_key"] or None)
    servers = (mp or {}).get("servers") or []

    peryn_accepted_1h = None
    if cfg["miner"] == "peryn" and orders:
        peryn_accepted_1h = fetch_peryn_accepted_1h(cfg["wallet"])

    pearlhash_workers = None
    if "pearlhash.io" in cfg["pool"].lower() and orders:
        pearlhash_workers = fetch_pearlhash_workers(cfg["wallet"])

    cancels, keeps, rents, planned_daily, new_bl = plan_clore_actions(
        orders, servers, usd_per_100th_hr, usd_balance, cfg,
        now=now, peryn_accepted_1h=peryn_accepted_1h, pearlhash_workers=pearlhash_workers, blacklist=bl,
    )

    mode_tag = "DRY-RUN" if cfg["dry_run"] else "LIVE"
    print(f"=== Pearl Clore.ai Switcher ({mode_tag}) ===")
    print(f"Market : PEARL=${price_usd:.4f} ({price_src}) | Net={net_h/1e18:.2f} EH/s ({net_src}) | Gross=${usd_per_100th_hr:.4f}/hr per 100 TH/s")
    p_tag = f" | PERYN_1H={peryn_accepted_1h}" if peryn_accepted_1h is not None else ""
    if pearlhash_workers is not None:
        ph_on = sum(1 for w in pearlhash_workers if isinstance(w, dict) and w.get("online"))
        p_tag += f" | PH_WK={ph_on}/{len(pearlhash_workers)}"
    print(f"Rules  : BAL=${usd_balance:.2f} ({cfg['currency']}) MAX_DAILY=${cfg['max_daily_usd']:.2f} MAX_ORD={cfg['max_orders']} | START>={cfg['start_roi_pct']:.1f}% STOP<{cfg['stop_roi_pct']:.1f}% | MINER={cfg['miner']} FEE={cfg['fee_pct']:.1f}% REL>={cfg['min_reliability']*100:.0f}% BLOCK={','.join(sorted(cfg['blocked_countries'])) or 'none'} BL={len(new_bl)}{p_tag}")

    if keeps or cancels:
        print("\nManaged Orders:")
        for k in keeps:
            print(f"  KEEP   id={k['id']} srv={k['server_id']} [{k['type']:9s}] ${k['daily_usd']:6.2f}/d ROI={k['roi_pct']:+6.1f}%")
        for c in cancels:
            print(f"  CANCEL id={c['id']} srv={c['server_id']} ({c['reason']})")

    all_scored = []
    for s in servers:
        for m in (["spot"] if cfg["allow_spot"] else []) + (["on-demand"] if cfg["allow_on_demand"] else []):
            sc = score_server(s, m, usd_per_100th_hr, cfg, blacklist=new_bl, now=now)
            if sc:
                all_scored.append(sc)
    all_scored.sort(key=lambda x: x["roi_pct"], reverse=True)
    print(f"\nTop Marketplace Offers (evaluated {len(all_scored)}):")
    for sc in all_scored[:10]:
        mark = "RENT" if any(r["server_id"] == sc["server_id"] and r["mode"] == sc["mode"] for r in rents) else "SKIP"
        print(f"  {mark:4s} [{sc['mode']:9s}] srv={sc['server_id']:6d} {sc['gpu_str'][:26]:26s} true=${sc['true_day']:6.2f}/d ROI={sc['roi_pct']:+6.1f}% rel={sc['reliability']*100:5.1f}% ({sc['cc']})")

    print(f"\nPlanned daily spend: ${planned_daily:.2f} / ${cfg['max_daily_usd']:.2f} | Actions: cancel={len(cancels)} rent={len(rents)}")

    if cfg["dry_run"]:
        print("[dry-run] No Clore.ai orders created or cancelled.")
        return

    for c in cancels:
        try:
            resp = clore_request("POST", "cancel_order", api_key=cfg["api_key"], payload={"id": c["id"]})
            print(f"[ok] CANCEL order={c['id']} srv={c['server_id']} ({c['reason']}) -> code={resp.get('code')}")
        except Exception as e:
            print(f"[err] CANCEL order={c['id']}: {e}", file=sys.stderr)

    live_daily = sum(k["daily_usd"] for k in keeps)
    for r in rents:
        if live_daily + r["true_day"] > cfg["max_daily_usd"]:
            continue
        payload = build_order_payload(r, cfg)
        try:
            resp = clore_request("POST", "create_order", api_key=cfg["api_key"], payload=payload)
            if (resp or {}).get("code") != 0 and (resp or {}).get("error") == "below_min_raise_step":
                ok, mp, mp_true, mp_roi = can_retry_min_price(
                    r["rev_day"], (resp or {}).get("min_price"), cfg["start_roi_pct"], cfg["max_daily_usd"], live_daily
                )
                if ok:
                    retry_cand = {**r, "bid_day": mp, "true_day": mp_true, "roi_pct": mp_roi}
                    resp = clore_request("POST", "create_order", api_key=cfg["api_key"], payload=build_order_payload(retry_cand, cfg))
                    r = retry_cand
                else:
                    print(f"[skip] RENT srv={r['server_id']} requires min_price=${mp:.2f}/d (ROI={mp_roi:+.1f}%)")
                    continue
            if (resp or {}).get("code") != 0:
                print(f"[err] RENT srv={r['server_id']} -> {resp}", file=sys.stderr)
                continue
            live_daily += r["true_day"]
            print(f"[ok] RENT srv={r['server_id']} [{r['mode']}] {r['gpu_str']} @ ${r['bid_day']:.2f}/d (ROI={r['roi_pct']:+.1f}%) -> {resp}")
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:200]
            print(f"[err] RENT srv={r['server_id']} -> HTTP {e.code}: {detail}", file=sys.stderr)
        except Exception as e:
            print(f"[err] RENT srv={r['server_id']}: {e}", file=sys.stderr)

    save_blacklist(cfg["blacklist_file"], new_bl, now)


if __name__ == "__main__":
    main()
