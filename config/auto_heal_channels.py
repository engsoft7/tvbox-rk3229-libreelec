#!/usr/bin/env python3
"""
Auto-Heal IPTV Channels for LibreELEC RK3229
- Audits channels in canais_brasil_ativos.m3u (low concurrency to avoid rate limits)
- Fetches fresh free-to-air Brazilian streams from iptv-org (br.m3u)
- Tests candidate replacement URLs live before substituting
- Quarantines dead channels after 2 consecutive daily failures (auto-restores if they return)
- Reloads pvr.iptvsimple via JSON-RPC only when idle (zero interruption while watching TV)
"""

import json
import os
import re
import socket
import ssl
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

M3U_PATH = "/storage/.kodi/userdata/canais_brasil_ativos.m3u"
M3U_BAK = M3U_PATH + ".bak"
STATE_PATH = "/storage/.cache/channel_healer_state.json"
LOG_PATH = "/storage/.cache/channel_healer.log"
IPTV_ORG_BR = "https://iptv-org.github.io/iptv/countries/br.m3u"

UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
FAIL_THRESHOLD = 2  # Consecutive runs before quarantining a channel with no replacement

# Smart brand aliases for major Brazilian FTA networks (used when exact match fails)
BRAND_ALIASES = {
    "sbt": ["sbt nacional", "sbt hd", "sbt nova mutum", "sbt interior", "sbt cuiaba", "sbt rondonopolis", "sbt"],
    "record": ["recordtv interior sp", "record", "recordtv"],
    "band": ["rbatv", "band"],
    "cultura": ["cultura fast", "tv cultura", "cultura para"],
    "cnn brasil": ["cnn brasil"],
    "tv a critica": ["tv a critica"],
    "rede gospel": ["rede gospel"],
    "rede brasil": ["rede brasil", "rbtv"],
    "tv aparecida": ["tv aparecida"],
    "tv gazeta": ["tv gazeta"],
    "rede vida": ["redevida", "rede vida"],
    "tv brasil": ["tv brasil"],
    "sbt news": ["sbt news"],
    "record news": ["record news"],
}

SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False
SSL_CTX.verify_mode = ssl.CERT_NONE


