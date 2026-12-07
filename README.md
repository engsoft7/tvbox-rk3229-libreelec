# TV Box RK3229 (`R329Q_V8.1`) — LibreELEC 12 Otimizado

Configuração completa, limpa e sem credenciais privadas para TV Box Rockchip **RK3228A / RK3229** (`R329Q_V8.1`, 1 GB RAM, Mali-400) rodando **LibreELEC 12 (build `ilmich` RK322X)** em cartão MicroSD.

## Principais otimizações incluídas
- **Boot em ~12,8 s:** DTB `rk322x-box-mxq4kpro_r329q.dtb` com controlador da eMMC interna queimada (`/mmc@30020000`) desativado + `usbcore.autosuspend=-1`.
- **CPU, Memória & Temperatura:** governor `schedutil` (~20 °C mais frio), ZRAM 256 MB (`zstd`/`lz4`), `vm.swappiness=80`, `vm.page-cluster=0` e prioridade `renice -5`/`ionice` no Kodi.
- **Rede & Wi-Fi 5 GHz (`RTL88x2bu`):** TCP BBR + `sch_fq`, IPv6 desativado nas interfaces, driver Realtek com Beamforming ON e Deep Power Save OFF.
- **TV Aberta, FAST, Favoritos & EPG Automático:** lista com 329 canais oficiais/gratuitos + 20 rádios gospel (`canais_brasil_ativos.m3u`), grupo `★ Favoritos` + `favourites.xml` com 30 canais selecionados, `InputStream Adaptive` ativado para HLS (teto 720p / 2,5 Mbps) e atualizador automático de EPG a cada 4 h (`update_epg.py`).
- **Auto-volume no intervalo da Pluto TV (`pluto_ad_duck.py`):** detecta automaticamente vinhetas/loops (`Pluto_TV_OandO`, `ad_bumper`, `animation_dots`) lendo apenas o `.m3u8` e reduz o volume em 50%, restaurando quando o programa volta.
- **Controle Remoto IR:** mapa exato `tvbox_factory.toml` (protocolo `nec`, 34 botões, `0x0140 = KEY_POWER` único para *virtual poweroff*, calibração `260 ms / 90 ms`, `remoterepeat 120 ms` e `eventlircd` em `nice -10`).
- **Joystick USB Leon GTS (`045e:028e`):** mapa digital sem drift + botão central (`Guide`) estilo console + filtro anti-barra-lateral acidental.

## Segurança
Este repositório público **não contém senhas de Wi-Fi, chaves SSH nem credenciais de API**. Configure sua rede no ConnMan/Kodi e suas chaves SSH separadamente após restaurar.
