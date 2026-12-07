#!/usr/bin/env python3
import datetime, gzip, os, re, sys, time, unicodedata, urllib.request, xml.etree.ElementTree as ET

EPG_OUT = "/storage/.kodi/userdata/epg_brasil.xml.gz"
M3U = "/storage/.kodi/userdata/canais_brasil_ativos.m3u"

FORCE = "--force" in sys.argv
if not FORCE and os.path.exists(EPG_OUT) and (time.time() - os.path.getmtime(EPG_OUT)) < 4 * 3600:
    raise SystemExit(0)

SOURCES = (
    "https://raw.githubusercontent.com/matthuisman/i.mjh.nz/master/PlutoTV/br.xml.gz",
    "https://epgshare01.online/epgshare01/epg_ripper_BR2.xml.gz",
    "https://epgshare01.online/epgshare01/epg_ripper_BR1.xml.gz",
)

def strip_city(s):
    return re.sub(r"^[^/]{2,30}/[A-Z]{2}\s+", "", s).strip()

def ascii_low(s):
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii").lower()

def norm(s):
    s = ascii_low(strip_city(s))
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", s)
    s = re.sub(r"\b(hd|fhd|uhd|4k|sd|br|brasil|brazil|fast|480p|720p|1080p|360p|450p|818p|576p|united|states|espelho|aberta|portuguese)\b", " ", s)
    return re.sub(r"[^a-z0-9]", "", s)

def norm_loose(s):
    s = ascii_low(strip_city(s))
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", s)
    s = re.sub(r"\b(hd|fhd|uhd|4k|sd|br|brasil|brazil|fast|tv|480p|720p|1080p|360p|450p|818p|576p|united|states|espelho|aberta|portuguese|canal|pluto)\b", " ", s)
    return re.sub(r"[^a-z0-9]", "", s)

ALIASES = {
    "sbt nacional": "SBT.br",
    "sbt interior": "SBT.br",
    "sbt nova mutum": "SBT.br",
    "recordtv interior sp": "Record.TV.br",
    "record": "Record.TV.br",
    "rbatv": "Band.br",
    "cnn brasil": "São.Paulo/SP..CNN.Brasil.br",
    "dumdum": "São.Paulo/SP..ZooMoo.br",
    "rede tv mais": "Rede.TV.br",
    "redetv parana": "Rede.TV.br",
    "rede tv": "Rede.TV.br",
    "redetv": "Rede.TV.br",
    "times brasil": "679a973a97782f0008ff4bb6",
    "tve bahia": "TV.Brasil.br",
    "tve rs": "TV.Brasil.br",
    "cultura fast": "TV.Cultura.br",
    "tv cultura": "TV.Cultura.br",
    "canal futura": "Futura.br",
    "canal uol": "64b9370b409629000802d32b",
    "tv camara": "São.Paulo/SP..TV.Câmara.br",
    "tv senado": "TV.Senado.br",
    "tv justica": "TV.Justiça.br",
    "tv gazeta": "TV.Gazeta.br",
    "tv pai eterno": "São.Paulo/SP..TV.Pai.Eterno.br",
    "rit tv": "São.Paulo/SP..RIT.TV.br",
    "rede vida": "Rede.Vida.br",
    "rede brasil": "Rede.Brasil.HD.br",
    "canal do boi": "Canal.do.Boi.br",
    "woohoo": "Woohoo.br",
    "tv aparecida": "TV.Aparecida.(aberta).br",
}

EXCLUDE_LOOSE = {"tv universal", "sbt news"}

GROUP_DESC = {
    "News": ("Jornalismo ao Vivo", "Transmissão contínua de notícias e jornalismo."),
    "Movies": ("Filmes ao Vivo", "Programação contínua de filmes."),
    "Series": ("Séries ao Vivo", "Programação contínua de séries."),
    "Kids": ("Programação Infantil", "Desenhos e conteúdo infantil ao vivo."),
    "Animation": ("Animes & Desenhos", "Programação contínua de animações."),
    "Religious": ("Programação Gospel & Fé", "Cultos, louvores e mensagens ao vivo."),
    "Music": ("Música ao Vivo", "Clipes e programação musical contínua."),
    "Sports": ("Esportes ao Vivo", "Cobertura esportiva e eventos ao vivo."),
    "Documentary": ("Documentários", "Programação de documentários e ciência."),
    "Education": ("Educação & Cultura", "Programação educativa e cultural."),
    "Culture": ("Cultura & Variedades", "Programação cultural ao vivo."),
    "Comedy": ("Comédia & Humor", "Programação de humor ao vivo."),
    "Entertainment": ("Entretenimento ao Vivo", "Variedades e entretenimento."),
}

chan_elem, prog_by_cid = {}, {}
epg_by_norm, epg_by_loose = {}, {}