def log(msg):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        lines = []
        if os.path.exists(LOG_PATH):
            with open(LOG_PATH, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.read().splitlines()[-199:]
        lines.append(line)
        with open(LOG_PATH, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception:
        pass


def norm(text):
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    return text


def get_brand(name):
    n = norm(name)
    for brand, keys in BRAND_ALIASES.items():
        for k in keys:
            if n == k or n.startswith(k + " "):
                return brand
    return None


def test_url(url, is_radio=False, timeout=7, retries=2):
    err = "unknown"
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
                code = r.status
                final_url = r.geturl()
                body = r.read(4096)
                if code == 200:
                    if is_radio and len(body) > 0:
                        return True, "200"
                    if b"#EXTM3U" in body:
                        # Deep check on non-Pluto HLS: verify first sub-playlist or .ts segment actually responds!
                        if "jmp2.uk/plu-" not in url:
                            txt = body.decode("utf-8", errors="ignore")
                            sub = next((l.strip() for l in txt.splitlines() if l.strip() and not l.startswith("#")), None)
                            if sub:
                                sub_url = sub if sub.startswith("http") else (final_url.rsplit("/", 1)[0] + "/" + sub.lstrip("/"))
                                req2 = urllib.request.Request(sub_url, headers={"User-Agent": UA})
                                with urllib.request.urlopen(req2, timeout=timeout, context=SSL_CTX) as r2:
                                    if r2.status == 200 and len(r2.read(512)) > 0:
                                        return True, "200"
                                err = "sub-stream failed"
                                raise RuntimeError(err)
                        return True, "200"
                    if len(body) > 100:
                        return True, "200"
                err = f"HTTP {code} (invalid body)"
        except urllib.error.HTTPError as e:
            err = f"HTTP {e.code}"
        except Exception as e:
            err = type(e).__name__
        if attempt + 1 < retries:
            time.sleep(1.5)
    return False, err


def parse_m3u(text):
    header = "#EXTM3U"
    entries = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("#EXTM3U"):
            header = lines[i]
            i += 1
            continue
        if line.startswith("#EXTINF"):
            extinf = lines[i]
            props = []
            j = i + 1
            while j < len(lines) and not lines[j].strip().startswith("http"):
                if lines[j].strip():
                    props.append(lines[j])
                j += 1
            if j < len(lines):
                url = lines[j].strip()
                name = extinf.split(",", 1)[1].strip() if "," in extinf else url
                m_id = re.search(r'tvg-id="([^"]*)"', extinf)
                tvg_id = m_id.group(1) if m_id else ""
                is_fav = "★ Favoritos" in extinf
                is_radio = 'radio="true"' in extinf
                is_pluto = "jmp2.uk/plu-" in url
                entries.append({
                    "extinf": extinf,
                    "props": props,
                    "url": url,
                    "name": name,
                    "tvg_id": tvg_id,
                    "is_fav": is_fav,
                    "is_radio": is_radio,
                    "is_pluto": is_pluto,
                })
                i = j + 1
            else:
                i = j
        else:
            i += 1
    return header, entries


def fetch_iptv_org():
    req = urllib.request.Request(IPTV_ORG_BR, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=15, context=SSL_CTX) as r:
        raw = r.read().decode("utf-8", errors="ignore")
    _, items = parse_m3u(raw)
    by_id = {}
    by_name = {}
    by_brand = {}
    for it in items:
        if "Geo-blocked" in it["name"]:
            continue
        tid = it["tvg_id"].split("@")[0].lower().strip()
        if tid:
            by_id.setdefault(tid, []).append(it["url"])
        nn = norm(it["name"])
        if nn:
            by_name.setdefault(nn, []).append(it["url"])
        br = get_brand(it["name"])
        if br:
            by_brand.setdefault(br, []).append(it["url"])
    return by_id, by_name, by_brand


def find_replacement(entry, by_id, by_name, by_brand, used_urls):
    candidates = []
    tid = entry["tvg_id"].split("@")[0].lower().strip()
    nn = norm(entry["name"])
    br = get_brand(entry["name"])

    for src in (by_id.get(tid, []), by_name.get(nn, []), by_brand.get(br, [])):
        for u in src:
            if u != entry["url"] and u not in candidates:
                candidates.append(u)

    for cand in candidates:
        if cand in used_urls:
            continue
        ok, _ = test_url(cand, is_radio=entry["is_radio"], timeout=6, retries=1)
        if ok:
            return cand
    return None


def kodi_rpc(method, params=None):
    s = socket.create_connection(("127.0.0.1", 9090), timeout=4)
    req = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        req["params"] = params
    s.sendall(json.dumps(req).encode())
    buf = b""
    dec = json.JSONDecoder()
    while True:
        chunk = s.recv(65536)
        if not chunk:
            break
        buf += chunk
        try:
            obj, _ = dec.raw_decode(buf.decode("utf-8", "ignore").lstrip())
            if obj.get("id") == 1:
                s.close()
                return obj
        except json.JSONDecodeError:
            continue
    s.close()
    return None


def reload_pvr_if_idle():
    try:
        ap = kodi_rpc("Player.GetActivePlayers")
        if ap and ap.get("result"):
            log("Kodi em reproducao ativa: M3U atualizado, PVR sera recarregado no proximo uso/boot.")
            return
        log("Kodi ocioso: recarregando pvr.iptvsimple sem reiniciar o Kodi...")
        kodi_rpc("Addons.SetAddonEnabled", {"addonid": "pvr.iptvsimple", "enabled": False})
        time.sleep(1.5)
        kodi_rpc("Addons.SetAddonEnabled", {"addonid": "pvr.iptvsimple", "enabled": True})
        log("pvr.iptvsimple recarregado com sucesso.")
    except Exception as e:
        log(f"Aviso ao recarregar PVR via JSON-RPC: {e}")


def load_state():
    if os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"fail_counts": {}, "quarantined": [], "last_run": 0}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    os.replace(tmp, STATE_PATH)


def main():
    dry_run = "--dry-run" in sys.argv
    force = "--now" in sys.argv or dry_run
    prune_now = "--prune-now" in sys.argv

    state = load_state()
    now = time.time()
    if not force and (now - state.get("last_run", 0)) < 18 * 3600:
        log("Cooldown ativo (<18h desde a ultima verificacao). Saindo.")
        return

    log("=== Iniciando auto_heal_channels ===")
    try:
        by_id, by_name, by_brand = fetch_iptv_org()
        log(f"Catalogo iptv-org carregado ({len(by_name)} canais BR disponiveis).")
    except Exception as e:
        log(f"Sem acesso ao iptv-org ({e}); abortando para evitar falsos positivos.")
        return

    with open(M3U_PATH, "r", encoding="utf-8") as f:
        header, entries = parse_m3u(f.read())

    non_pluto = [e for e in entries if not e["is_pluto"]]
    pluto = [e for e in entries if e["is_pluto"]]

    # Test non-Pluto channels (6 workers) and Pluto channels (3 workers to avoid rate-limit)
    results = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(test_url, e["url"], e["is_radio"], 7, 2): e["url"] for e in non_pluto}
        for f, url in futs.items():
            results[url] = f.result()

    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = {ex.submit(test_url, e["url"], False, 8, 2): e["url"] for e in pluto}
        for f, url in futs.items():
            results[url] = f.result()

    # Safety guard: if >40% failed, assume local network glitch and abort
    dead_count = sum(1 for ok, _ in results.values() if not ok)
    if len(entries) > 0 and (dead_count / len(entries)) > 0.40:
        log(f"ABORTADO: {dead_count}/{len(entries)} falharam (>40%) — provavel oscilacao de rede.")
        return

    used_urls = {e["url"] for e in entries if results.get(e["url"], (False, ""))[0]}
    fail_counts = state.get("fail_counts", {})
    quarantined = state.get("quarantined", [])

    healed = 0
    removed = 0
    restored = 0
    new_entries = []

    for e in entries:
        ok, status = results.get(e["url"], (False, "unknown"))
        if ok:
            fail_counts.pop(e["url"], None)
            new_entries.append(e)
            continue

        # Channel failed 2 retries — try to heal it!
        log(f"QUEBRADO: {e['name']} ({status}) | {e['url']}")
        repl = None if e["is_pluto"] else find_replacement(e, by_id, by_name, by_brand, used_urls)
        if repl:
            log(f"  -> CORRIGIDO: {e['name']} -> {repl}")
            fail_counts.pop(e["url"], None)
            e["url"] = repl
            used_urls.add(repl)
            new_entries.append(e)
            healed += 1
        else:
            cnt = fail_counts.get(e["url"], 0) + 1
            fail_counts[e["url"]] = cnt
            threshold = 1 if prune_now else FAIL_THRESHOLD
            if cnt >= threshold:
                log(f"  -> QUARENTENA ({cnt}x falha): removendo {e['name']}")
                quarantined.append({
                    "extinf": e["extinf"],
                    "props": e["props"],
                    "url": e["url"],
                    "name": e["name"],
                    "tvg_id": e["tvg_id"],
                    "is_fav": e["is_fav"],
                    "is_radio": e["is_radio"],
                })
                removed += 1
            else:
                log(f"  -> Em observacao ({cnt}/{threshold}): mantendo {e['name']} por enquanto")
                new_entries.append(e)

    # Try to auto-restore any previously quarantined channels if a working stream came back!
    still_quarantined = []
    for q in quarantined[-60:]:
        repl = find_replacement(q, by_id, by_name, by_brand, used_urls)
        if repl:
            log(f"RESTAURADO da quarentena: {q['name']} -> {repl}")
            q["url"] = repl
            q["is_pluto"] = "jmp2.uk/plu-" in repl
            used_urls.add(repl)
            new_entries.append(q)
            restored += 1
        else:
            still_quarantined.append(q)

    log(
        f"Resumo: total={len(entries)} | ok={len(entries)-dead_count} | "
        f"corrigidos={healed} | removidos={removed} | restaurados={restored}"
    )

    if not dry_run:
        state["fail_counts"] = fail_counts
        state["quarantined"] = still_quarantined
        state["last_run"] = now
        save_state(state)

        if healed > 0 or removed > 0 or restored > 0:
            with open(M3U_PATH, "r", encoding="utf-8") as src, open(M3U_BAK, "w", encoding="utf-8") as dst:
                dst.write(src.read())

            isa_hosts = (
                "jmp2.uk/plu-", "amagi", "wurl.com", "ssai",
                "dai.google.com", "mediatailor", "video24.mais.uol.com.br",
            )
            out_lines = [header]
            for e in new_entries:
                out_lines.append(e["extinf"])
                for p in e["props"]:
                    if not p.strip().startswith("#KODIPROP:inputstream="):
                        out_lines.append(p)
                if any(h in e["url"].lower() for h in isa_hosts):
                    out_lines.append("#KODIPROP:inputstream=inputstream.adaptive")
                out_lines.append(e["url"])

            tmp = M3U_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("\n".join(out_lines) + "\n")
            os.replace(tmp, M3U_PATH)
            reload_pvr_if_idle()


if __name__ == "__main__":
    main()
