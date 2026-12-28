# GL-MT3000 Router PPPoE Proxy Scripts

Version-controlled scripts deployed on the local GL-MT3000 router (`192.168.8.1`) to bind `tinyproxy` instances (`:8881` / `:8882`) and policy routing rules (`pref 1010` / `pref 1020`) to the active `wan_pp1` / `wan_pp2` PPPoE IPv4 addresses on every `ifup` / `ifupdate` event.

## Files

| Repo Path | Router Path | Purpose |
| :--- | :--- | :--- |
| `usr/local/bin/start_wan_pp1_proxy.sh` | `/usr/local/bin/start_wan_pp1_proxy.sh` | Updates `ip rule 1010`, `table 101`, `/tmp/tinyproxy_wan_pp1.conf` (`:8881`), and restarts `tinyproxy` |
| `usr/local/bin/start_wan_pp2_proxy.sh` | `/usr/local/bin/start_wan_pp2_proxy.sh` | Updates `ip rule 1020`, `table 102`, `/tmp/tinyproxy_wan_pp2.conf` (`:8882`), and restarts `tinyproxy` |
| `etc/hotplug.d/iface/99-wan-pp1-proxy` | `/etc/hotplug.d/iface/99-wan-pp1-proxy` | OpenWrt hotplug hook for `wan_pp1` (`ifup` / `ifupdate`) |
| `etc/hotplug.d/iface/99-wan-pp2-proxy` | `/etc/hotplug.d/iface/99-wan-pp2-proxy` | OpenWrt hotplug hook for `wan_pp2` (`ifup` / `ifupdate`) |

## Notes

- **No `awk` dependency**: Uses `sed` instead of `awk` because `awk` on GL-MT3000 can fail with `SIGILL (Illegal instruction, exit 132)`, which previously left `tinyproxy` bound to a stale IP and caused `CONNECT tunnel failed, response 500`.
- **IP wait & clean restart**: Retries IPv4 lookup for up to 10 seconds and force-kills any straggler `tinyproxy` processes after 1s `SIGTERM` grace period.
