# contiki-side

Contiki-NG / Cooja tarafı. `CONTIKI=../third_party/contiki-ng` kullanılır (sistemdeki `~/contiki-ng` **kullanılmaz**).

Planlanan içerik:
- `patches/` — `rpl-border-router` yamaları (prefix `fd00::/64`, SLIP üzerinden tunslip6, köprü için log formatı)
- `apps/` — UDP istemci/sunucu (seq no + zaman damgası loglayan)
- `sim/tsch-rpl-bridge.csc` — TSCH + RPL topolojisi, border router'da Serial Socket (Server, TCP 60001)