for url in SOURCES:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        raw = urllib.request.urlopen(req, timeout=30).read()
        tree = ET.fromstring(gzip.decompress(raw))
        local_progs = {}
        for pr in tree.findall("programme"):
            cid = pr.attrib.get("channel", "")
            if cid:
                local_progs.setdefault(cid, []).append(pr)
        for ch in tree.findall("channel"):
            cid = ch.attrib.get("id", "")
            if not cid or cid not in local_progs:
                continue
            if cid not in chan_elem:
                chan_elem[cid] = ch
                prog_by_cid[cid] = local_progs[cid]
            names = [d.text.strip() for d in ch.findall("display-name") if d.text and d.text.strip()]
            for nm in names:
                nn = norm(nm)
                nl = norm_loose(nm)
                if nn and nn not in epg_by_norm:
                    epg_by_norm[nn] = cid
                if nl and len(nl) >= 4 and nl not in epg_by_loose:
                    epg_by_loose[nl] = cid
    except Exception:
        pass

if not prog_by_cid:
    raise SystemExit(0)

m3u_lines = open(M3U, encoding="utf-8", errors="replace").read().splitlines()
matched_cids = set()
fallback_chans = {}
new_m3u = []
real_matches = 0
fallback_matches = 0

for idx, line in enumerate(m3u_lines):
    if line.startswith("#EXTINF"):
        is_radio = 'radio="true"' in line
        name = line.rsplit(",", 1)[-1].strip()
        url = m3u_lines[idx + 1].strip() if idx + 1 < len(m3u_lines) else ""
        cid = None
        if not is_radio:
            m_plu = re.search(r"plu-([0-9a-f]{24})", url)
            if m_plu and m_plu.group(1) in prog_by_cid:
                cid = m_plu.group(1)
            if not cid:
                clean_low = re.sub(r"[^a-z0-9]+", " ", re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", ascii_low(name))).strip()
                if clean_low not in EXCLUDE_LOOSE:
                    for k, v in ALIASES.items():
                        if (clean_low == k or clean_low.startswith(k + " ")) and v in prog_by_cid:
                            cid = v
                            break
                    if not cid:
                        nn = norm(name)
                        if nn in epg_by_norm:
                            cid = epg_by_norm[nn]
                    if not cid:
                        nl = norm_loose(name)
                        if len(nl) >= 4 and nl in epg_by_loose:
                            cid = epg_by_loose[nl]
        if cid and cid in prog_by_cid:
            matched_cids.add(cid)
            real_matches += 1
        else:
            # Assign deterministic fallback EPG ID so Kodi never shows "Nenhuma informação disponível"
            slug = re.sub(r"[^a-z0-9]+", "_", ascii_low(name)).strip("_")[:40] or f"ch_{idx}"
            cid = f"live.{slug}.br"
            m_grp = re.search(r'group-title="([^"]*)"', line)
            grp = (m_grp.group(1).split(";")[0] if m_grp else "").strip()
            fallback_chans[cid] = (name, grp, is_radio)
            fallback_matches += 1
        if 'tvg-id="' in line:
            line = re.sub(r'tvg-id="[^"]*"', f'tvg-id="{cid}"', line)
        else:
            line = line.replace("#EXTINF:-1", f'#EXTINF:-1 tvg-id="{cid}"', 1)
    new_m3u.append(line)

open(M3U, "w", encoding="utf-8").write("\n".join(new_m3u) + "\n")

root_out = ET.Element("tv")
for cid in matched_cids:
    root_out.append(chan_elem[cid])
    for pr in prog_by_cid[cid]:
        root_out.append(pr)

# Build clean 48h fallback blocks (6-hour slots) in UTC for channels without published EPG
now_utc = datetime.datetime.now(datetime.timezone.utc).replace(minute=0, second=0, microsecond=0)
base_hour = (now_utc.hour // 6) * 6
start_base = now_utc.replace(hour=base_hour) - datetime.timedelta(hours=6)

for cid, (cname, grp, is_radio) in fallback_chans.items():
    ch_el = ET.SubElement(root_out, "channel", id=cid)
    dn = ET.SubElement(ch_el, "display-name")
    dn.text = cname
    if is_radio:
        title, desc = f"{cname} • Ao Vivo", "Rádio Gospel ao vivo 24 horas."
    else:
        title, desc = GROUP_DESC.get(grp, ("Programação ao Vivo", f"Transmissão ao vivo de {cname} (emissora sem guia EPG oficial publicado)."))
    for slot in range(10):  # 60 hours coverage
        s_dt = start_base + datetime.timedelta(hours=slot * 6)
        e_dt = s_dt + datetime.timedelta(hours=6)
        pr = ET.SubElement(
            root_out,
            "programme",
            start=s_dt.strftime("%Y%m%d%H%M%S +0000"),
            stop=e_dt.strftime("%Y%m%d%H%M%S +0000"),
            channel=cid,
        )
        t_el = ET.SubElement(pr, "title", lang="pt")
        t_el.text = title
        d_el = ET.SubElement(pr, "desc", lang="pt")
        d_el.text = desc

tmp_out = EPG_OUT + ".tmp"
with gzip.open(tmp_out, "wb") as gz:
    gz.write(ET.tostring(root_out, encoding="utf-8", xml_declaration=True))
os.replace(tmp_out, EPG_OUT)
print(f"EPG UPDATED: real_epg_channels={real_matches} ({len(matched_cids)} unique IDs), fallback_channels={fallback_matches}, total_progs={len(root_out.findall('programme'))}")
