"""Eski waf (1.8.19) için Python 3.11+ uyumluluk yamaları. Yalnızca scripts/waf.sh PYTHONPATH'inde yüklenir.

- open(..., 'rU'): 'U' modu Python 3.11'de kaldırıldı; anlamı zaten varsayılan olduğundan atılır.
"""
import builtins
import io

_open = builtins.open


def _compat_open(file, mode="r", *args, **kwargs):
    if isinstance(mode, str) and "U" in mode:
        mode = mode.replace("U", "") or "r"
    return _open(file, mode, *args, **kwargs)


builtins.open = _compat_open
io.open = _compat_open
